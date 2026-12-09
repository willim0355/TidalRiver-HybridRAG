# -*- coding: utf-8 -*-
"""Execute typed river tasks and convert them to evidence and artifacts."""
from __future__ import annotations
import copy

import json
import re
from datetime import date
from typing import Any

from . import chart_builder
from . import network_map
from . import river_service

def _uncertainty_block(mode: str) -> dict[str, Any]:
    """构造可注入模型上下文的数据来源说明。

    返回的结构同时给前端和模型用：
      - status / source   : 机器可读标识
      - note              : 一句话结论
      - accuracy          : 结构化精度指标
      - instruction       : 直接给模型的作答要求（会被拼进工具返回值）
    """
    if mode == "connectivity":
        return {
            "status": "exact",
            "source": "river_clean.db reaches 起止节点",
            "note": "拓扑关系由数据库起止节点直接计算。",
            "accuracy": {},
            "instruction": "",
        }
    return {
        "status": "database_value",
        "source": "河网水质时序数据库",
        "note": "以上水质数值来自河网水质时序数据库中的模拟氨氮日值，并非现场实测观测。",
        "accuracy": {},
        "instruction": (
            "【作答要求】1) 必须声明这些数值来自模拟数据、不是实测值；"
            "2) 只按返回的数值报告结果，不臆测误差范围、置信区间或统计显著性。"
        ),
    }


def _uncertainty_line(mode: str) -> str:
    """拼进工具返回文本的短提示，保证模型一定能看到。"""
    return _uncertainty_block(mode)["instruction"]


def _unresolved_name(result: dict[str, Any]) -> str:
    """河名没认出来时返回一句说明，认出来了返回空串。

    以前这种情况走的是"该时间范围内没有数据"那条路，模型就照着念"该月没有数据"，
    而真实问题是它把河名说错了（实测"秋江"没进别名表，模型答"秋江2022年没有数据"）。
    """
    resolution = result.get("resolution") or {}
    if not resolution or resolution.get("resolved"):
        return ""
    if resolution.get("ambiguous"):
        return (
            f"【河名有歧义】'{resolution.get('query')}' 可能指多条河，"
            "请调用 get_river_catalog 看清名字后重查。"
        )
    query = resolution.get("query")
    candidates = resolution.get("candidates") or []
    candidate_hint = (
        f"名称相近的候选为：{'、'.join(str(c) for c in candidates)}，这只是候选，不能自动视为同一条河。"
        if candidates else ""
    )
    return (
        f"【河名不认识】数据库里没有叫「{query}」的河段。"
        f"{candidate_hint}"
        "这是名称问题不是没数据：请先调用 get_river_catalog 拿到准确河名再查一次，"
        "不要回答「没有数据」。"
    )


_NO_DATA_HINT = (
    "【结论】本河网数据库在本次查询的对象、指标和时间范围内没有返回数据，"
    "数据库覆盖范围为 {coverage}；这不说明文献或其他资料中没有相关记录。"
    "不得以其他年份、河段或指标的数值冒充所问结果，也不能将单日空结果外推到整年。"
    "若问题要求研究、标准、公报或历史文献中的数据，请实际调用 search_documents 检索原问题；"
    "若原查询确有参数错误，可说明原因后按原问题纠正。无法找到所问证据时如实说明。"
)


def _no_data(result: dict[str, Any], what: str) -> str:
    """空结果要说清楚"是数据覆盖不到"而不是"参数可能写错了"。

    实测：把空结果说成"请检查时间参数格式"，模型会认为参数错了、换个时段再查一次，
    把别的时段的数据当成答案交上去（mimo 曾把 2022-09 的 0.5253 答成 2026-06 的氨氮）。
    """
    resolution = result.get("resolution") or {}
    if resolution and not str(resolution.get("query") or "").strip():
        return ("【缺少河名参数】调用 get_reach_timeseries 必须给出 reach。"
                "请用问题里那条河的名字重新调用一次。")
    unresolved = _unresolved_name(result)
    if unresolved:
        return unresolved
    window = result.get("window") or {}
    coverage = "–".join(str(x) for x in (window.get("coverage") or ()) if x) or "2021-01-02 至 2023-12-01"
    if window.get("out_of_range"):
        if window.get("after_coverage"):
            why = f"{window.get('start')} 晚于数据库最后一天 {window.get('coverage')[1]}"
        else:
            why = f"{window.get('end')} 早于数据库第一天 {window.get('coverage')[0]}"
        head = f"【数据超出覆盖范围】{why}，因此{what}没有数据。"
    else:
        head = f"{what}在该时间范围内没有数据。"
    return head + _NO_DATA_HINT.format(coverage=coverage)


