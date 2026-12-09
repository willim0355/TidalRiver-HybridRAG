# -*- coding: utf-8 -*-
"""A guard-railed local shell backend for deepagents.

deepagents ships :class:`deepagents.backends.LocalShellBackend`, which executes
arbitrary shell commands on the host with **no** restrictions. We subclass it and
inject three guardrails in :meth:`execute`:

1. **cwd confinement** - the working directory is pinned to ``WORKSPACE_ROOT``
   and ``cd``/``Set-Location`` targets outside it are refused.
2. **destructive command interception** - commands matching known destructive
   patterns, or writes into protected research directories, are refused before
   execution. The refusal is returned to the model as an ordinary tool error so
   it can adapt instead of crashing.
3. **audit logging** - every accepted and refused command is appended to
   ``logs/shell_audit.jsonl``.

Platform note: deepagents' ``LocalShellBackend`` calls ``subprocess.run(cmd,
shell=True)``, which on Windows uses ``cmd.exe``. We therefore build the
PowerShell invocation ourselves and force ``shell=False`` so that PowerShell -
not cmd.exe - interprets the command string. That gives the agent a consistent
PowerShell semantics on every platform.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from deepagents.backends import LocalShellBackend
from deepagents.backends.protocol import ExecuteResponse

from core import config


# --------------------------------------------------------------------------
# Guardrail checks (pure functions, unit-testable)
# --------------------------------------------------------------------------
WRITE_VERBS = (
    "rm ", "rm-", "del ", "erase ", "remove-item", "rmdir", "rd ",
    "move-item", "mv ", "set-content", "out-file", "new-item",
    "rename-item", "ren ", "sc.exe", "sc ", "attrib ",
    "copy-item", "cp ", "xcopy", "robocopy", "tar ", "expand-archive",
    "invoke-webrequest -outfile", "iwr -outfile", "curl -o", "wget -o",
)

# Code-execution flags: `python -c "...shutil.rmtree(...)"` writes files without
# ever naming a write verb, so any command that embeds an interpreter inline is
# treated as potentially side-effecting when it mentions a protected path.
CODE_EXEC_PATTERNS = (
    "python -c", "python3 -c", "py -c", "python -m ", "-exec ", "invoke-expression",
    "iex ", "powershell ", "pwsh ", "node -e", "perl -e", "ruby -e", "os.remove",
    "os.rmdir", "shutil.rmtree", "open(", "unlink", "rmtree", "unlink(", "rename(",
)

READONLY_SUBCOMMANDS = (
    "dir", "ls", "get-childitem", "gci", "cat", "type", "get-content", "gc",
    "select-string", "sls", "where", "python", "py", "sqlite3", "echo",
    "write-output", "pwd", "get-location", "gl", "measure-object",
    "sort-object", "select-object", "convertto-json", "head", "tail", "more",
    "cd", "set-location", "sl", "push-location", "pop-location", "pushd", "popd",
)


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", str(text).strip().lower())


def is_within(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except (ValueError, OSError):
        return False


# Path prefixes the model invents that have no meaning in this workspace.
# Writing to them used to "succeed" while the file landed somewhere the shell
# could not see, which sent the model into a retry loop.
REJECTED_PATH_PREFIXES = ("/workspace/", "/tmp/", "/var/tmp/", "/home/", "/root/")


def _bad_file_path(file_path: str) -> Optional[str]:
    """Return an actionable error when a file path uses a fake Unix prefix."""
    text = str(file_path or "").replace("\\", "/")
    lowered = text.lower()
    for prefix in REJECTED_PATH_PREFIXES:
        if lowered == prefix.rstrip("/") or lowered.startswith(prefix):
            rel = text[len(prefix) - 1:].lstrip("/") or "(file)"
            return (
                f"Rejected path '{file_path}': '{prefix}' has no meaning in this "
                f"workspace. Use a workspace-relative path instead, e.g. "
                f"'{rel}'. The shell runs with its working directory at the "
                "project root, so a path that is written here must also be "
                "runnable from there."
            )
    return None


def anchor_to_workspace(file_path: str, root: Path) -> Path:
    """Resolve a model-supplied path to a real path inside the workspace.

    With ``virtual_mode=False`` a leading "/" means "root of the current drive"
    on Windows, so "/.run/scratch/x.py" would land in ``D:\\.run\\scratch`` -
    outside the project. Treat a leading separator as "workspace root" instead,
    so the file the model writes and the shell command it then runs (cwd=root)
    agree on the same location.
    """
    text = str(file_path or "")
    if text.startswith(("/", "\\")):
        stripped = text.lstrip("/\\")
        return (root / stripped) if stripped else root
    return root / text


def check_blocked_patterns(command: str) -> Optional[str]:
    normalised = _norm(command)
    for pattern in config.BLOCKED_COMMAND_PATTERNS:
        if pattern in normalised:
            return (
                f"Blocked: the command matches the destructive pattern '{pattern}'. "
                "This operation is not permitted. Choose a different approach."
            )
    return None


def check_protected_paths(command: str) -> Optional[str]:
    """Refuse commands that could modify a protected research path.

    The check is deliberately conservative: a protected path is refused when the
    command contains a write verb OR embeds code execution (``python -c``,
    ``shutil.rmtree``, ``open(...)``, ...). That closes the obvious bypass where
    a Python one-liner writes a file without using a shell write verb.

    This is a heuristic, not a sandbox. It cannot prove what arbitrary executed
    code will do; see the README's "Security model" section.
    """
    normalised = _norm(command)
    writes = any(verb in normalised for verb in WRITE_VERBS)
    code_exec = any(pattern in normalised for pattern in CODE_EXEC_PATTERNS)
    if not (writes or code_exec):
        return None
    for marker in config.PROTECTED_PATH_MARKERS:
        if _norm(marker) in normalised:
            return (
                f"Blocked: '{marker}' is part of the source research workspace and "
                "is read-only for this agent. Do not modify or delete it."
            )
    return None


def check_cwd_escape(command: str, cwd: Path, root: Path) -> Optional[str]:
    """Refuse `cd`/`Set-Location`/`Push-Location` targets outside the workspace.

    Only *directory changes* are policed here; absolute paths inside other
    arguments are handled by :func:`check_protected_paths`. cmd.exe's `cd /d`
    and `chdir /d` flags are stripped first: `/d` is a switch, not a path, and
    treating it as one produced a confusing "outside the workspace" refusal
    that the model then kept retrying.
    """
    normalised = _norm(command)
    match = re.search(
        r"(?:^|[;&|]\s*)(?:cd|chdir|set-location|sl|push-location)\s+"
        r"(?P<body>\"[^\"]+\"|'[^']+'|[^\s;&|]+)",
        normalised,
    )
    if not match:
        return None

    target = match.group("body").strip("\"'")
    # cmd.exe switches: cd /d <path>, chdir /d <path>. Drop leading switches.
    while target.startswith("/") and target[1:2].isalpha() and len(target) == 2:
        target = ""
        break
    if not target:
        # `cd /d` with the path as the next token.
        rest = normalised[match.end():].strip()
        token = re.match(r"\"[^\"]+\"|'[^']+'|[^\s;&|]+", rest)
        target = token.group(0).strip("\"'") if token else ""
    if not target:
        return None

    target = os.path.expandvars(os.path.expanduser(target))
    candidate = Path(target)
    if not candidate.is_absolute():
        candidate = cwd / candidate
    if is_within(candidate, root):
        return None
    return (
        f"Blocked: '{target}' is outside the permitted workspace "
        f"({root}). The shell working directory must stay inside the workspace."
    )


def check_restricted_mode(command: str) -> Optional[str]:
    if config.SHELL_MODE != "restricted":
        return None
    normalised = _norm(command)
    first = normalised.split()[0] if normalised.split() else ""
    if first in READONLY_SUBCOMMANDS:
        return None
    return (
        "Blocked: restricted shell mode permits only read-only discovery and "
        "python/sqlite query commands. Set SHELL_MODE=full in .env to lift this."
    )


# --------------------------------------------------------------------------
# Audit
# --------------------------------------------------------------------------
def write_audit(entry: dict[str, Any]) -> None:
    record = {"ts": datetime.now(timezone.utc).isoformat(), **entry}
    try:
        config.AUDIT_LOG.parent.mkdir(parents=True, exist_ok=True)
        with config.AUDIT_LOG.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError:
        pass  # auditing must never break execution


# --------------------------------------------------------------------------
# Backend
# --------------------------------------------------------------------------
class GuardedShellBackend(LocalShellBackend):
    """LocalShellBackend with cwd confinement, command blocking and auditing."""

    def __init__(
        self,
        root_dir: str | Path | None = None,
        *,
        timeout: int | None = None,
        max_output_bytes: int | None = None,
        on_event: Optional[Callable[[dict[str, Any]], None]] = None,
    ) -> None:
        self.root = Path(root_dir or config.WORKSPACE_ROOT).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        super().__init__(
            root_dir=self.root,
            # virtual_mode=False: file paths and shell paths must mean the SAME
            # thing. With virtual_mode=True, "/workspace/x.py" is treated as a
            # literal subdirectory ("root/workspace/x.py") while the shell still
            # runs with cwd=root, so a script "written OK" is invisible to the
            # command that runs it. The model then retries with new names until
            # it exhausts the recursion limit.
            virtual_mode=False,
            timeout=timeout or config.SHELL_TIMEOUT_SECONDS,
            max_output_bytes=max_output_bytes or (config.SHELL_MAX_OUTPUT_CHARS * 4),
            inherit_env=True,
        )
        self.on_event = on_event

    # -- emitting ---------------------------------------------------------
    def _emit(self, event: dict[str, Any]) -> None:
        if callable(self.on_event):
            try:
                self.on_event(event)
            except Exception:
                pass

    # -- file operations --------------------------------------------------
    def _resolve_file_path(self, file_path: str) -> tuple[str, Optional[str]]:
        """Normalise a model-supplied path; return (usable_path, error)."""
        problem = _bad_file_path(file_path)
        if problem:
            return file_path, problem
        return str(anchor_to_workspace(file_path, self.root)), None

    def write(self, file_path: str, content: str, **kwargs):  # noqa: ANN001
        """Write a file, keeping file paths and shell paths in agreement.

        The model occasionally writes to a Unix-ish path ("/workspace/x.py",
        "/tmp/x.py"). Those are not meaningful here and previously created a
        stray tree the shell could not see. Such paths are refused with an
        actionable message instead of silently landing somewhere else.
        """
        from deepagents.backends.protocol import WriteResult

        target, problem = self._resolve_file_path(file_path)
        if problem:
            return WriteResult(error=problem)
        return super().write(target, content, **kwargs)

    def edit(self, file_path: str, **kwargs):  # noqa: ANN001
        from deepagents.backends.protocol import EditResult

        target, problem = self._resolve_file_path(file_path)
        if problem:
            return EditResult(error=problem)
        return super().edit(target, **kwargs)

    # -- execution --------------------------------------------------------
    def execute(self, command: str, *, timeout: int | None = None) -> ExecuteResponse:
        if not command or not isinstance(command, str):
            return ExecuteResponse(
                output="Error: command must be a non-empty string.",
                exit_code=1,
                truncated=False,
            )

        started = time.time()
        effective_timeout = timeout if timeout is not None else self._default_timeout
        cwd = Path(str(self.cwd)).resolve()

        # ---- guardrail pass ----
        if not config.SHELL_ENABLED:
            refusal = (
                "Blocked: shell execution is disabled (SHELL_ENABLED=0). "
                "No command can run. Answer using the database tools instead."
            )
            write_audit({
                "event": "refused",
                "command": command,
                "cwd": str(cwd),
                "reason": refusal,
            })
            self._emit({"type": "shell_refused", "command": command, "reason": refusal})
            return ExecuteResponse(output=refusal, exit_code=126, truncated=False)

        refusal = (
            check_restricted_mode(command)
            or check_blocked_patterns(command)
            or check_protected_paths(command)
            or check_cwd_escape(command, cwd, self.root)
        )
        if refusal:
            write_audit({
                "event": "refused",
                "command": command,
                "cwd": str(cwd),
                "reason": refusal,
            })
            self._emit({
                "type": "shell_refused",
                "command": command,
                "reason": refusal,
            })
            return ExecuteResponse(output=refusal, exit_code=126, truncated=False)

        # ---- execute via PowerShell ----
        self._emit({"type": "shell_start", "command": command, "cwd": str(cwd)})
        try:
            proc = subprocess.run(  # noqa: S603
                [
                    "powershell", "-NoLogo", "-NoProfile", "-NonInteractive",
                    "-ExecutionPolicy", "Bypass", "-Command", command,
                ],
                check=False,
                shell=False,
                capture_output=True,
                stdin=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=effective_timeout,
                env=os.environ.copy(),
                cwd=str(cwd),
                start_new_session=(sys.platform != "win32"),
            )
            parts: list[str] = []
            if proc.stdout:
                parts.append(proc.stdout)
            if proc.stderr:
                parts.extend(f"[stderr] {line}" for line in proc.stderr.strip().split("\n"))
            output = "\n".join(parts) if parts else "<no output>"
            exit_code = proc.returncode
        except subprocess.TimeoutExpired:
            output = f"Command timed out after {effective_timeout}s."
            exit_code = 124
        except FileNotFoundError:
            output = "powershell executable not found on this system."
            exit_code = 127
        except Exception as exc:  # pragma: no cover
            output = f"Execution failed: {exc}"
            exit_code = 1

        truncated = False
        encoded = output.encode("utf-8")
        if len(encoded) > self._max_output_bytes:
            output = encoded[: self._max_output_bytes].decode("utf-8", errors="ignore")
            output += f"\n\n... output truncated at {self._max_output_bytes} bytes."
            truncated = True

        if exit_code not in (0, None):
            output = f"{output.rstrip()}\n\nExit code: {exit_code}"

        duration_ms = int((time.time() - started) * 1000)
        write_audit({
            "event": "executed",
            "command": command,
            "cwd": str(cwd),
            "exit_code": exit_code,
            "duration_ms": duration_ms,
            "output_chars": len(output),
        })
        self._emit({
            "type": "shell_result",
            "command": command,
            "exit_code": exit_code,
            "duration_ms": duration_ms,
            "output": output[:6000],
        })
        return ExecuteResponse(output=output, exit_code=exit_code, truncated=truncated)


def workspace_summary() -> dict[str, Any]:
    """Describe the environment so the UI/model can state its own limits."""
    return {
        "workspace_root": str(config.WORKSPACE_ROOT),
        "shell_mode": config.SHELL_MODE,
        "shell_enabled": config.SHELL_ENABLED,
        "database": str(config.DB_PATH),
        "database_exists": config.DB_PATH.exists(),
        "timeout_seconds": config.SHELL_TIMEOUT_SECONDS,
        "protected_markers": list(config.PROTECTED_PATH_MARKERS),
    }
