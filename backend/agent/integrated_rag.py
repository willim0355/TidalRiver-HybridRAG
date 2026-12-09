# -*- coding: utf-8 -*-
"""Unified document + structured-river RAG orchestration."""
from __future__ import annotations

import asyncio
import copy
import json
import re
from typing import Any, AsyncIterator, Callable

from core import config
from . import integrated_planner
from retrieval import text_utils
from river import river_tools
from retrieval import search_tool


ProgressCallback = Callable[[dict], None]
_CITATION_RE = re.compile(r"\[((?:C|N)\d+)\]")


def _emit(progress: ProgressCallback | None, event_id: str, stage: str, message: str,
          status: str = "running", **detail) -> None:
    if progress:
        progress({
            "id": event_id, "stage": stage, "message": message,
            "status": status, "detail": detail,
        })


def _document_bundle(query: str, top_k: int, recall_k: int | None,
                     threshold: float, keyword_boost: bool,
                     progress: ProgressCallback | None) -> dict[str, Any]:
    result = search_tool.run_search(
        query,
        top_k=top_k,
        recall_k=recall_k,
        score_threshold=threshold,
        keyword_boost=keyword_boost,
        progress=progress,
    )
    evidence = []
    for index, source in enumerate(result.sources, 1):
        item = copy.deepcopy(source)
        item.update({
            "citation_id": f"C{index}",
            "evidence_type": "document",
            "title": item.get("doc_title") or item.get("source_file"),
            "content": item.get("text", ""),
        })
        evidence.append(item)
    return {
        "evidence": evidence,
        "sufficiency": result.sufficiency,
        "debug": result.debug,
        "tool_calls": [{
            "tool": "search_documents",
            "arguments": {"query": query, "top_k": top_k, "recall_k": recall_k},
            "result": {"count": len(evidence), "sufficiency": result.sufficiency},
        }],
    }


def _river_bundle(tasks: list[dict[str, Any]], progress: ProgressCallback | None) -> dict[str, Any]:
    _emit(progress, "river_tool_start", "tool_call", "正在执行结构化河网数据查询", tasks=tasks)
    result = river_tools.execute_tasks(tasks)
    _emit(
        progress, "river_tool_result", "tool_result",
        f"河网查询完成，形成{len(result['evidence'])}条数值证据和{len(result['artifacts'])}个图表",
        "done", evidence_count=len(result["evidence"]), artifact_count=len(result["artifacts"]),
    )
    result["tool_calls"] = [{
        "tool": "river_data_query",
        "arguments": {"tasks": tasks},
        "result": {"evidence_count": len(result["evidence"]), "artifact_count": len(result["artifacts"])},
    }]
    return result


def prepare_context(
    question: str,
    *,
    top_k: int = 8,
    recall_k: int | None = None,
    score_threshold: float = 0.0,
    keyword_boost: bool = True,
    progress: ProgressCallback | None = None,
) -> dict[str, Any]:
    _emit(progress, "planning", "routing", "正在解析问题并规划文献与河网工具")
    plan = integrated_planner.plan_question(question)
    _emit(
        progress, "planning", "routing", "问题规划完成", "done",
        needs_documents=plan.get("needs_documents"),
        needs_river_data=plan.get("needs_river_data"),
        clarification_required=plan.get("clarification_required"),
        reason=plan.get("reason"),
        river_tasks=plan.get("river_tasks", []),
    )
    if plan.get("clarification_required"):
        return {
            "plan": plan, "document_evidence": [], "river_evidence": [],
            "references": [], "artifacts": [], "tool_calls": [],
            "clarification": plan.get("clarification") or "请补充具体河段、测点或时间范围。",
        }

    from concurrent.futures import ThreadPoolExecutor

    document_bundle: dict[str, Any] = {"evidence": [], "tool_calls": [], "debug": {}, "sufficiency": {}}
    river_bundle: dict[str, Any] = {"evidence": [], "artifacts": [], "tool_calls": []}
    with ThreadPoolExecutor(max_workers=2) as pool:
        doc_future = None
        river_future = None
        if plan.get("needs_documents"):
            doc_future = pool.submit(
                _document_bundle,
                plan.get("document_query") or question,
                top_k,
                recall_k,
                score_threshold,
                keyword_boost,
                progress,
            )
        if plan.get("needs_river_data") and plan.get("river_tasks"):
            river_future = pool.submit(_river_bundle, plan["river_tasks"], progress)
        if doc_future:
            document_bundle = doc_future.result()
        if river_future:
            river_bundle = river_future.result()

    references: list[dict[str, Any]] = []
    for item in document_bundle["evidence"]:
        references.append({
            "index": item["citation_id"], "citation_id": item["citation_id"],
            "evidence_type": "document", "doc_title": item.get("doc_title", ""),
            "heading_path": item.get("heading_path", ""), "chunk_id": item.get("chunk_id", ""),
            "text": item.get("text", ""), "snippet": (item.get("text") or "")[:300],
            "images": item.get("images", []), "score": item.get("score", 0),
            "vector_score": item.get("vector_score", 0), "bm25_score": item.get("bm25_score", 0),
            "rerank_score": item.get("rerank_score"), "rerank_reason": item.get("rerank_reason", ""),
            "evidence_sentences": [], "terms": [],
        })
    for item in river_bundle["evidence"]:
        references.append({
            "index": item["id"], "citation_id": item["id"], "evidence_type": "river_data",
            "doc_title": item["title"], "heading_path": item.get("mode", ""),
            "chunk_id": item["id"], "text": item["content"], "snippet": item["content"],
            "images": [], "score": 1.0, "river_result": item.get("result"),
            "provenance": item.get("source"), "uncertainty": item.get("uncertainty"),
            "evidence_sentences": [item["content"]], "terms": [],
        })

    return {
        "plan": plan,
        "document_evidence": document_bundle["evidence"],
        "river_evidence": river_bundle["evidence"],
        "references": references,
        "artifacts": river_bundle.get("artifacts", []),
        "tool_calls": [*document_bundle.get("tool_calls", []), *river_bundle.get("tool_calls", [])],
        "debug": {"document": document_bundle.get("debug", {}), "sufficiency": document_bundle.get("sufficiency", {})},
        "clarification": "",
    }


