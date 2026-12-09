# -*- coding: utf-8 -*-
"""A single general-purpose subagent whose capabilities are granted per task.

Design
------
The main agent delegates with ``task(subagent_type="worker", description=...)``.
The description carries a small grant header:

    GRANT: inspect, sql
    DENY:  shell

    TASK: ...

The worker has exactly one tool, :func:`run_worker_step`, which dispatches by
``action``. Every action is checked against the grant parsed from the current
task, so a capability the main agent did not hand over is refused with a clear
reason instead of silently running.

This keeps one universal worker (nothing task-specific is hard-coded) while the
main agent stays in charge of what that worker may touch.
"""
from __future__ import annotations

import contextvars
import json
import re
from typing import Any

from river import db_tools

# --------------------------------------------------------------------------
# Capability registry
# --------------------------------------------------------------------------
CAPABILITIES: dict[str, str] = {
    "inspect": "Read-only database introspection: list_reaches, describe_schema, sample_rows.",
    "sql": "Run a single read-only SELECT/WITH query against the database.",
    "shell": "Run a PowerShell command (full local shell, guardrailed).",
    "python": "Run a short Python snippet in the workspace for computation.",
}

DEFAULT_GRANT = ("inspect",)


# --------------------------------------------------------------------------
# Grant resolution
# --------------------------------------------------------------------------
# Authoritative grant for the worker that is executing right now.
#
# This is a contextvar set by `worker_runtime.bound_grant(...)` at the exact
# moment deepagents invokes the subagent, in the SAME asyncio task that later
# runs the worker's tool calls. Context propagation therefore makes the grant
# travel with the delegation, and it is not something the model can influence
# by rewording the task text.
#
# It is deliberately EMPTY by default: a worker with no bound grant gets no
# capabilities at all. Anything else would turn a missing binding into silent
# privilege escalation.
_bound_grant: contextvars.ContextVar[tuple[str, ...]] = contextvars.ContextVar(
    "worker_bound_grant", default=()
)

# Kept for backwards compatibility with callers that built the agent eagerly
# (agent.build_agent). It seeds nothing at runtime - see bind_grant below.
_current_grant: contextvars.ContextVar[tuple[str, ...]] = contextvars.ContextVar(
    "worker_grant", default=()
)


def bind_grant(caps: tuple[str, ...]):
    """Bind the grant for the worker about to run. Returns a reset token."""
    return _bound_grant.set(tuple(caps))


def reset_backend_grant(token) -> None:
    _bound_grant.reset(token)


def grants_from_description(description: str) -> tuple[str, ...]:
    """Parse the GRANT header of a delegation description.

    This is the *intent* expressed by the main agent. It is used once, by the
    dispatcher, and the result is then bound into the execution context - never
    re-read from the model's conversation.
    """
    return parse_grant(description)


def resolve_worker_grant() -> tuple[str, ...]:
    """Grant for the worker currently executing.

    Only the dispatcher-bound value counts. There is intentionally no fallback
    to DEFAULT_GRANT here: an unbound worker must be inert.
    """
    return _bound_grant.get()


def parse_grant(description: str) -> tuple[str, ...]:
    """Extract granted capabilities from a task description.

    Recognises ``GRANT: a, b`` (and the Chinese 授予能力) plus ``DENY:`` entries.
    Falls back to DEFAULT_GRANT when no header is present.
    """
    text = str(description or "")
    granted: list[str] = []
    denied: list[str] = []

    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        lowered = stripped.lower()

        if lowered.startswith(("grant:", "grant :", "授予能力:", "授予能力：", "允许:", "允许：")):
            granted.extend(_split_caps(stripped.split(":", 1)[-1] if ":" in stripped else stripped.split("：", 1)[-1]))
        elif lowered.startswith(("deny:", "deny :", "禁止:", "禁止：")):
            denied.extend(_split_caps(stripped.split(":", 1)[-1] if ":" in stripped else stripped.split("：", 1)[-1]))

    caps = granted if granted else list(DEFAULT_GRANT)
    return tuple(c for c in dict.fromkeys(caps) if c in CAPABILITIES and c not in denied)


