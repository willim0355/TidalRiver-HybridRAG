# -*- coding: utf-8 -*-
"""检索工具（Agent 形态）+ 证据充分性判定。

对应两个问题：
- 问题6：用户的问题不一定需要检索（如"你是谁""谢谢"、常识题、追问上下文）。
  所以把「召回 → 重排 → 充分性判定」打包成一个工具 `search_documents`，
  由大模型自己决定是否调用。
- 问题7：检索到的片段可能**支撑不了**用户的问题。所以工具返回值里带
  `sufficiency`（0-1 分 + 判定 + 原因），模型据此决定：
  直接答 / 换词再检索 / 明确告知资料不足。

工具响应结构（给模型看的紧凑 JSON）：
{
  "ok": true,
  "query": "...",
  "sources": [{ "id": 1, "title": "...", "section": "...", "text": "...", "images": n }],
  "sufficiency": {"score": 0.72, "verdict": "sufficient", "reason": "..."},
  "hint": "..."            # 给模型的下一步建议
}
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field, replace
from typing import Callable

from core import config
from . import rerank as rerank_mod
from . import retriever
from . import embedding
from .retriever import query_years

SUFFICIENCY_PROMPT = """你是检索质量审核员。判断给出的【资料片段】能否充分回答【问题】。

评分标准（0-1 小数）：
- 0.0-0.2：完全无法回答，资料与问题无关
- 0.2-0.4：仅沾边，缺少关键信息
- 0.4-0.6：部分可用，能回答一部分但不足以完整作答
- 0.6-0.8：基本可以回答，缺少少量细节
- 0.8-1.0：完全能回答，资料直接给出了所需信息

注意：
- 若问题要求具体数值、河道名、年份，资料中必须真的出现这些信息才算高分
- 若资料只提到概念但没有具体内容，不能给高分