def _rank_with_comparison_coverage(task, start, end, audit_sink):
    comparison_start = str(task.get("comparison_start") or "")
    comparison_end = str(task.get("comparison_end") or "")
    if comparison_start and comparison_end:
        window = _river_service_audit(audit_sink, "river_service.evaluate_window", river_service.evaluate_window,
                                     comparison_start, comparison_end)
        coverage = window.get("coverage") or ()
        if len(coverage) != 2 or window["start"] < coverage[0] or window["end"] > coverage[1]:
            return {"ok": False, "mode": "reach_rank", "rows": [],
                    "start": start, "end": end, "comparison_error": "incomplete_coverage",
                    "comparison_window": window}
    return _river_service_audit(audit_sink, "river_service.rank_reaches", river_service.rank_reaches,
        start, end, int(task.get("limit") or 10), str(task.get("metric") or "mean"),
        comparison_start, comparison_end)


def _timeseries_coverage_note(result, rows):
    """Use actual dated rows; never infer completeness from request endpoints."""
    stamps = [str(row.get('date') or '') for row in rows]
    if not stamps or any(not stamp for stamp in stamps):
        return '实际记录日期未完整提供，不能确认连续覆盖或完整年度统计。'
    try:
        observed = [date.fromisoformat(stamp) for stamp in stamps]
        start = date.fromisoformat(str(result.get('start') or ''))
        end = date.fromisoformat(str(result.get('end') or ''))
    except ValueError:
        return '日期格式不足以核验实际覆盖，不能声称完整时段统计。'
    unique = set(observed)
    low, high = min(unique), max(unique)
    if end < start or low < start or high > end:
        return '返回记录与请求区间不一致，覆盖完整性待核验。'
    expected = (end-start).days+1
    missing = expected-len(unique)
    duplicate = len(observed)-len(unique)
    text = (f"请求区间为{start.isoformat()}至{end.isoformat()}；"
            f"实际返回记录范围为{low.isoformat()}至{high.isoformat()}，"
            f"共{len(unique)}个不同日期。")
    if duplicate:
        text += f'另有{duplicate}条重复日期记录。'
    if missing:
        text += f'请求区间缺少{missing}天；均值和极值仅基于实际返回日期，不能称为完整时段或完整全年统计。'
    else:
        text += '请求区间逐日覆盖完整。'
    return text


def _keyed_extrema_note(mapping, label):
    import math
    if not isinstance(mapping, dict) or not mapping:
        return ''
    pairs = []
    for key, value in mapping.items():
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return f'{label}存在无效值，不能确认完整序列的最高或最低。'
        if not math.isfinite(value):
            return f'{label}存在无效值，不能确认完整序列的最高或最低。'
        pairs.append((str(key), value))
    low = min(value for _, value in pairs)
    high = max(value for _, value in pairs)
    lows = '、'.join(key for key, value in pairs if value == low)
    highs = '、'.join(key for key, value in pairs if value == high)
    return (f'在实际返回的{label}序列中，最低对应期间为{lows}（{low} mg/L），'
            f'最高对应期间为{highs}（{high} mg/L）；并列期间全部保留，'
            '不得将这些期间与其他数值重新配对。')


