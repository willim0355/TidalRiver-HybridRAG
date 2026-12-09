# -*- coding: utf-8 -*-
"""Typed, read-only river-network queries over river_clean.db."""
from __future__ import annotations

import calendar
import re
import sqlite3
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Any

from core import config
from . import db_tools


def normalize_date(value: Any, *, is_end: bool = False) -> str:
    """把各种日期写法归一化成 YYYY-MM-DD。

    本地小模型常传不规范格式，实测：
      hermes3  -> "2023-06"        （只给年月）
      llama3.1 -> "2023-01-01"     （正常）
      qwen     -> "2022年7月"      （中文）
    直接拼进 SQL 会因字符串比较导致空结果，这里统一兜住。
    """
    s = str(value or "").strip()
    if not s:
        return s
    s = s.replace("年", "-").replace("月", "-").replace("/", "-").replace(".", "-").rstrip("-")
    m = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", s)
    if m:
        return f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    m = re.fullmatch(r"(\d{4})-(\d{1,2})", s)
    if m:
        y, mo = int(m.group(1)), int(m.group(2))
        if is_end:
            last = calendar.monthrange(y, mo)[1]
            return f"{y:04d}-{mo:02d}-{last:02d}"
        return f"{y:04d}-{mo:02d}-01"
    m = re.fullmatch(r"(\d{4})", s)
    if m:
        y = int(m.group(1))
        return f"{y:04d}-12-31" if is_end else f"{y:04d}-01-01"
    return s


def _connect() -> sqlite3.Connection:
    path = Path(config.RIVER_DB_PATH).resolve()
    con = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, timeout=20)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA query_only=ON")
    return con



def _rows(cursor) -> list[dict[str, Any]]:
    return [dict(row) for row in cursor.fetchall()]


def _round_rows(rows: list[dict[str, Any]], digits: int = 4) -> list[dict[str, Any]]:
    for row in rows:
        for key, value in list(row.items()):
            if isinstance(value, float):
                row[key] = round(value, digits)
    return rows


@lru_cache(maxsize=1)
def catalog() -> dict[str, Any]:
    con = _connect()
    try:
        reaches = [row[0] for row in con.execute("SELECT name FROM reaches ORDER BY name")]
        # 库里 nodes.name 是导入时 str(tuple) 的产物（"'taopuhe', 7451.05"），
        # 直接给模型看会让它按这个字符串去查节点，一律解析成 "node@chainage"。
        raw_nodes = [row[0] for row in con.execute("SELECT name FROM nodes ORDER BY name")]
        nodes = []
        for raw in raw_nodes:
            parsed = _parse_endpoint(raw)
            nodes.append(f"{parsed[0]}@{parsed[1]:.2f}" if parsed else raw)
        gridpoint_count = con.execute("SELECT COUNT(*) FROM gridpoints").fetchone()[0]
        record_count = con.execute("SELECT COUNT(*) FROM nh_daily").fetchone()[0]
        coverage = con.execute(
            "SELECT MIN(date), MAX(date), COUNT(*) FROM v_network_daily"
        ).fetchone()
    finally:
        con.close()
    return {
        "reaches": reaches,
        "nodes": nodes,
        # 河段拓扑（起止节点）属于"数据集描述"本身，不是分析结论，
        # 因此放在目录里给出。此前目录不含拓扑，模型问"哪条河在哪条河下游"
        # 只能靠 check_connectivity 问是否连通，答不了上下游顺序。
        "topology": [
            {
                "reach": seg["reach"],
                "start_node": seg["start_node"],
                "end_node": seg["end_node"],
                "length_km": round((seg.get("length_m") or 0) / 1000.0, 2),
            }
            for seg in topology()["segments"].values()
        ],
        "date_coverage": {
            "min_date": coverage[0], "max_date": coverage[1],
            "distinct_days": coverage[2], "total_rows": record_count,
            "note": (
                f"Database only covers {coverage[0]} to {coverage[1]}. "
                "Any date outside this range has no data at all—report that fact, do not substitute other periods."
            ),
        },
        "warnings": [
            f"Reach name(s) not lowercase: {', '.join(name for name in reaches if name != name.lower())}"
        ] if any(name != name.lower() for name in reaches) else [],
        "counts": {
            "reaches": len(reaches),
            "nodes": len(nodes),
            "gridpoints": gridpoint_count,
            "records": record_count,
        },
    }


