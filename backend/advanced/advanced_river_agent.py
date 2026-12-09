# -*- coding: utf-8 -*-
"""Assemble the DeepAgents agent in front of the guarded PowerShell backend."""
from __future__ import annotations

import asyncio
import json
import re
import threading
from typing import Any, AsyncGenerator, Optional

from langchain_openai import ChatOpenAI

from core import config
from . import sandbox_prompt
from .shell_backend import GuardedShellBackend, workspace_summary

try:
    from deepagents import create_deep_agent
except ImportError as exc:  # pragma: no cover
    raise ImportError(
        "deepagents is not installed. Run: python backend/install_deps.py"
    ) from exc


# --------------------------------------------------------------------------
# Tool description overrides
# --------------------------------------------------------------------------
EXECUTE_TOOL_DESCRIPTION = """Executes a shell command on THIS Windows machine and returns \
combined stdout/stderr with the exit code (truncated if very large).

Environment:
- The shell is **PowerShell** (`powershell -NoProfile -Command "<command>"`), NOT cmd.exe.
- You are running on the real host, not in an isolated sandbox. Your working directory is
  locked to the project workspace; `cd` outside it is refused.
- Destructive commands (disk formatting, system shutdown, ...) and writes into the
  research source directories are refused before execution.

Constraints:
- Windows paths use backslashes; quote paths containing spaces.
- Prefer absolute paths inside the workspace and avoid `cd` so the working directory stays stable.
- Chain commands with ';' (PowerShell), not '&&' (that is cmd.exe syntax and will fail).
- Do not use newlines except inside quoted strings.
- **Avoid nested quoting.** For anything beyond a one-liner, use `write_file` to save a
  .py script and then run `python -X utf8 script.py`. Nested quotes break PowerShell parsing.
- Query the SQLite database with Python (`sqlite3`) or the `sqlite3` CLI; no other data
  access path exists.
- Use `read_file` rather than cat/head/tail. Use `glob` to find files and `grep` to search
  their contents instead of shell equivalents.
"""


def _apply_tool_description_overrides() -> None:
    """Replace deepagents' misleading 'isolated sandbox' wording for `execute`.

    deepagents describes `execute` as running in an isolated sandbox, which is not
    true here: it runs PowerShell on the host with guardrails. An inaccurate
    description makes the model misjudge its environment, so patch the module-level
    constants before the middleware builds the tool.
    """
    try:
        from deepagents.middleware import filesystem as _fs
    except ImportError:  # pragma: no cover
        return

    for attr in (
        "EXECUTE_TOOL_DESCRIPTION",
        "_EXECUTE_TOOL_DESCRIPTION_WITH_SEARCH",
        "_EXECUTE_TOOL_DESCRIPTION_WITH_GREP_ONLY",
        "_EXECUTE_TOOL_DESCRIPTION_WITH_GLOB_ONLY",
        "_EXECUTE_TOOL_DESCRIPTION_WITHOUT_SEARCH",
    ):
        if hasattr(_fs, attr):
            setattr(_fs, attr, EXECUTE_TOOL_DESCRIPTION)


_apply_tool_description_overrides()