def _summary(mode: str, result: dict[str, Any]) -> str:
    if result.get("comparison_error") == "incomplete_coverage":
        window = result["comparison_window"]
        return ("\u3010\u5bf9\u6bd4\u65f6\u6bb5\u6570\u636e\u4e0d\u5b8c\u6574\u3011"
                + str(window.get("start")) + " ~ " + str(window.get("end"))
                + "; database coverage: " + str(window.get("coverage"))
                + ". \u65e0\u6cd5\u8ba1\u7b97\u6240\u95ee\u65f6\u6bb5\u7684\u53d8\u5316\u91cf\u3002"
                + "\u4e0d\u5f97\u4ee5\u6709\u6570\u636e\u7684\u91cd\u53e0\u65f6\u6bb5\u66ff\u4ee3\u539f\u5bf9\u6bd4\u65f6\u6bb5\uff0c\u4e0d\u5f97\u5c06\u7f3a\u5931\u6570\u636e\u5f53\u4f5c\u96f6\u53d8\u5316\u3002")
    unresolved = _unresolved_name(result)
    if unresolved:
        return unresolved
    rows = result.get("rows") or result.get("reaches") or []
    if mode == "snapshot":
        summary = result.get("summary") or {}
        window = result.get("window")
        if window is None:
            window = river_service.evaluate_window(
                str(result.get("date") or ""), str(result.get("date") or ""))
        if window.get("invalid_date"):
            return "【日期参数无效】" + result["message"]
        if window.get("missing_date"):
            return ("【缺少日期参数】调用 get_network_snapshot 必须给出 date（YYYY-MM-DD）。"
                    "请用问题中被问到的那个日期重新调用一次。")
        if not summary:
            return _no_data({**result, "window": window}, f"{result.get('date')}全网NH3-N快照")
        return (
            f"{result.get('date')}全网NH3-N均值为{summary.get('nh_mean')} mg/L，"
            f"范围为{summary.get('nh_min')}–{summary.get('nh_max')} mg/L；"
            f"共统计{summary.get('point_count')}个测点。"
        )
    if mode in {"reach_rank", "gridpoint_rank", "compare_reaches"}:
        if not rows:
            return _no_data(result, "排名/对比数据")
        if mode == "compare_reaches":
            return "；".join(f"{row['reach_name']}均值{row['nh_mean']} mg/L" for row in rows) + "。"
        top = rows[0]
        label = top.get("reach_name") or f"测点{top.get('gridpoint_id')}"
        agg = result.get("rank_summary") or {}
        metric = str(result.get("metric") or agg.get("ranking_metric") or "mean")
        # Alternative-metric winners must not compete with the requested
        # ranking in the language-model evidence. Keep raw service data intact.
        if mode == "reach_rank" and metric != "range":
            agg = dict(agg)
            agg.pop("by_range_top5", None)
        # These auxiliary rankings are computed by mean, irrespective of
        # the requested metric. Do not present them as the selected ranking.
        if mode == "reach_rank" and metric != "mean":
            agg = dict(agg)
            for key in ("top10_mean", "lowest", "highest", "rank_gaps"):
                agg.pop(key, None)
        if mode == "reach_rank" and metric == "std":
            line = (f"指定时段内按日均NH3-N标准差排名最高的是{label}，"
                    f"标准差为{top.get('nh_std')} mg/L，区间均值为{top.get('nh_mean')} mg/L。")
        elif mode == "reach_rank" and metric == "range":
            line = (f"指定时段内按NH3-N极差排名最高的是{label}，"
                    f"极差为{top.get('nh_range')} mg/L，区间均值为{top.get('nh_mean')} mg/L。")
        else:
            line = f"指定时段内排名最高的是{label}，NH3-N均值为{top.get('nh_mean')} mg/L。"
        comparison = result.get("comparison") or {}
        if comparison and comparison.get("comparison_mean") is not None:
            direction = {"up": "升高", "down": "降低", "flat": "持平"}.get(
                comparison.get("direction"), str(comparison.get("direction") or "")
            )
            line += (
                f"同一河段在对比时段{comparison.get('comparison_start')}至"
                f"{comparison.get('comparison_end')}的均值为{comparison.get('comparison_mean')} mg/L，"
                f"目标时段相对其{direction}{abs(float(comparison.get('difference') or 0)):.4f} mg/L。"
            )
        if agg:
            bits = []
            if mode == "reach_rank" and rows:
                metric_field = {"mean": "nh_mean", "std": "nh_std", "range": "nh_range"}.get(
                    str(result.get("metric") or "mean"), "nh_mean"
                )
                metric_label = {"nh_mean": "均值", "nh_std": "标准差", "nh_range": "极差"}[metric_field]
                ranking = "、".join(
                    f"第{i}名{row.get('reach_name')}（{metric_label}{row.get(metric_field)} mg/L）"
                    for i, row in enumerate(rows, 1)
                )
                bits.append(f"本次实际返回排名：{ranking}")
            if agg.get("top10_mean") is not None:
                bits.append(f"前10名均值 {agg['top10_mean']} mg/L")
            if agg.get("all_mean") is not None:
                bits.append(f"全部{agg.get('total_reaches')}条河段均值 {agg['all_mean']} mg/L")
            low = agg.get("lowest") or {}
            if low:
                bits.append(f"最低的是{low.get('reach')}（{low.get('nh_mean')} mg/L）")
            gaps = agg.get("rank_gaps") or {}
            if gaps:
                t1, t3 = gaps.get("top1") or {}, gaps.get("top3") or {}
                if t1 and t3:
                    bits.append(
                        f"第一名{t1.get('reach')}（{t1.get('value')} mg/L）比第三名"
                        f"{t3.get('reach')}（{t3.get('value')} mg/L）高 "
                        f"{gaps.get('top1_minus_top3')} mg/L"
                    )
            # "年内起落最大/波动最大"按极差算，不是按均值算（DIST-012 实测）
            by_range = agg.get("by_range_top5") or []
            if by_range:
                top_r = by_range[0]
                bits.append(
                    f"按极差（最大−最小）排，起落最大的是{top_r.get('reach')}"
                    f"（极差 {top_r.get('range')} mg/L，最小 {top_r.get('min')}、最大 {top_r.get('max')}）"
                )
                if len(by_range) > 1:
                    rest = "、".join(f"{r.get('reach')} {r.get('range')}" for r in by_range[1:5])
                    bits.append(f"极差第2–5名：{rest}")
            if bits:
                line += "【服务端已聚合，请直接引用，不要自行重算】" + "；".join(bits) + "。"
        return line
    if not rows:
        return _no_data(result, "该对象的时序数据")
    values = [row.get("nh_mean", row.get("nh_avg")) for row in rows]
    values = [float(value) for value in values if value is not None]
    if not values:
        return f"返回{len(rows)}条记录，但没有有效NH3-N数值。"
    target = result.get("reach") or (result.get("node") or {}).get("name") or "目标对象"
    single = len(rows) == 1
    if single:
        # 单日查询就是把那一天的值说清楚。原来这里写"区间均值范围为 x–x"，
        # 模型据此把单日值当成月均值报出去（SIN-001 实测）。
        row = rows[0]
        stamp = row.get("date") or result.get("start")
        line = f"{target}在{stamp}的NH3-N浓度为{values[0]:.4f} mg/L（单日值，不是时段均值）。"
    else:
        line = (
            f"{target}：" + _timeseries_coverage_note(result, rows)
            + f"返回记录的NH3-N均值范围为{min(values):.4f}–{max(values):.4f} mg/L。"
        )
    # 把服务端算好的聚合直接写进摘要，避免模型对着逐日数据自行心算
    summary = {} if single else (result.get("summary") or {})
    extra: list[str] = []
    if summary.get("mean") is not None:
        extra.append(f"区间均值 {summary['mean']} mg/L")
    if summary.get("trend"):
        extra.append(f"趋势判定为 {summary['trend']}")
    # 极值日期："哪一天最高/最低"这类题只能靠这两个字段回答。
    if summary.get("max_date"):
        extra.append(f"单日最高 {summary.get('max')} mg/L 出现在 {summary['max_date']}")
    if summary.get("min_date"):
        extra.append(f"单日最低 {summary.get('min')} mg/L 出现在 {summary['min_date']}")
    if summary.get("monthly_mean"):
        monthly = "; ".join(f"{k}={v}" for k, v in list(summary["monthly_mean"].items())[:24])
        extra.append(f"月均序列 {monthly}")
    if summary.get("annual_mean"):
        annual = "; ".join(f"{k}年={v}" for k, v in summary["annual_mean"].items())
        extra.append(f"年均 {annual}")
        extra.append(_keyed_extrema_note(summary["annual_mean"], "年均"))
    if summary.get("lowest_month"):
        low = summary["lowest_month"]
        extra.append(f"月均最低为{low['month']}（{low['mean']} mg/L）")
    if summary.get("highest_month"):
        high = summary["highest_month"]
        extra.append(f"月均最高为{high['month']}（{high['mean']} mg/L）")
    if summary.get("days_over_1") is not None:
        extra.append(f"日均值超过 1.0 mg/L 的有 {summary['days_over_1']} 天")
    # 阈值表 / 分位数 / 极差：对应"超过 X 有多少天""中位数和 90 分位""起落最大"三类问法。
    if summary.get("days_over"):
        table = "、".join(f">{k} 的 {v} 天" for k, v in summary["days_over"].items())
        extra.append(f"按阈值统计超标天数：{table}")
    if summary.get("p90") is not None:
        extra.append(
            f"中位数 {summary.get('median')} mg/L，10 分位 {summary.get('p10')}，"
            f"90 分位 {summary.get('p90')}"
        )
    if summary.get("range") is not None:
        extra.append(f"极差（最大−最小）{summary['range']} mg/L")
    if extra:
        line += "【服务端已聚合，请直接引用，不要自行重算】" + "；".join(extra) + "。"
    return line