_ENDPOINT_RE = re.compile(r"^'\s*(?P<node>[^']+?)\s*'\s*,\s*(?P<chainage>[-\d.eE+]+)\s*$")


def _parse_endpoint(value: Any) -> tuple[str, float] | None:
    """reaches.start_node / end_node 里存的是 str((node, chainage))。

    数据库导入阶段把 Python 元组直接 str() 写进了列，实际内容是
    "'wenzaobang', 22840.0626342198"。这里把它还原成 (node, chainage)。
    如果将来修好了导入，这个函数也能解析已经是 (node, chainage) 的情况。
    """
    if value is None:
        return None
    if isinstance(value, (tuple, list)) and len(value) == 2:
        try:
            return str(value[0]).strip().lower(), float(value[1])
        except (TypeError, ValueError):
            return None
    match = _ENDPOINT_RE.match(str(value).strip())
    if not match:
        return None
    try:
        return match.group("node").strip().lower(), float(match.group("chainage"))
    except ValueError:
        return None


@lru_cache(maxsize=1)
def topology() -> dict[str, Any]:
    """河段级拓扑：每条河段的起止节点 + 共享节点形成的无向邻接表。"""
    con = _connect()
    try:
        rows = _rows(con.execute(
            "SELECT name, start_node, end_node, length_m FROM reaches ORDER BY name"
        ))
    finally:
        con.close()

    segments: dict[str, dict[str, Any]] = {}
    node_to_reaches: dict[str, set[str]] = {}
    for row in rows:
        reach = str(row["name"]).strip().lower()
        start = _parse_endpoint(row["start_node"])
        end = _parse_endpoint(row["end_node"])
        segments[reach] = {
            "reach": reach,
            "start_node": start[0] if start else None,
            "start_chainage": start[1] if start else None,
            "end_node": end[0] if end else None,
            "end_chainage": end[1] if end else None,
            "length_m": row["length_m"],
        }
        for node in (start[0] if start else None, end[0] if end else None):
            if node:
                node_to_reaches.setdefault(node, set()).add(reach)

    adjacency: dict[str, set[str]] = {}
    for reach, node in [(r, n) for n, rs in node_to_reaches.items() for r in rs]:
        adjacency.setdefault(reach, set())
    for reach in segments:
        adjacency.setdefault(reach, set())
    for node, reaches in node_to_reaches.items():
        for reach in reaches:
            adjacency[reach] |= reaches
    for reach in adjacency:
        adjacency[reach].discard(reach)

    return {
        "segments": segments,
        "node_to_reaches": {k: sorted(v) for k, v in node_to_reaches.items()},
        "adjacency": {k: sorted(v) for k, v in adjacency.items()},
    }


def _route_within(start: str, goal: str, max_hops: int) -> list[str] | None:
    """BFS 找最短河段路径（不含起点）。"""
    if start == goal:
        return []
    adjacency = topology()["adjacency"]
    frontier = [start]
    visited = {start}
    parents: dict[str, str] = {}
    for _depth in range(max_hops):
        nxt: list[str] = []
        for reach in frontier:
            for neighbor in adjacency.get(reach, []):
                if neighbor in visited:
                    continue
                visited.add(neighbor)
                parents[neighbor] = reach
                if neighbor == goal:
                    path = [goal]
                    while path[-1] != start:
                        path.append(parents[path[-1]])
                    return list(reversed(path[:-1]))
                nxt.append(neighbor)
        frontier = nxt
        if not frontier:
            break
    return None


