# -*- coding: utf-8 -*-
"""Trusted project CLI used by the restricted terminal tool."""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

from core import config
from retrieval import documents
from retrieval import embedding
from retrieval import figures


def _print(payload: Any, as_json: bool) -> None:
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    elif isinstance(payload, str):
        print(payload)
    else:
        print(json.dumps(payload, ensure_ascii=False, indent=2))


def stats_payload() -> dict:
    index = embedding.collection_stats()
    docs = documents.list_documents()
    manifest = documents._load_manifest()
    described = figures.load_done()
    return {
        "documents": len(docs),
        "indexed_chunks": index.get("count", 0),
        "uploaded_documents": sum(1 for doc in docs if doc["source_file"] in manifest),
        "figures_total": sum(int(doc.get("images", 0)) for doc in docs),
        "figures_described": len(described),
        "collection": index.get("name"),
        "vector_store": index.get("dir"),
        "embedding_model": config.EMBED_MODEL,
        "embedding_dimension": config.EMBED_DIM,
        "corpus_ready": config.corpus_ready(),
    }


def documents_payload(args: argparse.Namespace) -> dict:
    rows = documents.list_documents()
    manifest = documents._load_manifest()
    for row in rows:
        row["origin"] = "uploaded" if row["source_file"] in manifest else "corpus"
    if args.query:
        needle = args.query.casefold()
        rows = [
            row for row in rows
            if needle in str(row.get("doc_title", "")).casefold()
            or needle in str(row.get("source_file", "")).casefold()
        ]
    if args.origin != "all":
        rows = [row for row in rows if row.get("origin") == args.origin]
    reverse = args.order == "desc"
    key_name = args.sort_by
    rows.sort(key=lambda row: row.get(key_name, 0) if key_name != "title" else row.get("doc_title", ""), reverse=reverse)
    rows = rows[: args.limit]
    return {"total": len(rows), "documents": rows}


def document_payload(args: argparse.Namespace) -> dict:
    if not args.source_file or any(token in args.source_file for token in ("..", "/", "\\")):
        raise ValueError("source_file 必须是语料库中的文档标识，不能包含路径")
    payload = documents.get_document(args.source_file)
    if payload is None:
        raise FileNotFoundError(f"文档不存在: {args.source_file}")
    payload["indexed_chunks"] = embedding.count_by_source(args.source_file)
    payload["origin"] = "uploaded" if documents.is_uploaded(args.source_file) else "corpus"
    if not args.include_chunks:
        payload.pop("chunks", None)
    return payload


def aggregate_payload(args: argparse.Namespace) -> dict:
    rows = embedding.all_documents()
    grouped: dict[str, dict[str, float]] = defaultdict(lambda: {"count": 0, "images": 0})
    for row in rows:
        metadata = row.get("metadata") or {}
        key = str(metadata.get(args.group_by) or "未标记")
        grouped[key]["count"] += 1
        grouped[key]["images"] += int(metadata.get("n_images") or 0)
    items = [
        {"key": key, "count": int(values["count"]), "images": int(values["images"])}
        for key, values in grouped.items()
    ]
    metric = args.metric
    items.sort(key=lambda item: item.get(metric, 0), reverse=args.order == "desc")
    return {"group_by": args.group_by, "metric": metric, "total_groups": len(items), "items": items[: args.limit]}


def health_payload() -> dict:
    return {
        "status": "ok",
        "embedding": embedding.check_embedding_service(),
        "index": embedding.collection_stats(),
        "config": config.summary(),
    }


def logs_payload(args: argparse.Namespace) -> dict:
    root = config.PROJECT_DIR / ".run"
    allowed = {
        "backend": [root / "backend.out.log", root / "backend.err.log"],
        "frontend": [root / "frontend.out.log", root / "frontend.err.log"],
    }
    output = []
    for path in allowed[args.service]:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines() if path.exists() else []
        output.append({"file": path.name, "lines": lines[-args.lines:]})
    return {"service": args.service, "logs": output}


def selftest_payload() -> dict:
    proc = subprocess.run(
        [sys.executable, "-X", "utf8", "selftest.py"],
        cwd=config.BASE_DIR,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        shell=False,
    )
    return {
        "exit_code": proc.returncode,
        "passed": proc.returncode == 0,
        "stdout": proc.stdout[-20000:],
        "stderr": proc.stderr[-10000:],
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="TidalRiver-HybridRAG 只读管理 CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    stats = sub.add_parser("stats")
    stats.add_argument("--json", action="store_true")

    docs = sub.add_parser("documents")
    docs.add_argument("--query", default="")
    docs.add_argument("--origin", choices=("all", "corpus", "uploaded"), default="all")
    docs.add_argument("--sort-by", choices=("title", "chunks", "images", "modified"), default="title")
    docs.add_argument("--order", choices=("asc", "desc"), default="asc")
    docs.add_argument("--limit", type=int, default=20, choices=range(1, 101))
    docs.add_argument("--json", action="store_true")

    doc = sub.add_parser("document")
    doc.add_argument("source_file")
    doc.add_argument("--include-chunks", action="store_true")
    doc.add_argument("--json", action="store_true")

    aggregate = sub.add_parser("aggregate")
    aggregate.add_argument("--group-by", choices=("source_file", "doc_title", "chunk_type"), default="source_file")
    aggregate.add_argument("--metric", choices=("count", "images"), default="count")
    aggregate.add_argument("--order", choices=("asc", "desc"), default="desc")
    aggregate.add_argument("--limit", type=int, default=10, choices=range(1, 101))
    aggregate.add_argument("--json", action="store_true")

    health = sub.add_parser("health")
    health.add_argument("--json", action="store_true")

    logs = sub.add_parser("logs")
    logs.add_argument("--service", choices=("backend", "frontend"), default="backend")
    logs.add_argument("--lines", type=int, default=100, choices=range(1, 501))
    logs.add_argument("--json", action="store_true")

    selftest = sub.add_parser("selftest")
    selftest.add_argument("--json", action="store_true")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    handlers = {
        "stats": lambda: stats_payload(),
        "documents": lambda: documents_payload(args),
        "document": lambda: document_payload(args),
        "aggregate": lambda: aggregate_payload(args),
        "health": lambda: health_payload(),
        "logs": lambda: logs_payload(args),
        "selftest": selftest_payload,
    }
    try:
        payload = handlers[args.command]()
        _print({"ok": True, "command": args.command, "data": payload}, args.json)
        if args.command == "selftest" and not payload.get("passed"):
            return 1
        return 0
    except Exception as exc:
        _print({"ok": False, "command": args.command, "error": str(exc)}, getattr(args, "json", False))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