def _artifact_helper_audit(sink, name, function, *args):
    entry = {"layer": "optional_artifact_helper", "name": name,
             "status": "started", "exception_type": None}
    if sink is not None:
        sink.append(entry)
    try:
        result = function(*args, audit_entry=entry)
        if entry["status"] == "started":
            entry["status"] = "returned"
            entry["optional_outcome"] = "returned_artifact" if result is not None else "no_result"
        return result
    except BaseException as exc:
        entry.update(status="exception" if isinstance(exc, Exception) else "interrupted",
                     exception_type=type(exc).__module__ + "." + type(exc).__qualname__)
        raise


def _chart(mode: str, result: dict[str, Any], evidence_id: str, *, audit_entry=None) -> dict[str, Any] | None:
    # snapshot 的排名放在 result["reaches"] 里，不在 result["rows"] 里——
    # 只读 rows 会让快照题永远画不出图。
    rows = result.get("rows") or []
    if mode == "snapshot" and not rows:
        rows = result.get("reaches") or []
    if not rows:
        return None
    try:
        if mode in {"network_timeseries", "reach_timeseries", "node_timeseries", "gridpoint_timeseries"}:
            y_key = "nh_mean" if "nh_mean" in rows[0] else "nh_avg"
            figure = chart_builder.build_chart_figure(
                chart_type="line", data=rows, x="date", y=y_key,
                title=f"{result.get('reach') or (result.get('node') or {}).get('name') or '河网'} NH3-N时序",
                x_name="日期", y_name="NH3-N (mg/L)",
            )
        elif mode in {"reach_rank", "gridpoint_rank", "compare_reaches"}:
            x_key = "reach_name" if "reach_name" in rows[0] else "gridpoint_id"
            figure = chart_builder.build_chart_figure(
                chart_type="bar", data=rows, x=x_key, y="nh_mean",
                title="NH3-N对比", x_name="对象", y_name="NH3-N (mg/L)",
            )
        elif mode == "snapshot":
            # 全网快照是"某一天"的全网状态：按河段排名的条形图才是它该有的图，
            # 之前这里直接 return None，导致最常用的快照题一次图都没有。
            x_key = "reach_name" if "reach_name" in rows[0] else "gridpoint_id"
            target = str(result.get("date") or "")
            figure = chart_builder.build_chart_figure(
                chart_type="bar", data=rows, x=x_key, y="nh_mean",
                title=f"{target} 全网 NH3-N 河段排名" if target else "全网 NH3-N 河段排名",
                x_name="河段", y_name="NH3-N (mg/L)",
            )
        else:
            return None
    except Exception as exc:
        if audit_entry is not None:
            audit_entry.update(status="returned", optional_outcome="caught_exception",
                               exception_type=type(exc).__module__ + "." + type(exc).__qualname__)
        return None
    return {
        "id": f"F-{evidence_id}", "kind": "chart", "evidence_ids": [evidence_id],
        "generated_by": "series" if mode.endswith("_timeseries") else "ranking",
        "figure": figure,
    }