def connectivity(reach_a: str, reach_b: str, *, max_hops: int = 4) -> dict[str, Any]:
    """判断两条河段是否通过共享节点直接/间接连通，并给出路径。"""
    resolved = {
        "a": resolve_reach(reach_a),
        "b": resolve_reach(reach_b),
    }
    missing = [name for name, info in resolved.items() if not info.get("ok")]
    if missing:
        return {
            "ok": False,
            "error": "无法识别河段：" + "、".join(str(resolved[m].get("query") or m) for m in missing),
            "resolved": {k: v.get("resolved") or v.get("query") for k, v in resolved.items()},
        }
    first = str(resolved["a"].get("resolved") or reach_a).strip().lower()
    second = str(resolved["b"].get("resolved") or reach_b).strip().lower()
    topo = topology()
    unknown = [r for r in (first, second) if r not in topo["segments"]]
    if unknown:
        return {
            "ok": False,
            "error": "河段未出现在河网拓扑中：" + "、".join(unknown),
            "resolved": {"a": first, "b": second},
        }
    topo = topology()
    node_to_reaches = topo["node_to_reaches"]
    shared_nodes = sorted(
        node for node in node_to_reaches
        if first in node_to_reaches[node] and second in node_to_reaches[node]
    )
    direct = bool(shared_nodes)
    route: list[str] | None = [] if direct else None
    hops = 0 if direct else None
    if not direct:
        path = _route_within(first, second, max_hops)
        if path is not None:
            route = path
            hops = len(path)
    return {
        "ok": True,
        "reach_a": first,
        "reach_b": second,
        "direct": direct,
        "shared_nodes": shared_nodes,
        "reachable_within_hops": route is not None,
        "hops": hops,
        "path": [first] + (route or []),
        "max_hops": max_hops,
        "segments": {r: topo["segments"][r] for r in [first, second] if r in topo["segments"]},
    }


def resolve_reach(value: str) -> dict[str, Any]:
    return db_tools.resolve_reach(value)


def resolve_node(value: str) -> dict[str, Any]:
    text = str(value or "").strip().lower()
    con = _connect()
    try:
        rows = _rows(con.execute("SELECT name, x, y, type FROM nodes ORDER BY name"))
    finally:
        con.close()
    exact = [row for row in rows if row["name"].lower() == text]
    partial = [row for row in rows if text and text in row["name"].lower()]
    matches = exact or partial
    if not matches:
        # 传的是中文河名（"桃浦河"）——这不是节点名，先翻译成 pinyin 再找一次。
        # 实测 ornith 直接用中文河名调 get_node_timeseries / get_reach_timeseries，
        # 旧实现按子串一个都没匹配上，模型只好退而求其次。
        try:
            from .db_tools import resolve_reach as _resolve_reach

            reach = _resolve_reach(value)
        except Exception:  # pragma: no cover - 别名表不可用时退回原逻辑
            reach = {}
        resolved_reach = reach.get("resolved") if isinstance(reach, dict) else None
        if resolved_reach:
            text = resolved_reach.lower()
            exact = [row for row in rows if row["name"].lower() == text]
            partial = [row for row in rows if text and text in row["name"].lower()]
            matches = exact or partial
    return {
        "ok": bool(matches),
        "query": value,
        # 一个河段往往有多个同名节点（桃浦河就有 4 个），不能因为"多个"就判 ambiguous——
        # 那样模型拿不到任何节点名，只能瞎猜日期。节点名相同时取第一个即可。
        "resolved": matches[0]["name"] if matches else None,
        "ambiguous": len({row["name"] for row in matches}) > 1,
        "note": (
            "多个节点同名，已取第一个；如需精确定位测点请用 get_gridpoint_timeseries。"
            if len({row["name"] for row in matches}) == 1 and len(matches) > 1 else ""
        ),
        "matches": matches[:20],
    }


