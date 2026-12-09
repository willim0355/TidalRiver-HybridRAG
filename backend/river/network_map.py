# -*- coding: utf-8 -*-
"""River-network sketch renderer.

Draws the study-area river network directly from ``reach_coordinates`` in the
database and returns a self-contained SVG string. Coordinates are projected
metres (EPSG-like), so they are normalised to an SVG viewBox with a margin.

The output is a *schematic* (示意图): every reach becomes a polyline, reaches are
labelled, and the outer boundary reaches are drawn thicker. No basemap, no tiles.
"""
from __future__ import annotations

import html
import re
import sqlite3
from typing import Any, Optional

from core import config

# Rivers that belong to the outer boundary of the study area get extra weight.
BOUNDARY_REACHES = {"huangpujiang", "wusongjiang", "wenzaobang"}

# reaches.start_node / end_node 在导入阶段被 str() 写成了元组字符串，
# 形如 "'wenzaobang', 22840.0626342198"。解析成 "wenzaobang@22840.06"。
_ENDPOINT_RE = re.compile(
    r"^'\s*(?P<node>[^']+?)\s*'\s*,\s*(?P<chainage>[-+]?[\d.]+(?:[eE][-+]?\d+)?)\s*$"
)


def _node_label(value: Any) -> str:
    text = str(value or "").strip()
    m = _ENDPOINT_RE.match(text)
    if not m:
        return text
    try:
        chainage = float(m.group("chainage"))
    except ValueError:
        return text
    return f"{m.group('node')}@{chainage:.2f}"


def _connect() -> sqlite3.Connection:
    """Open the river database read-only (engine-level, ``mode=ro``)."""
    from pathlib import Path

    path = Path(config.DB_PATH).resolve()
    con = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, timeout=15)
    con.row_factory = sqlite3.Row
    return con


def load_geometry() -> dict[str, Any]:
    """Read reach polylines and node positions from the database."""
    con = _connect()
    try:
        rows = con.execute(
            "SELECT reach_name, seq, x, y FROM reach_coordinates "
            "ORDER BY reach_name, seq"
        ).fetchall()

        polylines: dict[str, list[tuple[float, float]]] = {}
        for r in rows:
            polylines.setdefault(r["reach_name"], []).append((r["x"], r["y"]))

        node_rows = con.execute(
            "SELECT name, x, y, type FROM nodes"
        ).fetchall()
        nodes = []
        for r in node_rows:
            # node.name embeds the owning reach and chainage, e.g. "'wenzaobang', 22840.06"
            raw = str(r["name"])
            label = raw.split(",")[0].strip().strip("'\"") if "," in raw else raw
            nodes.append({
                "label": label,
                "x": float(r["x"]),
                "y": float(r["y"]),
                "type": str(r["type"] or "Node"),
            })

        reach_rows = con.execute(
            "SELECT name, start_node, end_node, length_m, start_chainage, end_chainage "
            "FROM reaches"
        ).fetchall()
        reaches_meta = [
            {
                "name": r["name"],
                "start_node": r["start_node"],
                "end_node": r["end_node"],
                "length_m": r["length_m"],
                "start_chainage": r["start_chainage"],
                "end_chainage": r["end_chainage"],
            }
            for r in reach_rows
        ]

        grid_rows = con.execute(
            "SELECT COUNT(*) n FROM gridpoints"
        ).fetchone()

    finally:
        con.close()

    return {
        "polylines": polylines,
        "nodes": nodes,
        "reaches": reaches_meta,
        "gridpoint_count": grid_rows["n"] if grid_rows else 0,
    }


