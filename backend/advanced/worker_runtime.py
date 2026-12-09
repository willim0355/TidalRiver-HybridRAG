# -*- coding: utf-8 -*-
"""Bind the per-delegation grant into the worker's execution context.

Why this module exists
----------------------
`worker.py` decides which capabilities a subagent action needs, but that gate
is only meaningful if the grant it checks against cannot be forged. The
delegation description is model-produced text, so parsing the grant out of it
at *consumption* time (the old behaviour) made the whole capability system
advisory: the worker's own history was searched for a ``GRANT:`` line, and a
missing header silently fell back to a default.

This module closes that gap by binding the grant at *dispatch* time. It is a
LangChain agent middleware wrapping the ``task`` tool call:

    main agent calls task(description="GRANT: inspect, sql ...")
        -> grant parsed from the description
        -> pushed into a contextvar for the duration of the subagent run
        -> worker's run_worker_step checks that contextvar
        -> contextvar popped when the subagent returns

Because ``SubAgentMiddleware`` invokes the subagent inline (``await
subagent.ainvoke(...)``) in the same asyncio task, the contextvar propagates
to every tool call the worker makes. Concurrent delegations each get their own
copy and cannot observe each other's grants.

A worker that was somehow invoked without going through this middleware has no
bound grant, and therefore no capabilities at all - fail closed.
"""
from __future__ import annotations

from typing import Any

from . import worker


def _description_from(request: Any) -> str:
    """Read the delegation description out of a tool-call request."""
    call = getattr(request, "tool_call", None) or {}
    args = call.get("args") if isinstance(call, dict) else None
    if isinstance(args, dict):
        return str(args.get("description") or "")
    return ""


def _bind(request: Any):
    caps = worker.grants_from_description(_description_from(request))
    return worker.bind_grant(caps)


def build_grant_middleware():
    """Return the middleware that binds grants around ``task`` calls.

    One middleware instance must define BOTH hooks. langchain's agent factory
    collects every middleware that defines either ``wrap_tool_call`` or
    ``awrap_tool_call`` and then calls the matching hook on each of them: the
    async chain calls ``m.awrap_tool_call`` on every collected middleware and
    vice versa. Registering separate sync-only and async-only middlewares
    therefore fails with "Asynchronous implementation of awrap_tool_call is not
    available", because the async chain reaches the sync-only one and hits the
    base-class stub.

    Usage: agent registers this single middleware.
    """
    from langchain.agents.middleware import AgentMiddleware

    class GrantBinder(AgentMiddleware):
        """Binds the delegation's GRANT into the worker's context, sync + async."""

        name = "grant_binder"

        def _is_task(self, request) -> bool:  # noqa: ANN001
            tool = getattr(request, "tool", None)
            return tool is not None and getattr(tool, "name", "") == "task"

        def wrap_tool_call(self, request, handler):  # noqa: ANN001
            if not self._is_task(request):
                return handler(request)
            token = _bind(request)
            try:
                return handler(request)
            finally:
                worker.reset_backend_grant(token)

        async def awrap_tool_call(self, request, handler):  # noqa: ANN001
            if not self._is_task(request):
                return await handler(request)
            token = _bind(request)
            try:
                return await handler(request)
            finally:
                worker.reset_backend_grant(token)

    return GrantBinder()


def install(agent) -> bool:
    """Report whether a `task` tool exists on a built agent.

    Kept for compatibility with agent.build_agent's startup warning; the actual
    binding happens through the middleware, so this only verifies the tool is
    present. Tools live on the ``tools`` PregelNode's bound ``ToolNode``
    (``node.bound.tools_by_name``).
    """
    nodes = getattr(agent, "nodes", None) or {}
    for name, node in nodes.items():
        if not (isinstance(name, str) and "tool" in name.lower()):
            continue
        for holder in (node, getattr(node, "bound", None)):
            by_name = getattr(holder, "tools_by_name", None)
            if isinstance(by_name, dict) and "task" in by_name:
                return True
    return False