def network_snapshot(target_date: str) -> dict[str, Any]:
    target_date = normalize_date(target_date)
    con = _connect()
    try:
        summary = con.execute(
            "SELECT date, nh_mean, nh_min, nh_max, point_count FROM v_network_daily WHERE date=?",
            (target_date,),
        ).fetchone()
        reaches = _rows(con.execute(
            "SELECT reach_name, nh_mean, nh_min, nh_max, point_count "
            "FROM v_reach_daily WHERE date=? ORDER BY nh_mean DESC",
            (target_date,),
        ))
    finally:
        con.close()
    return {
        "mode": "snapshot",
        "date": target_date,
        "summary": dict(summary) if summary else None,
        "reaches": _round_rows(reaches),
    }


def evaluate_window(start: str, end: str) -> dict[str, Any]:
    """判断请求的时间窗是否落在数据覆盖范围内。

    用途：时间窗整段超出覆盖范围时，查询一定返回空，模型容易误判成"这里没有数据"
    或者换个时段乱查。这里直接在服务端给出明确结论。
    """
    start_n = normalize_date(start)
    end_n = normalize_date(end, is_end=True)
    coverage = catalog()["date_coverage"]
    min_date, max_date = coverage["min_date"], coverage["max_date"]
    before = end_n < min_date
    after = start_n > max_date
    return {
        "start": start_n,
        "end": end_n,
        "coverage": (min_date, max_date),
        "out_of_range": bool(before or after),
        "before_coverage": before,
        "after_coverage": after,
    }


def _replace_aggregate(summary: dict[str, Any], span: dict[str, Any]) -> dict[str, Any] | None:
    """区间是整月/整年时，给模型一个明确的"这才是月均/年均"的字段。

    月均序列里的 2022-07 是"该月已查到的日值的均值"，只查半段时它就不等于月均，
    模型据此答"月均"会错。这里只在区间恰好覆盖整月/整年时才给出 aggregate。
    """
    if not summary or not summary.get("count"):
        return None
    start, end = span.get("start") or "", span.get("end") or ""
    if len(start) >= 10 and len(end) >= 10:
        whole_month = start[:7] == end[:7] and start[8:10] == "01" and end[8:10] in {"28", "29", "30", "31"}
        if whole_month:
            return {"kind": f"monthly_mean({start[:7]})", "value": summary.get("mean"), "count": summary.get("count")}
        if start[5:] == "01-01" and end[5:] in {"12-30", "12-31"} and start[:4] == end[:4]:
            return {"kind": f"annual_mean({start[:4]})", "value": summary.get("mean"), "count": summary.get("count")}
    return None


def _attach_window(result: dict[str, Any]) -> dict[str, Any]:
    start = result.get("start")
    end = result.get("end")
    if not start or not end:
        return result
    window = evaluate_window(str(start), str(end))
    result["window"] = window
    summary = result.get("summary")
    if isinstance(summary, dict):
        aggregate = _replace_aggregate(summary, window)
        if aggregate:
            summary["aggregate"] = aggregate
    return result


def _quantile(sorted_values: list[float], q: float) -> float:
    """线性插值分位数（与 numpy 默认的 linear 口径一致）。"""
    if not sorted_values:
        return 0.0
    if len(sorted_values) == 1:
        return sorted_values[0]
    pos = (len(sorted_values) - 1) * q
    lo = int(pos)
    hi = min(lo + 1, len(sorted_values) - 1)
    frac = pos - lo
    return sorted_values[lo] * (1 - frac) + sorted_values[hi] * frac