def build_messages(question: str, prepared: dict[str, Any]) -> list[dict[str, str]]:
    doc_blocks = [
        f"[{item['citation_id']}] 《{item.get('doc_title', '')}》｜{item.get('heading_path', '')}\n{item.get('text', '')}"
        for item in prepared.get("document_evidence", [])
    ]
    river_blocks = [
        f"[{item['id']}] {item['title']}\n{item['content']}\n"
        f"来源：{json.dumps(item.get('source', {}), ensure_ascii=False)}\n"
        f"不确定性：{item.get('uncertainty', {}).get('note', '')}"
        for item in prepared.get("river_evidence", [])
    ]
    system = """你是潮汐河网水环境管理助手。只能依据给出的文献证据[C#]和河网数值证据[N#]回答。

【语言】必须使用简体中文输出，任何情况下都不得改用英文，包括标题、列表和小结。
【编号】只能引用本消息中出现过的编号，格式严格为 [C1]、[C2]、[N1] 这种方括号形式。
如果【河网数值证据】为“无”，则不存在任何 [N#] 编号，禁止出现 [N#]；
同理，编号超出【文献证据】最大编号即为编造，禁止出现。宁可不标，也不得编造编号。
【依据】每条事实性结论末尾标注真实存在的证据编号，不得使用外部常识补充未提供的数值。
【数值】河网数值来自模型输出，必须保留单位、时间范围和不确定性，不得当作无误差观测真值。
【多源】若问题需要多源证据，必须同时整合[C#]和[N#]。证据不足时明确说明缺什么。""".strip()
    user = (
        f"【问题】\n{question}\n\n"
        f"【文献证据】\n{chr(10).join(doc_blocks) or '无'}\n\n"
        f"【河网数值证据】\n{chr(10).join(river_blocks) or '无'}"
    )
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def is_english_answer(answer: str) -> bool:
    """答案是否基本没有中文（模型忽视"用中文回答"时返回 True）。

    判据：去掉引用编号后，中文字符数 <= 10 且英文单词数 >= 20。
    用"没有中文"而不是"英文占比高"，避免把含大量英文术语的中文答案误判。
    """
    body = _CITATION_RE.sub(" ", answer or "")
    cjk = len(re.findall(r"[\u4e00-\u9fff]", body))
    words = len(re.findall(r"[A-Za-z]{2,}", body))
    return cjk <= 10 and words >= 20


def strip_invalid_citations(answer: str, references: list[dict[str, Any]]) -> tuple[str, list[str]]:
    """删除答案中不存在的引用编号（模型编造 [N1] 而河网证据为空时的兜底）。

    返回 (清理后的答案, 被删掉的编号列表)。这是规则兜底，不改动正文。
    """
    allowed = {str(item.get("citation_id") or item.get("index")) for item in references}
    removed: list[str] = []

    def _drop(match: re.Match) -> str:
        cid = match.group(1)
        if cid in allowed:
            return match.group(0)
        removed.append(cid)
        return ""

    cleaned = _CITATION_RE.sub(_drop, answer or "")
    return cleaned, removed


def validate_citations(answer: str, references: list[dict[str, Any]]) -> tuple[str, dict[str, Any]]:
    allowed = {str(item["citation_id"]) for item in references}
    used: list[str] = []
    invalid: list[str] = []

    def replace(match: re.Match) -> str:
        citation = match.group(1)
        if citation in allowed:
            if citation not in used:
                used.append(citation)
            return match.group(0)
        invalid.append(citation)
        return ""

    cleaned = _CITATION_RE.sub(replace, answer or "")
    return cleaned, {
        "valid": not invalid and (not allowed or bool(used)),
        "used_ids": used,
        "invalid_ids": invalid,
        "missing": bool(allowed) and not used,
        "source_count": len(allowed),
    }