def _map_artifact(mode: str, result: dict[str, Any], evidence_id: str, *, audit_entry=None) -> dict[str, Any] | None:
    rows = result.get("rows") or result.get("reaches") or []
    focus_reaches: list[str] = []
    show_gridpoints = False

    if mode == "reach_timeseries" and result.get("reach"):
        focus_reaches = [str(result["reach"])]
    elif mode == "node_timeseries":
        gridpoint = result.get("nearest_gridpoint") or {}
        if gridpoint.get("reach_name"):
            focus_reaches = [str(gridpoint["reach_name"])]
            show_gridpoints = True
    elif mode == "gridpoint_timeseries":
        gridpoint = result.get("gridpoint") or {}
        if gridpoint.get("reach_name"):
            focus_reaches = [str(gridpoint["reach_name"])]
            show_gridpoints = True

    highlight_reaches = [
        str(row["reach_name"])
        for row in rows[:5]
        if row.get("reach_name")
    ]
    try:
        svg = network_map.render_network_svg(
            title="河网定位图",
            reaches=focus_reaches or None,
            context=bool(focus_reaches),
            show_gridpoints=show_gridpoints,
            highlight_reaches=highlight_reaches,
        )
    except Exception as exc:
        if audit_entry is not None:
            audit_entry.update(status="returned", optional_outcome="caught_exception",
                               exception_type=type(exc).__module__ + "." + type(exc).__qualname__)
        return None
    if focus_reaches:
        details = [
            detail
            for detail in (network_map.reach_detail(name) for name in focus_reaches)
            if detail
        ]
        map_summary = {
            "scope": "reaches",
            "reaches_drawn": [detail["reach"] for detail in details],
            "reach_details": details,
        }
    else:
        map_summary = {"scope": "network", **network_map.network_summary()}
    return {
        "id": f"M-{evidence_id}",
        "kind": "svg",
        "evidence_ids": [evidence_id],
        # 全网上下文图（没有聚焦河段）标记出来：前端不该把它挂在"某条河的证据"下面
        "generated_by": "network_context" if not focus_reaches else "reach_context",
        "svg": svg,
        "summary": map_summary,
    }


