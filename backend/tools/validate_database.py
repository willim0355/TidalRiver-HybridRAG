#!/usr/bin/env python3
"""Read-only structural check for a locally supplied study SQLite database.

Usage: python backend/tools/validate_database.py PATH_TO_STUDY_DB
Only schema names, date coverage, file size, and SHA-256 are reported; no data
rows are printed or modified.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
from pathlib import Path

REQUIRED_OBJECTS = {
    "table": {"reaches", "nodes", "gridpoints", "nh_daily", "metadata"},
    "view": {"v_nh_daily", "v_reach_daily", "v_network_daily"},
}
REQUIRED_COLUMNS = {
    "reaches": {"id", "name", "start_node", "end_node"},
    "nodes": {"id", "name"},
    "gridpoints": {"id", "reach_name"},
    "nh_daily": {"gridpoint_id", "date", "avg_value"},
    "metadata": {"key", "value"},
    "v_nh_daily": {"gridpoint_id", "date", "nh_avg"},
    "v_reach_daily": {"reach_name", "date", "nh_mean"},
    "v_network_daily": {"date", "nh_mean"},
}


def digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__.strip(), file=sys.stderr)
        return 2
    path = Path(sys.argv[1]).expanduser().resolve()
    if not path.is_file():
        print(json.dumps({"ok": False, "error": "database file not found"}, ensure_ascii=False))
        return 2
    con = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    try:
        objects = {(kind, name) for name, kind in con.execute(
            "SELECT name, type FROM sqlite_master WHERE type IN ('table','view')")}
        missing_objects = {kind: sorted(names - {n for t, n in objects if t == kind})
                           for kind, names in REQUIRED_OBJECTS.items()}
        missing_columns = {}
        for name, required in REQUIRED_COLUMNS.items():
            try:
                actual = {row[1] for row in con.execute(f'PRAGMA table_info("{name}")')}
            except sqlite3.DatabaseError:
                actual = set()
            if required - actual:
                missing_columns[name] = sorted(required - actual)
        coverage = None
        if not missing_columns.get("v_nh_daily"):
            coverage = con.execute("SELECT MIN(date), MAX(date), COUNT(*) FROM v_nh_daily").fetchone()
        result = {
            "ok": not any(missing_objects.values()) and not missing_columns,
            "sha256": digest(path), "bytes": path.stat().st_size,
            "objects_missing": missing_objects, "columns_missing": missing_columns,
            "v_nh_daily_coverage": ({"first_date": coverage[0], "last_date": coverage[1], "rows": coverage[2]}
                                     if coverage else None),
            "data_rows_printed": False,
        }
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result["ok"] else 1
    finally:
        con.close()


if __name__ == "__main__":
    raise SystemExit(main())