def _split_caps(raw: str) -> list[str]:
    parts = re.split(r"[,\s，、]+", raw)
    return [p.strip().lower() for p in parts if p.strip()]


def set_grant(caps: tuple[str, ...]):
    """Deprecated no-op shim retained for older callers (agent.build_agent).

    Runtime authorisation uses `bind_grant`; setting this var does not grant
    anything.
    """
    return _current_grant.set(caps)


def set_active_grant(caps: tuple[str, ...]):
    """Alias of `bind_grant`, kept so existing imports keep working."""
    return bind_grant(caps)


def reset_active_grant(token) -> None:
    reset_backend_grant(token)


def reset_grant(token) -> None:
    _current_grant.reset(token)


def current_grant() -> tuple[str, ...]:
    return resolve_worker_grant()


# --------------------------------------------------------------------------
# The single worker tool
# --------------------------------------------------------------------------
def build_worker_tool(shell_runner=None):
    """Create the worker's only tool: a capability-gated action dispatcher.

    ``shell_runner`` is a callable ``(command: str) -> str`` supplied by the
    backend so the worker can share the same guardrailed shell as the parent.

    The granted capability set is discovered from whatever the worker's own
    message history reveals about the delegation, falling back to the context
    var set by the parent.
    """
    from langchain_core.tools import tool

    try:
        from langchain.tools import ToolRuntime
    except ImportError:  # pragma: no cover - fallback for older layouts
        ToolRuntime = None  # type: ignore[assignment]

    @tool
    def run_worker_step(action: str, params: str = "{}", runtime: Any = None) -> str:
        """Perform one capability-gated step for the delegated task.

        Only actions granted by your delegating agent are available. If an action
        is refused, do not retry it - report the refusal back instead.

        Args:
            action: One of:
                - "resolve_reach"   (needs `inspect`) - map a Chinese/romanised river
                                       name to its exact database spelling;
                                       params: {"name": "蕰藻浜"}
                - "list_reaches"    (needs `inspect`) - every reach name with exact case
                - "describe_schema"(needs `inspect`) - views, columns, row counts, date coverage
                - "sample_rows"     (needs `inspect`) - real rows from a view; params:
                                       {"view": "v_nh_daily", "limit": 3, "where": "reach_name='x'"}
                - "run_sql"         (needs `sql`)     - single read-only SELECT; params: {"sql": "..."}
                - "run_shell"       (needs `shell`)   - PowerShell command; params: {"command": "..."}
                - "run_python"      (needs `python`)  - short Python snippet; params: {"code": "..."}
            params: JSON object string with the arguments for the chosen action.

        Returns:
            JSON string: {"ok": true, ...} on success, or
            {"ok": false, "error": "..."} on failure. Read `error` before retrying.
        """
        try:
            args: dict[str, Any] = json.loads(params) if params and params.strip() else {}
            if not isinstance(args, dict):
                return _err("`params` must be a JSON object")
        except json.JSONDecodeError as exc:
            return _err(f"`params` is not valid JSON: {exc}")

        required = _ACTION_REQUIREMENT.get(action.strip().lower())
        if required is None:
            return _err(
                f"unknown action '{action}'. "
                f"Available: {', '.join(sorted(_ACTION_REQUIREMENT))}"
            )

        grant = _grant_for_runtime(runtime)
        if required not in grant:
            return _err(
                f"action '{action}' needs the '{required}' capability, "
                f"but this task only granted: {', '.join(grant) or '(none)'}. "
                "Report this limitation instead of retrying."
            )

        key = action.strip().lower()
        try:
            if key == "list_reaches":
                return _ok(db_tools.list_reaches())
            if key == "describe_schema":
                return _ok(db_tools.describe_schema())
            if key == "resolve_reach":
                return _ok(db_tools.resolve_reach(str(args.get("name") or "")))
            if key == "sample_rows":
                return _ok(
                    db_tools.sample_rows(
                        view=str(args.get("view") or "v_nh_daily"),
                        limit=int(args.get("limit") or 3),
                        where=args.get("where"),
                    )
                )
            if key == "run_sql":
                return _ok(
                    db_tools.run_readonly_sql(
                        str(args.get("sql") or ""),
                        limit=int(args.get("limit") or 200),
                    )
                )
            if key == "run_shell":
                if shell_runner is None:
                    return _err("shell capability is not wired up on this worker")
                return _ok({
                    "command": args.get("command", ""),
                    "output": shell_runner(str(args.get("command") or "")),
                })
            if key == "run_python":
                if shell_runner is None:
                    return _err("python capability is not wired up on this worker")
                code = str(args.get("code") or "")
                if not code.strip():
                    return _err("`code` is empty")
                return _ok({"output": shell_runner(f'python -X utf8 -c "{code}"')})
        except Exception as exc:  # noqa: BLE001
            return _err(f"action '{action}' failed: {exc}")

        return _err(f"unhandled action '{action}'")

    return run_worker_step


