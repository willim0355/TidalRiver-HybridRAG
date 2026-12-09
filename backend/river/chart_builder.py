# -*- coding: utf-8 -*-
"""Unified figure builders.

Two figure kinds share one delivery path to the UI:

- ``svg``  - server-rendered river-network sketch (network_map.py)
- ``chart`` - ECharts option built from data the model passes in

Both are emitted as ``figure`` events, so the terminal renders them identically.
"""
from __future__ import annotations

import math
from typing import Any, Iterable, Optional

SUPPORTED_CHART_TYPES = (
    "line",
    "spline",
    "bar",
    "hbar",
    "scatter",
    "pie",
    "area",
    "heatmap",
    "boxplot",
)

# Keeps payloads small enough to survive deepagents' large-result offloading.
MAX_POINTS_PER_SERIES = 800

PALETTE = [
    "#1f63c9",
    "#d94f4f",
    "#2f9e6b",
    "#e08b1f",
    "#8b5cf6",
    "#0ea5e9",
    "#c2410c",
    "#64748b",
]


class ChartSpecError(ValueError):
    """Raised when the requested chart spec cannot be rendered."""


def _as_number(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return None if (isinstance(value, float) and math.isnan(value)) else float(value)
    try:
        text = str(value).strip()
        return None if text == "" else float(text)
    except (TypeError, ValueError):
        return None


def _downsample(rows: list[Any], limit: int = MAX_POINTS_PER_SERIES) -> list[Any]:
    """Evenly thin a long series so the browser stays responsive."""
    if len(rows) <= limit:
        return rows
    step = len(rows) / float(limit)
    picked = [rows[min(int(i * step), len(rows) - 1)] for i in range(limit)]
    if picked[-1] is not rows[-1]:
        picked[-1] = rows[-1]
    return picked


def build_chart_figure(
    *,
    chart_type: str,
    title: str = "",
    x: Optional[str] = None,
    y: Optional[Iterable[str] | str] = None,
    data: Any = None,
    labels: Optional[Iterable[str]] = None,
    series: Optional[Iterable[dict[str, Any]]] = None,
    x_name: str = "",
    y_name: str = "",
    stacked: bool = False,
    horizontal: Optional[bool] = None,
) -> dict[str, Any]:
    """Build an ECharts-option figure payload from tabular/model data.

    ``data`` is a list of row dicts (most common) or a list of lists. When rows
    are dicts, ``x`` names the category/value key and ``y`` names one or more
    numeric keys. ``series`` may be given directly instead:

        series = [{"name": "taopuhe", "data": [[x1, y1], [x2, y2]]}, ...]
    """
    ct = (chart_type or "line").strip().lower()
    if ct not in SUPPORTED_CHART_TYPES:
        raise ChartSpecError(
            f"unsupported chart_type '{chart_type}'. "
            f"Supported: {', '.join(SUPPORTED_CHART_TYPES)}"
        )

    # ---- series-only input (fully explicit) ----
    if series:
        built = _build_from_series(ct, list(series))
        return _wrap(ct, title, built, x_name, y_name, stacked, horizontal)

    if data is None:
        raise ChartSpecError("either `data` or `series` must be provided")

    rows = list(data)
    if not rows:
        raise ChartSpecError("`data` is empty")
    if not isinstance(rows[0], (dict, list, tuple)):
        raise ChartSpecError("`data` must be a list of objects or lists")

    # ---- normalise to list-of-dicts ----
    if isinstance(rows[0], (list, tuple)):
        if not labels:
            raise ChartSpecError("with list rows, `labels` is required to name the columns")
        columns = list(labels)
        rows = [dict(zip(columns, r)) for r in rows]

    rows = _downsample(rows)
    keys = list(rows[0].keys())

    if ct == "pie":
        return _wrap(ct, title, _build_pie(rows, x, y, keys), x_name, y_name, stacked, horizontal)
    if ct == "heatmap":
        return _wrap(ct, title, _build_heatmap(rows, x, y, keys), x_name, y_name, stacked, horizontal)
    if ct == "boxplot":
        return _wrap(ct, title, _build_boxplot(rows, x, y, keys), x_name, y_name, stacked, horizontal)

    x_key = x or keys[0]
    if x_key not in keys:
        raise ChartSpecError(f"x key '{x_key}' not found in data columns {keys}")

    y_keys = _resolve_y_keys(y, keys, x_key)
    is_horizontal = horizontal if horizontal is not None else ct == "hbar"

    categories = [str(row.get(x_key, "")) for row in rows]
    series_list = []
    for index, key in enumerate(y_keys):
        values = [_as_number(row.get(key)) for row in rows]
        series_list.append({
            "name": key,
            "color": PALETTE[index % len(PALETTE)],
            "values": values,
        })

    built = {
        "categories": categories,
        "series": series_list,
        "xKey": x_key,
        "yKeys": y_keys,
        "horizontal": is_horizontal,
    }
    return _wrap(ct, title, built, x_name, y_name, stacked, horizontal)


def _resolve_y_keys(y: Any, keys: list[str], x_key: str) -> list[str]:
    if y:
        wanted = [y] if isinstance(y, str) else list(y)
        missing = [k for k in wanted if k not in keys]
        if missing:
            raise ChartSpecError(f"y key(s) {missing} not found in data columns {keys}")
        return wanted
    numeric = [
        k for k in keys
        if k != x_key and any(_as_number(r.get(k)) is not None for r in [{}]) is not False
    ]
    # fall back to every non-x key that looks numeric somewhere in the data
    numeric = [k for k in keys if k != x_key]
    if not numeric:
        raise ChartSpecError("no numeric y column found; pass `y` explicitly")
    return numeric


def _build_pie(rows: list[dict], x: Any, y: Any, keys: list[str]) -> dict[str, Any]:
    name_key = x or keys[0]
    value_key = (y if isinstance(y, str) else (y[0] if y else None)) or (
        keys[1] if len(keys) > 1 else keys[0]
    )
    items = []
    for row in rows:
        value = _as_number(row.get(value_key))
        if value is None:
            continue
        items.append({"name": str(row.get(name_key, "")), "value": value})
    if not items:
        raise ChartSpecError(f"no numeric values in column '{value_key}' for pie chart")
    return {"items": items, "nameKey": name_key, "valueKey": value_key}


def _build_heatmap(rows: list[dict], x: Any, y: Any, keys: list[str]) -> dict[str, Any]:
    if not x or not y:
        raise ChartSpecError("heatmap requires `x` and `y` column names")
    if x not in keys or y not in keys:
        raise ChartSpecError(f"heatmap columns must be among {keys}")
    xs = sorted({str(r.get(x, "")) for r in rows})
    ys = sorted({str(r.get(y, "")) for r in rows})
    xi = {v: i for i, v in enumerate(xs)}
    yi = {v: i for i, v in enumerate(ys)}
    value_key = None
    for key in keys:
        if key not in (x, y) and any(_as_number(r.get(key)) is not None for r in rows):
            value_key = key
            break
    if value_key is None:
        raise ChartSpecError("heatmap needs a third numeric column besides x and y")
    points = []
    for row in rows:
        v = _as_number(row.get(value_key))
        if v is None:
            continue
        points.append([xi[str(row.get(x, ""))], yi[str(row.get(y, ""))], v])
    return {"xs": xs, "ys": ys, "points": points, "valueKey": value_key}


def _build_boxplot(rows: list[dict], x: Any, y: Any, keys: list[str]) -> dict[str, Any]:
    x_key = x or keys[0]
    y_key = (y if isinstance(y, str) else (y[0] if y else None)) or (
        keys[1] if len(keys) > 1 else keys[0]
    )
    grouped: dict[str, list[float]] = {}
    for row in rows:
        v = _as_number(row.get(y_key))
        if v is None:
            continue
        grouped.setdefault(str(row.get(x_key, "")), []).append(v)
    if not grouped:
        raise ChartSpecError("no numeric values for boxplot")
    cats, boxes = [], []
    for cat, values in grouped.items():
        values.sort()
        cats.append(cat)
        boxes.append(_five_number_summary(values))
    return {"categories": cats, "boxes": boxes, "yKey": y_key}


def _five_number_summary(values: list[float]) -> list[float]:
    def quantile(p: float) -> float:
        if len(values) == 1:
            return values[0]
        pos = (len(values) - 1) * p
        low = int(math.floor(pos))
        high = int(math.ceil(pos))
        if low == high:
            return values[low]
        return values[low] + (values[high] - values[low]) * (pos - low)

    return [
        round(values[0], 4),
        round(quantile(0.25), 4),
        round(quantile(0.5), 4),
        round(quantile(0.75), 4),
        round(values[-1], 4),
    ]


def _build_from_series(ct: str, raw_series: list[dict[str, Any]]) -> dict[str, Any]:
    out = []
    for index, item in enumerate(raw_series):
        points = item.get("data") or []
        if ct in ("scatter",):
            pairs = [[_as_number(p[0]) if isinstance(p, (list, tuple)) else _as_number(p),
                      _as_number(p[1]) if isinstance(p, (list, tuple)) and len(p) > 1 else None]
                     for p in points]
            pairs = [p for p in pairs if p[0] is not None and p[1] is not None]
            out.append({"name": item.get("name") or f"series{index}", "pairs": pairs,
                        "color": item.get("color") or PALETTE[index % len(PALETTE)]})
        elif ct == "pie":
            items = [{"name": str(p.get("name")), "value": _as_number(p.get("value"))}
                     for p in points if isinstance(p, dict)]
            return {"items": [i for i in items if i["value"] is not None]}
        else:
            values = [_as_number(p) for p in points]
            out.append({"name": item.get("name") or f"series{index}", "values": values,
                        "color": item.get("color") or PALETTE[index % len(PALETTE)]})
    if not out:
        raise ChartSpecError("`series` was provided but contained no usable data")
    return {"series": out, "categories": None}


def _wrap(
    chart_type: str,
    title: str,
    built: dict[str, Any],
    x_name: str,
    y_name: str,
    stacked: bool,
    horizontal: Optional[bool],
) -> dict[str, Any]:
    return {
        "kind": "chart",
        "chart_type": chart_type,
        "title": title or "",
        "x_name": x_name or "",
        "y_name": y_name or "",
        "stacked": bool(stacked),
        "horizontal": bool(horizontal) if horizontal is not None else chart_type == "hbar",
        "series": built.get("series") or [],
        "categories": built.get("categories"),
        "items": built.get("items"),
        "xs": built.get("xs"),
        "ys": built.get("ys"),
        "points": built.get("points"),
        "boxes": built.get("boxes"),
        "columns": built.get("columns"),
    }


def summarize_figure(figure: dict[str, Any]) -> dict[str, Any]:
    """Compact facts about a chart, so the model can describe what it drew."""
    kind = figure.get("kind")
    if kind == "svg":
        return {"kind": "svg", **(figure.get("summary") or {})}

    ct = figure.get("chart_type")
    series = figure.get("series") or []
    info: dict[str, Any] = {"kind": "chart", "chart_type": ct, "title": figure.get("title")}
    if series:
        info["series_count"] = len(series)
        info["series_names"] = [s.get("name") for s in series]
        lengths = [len(s.get("values") or s.get("pairs") or []) for s in series]
        info["points"] = sum(lengths)
    if figure.get("items"):
        info["slices"] = len(figure["items"])
    if figure.get("points") and figure.get("xs"):
        info["cells"] = len(figure["points"])
        info["x_labels"] = figure["xs"][:8]
        info["y_labels"] = figure["ys"][:8]
    if figure.get("boxes"):
        info["groups"] = len(figure["boxes"])
    if figure.get("categories"):
        cats = figure["categories"]
        info["categories"] = len(cats)
        info["range"] = [cats[0], cats[-1]] if cats else None
    return info
