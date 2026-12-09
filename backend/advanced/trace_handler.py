# -*- coding: utf-8 -*-
"""LangChain callback handler that turns agent internals into UI events.

deepagents runs subagents through ``subagent.ainvoke(...)``, which does not emit
to the parent's ``astream``. However the parent's callbacks *are* forwarded into
the subagent run (see deepagents/middleware/subagents.py). A callback handler is
therefore the one place that sees every LLM call and every tool call, for both
the main agent and the worker subagent.

The handler keeps a lightweight call stack so each event is tagged with:

  - ``agent``     : "main" | "worker"
  - ``depth``     : nesting depth (0 = main agent)
  - ``chain``     : human readable path, e.g. "main › worker"

Events are pushed through a plain callable supplied by agent.py, which forwards
them onto the SSE queue.
"""
from __future__ import annotations

import json
import re
import threading
import time
from typing import Any, Optional

try:
    from langchain_core.callbacks import BaseCallbackHandler
except ImportError:  # pragma: no cover
    class BaseCallbackHandler:  # type: ignore[no-redef]
        """Fallback stub if langchain_core is unavailable."""


MAX_TEXT = 4000


def _short(value: Any, limit: int = 800) -> str:
    try:
        if isinstance(value, str):
            text = value
        else:
            text = json.dumps(value, ensure_ascii=False, default=str)
    except Exception:  # noqa: BLE001
        text = str(value)
    text = text.strip()
    return text if len(text) <= limit else text[:limit] + "…"


def _extract_field(raw: str, field: str) -> str:
    """Pull `field='...'` or `"field": "..."` out of an unparsed args string.

    LangChain sometimes hands the tool input to callbacks as a repr of the
    argument dict instead of JSON, which ``json.loads`` rejects.
    """
    if not raw or field not in raw:
        return ""
    # JSON style
    match = re.search(rf'"{field}"\s*:\s*"((?:[^"\\]|\\.)*)"', raw, re.S)
    if match:
        try:
            return json.loads(f'"{match.group(1)}"')
        except json.JSONDecodeError:
            return match.group(1)
    # python repr style: field='...' or field="..."
    match = re.search(rf"{field}\s*=\s*(['\"])(.*?)\1", raw, re.S)
    if match:
        return match.group(2)
    return ""