def snapshot_date_error(value):
    """Return a structured failure without guessing a date or querying data."""
    if not isinstance(value, str) or not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', value):
        return {'ok': False, 'error': 'invalid_snapshot_date',
                'message': '单日快照需要完整有效日期 YYYY-MM-DD；年月或年份不能代替单日日期。'}
    try:
        date.fromisoformat(value)
    except ValueError:
        return {'ok': False, 'error': 'invalid_snapshot_date',
                'message': '单日快照日期不存在，请核对日历日期。'}
    return None


def _river_service_audit(sink, label, function, *args, **kwargs):
    entry = {"layer": "river_service", "name": label, "arguments": copy.deepcopy(list(args)),
             "keyword_arguments": copy.deepcopy(kwargs), "status": "started", "exception_type": None}
    if sink is not None:
        sink.append(entry)
    try:
        result = function(*args, **kwargs)
        entry["status"] = "returned"
        return result
    except Exception as exc:
        entry.update(status="exception", exception_type=type(exc).__module__ + "." + type(exc).__qualname__)
        raise


def execute_task(task: dict[str, Any], index: int, *, audit_sink=None) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    mode = str(task.get("mode") or "").strip()
    start = str(task.get("start") or task.get("date") or "2021-01-02")
    end = str(task.get("end") or task.get("date") or "2023-12-01")
    if mode == "snapshot":
        # 模型漏传 date 时不能悄悄用默认值（mimo 就漏传过：问题问 2026-06-01，
        # 工具却返回 2023-12-01 的数据，模型于是把这份数据当成答案交了上去）。
        target_date = str(task.get("date") or "").strip()
        date_error = snapshot_date_error(task.get("date"))
        if date_error:
            result = {**date_error, "mode": "snapshot", "date": target_date,
                      "summary": None, "window": {"invalid_date": True}}
        elif not target_date:
            window = _river_service_audit(audit_sink, "river_service.evaluate_window", river_service.evaluate_window, start, end)
            result = {
                "mode": "snapshot", "date": "", "summary": None,
                "window": {**window, "missing_date": True},
            }
        else:
            result = _river_service_audit(audit_sink, "river_service.network_snapshot", river_service.network_snapshot, target_date)
    elif mode == "network_timeseries":
        result = _river_service_audit(audit_sink, "river_service.network_timeseries", river_service.network_timeseries, start, end)
    elif mode == "reach_timeseries":
        reach_arg = str(task.get("reach") or "").strip()
        # 用户常把数据库河段名写成“西虬江1号河段”；“河段/河道”是类别词，
        # 去掉它后仍交给同一严格别名解析器，不会改变序号或自动选择模糊候选。
        reach_arg = re.sub(r"(?:河段|河道)$", "", reach_arg).strip()
        if not reach_arg:
            # 漏传 reach 时旧代码会去查空字符串，顺手画一张空图。
            result = {
                "mode": "reach_timeseries", "ok": False, "rows": [],
                "resolution": {"ok": True, "query": "", "resolved": None, "match_count": 0},
            }
        else:
            result = _river_service_audit(audit_sink, "river_service.reach_timeseries", river_service.reach_timeseries, reach_arg, start, end)
    elif mode == "node_timeseries":
        result = _river_service_audit(audit_sink, "river_service.node_timeseries", river_service.node_timeseries, str(task.get("node") or ""), start, end)
    elif mode == "gridpoint_timeseries":
        result = _river_service_audit(audit_sink, "river_service.gridpoint_timeseries", river_service.gridpoint_timeseries, int(task.get("gridpoint_id")), start, end)
    elif mode == "reach_rank":
        result = _rank_with_comparison_coverage(task, start, end, audit_sink)
    elif mode == "gridpoint_rank":
        result = _river_service_audit(audit_sink, "river_service.rank_gridpoints", river_service.rank_gridpoints, start, end, int(task.get("limit") or 10), task.get("reach"))
    elif mode == "compare_reaches":
        result = _river_service_audit(audit_sink, "river_service.compare_reaches", river_service.compare_reaches, list(task.get("reaches") or []), start, end)
    else:
        result = {"mode": mode, "ok": False, "error": f"unsupported river mode: {mode}", "rows": []}

    evidence_id = f"N{index}"
    if mode == "reach_timeseries" and not str(task.get("reach") or "").strip():
        base_content = ("【缺少河名参数】调用 get_reach_timeseries 必须给出 reach。"
                        "请用问题里那条河的名字重新调用一次。")
    else:
        base_content = _summary(mode, result)
    uncertainty = _uncertainty_block(mode)
    # 把不确定性提示直接拼进工具返回文本：只放在 evidence 字段里，模型是看不到的。
    content = base_content
    # 没有数据/参数不对时不该给"作答要求"，否则模型会顺着这段要求去圆一个假答案。
    has_data = bool(result.get("rows") or result.get("summary")
                    or result.get("reaches") and result.get("mode") in {"snapshot", "compare_reaches"})
    no_data_reply = base_content.startswith(("【缺少日期参数】", "【数据超出覆盖范围】")) or "没有数据" in base_content[:40]
    if uncertainty["instruction"] and has_data and not no_data_reply:
        content = f"{base_content}\n\n{uncertainty['instruction']}"
    evidence = {
        "id": evidence_id,
        "type": "river_data",
        "mode": mode,
        "title": f"河网结构化查询：{mode}",
        "content": content,
        "query": task,
        "result": result,
        "source": {"database": "river_clean.db", "view": _source_view(mode)},
        "unit": "mg/L",
        "time_coverage": {"start": start, "end": end},
        "uncertainty": uncertainty,
    }
    artifacts: list[dict[str, Any]] = []
    chart = None if result.get("ok") is False else _artifact_helper_audit(audit_sink, "_chart", _chart, mode, result, evidence_id)
    if chart:
        artifacts.append(chart)
    network_map_artifact = None if result.get("ok") is False else _artifact_helper_audit(audit_sink, "_map_artifact", _map_artifact, mode, result, evidence_id)
    if network_map_artifact:
        artifacts.append(network_map_artifact)
    return evidence, artifacts


def _source_view(mode: str) -> str:
    if mode in {"snapshot", "network_timeseries"}:
        return "v_network_daily"
    if mode in {"reach_timeseries", "reach_rank", "compare_reaches"}:
        return "v_reach_daily"
    return "v_nh_daily"


def execute_tasks(tasks: list[dict[str, Any]]) -> dict[str, Any]:
    evidence: list[dict[str, Any]] = []
    artifacts: list[dict[str, Any]] = []
    for index, task in enumerate(tasks, 1):
        item, item_artifacts = execute_task(task, index)
        evidence.append(item)
        artifacts.extend(item_artifacts)
    return {"evidence": evidence, "artifacts": artifacts}