只输出 JSON：
{"score": 0.7, "verdict": "sufficient", "reason": "资料给出了XX方法和关键数据"}
verdict 只能是 sufficient / partial / insufficient 三者之一。
不要输出其他文字。"""

_JSON_RE = re.compile(r"\{[\s\S]*?\}")

VERDICT_ZH = {
    "sufficient": "证据充分",
    "partial": "证据部分可用",
    "insufficient": "证据不足",
}

ProgressCallback = Callable[[dict], None]


def _emit(progress: ProgressCallback | None, step_id: str, message: str,
          status: str = "running", stage: str | None = None, **detail) -> None:
    if progress:
        progress({
            "id": step_id,
            "stage": stage or step_id,
            "message": message,
            "status": status,
            "detail": detail,
        })


_TOPIC_WORDS = (
    "地表水", "水质", "断面", "氨氮", "总磷", "高锰酸盐指数", "河流", "河湖", "劣Ⅴ类", "Ⅱ～Ⅲ类",
    "环境空气质量", "PM2.5", "臭氧", "AQI",
    "噪声", "土壤", "辐射", "生态环境状况指数", "固体废物", "绿地",
)


def _topic_hint(text: str, query: str, limit: int = 3) -> str:
    """从 chunk 正文里挑出与问题相关的主题词，供模型快速定位。

    公报类文档一个 chunk 里同时有空气质量、水环境、噪声三块，章节标题
    又完全相同；模型只看开头两百字会以为"这段讲空气"，把答案漏掉。
    """
    body = text or ""
    hits = [w for w in _TOPIC_WORDS if w in body]
    # 与问题相关的主题词优先
    hits.sort(key=lambda w: (w not in (query or ""), body.find(w)))
    picked = hits[:limit]
    return "、".join(picked)


# 历年公报一个 chunk 里塞着空气/水/噪声/土壤，1300 字的正文里水环境段落
# 常在第 700 字以后。模型只读开头就下结论"文档里没有 2024 年数据"
# （DOC-STD-046/048 实测）。这里把"含问题关键词的那一段"直接摘出来。
_GONGBAO_SPLIT_RE = re.compile(r"(?=[一二三四五六七八九十]、)|(?=（[一二三四五六七八九十]+）)|(?=\n)")
_WATER_HINT_RE = re.compile(r"(河|断面|水质|氨氮|总磷|高锰酸盐|优Ⅲ|Ⅱ～Ⅲ|劣Ⅴ|饮用水|湖)")


def _key_span(text: str, query: str, max_chars: int = 260) -> str:
    """截取与 query 关键词重合度最高的那一段，作为定位提示返回。"""
    body = (text or "").strip()
    if not body:
        return ""
    q = query or ""
    # 优先按中文序号分段（公报的"一、二、三、"就是空气/水/噪声）
    pieces = [p.strip() for p in _GONGBAO_SPLIT_RE.split(body) if p and p.strip()]
    if len(pieces) <= 1:
        pieces = [p.strip() for p in re.split(r"\n{2,}", body) if p and p.strip()]
    if not pieces:
        pieces = [body]

    def score(piece: str) -> float:
        s = 0.0
        if _WATER_HINT_RE.search(piece):
            s += 2.0
        for kw in ("达标率", "优Ⅲ", "Ⅱ～Ⅲ", "劣Ⅴ", "水质", "断面", "河湖", "比例", "占比"):
            if kw in q and kw in piece:
                s += 3.0
        # 题目问的年份出现在这一段里，权重最高
        for y in query_years(q):
            if y in piece:
                s += 2.0
        if re.search(r"\d+(?:\.\d+)?\s*%", piece):
            s += 1.0
        return s

    best = max(pieces, key=score)
    if score(best) <= 0:
        return ""
    best = re.sub(r"\s+", " ", best)
    return best[:max_chars]



def _restore_prefix_context(sources):
    pending = {}
    for source in sources:
        match = re.fullmatch(r'(.+)#c(\d+)', str(source.get('chunk_id') or ''))
        if match and int(match.group(2)) > 0 and not source.get('context_segments'):
            stem, number = match.groups()
            pending[source['chunk_id']] = f'{stem}#c{int(number)-1:0{len(number)}d}'
    if not pending:
        return sources, {'requested': 0, 'expanded': 0}
    try:
        result = embedding.get_collection(create=False).get(
            ids=list(dict.fromkeys(pending.values())), include=['documents', 'metadatas'])
    except Exception as exc:
        return sources, {'requested': len(pending), 'expanded': 0, 'exception_type': type(exc).__name__}
    rows = {cid: (text or '', metadata or {}) for cid, text, metadata in zip(
        result.get('ids') or [], result.get('documents') or [], result.get('metadatas') or [])}
    output, expanded = [], 0
    for source in sources:
        previous_id = pending.get(source.get('chunk_id'))
        previous, metadata = rows.get(previous_id, ('', {}))
        if (not previous or not source.get('source_file') or not source.get('heading_path')
                or metadata.get('source_file') != source['source_file']
                or metadata.get('heading_path') != source['heading_path']):
            output.append(source)
            continue
        previous_header = re.match(r'【[^\n]*】\n', previous)
        first = previous_header.end() if previous_header else 0
        boundaries = list(re.finditer(r'[。！？!?]|\.(?!\s*\d)', previous[first:]))
        start = first + boundaries[-1].end() if boundaries else first
        tail = previous[start:]
        original = str(source.get('text') or '')
        header = re.match(r'【[^\n]*】\n', original)
        body_start = header.end() if header else 0
        body = original[body_start:]
        overlap = 0
        for size in range(min(len(tail), len(body)), 0, -1):
            if tail.endswith(body[:size]):
                overlap = size
                break
        prefix = tail[:-overlap] if overlap else tail
        if not prefix.strip() or len(tail) > 1800:
            output.append(source)
            continue
        text = original[:body_start] + prefix + body
        segments = []
        if body_start:
            segments.append({'chunk_id':source['chunk_id'], 'source_range':[0,body_start], 'merged_range':[0,body_start]})
        segments.extend([
            {'chunk_id':previous_id, 'source_range':[start,start+len(prefix)], 'merged_range':[body_start,body_start+len(prefix)]},
            {'chunk_id':source['chunk_id'], 'source_range':[body_start,len(original)], 'merged_range':[body_start+len(prefix),len(text)]}])
        output.append({**source, 'text':text, 'context_segments':segments})
        expanded += 1
    return output, {'requested':len(pending), 'expanded':expanded,
                    'scope':'One previous unfinished sentence; existing composite sources retained'}


def _expand_incomplete_sources_for_preview(sources: list[dict]) -> tuple[list[dict], dict]:
    """Continue one same-section chunk through semicolons to its sentence end."""
    pending = {}
    for source in sources:
        text = str(source.get("text") or "")
        tail = text.rstrip().rstrip('”’\"\'）)]$').rstrip()
        match = re.fullmatch(r"(.+)#c(\d+)", str(source.get("chunk_id") or ""))
        if not tail or tail[-1] in "。！？.!?" or not match:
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
        text, metadata = rows[next_id]
        if (not source.get("source_file") or metadata.get("source_file") != source["source_file"]
                or metadata.get("heading_path", "") != source.get("heading_path", "")):
            expanded.append(source)
            continue
        original = source["text"]
        header = re.match(r"【[^\n]*】\n", text)
        prefix_len = header.end() if header else 0
        text = text[prefix_len:]
        overlap = 0
        for size in range(min(len(original), len(text)), 0, -1):
            if original.endswith(text[:size]):
                overlap = size
                break
        rest = text[overlap:]
        # A semicolon joins clauses that may carry adjacent requested facts.
        # Stop at hard sentence punctuation, with decimals protected.
        sentence = re.search(r"[。！？!?]|\.(?!\d)", rest)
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
                             {"chunk_id": next_id,
                              "source_range": [prefix_len + overlap, prefix_len + overlap + end],
                              "merged_range": [merged_start, merged_start + end]},
                         ]})
        count += 1
    return expanded, {"requested": len(pending), "expanded": count}


@dataclass
class SearchResult:
    query: str
    sources: list[dict] = field(default_factory=list)
    sufficiency: dict = field(default_factory=dict)
    debug: dict = field(default_factory=dict)
    stages: dict = field(default_factory=dict)
    ok: bool = True
    error: str = ""

    def to_tool_payload(self) -> dict:
        """给大模型看的紧凑结构 —— 不带 chunk_id 等内部字段，省 token。"""
        return {
            "ok": self.ok,
            "query": self.query,
            "sources": [
                {
                    "id": s["id"],
                    "title": s["doc_title"],
                    "section": s["heading_path"],
                    "text": s["text"],
                    "images": len(s["images"]),
                }
                for s in self.sources
            ],
            "sufficiency": self.sufficiency,
            "hint": self._hint(),
        }

    def _hint(self) -> str:
        v = self.sufficiency.get("verdict", "")
        if v == "sufficient":
            return "资料充分，可直接依据资料回答，并用 [编号] 标注来源。"
        if v == "partial":
            return ("资料部分可用。请只回答资料支持的部分，"
                    "无法覆盖的内容明确说明资料不足；如需更多信息可换关键词再检索一次。")
        if v == "insufficient":
            return ("资料不足以回答该问题。你可以换更具体的关键词再检索一次；"
                    "若仍不足，请直接告知用户资料库中没有相关内容，不要编造。")
        return ""


# --------------------------------------------------------------------------
# 充分性判定
# --------------------------------------------------------------------------


def _retrieval_stage_audit(sink, name, function, *args, **kwargs):
    record = {"layer":"retrieval_stage_lifecycle", "protocol":"retrieval-stage-v1",
              "stage_id":f"retrieval_stage_{len(sink)+1}" if sink is not None else None,
              "name":name, "status":"started", "exception_type":None}
    if sink is not None:
        sink.append(record)
    try:
        result = function(*args, **kwargs)
    except Exception as exc:
        record.update(status="exception", exception_type=type(exc).__module__+"."+type(exc).__qualname__)
        raise
    record["status"] = "returned"
    if isinstance(result, dict):
        record["method"] = result.get("method")
        record["fallback"] = "fallback" in str(result.get("method") or "")
        record["fallback_exception_type"] = result.get("fallback_exception_type")
    return result


def judge_sufficiency(
    query: str,
    hits: list[retriever.Hit],
    progress: ProgressCallback | None = None,
    profile=None,
) -> dict:
    """判断检索结果能否支撑回答。LLM 判定失败时退化为启发式。

    profile: 用哪个模型做判定；None 表示云端快速模型。
    """
    if not hits:
        return {"score": 0.0, "verdict": "insufficient",
                "reason": "未检索到任何相关内容", "method": "empty"}

    heuristic = _heuristic_sufficiency(hits, method="heuristic")
    threshold = config.SUFFICIENCY_THRESHOLD
    margin = config.SUFFICIENCY_LLM_MARGIN
    score = float(heuristic.get("score", 0.0))
    if score <= threshold - margin or score >= threshold + margin:
        heuristic["method"] = "heuristic:clear"
        return heuristic

    payload = []
    for i, h in enumerate(hits[:8], 1):
        t = (h.text or "").replace("\n", " ")[:600]
        payload.append(f"[{i}] {h.doc_title} | {h.heading_path}\n{t}")
    user = f"【问题】\n{query}\n\n【资料片段】\n" + "\n\n".join(payload)

    try:
        _emit(
            progress,
            "model_sufficiency_call",
            "调用模型复核临界证据的充分性",
            stage="model_call",
            model=(profile.name if profile else (config.DEEPSEEK_FAST_MODEL or config.DEEPSEEK_MODEL)),
            evidence_count=len(hits),
            heuristic_score=heuristic.get("score"),
        )
        from core import model_profile as model_profile_mod

        _profile = profile or model_profile_mod.resolve_fast()
        if _profile.provider == "cloud" and not _profile.resolved_api_key():
            raise RuntimeError("no key")
        client = model_profile_mod.make_client(_profile)
        resp = client.chat.completions.create(
            model=_profile.name,
            messages=[
                {"role": "system", "content": SUFFICIENCY_PROMPT},
                {"role": "user", "content": user},
            ],
            temperature=0,
            max_tokens=300,
        )
        raw = resp.choices[0].message.content or ""
        m = _JSON_RE.search(raw)
        if m:
            data = json.loads(m.group(0))
            score = max(0.0, min(1.0, float(data.get("score", 0))))
            verdict = data.get("verdict", "")
            if verdict not in VERDICT_ZH:
                verdict = _verdict_from_score(score)
            result = {
                "score": round(score, 2),
                "verdict": verdict,
                "reason": str(data.get("reason", ""))[:200],
                "label": VERDICT_ZH[verdict],
                "method": "llm",
            }
            _emit(
                progress,
                "model_sufficiency_result",
                f"模型复核结果：{VERDICT_ZH[verdict]}",
                "done",
                stage="model_result",
                **result,
            )
            return result
    except Exception as exc:
        heuristic["method"] = f"heuristic:fallback:{type(exc).__name__}"
        heuristic["fallback_exception_type"] = type(exc).__module__ + "." + type(exc).__qualname__
        return heuristic

    heuristic["method"] = "heuristic:fallback"
    return heuristic


def _verdict_from_score(score: float) -> str:
    if score >= config.SUFFICIENCY_THRESHOLD:
        return "sufficient"
    if score >= max(0.2, config.SUFFICIENCY_THRESHOLD - 0.2):
        return "partial"
    return "insufficient"


def _heuristic_sufficiency(hits: list[retriever.Hit], method: str) -> dict:
    """Estimate evidence quality from rank scores, count and source diversity."""
    top = hits[0]
    top_score = (top.rerank_score / 10.0) if top.rerank_score is not None else top.score
    second_score = 0.0
    if len(hits) > 1:
        second = hits[1]
        second_score = (
            second.rerank_score / 10.0
            if second.rerank_score is not None
            else second.score
        )
    count_bonus = min(0.08, 0.02 * max(0, len(hits) - 1))
    source_bonus = 0.04 if len({h.source_file for h in hits if h.source_file}) >= 2 else 0.0
    score = min(1.0, max(0.0, 0.76 * top_score + 0.12 * second_score + count_bonus + source_bonus))
    v = _verdict_from_score(score)
    return {"score": round(score, 2), "verdict": v,
            "reason": "根据融合得分、证据数量和来源多样性计算",
            "label": VERDICT_ZH[v], "method": method}


def _needs_llm_rerank(hits: list[retriever.Hit]) -> bool:
    if len(hits) <= 1:
        return False
    top = hits[0].score
    gap = top - hits[1].score
    return not (top >= config.RERANK_SKIP_SCORE and gap >= config.RERANK_SKIP_GAP)


# --------------------------------------------------------------------------
# 检索工具本体
# --------------------------------------------------------------------------


def _stage_snapshot(hits: list["retriever.Hit"]) -> list[dict]:
    """把某一阶段命中的片段压成可评测的精简结构。

    评测器需要知道"这一步捞到了哪些文档/片段"，才能算出 Recall@召回 / @重排 / @最终，
    从而区分是召回没捞到、还是重排把正确证据扔了。
    """
    snapshot: list[dict] = []
    for rank, hit in enumerate(hits, 1):
        snapshot.append({
            "rank": rank,
            "chunk_id": getattr(hit, "chunk_id", ""),
            "doc_title": getattr(hit, "doc_title", ""),
            "heading_path": getattr(hit, "heading_path", ""),
            "source_file": getattr(hit, "source_file", ""),
            "score": round(float(getattr(hit, "score", 0) or 0), 6),
            "rrf_score": round(float(getattr(hit, "rrf_score", 0) or 0), 6),
            "vector_score": round(float(getattr(hit, "vector_score", 0) or 0), 6),
            "bm25_score": round(float(getattr(hit, "bm25_score", 0) or 0), 6),
            "rerank_score": getattr(hit, "rerank_score", None),
        })
    return snapshot


def run_search(
    query: str,
    top_k: int | None = None,
    recall_k: int | None = None,
    score_threshold: float = 0.0,
    keyword_boost: bool = True,
    doc_filter: str | None = None,
    use_rerank: bool | None = None,
    judge: bool = True,
    progress: ProgressCallback | None = None,
    profile=None,
    *, audit_sink=None,
) -> SearchResult:
    """完整检索链路：向量召回 → 重排 → 充分性判定。"""
    query = (query or "").strip()
    if not query:
        return SearchResult(query=query, ok=False, error="查询为空")

    use_rerank = config.RERANK_ENABLED if use_rerank is None else use_rerank
    candidate_k = config.RERANK_CANDIDATES if use_rerank else (top_k or config.TOP_K)
    _emit(
        progress,
        "tool_search_call",
        "调用知识库检索工具",
        stage="tool_call",
        tool="search_documents",
        arguments={
            "query": query,
            "top_k": top_k or config.TOP_K,
            "recall_k": recall_k or config.RECALL_K,
            "score_threshold": score_threshold,
            "doc_filter": doc_filter,
        },
    )
    _emit(progress, "retrieval", "正在执行向量召回与 BM25 词法召回")
    try:
        hits, dbg = retriever.search(
            query,
            top_k=candidate_k,
            recall_k=recall_k,
            score_threshold=score_threshold,
            keyword_boost=keyword_boost,
            doc_filter=doc_filter,
            return_debug=True,
        )
    except Exception as exc:
        if audit_sink is not None:
            audit_sink.append({"layer": "retrieval_service", "name": "retriever.search",
                "status": "exception", "exception_type": type(exc).__module__ + "." + type(exc).__qualname__})
        _emit(progress, "retrieval", "检索失败", "error", error=str(exc)[:200])
        return SearchResult(query=query, ok=False, error=f"向量检索失败: {exc}")

    _emit(
        progress,
        "retrieval",
        f"召回完成：Dense {dbg.get('dense_recalled', 0)} 条，BM25 {dbg.get('lexical_recalled', 0)} 条，融合后 {len(hits)} 条",
        "done",
        **dbg,
    )

    # ---- 分阶段快照（供评测器计算 Recall@召回 / @重排 / @最终）----
    stages: dict[str, list[dict]] = {
        "recall": _stage_snapshot(hits),
        "rerank": None,
        "final": None,
    }

    # ---- 重排 ----
    rr_info = {"method": "off", "kept": len(hits), "dropped": 0}
    if use_rerank and hits and _needs_llm_rerank(hits):
        # 事件里必须记录"真实的"重排模型：原来写死云端常量，
        # 导致 7 个本地模型跑出来的轨迹全部显示 deepseek-chat，无法核对链路是否全本地。
        _emit(
            progress,
            "model_rerank_call",
            "调用相关性模型评估候选片段",
            stage="model_call",
            model=(profile.name if profile else (config.DEEPSEEK_FAST_MODEL or config.DEEPSEEK_MODEL)),
            candidate_count=len(hits),
        )
        _emit(progress, "rerank", "正在对候选证据进行相关性重排")
        rr = _retrieval_stage_audit(audit_sink, "rerank_mod.llm_rerank", rerank_mod.llm_rerank, query, hits, top_n=top_k or config.RERANK_TOP_N, profile=profile)
        scored = [h for h in rr.hits if h.rerank_score is not None]
        if scored:
            kept = [h for h in scored if h.rerank_score >= config.RERANK_MIN_SCORE]
            if not kept:
                kept = scored[:1]
        else:
            # LLM 重排失败时保留原融合排序，不把候选意外压缩成一条。
            kept = rr.hits
        hits = kept
        rr_info = rr.debug()
        rr_info["min_score"] = config.RERANK_MIN_SCORE
        rr_info["model"] = profile.name if profile else (config.DEEPSEEK_FAST_MODEL or config.DEEPSEEK_MODEL)
        rr_info["scores"] = [
            {
                "chunk_id": h.chunk_id,
                "title": h.doc_title,
                "score": h.rerank_score,
                "reason": h.rerank_reason,
            }
            for h in hits
        ]
        if rr.method == "llm":
            _emit(progress, "rerank", f"重排完成：保留 {len(hits)} 条候选证据", "done", **rr_info)
        else:
            # 重排没生效必须显式报错，不能伪装成"重排完成"。
            _emit(
                progress,
                "rerank",
                f"重排未生效，回退融合排序：{rr.error or '未知原因'}",
                "error",
                **rr_info,
            )
        if rr.method == "llm":
            _emit(
                progress,
                "model_rerank_result",
                f"相关性模型返回 {len(hits)} 条有效证据",
                "done",
                stage="model_result",
                **rr_info,
            )
        else:
            _emit(
                progress,
                "model_rerank_result",
                "相关性模型未返回可用结果",
                "error",
                stage="model_result",
                **rr_info,
            )
    elif use_rerank and hits:
        rr_info = {"method": "confident-skip", "kept": len(hits), "dropped": 0}
        _emit(progress, "rerank", "融合结果领先明确，跳过额外模型重排", "done", **rr_info)
    else:
        _emit(progress, "rerank", "重排未启用", "done", **rr_info)

    hits = hits[: top_k or config.TOP_K]
    dbg["rerank"] = rr_info
    dbg["kept"] = len(hits)

    # 分阶段快照：重排后（保持顺序）、最终进入上下文的前若干条
    stages["rerank"] = _stage_snapshot(hits)
    stages["final"] = _stage_snapshot(hits[: config.TOP_K])

    sources = [
        {
            "id": i,
            "doc_title": h.doc_title,
            "heading_path": h.heading_path,
            # 摘要行：公报纸类文档一个 chunk 里塞了空气、水、土壤三块，
            # 章节标题全都一样（"一、全市生态环境质量明显改善"），
            # 模型看开头是空气质量就以为不相关而跳过（DOC-STD-042/043）。
            # 这里按 chunk 内容挑出命中的主题词，让模型一眼看到"这段讲水质"。
            "topic_hint": _topic_hint(h.text, query),
            # 定位摘要：公报正文 1300 字，水环境段落在 700 字之后。
            # 模型只读开头（空气质量）就说"文档里没有 2024 年数据"（DOC-STD-046/048）。
            "key_span": _key_span(h.text, query),
            "chunk_id": h.chunk_id,
            "source_file": h.source_file,
            "text": h.text,
            "images": h.images,
            "score": round(h.score, 4),
            "vector_score": round(h.vector_score, 4),
            "bm25_score": round(h.bm25_score, 4),
            "rrf_score": round(h.rrf_score, 6),
            "rerank_score": h.rerank_score,
            "rerank_reason": h.rerank_reason,
        }
        for i, h in enumerate(hits, 1)
    ]

    sources, dbg["continuation"] = _expand_incomplete_sources_for_preview(sources)
    sources, dbg["prefix_context"] = _restore_prefix_context(sources)
    # Highlights were originally computed before context expansion. Recompute
    # against actual delivered text so the attention cue cannot remain stale.
    for source in sources:
        if source.get("context_segments"):
            source["key_span_before_context"] = source.get("key_span") or ""
            source["key_span"] = _key_span(source["text"], query, max_chars=400)
            source["topic_hint"] = _topic_hint(source["text"], query)

    # Sufficiency and model delivery must evaluate the same recovered text.
    hits = [replace(hit, text=source["text"]) for hit, source in zip(hits, sources)]

    _emit(progress, "evidence", "正在评估检索证据是否足以回答问题")
    suff = _retrieval_stage_audit(audit_sink, "judge_sufficiency", judge_sufficiency, query, hits, progress=progress, profile=profile) if judge else {
        "score": None, "verdict": "unknown", "reason": "未判定", "method": "skipped"}
    _emit(
        progress,
        "evidence",
        f"证据评估：{suff.get('label') or VERDICT_ZH.get(suff.get('verdict'), '未判定')}",
        "done",
        **suff,
    )

    selected = [
        {
            "id": source["id"],
            "title": source["doc_title"],
            "section": source["heading_path"],
            "score": source["score"],
            "rerank_score": source["rerank_score"],
        }
        for source in sources
    ]
    _emit(
        progress,
        "evidence_analysis",
        f"分析完成：选择 {len(selected)} 条证据用于回答",
        "done",
        stage="analysis",
        decision=suff.get("verdict", "unknown"),
        reason=suff.get("reason", ""),
        selected_sources=selected,
    )
    _emit(
        progress,
        "tool_search_result",
        f"知识库检索工具返回 {len(sources)} 条证据",
        "done",
        stage="tool_result",
        tool="search_documents",
        source_count=len(sources),
        sufficiency=suff,
        debug=dbg,
        stages_summary={k: len(v or []) for k, v in stages.items()},
    )

    if audit_sink is not None:
        audit_sink.append({"layer": "retrieval_model_diagnostics", "name": "sufficiency_and_rerank",
            "status": "returned", "sufficiency_method": suff.get("method"), "rerank": rr_info})
    return SearchResult(query=query, sources=sources, sufficiency=suff, debug=dbg, stages=stages)
