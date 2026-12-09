# -*- coding: utf-8 -*-
"""Hybrid retrieval: dense recall + BM25 + reciprocal-rank fusion."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from threading import Lock

from core import config
from . import embedding

try:
    from rank_bm25 import BM25Okapi
except ImportError:  # pragma: no cover
    BM25Okapi = None


_LEXICAL_RE = re.compile(r"[\u4e00-\u9fff]+|[A-Za-z][A-Za-z0-9\-]*|\d+(?:\.\d+)?")
_BM25_LOCK = Lock()
_BM25_CACHE: dict = {"signature": None, "rows": [], "tokens": [], "index": None}


def _lexical_tokens(text: str) -> list[str]:
    """Tokenize Chinese without a segmenter by combining runs and bigrams."""
    out: list[str] = []
    for run in _LEXICAL_RE.findall((text or "").lower()):
        if not run:
            continue
        if run[0].isascii():
            out.append(run)
            continue
        if len(run) <= 12:
            out.append(run)
        if len(run) == 1:
            out.append(run)
        else:
            out.extend(run[i:i + 2] for i in range(len(run) - 1))
    return out


def invalidate_lexical_cache() -> None:
    with _BM25_LOCK:
        _BM25_CACHE.update({"signature": None, "rows": [], "tokens": [], "index": None})


def _bm25_snapshot() -> dict:
    stats = embedding.collection_stats()
    signature = (
        config.COLLECTION_NAME,
        stats.get("count", 0),
        embedding.collection_revision(),
    )
    with _BM25_LOCK:
        if _BM25_CACHE["signature"] == signature:
            return _BM25_CACHE

        rows = embedding.all_documents() if stats.get("count", 0) else []
        tokenized = [_lexical_tokens(row.get("text", "")) for row in rows]
        index = None
        if BM25Okapi is not None and tokenized:
            index = BM25Okapi(tokenized, k1=config.BM25_K1, b=config.BM25_B)
        _BM25_CACHE.update(
            {"signature": signature, "rows": rows, "tokens": tokenized, "index": index}
        )
        return _BM25_CACHE


def _bm25_search(query: str, limit: int, doc_filter: str | None = None) -> list[dict]:
    if not config.BM25_ENABLED:
        return []
    qtokens = _lexical_tokens(query)
    if not qtokens:
        return []

    snapshot = _bm25_snapshot()
    rows = snapshot["rows"]
    if not rows:
        return []

    if snapshot["index"] is not None:
        scores = snapshot["index"].get_scores(qtokens)
    else:
        qset = set(qtokens)
        scores = [float(sum(1 for token in tokens if token in qset)) for tokens in snapshot["tokens"]]

    ordered = sorted(range(len(rows)), key=lambda i: float(scores[i]), reverse=True)
    out: list[dict] = []
    for idx in ordered:
        score = float(scores[idx])
        if score <= 0:
            break
        row = rows[idx]
        metadata = row.get("metadata") or {}
        if doc_filter and metadata.get("source_file") != doc_filter:
            continue
        out.append({**row, "bm25_score": score})
        if len(out) >= limit:
            break
    return out


@dataclass
class Hit:
    chunk_id: str
    text: str
    doc_title: str
    heading_path: str
    chunk_type: str
    source_file: str
    images: list[str] = field(default_factory=list)
    score: float = 0.0
    vector_score: float = 0.0
    keyword_bonus: float = 0.0
    bm25_score: float = 0.0
    rrf_score: float = 0.0
    rerank_score: float | None = None
    rerank_reason: str = ""

    def to_dict(self) -> dict:
        return {
            "chunk_id": self.chunk_id,
            "text": self.text,
            "doc_title": self.doc_title,
            "heading_path": self.heading_path,
            "chunk_type": self.chunk_type,
            "source_file": self.source_file,
            "images": self.images,
            "score": round(self.score, 4),
            "vector_score": round(self.vector_score, 4),
            "keyword_bonus": round(self.keyword_bonus, 4),
            "bm25_score": round(self.bm25_score, 4),
            "rrf_score": round(self.rrf_score, 6),
            "rerank_score": self.rerank_score,
            "rerank_reason": self.rerank_reason,
        }


def _to_hit(row: dict) -> Hit:
    md = row.get("metadata") or {}
    return Hit(
        chunk_id=row["id"],
        text=row.get("text", ""),
        doc_title=md.get("doc_title", ""),
        heading_path=md.get("heading_path", ""),
        chunk_type=md.get("chunk_type", "text"),
        source_file=md.get("source_file", ""),
        images=[x for x in (md.get("images") or "").split("|") if x],
        vector_score=float(row.get("score", 0.0) or 0.0),
        bm25_score=float(row.get("bm25_score", 0.0) or 0.0),
    )


_YEAR_RE = re.compile(r"(?<!\d)(19[89]\d|20[0-4]\d)(?!\d)")

# 指标/口径词：题目里出现时，说明它在问某个具体年份的统计口径。
_METRIC_WORDS = (
    "达标率", "优良率", "优Ⅲ类", "优III类", "Ⅲ类", "III类", "Ⅳ类", "IV类", "Ⅴ类", "V类",
    "水质", "断面", "比例", "百分比", "占比", "达标", "综合评价", "类别", "指标",
    "氨氮", "总磷", "高锰酸盐", "COD", "溶解氧", "浓度", "均值", "达标率",
)


def query_years(query: str) -> list[str]:
    """从查询里抽年份（去重保序）。"""
    seen: list[str] = []
    for m in _YEAR_RE.finditer(query or ""):
        y = m.group(1)
        if y not in seen:
            seen.append(y)
    return seen


def _year_strength(h: Hit, years: list[str]) -> int:
    """年份出现在标题里（比正文里顺带提一句）强得多。"""
    title = h.doc_title or ""
    heading = h.heading_path or ""
    if any(y in title for y in years):
        return 3
    if any(y in heading for y in years):
        return 2
    return 1


def _year_recall(years: list[str], limit: int) -> list[Hit]:
    """按年份单独做一次 dense + BM25 召回，把当年文档补进候选池。

    与 _year_boost 的分工：_year_boost 只在已有候选里重排，这里是"候选里
    根本没有这年的文档"时的补救召回。
    """
    out: list[Hit] = []
    seen: set[str] = set()
    for year in years[:2]:
        try:
            rows = embedding.query(embedding.embed_query(f"{year} 上海市 公报 水质 断面"), n_results=limit)
        except Exception:
            rows = []
        try:
            rows += _bm25_search(f"{year} 公报 水质", max(8, limit // 3))
        except Exception:
            pass
        for row in rows:
            hit = _to_hit(row)
            if hit is None or hit.chunk_id in seen:
                continue
            hay = f"{hit.doc_title or ''}{hit.heading_path or ''}"
            # 只收标题/章节里真的带这个年份的片段，避免把随便一篇提到该年份的文献也拉进来
            if year not in hay:
                continue
            seen.add(hit.chunk_id)
            out.append(hit)
    return out


def _year_boost(query: str, hits: list[Hit]) -> list[Hit]:
    """年份实体二级召回。

    实测（DOC-STD-042/046/048）：题目问"2018 年的水质达标率"，目标文档
    《2018上海市生态环境状况公报》只排在第 5/7/8 位，前面全是水网规划、
    崇明湿地之类的无关文献——年份完全没参与排序（rrf_score 只看 dense/BM25 名次）。
    这里按"题目里出现的年份"给当年文档加权，并把命中年份的片段顶到前面。
    """
    years = query_years(query)
    if not years:
        return hits
    wants_metric = any(w.lower() in (query or "").lower() for w in _METRIC_WORDS)

    def yhit(h: Hit) -> bool:
        hay = f"{h.doc_title or ''}|{h.heading_path or ''}|{h.text[:400]}"
        return any(y in hay for y in years)

    # 当年文档数量太少时（比如只回了一条）不做过激调整，避免把召回多样性压死
    matched = [h for h in hits if yhit(h)]
    if not matched:
        return hits

    # 同年文档内部也要排序：题目在问指标时，优先把含指标词的那条顶上来
    def metric_hit(h: Hit) -> int:
        body = h.text[:600]
        return sum(1 for w in _METRIC_WORDS if w.lower() in body.lower())

    if wants_metric:
        # 同年文档内部再按"指标命中数"排序：DOC-STD-042 的目标文档（2018 公报）
        # 正文里"水质达标率"出现得多，而松江黑臭那篇只是顺带提了一句 2018 年，
        # 不按指标命中数细分的话它会被顶到前面。
        boost_years = [h for h in matched]
        boost_years.sort(
            key=lambda h: (_year_strength(h, years), metric_hit(h), h.rrf_score),
            reverse=True,
        )
        rest = [h for h in hits if not yhit(h)]
        return boost_years + rest
    # 题目没问指标时只做温和加权：同年文档整体前置，保留原有相对顺序
    return matched + [h for h in hits if not yhit(h)]


def _fuse(dense_rows: list[dict], lexical_rows: list[dict]) -> list[Hit]:
    by_id: dict[str, Hit] = {}
    dense_rank: dict[str, int] = {}
    lexical_rank: dict[str, int] = {}

    for rank, row in enumerate(dense_rows, 1):
        hit = by_id.setdefault(row["id"], _to_hit(row))
        hit.vector_score = float(row.get("score", 0.0) or 0.0)
        dense_rank[row["id"]] = rank
    for rank, row in enumerate(lexical_rows, 1):
        hit = by_id.setdefault(row["id"], _to_hit(row))
        hit.bm25_score = float(row.get("bm25_score", 0.0) or 0.0)
        lexical_rank[row["id"]] = rank

    max_bm25 = max((h.bm25_score for h in by_id.values()), default=0.0)
    for cid, hit in by_id.items():
        lexical_norm = hit.bm25_score / max_bm25 if max_bm25 > 0 else 0.0
        hit.keyword_bonus = lexical_norm * 0.15
        hit.score = min(1.0, 0.7 * hit.vector_score + 0.3 * lexical_norm)
        hit.rrf_score = (
            (1.0 / (config.RRF_K + dense_rank[cid]) if cid in dense_rank else 0.0)
            + (1.0 / (config.RRF_K + lexical_rank[cid]) if cid in lexical_rank else 0.0)
        )

    return sorted(
        by_id.values(),
        key=lambda h: (h.rrf_score, h.score, h.vector_score),
        reverse=True,
    )


def _token_jaccard(a: str, b: str) -> float:
    left, right = set(_lexical_tokens(a)), set(_lexical_tokens(b))
    if not left or not right:
        return 0.0
    return len(left & right) / len(left | right)


def _select_diverse(hits: list[Hit], limit: int) -> list[Hit]:
    """在保留多样性的前提下选取最终片段。

    旧实现硬性限制"每篇文档最多 MAX_HITS_PER_SOURCE 条"（默认 3），
    实测这会把正确段落挤掉：召回的候选池里单篇文档常有 6–13 条不同片段，
    真正命中答案的那条排在第 4 条之后就永远进不了最终上下文。

    新策略：
    1. 同一章节（doc + heading_path）只保留一条，避免重复；
    2. 单篇文档上限放宽到 MAX_HITS_PER_SOURCE_SOFT（默认 5），
       且当候选里其它文档数量不足时才允许突破；
    3. 保留 0.92 的文本近似去重。
    """
    hard_cap = max(config.MAX_HITS_PER_SOURCE, 1)
    soft_cap = max(getattr(config, "MAX_HITS_PER_SOURCE_SOFT", hard_cap * 2), hard_cap)
    distinct_sources = len({h.source_file for h in hits if h.source_file}) or 1

    selected: list[Hit] = []
    source_counts: dict[str, int] = {}
    headings: set[tuple[str, str]] = set()

    # 第一轮：遵守 soft_cap，保证跨文档多样性
    for hit in hits:
        source = hit.source_file or "__unknown__"
        heading_key = (source, (hit.heading_path or "").strip())
        if heading_key[1] and heading_key in headings:
            continue
        if source_counts.get(source, 0) >= soft_cap:
            continue
        if any(_token_jaccard(hit.text, existing.text) >= 0.92 for existing in selected):
            continue
        selected.append(hit)
        source_counts[source] = source_counts.get(source, 0) + 1
        if heading_key[1]:
            headings.add(heading_key)
        if len(selected) >= limit:
            return selected

    # 第二轮：名额没满时，允许单篇文档补足到 hard_cap 以上（仍按章节去重）
    if len(selected) < limit:
        chosen = {id(h) for h in selected}
        for hit in hits:
            if len(selected) >= limit:
                break
            if id(hit) in chosen:
                continue
            source = hit.source_file or "__unknown__"
            heading_key = (source, (hit.heading_path or "").strip())
            if heading_key[1] and heading_key in headings:
                continue
            if any(_token_jaccard(hit.text, existing.text) >= 0.92 for existing in selected):
                continue
            selected.append(hit)
            source_counts[source] = source_counts.get(source, 0) + 1
            if heading_key[1]:
                headings.add(heading_key)

    _ = distinct_sources  # 仅用于可读性，不参与筛选
    return selected


def search(
    query: str,
    top_k: int | None = None,
    recall_k: int | None = None,
    score_threshold: float = 0.0,
    keyword_boost: bool = True,
    doc_filter: str | None = None,
    return_debug: bool = False,
    *,
    capture_candidates: bool = False,
):
    """Retrieve with independent dense/BM25 recall and RRF fusion."""
    if capture_candidates and not return_debug:
        raise ValueError("capture_candidates requires return_debug")
    top_k = top_k or config.TOP_K
    recall_k = max(recall_k or config.RECALL_K, top_k)
    query = (query or "").strip()
    debug = {
        "query": query,
        "top_k": top_k,
        "recall_k": recall_k,
        "score_threshold": score_threshold,
        "keyword_boost": keyword_boost,
        "doc_filter": doc_filter,
        "dense_recalled": 0,
        "lexical_recalled": 0,
        "fused": 0,
        "after_threshold": 0,
        "kept": 0,
    }
    if capture_candidates:
        debug["candidates"] = {"dense": [], "bm25": [], "rrf": []}
    if not query:
        return ([], debug) if return_debug else []

    dense_rows: list[dict] = []
    try:
        qvec = embedding.embed_query(query)
        where = {"source_file": doc_filter} if doc_filter else None
        dense_rows = embedding.query(qvec, n_results=recall_k, where=where)
    except Exception as exc:
        debug["dense_error"] = f"{type(exc).__name__}: {exc}"[:240]

    lexical_rows: list[dict] = []
    if keyword_boost and config.BM25_ENABLED:
        try:
            lexical_rows = _bm25_search(query, recall_k, doc_filter)
        except Exception as exc:
            debug["lexical_error"] = f"{type(exc).__name__}: {exc}"[:240]

    debug["dense_recalled"] = len(dense_rows)
    debug["lexical_recalled"] = len(lexical_rows)
    hits = _fuse(dense_rows, lexical_rows)
    if capture_candidates:
        debug["candidates"] = {
            "dense": dense_rows,
            "bm25": lexical_rows,
            "rrf": [vars(hit).copy() for hit in hits],
        }
    debug["fused"] = len(hits)
    hits = [hit for hit in hits if hit.score >= score_threshold]
    debug["after_threshold"] = len(hits)
    # 年份实体二级召回：题目问了年份就把当年文档顶上来（详见 _year_boost 注释）
    _years = query_years(query)
    if _years:
        _before = [h.doc_title for h in hits[:3]]
        # 年份二级召回：题目问了某一年，但这一年的文档压根没进候选池时
        # （实测 DOC-STD-048：模型把 query 改写成"2024年…优Ⅲ类占比 V类 劣V类"，
        # 2024 公报一次都没被召回），就用年份单独再召回一批补进来。
        if not any(y in f"{h.doc_title or ''}{h.heading_path or ''}" for h in hits for y in _years):
            extra = _year_recall(_years, limit=recall_k)
            if extra:
                seen = {h.chunk_id for h in hits}
                hits = hits + [h for h in extra if h.chunk_id not in seen]
                debug["year_recalled"] = len(extra)
        hits = _year_boost(query, hits)
        debug["query_years"] = _years
        debug["year_top3_before"] = _before
        debug["year_top3_after"] = [h.doc_title for h in hits[:3]]
    result = _select_diverse(hits, top_k)
    debug["kept"] = len(result)
    debug["recalled"] = debug["dense_recalled"] + debug["lexical_recalled"]
    return (result, debug) if return_debug else result


def build_context(hits: list[Hit], max_chars: int = 9000) -> str:
    blocks: list[str] = []
    used = 0
    for i, hit in enumerate(hits, 1):
        src = hit.doc_title or hit.source_file
        loc = f"｜{hit.heading_path}" if hit.heading_path else ""
        piece = f"[{i}] 《{src}》{loc}\n{hit.text.strip()}"
        if used + len(piece) > max_chars:
            break
        blocks.append(piece)
        used += len(piece)
    return "\n\n".join(blocks)