def _grant_for_runtime(runtime) -> tuple[str, ...]:
    """Resolve the grant for the current worker execution.

    The dispatcher-bound contextvar is the ONLY source. The worker's own
    message history is never consulted: that text is model-produced and can be
    reworded, so trusting it would make the capability gate advisory.
    """
    return resolve_worker_grant()


_ACTION_REQUIREMENT = {
    "list_reaches": "inspect",
    "describe_schema": "inspect",
    "sample_rows": "inspect",
    "resolve_reach": "inspect",
    "run_sql": "sql",
    "run_shell": "shell",
    "run_python": "python",
}


def _ok(payload: Any) -> str:
    return json.dumps({"ok": True, "result": payload}, ensure_ascii=False, default=str)


def _err(message: str) -> str:
    return json.dumps({"ok": False, "error": message}, ensure_ascii=False)


# --------------------------------------------------------------------------
# System prompt
# --------------------------------------------------------------------------
WORKER_SYSTEM_PROMPT = """You are the `worker` subagent. You execute ONE delegated task
and report back. You are not talking to the end user - the main agent is.

# How you work

You have a single tool, `run_worker_step(action, params)`. Capabilities are
granted per task; calling an action you were not granted is refused with an
explanation. Never retry a refused action, and never try to work around a refusal.

Granted capabilities for this task are stated at the top of your task
description (look for `GRANT:` / `授予能力:`).

# Capability map

- `inspect`  -> resolve_reach, list_reaches, describe_schema, sample_rows  (read-only discovery)
- `sql`      -> run_sql (one read-only SELECT)
- `shell`    -> run_shell (PowerShell command)
- `python`   -> run_python (short snippet)

# Method

1. **If the task involves a named river, call `resolve_reach` first.** This is your
   highest-value action: it maps Chinese names like 蕰藻浜 and romanised guesses to
   the EXACT stored identifier. A wrong spelling returns zero rows with no error,
   so resolving the name before querying saves whole rounds of wasted work.
2. If you are still unsure what exists, use `list_reaches` / `describe_schema`
   rather than guessing.
3. River reach names must match EXACTLY, including case. Some are uppercase
   (e.g. `WENZAOBANG`). Always confirm with resolve_reach or list_reaches before
   concluding that data is missing.
4. Data covers roughly 2021-01-02 to 2023-12-01. Do not assume the requested
   window is fully covered; check it.
5. Query the views (`v_nh_daily`, `v_reach_daily`, `v_network_daily`), not the
   raw `nh_daily` table.
6. When a query returns nothing, your FIRST hypothesis should be a wrong name
   spelling or a wrong column, not missing data. Verify, then report.
7. If you write files, put them under `.run/scratch/` — never in the project root.

# Reporting

Return a short, factual report containing:
- what you actually checked and the commands/queries you ran
- the concrete numbers or rows you found
- anything you could not do because the capability was not granted
- if the task could not be completed, say exactly why

Do not describe images or produce charts. Do not invent values.
"""