def render_network_svg(
    *,
    title: Optional[str] = None,
    width: int = 900,
    height: int = 760,
    label_reaches: bool = True,
    show_gridpoints: bool = False,
    highlight_reaches: Optional[list[str]] = None,
    reaches: Optional[list[str]] = None,
    context: bool = False,
) -> str:
    """Render the river network as a standalone SVG string.

    Args:
        reaches: When given, only these reaches are drawn and the canvas is
            zoomed to their own extent (single-reach / sub-network view). When
            empty, the whole study area is drawn.
        context: With ``reaches`` set, also draw the remaining reaches faintly
            as grey context so the target is spatially locatable.
        highlight_reaches: Reaches drawn in red (emphasis, no zoom change).
    """
    geo = load_geometry()
    all_polylines = geo["polylines"]

    if not all_polylines:
        return (
            '<svg xmlns="http://www.w3.org/2000/svg" width="600" height="120">'
            '<text x="10" y="40" fill="#f88">river_network: no geometry found</text></svg>'
        )

    # Resolve a requested subset against the available reach names (case-tolerant).
    canonical = {name.lower(): name for name in all_polylines}
    requested = [r.strip().lower() for r in (reaches or []) if str(r).strip()]
    target_names = [canonical[r] for r in requested if r in canonical]
    unknown = [r for r in requested if r not in canonical]

    if requested and not target_names:
        # Nothing matched: fall back to the full network rather than an empty canvas.
        target_names = []
    focus_mode = bool(target_names)
    polylines = (
        {n: all_polylines[n] for n in target_names} if focus_mode else all_polylines
    )

    highlight = {n.lower() for n in (highlight_reaches or [])}

    # ---- bounding box: focus on the subset, otherwise the whole network ----
    xs = [p[0] for pts in polylines.values() for p in pts]
    ys = [p[1] for pts in polylines.values() for p in pts]
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    span_x = max(max_x - min_x, 1.0)
    span_y = max(max_y - min_y, 1.0)

    pad_top = 46 if title else 16
    pad = 28
    inner_w = width - 2 * pad
    inner_h = height - pad_top - pad

    # uniform scale keeps the network shape undistorted
    scale = min(inner_w / span_x, inner_h / span_y)
    offset_x = pad + (inner_w - span_x * scale) / 2
    offset_y = pad_top + (inner_h - span_y * scale) / 2

    def to_svg(x: float, y: float) -> tuple[float, float]:
        sx = offset_x + (x - min_x) * scale
        # SVG y grows downward, projected y grows upward -> flip
        sy = offset_y + (max_y - y) * scale
        return round(sx, 2), round(sy, 2)

    parts: list[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" font-family="Segoe UI, Arial, sans-serif">',
        '<rect width="100%" height="100%" fill="#f7f9fb"/>',
        "<style>"
        ".reach{fill:none;stroke-linecap:round;stroke-linejoin:round}"
        ".lbl{font-size:8.5px;fill:#46536b;paint-order:stroke;"
        "stroke:#f7f9fb;stroke-width:2.2px;stroke-linejoin:round}"
        ".boundary-lbl{font-size:10px;font-weight:600;fill:#1f3a63}"
        "</style>",
    ]

    if title:
        parts.append(
            f'<text x="{width/2}" y="26" text-anchor="middle" '
            f'font-size="15" font-weight="600" fill="#1f2937">'
            f"{html.escape(title)}</text>"
        )

    # ---- optional grey context: the rest of the network, unscaled but visible ----
    if focus_mode and context:
        for name in sorted(all_polylines):
            if name in polylines:
                continue
            pts = all_polylines[name]
            if len(pts) < 2:
                continue
            coords = " ".join(f"{sx},{sy}" for sx, sy in (to_svg(x, y) for x, y in pts))
            parts.append(
                f'<polyline class="reach" points="{coords}" stroke="#c8d2dd" '
                f'stroke-width="1" opacity="0.8"><title>{html.escape(name)}</title></polyline>'
            )

    # ---- draw reaches ----
    label_anchors: list[tuple[str, float, float, bool]] = []

    for name in sorted(polylines):
        pts = polylines[name]
        if len(pts) < 2:
            continue
        coords = " ".join(f"{sx},{sy}" for sx, sy in (to_svg(x, y) for x, y in pts))
        is_boundary = name.lower() in BOUNDARY_REACHES
        is_highlight = name.lower() in highlight

        if is_highlight and not focus_mode:
            stroke, sw, opacity = "#d94f4f", 3.4, 1.0
        elif focus_mode:
            # a focused reach is the subject: draw it prominently
            stroke, sw, opacity = "#1f63c9", 3.0, 1.0
        elif is_boundary:
            stroke, sw, opacity = "#2f6fb5", 2.6, 0.95
        else:
            stroke, sw, opacity = "#5b7fa6", 1.6, 0.9

        parts.append(
            f'<polyline class="reach" points="{coords}" stroke="{stroke}" '
            f'stroke-width="{sw}" opacity="{opacity}"><title>{html.escape(name)}</title></polyline>'
        )

        # label at the polyline midpoint
        mid = pts[len(pts) // 2]
        lx, ly = to_svg(*mid)
        label_anchors.append((name, lx, ly, is_boundary or focus_mode))

    # ---- gridpoints (optional, limited to the drawn reaches in focus mode) ----
    if show_gridpoints:
        con = _connect()
        try:
            if focus_mode:
                placeholders = ",".join("?" * len(target_names))
                rows = con.execute(
                    f"SELECT x, y FROM gridpoints WHERE reach_name IN ({placeholders})",
                    target_names,
                )
            else:
                rows = con.execute("SELECT x, y FROM gridpoints")
            radius = 2.0 if focus_mode else 1.1
            for r in rows:
                gx, gy = to_svg(float(r["x"]), float(r["y"]))
                parts.append(
                    f'<circle cx="{gx}" cy="{gy}" r="{radius}" fill="#e0733c" opacity="0.65"/>'
                )
        finally:
            con.close()

    # ---- labels (drawn last so they sit above lines) ----
    if label_reaches:
        placed: list[tuple[float, float]] = []
        for name, lx, ly, is_boundary in label_anchors:
            if any((lx - px) ** 2 + (ly - py) ** 2 < 26 ** 2 for px, py in placed):
                continue
            placed.append((lx, ly))
            cls = "lbl boundary-lbl" if is_boundary else "lbl"
            parts.append(
                f'<text class="{cls}" x="{lx:.1f}" y="{ly:.1f}">{html.escape(name)}</text>'
            )

    # ---- legend ----
    if focus_mode:
        geo_bits = [f"scope: {', '.join(target_names)}"]
    else:
        geo_bits = [
            f"{len(polylines)} river reaches",
            f"{len(geo['nodes'])} nodes",
            f"{geo['gridpoint_count']:,} monitoring points",
        ]
    if unknown:
        geo_bits.append(f"unknown: {', '.join(unknown)}")
    parts.append(
        f'<text x="{pad}" y="{height - 10}" font-size="10" fill="#78859b">'
        f"{html.escape(' · '.join(geo_bits))}</text>"
    )

    parts.append("</svg>")
    return "".join(parts)


def reach_detail(reach_name: str) -> Optional[dict[str, Any]]:
    """Database facts for a single reach (used in focused drawings)."""
    con = _connect()
    con.row_factory = sqlite3.Row
    try:
        row = con.execute(
            "SELECT name, start_node, end_node, length_m, start_chainage, end_chainage "
            "FROM reaches WHERE lower(name) = ?",
            (reach_name.lower(),),
        ).fetchone()
        if row is None:
            return None
        pts = con.execute(
            "SELECT COUNT(*) c, MIN(x) x0, MAX(x) x1, MIN(y) y0, MAX(y) y1 "
            "FROM reach_coordinates WHERE reach_name = ?",
            (row["name"],),
        ).fetchone()
        gps = con.execute(
            "SELECT COUNT(*) c, MIN(chainage) c0, MAX(chainage) c1 "
            "FROM gridpoints WHERE reach_name = ?",
            (row["name"],),
        ).fetchone()
    finally:
        con.close()

    return {
        "reach": row["name"],
        "length_km": round((row["length_m"] or 0) / 1000.0, 2),
        # 库里这一列存的是 "('wenzaobang', 22840.06)" 这样的元组字符串，
        # 原样透出会漏到前端图注里（实测出现过）。这里统一解析成 "name@chainage"。
        "start_node": _node_label(row["start_node"]),
        "end_node": _node_label(row["end_node"]),
        "chainage_range": [row["start_chainage"], row["end_chainage"]],
        "coordinate_points": pts["c"] if pts else 0,
        "extent": {
            "x": [pts["x0"], pts["x1"]] if pts else None,
            "y": [pts["y0"], pts["y1"]] if pts else None,
        },
        "gridpoint_count": gps["c"] if gps else 0,
        "gridpoint_chainage": [gps["c0"], gps["c1"]] if gps else None,
    }


def list_reach_names() -> list[str]:
    """All reach identifiers, for discovery before drawing."""
    con = _connect()
    try:
        rows = con.execute("SELECT name FROM reaches ORDER BY name").fetchall()
    finally:
        con.close()
    return [r["name"] for r in rows]


def network_summary() -> dict[str, Any]:
    """Structural facts about the network, read straight from the database."""
    con = _connect()
    try:
        reaches = con.execute("SELECT COUNT(*) c FROM reaches").fetchone()["c"]
        nodes = con.execute("SELECT COUNT(*) c FROM nodes").fetchone()["c"]
        gridpoints = con.execute("SELECT COUNT(*) c FROM gridpoints").fetchone()["c"]
        coords = con.execute("SELECT COUNT(*) c FROM reach_coordinates").fetchone()["c"]
        extent = con.execute(
            "SELECT MIN(x) x0, MAX(x) x1, MIN(y) y0, MAX(y) y1 FROM reach_coordinates"
        ).fetchone()
        total_len = con.execute("SELECT SUM(length_m) s FROM reaches").fetchone()["s"]
    finally:
        con.close()

    return {
        "reach_count": reaches,
        "node_count": nodes,
        "gridpoint_count": gridpoints,
        "coordinate_count": coords,
        "total_length_km": round((total_len or 0) / 1000.0, 2),
        "extent": {"x": [extent["x0"], extent["x1"]], "y": [extent["y0"], extent["y1"]]},
    }