# --------------------------------------------------------------------------
# Tools
# --------------------------------------------------------------------------
def _make_network_map_tool():
    """Return a LangChain tool that renders the river network from the database."""
    from langchain_core.tools import tool

    @tool
    def draw_river_network(
        title: str = "河网示意图",
        reaches: str = "",
        highlight_reaches: str = "",
        show_gridpoints: bool = False,
        context: bool = False,
    ) -> str:
        """Draw a river-network map as an SVG sketch, read live from the database.

        Two modes:

        - **Whole area** (default, ``reaches`` empty): draws all 42 reaches of the
          study area. Use for 河网/片区/整个河网 requests.
        - **Single reach / sub-network** (``reaches`` set): draws ONLY the named
          reaches and zooms the canvas to their own extent, so one river fills the
          figure. Use for 某条河道 / a single river requests.

        Args:
            title: Caption shown on the figure.
            reaches: Comma separated reach names to draw and zoom into,
                e.g. "taopuhe" or "taopuhe,fengcuntang". Leave empty for the whole area.
            highlight_reaches: Comma separated reach names to colour red in
                whole-area mode (emphasis without zooming).
            show_gridpoints: Draw monitoring points as dots (scoped to the
                selected reaches when ``reaches`` is set).
            context: With ``reaches`` set, also draw the rest of the network
                faintly in grey so the target can be located spatially.
        """
        from river import network_map

        def _split(value: str) -> list[str]:
            return [
                n.strip() for n in str(value or "").replace("，", ",").split(",") if n.strip()
            ]

        focus = _split(reaches)
        emphasis = _split(highlight_reaches)

        svg = network_map.render_network_svg(
            title=title or None,
            highlight_reaches=emphasis,
            reaches=focus,
            show_gridpoints=bool(show_gridpoints),
            context=bool(context),
        )

        payload: dict[str, Any] = {
            "kind": "svg",
            "svg": svg,
            "scope": "reaches" if focus else "network",
            "highlighted": emphasis,
        }

        if focus:
            details = [d for d in (network_map.reach_detail(n) for n in focus) if d]
            payload["reaches_drawn"] = [d["reach"] for d in details]
            payload["reach_details"] = details
            missing = [n for n in focus if not any(d["reach"].lower() == n.lower() for d in details)]
            if missing:
                payload["unknown_reaches"] = missing
                payload["available_reaches"] = network_map.list_reach_names()
        else:
            payload["summary"] = network_map.network_summary()

        return json.dumps(payload, ensure_ascii=False)

    return draw_river_network


def _make_chart_tool():
    """Return a LangChain tool that renders data charts (line/bar/scatter/...)."""
    from langchain_core.tools import tool

    @tool
    def render_chart(
        chart_type: str,
        data: list,
        title: str = "",
        x: str = "",
        y: str = "",
        labels: str = "",
        x_name: str = "",
        y_name: str = "",
        stacked: bool = False,
    ) -> str:
        """Render a data chart (折线图/柱状图/散点图/饼图/面积图/热力图/箱线图).

        Use this for ANY chart of query results. It replaces writing ```chart
        fences by hand: pass the real rows you got from the database.

        Args:
            chart_type: One of line, spline, bar, hbar, scatter, pie, area,
                heatmap, boxplot.
            data: A list of row objects, e.g.
                [{"date": "2023-01-01", "nh_mean": 0.44}, {"date": ..., ...}]
                Column names become the axis keys. Maximum ~800 rows; longer
                series are downsampled automatically.
            title: Chart caption.
            x: Column used for the x axis / category (defaults to the first column).
            y: Column(s) with the numeric values. Comma separate for multiple
                series, e.g. "nh_mean,nh_max". Defaults to all other numeric columns.
            labels: Comma separated column names, only needed when `data` rows are
                plain lists instead of objects.
            x_name: Axis label for x.
            y_name: Axis label for y (for example "NH3-N (mg/L)").
            stacked: Stack multi-series bars/areas.

        Returns JSON describing the figure; the UI renders it as an interactive
        ECharts chart. The tool also reports series/point counts you can quote.
        """
        from river import chart_builder

        def _split(value: str) -> list[str]:
            return [
                item.strip()
                for item in str(value or "").replace("，", ",").split(",")
                if item.strip()
            ]

        rows = data
        if isinstance(data, str):
            try:
                rows = json.loads(data)
            except json.JSONDecodeError as exc:
                return json.dumps(
                    {"ok": False, "error": f"`data` must be valid JSON rows: {exc}"},
                    ensure_ascii=False,
                )

        y_value: Any = _split(y) if _split(y) else None
        if isinstance(y_value, list) and len(y_value) == 1:
            y_value = y_value[0]

        try:
            figure = chart_builder.build_chart_figure(
                chart_type=chart_type,
                title=title,
                x=(x or None),
                y=y_value,
                data=rows,
                labels=(_split(labels) or None),
                x_name=x_name,
                y_name=y_name,
                stacked=bool(stacked),
            )
        except chart_builder.ChartSpecError as exc:
            return json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)

        return json.dumps(
            {
                "ok": True,
                "kind": "chart",
                "figure": figure,
                "summary": chart_builder.summarize_figure(figure),
                "supported_types": list(chart_builder.SUPPORTED_CHART_TYPES),
            },
            ensure_ascii=False,
        )

    return render_chart


