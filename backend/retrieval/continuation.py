"""Recover a bounded next-chunk sentence from the same indexed section."""
from __future__ import annotations

import re
from . import embedding


def expand_incomplete_sources(sources: list[dict]) -> tuple[list[dict], dict]:
    pending = {}
    for source in sources:
        text = str(source.get("text") or "")
        tail = text.rstrip().rstrip('”’\"\'）)]$').rstrip()
        match = re.fullmatch(r"(.+)#c(\d+)", str(source.get("chunk_id") or ""))
        if not tail or tail[-1] in "。！？；.!?;" or not match:
            continue
        prefix, number = match.groups()
        pending[source["chunk_id"]] = f"{prefix}#c{int(number)+1:0{len(number)}d}"
    if not pending:
        return sources, {"requested": 0, "expanded": 0}
    try:
        result = embedding.get_collection(create=False).get(
            ids=list(dict.fromkeys(pending.values())), include=["documents", "metadatas"])
    except Exception as exc:
        return sources, {"requested": len(pending), "expanded": 0,
                         "error": f"{type(exc).__name__}: {exc}"}
    rows = {cid: (text or "", md or {}) for cid, text, md in zip(
        result.get("ids") or [], result.get("documents") or [],
        result.get("metadatas") or [])}
    expanded = []
    count = 0
    for source in sources:
        cid = source.get("chunk_id", "")
        next_id = pending.get(cid)
        if next_id not in rows:
            expanded.append(source)
            continue
        text, md = rows[next_id]
        # An adjacent ID is insufficient: verify document and section identity.
        if (not source.get("source_file") or md.get("source_file") != source["source_file"]
                or md.get("heading_path", "") != source.get("heading_path", "")):
            expanded.append(source)
            continue
        original = source["text"]
        # The index prepends a repeated heading to every chunk. Exclude this
        # generated prefix before matching overlap, retaining original offsets.
        header = re.match(r"【[^\n]*】\n", text)
        prefix_len = header.end() if header else 0
        text = text[prefix_len:]
        overlap = 0
        for size in range(min(len(original), len(text)), 0, -1):
            if original.endswith(text[:size]):
                overlap = size
                break
        rest = text[overlap:]
        # A single continuation sentence is bounded to the next chunk. Refuse
        # pathological unpunctuated blocks instead of silently slicing a fact.
        sentence = re.search(r"[。！？；!?;]|\.(?!\d)", rest)
        end = sentence.end() if sentence else len(rest)
        if not rest[:end].strip() or end > 1800:
            expanded.append(source)
            continue
        extension = rest[:end]
        separator = "" if overlap else "\n"
        merged_start = len(original) + len(separator)
        expanded.append({**source, "text": original + separator + extension,
                         "context_segments": [
                             {"chunk_id": cid, "source_range": [0, len(original)],
                              "merged_range": [0, len(original)]},
                             {"chunk_id": next_id, "source_range": [prefix_len + overlap, prefix_len + overlap + end],
                              "merged_range": [merged_start, merged_start + end]},
                         ]})
        count += 1
    return expanded, {"requested": len(pending), "expanded": count}
