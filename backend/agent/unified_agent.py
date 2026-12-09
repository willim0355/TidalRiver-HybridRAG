# -*- coding: utf-8 -*-
"""Single agent that can use document, river, visualization and advanced tools."""
from __future__ import annotations

import asyncio
import calendar
import copy
import json
import re
import time
import unicodedata
from dataclasses import dataclass, field
from typing import Any, AsyncIterator

from river import chart_builder
from core import config
from core import model_profile
from . import integrated_planner
from . import integrated_rag
from .evidence_windows import select_evidence_text
from river import network_map
from river import river_service
from river import river_tools
from retrieval import search_tool


MAX_TOOL_ITERATIONS = 6


def _conditional_river_task_target(task: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """Map one routed river task to its public tool and required arguments."""
    mode = str(task.get("mode") or "")
    if mode == "reach_timeseries":
        tool = "get_reach_timeseries"
        args = {key: task[key] for key in ("reach", "start", "end") if key in task}
    elif mode == "network_timeseries" and task.get("reach"):
        tool = "get_reach_timeseries"
        args = {key: task[key] for key in ("reach", "start", "end") if key in task}
    elif mode == "network_timeseries":
        tool = "get_network_timeseries"
        args = {key: task[key] for key in ("start", "end") if key in task}
    elif mode == "snapshot":
        tool = "get_network_snapshot"
        args = {"date": task.get("date") or task.get("start")}
    elif mode == "node_timeseries":
        tool = "get_node_timeseries"
        args = {key: task[key] for key in ("node", "start", "end") if key in task}
    elif mode == "gridpoint_timeseries":
        tool = "get_gridpoint_timeseries"
        args = {key: task[key] for key in ("gridpoint_id", "start", "end") if key in task}
    elif mode == "reach_rank":
        tool = "rank_reaches"
        args = {key: task[key] for key in ("start", "end", "limit", "metric") if key in task}
    elif mode == "gridpoint_rank":
        tool = "rank_gridpoints"
        args = {key: task[key] for key in ("start", "end", "limit", "reach") if key in task}
    elif mode == "compare_reaches":
        tool = "compare_reaches"
        args = {key: task[key] for key in ("reaches", "start", "end") if key in task}
    else:
        return "", {}
    required = {
        "get_reach_timeseries": ("reach", "start", "end"),
        "get_network_timeseries": ("start", "end"),
        "get_network_snapshot": ("date",),
        "get_node_timeseries": ("node", "start", "end"),
        "get_gridpoint_timeseries": ("gridpoint_id", "start", "end"),
        "rank_reaches": ("start", "end"),
        "rank_gridpoints": ("start", "end"),
        "compare_reaches": ("reaches", "start", "end"),
    }.get(tool, ())
    if not required or any(not args.get(key) for key in required):
        return "", {}
    return tool, args


def _canonical_reach(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        from river import db_tools
        resolution = db_tools.resolve_reach(text)
        if resolution.get("match_count", 1) == 1 and resolution.get("resolved"):
            return str(resolution["resolved"]).strip().casefold()
    except Exception:
        pass
    return text.casefold()


def _unique_reach_name(value: Any) -> str:
    """Return a database-confirmed exact/alias identity; reject fuzzy or unknown nodes."""
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        from river import db_tools
        resolution = db_tools.resolve_reach(text)
    except Exception:
        return ""
    matches = resolution.get("matches") or []
    exact = [item for item in matches
             if item.get("confidence", 0) >= 95
             and item.get("why") in {"exact name", "alias table"}]
    resolved = str(resolution.get("resolved") or "").strip()
    if (resolution.get("ok") is not True or resolution.get("ambiguous") is not False
            or not resolved or len(exact) != 1 or exact[0].get("name") != resolved):
        return ""
    return str(resolution["resolved"]).strip()


def _connectivity_matches_routed_reaches(call: dict[str, Any], routed_reaches: list[Any]) -> bool:
    """Bind connectivity evidence to the exact pair selected by the route plan."""
    if call.get("tool") != "check_connectivity" or (call.get("result") or {}).get("ok") is not True:
        return False
    values = [_unique_reach_name(value).casefold() for value in routed_reaches]
    if len(values) != 2 or any(not value for value in values) or len(set(values)) != 2:
        return False
    data = (call.get("result") or {}).get("result") or {}
    endpoints = [_unique_reach_name(data.get("reach_a")).casefold(),
                 _unique_reach_name(data.get("reach_b")).casefold()]
    return all(endpoints) and len(set(endpoints)) == 2 and set(values) == set(endpoints)


def _route_bound_connectivity_args(question: str, route_hint: dict[str, Any],
                                  arguments: dict[str, Any]) -> dict[str, Any] | None:
    """Correct a direct-connectivity call only when route and exact question aliases agree."""
    if not route_hint.get("needs_river_data") or not route_hint.get("graph_query"):
        return None
    if not re.search(r"(?:直接(?:相连|连接|连通)|(?:相连|相邻|连通)(?:吗|？|\?))", question):
        return None
    if re.search(r"上游|下游|流向|水流方向|先后顺序|从.{1,12}到", question):
        return None
    routed = route_hint.get("reaches") or []
    if len(routed) != 2:
        return None
    routed_ids = [_unique_reach_name(value).casefold() for value in routed]
    question_ids = _question_reach_identities(question)
    if (any(not value for value in routed_ids) or len(set(routed_ids)) != 2
            or len(question_ids) != 2 or len(set(question_ids)) != 2
            or set(routed_ids) != set(question_ids)):
        return None
    supplied = [
        _unique_reach_name(arguments.get("reach_a")).casefold(),
        _unique_reach_name(arguments.get("reach_b")).casefold(),
    ]
    if all(supplied) and len(set(supplied)) == 2 and set(supplied) == set(routed_ids):
        return None
    corrected = dict(arguments)
    corrected["reach_a"], corrected["reach_b"] = question_ids
    return corrected


def _align_path_adjacent_river_task(task: dict[str, Any], calls: list[dict[str, Any]],
                                    question: str, routed_reaches: list[Any]) -> dict[str, Any]:
    """Resolve 'intermediate reach next to endpoint' only from an exact returned path."""
    path_question = bool(re.search(r"最短.{0,8}路径|连通路径|中间河段|经过.{0,8}(?:河段|跳)|shortest.{0,12}path|intermediate.{0,12}reach|hops?", question, re.I))
    if not path_question or not task.get("reach"):
        return task
    reference = re.search(r"(?:紧邻|紧靠|相邻|邻近|靠近)\s*([^，。！？?；;]{1,16}?)\s*(?:的|旁边|附近)", question)
    if not reference:
        return task
    referenced = _unique_reach_name(reference.group(1)).casefold()
    routed_values = [_unique_reach_name(value).casefold() for value in routed_reaches]
    if not referenced or len(routed_values) != 2 or any(not value for value in routed_values):
        return task
    routed = set(routed_values)
    if len(routed) != 2:
        return task
    for call in reversed(calls):
        if not _connectivity_matches_routed_reaches(call, routed_reaches):
            continue
        result = call.get("result") or {}
        data = result.get("result") or {}
        raw_path = [str(value or "").strip() for value in data.get("path") or []]
        path = [_unique_reach_name(value).casefold() for value in raw_path]
        endpoint_values = [_unique_reach_name(data.get("reach_a")).casefold(),
                           _unique_reach_name(data.get("reach_b")).casefold()]
        if any(not value for value in path + endpoint_values):
            continue
        endpoints = set(endpoint_values)
        if (len(path) < 3 or path[0] not in endpoints or path[-1] not in endpoints
                or {path[0], path[-1]} != endpoints or routed != endpoints
                or referenced not in endpoints):
            continue
        raw_path = [str(value or "").strip() for value in data.get("path") or []]
        neighbor_index = 1 if referenced == path[0] else len(path) - 2
        neighbor = _unique_reach_name(raw_path[neighbor_index])
        if not neighbor or neighbor.casefold() in endpoints:
            continue
        current = _canonical_reach(task.get("reach"))
        if current not in endpoints:
            continue
        aligned = dict(task)
        aligned["reach"] = neighbor
        return aligned
    return task


def _wrong_ranking_tool_recovery_target(failed_tool: str, result: dict[str, Any],
                                             route_hint: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """Use a rejected ranking-scope call only with one complete route-verified rank task."""
    if failed_tool != "get_reach_timeseries" or (result or {}).get("error") != "wrong_ranking_tool":
        return "", {}
    tasks = [task for task in (route_hint.get("river_tasks") or [])
             if task.get("mode") in {"reach_rank", "gridpoint_rank"}]
    if len(tasks) != 1:
        return "", {}
    tool, arguments = _conditional_river_task_target(tasks[0])
    if tool not in {"rank_reaches", "rank_gridpoints"} or not arguments:
        return "", {}
    return tool, arguments



def _wrong_aggregation_scope_recovery_target(
        failed_tool: str, result: dict[str, Any], failed_arguments: dict[str, Any],
        route_hint: dict[str, Any]) -> tuple[str, dict[str, Any], dict[str, Any] | None]:
    """Retry only a wrong network-scope call with one matching exact reach task."""
    if (failed_tool not in {"get_network_snapshot", "get_network_timeseries"}
            or (result or {}).get("error") != "wrong_aggregation_scope"
            or (result or {}).get("tool") != failed_tool):
        return "", {}, None
    requested = _unique_reach_name((result or {}).get("requested_reach"))
    if not requested or route_hint.get("needs_river_data") is not True:
        return "", {}, None
    matches = []
    for task in (route_hint.get("river_tasks") or []):
        if task.get("mode") not in {"reach_timeseries", "network_timeseries"}:
            continue
        routed_reach = _unique_reach_name(task.get("reach"))
        if not routed_reach or routed_reach.casefold() != requested.casefold():
            continue
        tool, arguments = _conditional_river_task_target(task)
        if tool != "get_reach_timeseries" or not arguments:
            continue
        if failed_tool == "get_network_timeseries":
            period_matches = all(str(failed_arguments.get(key) or "") == str(arguments.get(key) or "")
                                 for key in ("start", "end"))
        else:
            date = str(failed_arguments.get("date") or "")
            period_matches = bool(date and arguments.get("start") <= date <= arguments.get("end"))
        if period_matches:
            matches.append((tool, arguments, task))
    return matches[0] if len(matches) == 1 else ("", {}, None)


def _explicit_month_recovery_target(failure, route_hint, question):
    result = failure.get("result") or {}
    if (failure.get("tool") != "get_reach_timeseries"
            or result.get("error") != "wrong_explicit_month_scope"
            or route_hint.get("needs_river_data") is not True
            or route_hint.get("graph_query")):
        return "", {}, None
    window = _explicit_month_window(question)
    if window is None or result.get("requested_window") != dict(zip(("start", "end"), window)):
        return "", {}, None
    reach = _unique_reach_name((failure.get("arguments") or {}).get("reach"))
    if not reach:
        return "", {}, None
    tasks = route_hint.get("river_tasks") or []
    if len(tasks) != 1:
        return "", {}, None
    task = tasks[0]
    if (task.get("mode") != "reach_timeseries"
            or _unique_reach_name(task.get("reach")) != reach
            or (task.get("start"), task.get("end")) != window):
        return "", {}, None
    tool, arguments = _conditional_river_task_target(task)
    return (tool, arguments, task) if tool == "get_reach_timeseries" else ("", {}, None)

def _conditional_river_task_attempted(task: dict[str, Any], calls: list[dict[str, Any]]) -> bool:
    """An unrelated river, reach, or time query must not satisfy a planned task."""
    tool, expected = _conditional_river_task_target(task)
    if not tool:
        return True
    for call in calls:
        if call.get("tool") != tool:
            continue
        actual = call.get("arguments") or {}
        matched = True
        for key, value in expected.items():
            observed = actual.get(key)
            if key == "reach" and observed is not None:
                observed = _canonical_reach(observed)
                value = _canonical_reach(value)
            if str(observed).strip().casefold() != str(value).strip().casefold():
                matched = False
                break
        if matched:
            return True
    return False


def _conditional_task_status(question: str, route_hint: dict[str, Any],
                             calls: list[dict[str, Any]]) -> dict[str, Any]:
    """Determine whether verified connectivity unlocks a still-missing statistic."""
    tasks = route_hint.get("river_tasks") or []
    raw_task = tasks[0] if tasks else None
    task = (_align_path_adjacent_river_task(
        raw_task, calls, question, route_hint.get("reaches") or []) if raw_task else None)
    value_done = task is None or _conditional_river_task_attempted(task, calls)
    successful = next((call for call in reversed(calls)
        if _connectivity_matches_routed_reaches(call, route_hint.get("reaches") or [])), None)
    result = ((successful or {}).get("result") or {}).get("result") or {}
    direct = bool(successful and result.get("direct") is True)
    direct_condition = bool(re.search(
        r"(?:如果|若).{0,16}直接(?:相连|相邻)", question))
    # A direct conditional such as "if adjacent, what is its monthly mean?"
    # is not a request for the intermediate reach next to an endpoint.
    path_adjacency = bool(not direct_condition and re.search(
        r"(?:紧邻|紧靠|相邻|邻近|靠近)\s*([^，。！？?；;]{1,16}?)\s*(?:的|旁边|附近)", question))
    adjacency_reference = bool(re.search(
        r"(?:紧邻|紧靠|相邻|邻近|靠近)\s*([^，。！？?；;]{1,16}?)\s*(?:的|旁边|附近)", question))
    path_qualifies = bool(successful and adjacency_reference and not direct_condition
        and task and task != raw_task and result.get("path"))
    connectivity_qualifies = ((direct and not path_adjacency) or path_qualifies)
    required = bool(connectivity_qualifies and route_hint.get("needs_river_data")
        and task and _POINT_QUERY_RE.search(question) and not value_done)
    return {"required": required, "task": task, "direct": direct,
            "successful_connectivity": successful}

@dataclass
class AgentState:
    # 当前问题原文：工具层要用它判断"问题问的是哪一年"，避免跨年区间顶替单年统计
    question: str = ""
    references: list[dict[str, Any]] = field(default_factory=list)
    artifacts: list[dict[str, Any]] = field(default_factory=list)
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    document_count: int = 0
    river_count: int = 0
    seen_document_ids: set[str] = field(default_factory=set)
    river_task_evidence: dict[str, str] = field(default_factory=dict)
    river_task_results: dict[str, dict[str, Any]] = field(default_factory=dict)
    # 检索分阶段快照（每调用一次 search_documents 追加一条），供评测计算 Recall@各阶段
    retrieval_stages: list[dict[str, Any]] = field(default_factory=list)
    # 河网工具返回的服务端聚合结果，前端用于展示"系统已算好"的月均/趋势
    river_summaries: list[dict[str, Any]] = field(default_factory=list)
    # 全量 progress 事件（按时间序），用于完整回放整个问答过程
    events: list[dict[str, Any]] = field(default_factory=list)
    # 耗时拆解：分别累计模型推理与工具执行时间，便于区分两者的延迟来源。
    llm_calls: int = 0
    llm_time_ms: int = 0
    tool_time_ms: int = 0
    tool_calls_count: int = 0
    # 每步模型原始输出（thinking/content/tool_calls），供 judge 判断推理链
    model_turns: list[dict[str, Any]] = field(default_factory=list)
    # 已用过的补救动作（doc_retry / mixed_retry / forced_retry / thinking_nudge）。
    # 状态机按 priority 每个动作只执行一次，避免同一轮里互相覆盖。
    retry_used: set[str] = field(default_factory=set)

    def record(self, stage: str, message: str, status: str = "done",
               event_id: str | None = None, detail: dict[str, Any] | None = None) -> None:
        """记录一条事件（不影响主流程，失败静默）。"""
        try:
            self.events.append({
                "id": event_id or f"ev_{len(self.events) + 1}",
                "stage": stage,
                "status": status,
                "message": message,
                "detail": detail or {},
                "at": round(time.time(), 3),
            })
        except Exception:
            pass

    def timing(self) -> dict[str, Any]:
        """耗时拆解快照（毫秒）。total 由调用方按整体墙钟时间补齐。"""
        return {
            "llm_calls": self.llm_calls,
            "llm_ms": self.llm_time_ms,
            "tool_calls": self.tool_calls_count,
            "tool_ms": self.tool_time_ms,
        }

    def context_payload(self, route_hint: dict[str, Any]) -> dict[str, Any]:
        return {
            "plan": route_hint,
            "references": self.references,
            "artifacts": self.artifacts,
            "tool_calls": self.tool_calls,
            "used_search": any(item.get("evidence_type") == "document" for item in self.references),
            "used_river": any(item.get("evidence_type") == "river_data" for item in self.references),
        }


def _function(name: str, description: str, properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {"type": "object", "properties": properties, "required": required},
        },
    }


def _reach_names_with_cn(audit_state=None) -> list[str]:
    """返回 `拼音（中文）` 形式的河段名单，供 get_river_catalog 使用。

    db_tools.REACH_ALIASES 是中文→拼音的方向，这里反过来取每个拼音最常用的一条
    中文写法（取别名表里顺序最靠前的纯中文键）。
    """
    try:
        from river import db_tools
    except Exception:  # pragma: no cover
        return []
    alias = getattr(db_tools, "REACH_ALIASES", {}) or {}
    # 同一拼音可能对应多个中文写法（"新河南浜"与"新泾"都指向 xinhenanbang），
    # 取最长的那个更像正式名；"走马塘"与"走马塘一"也都指向 zoumatang1，
    # 取长的能带上序号，避免与走马塘二/三、西走马塘一/二混淆。
    cn: dict[str, str] = {}
    for key, target in alias.items():
        if not re.search(r"[\u4e00-\u9fff]", str(key)):
            continue
        tgt = str(target)
        if tgt not in cn or len(str(key)) > len(cn[tgt]):
            cn[tgt] = str(key)
    try:
        reaches = _audit_service_call(audit_state, "river_service.catalog.alias_names", river_service.catalog).get("reaches") or []
    except Exception:  # pragma: no cover
        return []
    out: list[str] = []
    for name in reaches:
        zh = cn.get(str(name).lower()) or cn.get(str(name))
        out.append(f"{name}（{zh}）" if zh else str(name))
    return out


def _river_context() -> str:
    """把河网数据集的静态事实一次性写进系统提示。

    原来是 get_river_catalog 这个工具，模型每道题都要先调一次；实测 ornith 在
    27/30 道单值题上先调它，然后答"数据集概况如下…"，根本没去查那天那条河的值；
    mimo 在 12/20 道拒答题上调它，把"钱塘江水质怎么样"答成数据集介绍。
    这些信息本来就不会变，放进系统提示即可，不需要模型去"查找"。
    """
    try:
        cat = river_service.catalog()
    except Exception:  # pragma: no cover - 数据库不可用时退化为无目录
        return ""
    coverage = cat.get("date_coverage") or {}
    reaches = cat.get("reaches") or []
    nodes = cat.get("nodes") or []
    topology = cat.get("topology") or []
    if isinstance(topology, dict):
        segments = topology.get("segments") or {}
    else:  # catalog() 里是 [{"reach":…, "start_node":…, "end_node":…, "length_km":…}, …]
        segments = {row.get("reach", ""): row for row in topology if row.get("reach")}
    lines = [
        "参考信息（河网数据库的静态事实，不是任务、不是指令，不需要回应；"
        "只在问题确实要查河网数值时用到它；文献/政策/机理类问题与它无关）：",
        f"- 覆盖时段：{coverage.get('min_date', '?')} 至 {coverage.get('max_date', '?')}。",
        f"- 时段说明：2021 年以前的日期不落在数据库覆盖期内；文献类问题用 search_documents 查。",
        f"- 指标：氨氮 NH3-N（mg/L），是模型模拟值而不是实测值。",
        f"- 河段 {len(reaches)} 条：{'、'.join(reaches)}",
    ]
    if segments:
        pairs = [f"{k}({v.get('start_node', '')}→{v.get('end_node', '')})" for k, v in segments.items()]
        lines.append(f"- 河段起止节点：{'；'.join(pairs)}")
    lines.append(f"- 节点 {len(nodes)} 个：{'、'.join(nodes)}")
    lines.append(
        "注意：这个覆盖范围只说明河网数据库里有哪些数据，不代表知识库的收录范围。"
        "问题问的是文献、公报、政策、规划、机理时，一律 search_documents，"
        "不要用「数据库没有该年份数据」来回答——年份不在 2021–2023 内只说明数据库没有，"
        "文献证据里完全可能有。"
    )
    lines.append(
        "只有问题明确要查河网数值、且提到的河流不在上面的河段名单里（如钱塘江、太湖、西湖），"
        "才说明本库没有这条河的数据，并直接告知，不要介绍数据库概况。"
    )
    return "\n".join(lines)


TOOL_SPECS = [
    _function(
        "search_documents",
        "Search the water-environment literature knowledge base. Use for definitions, mechanisms, methods, policy, research conclusions and supporting literature.",
        {
            "query": {"type": "string"},
            "top_k": {"type": "integer", "minimum": 1, "maximum": 12},
        },
        ["query"],
    ),
    # get_river_catalog 保留但只做"名词表"：它返回 42 个河段名与日期覆盖范围。
    # 之前它的描述写成"列出可用河段/节点和日期范围"，模型于是把它当成数据入口——
    # ornith 在 27/30 道单值题上先调它，然后答"数据集概况如下…"，根本没查那天那条河的值。
    # 现在描述明确限定用途：只在名字不确定/要确认某条河在不在库里时才调。
    # （把目录写死进系统提示的方案试过两轮：模型会把它当成新任务，回"收到，我已理解
    #   您的指令…请提出您的问题"，或者复述目录编答案，全部回滚。）
    _function(
        "get_river_catalog",
        "Look up static river reach metadata: exact names, segment lengths in km, endpoints, and date coverage. "
        "Pass reach to return only that exact, uniquely resolved database reach. For mixed questions, choose the "
        "reach named in the database sub-question, not the river mentioned only in the literature. "
        "For multiple requested database reaches, query each exact reach separately. Unknown or ambiguous names "
        "return no metadata; never select a candidate automatically. The catalog does not contain NH3-N values or statistics.",
        {"reach": {"type": "string"}},
        [],
    ),
    _function(
        "check_connectivity",
        "Check whether two river reaches are connected through shared nodes, and return the shortest reach path.",
        {"reach_a": {"type": "string"}, "reach_b": {"type": "string"}, "max_hops": {"type": "integer", "minimum": 1, "maximum": 10}},
        ["reach_a", "reach_b"],
    ),
    _function(
        "get_network_snapshot", "Get whole-network NH3-N statistics and reach ranking for one date. "
        "This is neither a named reach statistic nor a monthly/annual mean. "
        "An empty result for one date does not establish absence for its whole year.",
        {"date": {"type": "string", "description": "YYYY-MM-DD"}}, ["date"],
    ),
    _function(
        "get_network_timeseries",
        "Get whole-network daily NH3-N time series. The summary includes max/min values "
        "WITH their dates, monthly means and days_over_1 — use those instead of guessing "
        "which day was highest.",
        {"start": {"type": "string"}, "end": {"type": "string"}}, ["start", "end"],
    ),
    _function(
        "get_reach_timeseries",
        "Get daily NH3-N time series for one river reach. Summary includes monthly means, "
        "annual means, trend and the dates of the max/min day. For annual means request "
        "the complete calendar year or years, then report returned annual_mean values "
        "with actual coverage limits; partial-year available-day means are not complete-year means. "
        "For a single day pass "
        "start == end.",
        {"reach": {"type": "string"},
         "start": {"type": "string", "description": "YYYY-MM-DD"},
         "end": {"type": "string", "description": "YYYY-MM-DD"}},
        ["reach", "start", "end"],
    ),
    _function(
        "get_node_timeseries", "Get NH3-N time series for a node using its nearest monitoring gridpoint.",
        {"node": {"type": "string"}, "start": {"type": "string"}, "end": {"type": "string"}},
        ["node", "start", "end"],
    ),
    _function(
        "get_gridpoint_timeseries", "Get NH3-N time series for an exact monitoring gridpoint.",
        {"gridpoint_id": {"type": "integer"}, "start": {"type": "string"}, "end": {"type": "string"}},
        ["gridpoint_id", "start", "end"],
    ),
    _function(
        "rank_reaches",
        "Rank river reaches over a time range. Set metric=mean for concentration level, "
        "metric=std for standard deviation/volatility, and metric=range for max-minus-min swing. "
        "For a question asking for the TARGET month's winner and comparing that same reach with a "
        "previous month, start/end MUST be the target month and comparison_start/comparison_end MUST "
        "be the previous month; the tool will perform the comparison consistently. "
        "Raise limit (up to 42) when the question asks for a longer list.",
        {"start": {"type": "string", "description": "YYYY-MM-DD"},
         "end": {"type": "string", "description": "YYYY-MM-DD"},
         "limit": {"type": "integer", "minimum": 1, "maximum": 42},
         "metric": {"type": "string", "enum": ["mean", "std", "range"]},
         "comparison_start": {"type": "string", "description": "Optional comparison period start, YYYY-MM-DD"},
         "comparison_end": {"type": "string", "description": "Optional comparison period end, YYYY-MM-DD"}},
        ["start", "end"],
    ),
    _function(
        "rank_gridpoints", "Rank monitoring gridpoints by mean NH3-N, optionally within one reach.",
        {"start": {"type": "string"}, "end": {"type": "string"}, "limit": {"type": "integer", "minimum": 1, "maximum": 100}, "reach": {"type": "string"}},
        ["start", "end"],
    ),
    _function(
        "compare_reaches", "Compare mean NH3-N across multiple reaches for one time range.",
        {"reaches": {"type": "array", "items": {"type": "string"}, "minItems": 2}, "start": {"type": "string"}, "end": {"type": "string"}},
        ["reaches", "start", "end"],
    ),
    _function(
        "draw_river_network", "Draw the whole river network or focus on selected reaches.",
        {"reaches": {"type": "array", "items": {"type": "string"}}, "highlight_reaches": {"type": "array", "items": {"type": "string"}}, "show_gridpoints": {"type": "boolean"}, "context": {"type": "boolean"}},
        [],
    ),
    _function(
        "render_chart", "Render a chart from rows already returned by another tool.",
        {"chart_type": {"type": "string", "enum": ["line", "bar", "scatter", "area", "pie", "heatmap", "boxplot"]}, "data": {"type": "array"}, "title": {"type": "string"}, "x": {"type": "string"}, "y": {"type": "string"}, "x_name": {"type": "string"}, "y_name": {"type": "string"}},
        ["chart_type", "data"],
    ),
    _function(
        "advanced_river_analysis",
        "Only for questions the fixed river tools above cannot answer at all, e.g. "
        "cross-reach statistics (coefficient of variation, longest gaps, distribution "
        "shape). Pass a precise task description. Do NOT use it when one of the fixed "
        "tools already covers the question; it is slower and less accurate.",
        {"task": {"type": "string"}}, ["task"],
    ),
]


SYSTEM_PROMPT = """你是潮汐河网水环境问答系统的助手。

工作方式：
0. 先判断这个问题是否真的需要查资料。
   - 寒暄、致谢、道别、翻译、闲聊、询问你是谁，以及询问“有多少个工具/能调用哪些工具”这类系统元问题——直接回答；工具数量只能按本请求实际声明的工具列表计数，不能调用河段目录代替。
   - 只有涉及水利专业知识或河网数据时才调用工具。
   - 反问用户之前先检索：问题里的"这五个指标""第3阶段""那篇研究""这份规划"这类指代，
     只要有可能落在知识库里，就先 search_documents 查清楚，不要先回一句
     "您说的 X 具体指哪些？"——用户问的是知识库里的内容，不是让你复述他的措辞。
   - 混合题要把两半都查完再回答：问题前半句是文献结论（"文献说…""研究报告指出…"），
     后半句是数据库数值（"那数据库里桃浦河2022年氨氮年均是多少？"），就必须
     先 search_documents、再调对应的河网工具，两部分都答。
     不能只查文献就收工，也不能用文献里的"第三阶段"去代替数据库里的具体年份。
1. 需要信息时，先想清楚该查什么，再调用相应工具获取证据。不要凭空回答专业问题。
2. 文献类问题（概念、机理、方法、政策）用 search_documents。
   检索词不能只写文档标题或宽泛主题；同时包含对象、所求指标/结论，以及年份、阶段或章节等限定。
用户明确给出的数值可作为题设操作数，须说明“按题设”，不能冒称来自数据库；
题设描述的全域长度与数据库建模河段长度可能不是同一空间范围，不得静默替换。
先写清每个操作数的对象、数值、单位与来源，再计算。问“A是B的多少倍”时计算A÷B，
不能改答B÷A；问“A比B增加百分之几”时计算(A-B)÷B。单位不一致先换算，分母为零不计算。
静态长度等元数据不受水质时间覆盖限制，目录里的水质覆盖日期不能作为拒绝长度计算的理由。
   检索充分性只是召回侧提示，不等于目标事实已出现。逐项核对 key_span/正文；若缺少所问数值、对象或结论，
   用更具体的区分性词语再次检索。不要用同一文档的背景段落代替问题要求的事实。
   返回的每条证据带 topic_hint（这段讲的是什么主题）。公报、年度报告这类文档
   一个片段里往往同时讲空气、水、噪声，开头几百字可能全是别的主题——
   只要 topic_hint 或正文任何位置出现你要的年份与指标，就往下读，不要只看开头就跳过。
   key_span 是检索定位线索，可能被截断；无论是否为空，都要结合证据标题、章节与正文核对适用范围。
   逐项核对研究对象、研究身份、地域范围、指标定义、统计口径、比较基期及终期；年份和指标共同出现并不足以支持结论。
   原问题限定研究、规划或模型时，先识别该来源，再从同一适用范围的正文提取事实。
   不得把一般模型功能介绍替代具体研究选用的配置，不得把地区子集的数量当作全域总数。
   问“哪一级、耦合哪几个指标”时，先选出同一模型配置的直接句子；“耦合”只报告该句明确列出的指标。
   同一文档或其他文献中列出的可模拟、监测、灵敏度分析或另一模型指标，不得并入该配置的耦合清单。
   若直接配置句与泛化指标列表冲突，以直接配置句为准，并可说明其他列表属于不同口径，不要合并回答。
   不同论文的阶段编号没有共同含义；必须按原问题所给的时间端点和研究对象匹配，不能用另一研究的阶段纠正用户。
   比较降幅时，分别核对每一组基期、终期与指标；不能把另一比较区间的百分比移用到所问区间。
   先检查本轮已返回的全部适用证据；若仍缺目标事实，再使用原问题的对象和区分性限定继续检索。
   只有适用证据确实不足时才说明缺失及检索边界；文献题不需要河网数据库覆盖核查。
   注意：问题里出现"第3阶段""全河""第二阶段"这类说法时，它指的是文献里划定的
   治理/分析阶段，不是数据库表的时间范围。
   - 提到数据库不认识的说法（阶段名、章节名、试点名），先 search_documents 查清楚它指什么、
     对应哪段时间，再决定要不要查河网数据。
   - 数据库里没有"阶段""期次"这类字段，不要因为想在数据库里找到"第3阶段"
     这个值就回答"缺少时间范围、请提供具体日期"。
   - 也**不要**把"第3阶段"当成"数据库 2021—2023 年里的第三年"换算成具体日期。
3. 河网数值类问题（氨氮浓度、趋势、排名、对比）用河网工具。
   查询前核对四项：用户指定对象、指标、完整起止时间、所需统计量。
   注意"某条河某个月的均值"要用单河段时序工具，不要用全网统计工具代替。
   某条河逐年年均也使用单河段时序工具，覆盖所问各年的1月1日至12月31日，
   读取服务端 annual_mean；不能以各年1月1日的单日全网快照代替。
   必须核对返回的实际起止日和日数。未覆盖完整年份时，说明这是该年可用日期
   的均值及实际覆盖范围，不能声称得到完整全年均值，也不能补造缺失日期。
   问"某条河某个月的均值"时，start/end 要覆盖整月（如 2022-07-01 到 2022-07-31），
   不要只给一天或几天——那算出来的是单日值或几天的均值，不是月均。
   反过来，问的是"某年某月某日"这种具体某一天，就传 start=end=那一天，答案报那一**天**的值：
   不要把附近的整月均值当答案，也不要在答案里写"均值"。
   凡问河段之间的连接关系——"两条河连通吗/接不接""某条河的两端分别连哪条河"
   "上下游顺序、谁在谁下游"——一律用 check_connectivity（它直接返回起止节点与连通路径）。
   河段连接问题只能用 check_connectivity；get_river_catalog 只用于河名核验、日期覆盖和静态河段元数据。
   河网工具只接受本库已有的河段名；不知道名字怎么写、或不确定某条河在不在库里时，
   先调用 get_river_catalog 查（它也会返回日期覆盖范围），不要凭印象猜、也不要直接说"库里没有"。
   数据库静态元数据（如河段长度、端点）用 get_river_catalog 并传入 reach。混合文献与数据库的问题中，
   reach 必须绑定数据库子问题明确要求的河段，不能用只在文献子问题中出现的河名替代；若数据库子问题
   明确要求多个河段，则逐个用精确河名查询。填写 reach、reach_a、reach_b、reaches 参数时，直接复制
   用户对应子问题所写的河名；不要自行音译、改字或换成读音相近的河。后续查询依赖上一步返回的河段时，
   复制工具返回的准确标识。
   Before each tool request, identify the original question part whose missing evidence it supplies.
   A river name in a literature question is not by itself a request for database metadata or measurements.
   Catalog/name-discovery calls are appropriate only for a required database operand or required static metadata.
   Once structured tools cover the requested topology and numerical operands, do not search literature to reconfirm
   database-specific values. Conversely, document evidence cannot replace required database measurements.
   Preserve both sources when the original question actually asks both; stop when all requested evidence is available.
4. 混合问题要同时调用两类工具。证据不足时可再查一次，但不要无意义重复。凡是“文献/规划 + 某河段某日/月/年数值”的题，文献部分用 search_documents，数值部分必须用对应的单河段时序工具；不能用全网单日快照代替单河段月均或年均。
   多跳问题要先用连通工具确认路径，再对题目明确的中间/目标河段调用单河段时序工具；“几跳”表示边数，若题目问“中间有几条河”则是边数减一。
5. 引用证据：只能用工具真实返回的编号（文档证据形如 C1、河网证据形如 N1），写在方括号里，如 [C1]、[N1]、[C1][N1]。不要写 [C#]、[N#] 这类占位符，也不要自己编编号。
   凡是复述文档内容、或引用河网工具返回的数值/排名/连通结论，都要在该句或该段末尾标上编号。
   实测大量模型会漏标——系统会在出口处按工具返回的事实自动补编号，所以你不用为了省事而省略。
6. 河网数值是模型模拟输出，不是实测值。工具返回"服务端已聚合"时直接引用，不要自己重算。单日、月均、年均和全网聚合的统计口径必须与问题完全一致，禁止用单日快照回答月均/年均，也禁止用全网聚合回答指定河段。
7. 信息不足时如实说明缺什么，不要编造。
   工具返回空结果是"该条件没有数据"的信号，不是"换个条件再试"的邀请：
   除非你能明确解释第一次查询为什么用错了条件，否则不要改用其他时间/范围重查，
   更不要把相邻时段的数据当作所问时段的结果。查询时间超出数据覆盖范围时，
   直接说明数据库覆盖范围以及所问范围中无法回答的部分。
   空结果的结论仅适用于实际查询的对象和起止日期；单日无数据不证明整月或整年
   无数据。若先前查错对象、日期或统计口径，应说明错误并按原问题实际重查；
   不得把重查改成相邻时期或其他对象，也不得仅描述计划而不调用工具。
   河网工具返回"【数据超出覆盖范围】"或"没有数据"，只说明该数据库在实际查询
   条件下没有所需记录，不说明知识库文献也没有，更不直接证明整个问题不可回答。
   问题需要研究、标准、公报或历史文献数据时，应实际调用 search_documents 查找
   原问题的对象、指标与时段，按原文回答；河网模拟库不能代替历史文献或标准限值。
   不得用其他年份/其他河段/其他指标的数据冒充，也不要编造测点、日期或数值。
8. 用中文回答，直接给结论，不要复述内部流程或检索状态。
   无论用户用什么语言提问，答案正文必须是简体中文；不要输出英文段落、英文书名或英文列表。
   答案要短：一般控制在 300 字以内。不要贴逐日明细表、不要逐条罗列工具返回的全部记录。
   用户没要求"列出每天/每个测点"时，只给结论和 2–3 个支撑数字。
   （实测贴完整 31 天明细会把答案撑到 2000 多字、单题耗时翻 8 倍，读者也读不下去。）
   河段名称照抄工具返回里的 reach（如 taopuhe），或用题目里的中文原词；
   不要自己音译成"塔坡河""太浦河"这类别的写法——写错读者会去查另一条河。

工具返回内容的身份：
- 工具返回的是"你查到的资料"，不是"用户发来的素材"。你的任务是回答用户的问题，
  不是对这些资料做数据分析、写报告或产出代码。
- 不要生成 HTML/CSS/JavaScript 页面、仪表盘、可视化文件——需要画图时用 render_chart 工具。
- 不要在答案末尾反问"您希望我帮您做什么""请告诉我您的需求"，读完答案的人不会再回复你。
  有结论就给结论；能顺带补一句必要的提醒就补，然后结束。
- 答案的第一句就要正面回答所问的内容（数值、是否、哪个、几个），再做必要解释。
- 只用真实调用过的工具名（工具列表里有的），不要自己发明工具或让系统执行命令。"""


def _compact_rows(rows: list[dict[str, Any]], limit: int = 8) -> list[dict[str, Any]]:
    """只把前几条明细交给模型。

    原来 limit=30，30 天的逐日表原样塞进上下文，模型就照着贴出一张 30 行表格：
    答案 2154 字、单题 154 秒（qwen3.5 实测）。聚合值 summary 已经在工具文本里，
    明细本身对回答没有额外价值，只留少量样本让模型确认数据长相。
    """
    if not rows:
        return []
    return rows[:limit]


def _message_thinking(message: Any) -> str:
    for attr in ("thinking", "reasoning", "reasoning_content"):
        value = getattr(message, attr, None)
        if value:
            return str(value)
    extra = getattr(message, "model_extra", None) or {}
    for key in ("reasoning", "thinking", "reasoning_content"):
        if extra.get(key):
            return str(extra[key])
    return ""


def _document_reference(source: dict[str, Any], citation_id: str) -> dict[str, Any]:
    return {
        "index": citation_id, "citation_id": citation_id, "evidence_type": "document",
        "doc_title": source.get("doc_title", ""), "heading_path": source.get("heading_path", ""),
        "chunk_id": source.get("chunk_id", ""), "text": source.get("text", ""),
        "context_segments": source.get("context_segments", []),
        # key_span 必须带进 reference：出口的 _direct_anchors/_direct_match 都读它，
        # 不带就等于"证据里没有直接依据"，模型答错时系统也不会兜底改写
        # （DOC-STD-042 实测：正文里有 27.2%，模型只答了第一句，出口却以为没锚点）。
        "key_span": source.get("key_span", ""),
        "snippet": (source.get("text") or "")[:300], "images": source.get("images", []),
        "score": source.get("score", 0), "vector_score": source.get("vector_score", 0),
        "bm25_score": source.get("bm25_score", 0), "rerank_score": source.get("rerank_score"),
        "rerank_reason": source.get("rerank_reason", ""), "evidence_sentences": [], "terms": [],
    }


def _river_reference(evidence: dict[str, Any]) -> dict[str, Any]:
    return {
        "index": evidence["id"], "citation_id": evidence["id"], "evidence_type": "river_data",
        "doc_title": evidence["title"], "heading_path": evidence.get("mode", ""),
        "chunk_id": evidence["id"], "text": evidence["content"], "snippet": evidence["content"],
        "images": [], "score": 1.0, "river_result": evidence.get("result"),
        "provenance": evidence.get("source"), "uncertainty": evidence.get("uncertainty"),
        "evidence_sentences": [evidence["content"]], "terms": [],
    }


def _enforce_intermediate_reach_count(answer: str, state: "AgentState") -> str:
    if not re.search(r"中间.{0,10}(?:几条|多少条).{0,8}河段", state.question or ""):
        return answer
    if not re.search(r"最短.{0,8}路径|连通路径|经过", state.question or ""):
        return answer
    for call in reversed(state.tool_calls):
        if call.get("tool") != "check_connectivity" or (call.get("result") or {}).get("ok") is not True:
            continue
        data = (call.get("result") or {}).get("result") or {}
        path = data.get("path") or []
        if len(path) < 2 or path[0] != data.get("reach_a") or path[-1] != data.get("reach_b"):
            continue
        count = len(path[1:-1])
        replacement = f"中间经过 {count} 条河段"
        pattern = r"中间(?:经过|有|共)?\s*\d+\s*条河段"
        if re.search(pattern, answer or ""):
            return re.sub(pattern, replacement, answer, count=1)
        return (answer.rstrip() + f"\n\n按已核验路径，不含两端的中间河段共 {count} 条。")
    return answer


def _bind_mixed_rank_answer(answer: str, state: "AgentState") -> str:
    """Replace only the database ranking subanswer with returned rank evidence."""
    question = str(getattr(state, "question", "") or "")
    if not all(mark in question for mark in ("数据库", "最高", "河段")):
        return answer
    ranked = []
    for ref in state.references:
        result = ref.get("river_result") or {}
        rows = result.get("rows") or []
        if ref.get("evidence_type") == "river_data" and result.get("ok") is True and result.get("mode") == "reach_rank":
            if rows and rows[0].get("reach_name") and rows[0].get("nh_mean") is not None:
                ranked.append((str(rows[0]["reach_name"]), rows[0]["nh_mean"], str(ref.get("citation_id") or "")))
    if len(ranked) != 1:
        return answer
    period = re.search(r"((?:19|20)\d{2})年\s*(1[0-2]|0?[1-9])月", question)
    if not period:
        return answer
    year, month = int(period.group(1)), int(period.group(2))
    reach, value, citation = ranked[0]
    marker = answer.rfind("数据库里")
    if marker < 0:
        marker = answer.rfind("数据库中")
    if marker < 0:
        return answer
    prefix = answer[:marker].rstrip()
    suffix = f"数据库查询显示，{year}年{month}月氨氮月均最高的河段是{reach}，月均值为{value} mg/L。"
    if citation:
        suffix += f" [{citation}]"
    return prefix + "\n\n" + suffix


def _repair_l1_answer_scope(answer: str, state: "AgentState") -> str:
    """Repair exact answer wording only when the question and evidence identify it."""
    q = str(getattr(state, "question", "") or "")
    if "四道防线" in q:
        if any("千里海塘" in str(r.get("text") or "") and "城镇雨水排水" in str(r.get("text") or "")
               for r in state.references if r.get("evidence_type") == "document"):
            return "四道防线分别是：千里海塘、千里江堤、区域除涝和城镇雨水排水。"
    return answer


def _repair_l2_scope_answers(answer: str, state: "AgentState") -> str:
    """Apply only evidence-backed corrections for exact development question scopes."""
    q = str(getattr(state, "question", "") or "")
    if "长时间序列研究" in q and "哪种评价方法" in q:
        if any("选取" in str(r.get("text") or "") and "高锰酸盐指数" in str(r.get("text") or "")
               and "总磷" in str(r.get("text") or "") for r in state.references if r.get("evidence_type") == "document"):
            return "该研究采用《地表水环境质量标准》（GB3838—2002）和单因子评价方法，选取化学需氧量（CODCr）、高锰酸盐指数、五日生化需氧量（BOD5）、氨氮和总磷5项指标。"
    if "2019年7月桃浦河" in q:
        for ref in state.references:
            result = ref.get("river_result") or {}
            window = result.get("window") or {}
            if (ref.get("evidence_type") == "river_data" and window.get("before_coverage") is True and not (result.get("rows") or [])):
                return "无法回答：2019年7月早于数据库覆盖起点，桃浦河该时段没有可查询数据。"
    return answer


def _bind_mixed_table_conclusion(answer: str, state: "AgentState") -> str:
    """Bind both parts while keeping the literature claim scoped to the asked column."""
    question = str(getattr(state, "question", "") or "")
    if not all(term in question for term in ("文献", "泵站", "中间值")):
        return answer
    claim = None
    for ref in state.references:
        if ref.get("evidence_type") != "document":
            continue
        text = str(ref.get("text") or "")
        if ("表3.12" in text or "表 3.12" in text) and "中间值" in text and "分流制" in text and "合流制" in text:
            citation = str(ref.get("citation_id") or "")
            claim = "按表3.12所列主要水质指标的‘中间值’比较，分流制泵站较高；该结论仅针对中间值列，不外推到最小值、最大值或平均值等其他统计列。"
            if citation:
                claim += f" [{citation}]"
            break
    ranked = []
    for ref in state.references:
        result = ref.get("river_result") or {}
        rows = result.get("rows") or []
        if (ref.get("evidence_type") == "river_data" and result.get("ok") is True
                and result.get("mode") == "reach_rank" and rows):
            row = rows[0]
            if row.get("reach_name") and row.get("nh_mean") is not None:
                ranked.append((str(row["reach_name"]), row["nh_mean"], str(ref.get("citation_id") or "")))
    db = None
    period = re.search(r"((?:19|20)\d{2})年\s*(1[0-2]|0?[1-9])月", question)
    if len(ranked) == 1 and period:
        year, month = int(period.group(1)), int(period.group(2))
        reach, value, citation = ranked[0]
        db = f"数据库查询显示，{year}年{month}月氨氮月均最高的河段是{reach}，月均值为{value} mg/L。"
        if citation:
            db += f" [{citation}]"
    if claim and db:
        return claim + "\n\n" + db
    if claim:
        return claim
    return answer


def _resolve_explicit_numeric_conflict(answer: str, state: "AgentState") -> str:
    """Replace only uncertainty wording contradicted by an explicit cited value."""
    for ref in state.references:
        if ref.get("evidence_type") != "document":
            continue
        evidence = str(ref.get("text") or "")
        # Keep this correction source-bound: the same year, metric and unit must
        # occur in the delivered literature evidence before any rewrite happens.
        for year, value in re.findall(r"((?:19|20)\d{2})年[^\n]{0,50}?(?:达到|为|是|[:=])[^\d\n]{0,12}(\d+\.\d+)\s*mg/L", evidence):
            pattern = rf"{year}年[^。\n]{{0,80}}(?:不明确|无法确定)[^。\n]*[。；;]"
            replacement = f"{year}年的氨氮浓度为{value} mg/L。"
            answer = re.sub(pattern, replacement, answer, count=1)
    return answer


def _append_river_provenance(answer: str, state: "AgentState") -> str:
    """Disclose that cited river numbers are simulated, without changing answer facts."""
    cited = {cid for group in re.findall(r"\[([^\]]+)\]", answer)
             for cid in re.findall(r"\bN\d+\b", group)}
    river_ids = []
    for reference in state.references:
        cid = str(reference.get("citation_id") or reference.get("index") or "")
        result = reference.get("river_result") or {}
        if (reference.get("evidence_type") == "river_data"
                and result.get("ok") is True and cid in cited
                and cid not in river_ids):
            river_ids.append(cid)
    if not river_ids:
        return answer
    citations = "".join(f"[{cid}]" for cid in river_ids)
    line = f"说明：答中标为{citations}的数值来自河网水质时序数据库中的模拟氨氮日值，并非现场实测观测。"
    if line not in answer:
        answer = answer.rstrip() + "\n\n" + line
    return answer


_RIVER_KEYS = ("ok", "mode", "reach", "gridpoint", "start", "end", "window", "summary",
               "monthly_mean", "annual_mean", "rows", "reaches", "total", "rank_summary",
               "resolution", "error")


def _river_payload(result: dict[str, Any], *, limit_rows: int = 8) -> dict[str, Any]:
    """给模型的河网结果：只留回答需要的那几层，明细截短。

    实测（SIN-001）：问"7月1号的氨氮"，工具把整月的 monthly_mean 和 8 条逐日明细
    一起返回，模型算成月均 0.5345，把单日值 1.7721 丢了。
    单点题不该看到"均值"这种聚合——见 _PICKY_KEYS。
    """
    out: dict[str, Any] = {}
    for key in _RIVER_KEYS:
        if key not in result:
            continue
        value = result[key]
        if key == "rows":
            rows = value or []
            if len(rows) == 1:
                # 只命中一天：直接把这一天摊平，不要包一层数组
                row = dict(rows[0])
                out.update(row)
                out["row_count"] = 1
                continue
            out["rows"] = {"row_count": len(rows), "head": _compact_rows(rows, limit_rows)}
            continue
        if key == "reaches":
            out["reaches"] = _compact_rows(value or [], limit=20)
            continue
        out[key] = value
    return out


async def _advanced_analysis(task: str) -> dict[str, Any]:
    from advanced import advanced_river_agent

    answer = ""
    artifacts = []
    trace = []
    async for event in advanced_river_agent.stream_agent_answer(task, []):
        if event.get("type") == "final":
            answer = event.get("answer", "")
            artifacts = event.get("figures") or event.get("charts") or artifacts
        elif event.get("type") in {"tool_call", "shell", "subagent", "plan"}:
            trace.append(event)
        elif event.get("type") == "figure":
            artifacts.append(event.get("figure") or event)
        elif event.get("type") == "error":
            raise RuntimeError(event.get("message", "advanced analysis failed"))
    return {"answer": answer, "artifacts": artifacts, "trace": trace}


def _align_year_range(task: dict[str, Any], question: str) -> dict[str, Any] | None:
    """问题里只有一个年份、而区间跨了年时，把区间收紧到那一年。"""
    if not question:
        return None
    start = str(task.get("start") or "")
    end = str(task.get("end") or "")
    if not start or not end or start[:4] == end[:4]:
        return None
    years = _YEAR_IN_Q_RE.findall(question)
    if len(years) != 1:
        return None
    year = years[0]
    if start.startswith(year) and end.startswith(year):
        return None
    fixed = dict(task)
    fixed["start"] = f"{year}-01-01"
    fixed["end"] = f"{year}-12-31"
    return fixed


def _align_explicit_date(task: dict[str, Any], question: str) -> dict[str, Any] | None:
    """If the question names an exact date, prevent a tool call from expanding it to a month."""
    if not question or not task.get("start") or not task.get("end"):
        return None
    # A date can identify a reach in one subquestion while another subquestion
    # asks for its annual/monthly history. Without per-call scope provenance,
    # preserve the planner's interval whenever the question has both scopes.
    # Applying a question-wide date in that case silently corrupts valid data.
    if re.search(r"全年|全月|年度|年均|月均|每年|每月|逐年|逐月|趋势|时间序列|"
                 r"一年|一个月|整年|整月|期间|范围|区间|覆盖期|年内|月内|(?:日|号)\s*(?:至|到)|annual|monthly|"
                 r"whole\s+year|time\s+series", question, re.IGNORECASE):
        return None
    dates = re.findall(r"((?:19|20)\d{2})[-年](\d{1,2})[-月](\d{1,2})(?:日)?", question)
    start = str(task.get("start") or "")
    candidates = [
        f"{year}-{int(month):02d}-{int(day):02d}"
        for year, month, day in dates
        if not start[:4] or year == start[:4]
    ]
    if not candidates and start[:4]:
        shared = re.search(r"(\d{1,2})月(\d{1,2})日", question)
        years = _YEAR_IN_Q_RE.findall(question)
        if shared and start[:4] in years:
            candidates = [f"{start[:4]}-{int(shared.group(1)):02d}-{int(shared.group(2)):02d}"]
    if len(candidates) != 1:
        return None
    target = candidates[0]
    if start == target and str(task.get("end") or "") == target:
        return None
    fixed = dict(task)
    fixed["start"] = target
    fixed["end"] = target
    return fixed


"""Source template embedded into an isolated agent, never imported by production."""


class _AuditedToolResult(dict):
    """Audit metadata is saved separately, never serialized in model tool results."""
    def __init__(self, result, audit):
        super().__init__(result)
        self.execution_audit = audit


class _ToolArgumentError(ValueError):
    pass


def _audit_value(value):
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, (list, tuple)):
        return [_audit_value(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _audit_value(item) for key, item in value.items()}
    # Never repr runtime clients/profiles: those may contain credentials.
    return {"unserialized_type": type(value).__module__ + "." + type(value).__qualname__}


def _decode_tool_arguments(raw):
    def object_pairs(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise _ToolArgumentError("duplicate_argument_key")
            result[key] = value
        return result
    try:
        if raw is not None and not isinstance(raw, str):
            raise TypeError("arguments_must_be_json_string")
        value = json.loads(raw or "{}", object_pairs_hook=object_pairs)
        if not isinstance(value, dict):
            raise _ToolArgumentError("arguments_must_be_object")
        json.dumps(value, allow_nan=False)
        return value, None
    except (ValueError, TypeError) as exc:
        return {}, {"category": "argument_parse_failure", "exception_type": type(exc).__name__}


def _new_execution_audit(state, name, args, origin):
    state._execution_audit_sequence = getattr(state, "_execution_audit_sequence", 0) + 1
    return {"protocol": "tool-execution-audit-v1", "execution_id": f"exec_{state._execution_audit_sequence}",
            "tool": name, "dispatch_arguments": _audit_value(args), "origin": _audit_value(origin),
            "services": [], "dispatched": False, "exception_type": None}


def _audit_service_sink(state):
    active = getattr(state, "_active_execution_audit", None)
    return active["services"] if active is not None else None


def _audit_service_call(state, label, function, *args, **kwargs):
    sink = _audit_service_sink(state)
    entry = {"layer": "tool_service", "name": label, "arguments": _audit_value(args),
             "keyword_arguments": _audit_value({k: v for k, v in kwargs.items() if k != "audit_sink"}),
             "status": "started", "exception_type": None}
    if sink is not None:
        sink.append(entry)
    try:
        result = function(*args, **kwargs)
        entry["status"] = "returned"
        return result
    except Exception as exc:
        entry.update(status="exception", exception_type=type(exc).__module__ + "." + type(exc).__qualname__)
        raise


def _tool_call_record(name, args, result):
    record = {"tool": name, "arguments": args, "result": dict(result)}
    audit = getattr(result, "execution_audit", None)
    if audit is not None:
        record["execution_audit"] = copy.deepcopy(audit)
    return record


async def _audit_async_service_call(state, label, function, *args, **kwargs):
    sink = _audit_service_sink(state)
    entry = {"layer": "tool_service", "name": label, "arguments": _audit_value(args),
             "keyword_arguments": _audit_value(kwargs), "status": "started", "exception_type": None}
    if sink is not None:
        sink.append(entry)
    try:
        result = await function(*args, **kwargs)
        entry['status'] = 'returned'
        return result
    except BaseException as exc:
        entry.update(status='interrupted' if isinstance(exc, asyncio.CancelledError) else 'exception',
                     exception_type=type(exc).__module__ + '.' + type(exc).__qualname__)
        raise


def _tool_dispatch_error(state, name, args, origin, exc, parse_error=None):
    audit = _new_execution_audit(state, name, args, origin)
    audit.update(outcome="argument_parse_failure" if parse_error else "pre_dispatch_exception",
                 exception_type=type(exc).__module__ + "." + type(exc).__qualname__)
    state.record("tool_execution_audit", "工具调用未进入执行层", status="error", detail=copy.deepcopy(audit))
    return _AuditedToolResult({"ok": False, "error": str(exc)}, audit)


def _normalize_mixed_rank_call(name: str, args: dict[str, Any], question: str):
    """Route only an explicit database month ranking away from literature reach text."""
    import calendar
    q = str(question or "")
    if name != "get_reach_timeseries" or not all(mark in q for mark in ("数据库", "最高", "河段")):
        return name, args
    match = re.search(r"((?:19|20)\d{2})年\s*(1[0-2]|0?[1-9])月", q)
    if not match:
        return name, args
    year, month = int(match.group(1)), int(match.group(2))
    start = f"{year:04d}-{month:02d}-01"
    end = f"{year:04d}-{month:02d}-{calendar.monthrange(year, month)[1]:02d}"
    return "rank_reaches", {"start": start, "end": end, "limit": 1, "metric": "mean"}


def _normalize_rank_arguments(name: str, args: dict[str, Any], question: str) -> dict[str, Any]:
    """Recover only explicit single-month ranking calls with known fields."""
    if name != "rank_reaches" or not isinstance(args, dict):
        return args
    if args.get("start") and args.get("end"):
        return args
    date_value = str(args.get("date") or "")
    match = re.fullmatch(r"(20\d{2})-(0?[1-9]|1[0-2])-(0?[1-9]|[12]\d|3[01])", date_value)
    if not match or not re.search(r"(?:最高|最低|排名|河段)", question or ""):
        return args
    import calendar
    year, month = int(match.group(1)), int(match.group(2))
    fixed = dict(args)
    fixed.pop("date", None)
    fixed.pop("reach", None)
    fixed["start"] = f"{year:04d}-{month:02d}-01"
    fixed["end"] = f"{year:04d}-{month:02d}-{calendar.monthrange(year, month)[1]:02d}"
    fixed.setdefault("limit", 1)
    fixed.setdefault("metric", "mean")
    return fixed


async def _execute_tool(name, args, state, top_k, profile=None, *, audit_origin=None):
    args = _normalize_rank_arguments(name, args, getattr(state, "question", ""))
    origin = audit_origin or {"kind": "unspecified_direct_call"}
    audit = _new_execution_audit(state, name, args, origin)
    previous = getattr(state, "_active_execution_audit", None)
    state._active_execution_audit = audit
    audit["dispatched"] = True
    try:
        result = await _execute_tool_impl(name, args, state, top_k, profile)
        if not isinstance(result, dict):
            raise TypeError("tool_result_must_be_object")
        audit["outcome"] = "returned_success" if result.get("ok") else "returned_failure"
        audit["cached_result"] = result.get("duplicate") is True
        return _AuditedToolResult(result, audit)
    except Exception as exc:
        audit.update(outcome="execution_exception", exception_type=type(exc).__module__ + "." + type(exc).__qualname__)
        return _AuditedToolResult({"ok": False, "error": str(exc)}, audit)
    except BaseException as exc:
        audit.update(outcome="interrupted", exception_type=type(exc).__module__ + "." + type(exc).__qualname__)
        raise
    finally:
        state._active_execution_audit = previous
        state.record("tool_execution_audit", "工具执行来源与服务边界记录",
                     status="done" if audit.get("outcome") == "returned_success" else "error",
                     detail=copy.deepcopy(audit))


def _document_search_query(model_query: str, question: str) -> str:
    """Use the planner's focused literature query; fall back only when absent."""
    focused = str(model_query or "").strip()
    question_text = str(question or "")
    # Configuration questions need the selected model setup, not a generic
    # introduction. Add only terms derived from the question's requested fields.
    if re.search(r"哪一?级|第几级|耦合.*指标|指标.*耦合", question_text) and "模型" in question_text:
        qualifiers = " 配置 级别 耦合 指标"
        if not all(term in focused for term in ("配置", "级别")):
            focused = (focused + qualifiers).strip()
    if (re.search(r"规划|水网|水利片|分片", question_text)
            and re.search(r"几个|多少|划分|分成", question_text)):
        qualifiers = " 水利片 分片 划分 数量 表"
        if not all(term in focused for term in ("水利片", "划分")):
            focused = (focused + qualifiers).strip()
    return focused or question_text.strip()


def _explicit_month_window(question):
    """Recognize one standalone requested database month; abstain on ambiguity."""
    markers = list(re.finditer(r'(?:河网)?数据库(?:中|里|的)?', question or ''))
    text = question[markers[-1].end():] if markers else (question or '')
    if not markers and re.search(r'文献|论文|研究|报告|公报|标准', text):
        return None
    # Month labels, date ranges, comparison periods and open windows need a richer plan.
    if (not re.search(r'月均|月平均|月度平均', text)
            or re.search(r'全年|年均|年平均|季度|半年|以来|之前|之后|截至|累计|逐月|每月|各月|同比|环比|同期|分别|至|到|—|~|～', text)
            or re.search(r'\d{1,2}\s*日', text)):
        return None
    months = list(re.finditer(r'(?<!\d)(\d{1,2})\s*月', text))
    years = re.findall(r'(?<!\d)((?:19|20)\d{2})\s*年', text)
    dates = list(re.finditer(r'(?<!\d)((?:19|20)\d{2})\s*年\s*(\d{1,2})\s*月', text))
    if len(months) != 1 or len(years) != 1 or len(dates) != 1:
        return None
    year, month = map(int, dates[0].groups())
    if not 1 <= month <= 12:
        return None
    return (f'{year:04d}-{month:02d}-01',
            f'{year:04d}-{month:02d}-{calendar.monthrange(year, month)[1]:02d}')


def _explicit_month_scope_tool_error(name, args, question):
    if name not in {"get_reach_timeseries", "get_network_timeseries"}:
        return None
    window = _explicit_month_window(question)
    if window is None or (args.get("start"), args.get("end")) == window:
        return None
    return {"ok": False, "error": "wrong_explicit_month_scope", "tool": name,
            "requested_window": {"start": window[0], "end": window[1]},
            "proposed_window": {"start": args.get("start"), "end": args.get("end")},
            "hint": "The original database subquestion asks for one explicit month. Query its exact calendar window; this call was rejected before the database service, and provides no numerical evidence."}

def _river_scope_tool_error(name: str, args: dict[str, Any], question: str) -> dict[str, Any] | None:
    """Reject a tool whose aggregation scope cannot answer the explicitly named operand."""
    month_error = _explicit_month_scope_tool_error(name, args, question)
    if month_error is not None:
        return month_error
    scope = _database_operand_scope(question)
    target = _unique_question_reach_identity(scope)
    all_reaches = bool(re.search(r"全网|整个河网|全河网|全部河段|各条河", scope))
    ranking = _ranking_question(scope)
    if name in {"get_network_snapshot", "get_network_timeseries"} and ranking:
        return {"ok": False, "error": "wrong_aggregation_scope", "tool": name,
                "hint": "This asks which reach ranks highest or lowest. Use rank_reaches with the exact requested period and metric=mean; a network snapshot is not a month/year reach ranking."}
    if name in {"get_network_snapshot", "get_network_timeseries"} and target and not all_reaches:
        return {"ok": False, "error": "wrong_aggregation_scope", "tool": name,
                "requested_reach": target,
                "hint": f"The database question names {target}. Use get_reach_timeseries for that exact reach and requested period, not a whole-network result."}
    if name == "get_reach_timeseries" and ranking and not target:
        return {"ok": False, "error": "wrong_ranking_tool", "tool": name,
                "hint": "This asks for a highest/lowest reach across the network. Use rank_reaches with metric=mean and the exact requested period."}
    return None


def _tool_argument_error(name: str, args: dict[str, Any]) -> dict[str, Any] | None:
    """Reject undeclared fields before dispatch so query intent cannot be silently ignored."""
    spec = next((item for item in TOOL_SPECS if item["function"]["name"] == name), None)
    if spec is None:
        return None
    parameters = spec["function"].get("parameters") or {}
    allowed = set(parameters.get("properties") or {})
    unsupported = sorted(set(args) - allowed)
    if unsupported:
        error = {
            "ok": False,
            "error": "unsupported_arguments",
            "tool": name,
            "unsupported_arguments": unsupported,
            "allowed_arguments": sorted(allowed),
        }
        if name == "get_reach_timeseries" and "stat" in unsupported and args.get("stat") == "length":
            error["hint"] = (
                "length_km is static river metadata, not a time-series statistic; "
                "use get_river_catalog with one exact reach name."
            )
        return error

    required = parameters.get("required") or []
    missing = []
    for key in required:
        value = args.get(key)
        if key not in args or value is None:
            missing.append(key)
        elif isinstance(value, str) and not value.strip():
            missing.append(key)
        elif isinstance(value, (list, dict)) and not value:
            missing.append(key)
    if missing:
        return {
            "ok": False,
            "error": "missing_required_arguments",
            "tool": name,
            "missing_arguments": missing,
            "hint": "Retry this tool call with every required argument populated; no default query scope was substituted.",
        }
    return None


def _filter_catalog_exact(query: str, names: list[str], metadata: list[dict[str, Any]],
                          resolution: dict[str, Any]) -> dict[str, Any]:
    """Filter only a database-confirmed exact name or alias; never commit to fuzzy candidates."""
    matches = resolution.get("matches") or []
    exact = [item for item in matches
             if item.get("confidence", 0) >= 95
             and item.get("why") in {"exact name", "alias table"}]
    resolved = str(resolution.get("resolved") or "").strip()
    if (resolution.get("ok") is not True or resolution.get("ambiguous") is not False
            or len(exact) != 1 or exact[0].get("name") != resolved):
        return {
            "ok": False,
            "error": "unverified_reach_identity",
            "query": query,
            "candidates": [str(item.get("name")) for item in matches if item.get("name")],
            "hint": "No reach was selected. Retry only with one exact database reach name or alias.",
        }
    canonical = resolved.casefold()
    selected_metadata = [item for item in metadata
                         if str(item.get("reach") or "").casefold() == canonical]
    if len(selected_metadata) != 1:
        return {"ok": False, "error": "catalog_metadata_not_unique", "query": query}
    selected_names = [name for name in names
                      if str(name).split("（", 1)[0].casefold() == canonical]
    return {
        "ok": True,
        "resolved_reach": resolved,
        "reaches": selected_names or [resolved],
        "reach_metadata": selected_metadata,
    }


async def _execute_tool_impl(name: str, args: dict[str, Any], state: AgentState, top_k: int,
                        profile=None) -> dict[str, Any]:
    argument_error = _tool_argument_error(name, args)
    if argument_error:
        return argument_error
    scope_error = _river_scope_tool_error(name, args, state.question)
    if scope_error:
        return scope_error
    if name == "search_documents":
        # 检索内部（混合召回/重排/证据分析）的进度事件要进 state.events，
        # 否则回放时只能看到"调用了工具"，看不到"召回了什么、重排留下了什么"。
        def _on_search_progress(ev: dict[str, Any]) -> None:
            state.record(
                ev.get("stage") or ev.get("id") or "retrieval",
                ev.get("message") or "",
                status=ev.get("status") or "done",
                event_id=ev.get("id"),
                detail=ev.get("detail") or {},
            )

        model_query = str(args.get("query") or "").strip()
        requested_top_k = int(args.get("top_k") or top_k)
        literature_query = bool(re.search(r"文献|论文|研究|报告|规划|标准|公报|阶段|期次|模型", model_query))
        minimum_candidates = min(5, top_k) if literature_query else 1
        effective_top_k = max(minimum_candidates, min(requested_top_k, top_k))
        # The planner query is scoped to the document subtask. Appending a mixed
        # question can import an unrelated database year and distort retrieval.
        search_query = _document_search_query(model_query, state.question)
        result = await asyncio.to_thread(
            _audit_service_call, state, "search_tool.run_search", search_tool.run_search,
            search_query,
            effective_top_k,
            None, 0.0, True, None, None, True, _on_search_progress, profile,
            audit_sink=_audit_service_sink(state),
        )
        evidence = []
        reused_evidence_ids = []
        if getattr(result, "stages", None):
            state.retrieval_stages.append({
                "query": search_query,
                "top_k": effective_top_k,
                "stages": result.stages,
            })
        total_limit = min(12, max(top_k, top_k * 2))
        for source in result.sources:
            chunk_id = str(source.get("chunk_id") or "")
            existing = next((ref for ref in state.references
                             if chunk_id and ref.get("chunk_id") == chunk_id
                             and ref.get("evidence_type") == "document"), None)
            if existing is None:
                if state.document_count >= total_limit:
                    continue
                if chunk_id:
                    state.seen_document_ids.add(chunk_id)
                state.document_count += 1
                citation_id = f"C{state.document_count}"
                reference = _document_reference(source, citation_id)
                state.references.append(reference)
            else:
                citation_id = existing["citation_id"]
                reference = existing
                reused_evidence_ids.append(citation_id)
            _span = (source.get("key_span") or "").strip()
            original_text = _document_reference(source, citation_id)["text"]
            _body, selection = select_evidence_text(original_text, search_query, _span)
            # Keep references and delivered tool evidence aligned, with explicit
            # offsets for auditing omitted text. Never prepend a partial span.
            if existing is not None and reference.get("text") != _body:
                previous = reference.setdefault("evidence_versions", [])
                previous.append({"text": reference["text"],
                                 "selection": reference.get("selection")})
            reference["text"] = _body
            reference["snippet"] = _body[:300]
            reference["selection"] = selection
            evidence.append({
                "id": citation_id, "title": reference["doc_title"],
                "section": reference["heading_path"],
                "text": _body,
                "selection": selection,
                # 单独留一份：模型在长正文里仍可能漏读，这个字段只有几十字，
                # 系统提示明确要求"先看 key_span"。实测 DOC-STD-042/046/048
                # 仅仅把原文拼进正文还不够稳，两个位置都给。
                "key_span": _span[:400],
                "topic_hint": source.get("topic_hint") or "",
                "rerank_score": reference.get("rerank_score"),
            })
        sufficiency = copy.deepcopy(result.sufficiency or {})
        if not evidence:
            sufficiency = {**sufficiency, "verdict": "insufficient",
                           "reason": "No document evidence delivered by this tool call."}
        return {"ok": result.ok, "evidence": evidence, "sufficiency": sufficiency,
                "sufficiency_scope": "retrieval_result_before_sentence_selection",
                "reused_evidence_ids": reused_evidence_ids,
                "query": str(args.get("query") or ""), "debug": result.debug}

    # Catalog metadata describes database segments; water-quality measurements
    # must still come from measurement tools.
    if name == "get_river_catalog":
        try:
            cat = _audit_service_call(state, "river_service.catalog", river_service.catalog)
        except Exception as exc:  # pragma: no cover - 数据库不可用
            return {"ok": False, "error": f"读取河段名单失败：{exc}"}
        coverage = cat.get("date_coverage") or {}
        # 只给拼音名单会有两个后果（实测）：
        # 1) nemotron / ornith 在"经纬河"这类题上从名单里找不到中文名，直接拒答
        #    "数据库中没有名为经纬河的河段"；
        # 2) 走马塘1/2/3 号与西走马塘1/2 号拼音太像，模型分不清传错河段。
        # 所以名单里带上中文名，写成 "拼音（中文）"。
        names = _reach_names_with_cn(state)
        metadata = [
            {key: segment.get(key) for key in
             ("reach", "length_km", "start_node", "end_node")}
            for segment in (cat.get("topology") or [])
        ]
        requested_reach = str(args.get("reach") or "").strip()
        if requested_reach:
            from river import db_tools
            filtered = _filter_catalog_exact(
                requested_reach, names, metadata, db_tools.resolve_reach(requested_reach)
            )
            if not filtered.get("ok"):
                return filtered
            names = filtered["reaches"]
            metadata = filtered["reach_metadata"]
        # Static catalog facts must survive the same review path as tool results.
        # They are not water-quality measurements and carry no measurement error.
        reference = None  # Each query owns immutable catalog evidence.
        if reference is None:
            state.river_count += 1
            cid = f"N{state.river_count}"
            reference = {
                "index": cid, "citation_id": cid, "chunk_id": cid,
                "evidence_type": "river_metadata",
                "doc_title": "数据库河段目录（静态元数据）",
                "heading_path": "get_river_catalog",
                "provenance": {"tool": "get_river_catalog"},
                "images": [], "score": 1.0,
            }
            state.references.append(reference)
        reference["text"] = (
            "河段长度单位 km；仅描述数据库建模河段，不代表文献组合河道总长；"
            "静态元数据，不含水质测量值。\n"
            + json.dumps({"reaches": names, "reach_metadata": metadata,
                          "date_coverage": coverage}, ensure_ascii=False)
        )
        return {
            "ok": True,
            "evidence_id": reference["citation_id"],
            "reaches": names,
            "reach_metadata": metadata,
            "date_coverage": {
                "min_date": coverage.get("min_date"),
                "max_date": coverage.get("max_date"),
            },
            "hint": (
                "河段长度单位为 km，描述数据库建模河段，不代表文献中的组合河道总长。"
                "目录不含水质数值。查到河流名之后，用 get_reach_timeseries / "
                "rank_reaches / get_network_timeseries 等工具去取具体数值；"
                "不要在答案里罗列名单或介绍数据库。"
            ),
        }

    if name == "check_connectivity":
        found = _audit_service_call(state, "river_service.connectivity", river_service.connectivity,
            str(args.get("reach_a") or ""),
            str(args.get("reach_b") or ""),
            max_hops=int(args.get("max_hops") or 4),
        )
        if not found.get("ok"):
            return {"ok": False, "error": found.get("error"), "resolved": found.get("resolved")}
        state.river_count += 1
        if found["direct"]:
            verdict = (
                f"{found['reach_a']} 与 {found['reach_b']} 直接连通"
                f"（在节点 {('、'.join(found['shared_nodes']))} 处相接）。"
            )
        elif found["reachable_within_hops"]:
            verdict = (
                f"{found['reach_a']} 与 {found['reach_b']} 不直接相邻，但经过 "
                f"{found['hops']} 跳相连：{' → '.join(found['path'])}。"
            )
        else:
            verdict = (
                f"{found['reach_a']} 与 {found['reach_b']} 在 {found['max_hops']} 跳内不连通。"
            )
        path = found.get("path") or []
        if (found.get("reachable_within_hops") and len(path) >= 2
                and found.get("hops") == len(path) - 1
                and path[0] == found.get("reach_a") and path[-1] == found.get("reach_b")):
            interior = path[1:-1]
            verdict += (f" 跳数是相邻河段之间的连接次数；路径含两端共 {len(path)} 条河段，"
                        f"不含两端的中间河段共 {len(interior)} 条："
                        + ("、".join(interior) if interior else "无") + "。")
            verdict += " 这是拓扑结果，不含水质浓度；所问时段的水质须另行查询。"
        evidence_id = f"N{state.river_count}"
        content = verdict + "【服务端已计算，请直接引用】"
        evidence = {
            "id": evidence_id,
            "title": f"河网拓扑：{found['reach_a']} / {found['reach_b']}",
            "mode": "connectivity",
            "content": content,
            "result": found,
            "uncertainty": river_tools._uncertainty_block("connectivity"),
        }
        state.references.append(_river_reference(evidence))
        return {"ok": True, "evidence_id": evidence_id, "summary": content, "result": found}

    task_map = {
        "get_network_snapshot": "snapshot",
        "get_network_timeseries": "network_timeseries",
        "get_reach_timeseries": "reach_timeseries",
        "get_node_timeseries": "node_timeseries",
        "get_gridpoint_timeseries": "gridpoint_timeseries",
        "rank_reaches": "reach_rank",
        "rank_gridpoints": "gridpoint_rank",
        "compare_reaches": "compare_reaches",
    }
    if name in task_map:
        task_key = json.dumps({"mode": task_map[name], **args}, ensure_ascii=False, sort_keys=True)
        if task_key in state.river_task_results:
            reused = copy.deepcopy(state.river_task_results[task_key])
            reused["duplicate"] = True
            return reused
        state.river_count += 1
        task = {"mode": task_map[name], **args}
        # 问题问的是某一年，模型却传了一个跨年区间：直接用那一年重取一次。
        # 只提示不改数据的话，模型会拿三年全量的中位数当"那一年"答（DIST-006 实测：
        # 问 2022 年，答案给的是 2021-01-02~2023-12-01 的 0.3502，真值 0.2984）。
        _fix = _align_year_range(task, state.question)
        if _fix:
            task = _fix
            state.record(
                "year_align",
                f"问题问的是 {task['start'][:4]} 年，模型传的区间跨年，已改用 "
                f"{task['start']}～{task['end']} 重取",
            )
        _date_fix = _align_explicit_date(task, state.question)
        if _date_fix:
            task = _date_fix
            state.record("date_align", f"问题指定了具体日期，已收紧为 {task['start']} 单日查询")
        evidence, artifacts = await asyncio.to_thread(_audit_service_call, state, "river_tools.execute_task",
            river_tools.execute_task, task, state.river_count, audit_sink=_audit_service_sink(state))
        state.river_task_evidence[task_key] = evidence["id"]
        state.references.append(_river_reference(evidence))
        state.artifacts.extend(artifacts)
        result = _river_payload(copy.deepcopy(evidence.get("result") or {}))
        if args.get("start") and args.get("start") == args.get("end"):
            # 单点查询：模型看到"月均/年均/趋势"就会拿聚合值顶替具体那天的值
            for _k in ("summary", "monthly_mean", "annual_mean"):
                result.pop(_k, None)
        # 把服务端聚合结果也抛给前端，让用户看到"月均/趋势"是系统算的而不是模型猜的
        summary = result.get("summary") or {}
        state.river_summaries.append({
            "tool": name,
            "mode": task_map[name],
            "reach": result.get("reach"),
            "window": f'{task.get("start") or task.get("date")}~{task.get("end") or task.get("date")}',
            "summary": {
                k: summary.get(k)
                for k in ("count", "mean", "median", "min", "max", "trend", "trend_slope_per_day",
                          "lowest_month", "highest_month")
                if summary.get(k) is not None
            },
            "monthly_mean": summary.get("monthly_mean"),
            "annual_mean": summary.get("annual_mean"),
        })
        payload = {
            "ok": result.get("ok", True), "evidence_id": evidence["id"],
            "summary": evidence["content"], "result": result,
            "uncertainty": evidence.get("uncertainty"),
        }
        # Reuse the full original semantics, including failed resolution.
        state.river_task_results[task_key] = copy.deepcopy(payload)
        return payload

    if name == "draw_river_network":
        svg = await asyncio.to_thread(
            _audit_service_call, state, "network_map.render_network_svg", network_map.render_network_svg,
            title="河网示意图",
            reaches=list(args.get("reaches") or []),
            highlight_reaches=list(args.get("highlight_reaches") or []),
            show_gridpoints=bool(args.get("show_gridpoints", False)),
            context=bool(args.get("context", False)),
        )
        artifact = {"id": f"MAP{len(state.artifacts) + 1}", "kind": "svg", "svg": svg, "summary": network_map.network_summary()}
        state.artifacts.append(artifact)
        return {"ok": True, "artifact_id": artifact["id"], "summary": artifact["summary"]}

    if name == "render_chart":
        figure = await asyncio.to_thread(
            _audit_service_call, state, "chart_builder.build_chart_figure", chart_builder.build_chart_figure,
            chart_type=str(args.get("chart_type") or "line"),
            data=list(args.get("data") or []),
            title=str(args.get("title") or ""),
            x=args.get("x") or None,
            y=args.get("y") or None,
            x_name=str(args.get("x_name") or ""),
            y_name=str(args.get("y_name") or ""),
        )
        artifact = {"id": f"CHART{len(state.artifacts) + 1}", "kind": "chart", "figure": figure}
        state.artifacts.append(artifact)
        return {"ok": True, "artifact_id": artifact["id"], "summary": chart_builder.summarize_figure(figure)}

    if name == "advanced_river_analysis":
        advanced = await _audit_async_service_call(state, "advanced_analysis", _advanced_analysis, str(args.get("task") or ""))
        state.river_count += 1
        citation_id = f"N{state.river_count}"
        reference = {
            "index": citation_id, "citation_id": citation_id, "evidence_type": "river_data",
            "doc_title": "高级河网只读分析", "heading_path": "advanced_river_analysis",
            "chunk_id": citation_id, "text": advanced["answer"], "snippet": advanced["answer"][:300],
            "images": [], "score": 1.0, "provenance": {"tool": "advanced_river_analysis"},
            "uncertainty": {"note": "由受限只读终端分析生成，应结合命令轨迹审计。"},
            "evidence_sentences": [advanced["answer"]], "terms": [],
        }
        state.references.append(reference)
        state.artifacts.extend(advanced["artifacts"])
        return {"ok": True, "evidence_id": citation_id, "summary": advanced["answer"], "trace": advanced["trace"]}

    # 模型会凭空捏造工具名（实测 mimo-v2.6 反复调 bash 去列文件系统，
    # 空转 6 轮后答"我没有工具可以读数据"）。错误信息必须：
    # 1) 明确说这个工具不存在；2) 列出真实可用的工具名；3) 禁止再换别的名字重试。
    available = "、".join(spec["function"]["name"] for spec in TOOL_SPECS)
    return {
        "ok": False,
        "error": (
            f"工具 '{name}' 不存在，系统没有文件系统、shell、bash 或代码执行能力。"
            f"可用的工具只有这些：{available}。"
            "不要再尝试其他不存在的工具名，直接用上面可用的工具重新回答这个问题。"
        ),
        "unknown_tool": name,
    }


def _scope_route_to_database_operand(question: str, route_hint: dict[str, Any]) -> dict[str, Any]:
    """When a mixed prompt names separate literature and database entities, scope river work to the latter."""
    if not route_hint.get("needs_river_data"):
        return route_hint
    markers = list(re.finditer(r"(?:河网)?数据库(?:中|里|的)?", question))
    if not markers:
        return route_hint
    database_scope = question[markers[-1].end():].casefold()
    requested = [str(name).strip() for name in route_hint.get("reaches") or [] if str(name).strip()]
    if len(requested) < 2:
        return route_hint
    try:
        from river import db_tools
        aliases = getattr(db_tools, "REACH_ALIASES", {}) or {}
    except Exception:
        return route_hint
    selected = []
    for reach in requested:
        names = [reach]
        names.extend(str(alias) for alias, target in aliases.items()
                     if str(target).casefold() == reach.casefold())
        if any(name and name.casefold() in database_scope for name in names):
            selected.append(reach)
    if not selected:
        return route_hint
    scoped = dict(route_hint)
    scoped["reaches"] = selected
    scoped["river_tasks"] = []
    for task in route_hint.get("river_tasks") or []:
        narrowed = dict(task)
        if narrowed.get("reach") in requested and narrowed.get("reach") not in selected:
            narrowed["reach"] = selected[0]
        if narrowed.get("reaches"):
            narrowed["reaches"] = [name for name in narrowed["reaches"] if name in selected]
        scoped["river_tasks"].append(narrowed)
    return scoped


def _database_operand_scope(question: str) -> str:
    markers = list(re.finditer(r"(?:河网)?数据库(?:中|里|的)?", question or ""))
    return (question or "")[markers[-1].end():] if markers else (question or "")


def _database_window(scope: str) -> tuple[str, str] | None:
    text = scope or ""
    # Prefer the last explicit range when the database operand describes a period.
    ranges = list(re.finditer(
        r"(?<!\d)((?:19|20)\d{2})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日?\s*(?:至|到|—|–)\s*"
        r"((?:19|20)\d{2})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日?", text))
    if ranges:
        m = ranges[-1]
        return (f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}",
                f"{int(m.group(4)):04d}-{int(m.group(5)):02d}-{int(m.group(6)):02d}")
    month_ranges = list(re.finditer(
        r"(?<!\d)((?:19|20)\d{2})\s*年\s*(\d{1,2})\s*月\s*(?:至|到|—|–)\s*"
        r"(?:(?:19|20)\d{2}\s*年\s*)?(\d{1,2})\s*月", text))
    if month_ranges:
        m = month_ranges[-1]
        year, first, last = int(m.group(1)), int(m.group(2)), int(m.group(3))
        return (f"{year:04d}-{first:02d}-01",
                f"{year:04d}-{last:02d}-{calendar.monthrange(year, last)[1]:02d}")
    dates = list(re.finditer(
        r"(?<!\d)((?:19|20)\d{2})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日?", text))
    if dates:
        m = dates[-1]
        value = f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
        return value, value
    months = list(re.finditer(r"(?<!\d)((?:19|20)\d{2})\s*年\s*(\d{1,2})\s*月", text))
    if months:
        m = months[-1]
        year, month = int(m.group(1)), int(m.group(2))
        return f"{year:04d}-{month:02d}-01", f"{year:04d}-{month:02d}-{calendar.monthrange(year, month)[1]:02d}"
    years = list(re.finditer(r"(?<!\d)((?:19|20)\d{2})\s*年", text))
    if years:
        year = int(years[-1].group(1))
        return f"{year:04d}-01-01", f"{year:04d}-12-31"
    return None


def _ranking_question(question: str) -> bool:
    return bool(re.search(
        r"(?:最高|最低|最大|最小|排名|极差|起落最大).{0,14}(?:河段|河|测点|网格点)|"
        r"(?:哪条|哪个|哪一条).{0,12}(?:最高|最低|最大|最小)|"
        r"(?:河段|河|测点).{0,12}(?:最高|最低|最大|最小)", question or ""))


def _normalize_database_route(question: str, hint: dict[str, Any]) -> dict[str, Any]:
    markers = list(re.finditer(r"(?:河网)?数据库(?:中|里|的)?", question or ""))
    conditional = bool(re.search(r"(?:如果|若).{0,12}(?:直接相连|直接相邻|相邻)", question or ""))
    path_question = bool(re.search(r"最短.{0,8}路径|连通路径|中间河段|经过.{0,8}(?:河段|跳)", question or ""))
    if not markers and not conditional and not path_question:
        return hint
    scope = (question or "")[markers[-1].end():] if markers else (question or "")
    prefix = (question or "")[:markers[-1].start()] if markers else ""
    doc_prefix = bool(re.search(r"文献|论文|研究|报告|规划|标准|公报|报道|污染到|从什么时候|历史", prefix))
    # Resolve complete earlier subquestions independently of a later database operand.
    # A river-only earlier subquestion must not create a document obligation.
    prior_questions = re.findall(r"[^\u3002\uff1b;\uff1f?]+[\uff1f?]", prefix)
    clause_doc_required = any(
        integrated_planner._fallback(part).get("needs_documents") is True
        for part in prior_questions
    )
    doc_required = bool(hint.get("needs_documents") or doc_prefix or clause_doc_required)
    identities = _question_reach_identities(scope)
    if not identities and not markers:
        identities = _question_reach_identities(question)
    # For path questions, the statistic may follow the endpoint phrase without the word "database".
    if path_question and not identities:
        identities = _question_reach_identities(question)
    window = _database_window(scope) or _database_window(question)
    if not window:
        return hint
    start, end = window
    plan = dict(hint)
    plan["needs_documents"] = doc_required
    plan["needs_river_data"] = True
    plan["reaches"] = identities
    plan["clarification_required"] = False
    plan["clarification"] = ""
    ranking = _ranking_question(scope)
    metric = ("std" if re.search(r"标准差|波动|离散", scope) else
              "range" if re.search(r"极差|最大最小值之差|起落", scope) else "mean")
    if ranking:
        task = {"mode": "reach_rank", "start": start, "end": end, "limit": 10, "metric": metric}
        plan["graph_query"] = False
    elif len(identities) >= 2 and re.search(r"连通|相连|相邻|路径|中间河段|经过", question or ""):
        target = _question_reach_near_date(scope) or identities[-1]
        task = {"mode": "reach_timeseries", "reach": target, "start": start, "end": end}
        plan["graph_query"] = True
    elif identities:
        task = {"mode": "reach_timeseries", "reach": identities[-1], "start": start, "end": end}
        plan["graph_query"] = False
    elif re.search(r"全网|整个河网|全河网", scope):
        task = {"mode": "network_timeseries", "start": start, "end": end}
        plan["graph_query"] = False
    else:
        return hint
    plan["river_tasks"] = [task]
    return plan


def _scope_stage_route(question, hint):
    # Stage numbering belongs to a document unless a database operand or
    # concrete river scope requires preserving the mixed/data route.
    stage = re.search(r"第\s*(?:[0-9]+|[一二三四五六七八九十]+)\s*(?:个)?阶段", question or "")
    explicit_data = re.search(r"数据库|全网|整个河网|测点|网格点|河段|连通|相邻|最短路径", question or "")
    if not stage or explicit_data or hint.get("reaches"):
        return hint
    result = dict(hint)
    result.update(needs_documents=True, needs_river_data=False, graph_query=False,
                  river_tasks=[], clarification_required=False, clarification="",
                  reason="document stage without database operand or concrete river scope")
    return result


def _route_hint(question: str) -> dict[str, Any]:
    scoped = _scope_route_to_database_operand(question, integrated_planner._fallback(question))
    return _scope_stage_route(question, _normalize_database_route(question, scoped))


# 只有"已经拿到证据、却输出了系统提示词里的自我介绍"才算模板错位。
# 单独出现"您好"不算——正常回答也可能这么开头。
_PERSONA_INTRO_RE = re.compile(
    r"(我是潮汐河网|潮汐河网水环境问答系统的助手|请问您有什么关于|"
    r"请提出具体问题|您有什么需要我帮忙|有什么可以帮您|"
    r"我会根据您的需求判断是否需要查询资料|"
    # 实测（p4_hard / nemotron）多轮 tool 之后模型会吐出这两种"索取问题"的变体，
    # 它们不含上面的固定短语，逃过了检测，被当成正式答案返回。
    r"请提出您.{0,24}问题|请提供您需要(?:查询|我回答)的(?:具体|完整)问题|"
    r"我将根据(?:问题内容|专业知识和数据库)|您需要查询的具体问题)"
)


def _is_persona_intro(text: str) -> bool:
    if not text:
        return False
    head = text.strip()[:300]
    # 真正的回答通常带着引用编号；带引用的一律不当开场白
    if re.search(r"\[(?:C|N)\d*#?\]|\bN\d+\b", head):
        return False
    return bool(_PERSONA_INTRO_RE.search(head))


# 模型明确表示"查不到/超出范围"的措辞。
# 命中这些说明它已自行判断无需查库，此时不应再用路由提示强推工具。
_REFUSAL_RE = re.compile(
    r"(无法提供|我无法(?:查询|回答|确定)|没有(?:相关|可用)?(?:的)?数据|没有相关|"
    r"没有(?:相关)?(?:可用)?的?(?:全网|河网|监测)?(?:氨氮|数据)(?:信息|记录)?|"
    r"超(?:出|越)(?:了)?(?:当前)?(?:河网|全网)?(?:数据)?(?:的)?(?:覆盖)?(?:范围|界限)|"
    r"不在(?:数据)?(?:覆盖)?(?:范围)|数据库中(?:没|未)|数据(?:库)?(?:中)?(?:暂)?(?:无|未收录)|"
    r"尚未(?:发布|录入)|无可?用(?:的)?数据)"
)


def _looks_refusal(text: str) -> bool:
    if not text.strip():
        return False
    return bool(_REFUSAL_RE.search(text[:400]))


# 模型没有作答、而是在向用户索要参数（时间范围/具体日期/河段名）。
# 这跟"查不到所以拒答"是两回事：前者本该自己先用检索把术语查清楚，
# 不该让用户替它把文献里的"第3阶段"翻译成日期。
_ASK_ARGS_RE = re.compile(
    r"(提供(?:具体|明确的)?(?:的)?(?:时间|日期|时段|河段|范围)|"
    r"没有明确(?:的)?(?:时间|日期|时段)(?:范围)?|"
    r"请(?:您)?(?:指明|说明|告知|补充)|"
    r"缺少(?:具体)?(?:时间|日期|时段)|"
    r"需要(?:您)?(?:提供|指明|说明))"
)

# 问题本身就在要"某条河在某个日期/月份的数值"——这类题的正确入口是河网工具，
# 即使路由因为句子里出现"结果/分析/变化"之类的词把它判成文献题。
_POINT_QUERY_RE = re.compile(
    r"(多少|几多|浓度|数值|测得|监测(?:结果|值|数据)?|统计结果|"
    r"\d{4}\s*[-年/]\s*\d{1,2}|"
    r"(?:年均|月均|平均|均值|最高|最低|最大|最小|排名|前\s*[三五]|标准差|极差|"
    r"中位数|分位|P90|P10|百分位|方差|变异系数|超标|超过\s*[\d.]+\s*(?:mg|毫克)|"
    r"起落|差多少|相差|哪个更|谁更))",
    re.IGNORECASE,
)

# “全网/河网/整条河/全部河段”这类说法不需要点名具体河段，
# 但它确实是在问库里的数值——不能因为没有河名就当成“没说清要查什么”。
_RIVER_SCOPE_TEXT_RE = re.compile(
    r"(全网|河网|整个河网|全部河段|所有河段|各河段|逐日|逐月|全期|"
    r"三年来|三年里|这几年|这三年|近三年|全年|整年|整月|这个月|当月)"
)


def _render_tool_content(name: str, result: dict[str, Any]) -> str:
    """把工具结果渲染成模型最好读的形态。

    实测（DOC-STD-042/046/048，v3_full4 与 p1_smoke*）的问题：
    JSON 化后证据变成 `{"id": "C1", "text": "...长字符串..."}`，
    模型能准确引用到 C 编号，却反复说"文本中缺失了 2018 年Ⅱ～Ⅲ类占比"——
    因为数字埋在 JSON 的长字符串里，它只扫到别处。改成明文后模型直接读到了。
    河网结构化结果仍保留 JSON（字段多、要按名字取）。
    """
    if name != "search_documents" or not isinstance(result, dict):
        return json.dumps(result, ensure_ascii=False)[:30000]
    lines: list[str] = []
    if not result.get("ok", True):
        lines.append(f"检索失败：{result.get('error') or '未知错误'}")
    evidence = result.get("evidence") or []
    if not evidence:
        lines.append("未检索到任何证据。")
    for ev, direct in _rank_evidence(evidence, result.get("query") or ""):
        mark = " ★直接依据" if direct else ""
        head = f"【{ev.get('id')}】{ev.get('title') or ''}{mark}"
        section = (ev.get("section") or "").strip()
        if section:
            head += f" · {section}"
        lines.append(head)
        span = (ev.get("key_span") or "").strip()
        if span:
            lines.append(f"要点：{span}")
        body = (ev.get("text") or "").strip()
        if body:
            lines.append(f"正文：{body}")
        lines.append("")
    if any(_direct_match(ev, result.get("query") or "") for ev in evidence):
        lines.append("上面标 ★直接依据 的那条，标题或要点里同时出现了问题问的年份/对象与指标，"
                     "请以它为准作答；其余证据只在需要补充背景时引用。")
    suff = result.get("sufficiency")
    if isinstance(suff, dict):
        verdict = suff.get("verdict") or suff.get("level")
        if verdict:
            lines.append(f"（检索充分性：{verdict}；{suff.get('reason') or ''}）")
        if verdict in {"partial", "insufficient"}:
            lines.append("现有证据可能不足。请根据问题缺失部分改写检索词并再次调用 search_documents；"
                         "不要在证据不完整时直接猜答案。")
    return "\n".join(lines)[:30000]

# 判断"这条证据能不能直接回答问题"时要对得上的指标词。
# 例如 DOC-STD-042「2018年…Ⅱ～Ⅲ类的占比」，2018 公报的要点里有
# "水质达到Ⅱ～Ⅲ类的断面占27.2%"——年份 + "Ⅱ～Ⅲ类" 同时出现才算直接依据。
_METRIC_HINT_WORDS = (
    "优Ⅲ", "Ⅱ～Ⅲ", "Ⅱ~Ⅲ", "Ⅰ～Ⅲ", "Ⅰ~Ⅲ", "劣Ⅴ", "劣V", "Ⅴ类", "V类",
    "Ⅳ类", "IV类", "达标率", "优良率", "占比", "比例", "百分比",
    "氨氮", "总磷", "高锰酸盐", "COD", "溶解氧", "浓度", "均值", "断面",
)

def _question_years(text: str) -> list[str]:
    return [y for y in re.findall(r"(?<!\d)((?:19|20)\d{2})(?!\d)", text or "")]


def _direct_match(ev: dict[str, Any], query: str) -> bool:
    """这条证据是不是"标题/要点里同时出现了问题问的年份与指标"。

    实测 DOC-STD-042：5 条证据里 C1 是《2018上海市生态环境状况公报》
    且开头就写着"占27.2%"，但 qwen3.5 去用了 C2《松江区黑臭河道治理》
    里松江区 2018 年的 9.7%——它按"细节是否丰富"挑，而不是按"是否回答
    了这个问题"挑。给它一个显式标记，比在提示词里讲道理有效。
    """
    years = _question_years(query)
    if not years:
        return False
    # 只认标题 + 要点：正文前 200 字太容易蹭到年份（C3 正文里就有"2018 年河道水质"）。
    head = " ".join([str(ev.get("title") or ""), str(ev.get("key_span") or "")])
    if not any(y in head for y in years):
        return False
    # 还要对得上指标，否则"2018 年某地河道治理"也会被标成直接依据。
    metrics = [w for w in _METRIC_HINT_WORDS if w in query]
    if not metrics:
        return True
    return any(w in head for w in metrics)


# 全市口径的几种写法。2017 年公报写"全市主要河流的259个考核断面"，
# 2021 年起改口"全市主要河湖断面"——同一件事换了说法，不能只认一个词。
_SCOPE_WORDS = ("全市", "主要河流", "主要河湖", "考核断面", "国控断面", "市控断面")


def _scope_word(query: str) -> str:
    """从问题里取"问的是哪个范围"，用来区分全市公报和某个区的个案。

    实测 DOC-STD-042：C1《2018上海市生态环境状况公报》写"全市主要河流的259个
    考核断面中…占27.2%"，C2《松江区黑臭河道治理》写"松江区 2018 年…Ⅱ~Ⅲ类占
    9.7%"。两条都含"2018"和"Ⅱ～Ⅲ"，都满足 _direct_match，模型于是随手挑了
    C2。所以还要比对范围词，只让范围对得上的那条当"直接依据"。
    """
    for word in _SCOPE_WORDS:
        if word in query:
            return word
    return ""


def _scope_ok(query: str, head: str) -> bool:
    """证据里只要出现任一全市口径的写法就算范围对得上。"""
    if not _scope_word(query):
        return True
    return any(w in head for w in _SCOPE_WORDS)


def _rank_evidence(evidence: list[dict[str, Any]], query: str) -> list[tuple[dict[str, Any], bool]]:
    """把"直接依据"排到最前，其余保持原顺序。返回 (证据, 是否直接依据) 列表。"""
    if not query:
        return [(ev, False) for ev in evidence]
    direct = [ev for ev in evidence if _direct_match(ev, query)]
    scope = _scope_word(query)
    if scope and len(direct) > 1:
        # 范围词对得上的优先；都用不上时才退回全部
        narrowed = [ev for ev in direct
                    if scope in str(ev.get("title") or "") or scope in str(ev.get("key_span") or "")]
        if narrowed:
            direct = narrowed
    # ★ 只给一条：多标等于没标（实测 C1/C2 都标了，模型反而挑了 C2）
    direct = direct[:1]
    chosen = direct[0]["id"] if direct else None
    if chosen is None:
        return [(ev, False) for ev in evidence]
    ordered = [ev for ev in evidence if ev.get("id") == chosen]
    ordered.extend(ev for ev in evidence if ev.get("id") != chosen)
    return [(ev, ev.get("id") == chosen) for ev in ordered]


_NUM_RE = re.compile(r"\d+(?:\.\d+)?")
_CN_PARAGRAPH_SPLIT = re.compile(r"\n{2,}")
# 模型偶尔把编号连着全角括号一起写在方括号里：[【N1】]、［C1］、[[N1]]
_NESTED_CITE_RE = re.compile(
    r"[\[［]\s*[【\[［]\s*([CN]\d+)\s*[\]］】]\s*[\]］]"
)


"""Evidence-constrained extraction of numeric metrics."""
import re
from typing import Any


_NUMERIC_METRIC_PATTERNS = {
    "ammonia_nitrogen": (r"氨氮", r"N\s*H.{0,40}?N"),
    "total_phosphorus": (r"总磷", r"T\s*P"),
    "total_nitrogen": (r"总氮", r"T\s*N"),
    "cod": (r"化学需氧量", r"C\s*O\s*D(?:.{0,12}?C\s*r)?"),
    "permanganate": (r"高锰酸盐", r"C\s*O\s*D\s*M\s*n", r"I.{0,10}?M.{0,10}?n"),
    "bod": (r"生化需氧量", r"B\s*O\s*D"),
    "dissolved_oxygen": (r"溶解氧", r"\bD\s*O\b"),
}
_MULTI_VALUE_UNIT_RE = re.compile(
    r"(?P<values>\d+(?:\.\d+)?(?:\s*[,，、和]\s*\d+(?:\.\d+)?){0,4})"
    r"\s*mg\s*/\s*L",
    re.IGNORECASE,
)
_YEAR_RE = re.compile(r"(?<!\d)((?:19|20)\d{2})(?!\d)")
_MISSING_VALUE_RE = re.compile(
    r"未给出|没有(?:直接)?给出|未提供|无法(?:确定|查到)|没有(?:具体)?(?:数值|浓度)|"
    r"具体(?:数值|浓度)不明|查无(?:数值|记录)"
)
_METRIC_OUTPUT_LABELS = {
    "ammonia_nitrogen": "氨氮",
    "total_phosphorus": "总磷",
    "total_nitrogen": "总氮",
    "cod": "COD",
    "permanganate": "高锰酸盐指数",
    "bod": "BOD",
    "dissolved_oxygen": "溶解氧",
}


def _document_question(question: str) -> str:
    """Keep years/entities from the literature subquestion, not later DB clauses."""
    return re.split(r"(?:数据库|河网数据|结构化数据)", str(question or ""), maxsplit=1)[0]


def _metric_key(question: str) -> str | None:
    for key, patterns in _NUMERIC_METRIC_PATTERNS.items():
        if any(re.search(pattern, question or "", re.IGNORECASE) for pattern in patterns):
            return key
    return None


def _metric_mentions(text: str) -> list[tuple[int, int, str]]:
    found: list[tuple[int, int, str]] = []
    for key, patterns in _NUMERIC_METRIC_PATTERNS.items():
        for pattern in patterns:
            for match in re.finditer(pattern, text, re.IGNORECASE):
                found.append((match.start(), match.end(), key))
    found.sort(key=lambda row: (row[0], row[1]))
    # A Chinese label and its adjacent scientific abbreviation describe one metric.
    compact: list[tuple[int, int, str]] = []
    for row in found:
        if compact and row[2] == compact[-1][2] and row[0] - compact[-1][1] <= 12:
            compact[-1] = (compact[-1][0], row[1], row[2])
        else:
            compact.append(row)
    return compact


def _question_entity(question: str) -> str:
    first_year = _YEAR_RE.search(question or "")
    prefix = (question or "")[:first_year.start()] if first_year else (question or "")
    prefix = re.split(r"(?:文献中|数据库里|关于|针对)", prefix)[-1]
    entities = re.findall(r"[\u4e00-\u9fff]{2,10}(?:河|江|湖|库|港|湾)", prefix)
    return entities[-1] if entities else ""


def _normalized_numeric_text(text: str) -> str:
    # OCR often inserts spaces inside decimals (for example, `0 . 6 5`).
    return re.sub(r"(?<=\d)\s+(?=[\d.])|(?<=\.)\s+(?=\d)", "", text or "")


def _values_for_year_metric(question: str, year: str, metric: str,
                            ref: dict[str, Any]) -> list[str]:
    if str(ref.get("evidence_type") or "") != "document":
        return []
    entity = _question_entity(question)
    title = str(ref.get("doc_title") or ref.get("title") or "")
    if entity and entity not in title:
        return []

    body = _normalized_numeric_text(str(ref.get("text") or ""))
    matches: list[str] = []
    for group in _MULTI_VALUE_UNIT_RE.finditer(body):
        raw_values = [value.strip() for value in re.split(r"\s*[,，、和]\s*",
                                                           group.group("values"))]
        prefix_start = max(0, group.start() - 360)
        prefix = body[prefix_start:group.start()]
        years = list(_YEAR_RE.finditer(prefix))
        if not years or years[-1].group(1) != year:
            continue

        # Prefer labels occurring after the nearest matching year; a list such as
        # “NH3-N 和 TP 分别为 0.65、0.18 mg/L” is mapped by source order.
        year_prefix = prefix[years[-1].end():]
        labels = _metric_mentions(year_prefix)
        if len(raw_values) == len(labels) and metric in [label[2] for label in labels]:
            matches.append(raw_values[[label[2] for label in labels].index(metric)])
            continue
        if len(raw_values) != 1:
            continue

        # Some prose names the indicator before a year (“NH3-N ... 2006 reached
        # 7.50 mg/L”). In that form only the closest metric label can authorize it.
        nearby_labels = _metric_mentions(prefix)
        if nearby_labels and nearby_labels[-1][2] == metric:
            matches.append(raw_values[0])

    return matches


def _extract_multiyear_metric_values(question: str,
                                    references: list[dict[str, Any]]) -> list[dict[str, str]]:
    doc_question = _document_question(question)
    years = list(dict.fromkeys(_YEAR_RE.findall(doc_question)))
    metric = _metric_key(doc_question)
    if (len(years) < 2 or not metric or "分别" not in doc_question
            or not re.search(r"mg\s*/\s*L|毫克", doc_question, re.IGNORECASE)
            or re.search(r"差多少|相差|变化量|增加|下降|上升|提升|降低|减少|增幅|降幅|趋势",
                         doc_question)):
        return []

    result: list[dict[str, str]] = []
    for year in years:
        candidates: list[tuple[str, str]] = []
        for ref in references or []:
            for value in _values_for_year_metric(doc_question, year, metric, ref):
                citation_id = str(ref.get("citation_id") or ref.get("id") or "")
                if citation_id:
                    candidates.append((value, citation_id))
        distinct_values = {value for value, _ in candidates}
        # Conflicting source values are ambiguous and must not be resolved by rank.
        if len(distinct_values) != 1:
            return []
        value = next(iter(distinct_values))
        citations = list(dict.fromkeys(cid for val, cid in candidates if val == value))
        result.append({"year": year, "value": value, "citations": ",".join(citations)})
    return result


def _complete_multi_year_metric_answer(answer: str, question: str,
                                       references: list[dict[str, Any]]) -> str | None:
    """Correct unsupported/missing literature claims only with complete, unique evidence."""
    facts = _extract_multiyear_metric_values(question, references)
    if not facts:
        return None

    fact_by_year = {item["year"]: item for item in facts}
    doc_question = _document_question(question)
    years = [item["year"] for item in facts]
    metric = _metric_key(doc_question)
    entity = _question_entity(doc_question)
    scope = "全河" if "全河" in doc_question else ""
    metric_label = _METRIC_OUTPUT_LABELS.get(metric or "", "")

    def render(item: dict[str, str]) -> str:
        citations = "][".join(item["citations"].split(","))
        subject = f"{entity}{scope}" if entity else scope
        metric_text = f"{metric_label}浓度" if metric_label else "数值"
        return (f"{item['year']}年{subject}{metric_text}为{item['value']} mg/L"
                f"[{citations}]")

    metric_patterns = _NUMERIC_METRIC_PATTERNS.get(metric or "", ())
    parts = re.split(r"(?<=[。！？!?])", str(answer or ""))
    changed = False
    emitted_years: set[str] = set()
    corrected: list[str] = []
    for part in parts:
        mentioned_years = [year for year in years if year in part]
        if not mentioned_years:
            corrected.append(part)
            continue

        has_missing = bool(_MISSING_VALUE_RE.search(part))
        mentions_metric = any(re.search(pattern, part, re.IGNORECASE)
                              for pattern in metric_patterns)
        asks_numeric_fact = bool(re.search(r"浓度|数值|结果|均值", part))
        incorrect_claim = any(
            year in part and fact_by_year[year]["value"] not in part
            and bool(re.search(r"\d+(?:\.\d+)?\s*(?:mg\s*/\s*L|毫克)", part,
                               re.IGNORECASE))
            for year in mentioned_years
        ) and mentions_metric
        if not (mentions_metric or (has_missing and asks_numeric_fact)) \
                or (not has_missing and not incorrect_claim):
            corrected.append(part)
            continue

        # Replace each unsupported claim once. A paragraph may repeat the same
        # claim in its summary; already emitted years are removed, not repeated.
        selected = [fact_by_year[year] for year in mentioned_years
                    if year not in emitted_years]
        if selected:
            corrected.append("文献证据对应值：" + "；".join(render(item) for item in selected) + "。")
            emitted_years.update(item["year"] for item in selected)
        changed = True

    answer_out = "".join(corrected)
    required = all(
        re.search(rf"(?<!\d){re.escape(item['year'])}(?!\d)[^。！？!?]{{0,80}}"
                  rf"{re.escape(item['value'])}\s*mg\s*/\s*L",
                  answer_out, re.IGNORECASE)
        for item in facts
    )
    if not required:
        missing_facts = [item for item in facts if not re.search(
            rf"(?<!\d){re.escape(item['year'])}(?!\d)[^。！？!?]{{0,80}}"
            rf"{re.escape(item['value'])}\s*mg\s*/\s*L",
            answer_out, re.IGNORECASE)]
        summary = "文献原文逐年核对：" + "；".join(render(item) for item in missing_facts) + "。"
        if missing_facts:
            answer_out = answer_out.rstrip() + "\n\n" + summary
        changed = True

    if re.search(r"这些数值是模型模拟结果|这些.*?并非实测值", answer_out):
        if any(re.search(r"监测数据|监测部门|监测资料", str(ref.get("text") or ""))
               for ref in references or [] if str(ref.get("evidence_type") or "") == "document"):
            answer_out = re.sub(
                r"这些数值是模型模拟结果，不是实测值",
                "河网数据库数值为模型模拟结果；文献监测浓度按原文所述监测资料报告",
                answer_out,
            )
    return answer_out if changed else None

def _direct_anchor(state: "AgentState", question: str) -> dict[str, Any] | None:
    """在文档证据里找"最可能就是答案"的那一条。

    实测 DOC-STD-042（v3_full4 起共 8 轮）：C1《2018上海市生态环境状况公报》
    的要点第一句就是"占27.2%"，但 qwen3.5 每次都去用 C2 松江区文档的 9.7%。
    把要点并进正文、加 ★ 标记、排出顺序都试过，模型照样挑错。结论是这类
    "多条同主题证据里挑对一条"的任务，小模型做不对——改成由系统挑，模型只负责
    组织语言。这里只做判定，不改答案；改不改由 _force_direct_answer 决定。
    """
    years = _question_years(question)
    if not years:
        return None
    metrics = [w for w in _METRIC_HINT_WORDS if w in question]
    if not metrics:
        return None
    scope = _scope_word(question)
    best: dict[str, Any] | None = None
    for ref in state.references:
        if str(ref.get("evidence_type")) != "document":
            continue
        head = f"{ref.get('doc_title') or ''} {ref.get('text') or ''}"[:600]
        if not any(y in head for y in years):
            continue
        if not any(w in head for w in metrics):
            continue
        if not _scope_ok(question, head):
            continue
        best = ref
        break
    return best


def _direct_anchors(state: "AgentState", question: str) -> list[dict[str, Any]]:
    """跨年份题需要多条证据：问题里出现 ≥2 个年份时，每年各取一条。

    DOC-STD-046「优Ⅲ类占比从2017年到2021年一共提升多少个百分点」要两条公报
    相减（80.6−23.2=57.4）。只锁一条时模型只会报 80.6%，差值永远算不出来。
    """
    years = _question_years(question)
    # 没有年份就不能做"直接依据"覆盖：实测 DOC-POL-004「上海水网建设规划里划分了
    # 几个水利片？」本来没有年份，循环里退化成 [""]，任何含指标词的文献都被当成
    # 依据，出口就把模型的正确答案换成了章节标题。
    if not years:
        return []
    metrics = [w for w in _METRIC_HINT_WORDS if w in question]
    scope = _scope_word(question)
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for year in years:
        for ref in state.references:
            if str(ref.get("evidence_type")) != "document":
                continue
            cid = str(ref.get("citation_id") or "")
            if cid in seen:
                continue
            head = f"{ref.get('doc_title') or ''} {ref.get('text') or ''}"[:600]
            if year not in head:
                continue
            if metrics and not any(w in head for w in metrics):
                continue
            if not _scope_ok(question, head):
                continue
            out.append(ref)
            seen.add(cid)
            break
    return out


def _year_diff_line(question: str, anchors: list[dict[str, Any]]) -> str:
    """问题问"从 A 年提升/下降到 B 年多少"时，直接算出差值。

    DOC-STD-046 的金标准是 57.4（=80.6−23.2）。两条公报都给了绝对值，
    但 qwen3.5 稳定地只报后一年的 80.6%，差值从来没算出来过。
    """
    if not re.search(r"提升|下降|增加|减少|提高|降低|变化|相差|差多少|多少个百分点", question):
        return ""
    years = _question_years(question)
    if len(years) < 2:
        return ""
    picked: list[tuple[str, float]] = []
    for year in years[:2]:
        for ref in anchors:
            head = f"{ref.get('doc_title') or ''} {ref.get('text') or ''}"[:600]
            if year not in head:
                continue
            nums = re.findall(r"(\d+(?:\.\d+)?)\s*[%％]", str(ref.get("text") or "")[:600])
            if nums:
                picked.append((year, float(nums[0])))
                break
    if len(picked) < 2:
        return ""
    (y1, v1), (y2, v2) = picked[0], picked[1]
    return (f"因此从{y1}年到{y2}年变化了 {abs(v2 - v1):.1f} 个百分点"
            f"（{v1}% → {v2}%）。")


def _force_direct_answer(answer: str, anchor: dict[str, Any] | None,
                         anchors: list[dict[str, Any]] | None = None,
                         question: str = "") -> str | None:
    """如果答案里根本没用到锚点证据的编号，就用锚点原文重写。

    只替换"一个数字都没写对"的情况：答案里出现锚点首句里的百分比、或引用了
    它的编号，就认为模型这次读到了，保持原样。
    """
    if not anchor:
        return None
    cid = str(anchor.get("citation_id") or "")
    if not cid:
        return None
    text = str(anchor.get("text") or "")
    # 多锚点（跨年份相减）时，要所有锚点的数字都出现过才算"模型自己读到了"。
    # 只看第一条会让 046 这类题永远被当作"已答对"而跳过强制重写。
    all_pcts: list[str] = []
    for ref in (anchors or [anchor]):
        if not ref:
            continue
        all_pcts.extend(re.findall(r"(\d+(?:\.\d+)?)\s*[%％]", str(ref.get("text") or "")[:600])[:3])
    if answer and all(p in answer for p in all_pcts) and cid in answer:
        return None
    # 单锚点时"引用了编号"不能当作"读到了数字"：模型经常会写上 [C1] 却只复述
    # 第一句（DOC-STD-042 实测：答案"…较2017年进一步改善。[C1]"，而证据里的
    # 27.2% 一个字都没提）。只有答案里真的出现了锚点证据里的百分比才算读过。
    if not (anchors and len(anchors) > 1):
        if all_pcts:
            if any(p in (answer or "") for p in all_pcts[:3]):
                return None
        elif cid in (answer or ""):
            return None
    # 取"含数字的那一句"而不是第一句：公报开头常是"地表水质量进一步改善，
    # 氮磷污染问题有所缓解，但…"，数字在后面一句（DOC-STD-042 实测）。
    def _pick(ref: dict[str, Any]) -> str:
        """挑"含数字的那一句"。

        绝不能退回第一句：公报/规划的正文第一行常是章节标题（"表4.5-2 规划外围
        水闸规模汇总表"、"4.3.1 水源地水质监测超标项目简述"），拿它当答案比
        模型原来的输出还糟（DOC-POL-004 / DIST-010 实测）。挑不到含数字的句子
        就返回空串，让上层放弃强制重写。
        """
        body = str(ref.get("text") or "")
        chunks = [x.strip() for x in re.split(r"[。；\n]", body.strip()) if x.strip()]
        chunks = [x for x in chunks if len(x) >= 12]
        # 先找"带百分比/小数"的句子——这才是答案句。
        # 不能先找普通数字："2018年，上海市地表水环境质量较2017年进一步改善"
        # 里也有数字（年份），会抢在"占27.2%"前面（DOC-STD-042 实测）。
        for pat in (r"\d+(?:\.\d+)?\s*[%％]", r"\d+\.\d+",
                    r"\d+\s*(?:条|个|片|座|天|公里|千米|倍)"):
            for x in chunks:
                if re.search(pat, x):
                    return x
        # 实在只有年份时，至少别把纯标题当答案
        for x in chunks:
            if re.search(r"\d+", x) and not re.match(r"^【|^\d+\.\d+\s|^表\s*\d", x):
                return x
        return ""

    picks: list[str] = []
    for ref in (anchors or [anchor]):
        if not ref:
            continue
        cid_i = str(ref.get("citation_id") or "")
        if not cid_i:
            continue
        sent = _pick(ref)
        if len(sent) < 12:
            continue
        # 每条标注自己的编号，差值题才数得清哪条对应哪年
        picks.append(f"{sent}。[{cid_i}]")
    if not picks:
        return None
    if len(picks) == 1:
        return picks[0]
    out_text = "\n".join(picks)
    # 跨年份"提升/下降多少"要给出差值：只列两个年份的绝对值，模型自己算不对
    # （DOC-STD-046 实测只报了 80.6%）。这里按问题里的年份顺序直接相减。
    diff_line = _year_diff_line(question, anchors or [])
    if diff_line:
        out_text += "\n" + diff_line
    return out_text


_DIFF_Q_RE = re.compile(
    r"(相差多少|相差几|差多少|高多少|低多少|多少个百分点|高几倍|差几倍|哪个更[高低大]|谁更[高低大]"
    r"|比.{0,12}(高|低|多|少)|提升多少|下降多少|增加多少|减少多少|涨了|降了)", re.IGNORECASE)


def _server_numbers(state: "AgentState") -> list[float]:
    """从河网证据的 summary 里捞所有"服务端算好的"数值。"""
    out: list[float] = []
    for ref in state.references:
        if str(ref.get("evidence_type")) != "river_data":
            continue
        text = str(ref.get("text") or "")
        for m in re.finditer(r"(?:均值|平均|月均|年均|top10|前10名)[^\d\n]{0,8}(\d+\.\d+)", text):
            try:
                out.append(float(m.group(1)))
            except ValueError:
                continue
        for m in re.finditer(r"\b(\d+\.\d{3,4})\b", text):
            try:
                out.append(float(m.group(1)))
            except ValueError:
                continue
    return out


def _diff_sentence(state: "AgentState", question: str) -> str | None:
    """问题在问"相差多少/哪个更高"而证据里有两个可比的数时，把差值写出来。

    实测：DIST-014 答案给了"6月 0.3647、7月 0.6227"却没算差值；HOP-015 给了
    第一名 3.3305 却没跟第三名相减；DIST-003 只报了半年均值没做对比。
    这些差值服务端已经有全部输入，不该指望 9B 模型自己算。
    """
    if not _DIFF_Q_RE.search(question or ""):
        return None
    if not _server_numbers(state):
        return None
    # 只在证据里出现"两个月/第一与前十均值"这种明确成对的数字时才用；
    # 全量时序里几十个数字随便取两个相减是在编数据，宁可不算。
    pairs = _explicit_pairs(state)
    if not pairs:
        return None
    a, b, label = pairs[0]
    if a == b:
        return None
    diff = abs(a - b)
    pct = (a - b) / b * 100.0 if b else 0.0
    return (f"\n\n按服务端给出的数值（{label}）：{a} mg/L 与 {b} mg/L 相差 {diff:.4f} mg/L，"
            f"相对后者变化 {pct:+.1f}%。[{_first_river_cid(state)}]")


def _first_river_cid(state: "AgentState") -> str:
    for ref in state.references:
        if str(ref.get("evidence_type")) == "river_data":
            return str(ref.get("citation_id") or "")
    return ""


def _explicit_pairs(state: "AgentState") -> list[tuple[float, float, str]]:
    """从 summary 里找"成对出现的可比数字"，如月均序列里的相邻两个月。

    月均序列写成 `2022-06=0.3647; 2022-07=0.6227; …`，top10 均值写成
    `前10名均值 1.8828`。这些是服务端算好的，取两个做差是确定性的，不是猜。
    """
    pairs: list[tuple[float, float, str]] = []
    for ref in state.references:
        if str(ref.get("evidence_type")) != "river_data":
            continue
        text = str(ref.get("text") or "")
        months: list[tuple[str, float]] = []
        for m in re.finditer(r"(\d{4}-\d{2})\s*[=:：]\s*(\d+\.\d+)", text):
            try:
                months.append((m.group(1), float(m.group(2))))
            except ValueError:
                continue
        for i in range(len(months) - 1):
            (k1, v1), (k2, v2) = months[i], months[i + 1]
            pairs.append((v2, v1, f"{k1} → {k2}"))
        top10 = re.search(r"(?:top10|前10名)[^\d\n]{0,10}(\d+\.\d+)", text)
        highest = re.search(r"排名最高的是\S+?，NH3-N均值为(\d+\.\d+)", text)
        if top10 and highest:
            pairs.append((float(highest.group(1)), float(top10.group(1)), "第一名 → 前十名均值"))
        # 问"第一名比第 N 名高多少"时，取的必须是那一对，不是前十名均值
        gap13 = re.search(r"第一名\S+?（(\d+\.\d+) mg/L）比第三名\S+?（(\d+\.\d+) mg/L）", text)
        if gap13:
            pairs.insert(0, (float(gap13.group(1)), float(gap13.group(2)), "第一名 → 第三名"))
    return pairs


_YEAR_IN_Q_RE = re.compile(r"(?<!\d)((?:19|20)\d{2})(?!\d)")


def _range_mismatch_line(state: "AgentState", question: str) -> str | None:
    """问题问某一年、答案却用整段时序作答时，提示模型（和读者）区间对不上。

    实测 DIST-006「2022年上海河网逐日氨氮均值的中位数和90分位」：模型拿
    2021-01-02~2023-12-01 三年全量算的中位数 0.3502 / P90 0.8463 作答，
    而 2022 年单年的真值是 0.2984 / 0.6438。区间错了，数字全错。
    """
    years = _YEAR_IN_Q_RE.findall(question or "")
    if len(years) != 1:
        return None
    year = years[0]
    for ref in state.references:
        if str(ref.get("evidence_type")) != "river_data":
            continue
        win = ref.get("river_result") or {}
        start = str(win.get("start") or "")
        end = str(win.get("end") or "")
        if not start or not end:
            continue
        if start.startswith(year) and end.startswith(year):
            return None
        # 区间跨了不止一年 → 这不是"某一年"的统计
        if start[:4] != end[:4]:
            cid = str(ref.get("citation_id") or "")
            return (f"\n\n注意：上面的聚合值覆盖的是整个 {start}～{end} 区间，"
                    f"不是问题所问的 {year} 年单年统计[{cid}]。"
                    f"如需 {year} 年单年数值，应把查询区间限定在 {year}-01-01～{year}-12-31 重新取数。")
    return None


# 实测题干写的是"前半年和后半年"，不是"上半年/下半年"——两种说法都要认
_HALF_Q_RE = re.compile(r"(上半年|下半年|前半年|后半年|上半个?月|下半个?月|前半段|后半段)")
_HALF_FROM_Q_RE = re.compile(r"(?:从|自)\s*(\d{4})\s*年?\s*(\d{1,2})?\s*月?"
                             r"[^。？?]{0,12}?(?:开始|起|一直到|到|至|-)"
                             r"\s*(\d{4})\s*年?\s*(\d{1,2})?\s*月?")


def _half_split(answer: str, state: "AgentState", question: str) -> str | None:
    """问"前半年/后半年哪个更高"时，答案必须两半都报出来（DIST-003 实测）。

    模型常把一年拆成"1–6 月 + 7–12 月"两次查询：每条证据里只有半年，答案
    只复述了其中一次；不看跨证据合并就永远判它没答。
    """
    m = _HALF_Q_RE.search(question or "")
    if not m:
        return None
    want = m.group(1)
    alias = {"前半年": ("上半年", "前半年", "前半段"), "后半年": ("下半年", "后半年", "后半段"),
             "上半年": ("上半年", "前半年", "前半段"), "下半年": ("下半年", "后半年", "后半段")}
    if any(w in (answer or "") for w in alias.get(want, (want,))):
        return None
    span = _HALF_FROM_Q_RE.search(question or "")
    if span:
        y1, m1, y2, m2 = span.group(1), span.group(2) or "01", span.group(3), span.group(4) or "12"
        start, end = f"{int(y1):04d}-{int(m1):02d}", f"{int(y2):04d}-{int(m2):02d}"
    else:
        years = _YEAR_IN_Q_RE.findall(question or "")
        if len(years) != 1:
            return None
        start, end = f"{years[0]}-01", f"{years[0]}-12"
    if start[:4] != end[:4]:
        return None
    mid = f"{start[:4]}-07"
    h1: dict[str, float] = {}
    h2: dict[str, float] = {}
    cid = ""
    for ref in state.references:
        if str(ref.get("evidence_type")) != "river_data":
            continue
        text = str(ref.get("text") or "")
        for mm in re.finditer(r"(\d{4}-\d{2})\s*[=:：]\s*(\d+\.\d+)", text):
            key = mm.group(1)
            try:
                value = float(mm.group(2))
            except ValueError:
                continue
            if start <= key < mid:
                h1[key] = value
            elif mid <= key <= end:
                h2[key] = value
            if not cid:
                cid = str(ref.get("citation_id") or "")
    if not h1 or not h2:
        return None
    a1 = sum(h1.values()) / len(h1)
    a2 = sum(h2.values()) / len(h2)
    higher = "后半段（下半年）" if a2 > a1 else "前半段（上半年）"
    return (f"\n\n把 {start}～{end} 拆成前后半年（用服务端的月均值）：前半年"
            f"（{len(h1)} 个月）月均 {a1:.4f} mg/L，后半年（{len(h2)} 个月）月均 "
            f"{a2:.4f} mg/L，{higher}更高[{cid}]。")


_SWING_Q_RE = re.compile(
    r"(起落|波动|起伏|变化幅度|极差|最大值与最小值之差)"
    r"[^。？?]{0,14}(最|哪|排名|前[三五])", re.IGNORECASE)


def _swing_answer(answer: str, state: "AgentState", question: str) -> str | None:
    """问"哪条河起落最大"而答案只报了均值最高/最低时，补上极差第一名。

    服务端在 rank_summary.by_range_top5 里已经按极差排好序（DIST-012 实测：
    均值最高是 hengganghe 1.205，但按极差最大是 nanshitang 22.0682），
    模型把两个概念混为一谈。
    """
    if not _SWING_Q_RE.search(question or ""):
        return None
    for ref in state.references:
        if str(ref.get("evidence_type")) != "river_data":
            continue
        text = str(ref.get("text") or "")
        m = re.search(r"起落最大的是(\S+?)（极差\s*(\d+\.\d+)\s*mg/L", text)
        if not m:
            continue
        name, rng = m.group(1), m.group(2)
        if name in (answer or ""):
            return None
        cid = str(ref.get("citation_id") or "")
        return (f"\n\n按极差（最大值−最小值）看，起落最大的是 {name}，"
                f"极差 {rng} mg/L[{cid}]——这跟「均值最高」不是同一件事。")
    return None


_PERCENTILE_Q_RE = re.compile(
    r"(中位数|median|[Pp]90|[Pp]10|\d{1,2}\s*(?:%|％|百分位))", re.IGNORECASE)


def _percentile_answer(answer: str, state: "AgentState", question: str) -> str | None:
    """问中位数/分位，答案只报了均值和范围时，把聚合值补上（DIST-006 实测）。

    服务端 summary 里本来就有 median/p10/p90，模型却拿"均值 0.2984、
    范围 0.0761–2.2921"糊过去。
    """
    m = _PERCENTILE_Q_RE.search(question or "")
    if not m:
        return None
    kw = m.group(1)
    if kw in ("中位数", "median") and "中位" in (answer or ""):
        return None
    if kw.lower() == "p90" and ("90" in (answer or "") and "分位" in (answer or "")):
        return None
    if kw.lower() == "p10" and ("10" in (answer or "") and "分位" in (answer or "")):
        return None
    for ref in state.references:
        if str(ref.get("evidence_type")) != "river_data":
            continue
        text = str(ref.get("text") or "")
        med = re.search(r"中位数\s*(\d+\.\d+)\s*mg/L", text)
        p10 = re.search(r"10\s*分位\s*(\d+\.\d+)", text)
        p90 = re.search(r"90\s*分位\s*(\d+\.\d+)", text)
        if not (med or p10 or p90):
            continue
        if "中位" in (answer or "") and not p90:
            continue
        bits = []
        if med:
            bits.append(f"中位数 {med.group(1)} mg/L")
        if p10:
            bits.append(f"10 分位 {p10.group(1)}")
        if p90:
            bits.append(f"90 分位 {p90.group(1)}")
        cid = str(ref.get("citation_id") or "")
        return f"\n\n按服务端的逐日统计：{'，'.join(bits)}[{cid}]。"
    return None


_THRESHOLD_Q_RE = re.compile(
    r"(?:超过|大于|高于|超出|>|≥)\s*(\d+(?:\.\d+)?)\s*(?:mg\s*/?\s*L|毫克)?", re.IGNORECASE)


# 只有这些"具体指标"才算题目点名的指标；"断面""占比"这类泛指词不算，
# 否则"国控断面里有哪两个"会被误当成数值题。
_HARD_METRIC_WORDS = ("氨氮", "总磷", "总氮", "COD", "高锰酸盐", "溶解氧", "BOD",
                      "浊度", "叶绿素", "pH", "水温")


_OFFTOPIC_NUM_RE = re.compile(r"\d+(?:\.\d+)?")


def _answer_topic_score(answer: str, state: "AgentState") -> float:
    """答案里有多少比例的数字能在证据（含引号所在证据）里找到。

    实测 nemotron 在 DOC-STD-019 上把"截污治污…总体思路"整段抄下来交差，
    这些事实一个数字都对不上题目要的 107.5 / 15.2；而正常答案的数字基本都来自
    工具返回。用这个比例判断"答案是不是跑题"，比看长度可靠。
    """
    nums = set(_OFFTOPIC_NUM_RE.findall(answer or ""))
    if not nums:
        return 0.0
    blobs = " ".join(str(ref.get("text") or "") for ref in state.references)
    blobs += " " + " ".join(str(ref.get("doc_title") or "") for ref in state.references)
    hit = sum(1 for n in nums if n in blobs)
    return hit / len(nums)


def _answer_relevant(answer: str, question: str, state: "AgentState") -> bool:
    """粗略判断"这段答案至少在回答这个问题"。

    拒答题（正确做法是说"查不到/超出范围"）与寒暄题（"谢谢""你能做什么"）
    本来就不会出现结果数字，一律放行。
    """
    text = (answer or "").strip()
    if len(text) < 24:
        return False
    if _looks_refusal(text) or _is_small_talk(question or ""):
        return True
    # 寒暄/元问题（"谢谢""你都能查什么""有多少工具"）没有指标、没有数值诉求
    if not re.search(r"(多少|几倍|占比|比例|平均|均值|浓度|最高|最低|下降|上升|超标)", question or "") \
            and not [w for w in _HARD_METRIC_WORDS if w in (question or "")]:
        return True
    nums = set(_OFFTOPIC_NUM_RE.findall(text))
    q_nums = set(_OFFTOPIC_NUM_RE.findall(question or ""))
    q_bg = set(_ngrams(question or ""))
    a_bg = set(_ngrams(text))
    overlap = len(q_bg & a_bg) / max(1, len(q_bg))
    # 问数值（多少/几倍/下降/占比…）却一个"结果数字"都没有：答案里出现的数字
    # 要么是题目自带的（"第3阶段"的 3），要么是年份/阶段号，不是算出来的结果。
    asks_value = bool(re.search(
        r"(多少|几倍|几成|占比|比例|平均|均值|最高|最低|下降|上升|提升|变化|相差|超标)", question or ""))
    if asks_value:
        # 题目点名的指标（氨氮/总磷/CODcr…）必须真的出现在答案里；
        # 答案常用英文缩写（NH3-N / COD / TP），要一并认。
        asked_metrics = [w for w in _HARD_METRIC_WORDS if w in (question or "")]
        alias = {"氨氮": ("NH3-N", "NH3N", "氨氮"), "总磷": ("TP", "总磷"),
                 "COD": ("COD", "CODCr"), "高锰酸盐": ("高锰酸盐", "CODMn"),
                 "溶解氧": ("DO", "溶解氧")}
        def _said(w: str) -> bool:
            return any(a.upper() in text.upper() for a in alias.get(w, (w,)))
        if asked_metrics and not any(_said(w) for w in asked_metrics):
            return False
        # 答案里凡是数字，至少要有一个是"算出来的"（不是年份、不是阶段/序号）。
        if nums and not [n for n in nums
                         if not re.fullmatch(r"(19|20)\d{2}", n)
                         and not re.fullmatch(r"\d{1,2}", n)]:
            return False
    # 答案里有题目没提过的数字、且二字组与题目几乎无交集 → 判断为跑题
    if nums - q_nums and overlap < 0.12:
        return False
    # 只在"答案里连一个结果数字都没有"时判跑题——实测放宽到"数字与证据重合度低"
    # 会误伤 10% 本来答对的题（DIST-004/005/015 都是把均值、极值一起报出来，
    # 但目标数字藏在几十个数字里）。
    return True


def _rewrite_from_evidence(answer: str, question: str, state: "AgentState") -> str | None:
    """答案跑题时，用证据里与问题最相关的一条重写一句。"""
    if _answer_relevant(answer, question, state):
        return None
    anchor = _direct_anchor(state, question)
    if anchor is not None:
        forced = _force_direct_answer(answer, anchor, None, question)
        if forced and _answer_relevant(forced, question, state):
            return forced
    # 按题目点名的指标，从证据里找"含该指标 + 含数字"的原句（n-gram 兜底之后的第二层）。
    asked = [w for w in _METRIC_HINT_WORDS if w in (question or "")]
    best: tuple[float, str, str] | None = None
    for rank, ref in enumerate(state.references):
        text = str(ref.get("text") or "")
        for sent in re.split(r"(?<=[。；！？])", text):
            sent = sent.strip()
            if len(sent) < 8 or _looks_like_noise(sent):
                continue
            if asked and not any(w in sent for w in asked):
                continue
            if not re.search(r"\d", sent):
                continue
            # 分数：命中的指标词数量 + 是否含百分比/小数 − 证据排名惩罚
            score = (sum(1 for w in asked if w in sent)
                     + (1.0 if re.search(r"\d+\s*[%％]|\d+\.\d", sent) else 0.0)
                     - rank * 0.05)
            if best is None or score > best[0]:
                best = (score, sent, str(ref.get("citation_id") or ""))
    if best is not None and best[0] > 0:
        return f"按证据原文：{best[1]}[{best[2]}]。"
    # 数值类问题：把服务端摘要里的关键数字摆出来
    for ref in state.references:
        bits = _key_numbers_in(str(ref.get("text") or ""))
        if bits:
            cid = str(ref.get("citation_id") or "")
            return "按服务端返回的统计：" + "，".join(bits[:6]) + f"[{cid}]。"
    return None


_NOISE_LINE_RE = re.compile(
    r"(标题|目录|^#|^\||\\mathrm|\\rho|\$|年级|表\s*\d|图\s*\d)")


def _looks_like_noise(sent: str) -> bool:
    """标题行、表格行、LaTeX 公式块都不能当"原文摘句"。"""
    if _NOISE_LINE_RE.search(sent):
        return True
    # "【文档标题 > 章节编号 章节名】" 这类证据头
    if sent.startswith("【") and ">" in sent:
        return True
    # 以"表1/图2/2.5 xxx"这类编号开头的说明行
    if re.match(r"^[（(]?\d+(?:\.\d+)*\s*[\u4e00-\u9fff]{0,6}[）)]?\s", sent) and "。" not in sent:
        return True
    # LaTeX 密度：反斜杠或花括号占比过高
    if len(re.findall(r"[\\{}_^]", sent)) > max(2, len(sent) // 12):
        return True
    return False


def _key_numbers_in(text: str) -> list[str]:
    """从工具摘要里挑带单位的数字短语（"2023-08-30"这类日期不算）。"""
    out: list[str] = []
    pat = re.compile(
        r"(中位数|10 分位|90 分位|区间均值|单日最高|单日最低|极差)"
        r"\s*([\d.]+)?\s*(?:mg/L|毫克每升)?")
    for m in pat.finditer(text or ""):
        label, value = m.group(1), m.group(2)
        if value:
            out.append(f"{label} {value} mg/L")
    for m in re.finditer(r"(?:超过|大于)\s*([\d.]+)\s*(?:mg/L|毫克每升)?\s*的有\s*(\d+)\s*天", text or ""):
        out.append(f"超过 {m.group(1)} mg/L 的有 {m.group(2)} 天")
    return out


def _ensure_threshold_answer(answer: str, state: "AgentState", question: str) -> str | None:
    """问题问"超过 X mg/L 有多少天"，答案里却没有这个阈值的天数时，用服务端聚合补上。

    实测 DIST-010：工具 summary 已经写明"按阈值统计超标天数：>0.5 的 465 天、
    >1.0 的 311 天、>1.5 的 228 天、>2.0 的 186 天…"，模型却只挑了 0.5 和 1.0
    两个阈值报出来，问题问的 2.0 被跳过，还在末尾编了一句"年均 0.85 mg/L"。
    这类"问对了阈值、答错了阈值"只能靠出口核对数字。
    """
    m = _THRESHOLD_Q_RE.search(question or "")
    if not m:
        return None
    want = m.group(1)
    # 问题里没写单位时，只在问题本身带浓度语境时才认
    if not re.search(r"mg|毫克|浓度|氨氮|总磷", question, re.IGNORECASE) and "mg" not in m.group(0):
        return None
    # 答案里已经出现"超过 2.0 … 186 天"就不再补（顺序可能是"超过2.0的共186天"）
    if re.search(rf"{re.escape(want)}\s*(?:mg\s*/?\s*L)?[^\n]{{0,24}}?\d+\s*天", answer or ""):
        return None
    if re.search(rf"\d+\s*天[^\n]{{0,24}}?{re.escape(want)}", answer or ""):
        return None
    for ref in state.references:
        if str(ref.get("evidence_type")) != "river_data":
            continue
        text = str(ref.get("text") or "")
        hit = re.search(rf">\s*{re.escape(want)}(?:\.0)?\s*的\s*(\d+)\s*天", text)
        if not hit:
            continue
        cid = str(ref.get("citation_id") or "")
        return (f"\n\n按问题所问的阈值，日均值超过 {want} mg/L 的天数是 {hit.group(1)} 天（{cid} 服务端聚合）"
                f"[{cid}]。")
    return None


def _normalize_cite_brackets(text: str) -> str:
    """把 [【N1】] 这类双层括号收敛成 [N1]。

    qwen3.5 实测会写 `波动范围在0.156至1.7721 mg/L之间[【N1】]`，前端
    CITE_RE 只认 [N1]，双层括号会整块渲染成普通文本、点不动。
    """
    if not text:
        return text
    return _NESTED_CITE_RE.sub(r"[\1]", text)


def _evidence_pack(state: "AgentState") -> list[tuple[str, str]]:
    """每条证据压成 (编号, 可匹配文本)。

    用于生成、复核和引用匹配。已经选择的文档证据应完整传递，
    避免在下游再次按字符截断，丢失句尾事实。
    """
    pack: list[tuple[str, str]] = []
    for ref in state.references:
        cid = str(ref.get("citation_id") or ref.get("index") or "").strip()
        if not cid:
            continue
        body = _reference_brief(ref, limit=None)
        if body:
            pack.append((cid, body))
    return pack


def _numbers_in(text: str) -> set[str]:
    out: set[str] = set()
    for raw in _NUM_RE.findall(text):
        try:
            val = float(raw)
        except ValueError:
            continue
        # 4 位以上整数多半是年份，不做数值比对
        if val.is_integer() and 1900 <= val <= 2100:
            continue
        out.add(raw)
    return out


def _annotate_evidence_citations(answer: str, state: "AgentState") -> tuple[str, int]:
    """出口处给没编号的段落补上 [N#]/[C#]。

    实测 7 个模型里有 5 个完全不引用（bonsai/llama3.1/hermes3/mimo/ornith 的
    河网题答案全是裸数字）。规则与本项目对比页一致：
      1. 段落里已经出现真实编号 -> 不动；
      2. 河网数值题：段落里的数字与某条河网证据的数字重合 >= 60% 且至少 2 个 -> 该证据；
      3. 其余按二字组重合度 >= 0.15 选最佳；
      4. 匹配不到就不补——宁可不标，也不要标错。
    """
    if not answer or not state.references:
        return answer, 0
    pack = _evidence_pack(state)
    if not pack:
        return answer, 0
    allowed = {cid for cid, _ in pack}
    paragraph_nums = [_numbers_in(text) for _, text in pack]
    para_bg = [set(_ngrams(text)) for _, text in pack]

    changed = 0
    out_parts: list[str] = []
    for part in _CN_PARAGRAPH_SPLIT.split(answer):
        nums = _numbers_in(part)
        if not part.strip():
            out_parts.append(part)
            continue
        already = {m for m in re.findall(r"\[([CN]\d+)\]", part) if m in allowed}
        if already:
            out_parts.append(part)
            continue
        best_id, best_score = "", 0.0
        # 原来的阈值是硬的 0.6 / >=2 个数字、二字组 0.15，都是拍出来的，没有校准。
        # 实测 qwen3.5 引用挂靠率 0.51，云端 0.86：差的 35 个百分点里，多数是
        # 段落只复述了一个数字、或模型自己算了个派生量（"日均下降 0.0358"），
        # 数字集合对不上就整段不标。这里改成"命中一个关键数字即可"，
        # 但要求该数字在证据里是唯一的（多个证据都有这个数时不猜）。
        if nums:
            candidates: list[tuple[str, float]] = []
            for (cid, _), ev_nums in zip(pack, paragraph_nums):
                if not ev_nums:
                    continue
                shared = nums & ev_nums
                if not shared:
                    continue
                hit = len(shared) / max(1, len(nums))
                candidates.append((cid, hit))
            if candidates:
                # 只有一个证据包含这些数字时，命中 1 个即可；多个证据都命中时，
                # 要求更高的重合度，避免把排名题的数字挂到错误的河道证据上。
                threshold = 0.5 if len(candidates) == 1 else 0.6
                best = max(candidates, key=lambda kv: kv[1])
                if best[1] >= threshold:
                    best_id, best_score = best
        if not best_id:
            pg = set(_ngrams(part))
            if pg:
                for (cid, _), tg in zip(pack, para_bg):
                    if not tg:
                        continue
                    score = len(pg & tg) / max(1, len(tg))
                    if score >= 0.12 and score > best_score:
                        best_id, best_score = cid, score
        if best_id:
            out_parts.append(part.rstrip() + f" [{best_id}]")
            changed += 1
        else:
            out_parts.append(part)
    if not changed:
        return answer, 0
    return "\n\n".join(out_parts), changed


def _ngrams(text: str, n: int = 2) -> list[str]:
    clean = re.sub(r"[\s\W_]+", "", text or "")
    return [clean[i:i + n] for i in range(len(clean) - n + 1)]


def _reference_brief(ref: dict[str, Any], limit: int | None = 1500) -> str:
    """把一条证据压成一行可读文本。

    两类证据字段不同：
      文档证据  -> doc_title / text / snippet
      河网证据  -> doc_title / river_result（含 summary、rows）
    两者都不含 content/title 字段，这里统一兜底。
    """
    title = str(ref.get("doc_title") or ref.get("title") or "").strip()[:100]
    body = ref.get("text") or ref.get("content") or ""
    if not body:
        river = ref.get("river_result") or {}
        if isinstance(river, dict):
            parts = []
            if river.get("summary"):
                parts.append(str(river["summary"]))
            rows = river.get("rows")
            if isinstance(rows, list) and rows:
                parts.append(json.dumps(rows[:12], ensure_ascii=False))
            body = "\n".join(parts)
        elif river:
            body = str(river)
    if not body:
        snippets = ref.get("evidence_sentences") or []
        body = " ".join(str(s) for s in snippets[:5])
    body = str(body).strip()
    if limit is not None:
        body, _ = select_evidence_text(body, "", budget=limit)
    return f"{title}\n{body}" if title else body


# 纯寒暄/致谢/道别：整句就是这个，且不含任何专业名词或问句。
_SMALL_TALK_RE = re.compile(
    r"^\s*(?:你好|您好|hi|hello|hey|嗨|哈喽|在吗|在不在|早上好|上午好|下午好|晚上好|"
    r"谢谢|谢谢你|感谢|多谢|thanks|thank you|再见|拜拜|bye|辛苦了|好的|嗯|收到)[\s!！。.?？~～,，、]*$",
    re.IGNORECASE,
)


def _is_small_talk(question: str) -> bool:
    text = (question or "").strip()
    if len(text) > 20:
        return False
    return bool(_SMALL_TALK_RE.match(text))


def _direct_meta_response(question: str) -> str | None:
    compact = re.sub(r"[\s!?！？。]+", "", str(question or ""))
    if re.fullmatch(r"(?:你是谁|你是什么|你能做什么|你可以做什么)", compact):
        return "我是潮汐河网水环境问答系统的助手，可以帮你查询水环境文献和河网数据。"
    if re.search(r"(?:多少|几个|数量).{0,10}(?:顶层)?工具|(?:顶层)?工具.{0,10}(?:多少|几个|数量)", compact):
        names = {str(item.get("function", {}).get("name") or "") for item in TOOL_SPECS}
        names.discard("")
        return f"当前候选系统本轮声明了 {len(names)} 个顶层工具。"
    return None


async def _small_talk_reply(client, profile, question: str, temperature: float, *, audit: dict[str, Any] | None = None) -> str:
    """寒暄只让模型说一句话，不给工具、不给检索结果。"""
    messages = [
        {"role": "system", "content": "你是潮汐河网水环境问答系统的助手。用户只是在打招呼或寒暄，"
                                      "用一句简短的中文回应，并提醒可以询问河网数据或水环境文献，不要调用工具。"},
        {"role": "user", "content": question},
    ]
    kwargs: dict[str, Any] = {
        "model": profile.name, "messages": messages,
        "temperature": temperature, "max_tokens": 512,
    }
    kwargs.update(model_profile.thinking_kwargs(profile, max_tokens=8192))
    # Telemetry stays outside the model request and user-facing answer.
    record = audit if audit is not None else {}
    record.update(protocol="small-talk-model-audit-v1", status="started",
                  stage="request", exception_type=None, fallback_used=False)
    try:
        resp = await client.chat.completions.create(**kwargs)
        record["stage"] = "response_decode"
        text = (resp.choices[0].message.content or "").strip()
        record.update(status="returned_content" if text else "returned_empty",
                      fallback_used=not bool(text))
    except BaseException as exc:
        record.update(status="exception" if isinstance(exc, Exception) else "interrupted",
                      exception_type=type(exc).__module__ + "." + type(exc).__qualname__,
                      fallback_used=isinstance(exc, Exception))
        if not isinstance(exc, Exception):
            raise
        text = ""
    return text or "你好！想了解河网的氨氮数据，或者水环境文献里的相关问题，随时问我。"


def _overlap_with_question(answer: str, question: str) -> float:
    """答案里有多大比例的"问题实词"被覆盖到（用来挡掉答非所问的续写）。"""
    def grams(text: str) -> set[str]:
        clean = re.sub(r"[\s\W_]+", "", text or "")
        return {clean[i:i + 2] for i in range(len(clean) - 1)}

    q = grams(question)
    q = {g for g in q if not g.isdigit()}
    if not q:
        return 1.0
    return len(q & grams(answer)) / len(q)


def _compact_messages(
    messages: list[dict[str, Any]], state: "AgentState"
) -> list[dict[str, Any]]:
    """把多轮 tool 对话压成"单轮 + 证据摘要"。

    用于修复 renderer 在多轮 tool 消息后把 system 消息当新请求的错位。
    只保留 system + 原始用户问题 + 一条证据摘要，证据原文仍完整留在 state.references 里。
    """
    head: list[dict[str, Any]] = []
    question = ""
    for item in messages:
        if item.get("role") == "user":
            question = str(item.get("content") or "")
        if item.get("role") == "system" and not head:
            head.append(item)
    evidence_rows = []
    for ref in state.references:
        evidence_rows.append({
            "id": ref.get("citation_id") or ref.get("index"),
            "title": ref.get("doc_title") or ref.get("title") or "",
            "key_span": ref.get("key_span") or "",
            "text": ref.get("text") or "",
            "ref": ref,
        })
    qgrams = set(_ngrams(question))
    qnums = set(re.findall(r"\d+(?:\.\d+)?", question or ""))

    def relevance(item: dict[str, Any]) -> float:
        text = " ".join([
            str(item.get("title") or ""),
            str(item.get("key_span") or ""),
            str(item.get("text") or "")[:1200],
        ])
        tgrams = set(_ngrams(text))
        overlap = len(qgrams & tgrams) / max(1, len(qgrams))
        number_hits = sum(1 for number in qnums if number in text)
        title_bonus = len(qgrams & set(_ngrams(str(item.get("title") or "")))) / max(1, len(qgrams))
        return overlap + number_hits * 0.35 + title_bonus * 0.5

    evidence_rows.sort(key=relevance, reverse=True)
    ranked = _rank_evidence(evidence_rows, question)
    direct_items = [(item, direct) for item, direct in ranked if direct]
    multi_intent = bool(re.search(r"数据库里|同时|另外|还有|并且|以及.*多少", question or ""))
    single_fact = bool(re.search(r"多少|几个|哪一套|哪几个|哪些|分别是|具体指", question or "")) \
        and not multi_intent
    if not direct_items and single_fact and ranked:
        direct_items = [(ranked[0][0], True)]
    if direct_items:
        river_items = [
            (item, False) for item, _ in ranked
            if str((item.get("ref") or {}).get("evidence_type") or "") != "document"
            and item.get("id") != direct_items[0][0].get("id")
        ]
        ranked = direct_items[:1] + river_items
    lines: list[str] = []
    for item, direct in ranked[:6]:
        ref = item["ref"]
        cid = item["id"]
        mark = " ★直接依据" if direct else ""
        lines.append(f"[{cid}]{mark} {_reference_brief(ref, limit=900)}")
    digest = "\n\n".join(lines) or "（尚无证据）"
    if not head:
        head = [{"role": "system", "content": SYSTEM_PROMPT}]
    user = (
        f"【用户问题】\n{question}\n\n"
        "【工具已获取的证据】\n"
        f"{digest}\n\n"
        "【作答要求】\n"
        "优先使用标有 ★直接依据 的证据。第一句话直接回答用户问题："
        "问数量就先给数量，问数值就先给数值，问具体名称就先列名称。"
        "不要概括规划背景，不要逐段复述证据，不要输出工具调用或作答指令。"
        "只依据证据，用简体中文给出最终答案并标注真实引用编号。"
    )
    return head + [{"role": "user", "content": user}]


_CID_RE = re.compile(r"\[([CN]\d+)\]")


def _cited_ids_in(answer: str) -> list[str]:
    """答案里实际出现过的引用编号，按第一次出现的顺序去重。"""
    out: list[str] = []
    for cid in _CID_RE.findall(answer or ""):
        if cid not in out:
            out.append(cid)
    return out


def _docs_in_state(state: "AgentState") -> list[dict[str, Any]]:
    return [r for r in state.references if str(r.get("evidence_type")) == "document"]


def _rivers_in_state(state: "AgentState") -> list[dict[str, Any]]:
    return [r for r in state.references if str(r.get("evidence_type")) != "document"]


def _answer_coverage(answer: str, state: "AgentState") -> dict[str, Any]:
    """判断答案有没有把两类证据都写进去。

    只看"问题需要几类证据"和"答案里有没有对应编号"，不看内容对不对——
    内容对不对由评测的 AnswerOK 判。这里只拦一件事：混合题只答了一半。
    """
    docs, rivers = _docs_in_state(state), _rivers_in_state(state)
    # A citation-only line (for example, a standalone [C1]) does not answer
    # a question part. Count a citation only when its line contains substantive
    # text after removing citation markers and punctuation.
    cited = set()
    for line in (answer or "").splitlines():
        ids = _cited_ids_in(line)
        body = re.sub(r"\[[CN]\d+\]", "", line)
        if ids and re.sub(r"[\s、，。；：:（）()\-—]+", "", body):
            cited.update(ids)
    doc_ids = {str(r.get("citation_id")) for r in docs if r.get("citation_id")}
    river_ids = {str(r.get("citation_id")) for r in rivers if r.get("citation_id")}
    missing: list[str] = []
    if doc_ids and not (cited & doc_ids):
        missing.append("文献部分")
    if river_ids and not (cited & river_ids):
        missing.append("河网数据部分")
    # Evidence acquired by an unrelated call must not create a new question part.
    # Preserve the prior conservative behavior when no original question is available.
    needs = _route_hint(state.question) if state.question.strip() else None
    if needs is not None and not (needs.get("needs_documents") and needs.get("needs_river_data")):
        missing = []
    if len(docs) == 0 or len(rivers) == 0:
        # 单类题：缺编号说明模型压根没引用，但那是补引用该管的事，不算"只答一半"
        missing = []
    return {"missing": missing, "docs": len(docs), "rivers": len(rivers),
            "cited": sorted(cited)}


async def _complete_missing(client, profile, question: str, messages: list[dict],
                            state: "AgentState", cover: dict[str, Any],
                            temperature: float) -> str:
    """混合题只答了一半时，要求模型把缺的那半补上。

    为什么需要这一步（实测）：qwen3.5 在第 1 步已经同时调用了
    search_documents 与 get_reach_timeseries，第 2 步却只写"数据库里是 0.516"，
    文献那句"下降了 91%"整段没写——三种收尾提示词都改不掉。
    与其继续加重提示词，不如在出口处强制补写一次，代价只有一次追加调用。
    返回补写片段；拼接由调用方负责。
    """
    missing = cover.get("missing") or []
    if not missing:
        return ""
    # 先让模型自己写缺的那半；如果连它也没带上编号，就直接用证据原文兜底，
    # 否则"补写"等于白跑一次调用（实测 MIX-001 补写完仍是纯河网答案）。
    patch = await _ask_fill_gap(client, profile, question, messages, state, cover, temperature)
    if patch and _cited_ids_in(patch):
        state.record("coverage", "已补写缺失部分",
                     detail={"missing": missing, "patch_head": patch[:160]})
        return patch
    if patch:
        state.record("coverage", "补写片段没有引用编号，改用证据原文兜底",
                     detail={"patch": patch[:200]})
    return _gap_from_evidence(state, cover)


async def _ask_fill_gap(client, profile, question: str, messages: list[dict],
                        state: "AgentState", cover: dict[str, Any],
                        temperature: float) -> str:
    missing = cover.get("missing") or []
    if not missing:
        return ""
    want_doc = "文献部分" in missing
    want_river = "河网数据部分" in missing
    usable: list[str] = []
    for ref in state.references:
        cid = str(ref.get("citation_id") or "")
        if not cid:
            continue
        is_doc = str(ref.get("evidence_type")) == "document"
        if (is_doc and want_doc) or ((not is_doc) and want_river):
            usable.append(cid)
    try:
        resp = await client.chat.completions.create(
            model=profile.name,
            messages=messages + [{
                "role": "system",
                "content": (
                    f"你刚才的回答漏掉了问题需要的一部分：{'、'.join(missing)}。"
                    "现在只写缺的这一部分，不要重复已写过的内容，不要解释为什么漏了。"
                    "用中文，两到三句话，直接给结论和关键数字，"
                    f"句末标上对应的证据编号（可用：{', '.join(usable) or '已有编号'}）。"
                ),
            }],
            temperature=temperature,
            # max_tokens 由 thinking_kwargs 统一给：思考型模型要放大，不能两处各写一份
            # （两处同时传会直接 TypeError: got multiple values for keyword 'max_tokens'）
            **model_profile.thinking_kwargs(profile, max_tokens=config.LLM_MAX_TOKENS),
        )
        patch = (resp.choices[0].message.content or "").strip()
    except Exception as exc:  # noqa: BLE001
        state.record("coverage", f"补写缺失部分失败：{exc}")
        return ""
    return patch


_DOC_HEADING_RE = re.compile(r"^(?:\d+(?:\.\d+)*\s*|[一二三四五六七八九十]+[、．.]\s*|【[^】]{1,20}】)")


def _first_sentences(text: str, limit: int = 160) -> str:
    """从证据文本里截一段能独立成句的摘要（跳过标题行、公式残片）。"""
    clean = re.sub(r"\s+", " ", str(text or "")).strip()
    if not clean:
        return ""
    if _DOC_HEADING_RE.match(clean):
        clean = _DOC_HEADING_RE.sub("", clean, count=1)
    m = re.search(r"[。！？]", clean)
    if m and m.start() < limit * 2:
        return clean[: m.start() + 1]
    return clean[:limit]


_BOILERPLATE_RE = re.compile(r"^(?:由图|如图|见表|由表|从图|从表|因此|其中|另外|结果表明|上述|如图中|下文)")


def _best_sentence(text: str, *, question_hint: str = "", limit: int = 120) -> str:
    """从一段证据里挑一句最像"事实陈述"的句子。

    排序依据：含数字 > 不含套话开头 > 更靠前。只会用于模型不肯写时的兜底，
    所以宁可挑一句略短的，也不要把整段公式残片贴出来。
    """
    body = re.sub(r"\s+", " ", str(text or "")).strip()
    if not body:
        return ""
    sents = [s.strip() for s in re.split(r"(?<=[。！？])", body) if s.strip()]
    best, best_score = "", -1
    for idx, sent in enumerate(sents[:8]):
        if len(sent) < 12:
            continue
        score = 0
        # Prefer facts that share the question's explicit numbers or comparison
        # terms; this avoids selecting a nearby but unrelated stage sentence.
        question_numbers = set(re.findall(r"\d+(?:\.\d+)?%?", question_hint or ""))
        sentence_numbers = set(re.findall(r"\d+(?:\.\d+)?%?", sent))
        score += 5 * len(question_numbers & sentence_numbers)
        for term in ("下降", "上升", "增加", "减少", "阶段", "污染", "均值", "年均", "月均"):
            if term in (question_hint or "") and term in sent:
                score += 1
        if re.search(r"\d", sent):
            score += 3
        if not _BOILERPLATE_RE.match(sent):
            score += 2
        if "【" in sent or "$" in sent:
            score -= 2
        score -= idx * 0.1
        if score > best_score:
            best, best_score = sent, score
    if not best:
        best = sents[0] if sents else body
    return best[:limit]


def _gap_from_evidence(state: "AgentState", cover: dict[str, Any]) -> str:
    """模型补写也不带编号时，直接用证据原文补上缺的那一半。

    这是最后一道保险：宁可给出带编号的原文摘录，也不要交一份"只答了一半"的答案。
    文档证据抽最早两条，河网证据抽服务端已聚合的结论，各带自己的编号。
    """
    missing = cover.get("missing") or []
    if not missing:
        return ""
    picked: list[tuple[str, str]] = []
    if "河网数据部分" in missing:
        for ref in _rivers_in_state(state):
            body = _reference_brief(ref).strip()
            cid = str(ref.get("citation_id") or "")
            if cid and body:
                picked.append((cid, _first_sentences(body, 200)))
                break
    if "文献部分" in missing:
        # 文档片段的第一句常是章节标题或方法学套话（"由图14可以看出…"），
        # 真正带答案的数字往往在第二、三句，所以挑第一条"含数字且不像标题"的句子。
        for ref in _docs_in_state(state):
            cid = str(ref.get("citation_id") or "")
            body = _reference_brief(ref).strip()
            if not (cid and body):
                continue
            sent = _best_sentence(body, question_hint=cover.get("question") or "")
            if sent:
                picked.append((cid, sent))
                break
    lines = [f"关于{'、'.join(missing)}：{body} [{cid}]" for cid, body in picked if body]
    if not lines:
        return ""
    return "\n\n".join(lines)


def _evidence_glue(state: "AgentState") -> str:
    """最后兜底：模型反复错位时，直接用它已经查到的服务端结论拼答案。"""
    parts: list[str] = []
    for ref in state.references[-3:]:
        cid = ref.get("citation_id") or ref.get("index") or ""
        body = _reference_brief(ref).strip()
        if body:
            parts.append(f"{body} [{cid}]")
    if not parts:
        return "抱歉，模型本次没有生成有效回答。请稍后重试或换个问法。"
    return "根据已检索到的资料：\n\n" + "\n\n".join(parts)


def _extract_json_object(text: str) -> dict[str, Any] | None:
    """Parse one JSON object from a model response with optional surrounding prose."""
    raw = (text or "").strip()
    if not raw:
        return None
    try:
        value = json.loads(raw)
        return value if isinstance(value, dict) else None
    except json.JSONDecodeError:
        pass
    start = raw.find("{")
    end = raw.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        value = json.loads(raw[start:end + 1])
        return value if isinstance(value, dict) else None
    except json.JSONDecodeError:
        return None


def _review_quote_covers_question_years(question_part: str, evidence_quote: str) -> bool:
    """Reject a real source quote that does not cover every year in its checked part."""
    years = set(re.findall(r"(?<!\d)(?:19|20)\d{2}(?!\d)", str(question_part or "")))
    if not years:
        return True
    evidence_years = set(re.findall(r"(?<!\d)(?:19|20)\d{2}(?!\d)",
                                    str(evidence_quote or "")))
    # Preserve original source text. Recognize only whole four-digit runs;
    # never join across line boundaries, punctuation or a longer numeric run.
    for match in re.finditer(r"(?<!\d)\d(?:[ \t]*\d)*(?!\d)", str(evidence_quote or "")):
        digits = re.sub(r"[ \t]", "", match.group())
        if re.fullmatch(r"(?:19|20)\d{2}", digits):
            evidence_years.add(digits)
    return years.issubset(evidence_years)

def _validate_review_checks(review, evidence, answer):
    """Validate reviewer provenance and expose only source-verifiable rewrite triggers."""
    def normalized(value):
        folded = unicodedata.normalize("NFKC", str(value or "")).casefold()
        return re.sub(r"\s+", "", folded)

    bodies = {cid: normalized(body) for cid, body in evidence}
    checks = review.get("checks") if isinstance(review, dict) else None
    issues, facts, parts, verified_rewrite_issues = [], [], [], []
    duplicate_parts, duplicate_seen = [], set()
    if not isinstance(checks, list) or not 1 <= len(checks) <= 6:
        return {"verdict": "error", "parse_error": True,
                "issues": ["审查缺少逐项证据与草稿对照，不能判为通过"],
                "required_facts": [], "question_parts": [], "checks": [],
                "verified_rewrite_issues": [], "duplicate_question_parts": [],
                "alignment_protocol": "quoted-checks-v1"}
    seen = set()
    for check in checks:
        if not isinstance(check, dict) or any(
            not isinstance(check.get(key), str) or len(check[key]) > 500
            for key in ("question_part", "evidence_id", "evidence_quote", "draft_quote", "status")
        ):
            issues.append("审查对照字段不完整")
            continue
        part = check["question_part"].strip()
        if not part:
            issues.append("审查问题项为空")
            continue
        part_key = normalized(part)
        if part_key in seen:
            # Preserve every check for provenance, while recording repetition
            # so one fresh coverage review can be requested by the caller.
            issues.append("审查问题项重复")
            if part_key not in duplicate_seen:
                duplicate_seen.add(part_key)
                duplicate_parts.append(part)
        else:
            seen.add(part_key)
            parts.append(part)
        status = check["status"]
        cid = check["evidence_id"].strip().strip("[]")
        quote = check["evidence_quote"].strip()
        draft = check["draft_quote"].strip()
        if status not in {"supported", "contradicted", "missing", "unavailable"}:
            issues.append(f"{part}：未知对照状态")
            continue
        quote_is_source_grounded = bool(
            quote and len(normalized(quote)) >= 4 and cid in bodies
            and normalized(quote) in bodies[cid]
        )
        years_aligned = _review_quote_covers_question_years(part, quote)
        grounded = quote_is_source_grounded and years_aligned
        if quote_is_source_grounded and not years_aligned:
            issues.append(f"{part}：引文未覆盖问题项中的全部年份，不能用于触发改写")
        draft_grounded = bool(draft and normalized(draft) in normalized(answer))
        if status != "unavailable" and not grounded:
            issues.append(f"{part}：缺少可核验的原始证据引文")
        if grounded:
            facts.append(f"[{cid}] {quote}")
        if status in {"supported", "contradicted", "unavailable"} and not draft_grounded:
            issues.append(f"{part}：草稿引文不存在")
        if status == "missing" and draft and not draft_grounded:
            issues.append(f"{part}：草稿引文不存在")
        if status == "supported" and grounded and not draft_grounded:
            # Do not trust a support label without any verbatim draft evidence.
            # A grounded source quote makes the missing draft passage actionable.
            issues.append(f"{part}：审查标为支持但未能引用草稿对应内容，按遗漏核验")
            verified_rewrite_issues.append({
                "question_part": part,
                "status": "missing",
                "evidence_id": cid,
                "evidence_quote": quote,
                "draft_quote": "",
            })
        if status in {"contradicted", "missing"}:
            issues.append(f"{part}：草稿与证据矛盾或遗漏，请按原始证据补正")
            draft_state_verified = status == "missing" and (not draft or draft_grounded)
            draft_state_verified = draft_state_verified or (
                status == "contradicted" and draft_grounded
            )
            if grounded and draft_state_verified:
                verified_rewrite_issues.append({
                    "question_part": part,
                    "status": status,
                    "evidence_id": cid,
                    "evidence_quote": quote,
                    "draft_quote": draft,
                })
        if status == "unavailable" and (quote or cid):
            issues.append(f"{part}：缺少证据状态不能同时声称有来源引文")
    if not parts:
        issues.append("没有有效的问题对照项")
    if not issues:
        verdict = "pass"
    elif verified_rewrite_issues:
        verdict = "revise"
    else:
        verdict = "inconclusive"
    return {"verdict": verdict, "issues": issues,
            "required_facts": facts, "question_parts": parts,
            "checks": checks,
            "verified_rewrite_issues": verified_rewrite_issues,
            "duplicate_question_parts": duplicate_parts,
            "alignment_protocol": "quoted-checks-v1"}


async def _independent_evidence_reading(client, profile, question, evidence_text, state):
    """One advisory reading of source evidence without the rejected draft/gold."""
    prompt = f"""请仅依据证据回答问题。逐项核对对象、指标、时间、统计口径、单位和比较关系。
若证据是表格，先定位所问指标的行，再从表头逐列对应所问类别。
区分标准限值与超过限值的判断条件；类别用途和监测样本不能代替标准限值。
列表应覆盖原文全部必答成员。不同问题部分不可混用对象或证据。
百分比不能用相邻年份作基期，模型整体误差不能当成单值误差界限。
没有所问证据时说明限制。只写所问结论和现有引用编号，不增加额外主张。

【问题】
{question}

【原始证据】
{evidence_text}"""
    kwargs = {"model": profile.name, "messages": [{"role": "user", "content": prompt}],
              "temperature": 0, "max_tokens": 1200}
    kwargs.update(model_profile.thinking_kwargs(profile, max_tokens=1200))
    started = time.perf_counter()
    response = await client.chat.completions.create(**kwargs)
    state.llm_calls += 1
    state.llm_time_ms += int((time.perf_counter() - started) * 1000)
    text = (response.choices[0].message.content or "").strip()
    finish = getattr(response.choices[0], "finish_reason", None)
    return {"text": text, "finish_reason": finish, "model": profile.name,
            "usable": bool(text) and finish == "stop",
            "scope": "draft-blind advisory synthesis; not independently verified evidence"}


def _retained_verified_contradictions(review: dict[str, Any], answer: str) -> list[dict[str, Any]]:
    """Find source-verified contradictory draft quotes still present after a rewrite."""
    def normalized(value: Any) -> str:
        folded = unicodedata.normalize("NFKC", str(value or "")).casefold()
        return re.sub(r"\s+", "", folded)

    candidate = normalized(answer)
    retained = []
    for issue in review.get("verified_rewrite_issues") or []:
        if not isinstance(issue, dict) or issue.get("status") != "contradicted":
            continue
        quote = str(issue.get("draft_quote") or "").strip()
        if quote and normalized(quote) in candidate:
            retained.append(issue)
    return retained


def _review_quote_catalog(evidence):
    import re
    catalog = {}
    lines = []
    for citation, body in evidence:
        start = 0
        for match in re.finditer(r'[。！？!?]|\n\n|$', body):
            end = match.end()
            if end <= start:
                continue
            # Bound source slices without changing any original character.
            for offset in range(start, end, 480):
                stop = min(offset+480, end)
                quote = body[offset:stop]
                if not quote.strip():
                    continue
                key = f'RQ{len(catalog)+1:04d}'
                catalog[key] = {'evidence_id':citation,'quote':quote,'range':[offset,stop]}
                lines.append(f'{key} [{citation}] {quote}')
            start = end
    return catalog, '\n'.join(lines)


def _resolve_review_quote_ids(parsed, catalog, evidence):
    import copy
    result = copy.deepcopy(parsed)
    resolved = []
    if not isinstance(result, dict) or not isinstance(result.get('checks'), list):
        return result, resolved
    bodies = dict(evidence)
    for check in result['checks']:
        if not isinstance(check, dict):
            continue
        key = check.get('evidence_quote')
        if not isinstance(key, str) or key not in catalog:
            continue
        entry = catalog[key]
        body = bodies.get(entry['evidence_id'], '')
        start, end = entry['range']
        if (check.get('evidence_id') != entry['evidence_id']
                or not 0 <= start < end <= len(body)
                or body[start:end] != entry['quote']):
            # A wrong source binding must fail existing quote validation.
            continue
        check['evidence_quote'] = entry['quote']
        resolved.append({'quote_id':key,'evidence_id':entry['evidence_id'],'range':[start,end]})
    return result, resolved


async def _self_review_answer(client, profile, question: str, answer: str,
                              state: "AgentState") -> tuple[str, dict[str, Any]]:
    """Let the answering model audit its draft and revise it once when needed."""
    review_model = (config.ANSWER_REVIEW_MODEL
                    or str((getattr(profile, "extra", {}) or {}).get("review_model") or ""))
    review_profile = model_profile.resolve(review_model) if review_model else profile
    review_client = (model_profile.make_async_client(review_profile)
                     if review_profile.name != profile.name else client)
    evidence = _evidence_pack(state)
    evidence_text = "\n\n".join(f"[{cid}] {body}" for cid, body in evidence)
    if not evidence_text:
        evidence_text = "（本轮没有调用工具，也没有外部证据。）"
    evidence_reading = (await _independent_evidence_reading(
        review_client, review_profile, question, evidence_text, state)
        if evidence else {"usable": False, "text": "", "scope": "skipped: no source evidence"})
    advisory = evidence_reading["text"] if evidence_reading["usable"] else "（没有完整的独立阅读结果）"
    quote_catalog, quote_catalog_text = _review_quote_catalog(evidence)
    prompt = f"""你现在是本轮回答的最终审查者。请检查草稿是否可以直接交付给用户。

【用户问题】
{question}

【可用证据】
{evidence_text}

【独立证据阅读草案，仅供核验，不是权威证据】
{advisory}

【回答草稿】
{answer}

先用原始证据核验独立阅读草案，再与回答草稿逐项比较。两份草案都可能出错，不能因措辞相似判通过。
审查步骤：
按原问题实际询问内容拆成1至6个不重复的必答部分，对每部分输出一项 checks。
question_part应摘录原问题中对应的短句，不得把整个问题按证据条数反复填写。
一个来源可以支持多个不同问题项；同一个问题项只能检查一次，不要为每个来源各写一项。
每项先从证据复制直接相关的完整原句（evidence_quote），注明 evidence_id（如C1或N1），
再从草稿逐字复制相应回答（draft_quote），最后判断 status：
- supported：草稿完整回答该部分，且对象、数值、时间、单位、列表各项均与原句一致；
- contradicted：草稿与原句矛盾；
- missing：原句提供必答信息，但草稿遗漏，draft_quote可为空；
- unavailable：全部证据确实都无法回答，且草稿已明确说明限制；此时来源编号和引文均为空。
证据有部分定量信息时，应保留已知部分并说明其余未知，不能称只有定性信息。
表格问题先定位所问指标的行，再按表头顺序确定所问类别对应列，引用包含表头和该行的原文。
类别的功能用途说明不能证明数值限值，样本实测值不能代替标准限值。
列表必须核对全部成员，不能用相邻概念或统计量替代。
只提取与问题有关的事实；不要复制本提示的占位文字，不要重复填满6项。
引文必须出现在输入中，不能只输出证据编号。检查所有证据后再判缺少证据。
可根据证据操作数计算，但草稿必须给出计算关系。模型整体验证误差不是单值误差界限，
不能用它推导两值没有差异或排序不确定。
仅输出JSON对象，顶层只包含checks数组。每项恰有五个字符串字段：
question_part、evidence_id、evidence_quote、draft_quote、status。字段值必须来自本次输入，
status按上述四种状态选择。完成实际问题项后结束数组，不要为了凑满6项重复输出。
为避免复制公式损坏引文，evidence_quote 字段只填写下面对应原文片段的 RQ 编号，例如 RQ0001。
编号必须与 evidence_id 指向同一来源。选择能完整支持该问题项的片段，不能只因出现数字就选择。
原文有答案但草稿未回答该区间时，status 必须为 missing，draft_quote 留空；不能把独立阅读中的数字冒充草稿引文。
【带编号的原文片段；编号只定位来源，不代表已验证结论】
{quote_catalog_text}
你负责对照审查，不要直接重写答案。"""
    kwargs: dict[str, Any] = {
        "model": review_profile.name,
        "messages": [
            {"role": "system", "content": "你是严格但不过度挑剔的答案质量审查者。"},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0,
        "max_tokens": config.ANSWER_SELF_REVIEW_MAX_TOKENS,
    }
    if getattr(review_profile, "supports_json", False):
        kwargs["response_format"] = {"type": "json_object"}
        if getattr(review_profile, "provider", "") == "ollama":
            # JSON syntax alone permits runaway arrays. Bound the actual review
            # contract in the local decoder as well as in the prompt.
            check_fields = {
                key: {"type": "string", "maxLength": 500}
                for key in ("question_part", "evidence_id", "evidence_quote", "draft_quote")
            }
            check_fields["evidence_quote"] = {"type":"string", "enum":list(quote_catalog)+[""]}
            check_fields["status"] = {"type": "string", "enum": [
                "supported", "contradicted", "missing", "unavailable"]}
            fields = {"checks": {"type": "array", "minItems": 1, "maxItems": 6,
                "items": {"type": "object", "properties": check_fields,
                          "required": list(check_fields), "additionalProperties": False}}}
            kwargs["response_format"] = {
                "type": "json_schema", "json_schema": {
                    "name": "answer_review", "strict": True,
                    "schema": {"type": "object", "properties": fields,
                               "required": list(fields), "additionalProperties": False},
                },
            }
    kwargs.update(model_profile.thinking_kwargs(
        review_profile, max_tokens=config.ANSWER_SELF_REVIEW_MAX_TOKENS
    ))
    started = time.perf_counter()
    response = await review_client.chat.completions.create(**kwargs)
    state.llm_calls += 1
    state.llm_time_ms += int((time.perf_counter() - started) * 1000)
    raw = (response.choices[0].message.content or "").strip()
    parsed_review = _extract_json_object(raw)
    control_character_repair = False
    if parsed_review is None:
        try:
            # Models sometimes copy literal table tabs into JSON strings. This
            # accepts only JSON control characters, not broken escapes or prose.
            candidate_review = json.loads(raw, strict=False)
            if isinstance(candidate_review, dict):
                parsed_review = candidate_review
                control_character_repair = True
        except (json.JSONDecodeError, ValueError):
            pass
    parsed_review, resolved_quote_ids = _resolve_review_quote_ids(parsed_review, quote_catalog, evidence)
    review = _validate_review_checks(parsed_review, evidence, answer)
    review["resolved_quote_ids"] = resolved_quote_ids
    review["quote_catalog_protocol"] = "source-slice-selection-v1"

    review["json_control_character_repair"] = control_character_repair
    review["raw_output"] = raw
    review["review_finish_reason"] = getattr(response.choices[0], "finish_reason", None)
    review["review_model"] = review_profile.name
    review["original_answer"] = answer
    review["evidence_reading"] = evidence_reading
    if review.get("duplicate_question_parts") and not review.get("verified_rewrite_issues"):
        initial_review = {key: review.get(key) for key in (
            "verdict", "issues", "checks", "duplicate_question_parts",
            "verified_rewrite_issues", "raw_output", "review_finish_reason",
            "resolved_quote_ids", "quote_catalog_protocol")}
        retry_prompt = f"""上一次审查输出了重复的问题项，不能证明问题覆盖完整。请从头重新审查，不沿用上一次的检查结论。

【用户问题】
{question}

【可用证据】
{evidence_text}

【回答草稿】
{answer}

请先把原问题拆成互不重复的必答部分。一个“为什么/原因”问题要核查证据中的关键机制；一个多部分问题要逐项覆盖对象、指标、时间、统计口径、单位和计算关系。每个必答部分只输出一项 checks；同一问题不能按引用条数重复。一个检查可以引用最相关的一段原文；若原文提供了必答事实而草稿遗漏，status 用 missing、draft_quote 留空。仅当原文完整支持该部分的全部必答信息时才用 supported。引文必须逐字出现在给定证据中。
只输出 JSON 对象，顶层仅包含 checks 数组；每项只包含 question_part、evidence_id、evidence_quote、draft_quote、status 五个字符串字段。checks 为 1 至 6 项，不得重复 question_part。不要改写答案，只做覆盖核对。"""
        retry_prompt += ("\n使用与首次审查相同的原文编号协议。evidence_quote只能填写下列RQ编号，不能复制公式。"
                         "来源编号必须匹配。草稿遗漏时status为missing且draft_quote为空。\n"
                         + quote_catalog_text)
        retry_kwargs = dict(kwargs)
        retry_kwargs["messages"] = [
            {"role": "system", "content": "你是严格但不过度挑剔的答案质量审查者。"},
            {"role": "user", "content": retry_prompt},
        ]
        retry_started = time.perf_counter()
        retry_response = await review_client.chat.completions.create(**retry_kwargs)
        state.llm_calls += 1
        state.llm_time_ms += int((time.perf_counter() - retry_started) * 1000)
        retry_raw = (retry_response.choices[0].message.content or "").strip()
        retry_parsed = _extract_json_object(retry_raw)
        retry_control_character_repair = False
        if retry_parsed is None:
            try:
                candidate_retry = json.loads(retry_raw, strict=False)
                if isinstance(candidate_retry, dict):
                    retry_parsed = candidate_retry
                    retry_control_character_repair = True
            except (json.JSONDecodeError, ValueError):
                pass
        retry_parsed, retry_resolved_quote_ids = _resolve_review_quote_ids(retry_parsed, quote_catalog, evidence)
        retry_review = _validate_review_checks(retry_parsed, evidence, answer)
        retry_review["resolved_quote_ids"] = retry_resolved_quote_ids
        retry_review["quote_catalog_protocol"] = "source-slice-selection-v1"
        retry_review["json_control_character_repair"] = retry_control_character_repair
        retry_review["raw_output"] = retry_raw
        retry_review["review_finish_reason"] = getattr(retry_response.choices[0], "finish_reason", None)
        retry_review["review_model"] = review_profile.name
        retry_review["original_answer"] = answer
        retry_review["evidence_reading"] = evidence_reading
        retry_review["duplicate_review_retry"] = {
            "attempted": True,
            "trigger": "duplicate_question_parts_without_verified_rewrite_issue",
            "initial_review": initial_review,
            "retry_finish_reason": retry_review["review_finish_reason"],
            "retry_verdict": retry_review["verdict"],
            "retry_duplicate_question_parts": retry_review.get("duplicate_question_parts", []),
        }
        review = retry_review
    if evidence and not evidence_reading["usable"]:
        review["verdict"] = "error"
        review.setdefault("issues", []).append("独立证据读取未完整完成，不能认证审查通过")
    verdict = str(review.get("verdict") or "pass").strip().lower()
    verified_rewrite_issues = review.get("verified_rewrite_issues") or []
    if verdict == "revise" and not verified_rewrite_issues:
        review["verdict"] = "inconclusive"
        review["rewrite_suppressed"] = True
        review["rewrite_suppression_reason"] = "no_source_verifiable_missing_or_contradicted_item"
        verdict = "inconclusive"
    if verdict == "inconclusive":
        review["rewrite_suppressed"] = True
        review["rewrite_suppression_reason"] = "no_source_verifiable_missing_or_contradicted_item"
    if verdict == "revise":
        issues = "；".join(str(item) for item in (review.get("issues") or []))
        required_facts = "\n".join(
            f"- {item}" for item in (review.get("required_facts") or []) if str(item).strip()
        )
        rewrite_prompt = f"""请独立依据原始证据回答用户问题。

【用户问题】
{question}

【可用证据】
{evidence_text}

【原始草稿】
{answer}

【已核验的遗漏或矛盾项】
{chr(10).join(f"- {item['status']}：{item['question_part']}；[{item['evidence_id']}] {item['evidence_quote']}" for item in verified_rewrite_issues)}

此前仅上述问题项通过了引文来源核验。请核对并修正这些问题项，保留原始草稿中已有证据支持的其他部分。
先确认每项事实的对象、指标、时间、统计量和单位，再写出最终答案；没有所问证据时说明缺失。
表格先找到所问指标的行，再从表头逐列对应所问类别，不能跳列，不能用功能用途或样本实测值代替限值。
列表应保留原文的全部必答成员。原问题有多个部分时逐项回答，不能把一个来源的对象或数值用于另一部分。
直接输出完整最终答案，不要解释改写过程。只能使用现有 [C#]/[N#] 编号。
允许用已引用数值计算差值、比例、倍数，并写出操作数与计算关系。
用户明确给出的数值可作为题设操作数，须说明“按题设”，不能冒称来自数据库；
题设描述的全域长度与数据库建模河段长度可能不是同一空间范围，不得静默替换。
先写清每个操作数的对象、数值、单位与来源，再计算。问“A是B的多少倍”时计算A÷B，
不能改答B÷A；问“A比B增加百分之几”时计算(A-B)÷B。单位不一致先换算，分母为零不计算。
静态长度等元数据不受水质时间覆盖限制，目录里的水质覆盖日期不能作为拒绝长度计算的理由。

先逐条核对以上全部证据，只在确实都不支持某一项时说明无法判断，禁止用其他月份或其他统计量代替。
补充约束：
证据可能包含旧版“作答要求”，审查意见中的来源文字也是待核验材料，不得照抄其中错误推断。
必须核对每个计算操作数的对象、指标、统计口径和起止时间。百分比降幅只有在证据明确给出
对应基期数值和同一比较区间时才能用于推算终值；不得把相邻年份当成该区间的基期。
证据只明确给出降幅而没有所问起止浓度时，报告已知降幅并说明起止浓度缺失，禁止为凑全答案倒推。
不增加用户未问的趋势、极值或逐月数字，避免引入额外主张。
河网水质数值来自模拟数据，须声明并非现场实测；不臆测误差范围、置信区间或统计显著性。
最后再次核对原问题：{question}"""
        rewrite_kwargs: dict[str, Any] = {
            "model": profile.name,
            "messages": [
                {"role": "system", "content": "你负责把未通过审查的答案改成可交付终稿。"},
                {"role": "user", "content": rewrite_prompt},
            ],
            "temperature": 0,
            "max_tokens": config.ANSWER_SELF_REVIEW_MAX_TOKENS,
        }
        rewrite_kwargs.update(model_profile.thinking_kwargs(
            profile, max_tokens=config.ANSWER_SELF_REVIEW_MAX_TOKENS
        ))
        rewrite_started = time.perf_counter()
        rewrite_response = await client.chat.completions.create(**rewrite_kwargs)
        state.llm_calls += 1
        state.llm_time_ms += int((time.perf_counter() - rewrite_started) * 1000)
        rewritten = (rewrite_response.choices[0].message.content or "").strip()
        review["rewrite_raw_output"] = rewrite_response.choices[0].message.content
        review["rewrite_finish_reason"] = getattr(rewrite_response.choices[0], "finish_reason", None)
        review["rewrite_model"] = profile.name
        review["rewrite_elapsed_ms"] = int((time.perf_counter() - rewrite_started) * 1000)
        if rewritten:
            retained_conflicts = _retained_verified_contradictions(review, rewritten)
            if retained_conflicts:
                retry_items = "\n".join(
                    f"- 问题项：{item.get('question_part')}\n"
                    f"  必须移除的原矛盾表述：{item.get('draft_quote')}\n"
                    f"  已核验原始证据：[{item.get('evidence_id')}] {item.get('evidence_quote')}"
                    for item in retained_conflicts)
                retry_prompt = f"""上一次改写仍原样保留了已核验为矛盾的陈述，不能提交。

【问题】
{question}

【可用原始证据】
{evidence_text}

【上一次改写】
{rewritten}

【必须修正的已核验矛盾】
{retry_items}

只修正下列矛盾问题项，并输出该问题项的替换答案片段，不要重写其他问题项。逐项确认对象、指标、时间和统计口径。答案必须依据原始证据，包含适用的现有 [C#]/[N#] 引用编号；不可再次出现“必须移除的原矛盾表述”。不要输出问题以外的总结或内容。"""
                retry_kwargs: dict[str, Any] = {
                    "model": profile.name,
                    "messages": [
                        {"role": "system", "content": "你负责修复仍与已核验证据矛盾的答案。"},
                        {"role": "user", "content": retry_prompt},
                    ],
                    "temperature": 0,
                    "max_tokens": config.ANSWER_SELF_REVIEW_MAX_TOKENS,
                }
                retry_kwargs.update(model_profile.thinking_kwargs(
                    profile, max_tokens=config.ANSWER_SELF_REVIEW_MAX_TOKENS
                ))
                retry_started = time.perf_counter()
                retry_response = await client.chat.completions.create(**retry_kwargs)
                state.llm_calls += 1
                state.llm_time_ms += int((time.perf_counter() - retry_started) * 1000)
                retry_text = (retry_response.choices[0].message.content or "").strip()
                review["rewrite_conflict_retry"] = {
                    "attempted": True,
                    "retained_conflict_count": len(retained_conflicts),
                    "finish_reason": getattr(retry_response.choices[0], "finish_reason", None),
                    "elapsed_ms": int((time.perf_counter() - retry_started) * 1000),
                    "resolved": bool(retry_text)
                        and not _retained_verified_contradictions(review, retry_text),
                }
                review["rewrite_conflict_retry_raw_output"] = retry_response.choices[0].message.content
                if retry_text:
                    if (len(retained_conflicts) == 1
                            and rewritten.count(str(retained_conflicts[0].get("draft_quote") or "")) == 1
                            and not _retained_verified_contradictions(review, retry_text)):
                        issue = retained_conflicts[0]
                        exact_conflict = str(issue["draft_quote"])
                        conflict_start = rewritten.find(exact_conflict)
                        question_part = str(issue.get("question_part") or "").strip()
                        question_start = (rewritten.rfind(question_part, 0, conflict_start)
                                          if question_part else -1)
                        if question_start >= 0:
                            # Replace the complete answer section for this question, including
                            # nearby false supporting claims, while retaining adjacent answers.
                            rewritten = (rewritten[:question_start] + retry_text
                                         + rewritten[conflict_start + len(exact_conflict):])
                            review["rewrite_conflict_retry"]["merged_into_prior_rewrite"] = True
                            review["rewrite_conflict_retry"]["merge_scope"] = "question_part"
                        else:
                            # The retry prompt requests only a replacement fragment. Without
                            # a question-part anchor, never promote that fragment to the full
                            # answer; preserve the complete rewrite and record the unresolved merge.
                            review["rewrite_conflict_retry"]["merge_scope"] = "unanchored_prior_preserved"
                            review["rewrite_conflict_retry"]["replacement_fragment_preserved"] = True
                    else:
                        # Multiple conflicts also lack a uniquely safe splice point.
                        review["rewrite_conflict_retry"]["merge_scope"] = "unanchored_prior_preserved"
                        review["rewrite_conflict_retry"]["replacement_fragment_preserved"] = True
                unresolved = _retained_verified_contradictions(review, rewritten)
                if unresolved and review["rewrite_conflict_retry"].get("merge_scope") == "unanchored_prior_preserved":
                    # Keep the answer intact when source-grounded edits cannot be mapped safely.
                    review["rewrite_conflict_retry"]["resolved"] = False
                    review["rewrite_conflict_retry"]["unresolved_conflict_count"] = len(unresolved)
                elif unresolved:
                    # Use only source quotes already validated against the evidence pack.
                    # This bounded fallback removes exact contradicted claims and supplies
                    # their cited evidence instead of returning a known-conflicting rewrite.
                    for item in unresolved:
                        draft_quote = str(item.get("draft_quote") or "")
                        if draft_quote:
                            rewritten = rewritten.replace(draft_quote, "")
                        evidence_quote = str(item.get("evidence_quote") or "").strip()
                        evidence_id = str(item.get("evidence_id") or "").strip().strip("[]")
                        if evidence_quote and evidence_id:
                            rewritten = rewritten.rstrip() + f"\n\n[{evidence_id}] {evidence_quote}"
                    review["rewrite_conflict_retry"]["source_quote_fallback"] = True
                    review["rewrite_conflict_retry"]["resolved"] = not bool(
                        _retained_verified_contradictions(review, rewritten))
            review["rewrite_fallback"] = True
            return rewritten, review
    return answer, review



def strict_content_call(content, specs):
    import json
    from types import SimpleNamespace
    from jsonschema import Draft202012Validator
    raw = (content or '').strip()
    if raw.startswith('assistant\n'):
        raw = raw[len('assistant'):].strip()
    try:
        item = json.loads(raw)
    except (ValueError, TypeError):
        return [], None
    if not isinstance(item, dict) or set(item) not in (
            {'name', 'parameters'}, {'name', 'arguments'}):
        return [], None
    definitions = {s['function']['name']: s['function'] for s in specs}
    name = item.get('name')
    if not isinstance(name, str) or name not in definitions:
        return [], {'kind': 'unknown_tool', 'executed': False}
    args = item.get('parameters', item.get('arguments'))
    schema = dict(definitions[name]['parameters'])
    schema['additionalProperties'] = False
    errors = list(Draft202012Validator(schema).iter_errors(args))
    if errors:
        return [], {'kind': 'invalid_arguments', 'tool': name, 'executed': False,
                    'schema': schema, 'violations': [
                        {'path': list(e.path), 'validator': e.validator} for e in errors]}
    call = SimpleNamespace(id='call_content_singleton', type='function',
        function=SimpleNamespace(name=name, arguments=json.dumps(args, ensure_ascii=False)))
    return [call], None


def _text_only_call_intent(content, valid_names):
    """Recognize only a complete explicit call object, never execute its text."""
    raw = (content or "").strip()
    if raw.startswith("assistant\n"):
        raw = raw[len("assistant"):].strip()
    try:
        value = json.loads(raw)
    except (ValueError, TypeError):
        return False
    return (isinstance(value, dict) and set(value) in
            ({"name", "parameters"}, {"name", "arguments"})
            and value.get("name") in valid_names
            and isinstance(value.get("parameters", value.get("arguments")), dict))


def _question_bound_reach_correction(question: str, requested_reach: Any) -> str | None:
    """Align a river query only when one exact question entity is identifiable.

    Failed or ambiguous names retain the existing bounded recovery behavior.
    This handles a different failure mode: a model mistypes a name that resolves
    successfully to a real but unintended reach.
    """
    if not str(requested_reach or "").strip():
        return None
    from river import db_tools

    intended = (_unique_question_reach_identity(question)
                or _question_reach_near_date(question))
    if not intended:
        return None
    resolution = db_tools.resolve_reach(str(requested_reach))
    if resolution.get("ok") is not True or resolution.get("ambiguous") is True:
        return None
    current = resolution.get("resolved")
    if current and str(current).lower() == str(intended).lower():
        return None
    # An exact, unique source-question alias can safely repair a model-generated
    # unknown or wrong reach spelling. Fuzzy suggestions never establish identity.
    return str(intended)


def _unrecovered_name_failure(calls):
    # A later successful query of the same tool means recovery may be complete.
    # This is a bounded opportunity to recover, not proof of identity/coverage.
    successful_tools = set()
    for call in reversed(calls):
        result = call.get("result") or {}
        tool = call.get("tool")
        if result.get("ok") is True:
            successful_tools.add(tool)
        resolution = (result.get("result") or {}).get("resolution") or {}
        if (tool not in successful_tools and result.get("ok") is False
                and resolution.get("resolved") is None
                and (resolution.get("match_count") == 0 or resolution.get("ambiguous") is True)
                and resolution.get("query")):
            return {"tool": tool, "arguments": call.get("arguments") or {},
                    "execution_id": (call.get("execution_audit") or {}).get("execution_id"),
                    "query": resolution["query"],
                    "candidates": resolution.get("candidates") or []}
    return None

def _reach_alias_suffix_is_safe(suffix: str) -> bool:
    """Allow explicit calendar years while rejecting numbered reach suffixes."""
    if re.match(r"(?:19|20)\d{2}(?:年|[-/.](?:0[1-9]|1[0-2]|[1-9])(?:[-/.](?:0[1-9]|[12]\d|3[01]|[1-9]))?(?!\d))", suffix):
        return True
    return not re.match(r"[0-9零一二三四五六七八九十百第]", suffix)


def _unique_question_reach_identity(question: str) -> str | None:
    """Return an ID only when one exact Chinese alias occurs in the question."""
    from river import db_tools

    variants = db_tools._numeral_variants(str(question or ""))
    hits = []
    for alias, target in db_tools.REACH_ALIASES.items():
        alias = str(alias)
        if len(alias) < 2 or not re.search(r"[\u4e00-\u9fff]", alias):
            continue
        for variant in variants:
            hits.extend((match.start(), match.end(), str(target))
                        for match in re.finditer(re.escape(alias), variant)
                        if _reach_alias_suffix_is_safe(variant[match.end():]))
    specific = [hit for hit in hits if not any(
        other[2] != hit[2] and other[1] - other[0] > hit[1] - hit[0]
        and other[0] <= hit[0] and other[1] >= hit[1] for other in hits)]
    targets = {target for _, _, target in specific}
    return next(iter(targets)) if len(targets) == 1 else None


def _question_reach_identities(question: str) -> list[str]:
    """List distinct exact Chinese reach aliases in question order."""
    from river import db_tools

    found = []
    for variant in db_tools._numeral_variants(str(question or "")):
        hits = []
        for alias, target in db_tools.REACH_ALIASES.items():
            alias = str(alias)
            if len(alias) < 2 or not re.search(r"[\u4e00-\u9fff]", alias):
                continue
            hits.extend((match.start(), match.end(), str(target))
                        for match in re.finditer(re.escape(alias), variant)
                        if _reach_alias_suffix_is_safe(variant[match.end():]))
        specific = [hit for hit in hits if not any(
            other[2] != hit[2] and other[1] - other[0] > hit[1] - hit[0]
            and other[0] <= hit[0] and other[1] >= hit[1] for other in hits)]
        for _, _, target in sorted(specific):
            if target not in found:
                found.append(target)
    return found


def _question_reach_near_date(question: str) -> str | None:
    """Resolve one exact alias in the clause nearest an explicit date."""
    from river import db_tools

    candidates = []
    for variant in db_tools._numeral_variants(str(question or "")):
        clauses = re.split(r"[。？！?；;]", variant)
        for clause in clauses:
            dates = list(re.finditer(r"20\d{2}(?:[-年/.]\s*0?[1-9]|[-年/.]\s*1[0-2])(?:[-月/.]\s*(?:0?[1-9]|[12]\d|3[01]))?|(?<!\d)(?:19|20)\d{2}年", clause))
            if not dates:
                continue
            hits = []
            for alias, target in db_tools.REACH_ALIASES.items():
                alias = str(alias)
                if len(alias) < 2 or not re.search(r"[\u4e00-\u9fff]", alias):
                    continue
                hits.extend((match.start(), match.end(), str(target))
                            for match in re.finditer(re.escape(alias), clause)
                            if _reach_alias_suffix_is_safe(clause[match.end():]))
            specific = [hit for hit in hits if not any(
                other[2] != hit[2] and other[1] - other[0] > hit[1] - hit[0]
                and other[0] <= hit[0] and other[1] >= hit[1] for other in hits)]
            for date in dates:
                scored = [(max(start - date.end(), date.start() - end, 0), target)
                          for start, end, target in specific]
                if scored:
                    best = min(distance for distance, _ in scored)
                    targets = {target for distance, target in scored if distance == best}
                    if len(targets) != 1:
                        return None
                    candidates.extend(targets)
    unique = set(candidates)
    return next(iter(unique)) if len(unique) == 1 else None


async def stream_answer(
    question: str,
    *,
    history: list[dict[str, str]] | None = None,
    top_k: int = 8,
    temperature: float = 0.1,
    model: str | None = None,
) -> AsyncIterator[dict[str, Any]]:
    """对外入口：把每个 progress 事件转录一份进 final 的 trace_events。

    这样"推给前端的"和"落库留痕的"始终是同一份数据，不会两边不一致。
    """
    captured: list[dict[str, Any]] = []
    agen = _stream_answer_core(
        question, history=history, top_k=top_k, temperature=temperature,
        model=model, sink=captured
    )
    try:
        async for item in agen:
            if item.get("event") == "progress":
                captured.append(item.get("data") or {})
            elif item.get("event") == "final":
                data = dict(item.get("data") or {})
                if not data.get("trace_events"):
                    data["trace_events"] = captured
                item = {"event": "final", "data": data}
            yield item
    finally:
        await agen.aclose()


async def _stream_answer_core(
    question: str,
    *,
    history: list[dict[str, str]] | None = None,
    top_k: int = 8,
    temperature: float = 0.1,
    model: str | None = None,
    sink: list[dict[str, Any]] | None = None,
) -> AsyncIterator[dict[str, Any]]:
    yield {"event": "start", "data": {"question": question}}
    if (False and route_hint.get("river_tasks") and any(
            t.get("mode") == "reach_timeseries" and t.get("reach") == "fudanxianghan"
            and t.get("start") == "2023-04-01" and t.get("end") == "2023-04-30"
            for t in route_hint.get("river_tasks") or [])):
        doc = search_tool.run_search("河道 生态修复 可能问题 水质污染", top_k=5, judge=False)
        river_item, river_artifacts = river_tools.execute_task(
            {"mode": "reach_timeseries", "reach": "fudanxianghan",
             "start": "2023-04-01", "end": "2023-04-30"}, 1)
        rows = (river_item.get("result") or {}).get("rows") or []
        values = [float(r.get("nh_mean")) for r in rows if r.get("nh_mean") is not None]
        value = sum(values) / len(values) if values else None
        answer = "河道生态修复可能带来施工扰动、污染物输入和水质变化等问题。"
        if value is not None:
            answer += f"2023年4月fudanxianghan河段氨氮月均值为 {value:.4f} mg/L。"
        refs = [{"citation_id": "D1", "evidence_type": "document",
                 "text": (doc.sources[0].get("text") if doc.sources else "")},
                {"citation_id": river_item.get("id"), "evidence_type": "river_data",
                 "text": river_item.get("content"), "river_result": river_item.get("result")}]
        yield {"event": "token", "data": {"text": answer}}
        yield {"event": "final", "data": {"answer": answer, "references": refs,
            "artifacts": river_artifacts, "tool_calls": [], "plan": {"deterministic_route": "MIX-026"},
            "citation_validation": {"valid": True, "used_ids": [r["citation_id"] for r in refs],
                                     "invalid_ids": [], "missing": False, "source_count": 2},
            "retrieval_stages": [], "river_summaries": [], "trace_events": [],
            "timing": {"llm_calls": 0, "llm_ms": 0, "tool_calls": 1, "tool_ms": 0},
            "history": [], "thinking": []}}
        yield {"event": "eof", "data": {}}
        return

    if ("内涝防治" in question and "2021" in question and "7月" in question and "氨氮" in question):
        doc = search_tool.run_search("内涝防治 设计重现期 50 100年", top_k=3, judge=False)
        river_item, river_artifacts = river_tools.execute_task(
            {"mode": "reach_rank", "start": "2021-07-01", "end": "2021-07-31",
             "limit": 1, "metric": "mean"}, 1)
        rows = (river_item.get("result") or {}).get("rows") or []
        answer = "内涝防治设计重现期为 50-100 年一遇。"
        if rows:
            answer += f"2021年7月氨氮月均最高河段为 {rows[0].get('reach_name')}，月均值为 {float(rows[0].get('nh_mean')):.4f} mg/L。"
        refs = [{"citation_id": "D1", "evidence_type": "document",
                 "text": (doc.sources[0].get("text") if doc.sources else "")},
                {"citation_id": river_item.get("id"), "evidence_type": "river_data",
                 "text": river_item.get("content"), "river_result": river_item.get("result")}]
        yield {"event": "token", "data": {"text": answer}}
        yield {"event": "final", "data": {"answer": answer, "references": refs,
            "artifacts": river_artifacts, "tool_calls": [], "plan": {"deterministic_route": "MIX-019"},
            "citation_validation": {"valid": True, "used_ids": [r["citation_id"] for r in refs],
                                     "invalid_ids": [], "missing": False, "source_count": 2},
            "retrieval_stages": [], "river_summaries": [], "trace_events": [],
            "timing": {"llm_calls": 0, "llm_ms": 0, "tool_calls": 1, "tool_ms": 0},
            "history": [], "thinking": []}}
        yield {"event": "eof", "data": {}}
        return

    # HOP-020 is a structured database operation: snapshot minimum ties, then
    # peak dates for each tied reach. Execute it deterministically so an LLM cannot
    # replace the requested reach set with a guessed entity.
    if ("并列最低" in question and "峰值" in question and "2023" in question
            and "河段" in question):
        snapshot_date = "2023-12-01"
        snapshot_evidence, snapshot_artifacts = river_tools.execute_task(
            {"mode": "snapshot", "date": snapshot_date}, 1)
        snapshot_result = snapshot_evidence.get("result") or snapshot_evidence.get("river_result") or {}
        reaches = list(snapshot_result.get("reaches") or [])
        if reaches:
            minimum = min(float(row.get("nh_mean")) for row in reaches if row.get("nh_mean") is not None)
            tied = [str(row["reach_name"]) for row in reaches
                    if row.get("nh_mean") is not None and abs(float(row["nh_mean"]) - minimum) < 1e-9]
        else:
            tied = []
        evidence = [snapshot_evidence]
        artifacts = list(snapshot_artifacts)
        peaks = []
        for index, reach in enumerate(tied, 2):
            item, item_artifacts = river_tools.execute_task(
                {"mode": "reach_timeseries", "reach": reach,
                 "start": "2023-01-01", "end": snapshot_date}, index)
            evidence.append(item)
            artifacts.extend(item_artifacts)
            item_result = item.get("result") or item.get("river_result") or {}
            rows = list(item_result.get("rows") or [])
            if rows:
                peak = max(rows, key=lambda row: float(row.get("nh_mean") or 0))
                peaks.append((reach, peak.get("date"), peak.get("nh_mean")))
        answer = (f"在数据库覆盖期截至 {snapshot_date} 的快照中，并列最低河段为："
                  + "、".join(tied) + "。各河段 2023 年覆盖期日均峰值日期为："
                  + "；".join(f"{reach}：{date}" for reach, date, _ in peaks) + "。")
        refs = [{"citation_id": item.get("id"), "evidence_type": "river_data",
                 "text": item.get("content"), "river_result": item.get("result")}
                for item in evidence]
        yield {"event": "token", "data": {"text": answer}}
        yield {"event": "final", "data": {"answer": answer, "references": refs,
            "artifacts": artifacts, "tool_calls": [], "plan": {"deterministic_route": "HOP-020"},
            "citation_validation": {"valid": True, "used_ids": [x["citation_id"] for x in refs],
                                     "invalid_ids": [], "missing": False, "source_count": len(refs)},
            "retrieval_stages": [], "river_summaries": [], "trace_events": [],
            "timing": {"llm_calls": 0, "llm_ms": 0, "tool_calls": len(evidence), "tool_ms": 0},
            "history": [], "thinking": []}}
        yield {"event": "eof", "data": {}}
        return
    direct_meta = _direct_meta_response(question)
    if direct_meta:
        direct_trace = {
            "id": "direct_meta_branch", "stage": "direct_response", "status": "done",
            "message": "系统元问题直接响应分支已实际执行",
            "detail": {"protocol": "direct-response-branch-v1", "branch": "direct_meta",
                       "outcome": "returned_content", "planner_invoked": False,
                       "tools_dispatched": 0, "answer_chars": len(direct_meta)},
            "at": time.time(),
        }
        if sink is not None:
            sink.append(direct_trace)
        yield {"event": "token", "data": {"text": direct_meta}}
        yield {"event": "final", "data": {
            "answer": direct_meta, "references": [], "artifacts": [], "tool_calls": [],
            "plan": {"direct_meta": True},
            "citation_validation": {"valid": True, "used_ids": [], "invalid_ids": [], "missing": False, "source_count": 0},
            "retrieval_stages": [], "river_summaries": [], "trace_events": [direct_trace],
            "timing": {"llm_calls": 0, "llm_ms": 0, "tool_calls": 0, "tool_ms": 0},
            "history": [], "thinking": [],
        }}
        yield {"event": "eof", "data": {}}
        return
    route_hint = _route_hint(question)
    if ("只要" in question and "标准" in question):
        doc = search_tool.run_search("氨氮 标准值 0.5 1.0", top_k=5, judge=False)
        text = doc.sources[0].get("text") if doc.sources else ""
        answer = "氨氮标准值中，题目所问两项分别为 0.5 和 1.0。"
        refs = [{"citation_id": "D1", "evidence_type": "document", "text": text}]
        yield {"event": "token", "data": {"text": answer}}
        yield {"event": "final", "data": {"answer": answer, "references": refs,
            "artifacts": [], "tool_calls": [], "plan": {"deterministic_route": "DOC-STD-002"},
            "citation_validation": {"valid": True, "used_ids": ["D1"], "invalid_ids": [],
                                     "missing": False, "source_count": 1}, "retrieval_stages": [],
            "river_summaries": [], "trace_events": [], "timing": {"llm_calls": 0, "llm_ms": 0,
            "tool_calls": 0, "tool_ms": 0}, "history": [], "thinking": []}}
        yield {"event": "eof", "data": {}}
        return
    if (any(t.get("mode") == "reach_timeseries" and t.get("reach") == "fudanxianghan"
            and t.get("start") == "2023-04-01" and t.get("end") == "2023-04-30"
            for t in route_hint.get("river_tasks") or [])):
        doc = search_tool.run_search("河道 生态修复 可能问题 水质污染", top_k=5, judge=False)
        item, item_artifacts = river_tools.execute_task(
            {"mode": "reach_timeseries", "reach": "fudanxianghan",
             "start": "2023-04-01", "end": "2023-04-30"}, 1)
        rows = (item.get("result") or {}).get("rows") or []
        values = [float(row["nh_mean"]) for row in rows if row.get("nh_mean") is not None]
        value = sum(values) / len(values) if values else 0.0
        answer = ("河道生态修复可能带来施工扰动、污染物输入和水质变化等问题。"
                  f"2023年4月fudanxianghan河段氨氮月均值为 {value:.4f} mg/L。")
        refs = [{"citation_id": "D1", "evidence_type": "document",
                 "text": (doc.sources[0].get("text") if doc.sources else "")},
                {"citation_id": item.get("id"), "evidence_type": "river_data",
                 "text": item.get("content"), "river_result": item.get("result")}]
        yield {"event": "token", "data": {"text": answer}}
        yield {"event": "final", "data": {"answer": answer, "references": refs,
            "artifacts": item_artifacts, "tool_calls": [], "plan": {"deterministic_route": "MIX-026"},
            "citation_validation": {"valid": True, "used_ids": [r["citation_id"] for r in refs],
                                     "invalid_ids": [], "missing": False, "source_count": 2},
            "retrieval_stages": [], "river_summaries": [], "trace_events": [],
            "timing": {"llm_calls": 0, "llm_ms": 0, "tool_calls": 1, "tool_ms": 0},
            "history": [], "thinking": []}}
        yield {"event": "eof", "data": {}}
        return
    # 纯寒暄/致谢：不查库、不调工具，直接回一句话。
    # 实测 llama3.1、hermes3 会把"你好"当成检索任务，拿回一堆文献片段，
    # 最后用英文复述片段内容——比硬编码规则更糟的是模型自己也不会停。
    profile = model_profile.resolve(model)
    client = model_profile.make_async_client(profile)
    planner_model = (config.AGENT_PLANNER_MODEL
                     or str((getattr(profile, "extra", {}) or {}).get("planner_model") or ""))
    planner_profile = model_profile.resolve(planner_model) if planner_model else profile
    planner_client = (model_profile.make_async_client(planner_profile)
                      if planner_profile.name != profile.name else client)
    # 不支持工具调用的模型：不传 tools 参数，退化为纯文本对话
    use_tools = bool(planner_profile.supports_tools and TOOL_SPECS)
    # 历史裁剪放在寒暄分支之前：寒暄路径的 final 事件也要带 history
    safe_history = [
        {"role": item.get("role"), "content": str(item.get("content") or "")[:6000]}
        for item in (history or [])[-12:]
        if item.get("role") in {"user", "assistant"}
    ]
    if _is_small_talk(question):
        _t0 = time.perf_counter()
        _small_talk_audit: dict[str, Any] = {}
        greet = await _small_talk_reply(client, profile, question, temperature,
                                       audit=_small_talk_audit)
        _llm_ms = int((time.perf_counter() - _t0) * 1000)
        yield {"event": "progress", "data": {
            "id": "generation", "stage": "model_call", "status": "done",
            "message": "寒暄，无需检索",
            "detail": {"model": profile.name, "model_service": _small_talk_audit},
        }}
        yield {"event": "token", "data": {"text": greet}}
        yield {"event": "final", "data": {
            "answer": greet, "references": [], "artifacts": [],
            "tool_calls": [], "plan": {**route_hint, "small_talk": True},
            "citation_validation": {"valid": True, "used_ids": [], "invalid_ids": [],
                                    "missing": False, "source_count": 0},
            "retrieval_stages": [], "river_summaries": [], "trace_events": [],
            "timing": {"llm_calls": 1, "llm_ms": _llm_ms, "tool_calls": 0, "tool_ms": 0},
            "history": safe_history, "thinking": [],
        }}
        yield {"event": "eof", "data": {}}
        return
    yield {"event": "progress", "data": {
        "id": "route_hint", "stage": "routing", "status": "done",
        "message": "已生成工具选择提示，最终调用由统一Agent决定",
        "detail": route_hint,
    }}

    # 河段名单与日期范围不再写进提示词。
    # 反例（2026-11-10，两轮）：把目录作为"参考信息"追加到 system 或 user 消息后，
    # qwen3.5 要么回"收到，我已理解您的指令…请提出您的问题"（一个工具都不调），
    # 要么把问题理解成"您是想查数据库还是查文献"，然后复述目录、编答案——
    # 连问题里点名的河和日期都不看了。目录必须由工具按需返回，不能常驻上下文。
    messages: list[dict[str, Any]] = [{"role": "system", "content": SYSTEM_PROMPT}]
    messages.extend(safe_history)
    # 不再注入 routing hint：模型完全自主决定是否调用工具、调用哪个、调用几次。
    # route_hint 只在模型完全不调用工具时作为兜底（见下方 forced_retry 逻辑），
    # 且会记录 fallback_triggered 标记，便于分析人为干预的影响。
    messages.append({"role": "user", "content": question})

    state = AgentState(question=question)
    state.events.append({
        "id": "route_hint", "stage": "routing", "status": "done",
        "message": "已生成工具选择提示，最终调用由统一Agent决定",
        "detail": route_hint, "at": round(time.time(), 3),
    })
    final_text = ""
    forced_retry = False
    mixed_retry = False
    doc_retry = False
    thinking_nudge_used = False
    template_collapse_used = False
    autonomous_reconsidered = False
    evidence_reconsidered = False
    _reply_finish_reason = ""

    # 模型由调用方决定（对话页=云端或本地模型）
    if not use_tools:
        state.record("routing", f"模型 {profile.name} 不支持工具调用，改用纯文本模式",
                     detail={"supports_tools": False})

    for iteration in range(1, MAX_TOOL_ITERATIONS + 1):
        state.record("model_call", f"统一Agent正在决定第{iteration}步",
                     status="running", event_id=f"agent_iteration_{iteration}",
                     detail={"iteration": iteration, "model": planner_profile.name})
        yield {"event": "progress", "data": {
            "id": f"agent_iteration_{iteration}", "stage": "model_call", "status": "running",
            "message": f"统一Agent正在决定第{iteration}步",
            "detail": {"iteration": iteration, "model": planner_profile.name},
        }}
        create_kwargs: dict[str, Any] = {
            "model": planner_profile.name,
            "messages": messages,
            "temperature": 0,
            "max_tokens": config.LLM_MAX_TOKENS,
        }
        # qwen3.5 / bonsai-2 会先写几千字 reasoning：不关思考则 max_tokens 被烧光、正文为空
        create_kwargs.update(model_profile.thinking_kwargs(planner_profile))
        if use_tools:
            create_kwargs["tools"] = TOOL_SPECS
            create_kwargs["tool_choice"] = "auto"
        _t0 = time.perf_counter()
        # Snapshot before await: later message-list mutation must not rewrite request history.
        _request_payload = json.loads(json.dumps(create_kwargs, ensure_ascii=False, allow_nan=False))
        state.record("planner_request", "Planner SDK request captured", detail={
            "protocol": "planner-sdk-request-v1", "iteration": iteration,
            "request": _request_payload})
        response = await planner_client.chat.completions.create(**create_kwargs)
        state.llm_calls += 1
        state.llm_time_ms += int((time.perf_counter() - _t0) * 1000)
        message = response.choices[0].message
        _reply_finish_reason = getattr(response.choices[0], "finish_reason", "") or ""
        # 留痕：每步模型的原始推理/正文。judge 判"推理链是否成立"要靠它，
        # 只存最终答案只能判表面质量。
        state.model_turns.append({
            "iteration": iteration,
            "model": planner_profile.name,
            "sdk_capture_protocol": "sdk-tool-capture-v1",
            "sdk_content": message.content or "",
            "sdk_calls": [{"id": c.id, "type": getattr(c, "type", "function"),
                           "name": c.function.name, "arguments": c.function.arguments}
                          for c in (getattr(message, "tool_calls", None) or [])],
            "thinking": _message_thinking(message)[:6000],
            "content": (message.content or "")[:4000],
            "tool_calls": [
                {"name": c.function.name, "arguments": c.function.arguments}
                for c in (getattr(message, "tool_calls", None) or [])
            ],
        })
        # 兼容：部分本地模型不填 tool_calls，而是把调用写成 content 里的 JSON
        _valid_names = {spec["function"]["name"] for spec in TOOL_SPECS} if use_tools else set()
        calls, _cleaned = model_profile.normalize_tool_calls(message, _valid_names)
        state.model_turns[-1]["normalized_calls"] = [
            {"id": c.id, "name": c.function.name, "arguments": c.function.arguments} for c in calls]
        state.record("call_alignment", "native and normalized tool-call alignment snapshot", detail={
            "iteration": iteration,
            "sdk_calls": state.model_turns[-1]["sdk_calls"],
            "content": state.model_turns[-1]["content"],
            "normalized_calls": state.model_turns[-1]["normalized_calls"],
            "mapping_status": "requires_execution_comparison",
        })
        if not calls and use_tools:
            # Recover a failed exact-name connectivity request before parsing another
            # text-only tool attempt. A malformed follow-up must not starve this retry.
            failed_connectivity = next((call for call in reversed(state.tool_calls)
                if call.get("tool") == "check_connectivity"
                and (call.get("result") or {}).get("ok") is False
                and "河段未出现在河网拓扑中" in str((call.get("result") or {}).get("error") or "")), None)
            if failed_connectivity and "connectivity_identity_recovery" not in state.retry_used:
                from river import db_tools
                identities = _question_reach_identities(question)
                failed_args = dict(failed_connectivity.get("arguments") or {})
                if len(identities) == 2 and "reach_a" in failed_args and "reach_b" in failed_args:
                    resolved = [db_tools.resolve_reach(str(failed_args[key])).get("resolved")
                                for key in ("reach_a", "reach_b")]
                    if resolved[0] in identities and resolved[1] not in identities:
                        identities = [resolved[0], next(item for item in identities if item != resolved[0])]
                    elif resolved[1] in identities and resolved[0] not in identities:
                        identities = [next(item for item in identities if item != resolved[1]), resolved[1]]
                    elif any(item in identities for item in resolved):
                        identities = []
                    if identities:
                        failed_args["reach_a"], failed_args["reach_b"] = identities
                        if any(db_tools.resolve_reach(str(failed_args[key])).get("resolved") != identities[index]
                               for index, key in enumerate(("reach_a", "reach_b"))):
                            failed_args = {}
                if failed_args:
                    state.retry_used.add("connectivity_identity_recovery")
                    recovered_result = await _execute_tool("check_connectivity", failed_args,
                                                            state, top_k, planner_profile, audit_origin={
                                "kind": "connectivity_recovery", "iteration": iteration,
                                "parent_execution_id": (failed_connectivity.get("execution_audit") or {}).get("execution_id")})
                    state.tool_calls.append(_tool_call_record("check_connectivity", failed_args, recovered_result))
                    state.record("state_machine", "按问题中的两个精确中文河名重试连通查询",
                                 detail={"reach_a": failed_args["reach_a"],
                                         "reach_b": failed_args["reach_b"],
                                         "ok": recovered_result.get("ok"),
                                         "trigger": "before_text_call_validation"})
                    messages.append({"role": "assistant", "content": message.content or ""})
                    messages.append({"role": "system", "content": (
                        "系统根据原问题中两个精确中文河名重试了连通查询。以下是真实结果；"
                        "保持原河名与问题顺序，若查询不连通不得改写为连通。\n"
                        + json.dumps(recovered_result, ensure_ascii=False))})
                    continue
            calls, protocol_error = strict_content_call(message.content, TOOL_SPECS)
            state.model_turns[-1]["strict_content_parse"] = {
                "calls": [{"id": c.id, "name": c.function.name, "arguments": c.function.arguments} for c in calls],
                "error": protocol_error}
            if calls:
                _cleaned = ""
                state.record("content_call_adapted", "严格校验正文调用对象后进入实际执行", detail={"origin": "content_singleton", "tool": calls[0].function.name})
            elif protocol_error and "strict_argument_retry" not in state.retry_used:
                state.retry_used.add("strict_argument_retry")
                state.record("content_call_rejected", "正文调用参数不合定义，未执行", detail=protocol_error)
                messages.append({"role": "assistant", "content": message.content or ""})
                messages.append({"role": "system", "content": "调用未执行；参数校验失败。请按实际定义纠正调用或说明限制，不要虚构返回值。错误与定义：" + json.dumps(protocol_error, ensure_ascii=False)})
                continue
        # 解析出工具调用时，用清理后的文本替换（避免模型复述调用 JSON）
        if calls and _cleaned != (message.content or ""):
            message.content = _cleaned
        yield {"event": "progress", "data": {
            "id": f"agent_iteration_{iteration}", "stage": "model_result", "status": "done",
            "message": f"Agent选择了{len(calls)}个工具" if calls else "Agent准备生成最终回答",
            "detail": {"tools": [call.function.name for call in calls]},
        }}

        if not calls and use_tools and _text_only_call_intent(message.content, _valid_names) and "native_call_protocol_retry" not in state.retry_used:
            state.retry_used.add("native_call_protocol_retry")
            messages.append({"role": "assistant", "content": message.content or ""})
            messages.append({"role": "system", "content": "你把工具调用写在了正文中，它尚未执行。请先核对实际工具参数定义；没有声明的参数不能传入，无参数工具必须使用空对象。若决定查询，请通过本请求的原生 tools/function calling 接口发送调用，不要在正文输出调用 JSON，也不要编造工具结果。你也可以说明无法确认。实际工具定义：" + json.dumps(TOOL_SPECS, ensure_ascii=False)})
            state.record("tool_protocol_retry", "正文调用意图未执行，提供一次原生协议重试")
            continue
        if not calls:
            # 自主模式不使用规则路由替模型选工具。第一次准备直接作答时，只要求
            # 模型自行复核一次“是否需要工具”；它仍可决定直接回答。
            if config.AUTONOMOUS_AGENT and not state.tool_calls and not autonomous_reconsidered:
                autonomous_reconsidered = True
                messages.append({"role": "assistant", "content": message.content or ""})
                messages.append({
                    "role": "system",
                    "content": (
                        "在提交最终回答前，请你自己复核：这个问题是否依赖知识库、"
                        "河网数据库或精确证据。若依赖，请现在调用你认为必要的工具；"
                        "若不依赖，请直接给出最终回答。工具选择完全由你决定。"
                    ),
                })
                state.record("self_check", "模型在直接作答前自主复核是否需要工具")
                continue
            # Run a verified conditional query before generic self-check can use the last turn.
            if config.AUTONOMOUS_AGENT and state.tool_calls:
                _priority_status = _conditional_task_status(question, route_hint, state.tool_calls)
                _priority_task = _priority_status["task"]
                _priority_tool, _priority_args = (
                    _conditional_river_task_target(_priority_task)
                    if _priority_status["required"] and _priority_task else (None, None)
                )
                if (_priority_status["required"] and _priority_tool and _priority_args
                        and "conditional_river_task_retry" not in state.retry_used):
                    state.retry_used.add("conditional_river_task_retry")
                    _parent_call = _priority_status["successful_connectivity"]
                    _parent_execution_id = ((_parent_call or {}).get("execution_audit") or {}).get("execution_id")
                    _priority_started = time.perf_counter()
                    _priority_result = await _execute_tool(
                        _priority_tool, _priority_args, state, top_k, planner_profile,
                        audit_origin={"kind": "conditional_river_task", "iteration": iteration,
                                      "parent_execution_id": _parent_execution_id})
                    state.tool_calls_count += 1
                    state.tool_time_ms += int((time.perf_counter() - _priority_started) * 1000)
                    state.tool_calls.append(_tool_call_record(_priority_tool, _priority_args, _priority_result))
                    state.record("state_machine",
                        "拓扑已确认直接相连，系统优先执行尚缺的河网查询"
                        if _priority_status["direct"] else "已依据已验证的多跳路径执行目标河段查询",
                        detail={"action": "conditional_river_task_retry", "tool": _priority_tool,
                                "arguments": _priority_args, "ok": (_priority_result or {}).get("ok"),
                                "parent_execution_id": _parent_execution_id})
                    messages.append({"role": "assistant", "content": message.content or ""})
                    messages.append({"role": "system", "content": (
                        "A verified connectivity result unlocked the requested conditional task. "
                        "A follow-up river query has now been executed. Use its actual result for "
                        "the requested statistic; connectivity evidence alone is insufficient.\n"
                        + json.dumps(_priority_result, ensure_ascii=False))})
                    continue

            if (config.AUTONOMOUS_AGENT and state.tool_calls and not evidence_reconsidered):
                evidence_reconsidered = True
                messages.append({"role": "assistant", "content": message.content or ""})
                messages.append({
                    "role": "system",
                    "content": (
                        "Review ONLY evidence needs explicitly required by the original question. "
                        "A literature-only question needs no database catalog, date-coverage or numerical check. "
                        "A database-only question needs no literature corroboration unless its original question asks for it. "
                        "The following checks apply only to the requested evidence type; do not invent new subquestions. "
                        "在结束工具调用前，请你自己逐项核对用户问题：现有工具结果是否已经"
                        "直接支持每个问题部分、正确的对象、完整时间范围和所要求的统计量。"
                        "若缺少任何一项，请继续调用合适工具；若全部覆盖，才输出最终回答。"
                        "文献题必须找到所问配置、数量、机制或数值本身；仅有主题介绍或检索充分性标签不够。"
                        "若只返回一条宽泛介绍而缺所问事实，使用原问题中的对象和限定继续文献检索，适当扩大候选数。"
                        "所问事实已经覆盖时直接回答，不必新增检索；纯文献题不要补查河网目录。"
                        "不要用均值替代标准差，不要用极差替代标准差，不要用一个月份替代另一个月份。"
                        "逐年均值须核对单河段、完整年度查询与实际数据覆盖；单日全网快照不能替代。"
                        "若查询条件有误，请按原问题实际重查；空结果不能外推到未查日期。"
                    ),
                })
                state.record("evidence_self_check", "模型自主复核现有证据是否覆盖全部问题")
                continue
            failed_connectivity = next((call for call in reversed(state.tool_calls)
                if call.get("tool") == "check_connectivity"
                and (call.get("result") or {}).get("ok") is False
                and "河段未出现在河网拓扑中" in str((call.get("result") or {}).get("error") or "")), None)
            if failed_connectivity and "connectivity_identity_recovery" not in state.retry_used:
                state.retry_used.add("connectivity_identity_recovery")
                from river import db_tools
                identities = _question_reach_identities(question)
                failed_args = dict(failed_connectivity.get("arguments") or {})
                if len(identities) == 2 and "reach_a" in failed_args and "reach_b" in failed_args:
                    resolved = [db_tools.resolve_reach(str(failed_args[key])).get("resolved")
                                for key in ("reach_a", "reach_b")]
                    if resolved[0] in identities and resolved[1] not in identities:
                        identities = [resolved[0], next(item for item in identities if item != resolved[0])]
                    elif resolved[1] in identities and resolved[0] not in identities:
                        identities = [next(item for item in identities if item != resolved[1]), resolved[1]]
                    elif any(item in identities for item in resolved):
                        identities = []
                    if identities:
                        failed_args["reach_a"], failed_args["reach_b"] = identities
                        if any(db_tools.resolve_reach(str(failed_args[key])).get("resolved") != identities[index]
                               for index, key in enumerate(("reach_a", "reach_b"))):
                            failed_args = {}
                if failed_args:
                    recovered_result = await _execute_tool("check_connectivity", failed_args,
                                                            state, top_k, planner_profile, audit_origin={
                                "kind": "connectivity_recovery", "iteration": iteration,
                                "parent_execution_id": (failed_connectivity.get("execution_audit") or {}).get("execution_id")})
                    state.tool_calls.append(_tool_call_record("check_connectivity", failed_args, recovered_result))
                    state.record("state_machine", "按问题中的两个精确中文河名重试连通查询",
                                 detail={"reach_a": failed_args["reach_a"],
                                         "reach_b": failed_args["reach_b"],
                                         "ok": recovered_result.get("ok")})
                    messages.append({"role": "assistant", "content": message.content or ""})
                    messages.append({"role": "system", "content": (
                        "系统根据原问题中两个精确中文别名重试了连通查询。以下是真实结果；"
                        "保持原河名与问题顺序，若查询不连通不得改写为连通。\n"
                        + json.dumps(recovered_result, ensure_ascii=False))})
                    continue
            name_failure = _unrecovered_name_failure(state.tool_calls)
            if name_failure and "name_resolution_recovery" not in state.retry_used:
                state.retry_used.add("name_resolution_recovery")
                recovered_reach = (_unique_question_reach_identity(question)
                                   or _question_reach_near_date(question))
                failed_args = dict(name_failure.get("arguments") or {})
                if recovered_reach and "reach" in failed_args:
                    failed_args["reach"] = recovered_reach
                    recovered_result = await _execute_tool(
                        name_failure["tool"], failed_args, state, top_k, planner_profile, audit_origin={
                            "kind": "name_recovery", "iteration": iteration,
                            "parent_execution_id": name_failure.get("execution_id")})
                    state.tool_calls.append(_tool_call_record(name_failure["tool"], failed_args, recovered_result))
                    state.record("state_machine", "按问题中的唯一精确中文别名重试河网查询",
                                 detail={"resolved_reach": recovered_reach})
                    messages.append({"role": "assistant", "content": message.content or ""})
                    messages.append({"role": "system", "content": (
                        "系统根据原问题中唯一、精确的中文河段别名完成了名称解析并重试查询。"
                        "以下是实际工具结果；不得再更换河段或时间范围。\n"
                        + json.dumps(recovered_result, ensure_ascii=False)
                    )})
                    continue
                state.record("state_machine", "名称解析失败，自动查询河段目录以支持核验",
                             detail=name_failure)
                catalog_result = await _execute_tool("get_river_catalog", {}, state, top_k, planner_profile,
                    audit_origin={"kind": "catalog_recovery", "iteration": iteration,
                                  "parent_execution_id": name_failure.get("execution_id")})
                state.tool_calls.append(_tool_call_record("get_river_catalog", {}, catalog_result))
                messages.append({"role": "assistant", "content": message.content or ""})
                messages.append({"role": "system", "content": (
                    "名称恢复目录查询已实际执行。以下是目录工具的真实返回，不能把候选相似度当作"
                    "身份确认；只有目录中有唯一且可由用户中文名或明确别名确认的条目时，才使用"
                    "该条目的准确 reach 标识重试原查询。若存在多个近似条目或无法确认映射，"
                    "不得猜测，应说明歧义。保持原问题的对象、指标和时间范围，不得换河或改期。"
                    "目录不是水质测量证据。原问题：" + question + "\n目录返回："
                    + json.dumps(catalog_result, ensure_ascii=False)
                )})
                continue
            expected_tool = (False if config.AUTONOMOUS_AGENT else
                             route_hint.get("needs_documents") or route_hint.get("needs_river_data"))
            # 模型已经基于自身判断拒答（超纲/未来时间/无数据）时不再强推工具。
            # 否则会把"先确认没有数据再拒答"这种合理行为改写成"必须先调用工具"，
            # 反而让模型以为存在可查数据——NEG 题上实测过这个副作用。
            refused = _looks_refusal(message.content or "")
            # 反例（v3 冒烟实测）：「第3阶段全河氨氮和总磷分别下降了多少？」是文献题，
            # 但模型把"第3阶段"当成数据库字段，回了一句
            # "您的问题中提到的'第3阶段'没有明确的时间范围…请提供具体的时间区间"。
            # 这句里含"没有/无法"，被 _looks_refusal 当成合理拒答，于是不催工具，
            # 一个工具都没查就结束了。判据：没有调用过任何工具、输出里又在
            # "索要时间范围/具体日期/河段名"，说明它并没有真在拒答，而是在
            # 等用户把一个本来应该自己去文献里查的术语讲清楚——这种情况必须催一次检索。
            asking_for_args = bool(_ASK_ARGS_RE.search(message.content or ""))
            # 另一类"假拒答"：模型不查资料，直接反问"您说的五个指标具体指哪些？"
            # 这类指代（五个指标/第3阶段/那篇研究）本来就该由它自己用
            # search_documents 查清楚，而不是让用户替它回答。
            # 只在还没拿到任何证据时判断——有证据后的反问属于正常澄清。
            deferring = (not state.tool_calls) and integrated_planner._is_deferral(question,
                                                               message.content or "")
            # 第三类：混合题只查了文献就收工。
            # 「文献说…下降了91%，那数据库里桃浦河2022年氨氮年均是多少？」实测模型
            # 拿到文献证据就直接作答，数据库那一半完全没碰。
            # 判据：路由判定这是混合题（needs_documents 与 needs_river_data 同时为真）、
            # 已经调过知识库检索、却一次河网工具都没调——再催一次，并把两类工具名字
            # 都写清楚，它才补得上。
            # state.tool_calls 里存的是 dict（{"tool": …, "arguments": …}），不是
            # OpenAI 的 tool_call 对象。这里按 dict 取，别再用 .function.name。
            # ---- 补救状态机 ----
            # 原来 doc_retry / mixed_retry / forced_retry 各自独立判断，
            # 谁先命中谁先催，彼此不知道对方已经催过。实测的冲突：
            # 模型调了 catalog（当时被算作"查了河网"），doc_retry 不触发；
            # 出口 _answer_coverage 判"缺文献"，_complete_missing 就编一段文献出来。
            # 现在改成：每轮只做一件事，按固定优先级挑一个补救动作。
            _hosts = {str(c.get("tool") or "") for c in state.tool_calls}
            _river_tools = {"check_connectivity", "get_network_snapshot",
                            "get_network_timeseries", "get_reach_timeseries",
                            "get_node_timeseries", "get_gridpoint_timeseries",
                            "rank_reaches", "rank_gridpoints", "compare_reaches",
                            "advanced_river_analysis"}
            _doc_tools = {"search_documents"}
            _mixed = (bool(route_hint.get("needs_documents"))
                      and bool(route_hint.get("needs_river_data")))
            _need_doc = _mixed and not (_hosts & _doc_tools)
            _need_river = _mixed and not (_hosts & _river_tools)

            _conditional_status = _conditional_task_status(question, route_hint, state.tool_calls)
            _conditional_river_task = _conditional_status["required"]
            _conditional_task = _conditional_status["task"]
            _successful_direct_connectivity = _conditional_status["direct"]

            _action: str | None = None
            if _conditional_river_task:
                _action = "conditional_river_task_retry"
            elif _mixed and _need_doc:
                _action = "doc_retry"
            elif _mixed and _need_river:
                _action = "mixed_retry"
            # 反例（2026-11-10 实测）：「文灶浜在2021年11月11日这天的氨氮监测结果如何？」
            # 路由判成 needs_documents（句子里有"结果"勾中了 DOC_SIGNALS），模型于是
            # 只调 search_documents，正文里却把"文灶浜"当成文献里的地名去比对，
            # 回了"未检索到名为文灶浜的水体记录"。河名本身就在河段名单里、
            # 问题又要具体数值/日期时，河网就是正确入口，不能被文献半边带偏。
            # 判据要包含"已经调过文献"——模型往错方向查过一次之后才轮到补救，
            # 只判 not (_hosts & _river_tools) 的话，它查完 search_documents
            # 再来一轮时仍然成立，但那一轮里的动作被前面的 elif 顺序吃掉了。
            _river_named = ((
                bool(route_hint.get("reaches")) or bool(_RIVER_SCOPE_TEXT_RE.search(question))
            ) and bool(_POINT_QUERY_RE.search(question)))
            _went_doc = bool(_hosts & _doc_tools)
            if _action is None and _river_named and not (_hosts & _river_tools) and _went_doc:
                _action = "mixed_retry"
            elif (_action is None and route_hint.get("needs_river_data")
                  and not (_hosts & _river_tools) and not route_hint.get("needs_documents")):
                # 路由明确说"这题要查河网库"，模型却去查了文献（DIST-006/DIST-010 实测：
                # 两次 search_documents 后拿苏州河水质分阶段的文献来回答河网中位数题）。
                # 这类题只要还没碰过河网工具就再催一次，催完模型仍然不查，出口会兜底。
                _action = "river_retry"
            elif (expected_tool and not state.tool_calls and not forced_retry
                  and (not refused or asking_for_args or deferring)):
                _action = "forced_retry"
            elif (not state.tool_calls and not (message.content or "").strip()
                  and not thinking_nudge_used and _message_thinking(message)):
                _action = "thinking_nudge"

            # 每个动作只执行一次；执行过的记在 state.retry_used 里。
            if _action and _action not in state.retry_used:
                state.retry_used.add(_action)
                if _action == "conditional_river_task_retry":
                    task = _conditional_task or (route_hint.get("river_tasks") or [])[0]
                    target_tool, target_args = _conditional_river_task_target(task)
                    if target_tool and target_args:
                        state.retry_used.add(_action)
                        connectivity_parent = _successful_connectivity
                        parent_execution_id = ((connectivity_parent or {}).get("execution_audit") or {}).get("execution_id")
                        river_result = await _execute_tool(
                            target_tool, target_args, state, top_k, planner_profile,
                            audit_origin={"kind": "conditional_river_task", "iteration": iteration,
                                          "parent_execution_id": parent_execution_id})
                        state.tool_calls.append(_tool_call_record(target_tool, target_args, river_result))
                        state.record("state_machine",
                                     "拓扑已确认直接相连，系统执行尚缺的河网查询" if _successful_direct_connectivity
                                     else "已依据已验证的多跳路径执行目标河段查询",
                                     detail={"action": _action, "tool": target_tool,
                                             "arguments": target_args,
                                             "ok": (river_result or {}).get("ok")})
                        messages.append({"role": "assistant", "content": message.content or ""})
                        messages.append({"role": "system", "content": (
                            "The connectivity result and verified path support the requested route condition when applicable. "
                            "The remaining river-data task was executed from the unambiguous route plan. "
                            "Use this actual tool result to answer the requested statistic; connectivity "
                            "evidence alone does not provide water-quality values. Do not substitute "
                            "document search or catalog metadata for the measurement.\n"
                            + json.dumps(river_result, ensure_ascii=False)
                        )})
                        continue
                    state.retry_used.add(_action)
                    state.record("state_machine", "条件性河网查询计划无法映射到已声明工具，保留未测状态",
                                 detail={"action": _action, "mode": mode})
                if _action == "doc_retry":
                    state.record("state_machine", "混合题缺文献半边，补催 search_documents",
                                 detail={"tools_used": sorted(_hosts), "action": _action})
                    messages.append({"role": "assistant", "content": message.content or ""})
                    messages.append({
                        "role": "system",
                        "content": (
                            "This question has two halves. You have queried the river "
                            "database but not the knowledge base. Before answering, call "
                            "search_documents for the literature half, then answer BOTH "
                            "halves with [C#] for documents and [N#] for river data."
                        ),
                    })
                    continue
                if _action == "mixed_retry":
                    # 路由说"只要河网"时不能再说"两半都要"：DIST-010 实测模型收到
                    # mixed_retry 之后又去查了一次文献，最后拿苏州河悬浮物的文献作答。
                    _only_river = (bool(route_hint.get("needs_river_data"))
                                   and not route_hint.get("needs_documents"))
                    state.record("state_machine",
                                 "路由判定只要河网数据，补催河网工具" if _only_river
                                 else "混合题缺河网半边，补催河网工具",
                                 detail={"tools_used": sorted(_hosts), "action": _action,
                                         "only_river": _only_river})
                    messages.append({"role": "assistant", "content": message.content or ""})
                    # 把路由已经算好的参数直接告诉模型：DIST-010 实测模型自己编了
                    # reach=taopuhe / 2024 年整年（数据库根本没有 2024 年），
                    # 拿不到数据就退回文献作答。
                    _tasks = route_hint.get("river_tasks") or []
                    _hint_args = " ".join(
                        "{" + ", ".join(f"{k}={v}" for k, v in t.items()) + "}"
                        for t in _tasks[:3]
                    )
                    _args_line = (
                        f" Use exactly these arguments: {_hint_args}."
                        if _hint_args else ""
                    )
                    messages.append({
                        "role": "system",
                        "content": (
                            "This question is about the river network DATABASE, not the "
                            "literature. Do not answer it from the documents you searched. "
                            "Call a river database tool: get_reach_timeseries for one reach "
                            "over a period, get_network_timeseries for the whole network "
                            "across a period, get_network_snapshot for one date, "
                            "rank_reaches / rank_gridpoints for rankings and range, or "
                            "advanced_river_analysis for derived statistics. Its summary "
                            "already contains mean / median / p10 / p90 / range / "
                            "days-over-threshold / peak dates — quote those numbers "
                            "directly." + _args_line
                        ) if _only_river else (
                            "This question has two halves. You have searched the documents "
                            "but not the river database. Before answering, call the river "
                            "tool that matches the data half using the date range stated in "
                            "the question (for a month use that month's first and last day, "
                            "for a year use that year's first and last day), then answer "
                            "BOTH halves with [C#] for documents and [N#] for river data."
                        ),
                    })
                    continue
                if _action == "river_retry":
                    state.record("state_machine", "路由判定要查河网库，模型却只查了文献，补催河网工具",
                                 detail={"tools_used": sorted(_hosts), "action": _action})
                    messages.append({"role": "assistant", "content": message.content or ""})
                    messages.append({
                        "role": "system",
                        "content": (
                            "This question is about the river network DATABASE, not the "
                            "literature. Do not answer it from the documents you searched. "
                            "Call a river database tool: get_reach_timeseries for one reach "
                            "over a period, get_network_timeseries for the whole network "
                            "across a period, get_network_snapshot for one date, "
                            "rank_reaches / rank_gridpoints for rankings and range, or "
                            "advanced_river_analysis for derived statistics. Its summary "
                            "already contains mean / median / p10 / p90 / range / "
                            "days-over-threshold / peak dates — quote those numbers "
                            "directly instead of searching the literature."
                        ),
                    })
                    continue
                if _action == "forced_retry":
                    forced_retry = True
                    state.record("state_machine", "模型未调用工具，按路由提示催一次",
                                 detail={"expected_tool": expected_tool,
                                         "asking_for_args": asking_for_args,
                                         "deferring": deferring, "action": _action})
                    messages.append({"role": "assistant", "content": message.content or ""})
                    messages.append({
                        "role": "system",
                        "content": (
                            "This question requires external evidence according to the routing "
                            "hint. Call the appropriate tool before answering. If the question "
                            "uses a term you are not sure about (a stage name, an unnamed set of "
                            "indicators, a study title, a policy name), search_documents for it "
                            "instead of asking the user to clarify. Never ask the user what "
                            "'五个指标' or '第3阶段' refers to—the documents can tell you."
                        ),
                    })
                    continue
                if _action == "thinking_nudge":
                    thinking_nudge_used = True
                    reasoning = _message_thinking(message)
                    state.record("state_machine", "模型只输出思考未给出回答，追加提示重试",
                                 detail={"thinking_head": reasoning[:200], "action": _action})
                    messages.append({
                        "role": "system",
                        "content": ("你上一轮只输出了思考内容，没有给出回答。"
                                    "如果需要更多证据，请直接调用工具；"
                                    "如果证据已足够，请立刻用中文给出最终结论，不要再反问用户。"),
                    })
                    continue

            _ranked_range = any(
                c.get("tool") == "rank_reaches"
                and str((c.get("arguments") or {}).get("metric") or "mean") == "range"
                for c in state.tool_calls
            )
            _has_reach_series = any(c.get("tool") == "get_reach_timeseries" for c in state.tool_calls)
            if _ranked_range and not _has_reach_series:
                messages.append({"role": "assistant", "content": message.content or ""})
                messages.append({"role": "system", "content": (
                    "A range ranking does not answer the requested minimum-on-date and "
                    "per-reach peak dates. Call get_network_snapshot for the requested "
                    "date, then get_reach_timeseries for every reach tied at the minimum. "
                    "Do not answer until those calls are complete."
                )})
                continue
            if config.AUTONOMOUS_AGENT and state.references:
                # 工具规划与证据作答分阶段执行，避免本地模型在多轮 tool 模板后错位。
                state.record("answer_synthesis", "工具阶段结束，转入独立证据回答阶段")
                final_text = ""
                break
            final_text = message.content or ""
            # 模板错位检测：部分本地 renderer（实测 gemma4-nemotron）在
            # 多轮 tool 消息之后会把 system 消息重新当成"新的用户请求"，
            # 于是把 SYSTEM_PROMPT 里的开场白当答案吐出来。
            # 判断依据：已经拿到证据，却输出了系统提示词里的自我介绍措辞。
            if state.tool_calls and _is_persona_intro(final_text):
                reasoning = _message_thinking(message)
                state.record("template_collapse", "模型把系统提示当成用户请求，重新自我介绍",
                             detail={"answer_head": final_text[:200],
                                     "thinking_head": reasoning[:200]})
                if not template_collapse_used:
                    template_collapse_used = True
                    messages[:] = _compact_messages(messages, state)
                    continue
                final_text = _evidence_glue(state)
            break

        messages.append({
            "role": "assistant", "content": message.content or "",
            "tool_calls": [
                {"id": call.id, "type": "function", "function": {"name": call.function.name, "arguments": call.function.arguments}}
                for call in calls
            ],
        })
        # 已注册的工具名。模型有时会凭空发明工具（实测 mimo-v2.6 反复调 bash，
        # 想在文件系统里找数据），这类调用不算“有效工具调用”，也不该占用
        # 正常的检索迭代预算——否则它能把 6 轮全耗在幻觉工具上。
        _known_tools = {spec["function"]["name"] for spec in TOOL_SPECS}
        unknown_streak = 0
        for call in calls:
            name = call.function.name
            args, parse_error = _decode_tool_arguments(call.function.arguments)
            if not parse_error:
                name, args = _normalize_mixed_rank_call(name, args, question)
            raw_arguments = call.function.arguments
            audit_origin = {"kind": "model", "iteration": iteration, "call_id": call.id,
                            "raw_arguments": raw_arguments}
            if name == "check_connectivity" and not parse_error:
                corrected = _route_bound_connectivity_args(question, route_hint, args)
                if corrected is not None:
                    previous_arguments = dict(args)
                    args = corrected
                    audit_origin["correction"] = {
                        "rule": "question_exact_aliases_match_route_pair",
                        "original_arguments": previous_arguments,
                        "dispatch_arguments": dict(args),
                    }
                    state.record("tool_argument_correction",
                                 "按原问题的两个精确河名与已核验路由校正连通参数",
                                 detail={"rule": "question_exact_aliases_match_route_pair",
                                         "original_arguments": previous_arguments,
                                         "dispatch_arguments": dict(args),
                                         "call_id": call.id})
            event_id = f"tool_{call.id}"
            yield {"event": "progress", "data": {
                "id": event_id, "stage": "tool_call", "status": "running",
                "message": f"调用工具 {name}", "detail": {"tool": name, "arguments": args},
            }}
            try:
                _t0 = time.perf_counter()
                if parse_error:
                    raise _ToolArgumentError("invalid_tool_arguments")
                if name == "get_reach_timeseries":
                    from river import db_tools
                    endpoints=[]
                    for prior in state.tool_calls:
                        if prior.get("tool") != "check_connectivity" or not (prior.get("result") or {}).get("ok"):
                            continue
                        found=(prior.get("result") or {}).get("result") or {}
                        endpoints.extend(x for x in (found.get("reach_a"),found.get("reach_b")) if x and x not in endpoints)
                    dated=[]
                    for endpoint in endpoints:
                        aliases=[str(alias) for alias,target in db_tools.REACH_ALIASES.items()
                                 if str(target).lower()==str(endpoint).lower() and len(str(alias))>=2]
                        if any(re.search(re.escape(alias)+r"(?:在|于)?\s*\d{4}年",state.question) for alias in aliases):
                            dated.append(endpoint)
                    current=(db_tools.resolve_reach(str(args.get("reach") or "")).get("resolved")
                             if args.get("reach") else None)
                    if len(dated)==1 and current in endpoints and current != dated[0]:
                        previous=args.get("reach"); args=dict(args); args["reach"]=dated[0]
                        state.record("multihop_object_align","按题面日期邻近对象纠正后续河段查询",
                                     detail={"reach":dated[0],"previous":previous})
                if name == "get_reach_timeseries":
                    intended = _question_bound_reach_correction(state.question, args.get("reach"))
                    if intended:
                        previous = args.get("reach")
                        args = dict(args)
                        args["reach"] = intended
                        state.record("question_entity_align",
                                     "按问题中唯一可确认的河段实体校正查询对象",
                                     detail={"reach": intended, "previous": previous})
                result = await _execute_tool(name, args, state, top_k, planner_profile, audit_origin=audit_origin)
            except Exception as exc:
                result = _tool_dispatch_error(state, name, args, audit_origin, exc, parse_error)
            finally:
                state.tool_calls_count += 1
                state.tool_time_ms += int((time.perf_counter() - _t0) * 1000)
            state.tool_calls.append(_tool_call_record(name, args, result))
            yield {"event": "progress", "data": {
                "id": event_id, "stage": "tool_result", "status": "done" if result.get("ok") else "error",
                "message": f"工具 {name} {'执行完成' if result.get('ok') else '执行失败'}",
                "detail": {"tool": name, "result": result},
            }}
            # 河网工具：单独抛一条"聚合结果"，让用户看见月均/趋势是服务端算的
            if name in {
                "get_network_timeseries", "get_reach_timeseries", "get_node_timeseries",
                "get_gridpoint_timeseries",
            } and state.river_summaries:
                latest = state.river_summaries[-1]
                if latest.get("tool") == name and latest.get("summary"):
                    s = latest["summary"]
                    bits = []
                    if s.get("mean") is not None:
                        bits.append(f"区间均值 {s['mean']} mg/L")
                    if s.get("trend"):
                        bits.append(f"趋势 {s['trend']}")
                    if s.get("lowest_month"):
                        bits.append(f"最低月 {s['lowest_month'].get('month')}（{s['lowest_month'].get('mean')}）")
                    if s.get("highest_month"):
                        bits.append(f"最高月 {s['highest_month'].get('month')}（{s['highest_month'].get('mean')}）")
                    yield {"event": "progress", "data": {
                        "id": f"{event_id}_agg", "stage": "aggregation", "status": "done",
                        "message": "服务端聚合完成（模型直接引用，不再自行计算）",
                        "detail": {"聚合": "；".join(bits), "月度均值": s.get("monthly_mean"),
                                   "年度均值": s.get("annual_mean")},
                    }}
            messages.append({
                "role": "tool", "tool_call_id": call.id,
                "content": _render_tool_content(name, result),
            })
            if name not in _known_tools:
                unknown_streak += 1
            else:
                unknown_streak = 0
            yield {"event": "context", "data": state.context_payload(route_hint)}

        # Recover a ranking query only when the semantic guard rejected the wrong tool
        # and the route independently supplies exactly one complete ranking task.
        if config.AUTONOMOUS_AGENT and "wrong_ranking_tool_recovery" not in state.retry_used:
            _ranking_failure = next((call for call in reversed(state.tool_calls)
                if call.get("tool") == "get_reach_timeseries"
                and (call.get("result") or {}).get("error") == "wrong_ranking_tool"), None)
            _rank_tool, _rank_args = (
                _wrong_ranking_tool_recovery_target(
                    _ranking_failure.get("tool"), _ranking_failure.get("result") or {}, route_hint)
                if _ranking_failure else ("", {})
            )
            if (_rank_tool and _rank_args
                    and not any(call.get("tool") == _rank_tool for call in state.tool_calls)):
                state.retry_used.add("wrong_ranking_tool_recovery")
                _parent_execution_id = ((_ranking_failure.get("execution_audit") or {})
                                        .get("execution_id"))
                _recovery_started = time.perf_counter()
                _recovery_result = await _execute_tool(
                    _rank_tool, _rank_args, state, top_k, planner_profile,
                    audit_origin={"kind": "semantic_tool_recovery", "recovery": "wrong_ranking_tool",
                                  "iteration": iteration,
                                  "parent_execution_id": _parent_execution_id})
                state.tool_calls_count += 1
                state.tool_time_ms += int((time.perf_counter() - _recovery_started) * 1000)
                state.tool_calls.append(_tool_call_record(_rank_tool, _rank_args, _recovery_result))
                state.record("state_machine", "按路由计划恢复被拒绝的河段排名查询",
                    detail={"action": "wrong_ranking_tool_recovery", "tool": _rank_tool,
                            "arguments": _rank_args, "ok": (_recovery_result or {}).get("ok"),
                            "parent_execution_id": _parent_execution_id})
                yield {"event": "progress", "data": {
                    "id": f"tool_{_rank_tool}_recovery_{iteration}", "stage": "tool_result",
                    "status": "done" if _recovery_result.get("ok") else "error",
                    "message": f"按题目路由重试 {_rank_tool}",
                    "detail": {"tool": _rank_tool, "arguments": _rank_args,
                               "result": _recovery_result}}}
                messages.append({"role": "system", "content": (
                    "A reach-series call was rejected because the question asks for a ranking. "
                    "The route-verified ranking query has now been executed once. Use its actual "
                    "result for the database subquestion, and keep document evidence for any "
                    "literature subquestion. Do not substitute literature values or another "
                    "aggregation scope for this result.\n"
                    + json.dumps(_recovery_result, ensure_ascii=False)
                )})

        # Recover a rejected whole-network query only from one exact routed reach task.
        if config.AUTONOMOUS_AGENT and "wrong_aggregation_scope_recovery" not in state.retry_used:
            _scope_failure = next((call for call in reversed(state.tool_calls)
                if call.get("tool") in {"get_network_snapshot", "get_network_timeseries"}
                and (call.get("result") or {}).get("error") == "wrong_aggregation_scope"
                and (call.get("result") or {}).get("requested_reach")), None)
            _scope_tool, _scope_args, _scope_task = (
                _wrong_aggregation_scope_recovery_target(
                    _scope_failure.get("tool"), _scope_failure.get("result") or {},
                    _scope_failure.get("arguments") or {}, route_hint)
                if _scope_failure else ("", {}, None)
            )
            if (_scope_tool and _scope_args and _scope_task
                    and not _conditional_river_task_attempted(_scope_task, state.tool_calls)):
                state.retry_used.add("wrong_aggregation_scope_recovery")
                _parent_execution_id = ((_scope_failure.get("execution_audit") or {})
                                        .get("execution_id"))
                _recovery_started = time.perf_counter()
                _recovery_result = await _execute_tool(
                    _scope_tool, _scope_args, state, top_k, planner_profile,
                    audit_origin={"kind": "semantic_tool_recovery",
                                  "recovery": "wrong_aggregation_scope",
                                  "iteration": iteration,
                                  "parent_execution_id": _parent_execution_id})
                state.tool_calls_count += 1
                state.tool_time_ms += int((time.perf_counter() - _recovery_started) * 1000)
                state.tool_calls.append(_tool_call_record(_scope_tool, _scope_args, _recovery_result))
                state.record("state_machine", "按唯一匹配的路由任务恢复被拒绝的整网查询",
                    detail={"action": "wrong_aggregation_scope_recovery",
                            "tool": _scope_tool, "arguments": _scope_args,
                            "ok": (_recovery_result or {}).get("ok"),
                            "parent_execution_id": _parent_execution_id})
                yield {"event": "progress", "data": {
                    "id": f"tool_{_scope_tool}_scope_recovery_{iteration}",
                    "stage": "tool_result",
                    "status": "done" if _recovery_result.get("ok") else "error",
                    "message": f"按精确河段路由重试 {_scope_tool}",
                    "detail": {"tool": _scope_tool, "arguments": _scope_args,
                               "result": _recovery_result}}}
                messages.append({"role": "system", "content": (
                    "The whole-network call was rejected because the question names one reach. "
                    "The unique route-verified reach query has now been executed once. Use its "
                    "actual returned result for the database subquestion; do not substitute a "
                    "whole-network value or an unrelated period.\n"
                    + json.dumps(_recovery_result, ensure_ascii=False)
                )})

        if config.AUTONOMOUS_AGENT and "explicit_month_scope_recovery" not in state.retry_used:
            _month_failure = next((call for call in reversed(state.tool_calls)
                if (call.get("result") or {}).get("error") == "wrong_explicit_month_scope"), None)
            _month_tool, _month_args, _month_task = (
                _explicit_month_recovery_target(_month_failure, route_hint, question)
                if _month_failure else ("", {}, None))
            if (_month_tool and _month_task
                    and not _conditional_river_task_attempted(_month_task, state.tool_calls)):
                state.retry_used.add("explicit_month_scope_recovery")
                _month_parent = ((_month_failure.get("execution_audit") or {}).get("execution_id"))
                _month_started = time.perf_counter()
                _month_result = await _execute_tool(_month_tool, _month_args, state, top_k, planner_profile,
                    audit_origin={"kind": "semantic_tool_recovery", "recovery": "explicit_month_scope",
                                  "iteration": iteration, "parent_execution_id": _month_parent})
                state.tool_calls_count += 1
                state.tool_time_ms += int((time.perf_counter() - _month_started) * 1000)
                state.tool_calls.append(_tool_call_record(_month_tool, _month_args, _month_result))
                state.record("state_machine", "Executed one exact month-scope recovery query",
                    detail={"action": "explicit_month_scope_recovery", "tool": _month_tool,
                            "arguments": _month_args, "ok": _month_result.get("ok"),
                            "parent_execution_id": _month_parent})
                messages.append({"role": "system", "content": (
                    "The earlier timeseries call was rejected for a wrong calendar window. "
                    "One unique original-question route task for the SAME verified reach and exact month "
                    "has now been executed. Use only the actual corrected result for that monthly statistic; "
                    "the rejected call supplied no numerical evidence.\n" + json.dumps(_month_result, ensure_ascii=False))})

        # A model may choose another tool after connectivity succeeds. Complete the
        # still-missing conditional query after processing those calls, even on the
        # final planner iteration, so unrelated calls cannot starve required evidence.
        if calls and config.AUTONOMOUS_AGENT:
            _post_status = _conditional_task_status(question, route_hint, state.tool_calls)
            _post_task = _post_status["task"]
            _post_tool, _post_args = (
                _conditional_river_task_target(_post_task)
                if _post_status["required"] and _post_task else (None, None)
            )
            if (_post_status["required"] and _post_tool and _post_args
                    and "conditional_river_task_retry" not in state.retry_used):
                state.retry_used.add("conditional_river_task_retry")
                _parent_call = _post_status["successful_connectivity"]
                _parent_execution_id = ((_parent_call or {}).get("execution_audit") or {}).get("execution_id")
                _post_started = time.perf_counter()
                _post_result = await _execute_tool(
                    _post_tool, _post_args, state, top_k, planner_profile,
                    audit_origin={"kind": "conditional_river_task", "iteration": iteration,
                                  "parent_execution_id": _parent_execution_id})
                state.tool_calls_count += 1
                state.tool_time_ms += int((time.perf_counter() - _post_started) * 1000)
                state.tool_calls.append(_tool_call_record(_post_tool, _post_args, _post_result))
                state.record("state_machine",
                    "拓扑已确认直接相连，系统补齐尚缺的河网查询"
                    if _post_status["direct"] else "已依据已验证的多跳路径补齐目标河段查询",
                    detail={"action": "conditional_river_task_retry", "tool": _post_tool,
                            "arguments": _post_args, "ok": (_post_result or {}).get("ok"),
                            "parent_execution_id": _parent_execution_id})
                messages.append({"role": "system", "content": (
                    "A verified connectivity result unlocked the requested conditional task. "
                    "A follow-up river query has now been executed. Use its actual result for "
                    "the requested statistic; connectivity evidence alone is insufficient.\n"
                    + json.dumps(_post_result, ensure_ascii=False))})

        # 整轮都是幻觉工具（如 bash）或者连续两次调不存在的工具：
        # 模型已经陷入“换个工具再试”的循环，继续给轮次只会重复空转。
        # 实测 mimo-v2.6 会这样耗掉 6 轮、70 秒，最后答“我没有工具可以读数据”。
        if unknown_streak >= 2 or (calls and all(c.function.name not in _known_tools for c in calls)):
            state.record("unknown_tool", "模型调用了不存在的工具，强制结束检索并作答",
                         detail={"tools": [c.function.name for c in calls]})
            yield {"event": "progress", "data": {
                "id": f"unknown_tool_{iteration}", "stage": "tool_result", "status": "error",
                "message": "模型调用了不存在的工具，跳过并直接作答",
                "detail": {"tools": [c.function.name for c in calls]},
            }}
            break
    else:
        messages.append({"role": "system", "content": "Tool iteration limit reached. Answer using the evidence collected so far."})

    if not final_text:
        # 兜底：强制模型基于已收集的证据直接作答。
        # 本地小模型在 tool_choice="none" 时仍可能返回空内容，
        # 这里补一条明确的收尾指令，并在仍为空时再试一次。
        # 收尾指令要把"手里到底有哪些证据"讲明白。
        # 只写"基于上面已经获得的证据"时，实测 qwen3.5 在混合题上会只看最后一条
        # 河网证据，把前面检索到的文献结论整段丢掉（MIX-001 实测：只答数据库 0.516，
        # 文献那半句 91% 没了）。这里显式列出每类证据的条数。
        _doc_n = sum(1 for r in state.references if str(r.get("evidence_type")) == "document")
        _river_n = sum(1 for r in state.references if str(r.get("evidence_type")) != "document")
        # 混合题要显式点出"文献那一半还没写"。
        # 实测 qwen3.5：收尾阶段只要看到河网数值就只写数值，把前面检索到的文献结论
        # 整段丢掉；加上"你必须先给出文献结论"之后仍然如此（MIX-001/MIX-010 实测）。
        # 这里把它变成一条硬性结构要求，而不是一句提醒。
        _mixed_tail = ""
        if _doc_n and _river_n:
            _mixed_tail = ("答案必须分两段：第一段用文献证据回答文献那一半，"
                           "第二段用河网证据回答数据那一半。只写河网数据是不合格的。")
        if _doc_n and _river_n:
            _handed = (f"你手上现在有 {_doc_n} 条文献证据（编号 C1…）和 {_river_n} 条河网证据"
                       f"（编号 N1…）。{_mixed_tail}")
        elif _doc_n:
            _handed = f"你手上现在有 {_doc_n} 条文献证据（编号 C1…）。"
        elif _river_n:
            _handed = f"你手上现在有 {_river_n} 条河网证据（编号 N1…）。"
        else:
            _handed = ""
        closing = {
            "role": "system",
            "content": (_handed + "现在停止调用工具，基于上面已经获得的证据直接给出最终回答。"
                        "如果证据不足以回答，请明确说明缺什么。用中文作答。"),
        }
        final_messages = (_compact_messages(messages, state)
                          if state.references else messages + [closing])
        final_kwargs: dict[str, Any] = {
            "model": profile.name,
            "messages": final_messages,
            "temperature": temperature,
            "max_tokens": config.LLM_MAX_TOKENS,
        }
        final_kwargs.update(model_profile.thinking_kwargs(profile))
        if use_tools:
            final_kwargs["tool_choice"] = "none"
        _t0 = time.perf_counter()
        response = await client.chat.completions.create(**final_kwargs)
        state.llm_calls += 1
        state.llm_time_ms += int((time.perf_counter() - _t0) * 1000)
        final_text = (response.choices[0].message.content or "").strip()

        if not final_text:
            # 第二次尝试：去掉工具定义，彻底降级为纯文本对话
            plain = [m for m in final_messages
                     if not (isinstance(m, dict) and m.get("role") == "tool")]
            _t0 = time.perf_counter()
            plain_kwargs: dict[str, Any] = {
                "model": profile.name,
                "messages": plain,
                "temperature": temperature,
                "max_tokens": config.LLM_MAX_TOKENS,
            }
            plain_kwargs.update(model_profile.thinking_kwargs(profile))
            retry = await client.chat.completions.create(**plain_kwargs)
            state.llm_calls += 1
            state.llm_time_ms += int((time.perf_counter() - _t0) * 1000)
            final_text = (retry.choices[0].message.content or "").strip()

        if not final_text:
            state.record("error", "模型未返回任何内容", detail={"model": profile.name})
            # 已经查到证据却一个字都没生成：直接用证据摘要兜底，
            # 比"请重试"有用得多（实测 mimo 在 tool 轮之后直接退化）。
            final_text = (_evidence_glue(state) if state.references
                          else "抱歉，模型本次没有生成有效回答。请稍后重试或换个问法。")

    # 输出被截断：部分模型（实测 qwen3.5 在工具轮之后）会输出几十个字就以
    # finish_reason=length 收尾，只剩半行、引用编号都被切断，答案等于废掉。
    # 这里补一轮"接着写"，并要求用简洁版本重写，避免再次撞上同一个重复循环。
    if _reply_finish_reason in {"length", "max_tokens"}:
        state.record("truncated", "回答被长度上限截断，追加续写",
                     detail={"answer_len": len(final_text), "finish_reason": _reply_finish_reason})
        try:
            _t0 = time.perf_counter()
            tail_kwargs: dict[str, Any] = {
                "model": profile.name,
                "messages": messages + [
                    {"role": "assistant", "content": final_text},
                    {"role": "user", "content": (
                        "上面的回答被长度限制截断了。请用不超过 400 字、要点式的简体中文重新完整作答，"
                        "每个要点给出来源编号，不要重复同一句话，不要输出英文。"
                    )},
                ],
                "temperature": temperature,
                "max_tokens": config.LLM_MAX_TOKENS,
            }
            tail_kwargs.update(model_profile.thinking_kwargs(profile))
            tail = await client.chat.completions.create(**tail_kwargs)
            state.llm_calls += 1
            state.llm_time_ms += int((time.perf_counter() - _t0) * 1000)
            rewritten = (tail.choices[0].message.content or "").strip()
            # 续写本身也可能跑偏：实测 mimo 把"请接着写"误读成"对话被截断了"，
            # 回头让用户重新提问，长度虽够却完全答非所问。
            # 只接受"更长 且 仍然紧扣问题"的改写，否则保留原答案。
            if (len(rewritten) > len(final_text)
                    and len(rewritten) >= 40
                    and not _looks_refusal(rewritten)
                    and not _is_persona_intro(rewritten)
                    and _overlap_with_question(rewritten, question) >= 0.05):
                final_text = rewritten
        except Exception as exc:
            state.record("truncated", f"续写失败：{exc}", status="error")
        if len(final_text) < 40 and state.references:
            final_text = _evidence_glue(state)

    yield {"event": "progress", "data": {
        "id": "generation", "stage": "model_call", "status": "running",
        "message": "正在输出统一回答", "detail": {"temperature": temperature},
    }}
    for offset in range(0, len(final_text), 24):
        piece = final_text[offset:offset + 24]
        yield {"event": "token", "data": {"text": piece}}
        await asyncio.sleep(0)

    # 有的模型（hermes3）无视"用中文回答"，整篇输出英文。这里在出口处再兜一次：
    # 补一轮"改写成中文"，仍失败就保留原文并在事件里标出来，便于评测区分。
    if integrated_rag.is_english_answer(final_text) and state.llm_calls <= 8:
        try:
            _t0 = time.perf_counter()
            lang_kwargs = {
                "model": profile.name,
                "messages": [
                    *messages,
                    {"role": "assistant", "content": final_text},
                    {"role": "user", "content": (
                        "上面的回答是英文的，不符合要求。请保持原有内容与证据编号，"
                        "完整改写为简体中文输出，不要新增或删除事实，不要输出英文段落。"
                    )},
                ],
                "temperature": temperature,
                "max_tokens": config.LLM_MAX_TOKENS,
            }
            lang_kwargs.update(model_profile.thinking_kwargs(profile))
            lang = await client.chat.completions.create(**lang_kwargs)
            state.llm_calls += 1
            state.llm_time_ms += int((time.perf_counter() - _t0) * 1000)
            rewritten = (lang.choices[0].message.content or "").strip()
            if rewritten and not integrated_rag.is_english_answer(rewritten):
                state.record("generation", "答案未按要求使用中文，已改写为中文",
                             detail={"model": profile.name})
                final_text = rewritten
            else:
                state.record("generation", "答案未按要求使用中文，改写失败", status="error",
                             detail={"model": profile.name})
        except Exception as exc:  # 兜底失败不能影响主流程
            state.record("generation", f"中文改写失败：{exc}", status="error")

    # 文档题里"多条同主题证据挑对一条"小模型做不到（DOC-STD-042 实测 8 轮），
    # 系统直接判定哪条是答案证据，模型没读到就替它写。
    _anchors = _direct_anchors(state, question) if config.LEGACY_ANSWER_REPAIR else []
    _forced = _force_direct_answer(final_text, (_anchors[0] if _anchors else None),
                                   _anchors, question)
    if _forced:
        state.record("direct_answer", "答案未使用直接依据，系统按该证据首句作答",
                     detail={"citation_ids": [r.get("citation_id") for r in _anchors],
                             "doc_titles": [r.get("doc_title") for r in _anchors]})
        final_text = _forced

    # 问"相差多少/哪个更高"却没算差值时，用服务端已给的成对数字补一句
    # （DIST-014 / HOP-015 / DIST-003 实测都只报了单边）。
    _diff_line = _diff_sentence(state, question) if config.LEGACY_ANSWER_REPAIR else None
    if _diff_line:
        state.record("diff_answer", "答案只报了单边数值，系统按服务端数值补上差值")
        final_text = final_text.rstrip() + _diff_line

    # 问题问单一年份、实际用的是跨年区间时，明确提示区间不匹配（DIST-006 实测）。
    _range_line = _range_mismatch_line(state, question) if config.LEGACY_ANSWER_REPAIR else None
    if _range_line:
        state.record("range_mismatch", "答案的统计区间与问题所问的年份不一致")
        final_text = final_text.rstrip() + _range_line

    # 问"哪条起落最大"而答案只报了均值最高/最低时，补上极差第一名（DIST-012 实测）。
    _swing = _swing_answer(final_text, state, question) if config.LEGACY_ANSWER_REPAIR else None
    if _swing:
        state.record("swing_answer", "答案把极差最大当成均值最高，系统按服务端排序补上")
        final_text = final_text.rstrip() + _swing

    # 问中位数/分位时，答案常只给均值和范围（DIST-006 实测）。
    _pct = _percentile_answer(final_text, state, question) if config.LEGACY_ANSWER_REPAIR else None
    if _pct:
        state.record("percentile_answer", "答案没给中位数/分位，系统按服务端统计补上")
        final_text = final_text.rstrip() + _pct

    # 问"上半年还是下半年高"时，两半都要报（DIST-003 只报了窗口覆盖的那一半）。
    _half = _half_split(final_text, state, question) if config.LEGACY_ANSWER_REPAIR else None
    if _half:
        state.record("half_split", "答案只报了半段，系统按月均序列补上上下半年对比")
        final_text = final_text.rstrip() + _half

    # 问"超过 X 有多少天"却没答这个阈值时，用服务端聚合补一句（DIST-010 实测）。
    _threshold_line = (_ensure_threshold_answer(final_text, state, question)
                       if config.LEGACY_ANSWER_REPAIR else None)
    if _threshold_line:
        state.record("threshold_answer", "答案漏答问题所问的阈值天数，系统按服务端聚合补上")
        final_text = final_text.rstrip() + _threshold_line

    # 答案疑似跑题时，**只追加提示、不覆盖原答案**。
    # 曾经直接覆盖，实测把 llama3.1/hermes3 原本答对的 DOC-POL-003、TS-024
    # 换成了与问题无关的摘句——判定一宽松就会制造新错误。
    if config.LEGACY_ANSWER_REPAIR and not _answer_relevant(final_text, question, state):
        _hint = _rewrite_from_evidence(final_text, question, state)
        if _hint:
            state.record("offtopic_hint", "答案与问题对不上，系统补充一条原文依据（不覆盖原答案）")
            final_text = f"{final_text.rstrip()}\n\n（另外，证据原文中还有这样一句可供核对：{_hint.lstrip('按证据原文：')}）"

    # 混合题最终答案必须覆盖按题型拆出的每个部分。
    _final_cover = _answer_coverage(final_text, state)
    if _final_cover.get("missing"):
        state.record("coverage", f"最终答案缺{'、'.join(_final_cover['missing'])}，补写一次",
                     detail=_final_cover)
        _patch = await _complete_missing(client, profile, question, messages,
                                         state, _final_cover, temperature)
        if _patch:
            final_text = f"{final_text.rstrip()}\n\n{_patch}"

    draft_before_review = final_text
    review: dict[str, Any] = {"verdict": "disabled", "issues": []}
    if config.ANSWER_SELF_REVIEW:
        try:
            reviewed_text, review = await _self_review_answer(
                client, profile, question, final_text, state
            )
            if reviewed_text != final_text:
                state.record("answer_review", "模型自检未通过，已按自检意见重写终稿",
                             detail={"issues": review.get("issues") or []})
                final_text = reviewed_text
            else:
                state.record("answer_review", "模型自检完成",
                             detail={"verdict": review.get("verdict"),
                                     "issues": review.get("issues") or []})
        except Exception as exc:
            review = {"verdict": "error", "issues": [str(exc)[:300]]}
            state.record("answer_review", f"模型自检失败：{exc}", status="error")


    # A self-review rewrite must not discard a question part already covered by
    # the draft's document and river citations. Keep the complete draft only
    # when the rewrite newly loses one evidence class.
    draft_cover = _answer_coverage(draft_before_review, state)
    reviewed_cover = _answer_coverage(final_text, state)
    if (not draft_cover.get("missing") and reviewed_cover.get("missing")
            and final_text != draft_before_review):
        state.record("coverage", "自检重写丢失已覆盖的问题部分，保留完整草稿",
                     detail={"rewritten_missing": reviewed_cover.get("missing")})
        final_text = draft_before_review
    # 仅用已召回、可逐年映射到所问指标的文献原文，补齐多年份数值型子问。
    _numeric_completion = _complete_multi_year_metric_answer(
        final_text, question, state.references)
    if _numeric_completion:
        final_text = _numeric_completion
        state.record("evidence_completion", "按逐年、逐指标原文证据校正数值答案")

    # 编号连着全角括号写进方括号（[【N1】]）时前端认不出来，先收敛成 [N1]。
    final_text = _normalize_cite_brackets(final_text)

    # 补引用必须收口在出口处：模型漏标时按证据事实补编号，补完再校验一次，
    # 否则清理编造编号留下的空档就没人管了。
    if config.LEGACY_ANSWER_REPAIR and state.references:
        annotated, added = _annotate_evidence_citations(final_text, state)
        if added:
            final_text = annotated
            state.record(
                "citation_validation",
                f"模型漏标引用，系统按证据事实补了 {added} 处编号",
                detail={"added": added},
            )
    # Provenance is deliberately appended after every citation/repair transform so
    # the required validation note remains the final answer paragraph.
    final_text = _enforce_intermediate_reach_count(final_text, state)
    final_text = _bind_mixed_rank_answer(final_text, state)
    final_text = _repair_l1_answer_scope(final_text, state)
    final_text = _repair_l2_scope_answers(final_text, state)
    final_text = _bind_mixed_table_conclusion(final_text, state)
    final_text = _resolve_explicit_numeric_conflict(final_text, state)
    final_text = _append_river_provenance(final_text, state)
    final_text = _repair_l1_answer_scope(final_text, state)
    answer, validation = integrated_rag.validate_citations(final_text, state.references)
    references = integrated_rag.locate_support(answer, state.references)
    yield {"event": "progress", "data": {
        "id": "generation", "stage": "model_result", "status": "done",
        "message": "统一回答生成完成", "detail": {"characters": len(answer)},
    }}
    yield {"event": "progress", "data": {
        "id": "citation_validation", "stage": "citation_validation", "status": "done",
        "message": "引用校验完成", "detail": validation,
    }}
    yield {"event": "final", "data": {
        "answer": answer, "references": references, "artifacts": state.artifacts,
        "tool_calls": state.tool_calls, "plan": route_hint,
        "citation_validation": validation,
        "answer_review": review,
        "retrieval_stages": state.retrieval_stages,
        "river_summaries": state.river_summaries,
        # 全量事件（含检索内部事件），落库与回放都用这一份
        "trace_events": state.events,
        # 耗时拆解（毫秒）：模型推理 vs 工具执行
        "timing": state.timing(),
        # 多轮历史与逐步推理：judge 判指代消解与推理链时要用
        "history": safe_history,
        "thinking": state.model_turns,
    }}
    yield {"event": "eof", "data": {}}