# --------------------------------------------------------------------------
# LLM
# --------------------------------------------------------------------------
def build_llm():
    """DeepSeek is OpenAI-compatible, so ChatOpenAI works unchanged."""
    if not config.DEEPSEEK_API_KEY:
        raise RuntimeError(
            "DEEPSEEK_API_KEY is not configured. "
            "Copy backend/.env.example to backend/.env and fill in the key."
        )
    return ChatOpenAI(
        model=config.DEEPSEEK_MODEL,
        api_key=config.DEEPSEEK_API_KEY,
        base_url=config.DEEPSEEK_BASE_URL,
        temperature=config.LLM_TEMPERATURE,
        max_tokens=config.LLM_MAX_TOKENS,
        timeout=180,
        max_retries=2,
    )


# --------------------------------------------------------------------------
# Agent factory
# --------------------------------------------------------------------------
def _build_worker_subagent(llm, backend):
    """One general-purpose subagent whose capabilities the main agent grants.

    Capabilities are read from the `GRANT:` header of the task description, so
    the main agent decides per delegation what the worker may touch.
    """
    from . import worker

    def shell_runner(command: str) -> str:
        result = backend.execute(command)
        return result.output

    worker_tool = worker.build_worker_tool(shell_runner=shell_runner)

    return {
        "name": "worker",
        "description": (
            "General-purpose subagent for a self-contained investigation. "
            "Use it when you are blocked or unsure: a query returned zero rows or an "
            "error, a reach/column name may be wrong, or you need to explore the database "
            "before committing to an approach. It runs its own multi-step loop and reports "
            "back with concrete findings. "
            "ALWAYS start its task description with a grant header on the first line, "
            "for example `GRANT: inspect, sql`, choosing only what this job needs "
            "(inspect = read-only schema/name discovery, sql = read-only SELECT, "
            "shell = PowerShell, python = short snippet). "
            "Put the full question and the exact output you need after a `TASK:` line."
        ),
        "system_prompt": worker.WORKER_SYSTEM_PROMPT,
        "tools": [worker_tool],
        "model": llm,
        "mode": "isolated",
    }


def build_agent(on_shell_event=None, on_worker_event=None):
    """Create (llm, agent) with a per-request guarded shell backend."""
    from . import worker

    llm = build_llm()
    backend = GuardedShellBackend(
        root_dir=config.WORKSPACE_ROOT,
        timeout=config.SHELL_TIMEOUT_SECONDS,
        on_event=on_shell_event,
    )

    # Grants are bound per delegation at the moment deepagents invokes the
    # subagent (see worker_runtime). Nothing is seeded here: an unbound worker
    # has no capabilities, which is the safe default.
    subagent = _build_worker_subagent(llm, backend)

    from . import worker_runtime

    agent = create_deep_agent(
        model=llm,
        tools=[_make_network_map_tool(), _make_chart_tool()],
        system_prompt=sandbox_prompt.build_system_prompt(),
        backend=backend,
        subagents=[subagent],
        middleware=[worker_runtime.build_grant_middleware()],
        name=config.AGENT_NAME,
    )

    if not worker_runtime.install(agent):
        import logging

        logging.getLogger(__name__).warning(
            "worker_runtime: no `task` tool found on the agent; "
            "subagent capability grants will not be bound (worker will be inert)."
        )
    return llm, agent


# --------------------------------------------------------------------------
# Streaming helpers
# --------------------------------------------------------------------------
CHART_FENCE_RE = re.compile(r"```chart\s*(\{.*?\})\s*```", re.S)


def extract_charts(text: str) -> tuple[str, list[dict[str, Any]]]:
    """Split fenced ```chart blocks out of the final answer."""
    charts: list[dict[str, Any]] = []

    def _take(match: re.Match) -> str:
        raw = match.group(1)
        try:
            charts.append(json.loads(raw))
        except json.JSONDecodeError:
            charts.append({"type": "error", "raw": raw})
        return ""

    cleaned = CHART_FENCE_RE.sub(_take, text)
    return cleaned.strip(), charts