class AgentTraceHandler(BaseCallbackHandler):
    """Emit UI events for LLM thinking, tool calls and subagent activity."""

    # LangChain requires these to be set
    raise_error = False
    run_inline = True

    def __init__(self, emit, max_text: int = MAX_TEXT, main_agent_name: str = "") -> None:
        super().__init__()
        self._emit = emit
        self._lock = threading.Lock()
        self._max_text = max_text
        self._main_agent_name = main_agent_name
        # run_id -> frame metadata
        self._frames: dict[str, dict[str, Any]] = {}
        # ordered stack of (run_id, agent_name) for nesting
        self._stack: list[tuple[str, str]] = []
        self._seq = 0
        self._started = time.time()
        # run_ids of `task` tool calls currently in flight -> their depth
        self._task_runs: dict[str, int] = {}
        # ordered delegation ids currently open, innermost last
        self._delegation_stack: list[str] = []
        self._delegation_seq = 0
        self.seen_agent_names: set[str] = set()

    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------
    def _next_seq(self) -> int:
        with self._lock:
            self._seq += 1
            return self._seq

    def _resolve_scope(self, parent_run_id: Optional[str], metadata: dict) -> tuple[str, int, str]:
        """Work out which agent a run belongs to.

        Two independent signals are combined:

        1. A ``task`` tool run in flight on the stack means everything beneath it
           belongs to the subagent it launched.
        2. ``metadata['lc_agent_name']`` names the agent; a value different from
           the main agent's name also indicates a subagent.
        """
        parent = self._frames.get(str(parent_run_id)) if parent_run_id else None

        agent_name = str(metadata.get("lc_agent_name") or "")
        if agent_name:
            self.seen_agent_names.add(agent_name)

        if parent is not None:
            base_agent = parent.get("agent", "main")
            base_depth = int(parent.get("depth", 0))
            base_chain = parent.get("chain", "main")
        else:
            base_agent, base_depth, base_chain = "main", 0, "main"

        # signal 1: inside a running `task` tool
        if any(rid in self._task_runs for rid, _ in self._stack):
            if base_agent != "worker":
                return "worker", max(base_depth, 1), (
                    base_chain if "worker" in base_chain else f"{base_chain} › worker"
                )

        # signal 2: a different lc_agent_name than the main agent's
        if (
            agent_name
            and self._main_agent_name
            and agent_name != self._main_agent_name
            and base_agent != "worker"
        ):
            return "worker", max(base_depth, 1), (
                base_chain if "worker" in base_chain else f"{base_chain} › worker"
            )

        return base_agent, base_depth, base_chain

    def _push(self, run_id: Any, agent: str, depth: int, chain: str, kind: str) -> None:
        self._frames[str(run_id)] = {
            "agent": agent,
            "depth": depth,
            "chain": chain,
            "kind": kind,
            "ts": time.time(),
        }
        self._stack.append((str(run_id), agent))

    def _pop(self, run_id: Any) -> Optional[dict[str, Any]]:
        frame = self._frames.pop(str(run_id), None)
        for index in range(len(self._stack) - 1, -1, -1):
            if self._stack[index][0] == str(run_id):
                self._stack.pop(index)
                break
        return frame

    def _send(self, event: dict[str, Any]) -> None:
        event.setdefault("seq", self._next_seq())
        event.setdefault("t", round(time.time() - self._started, 3))
        # Tag every worker-side event with the delegation it belongs to, so the
        # UI can group subagent traces by task.
        if event.get("agent") == "worker" and self._delegation_stack:
            event.setdefault("delegation_id", self._delegation_stack[-1])
        try:
            self._emit(event)
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------
    # chain / agent lifecycle
    # ------------------------------------------------------------------
    def on_chain_start(self, serialized, inputs, *, run_id, parent_run_id=None, **kwargs):
        name = ""
        if isinstance(serialized, dict):
            name = str(serialized.get("name") or serialized.get("id") or "")
        if not name:
            name = str(kwargs.get("name") or "")

        agent, depth, chain = self._resolve_scope(parent_run_id, kwargs.get("metadata") or {})

        # deepagents compiles each subagent as its own graph; the invocation tag
        # is the reliable signal that we have crossed into a subagent.
        tags = kwargs.get("tags") or []
        configurable = kwargs.get("metadata") or {}

        is_subagent = (
            "subagent" in str(tags).lower()
            or "subagent" in str(configurable.get("ls_agent_type", "")).lower()
        )
        if is_subagent or "SubAgent" in name or "subagent" in name.lower():
            depth += 1
            agent = "worker"
            chain = f"{chain} › worker"
            self._send({
                "type": "agent_start",
                "agent": agent,
                "depth": depth,
                "chain": chain,
                "name": name or "worker",
            })

        self._push(run_id, agent, depth, chain, "chain")

    def on_chain_end(self, outputs, *, run_id, parent_run_id=None, **kwargs):
        frame = self._pop(run_id)
        # Only the outermost worker chain (started directly under a `task` run)
        # signals the end of a delegation; inner chains are graph steps.
        if frame and frame.get("agent") == "worker" and parent_run_id is not None:
            parent = self._frames.get(str(parent_run_id))
            if parent and parent.get("kind") == "task":
                self._send({
                    "type": "agent_end",
                    "agent": "worker",
                    "depth": frame.get("depth", 1),
                    "chain": frame.get("chain", "main › worker"),
                })

    def on_chain_error(self, error, *, run_id, parent_run_id=None, **kwargs):
        frame = self._pop(run_id)
        if frame and frame.get("agent") == "worker" and parent_run_id is not None:
            parent = self._frames.get(str(parent_run_id))
            if parent and parent.get("kind") == "task":
                self._send({
                    "type": "agent_end",
                    "agent": "worker",
                    "depth": frame.get("depth", 1),
                    "chain": frame.get("chain", "main › worker"),
                    "error": str(error)[:300],
                })

    # ------------------------------------------------------------------
    # LLM: the "thinking" channel
    # ------------------------------------------------------------------
    def on_chat_model_start(self, serialized, messages, *, run_id, parent_run_id=None, **kwargs):
        agent, depth, chain = self._resolve_scope(parent_run_id, kwargs.get("metadata") or {})
        self._push(run_id, agent, depth, chain, "llm")
        self._send({
            "type": "thinking_start",
            "agent": agent,
            "depth": depth,
            "chain": chain,
            "model": (serialized or {}).get("name", "") if isinstance(serialized, dict) else "",
        })

    def on_llm_new_token(self, token, *, run_id, parent_run_id=None, **kwargs):
        """Accumulate streamed tokens; the UI gets one `thinking_token` per ~40 chars.

        Emitting every token floods the SSE channel (thousands of frames for a
        nested run) without adding useful information - the bubble is rendered
        from the accumulated text anyway.
        """
        frame = self._frames.get(str(run_id))
        if not frame:
            return
        buffer = frame.setdefault("token_buffer", "")
        buffer += str(token)
        if len(buffer) < 40:
            return
        frame["token_buffer"] = ""
        self._send({
            "type": "thinking_token",
            "agent": frame["agent"],
            "depth": frame["depth"],
            "chain": frame["chain"],
            "text": buffer,
        })

    def on_llm_end(self, response, *, run_id, parent_run_id=None, **kwargs):
        frame = self._pop(run_id)
        if not frame:
            return

        text = ""
        tool_calls: list[dict[str, Any]] = []
        usage: dict[str, Any] = {}
        try:
            generations = getattr(response, "generations", None) or []
            if generations and generations[0]:
                message = getattr(generations[0][0], "message", None)
                if message is not None:
                    content = getattr(message, "content", "")
                    if isinstance(content, str):
                        text = content
                    elif isinstance(content, list):
                        text = "".join(
                            str(block.get("text", "")) if isinstance(block, dict) else str(block)
                            for block in content
                        )
                    for call in getattr(message, "tool_calls", None) or []:
                        tool_calls.append({
                            "name": call.get("name", ""),
                            "args": call.get("args", {}),
                        })
        except Exception:  # noqa: BLE001
            pass

        try:
            llm_output = getattr(response, "llm_output", None) or {}
            usage = llm_output.get("token_usage") or {}
        except Exception:  # noqa: BLE001
            pass

        self._send({
            "type": "thinking_end",
            "agent": frame["agent"],
            "depth": frame["depth"],
            "chain": frame["chain"],
            "text": text[: self._max_text],
            "tool_calls": tool_calls,
            "usage": usage,
        })

    # ------------------------------------------------------------------
    # tools
    # ------------------------------------------------------------------
    def on_tool_start(self, serialized, input_str, *, run_id, parent_run_id=None, **kwargs):
        agent, depth, chain = self._resolve_scope(parent_run_id, kwargs.get("metadata") or {})
        name = ""
        if isinstance(serialized, dict):
            name = str(serialized.get("name") or "")
        name = name or str(kwargs.get("name") or "")

        try:
            args = json.loads(input_str) if isinstance(input_str, str) and input_str.strip().startswith(("{", "[")) else input_str
        except json.JSONDecodeError:
            args = input_str

        # A `task` tool run marks everything beneath it as subagent work.
        if name == "task":
            self._task_runs[str(run_id)] = depth
            description = ""
            subagent_type = ""
            if isinstance(args, dict):
                description = str(args.get("description") or "")
                subagent_type = str(args.get("subagent_type") or "")
            if not description:
                # input_str may be a repr of the call args rather than JSON
                description = _extract_field(str(input_str or ""), "description")
            if not subagent_type:
                subagent_type = _extract_field(str(input_str or ""), "subagent_type")
            if not description:
                # last resort: whatever the raw input was, use it as the task text
                description = str(input_str or "")[:1500]

            self._delegation_seq += 1
            delegation_id = f"d{self._delegation_seq}"
            self._delegation_stack.append(delegation_id)

            # Register the delegation frame BEFORE emitting, so nested events
            # attribute to this delegation rather than its parent.
            self._push(run_id, agent, depth, chain, "task")
            self._frames[str(run_id)]["delegation_id"] = delegation_id

            self._send({
                "type": "delegation_start",
                "agent": agent,
                "depth": depth,
                "chain": chain,
                "subagent": subagent_type or "worker",
                "task": description[:1500],
                "delegation_id": delegation_id,
            })
            return

        self._push(run_id, agent, depth, chain, "tool")
        self._send({
            "type": "tool_start",
            "agent": agent,
            "depth": depth,
            "chain": chain,
            "name": name,
            "args": args if isinstance(args, (dict, list, str)) else str(args),
        })

    def on_tool_end(self, output, *, run_id, parent_run_id=None, **kwargs):
        frame = self._pop(run_id)
        if not frame:
            return
        text = output if isinstance(output, str) else str(output)

        if frame.get("kind") == "task":
            self._task_runs.pop(str(run_id), None)
            delegation_id = frame.get("delegation_id")
            if delegation_id and delegation_id in self._delegation_stack:
                self._delegation_stack.remove(delegation_id)
            self._send({
                "type": "delegation_end",
                "agent": frame["agent"],
                "depth": frame["depth"],
                "chain": frame["chain"],
                "output": text[: self._max_text],
                "delegation_id": delegation_id,
            })
            return

        self._send({
            "type": "tool_end",
            "agent": frame["agent"],
            "depth": frame["depth"],
            "chain": frame["chain"],
            "output": text[: self._max_text],
        })

    def on_tool_error(self, error, *, run_id, parent_run_id=None, **kwargs):
        frame = self._pop(run_id)
        if not frame:
            return
        self._send({
            "type": "tool_error",
            "agent": frame["agent"],
            "depth": frame["depth"],
            "chain": frame["chain"],
            "error": str(error)[:1000],
        })