def locate_support(answer: str, references: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Attach support sentences for C/N citations without another model call."""
    output = copy.deepcopy(references)
    normalized = re.sub(
        r"([。！？；])\s*((?:\[(?:C|N)\d+\]\s*)+)",
        lambda match: f"{match.group(2).strip()}{match.group(1)}",
        answer or "",
    )
    answer_sentences = text_utils.split_sentences(normalized)
    for reference in output:
        citation = str(reference.get("citation_id") or reference.get("index"))
        cited = [sentence for sentence in answer_sentences if f"[{citation}]" in sentence]
        if not cited:
            reference["evidence_sentences"] = reference.get("evidence_sentences") or []
            continue
        if reference.get("evidence_type") == "river_data":
            reference["evidence_sentences"] = [reference.get("text", "")]
            continue
        source_sentences = text_utils.split_sentences(reference.get("text", ""))
        selected = text_utils.lexical_evidence_sentences(cited, source_sentences, 2)
        reference["evidence_sentences"] = selected
        reference["terms"] = text_utils.retriever_terms_of(selected)
    return output


async def stream_answer(question: str, temperature: float | None = None, **opts) -> AsyncIterator[dict[str, Any]]:
    yield {"event": "start", "data": {"question": question}}
    loop = asyncio.get_running_loop()
    progress_queue: asyncio.Queue[dict] = asyncio.Queue()

    def progress(item: dict) -> None:
        loop.call_soon_threadsafe(progress_queue.put_nowait, item)

    try:
        task = asyncio.create_task(asyncio.to_thread(prepare_context, question, progress=progress, **opts))
        while not task.done():
            try:
                item = await asyncio.wait_for(progress_queue.get(), timeout=0.25)
                yield {"event": "progress", "data": item}
            except asyncio.TimeoutError:
                continue
        prepared = await task
        while not progress_queue.empty():
            yield {"event": "progress", "data": progress_queue.get_nowait()}
    except Exception as exc:
        yield {"event": "error", "data": {"message": f"准备证据失败: {exc}"}}
        yield {"event": "eof", "data": {}}
        return

    yield {"event": "context", "data": {
        "plan": prepared["plan"], "references": prepared["references"],
        "artifacts": prepared["artifacts"], "tool_calls": prepared["tool_calls"],
        "debug": prepared.get("debug", {}),
    }}
    if prepared.get("clarification"):
        answer = prepared["clarification"]
        yield {"event": "token", "data": {"text": answer}}
        yield {"event": "final", "data": {"answer": answer, "references": [], "artifacts": [], "plan": prepared["plan"]}}
        yield {"event": "eof", "data": {}}
        return

    yield {"event": "progress", "data": {
        "id": "generation", "stage": "model_call", "status": "running",
        "message": "正在基于文献与河网证据生成回答", "detail": {"model": config.DEEPSEEK_MODEL},
    }}
    parts: list[str] = []
    try:
        from openai import AsyncOpenAI

        client = AsyncOpenAI(api_key=config.DEEPSEEK_API_KEY, base_url=config.DEEPSEEK_BASE_URL)
        stream = await client.chat.completions.create(
            model=config.DEEPSEEK_MODEL,
            messages=build_messages(question, prepared),
            temperature=config.LLM_TEMPERATURE if temperature is None else temperature,
            max_tokens=config.LLM_MAX_TOKENS,
            stream=True,
        )
        async for chunk in stream:
            text = chunk.choices[0].delta.content if chunk.choices else None
            if text:
                parts.append(text)
                yield {"event": "token", "data": {"text": text}}
    except Exception as exc:
        yield {"event": "error", "data": {"message": f"回答生成失败: {exc}"}}
        yield {"event": "eof", "data": {}}
        return

    answer, citation_validation = validate_citations("".join(parts), prepared["references"])
    yield {"event": "progress", "data": {
        "id": "generation", "stage": "model_result", "status": "done",
        "message": "回答生成完成", "detail": {"characters": len(answer)},
    }}
    references = locate_support(answer, prepared["references"])
    yield {"event": "progress", "data": {
        "id": "citation_validation", "stage": "citation_validation", "status": "done",
        "message": "引用校验完成", "detail": citation_validation,
    }}
    yield {"event": "final", "data": {
        "answer": answer, "references": references,
        "artifacts": prepared["artifacts"], "plan": prepared["plan"],
        "tool_calls": prepared["tool_calls"], "citation_validation": citation_validation,
    }}
    yield {"event": "eof", "data": {}}