def _as_text(content: Any) -> str:
    """Normalise LangChain message content (str | blocks) to plain text."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict):
                if block.get("type") == "text":
                    parts.append(str(block.get("text", "")))
                elif "text" in block:
                    parts.append(str(block["text"]))
        return "".join(parts)
    return str(content or "")


def _iter_messages(payload: Any):
    """Yield message dicts from any langgraph stream payload shape.

    ``updates`` payloads can carry either plain dicts or LangChain message
    objects, so normalise both into dicts before the caller inspects them.
    """
    if not isinstance(payload, dict):
        return

    for key in ("messages", "agent", "model"):
        blob = payload.get(key)
        if isinstance(blob, dict) and isinstance(blob.get("messages"), list):
            for msg in blob["messages"]:
                normalised = _normalise_message(msg)
                if normalised is not None:
                    yield normalised
        elif isinstance(blob, list):
            for item in blob:
                normalised = _normalise_message(item)
                if normalised is not None:
                    yield normalised


def _normalise_message(msg: Any) -> Optional[dict[str, Any]]:
    """Convert a LangChain message object or dict into a plain dict."""
    if msg is None:
        return None
    if isinstance(msg, dict):
        return msg

    # LangChain BaseMessage-like object
    data: dict[str, Any] = {}
    msg_type = getattr(msg, "type", None)
    if msg_type:
        data["type"] = msg_type
    for attr in ("name", "content"):
        value = getattr(msg, attr, None)
        if value is not None:
            data[attr] = value
    tool_calls = getattr(msg, "tool_calls", None)
    if tool_calls:
        data["tool_calls"] = tool_calls
    return data or None


async def stream_agent_answer(
    question: str,
    history: Optional[list[dict[str, str]]] = None,
    on_event=None,
) -> AsyncGenerator[dict[str, Any], None]:
    """Run the agent and yield UI events.

    Events:
      {"type": "start", ...}
      {"type": "plan", "text": ...}            todo list written by the agent
      {"type": "tool_call", "name":..., "args":...}
      {"type": "shell", "command":..., "output":..., "exit_code":...}
      {"type": "token", "text": ...}           final answer streaming
      {"type": "final", "answer":..., "charts":[...]}
      {"type": "error", "message": ...}
    """
    events: asyncio.Queue = asyncio.Queue()
    loop = asyncio.get_running_loop()

    def emit(event: dict[str, Any]) -> None:
        loop.call_soon_threadsafe(events.put_nowait, event)

    def shell_sink(evt: dict[str, Any]) -> None:
        if evt.get("type") == "shell_result":
            emit({
                "type": "shell",
                "command": evt.get("command", ""),
                "output": evt.get("output", ""),
                "exit_code": evt.get("exit_code"),
                "duration_ms": evt.get("duration_ms"),
            })
        elif evt.get("type") == "shell_refused":
            emit({
                "type": "shell",
                "command": evt.get("command", ""),
                "output": evt.get("reason", ""),
                "exit_code": 126,
                "refused": True,
            })

    try:
        _llm, agent = build_agent(on_shell_event=shell_sink)
    except Exception as exc:  # noqa: BLE001
        emit({"type": "error", "message": str(exc)})
        yield await events.get()
        return

    yield {
        "type": "start",
        "model": config.DEEPSEEK_MODEL,
        "workspace": workspace_summary(),
    }

    messages: list[dict[str, str]] = []
    for turn in history or []:
        role = turn.get("role")
        content = turn.get("content")
        if role in ("user", "assistant") and content:
            messages.append({"role": role, "content": content})
    messages.append({"role": "user", "content": question})

    final_text_parts: list[str] = []
    svg_figures: list[dict[str, Any]] = []
    seen_figures: set[str] = set()
    delegations: list[dict[str, Any]] = []
    worker_steps: list[dict[str, Any]] = []

    def _on_delegation(args: dict[str, Any]) -> Optional[dict[str, Any]]:
        """Record a `task` delegation and publish its granted capabilities.

        This is DISPLAY ONLY. It parses the `GRANT:` header so the UI can show
        what was delegated; it does not grant anything. The authoritative binding
        happens in worker_runtime's middleware at tool-call time.
        """
        from . import worker

        description = str(args.get("description") or "")
        subagent_type = str(args.get("subagent_type") or "")
        grant = worker.grants_from_description(description)

        record = {
            "subagent": subagent_type,
            "grant": list(grant),
            "description": description[:400],
        }
        delegations.append(record)
        emit({
            "type": "subagent",
            "subagent": subagent_type,
            "grant": list(grant),
            "task": _first_task_line(description),
        })
        return record

    def _first_task_line(description: str) -> str:
        for line in description.splitlines():
            cleaned = line.strip()
            if cleaned.lower().startswith(("task:", "任务:", "任务：")):
                return cleaned.split(":", 1)[-1].split("：", 1)[-1].strip()[:200]
        return description.strip().splitlines()[0][:200] if description.strip() else ""

    def _render_figure(args: dict[str, Any]) -> Optional[dict[str, Any]]:
        """Render the network SVG ourselves.

        deepagents offloads large tool results to disk, so the ToolMessage may
        only contain a file path. Rendering here keeps the figure reliable and
        avoids depending on that offload behaviour.
        """
        from river import network_map

        def _split(value: Any) -> list[str]:
            if isinstance(value, (list, tuple)):
                return [str(n).strip() for n in value if str(n).strip()]
            return [
                n.strip()
                for n in str(value or "").replace("，", ",").split(",")
                if n.strip()
            ]

        emphasis = _split(args.get("highlight_reaches"))
        focus = _split(args.get("reaches"))
        show_gridpoints = bool(args.get("show_gridpoints"))
        show_context = bool(args.get("context"))

        try:
            svg = network_map.render_network_svg(
                title=(args.get("title") or "河网示意图"),
                highlight_reaches=emphasis,
                reaches=focus,
                show_gridpoints=show_gridpoints,
                context=show_context,
            )
            if focus:
                details = [d for d in (network_map.reach_detail(n) for n in focus) if d]
                summary = {
                    "scope": "reaches",
                    "reaches_drawn": [d["reach"] for d in details],
                    "reach_details": details,
                }
            else:
                summary = {"scope": "network", **network_map.network_summary()}
        except Exception as exc:  # noqa: BLE001
            emit({"type": "debug", "message": f"figure render failed: {exc}"})
            return None

        # de-duplicate identical figures within one answer
        dedupe_key = f"{focus}|{emphasis}|{show_gridpoints}|{show_context}"
        if dedupe_key in seen_figures:
            return None
        seen_figures.add(dedupe_key)

        figure = {
            "kind": "svg",
            "svg": svg,
            "summary": summary,
            "highlighted": emphasis,
            "reaches": focus,
        }
        svg_figures.append(figure)
        emit({"type": "figure", "figure": figure, "svg": svg, "summary": summary})
        return figure

    def _render_chart(args: dict[str, Any]) -> Optional[dict[str, Any]]:
        """Build a data chart figure from the model's chart arguments."""
        from river import chart_builder

        def _split(value: Any) -> list[str]:
            if isinstance(value, (list, tuple)):
                return [str(n).strip() for n in value if str(n).strip()]
            return [
                n.strip()
                for n in str(value or "").replace("，", ",").split(",")
                if n.strip()
            ]

        rows = args.get("data")
        if isinstance(rows, str):
            try:
                rows = json.loads(rows)
            except json.JSONDecodeError:
                return None

        y_split = _split(args.get("y"))
        y_value: Any = (y_split[0] if len(y_split) == 1 else y_split) if y_split else None

        try:
            figure = chart_builder.build_chart_figure(
                chart_type=str(args.get("chart_type") or "line"),
                title=str(args.get("title") or ""),
                x=(args.get("x") or None),
                y=y_value,
                data=rows,
                labels=(_split(args.get("labels")) or None),
                x_name=str(args.get("x_name") or ""),
                y_name=str(args.get("y_name") or ""),
                stacked=bool(args.get("stacked")),
            )
        except Exception as exc:  # noqa: BLE001
            emit({"type": "debug", "message": f"chart build failed: {exc}"})
            return None

        summary = chart_builder.summarize_figure(figure)
        dedupe_key = "chart:" + json.dumps(
            {
                "t": figure.get("chart_type"),
                "ti": figure.get("title"),
                "n": summary.get("points") or summary.get("slices") or summary.get("cells"),
                "names": summary.get("series_names"),
                "rng": summary.get("range"),
            },
            sort_keys=True,
            ensure_ascii=False,
        )
        if dedupe_key in seen_figures:
            return None
        seen_figures.add(dedupe_key)

        svg_figures.append(figure)
        emit({"type": "figure", "figure": figure, "summary": summary})
        return figure

    def _capture_tool_output(tool_name: str, content: Any) -> None:
        """Fallback: recover a figure if the tool returned it inline.

        Large tool results are offloaded to disk by deepagents, so this is only a
        safety net; the primary path renders from the tool-call arguments.
        """
        if tool_name not in ("draw_river_network", "render_chart"):
            return
        text = _as_text(content)
        try:
            payload = json.loads(text)
        except (json.JSONDecodeError, TypeError):
            return

        # network sketch returned inline
        if payload.get("kind") == "svg" and payload.get("svg"):
            key = "svg:" + str(payload.get("highlighted"))
            if key in seen_figures:
                return
            seen_figures.add(key)
            figure = {
                "kind": "svg",
                "svg": payload["svg"],
                "summary": payload.get("summary") or {},
                "highlighted": payload.get("highlighted") or [],
            }
            svg_figures.append(figure)
            emit({"type": "figure", "figure": figure, "summary": figure["summary"]})
            return

        # chart returned inline
        if payload.get("kind") == "chart" and payload.get("figure"):
            figure = payload["figure"]
            key = "chart:" + json.dumps(
                {"t": figure.get("chart_type"), "ti": figure.get("title")},
                sort_keys=True,
                ensure_ascii=False,
            )
            if key in seen_figures:
                return
            seen_figures.add(key)
            svg_figures.append(figure)
            emit({
                "type": "figure",
                "figure": figure,
                "summary": payload.get("summary") or {},
            })

    async def run_agent() -> None:
        # The trace handler sees every LLM and tool call, including those inside
        # the worker subagent (callbacks propagate into `subagent.ainvoke`).
        from .trace_handler import AgentTraceHandler

        def trace_emit(event: dict[str, Any]) -> None:
            # Main-agent LLM text is the final answer; keep the last non-empty one.
            if (
                event.get("type") == "thinking_end"
                and event.get("agent") == "main"
                and str(event.get("text") or "").strip()
            ):
                final_text_parts.clear()
                final_text_parts.append(str(event["text"]).strip())
            emit(event)

        tracer = AgentTraceHandler(trace_emit, main_agent_name=config.AGENT_NAME)

        try:
            async for chunk in agent.astream(
                {"messages": messages},
                stream_mode=["messages", "updates"],
                config={
                    "recursion_limit": config.MAX_AGENT_ITERATIONS * 2,
                    "callbacks": [tracer],
                },
            ):
                mode, payload = chunk if isinstance(chunk, tuple) else ("updates", chunk)
                if mode == "messages":
                    continue  # token streaming is handled by the trace handler

                for raw in _iter_messages(payload):
                    cls = raw.get("type") or raw.get("role") or ""
                    if cls in ("tool", "ToolMessage"):
                        _capture_tool_output(
                            str(raw.get("name") or ""), raw.get("content")
                        )
                        continue
                    name = raw.get("name")
                    if name == "write_todos":
                        todos = (raw.get("content") or "")
                        emit({"type": "plan", "text": _as_text(todos)[:1500]})
                    for call in raw.get("tool_calls") or []:
                        call_name = call.get("name", "")
                        call_args = call.get("args", {}) or {}
                        if call_name == "draw_river_network":
                            _render_figure(call_args)
                        elif call_name == "render_chart":
                            _render_chart(call_args)
                        elif call_name == "task":
                            _on_delegation(call_args)
        except Exception as exc:  # noqa: BLE001
            emit({"type": "error", "message": f"agent failed: {exc}"})
        finally:
            emit({"type": "__done__"})

    task = asyncio.create_task(run_agent())

    while True:
        event = await events.get()
        if event.get("type") == "__done__":
            break
        yield event

    await task

    answer_raw = "".join(final_text_parts).strip()
    answer, charts = extract_charts(answer_raw)
    if not answer:
        answer = "（模型未返回文本内容，请查看上方的工具调用与执行输出。）"
    yield {
        "type": "final",
        "answer": answer,
        "charts": charts,
        "figures": svg_figures,
    }


def health_snapshot() -> dict[str, Any]:
    info = workspace_summary()
    info["api_key_configured"] = bool(config.DEEPSEEK_API_KEY)
    info["model"] = config.DEEPSEEK_MODEL
    info["base_url"] = config.DEEPSEEK_BASE_URL
    return info