def _summarize_series(rows: list[dict[str, Any]], value_key: str = "nh_mean") -> dict[str, Any]:
    """对逐日序列做服务端聚合。

    目的：让模型直接引用算好的月均/年均/趋势，而不是对着 30 多天数字自己心算——
    实测中 9B 模型在这类聚合上出现过明显错误（把单日最低当成月均）。
    """
    pairs: list[tuple[str, float]] = []
    for row in rows:
        raw = row.get(value_key)
        date = str(row.get("date") or "")
        if raw is None or not date:
            continue
        try:
            pairs.append((date, float(raw)))
        except (TypeError, ValueError):
            continue
    if not pairs:
        return {"count": 0}

    values = [v for _, v in pairs]
    ordered = sorted(pairs)

    def _mean(xs: list[float]) -> float:
        return round(sum(xs) / len(xs), 4)

    # 按月 / 按年聚合
    monthly: dict[str, list[float]] = {}
    annual: dict[str, list[float]] = {}
    for date, value in ordered:
        monthly.setdefault(date[:7], []).append(value)
        annual.setdefault(date[:4], []).append(value)

    monthly_mean = {k: _mean(v) for k, v in sorted(monthly.items())}
    annual_mean = {k: _mean(v) for k, v in sorted(annual.items())}

    # 线性趋势（最小二乘，单位 mg/L/天）
    n = len(ordered)
    slope = None
    if n >= 2:
        xs = list(range(n))
        mx = sum(xs) / n
        my = sum(values) / n
        denom = sum((x - mx) ** 2 for x in xs)
        if denom:
            slope = round(sum((x - mx) * (y - my) for x, y in zip(xs, values)) / denom, 8)

    trend = "flat"
    if slope is not None:
        span = values and (max(values) - min(values)) or 0
        threshold = (span * 0.05 / max(n, 1)) if span else 0
        if slope > threshold:
            trend = "rising"
        elif slope < -threshold:
            trend = "declining"

    summary: dict[str, Any] = {
        "count": n,
        "start": ordered[0][0],
        "end": ordered[-1][0],
        "mean": _mean(values),
        "min": round(min(values), 4),
        "max": round(max(values), 4),
        "median": round(sorted(values)[n // 2], 4) if n % 2 else round(
            (sorted(values)[n // 2 - 1] + sorted(values)[n // 2]) / 2, 4),
        "trend": trend,
        "trend_slope_per_day": slope,
        "monthly_mean": monthly_mean,
        "annual_mean": annual_mean,
    }
    # 极值对应的日期。原来只给 min/max 数值不给日期，问"哪一天最高"的题
    # （DIST-001/DIST-002/RANK-015）模型只能答"某月中的某一天"，
    # 云端和七个本地模型全部答错。
    _min_date, _min_val = min(ordered, key=lambda p: p[1])
    _max_date, _max_val = max(ordered, key=lambda p: p[1])
    summary["min_date"] = _min_date
    summary["max_date"] = _max_date
    # 同值出现在多天时一并列出，避免"最高那天"只有一个答案的假象。
    summary["min_dates"] = [d for d, v in ordered if v == _min_val][:5]
    summary["max_dates"] = [d for d, v in ordered if v == _max_val][:5]
    summary["days_over_1"] = sum(1 for v in values if v > 1.0)
    # 分级超标天数：题目里出现"超过 X mg/L 有多少天"时，阈值不一定是 1.0
    # （DIST-010 问"超过 2.0 的有多少天"）。这里给出一张阈值表，模型直接引用。
    summary["days_over"] = {
        str(t): sum(1 for v in values if v > t) for t in (0.5, 1.0, 1.5, 2.0, 3.0)
    }
    # 分位数与极差：DIST-006 要中位数和 90 分位、DIST-012 要"最大最小值之差"。
    sv = sorted(values)
    summary["p90"] = round(_quantile(sv, 0.90), 4)
    summary["p10"] = round(_quantile(sv, 0.10), 4)
    summary["range"] = round(sv[-1] - sv[0], 4)

    if monthly_mean:
        low_month = min(monthly_mean.items(), key=lambda kv: kv[1])
        high_month = max(monthly_mean.items(), key=lambda kv: kv[1])
        summary["lowest_month"] = {"month": low_month[0], "mean": low_month[1]}
        summary["highest_month"] = {"month": high_month[0], "mean": high_month[1]}
    return summary


def network_timeseries(start: str, end: str) -> dict[str, Any]:
    start, end = normalize_date(start), normalize_date(end, is_end=True)
    con = _connect()
    try:
        rows = _rows(con.execute(
            "SELECT date, nh_mean, nh_min, nh_max, point_count FROM v_network_daily "
            "WHERE date BETWEEN ? AND ? ORDER BY date",
            (start, end),
        ))
    finally:
        con.close()
    rounded = _round_rows(rows)
    return _attach_window({
        "mode": "network_timeseries", "ok": True, "start": start, "end": end,
        "rows": rounded, "summary": _summarize_series(rounded),
    })


def reach_timeseries(reach: str, start: str, end: str) -> dict[str, Any]:
    start, end = normalize_date(start), normalize_date(end, is_end=True)
    resolved = resolve_reach(reach)
    name = resolved.get("resolved")
    if not name:
        return {"mode": "reach_timeseries", "ok": False, "resolution": resolved, "rows": []}
    con = _connect()
    try:
        rows = _rows(con.execute(
            "SELECT date, reach_name, nh_mean, nh_min, nh_max, point_count FROM v_reach_daily "
            "WHERE reach_name=? AND date BETWEEN ? AND ? ORDER BY date",
            (name, start, end),
        ))
    finally:
        con.close()
    rounded = _round_rows(rows)
    return _attach_window({
        "mode": "reach_timeseries", "ok": True, "reach": name,
        "start": start, "end": end, "rows": rounded,
        "summary": _summarize_series(rounded),
    })


def gridpoint_timeseries(gridpoint_id: int, start: str, end: str) -> dict[str, Any]:
    start, end = normalize_date(start), normalize_date(end, is_end=True)
    con = _connect()
    try:
        info = con.execute(
            "SELECT id, reach_name, chainage, x, y FROM gridpoints WHERE id=?",
            (gridpoint_id,),
        ).fetchone()
        rows = _rows(con.execute(
            "SELECT date, gridpoint_id, reach_name, chainage_m, nh_avg, nh_min, nh_max "
            "FROM v_nh_daily WHERE gridpoint_id=? AND date BETWEEN ? AND ? ORDER BY date",
            (gridpoint_id, start, end),
        ))
    finally:
        con.close()
    return {
        "mode": "gridpoint_timeseries", "gridpoint": dict(info) if info else None,
        "start": start, "end": end, "rows": _round_rows(rows),
    }


def node_timeseries(node: str, start: str, end: str) -> dict[str, Any]:
    start, end = normalize_date(start), normalize_date(end, is_end=True)
    resolved = resolve_node(node)
    name = resolved.get("resolved")
    if not name:
        window = evaluate_window(start, end)
        return {"mode": "node_timeseries", "ok": False, "window": window,
                "resolution": resolved, "rows": []}
    node_row = resolved["matches"][0]
    con = _connect()
    try:
        gridpoint = con.execute(
            "SELECT id, reach_name, chainage, x, y, "
            "((x-?)*(x-?)+(y-?)*(y-?)) distance2 FROM gridpoints ORDER BY distance2 LIMIT 1",
            (node_row["x"], node_row["x"], node_row["y"], node_row["y"]),
        ).fetchone()
    finally:
        con.close()
    result = gridpoint_timeseries(int(gridpoint["id"]), start, end) if gridpoint else {"rows": []}
    result.update({"mode": "node_timeseries", "ok": bool(gridpoint), "node": node_row, "nearest_gridpoint": dict(gridpoint) if gridpoint else None})
    return result


def rank_reaches(start: str, end: str, limit: int = 10, metric: str = "mean",
                 comparison_start: str = "", comparison_end: str = "") -> dict[str, Any]:
    start, end = normalize_date(start), normalize_date(end, is_end=True)
    metric = metric if metric in {"mean", "std", "range"} else "mean"
    con = _connect()
    try:
        mean_rows = _rows(con.execute(
            "SELECT reach_name, AVG(nh_mean) nh_mean, MIN(nh_min) nh_min, MAX(nh_max) nh_max, "
            "COUNT(*) day_count FROM v_reach_daily WHERE date BETWEEN ? AND ? "
            "GROUP BY reach_name ORDER BY nh_mean DESC",
            (start, end),
        ))
        # 全量聚合：原来只返回前 N 条，问"排名前十的平均是多少"的题
        # （RANK-020）模型只能答"只有 8 条凑不满十"。这里把全量统计一并给出。
        all_rows = _rows(con.execute(
            "SELECT reach_name, AVG(nh_mean) nh_mean FROM v_reach_daily "
            "WHERE date BETWEEN ? AND ? GROUP BY reach_name ORDER BY nh_mean DESC",
            (start, end),
        ))
        # 极差排名：问"年内起落最大的河段"时，按均值排的榜完全没用
        # （DIST-012 实测模型拿着均值榜答"最高的是 hengganghe"）。
        range_rows = _rows(con.execute(
            "SELECT reach_name, MAX(nh_max) - MIN(nh_min) nh_range, "
            "MIN(nh_min) nh_low, MAX(nh_max) nh_high FROM v_reach_daily "
            "WHERE date BETWEEN ? AND ? GROUP BY reach_name ORDER BY nh_range DESC",
            (start, end),
        ))
        daily_rows = _rows(con.execute(
            "SELECT reach_name, nh_mean FROM v_reach_daily "
            "WHERE date BETWEEN ? AND ? ORDER BY reach_name, date",
            (start, end),
        ))
    finally:
        con.close()
    daily_by_reach: dict[str, list[float]] = {}
    for row in daily_rows:
        if row.get("nh_mean") is not None:
            daily_by_reach.setdefault(str(row["reach_name"]), []).append(float(row["nh_mean"]))
    std_by_reach: dict[str, float] = {}
    for reach, daily_values in daily_by_reach.items():
        mean_value = sum(daily_values) / len(daily_values)
        variance = sum((value - mean_value) ** 2 for value in daily_values) / len(daily_values)
        std_by_reach[reach] = variance ** 0.5
    range_by_reach = {
        str(row["reach_name"]): float(row.get("nh_range") or 0) for row in range_rows
    }
    enriched: list[dict[str, Any]] = []
    for row in mean_rows:
        item = dict(row)
        reach = str(item.get("reach_name") or "")
        item["nh_std"] = std_by_reach.get(reach, 0.0)
        item["nh_range"] = range_by_reach.get(reach, 0.0)
        enriched.append(item)
    sort_key = {"mean": "nh_mean", "std": "nh_std", "range": "nh_range"}[metric]
    enriched.sort(key=lambda row: float(row.get(sort_key) or 0), reverse=True)
    rows = enriched[:max(1, min(limit, 42))]
    rounded = _round_rows(rows)
    values = [float(r["nh_mean"]) for r in all_rows if r.get("nh_mean") is not None]
    agg: dict[str, Any] = {"total_reaches": len(values), "returned": len(rounded),
                           "ranking_metric": metric}
    if values:
        agg["all_mean"] = round(sum(values) / len(values), 4)
        top10 = values[:10]
        agg["top10_mean"] = round(sum(top10) / len(top10), 4)
        agg["lowest"] = {"reach": all_rows[-1]["reach_name"], "nh_mean": round(values[-1], 4)}
        agg["highest"] = {"reach": all_rows[0]["reach_name"], "nh_mean": round(values[0], 4)}
    if len(values) >= 3:
        # 名次差值："第一名比第三名高多少" 这类问题（HOP-015 实测）。服务端直接
        # 给出差值，模型只报第一名、不会做减法。
        agg["rank_gaps"] = {
            "top1": {"reach": all_rows[0]["reach_name"], "value": round(values[0], 4)},
            "top3": {"reach": all_rows[2]["reach_name"], "value": round(values[2], 4)},
            "top1_minus_top3": round(values[0] - values[2], 4),
            "top1_over_top3": round(values[0] / values[2], 4) if values[2] else None,
            "top1_minus_top5": round(values[0] - values[4], 4) if len(values) >= 5 else None,
        }
    if range_rows:
        agg["by_range_top5"] = [
            {"reach": r["reach_name"], "range": round(float(r["nh_range"] or 0), 4),
             "min": round(float(r["nh_low"] or 0), 4), "max": round(float(r["nh_high"] or 0), 4)}
            for r in range_rows[:5]
        ]
    comparison: dict[str, Any] | None = None
    if rounded and comparison_start and comparison_end:
        comparison_start = normalize_date(comparison_start)
        comparison_end = normalize_date(comparison_end, is_end=True)
        winner = str(rounded[0].get("reach_name") or "")
        con = _connect()
        try:
            comparison_row = con.execute(
                "SELECT AVG(nh_mean) value FROM v_reach_daily "
                "WHERE reach_name=? AND date BETWEEN ? AND ?",
                (winner, comparison_start, comparison_end),
            ).fetchone()
        finally:
            con.close()
        previous = (float(comparison_row["value"])
                    if comparison_row and comparison_row["value"] is not None else None)
        current = float(rounded[0].get("nh_mean") or 0) if metric == "mean" else None
        comparison = {
            "reach": winner,
            "target_start": start,
            "target_end": end,
            "target_mean": round(current, 4) if current is not None else None,
            "comparison_start": comparison_start,
            "comparison_end": comparison_end,
            "comparison_mean": round(previous, 4) if previous is not None else None,
            "difference": round(current - previous, 4) if current is not None and previous is not None else None,
            "direction": ("up" if current > previous else "down" if current < previous else "flat")
                         if current is not None and previous is not None else None,
        }
    return _attach_window({"mode": "reach_rank", "ok": True, "start": start, "end": end,
                           "metric": metric, "comparison": comparison,
                           "rows": rounded, "rank_summary": agg})


def rank_gridpoints(start: str, end: str, limit: int = 10, reach: str | None = None) -> dict[str, Any]:
    start, end = normalize_date(start), normalize_date(end, is_end=True)
    params: list[Any] = [start, end]
    where = "date BETWEEN ? AND ?"
    resolved_name = None
    if reach:
        resolution = resolve_reach(reach)
        resolved_name = resolution.get("resolved")
        if not resolved_name:
            return {"mode": "gridpoint_rank", "ok": False, "resolution": resolution, "rows": []}
        where += " AND reach_name=?"
        params.append(resolved_name)
    params.append(max(1, min(limit, 100)))
    con = _connect()
    try:
        rows = _rows(con.execute(
            f"SELECT gridpoint_id, reach_name, chainage_m, x, y, AVG(nh_avg) nh_mean, "
            f"MIN(nh_min) nh_min, MAX(nh_max) nh_max, COUNT(*) day_count FROM v_nh_daily "
            f"WHERE {where} GROUP BY gridpoint_id, reach_name, chainage_m, x, y "
            f"ORDER BY nh_mean DESC LIMIT ?",
            params,
        ))
    finally:
        con.close()
    return _attach_window({"mode": "gridpoint_rank", "reach": resolved_name, "start": start, "end": end,
                           "rows": _round_rows(rows)})


def compare_reaches(reaches: list[str], start: str, end: str) -> dict[str, Any]:
    start, end = normalize_date(start), normalize_date(end, is_end=True)
    resolved: list[str] = []
    unresolved: list[dict[str, Any]] = []
    for reach in reaches:
        result = resolve_reach(reach)
        if result.get("resolved"):
            resolved.append(result["resolved"])
        else:
            unresolved.append(result)
    if not resolved:
        return {"mode": "compare_reaches", "ok": False, "unresolved": unresolved, "rows": []}
    placeholders = ",".join("?" for _ in resolved)
    con = _connect()
    try:
        rows = _rows(con.execute(
            f"SELECT reach_name, AVG(nh_mean) nh_mean, MIN(nh_min) nh_min, MAX(nh_max) nh_max, "
            f"COUNT(*) day_count FROM v_reach_daily WHERE reach_name IN ({placeholders}) "
            f"AND date BETWEEN ? AND ? GROUP BY reach_name ORDER BY nh_mean DESC",
            [*resolved, start, end],
        ))
    finally:
        con.close()
    return _attach_window({"mode": "compare_reaches", "ok": True, "reaches": resolved, "unresolved": unresolved,
                           "start": start, "end": end, "rows": _round_rows(rows)})
