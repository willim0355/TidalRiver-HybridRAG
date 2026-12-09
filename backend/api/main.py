# -*- coding: utf-8 -*-
"""FastAPI 入口。

端点对齐河网项目（河网数据检索部分/backend/main.py）：
    GET  /api/health          健康与配置快照
    GET  /api/config          非敏感配置
    GET  /api/stats           索引统计
    POST /api/search          只检索不生成（调试用）
    POST /api/ask             非流式问答
    POST /api/ask/stream      SSE 流式问答
    GET  /images/...          静态图片（直接映射语料 images/ 目录，不复制 191MB）
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from core import config
from core import model_profile
from retrieval import documents
from retrieval import embedding
from agent import integrated_rag
from api import local_models
from river import network_map
from retrieval.text_utils import sse
from retrieval import retriever
from river import river_service
from retrieval import search_tool
from agent import unified_agent
from core import qa_store

SSE_KEEPALIVE_SECONDS = 15
logger = logging.getLogger("api.main")


class HistoryTurn(BaseModel):
    role: str
    content: str


def _run_snapshot(model: str | None = None) -> dict:
    """记录本次运行的环境快照，保证结果可复现。"""
    try:
        stats = embedding.collection_stats()
        index_count = stats.get("count", 0)
    except Exception:
        index_count = 0
    profile = model_profile.resolve(model)
    planner_model = (config.AGENT_PLANNER_MODEL
                     or str((profile.extra or {}).get("planner_model") or profile.name))
    review_model = (config.ANSWER_REVIEW_MODEL
                    or str((profile.extra or {}).get("review_model") or profile.name))
    return {
        "llm_model": model or config.DEEPSEEK_MODEL,
        "planner_model": planner_model,
        "review_model": review_model,
        "embed_model": config.EMBED_MODEL,
        "embed_dim": config.EMBED_DIM,
        "collection": config.COLLECTION_NAME,
        "chunk_count": index_count,
        "top_k": config.TOP_K,
        "recall_k": config.RECALL_K,
        "rerank_enabled": config.RERANK_ENABLED,
        "rerank_candidates": config.RERANK_CANDIDATES,
        "rerank_top_n": config.RERANK_TOP_N,
        "rerank_min_score": config.RERANK_MIN_SCORE,
        "max_hits_per_source": config.MAX_HITS_PER_SOURCE,
        "max_hits_per_source_soft": getattr(config, "MAX_HITS_PER_SOURCE_SOFT", None),
        "sufficiency_threshold": config.SUFFICIENCY_THRESHOLD,
        "chunk_max_chars": config.CHUNK_MAX_CHARS,
        "chunk_overlap": config.CHUNK_OVERLAP,
        "river_db": str(config.RIVER_DB_PATH) if hasattr(config, "RIVER_DB_PATH") else "",
    }


class AskBody(BaseModel):
    question: str = Field(..., min_length=1, max_length=4000)
    top_k: int | None = Field(None, ge=1, le=30)
    recall_k: int | None = Field(None, ge=1, le=100)
    score_threshold: float = Field(0.0, ge=0.0, le=1.0)
    keyword_boost: bool = True
    temperature: float = Field(0.1, ge=0.0, le=1.0)
    doc_filter: str | None = None
    history: list[HistoryTurn] = Field(default_factory=list)
    # 评测元数据：手动提问时留空
    model: str | None = Field(None, max_length=80, description="指定生成模型（本地模型名或云端模型名）")
    question_id: str | None = Field(None, max_length=80, description="评测题号，如 DOC-FN-001")
    rerun: str | None = Field(None, max_length=80, description="评测批次名，如 pilot40_v4")
    gold: dict | None = Field(None, description="金标准（仅评测用）")


# Compatibility for migrated river-MVP regression tests and clients.
AskRequest = AskBody


class SearchBody(BaseModel):
    query: str = Field(..., min_length=1, max_length=1000)
    top_k: int | None = Field(None, ge=1, le=50)
    recall_k: int | None = Field(None, ge=1, le=100)
    score_threshold: float = Field(0.0, ge=0.0, le=1.0)
    keyword_boost: bool = True
    doc_filter: str | None = None


def _search_opts(body) -> dict:
    return {
        "recall_k": body.recall_k,
        "score_threshold": body.score_threshold,
        "keyword_boost": body.keyword_boost,
        "doc_filter": body.doc_filter,
    }


@asynccontextmanager
async def lifespan(app: FastAPI):
    stats = embedding.collection_stats()
    print(f"[startup] collection={stats['name']} count={stats['count']} dir={stats['dir']}")
    print(f"[startup] corpus={config.CORPUS_ROOT} ready={config.corpus_ready()}")
    yield
    # 退出时把上传/删除产生的增量写盘（HNSW 段不 stop 就不会落盘）
    try:
        embedding.persist_and_close()
        print("[shutdown] vector store flushed")
    except Exception as exc:
        print(f"[shutdown] flush failed: {exc}")


app = FastAPI(title="潮汐河网混合 RAG", version="2.0.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# 静态图片：直接映射语料的 images/ 目录
_IMG_ROOT = config.CORPUS_ROOT / "images"
if _IMG_ROOT.is_dir():
    app.mount("/images", StaticFiles(directory=str(_IMG_ROOT)), name="images")


@app.get("/api/health")
def health():
    emb = embedding.check_embedding_service()
    stats = embedding.collection_stats()
    return {
        "status": "ok" if emb["ok"] and stats["count"] > 0 and config.RIVER_DB_PATH.exists() else "degraded",
        "embedding": emb,
        "index": stats,
        "river": {
            "database": str(config.RIVER_DB_PATH),
            "ready": config.RIVER_DB_PATH.exists(),
            "catalog": river_service.catalog() if config.RIVER_DB_PATH.exists() else {},
        },
        "config": config.summary(),
    }


@app.get("/api/config")
def get_config():
    return config.summary()




@app.get("/api/stats")
def stats():
    s = embedding.collection_stats()
    docs = documents.list_documents()
    return {
        "collection": s["name"],
        "chunks": s["count"],
        "chroma_dir": s["dir"],
        "corpus_root": str(config.CORPUS_ROOT),
        "corpus_ready": config.corpus_ready(),
        "documents": len(docs),
        "uploaded": sum(1 for d in docs if documents.is_uploaded(d["source_file"])),
        "images": sum(d.get("images", 0) for d in docs),
        "params": {
            "chunk_max_chars": config.CHUNK_MAX_CHARS,
            "chunk_overlap": config.CHUNK_OVERLAP,
            "top_k": config.TOP_K,
            "recall_k": config.RECALL_K,
        },
    }


# --------------------------------------------------------------------------
# 文档管理
# --------------------------------------------------------------------------


@app.get("/api/documents")
def list_documents():
    try:
        docs = documents.list_documents()
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"读取文档列表失败: {exc}") from exc
    for d in docs:
        d["origin"] = "uploaded" if documents.is_uploaded(d["source_file"]) else "corpus"
    return {"total": len(docs), "documents": docs}


@app.get("/api/documents/{source_file}")
def get_document(source_file: str):
    try:
        doc = documents.get_document(source_file)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"解析文档失败: {exc}") from exc
    if doc is None:
        raise HTTPException(status_code=404, detail=f"文档不存在: {source_file}")
    doc["origin"] = "uploaded" if documents.is_uploaded(source_file) else "corpus"
    doc["indexed"] = embedding.count_by_source(source_file)
    return doc


@app.delete("/api/documents/{source_file}")
def delete_document(source_file: str, remove_file: bool = False):
    try:
        return documents.delete_document(source_file, remove_file=remove_file)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"删除失败: {exc}") from exc


@app.post("/api/upload")
async def upload(file: UploadFile = File(...), embed_now: bool = True):
    """上传文档并（默认）立即向量化入库。"""
    if not config.corpus_ready():
        raise HTTPException(status_code=503, detail="语料目录不可用")
    try:
        content = await file.read()
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"读取上传文件失败: {exc}") from exc
    if not content:
        raise HTTPException(status_code=400, detail="文件为空")

    try:
        saved = documents.save_upload(file.filename or "untitled.md", content)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    result = {**saved, "embedded": False, "chunks": 0}
    if embed_now:
        try:
            info = documents.embed_document(saved["source_file"])
            # 注意：这里**不能**调 persist_and_close()。它会 stop 掉整个
            # Chroma system，让本进程后续所有检索报 tenant 不存在。
            # 服务进程的刷盘交给 lifespan 退出时统一处理。
            result.update({"embedded": True, "chunks": info["chunks"],
                           "with_vlm": info.get("with_vlm", 0)})
        except Exception as exc:
            result["embed_error"] = str(exc)[:300]
    return result


@app.post("/api/documents/{source_file}/embed")
def embed_document(source_file: str):
    """对已存在但未入库的文档做向量化。"""
    try:
        return documents.embed_document(source_file)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"入库失败: {exc}") from exc


@app.post("/api/search")
def search(body: SearchBody):
    """调试用检索。走完整链路：召回 → 重排 → 充分性判定。"""
    try:
        res = search_tool.run_search(
            body.query,
            top_k=body.top_k,
            recall_k=body.recall_k,
            score_threshold=body.score_threshold,
            keyword_boost=body.keyword_boost,
            doc_filter=body.doc_filter,
        )
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"检索失败: {exc}") from exc
    return {
        "query": body.query,
        "hits": res.sources,
        "sufficiency": res.sufficiency,
        "debug": res.debug,
        "ok": res.ok,
        "error": res.error,
    }


@app.post("/api/ask")
async def ask(body: AskBody):
    try:
        answer = ""
        final = {}
        started = time.time()
        history = [{"role": item.role, "content": item.content} for item in body.history]
        async for item in unified_agent.stream_answer(
            body.question,
            history=history,
            top_k=body.top_k or config.TOP_K,
            temperature=body.temperature,
            model=body.model,
        ):
            if item["event"] == "token":
                answer += item["data"].get("text", "")
            elif item["event"] == "final":
                final = item["data"]
            elif item["event"] == "error":
                raise RuntimeError(item["data"].get("message", "问答失败"))
        result = final or {"answer": answer}
        # 落库（失败不影响返回），返回 run_id 供前端定位
        run_id = qa_store.save_run(
            body.question,
            result.get("answer") or answer,
            question_id=body.question_id or "",
            rerun=body.rerun or "",
            model_name=body.model or config.DEEPSEEK_MODEL,
            snapshot=_run_snapshot(body.model),
            plan=result.get("plan"),
            events=result.get("trace_events"),
            tool_calls=result.get("tool_calls"),
            retrieval_stages=result.get("retrieval_stages"),
            river_summaries=result.get("river_summaries"),
            artifacts=result.get("artifacts"),
            references=result.get("references"),
            citation_validation=result.get("citation_validation"),
            latency_ms=int((time.time() - started) * 1000),
            timing=result.get("timing"),
            history=result.get("history"),
            thinking=result.get("thinking"),
            gold=body.gold,
        )
        result["run_id"] = run_id
        return result
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"问答失败: {exc}") from exc

def _persist_final_run(body: "AskBody", final_payload: dict, started: float) -> str:
    """把一次问答落库，返回 run_id。落库失败不影响回答本身。"""
    if not final_payload:
        return ""
    try:
        return qa_store.save_run(
            body.question,
            final_payload.get("answer") or "",
            question_id=body.question_id or "",
            rerun=body.rerun or "",
            model_name=body.model or config.DEEPSEEK_MODEL,
            snapshot=_run_snapshot(body.model),
            plan=final_payload.get("plan"),
            events=final_payload.get("trace_events"),
            tool_calls=final_payload.get("tool_calls"),
            retrieval_stages=final_payload.get("retrieval_stages"),
            river_summaries=final_payload.get("river_summaries"),
            artifacts=final_payload.get("artifacts"),
            references=final_payload.get("references"),
            citation_validation=final_payload.get("citation_validation"),
            latency_ms=int((time.time() - started) * 1000),
            timing=final_payload.get("timing"),
            history=final_payload.get("history"),
            thinking=final_payload.get("thinking"),
            gold=body.gold,
        ) or ""
    except Exception as exc:
        logger.warning("问答落库失败: %s", exc)
        return ""


@app.post("/api/ask/stream")
async def ask_stream(body: AskBody):
    history = [{"role": item.role, "content": item.content} for item in body.history]
    opts = {
        "top_k": body.top_k or config.TOP_K,
        "temperature": body.temperature,
        "history": history,
        "model": body.model,
    }

    async def gen():
        agen = unified_agent.stream_answer(body.question, **opts)
        pending: asyncio.Task | None = None
        started = time.time()
        final_payload: dict = {}
        saved_done = False
        try:
            while True:
                if pending is None:
                    pending = asyncio.ensure_future(agen.__anext__())
                done, _ = await asyncio.wait({pending}, timeout=SSE_KEEPALIVE_SECONDS)
                if not done:
                    # 心跳：避免 Vite 代理因长时间无数据而断开
                    yield ": keepalive\n\n"
                    continue
                task, pending = pending, None
                try:
                    item = task.result()
                except StopAsyncIteration:
                    break
                if item.get("event") == "final":
                    final_payload = item.get("data") or {}
                yield sse(item["event"], item["data"])
            # run_id 必须在 finally 之外发：finally 里 yield 对客户端不可靠
            # （流被客户端断开时 finally 才跑，那时已经没人听），
            # 前端拿不到 run_id 就查不出"这条会话是否已归档"。
            saved_id = _persist_final_run(body, final_payload, started)
            saved_done = bool(final_payload)
            if saved_id:
                yield sse("run_saved", {"run_id": saved_id})
        except Exception as exc:
            yield sse("error", {"message": str(exc)})
            yield sse("eof", {})
        finally:
            if pending and not pending.done():
                pending.cancel()
            await agen.aclose()
            if final_payload and not saved_done:
                _persist_final_run(body, final_payload, started)

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.get("/api/river/catalog")
def river_catalog():
    return river_service.catalog()


@app.get("/api/qa-records/stats")
def qa_records_stats():
    """问答记录落库情况，用于确认评测/复现是否留痕。"""
    return {"enabled": qa_store.enabled(), **qa_store.stats()}


@app.get("/api/qa-records")
def qa_records_list(
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    q: str = Query("", description="按问题文本模糊过滤"),
    rerun: str = Query("", description="按评测批次过滤"),
):
    """列出历史运行记录（兼容旧路径），前端用于回放对比历史。"""
    return qa_store.list_runs(
        limit=limit, offset=offset, keyword=q, rerun=rerun, category="manual",
    )


# ---- 运行记录（全量留痕）----

@app.get("/api/runs")
def runs_list(
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    q: str = Query("", description="按问题文本模糊过滤"),
    rerun: str = Query("", description="按评测批次过滤"),
    include_archived: bool = Query(False, description="是否包含已归档记录"),
    only_archived: bool = Query(False, description="只看已归档记录"),
    category: str = Query("", pattern="^(|manual|experiment)$", description="运行来源分类"),
):
    return qa_store.list_runs(
        limit=limit, offset=offset, keyword=q, rerun=rerun,
        include_archived=include_archived, only_archived=only_archived,
        category=category,
    )


@app.post("/api/runs/archive")
def runs_archive(body: dict[str, Any] | None = None):
    """归档：`{"ids": [...]}` 归档指定记录；不带 ids 时归档全部未归档记录并导出批次存档。"""
    body = body or {}
    ids = body.get("ids") or []
    if ids:
        n = qa_store.set_archived([str(x) for x in ids], True)
        return {"archived_rows": n, "batches": []}
    return qa_store.archive_all_unarchived()


@app.post("/api/runs/unarchive")
def runs_unarchive(body: dict[str, Any] | None = None):
    body = body or {}
    ids = body.get("ids") or []
    n = qa_store.set_archived([str(x) for x in ids], False)
    return {"unarchived_rows": n}


@app.get("/api/runs/archive/summary")
def runs_archive_summary():
    """归档总览：按批次统计已归档 / 未归档数量。"""
    return {"batches": qa_store.list_reruns()}


@app.get("/api/runs/reruns")
def runs_reruns():
    """列出所有评测批次及统计。"""
    return {"items": qa_store.list_reruns()}


@app.get("/api/runs/{run_id}")
def runs_detail(run_id: str):
    detail = qa_store.get_run(run_id)
    if not detail:
        raise HTTPException(status_code=404, detail="记录不存在")
    return detail


@app.get("/api/runs-archived")
def runs_archived(ids: str = ""):
    """给定 run_id 列表（逗号分隔），返回其中已归档的那些。

    对话页左侧栏用它过滤掉已归档的会话——不用拉全表。
    """
    wanted = [item.strip() for item in (ids or "").split(",") if item.strip()]
    if not wanted:
        return {"archived": []}
    return {"archived": qa_store.archived_ids(wanted)}


@app.get("/api/runs/{run_id}/artifacts/{artifact_id}")
def runs_artifact(run_id: str, artifact_id: str):
    """按 artifact id 取回图表/地图内容。"""
    detail = qa_store.get_run(run_id)
    if not detail:
        raise HTTPException(status_code=404, detail="记录不存在")
    for art in detail.get("artifacts") or []:
        if str(art.get("id")) == str(artifact_id):
            content = qa_store.read_artifact(art.get("path") or "")
            if content is None:
                raise HTTPException(status_code=404, detail="产物文件不存在")
            return {"id": artifact_id, "kind": art.get("kind"), "content": content,
                    "summary": art.get("summary")}
    raise HTTPException(status_code=404, detail="产物不存在")


@app.delete("/api/runs/{run_id}")
def runs_delete(run_id: str):
    if not qa_store.delete_run(run_id):
        raise HTTPException(status_code=404, detail="记录不存在")
    return {"deleted": run_id}


@app.post("/api/runs/scores")
def runs_update_scores(payload: dict):
    """评测完成后回填得分：{rerun, scores: {question_id: {...}}}"""
    scores = payload.get("scores") or {}
    rerun = payload.get("rerun") or ""
    updated = qa_store.update_scores(scores, rerun=rerun)
    return {"updated": updated}


@app.delete("/api/runs")
def runs_clear():
    """清空所有运行记录与产物（重跑前使用）。"""
    return qa_store.clear_all()


@app.delete("/api/qa-records/{record_id}")
def qa_records_delete(record_id: int):
    ok = qa_store.delete_record(str(record_id))
    if not ok:
        raise HTTPException(status_code=404, detail="记录不存在")
    return {"deleted": record_id}


@app.get("/api/tables")
def river_tables():
    from river import db_tools
    schema = db_tools.describe_schema()
    return {
        "database": str(config.RIVER_DB_PATH),
        "tables": sorted(schema.get("tables", {}).keys()),
        "views": sorted(schema.get("views", {}).keys()),
        "row_counts": {
            **{name: value.get("row_count") for name, value in schema.get("tables", {}).items()},
            **{name: value.get("row_count") for name, value in schema.get("views", {}).items()},
        },
    }


@app.get("/api/river/geometry")
def river_geometry():
    return network_map.load_geometry()


@app.get("/api/river/map")
def river_map(
    reaches: str = Query(""),
    highlight_reaches: str = Query(""),
    show_gridpoints: bool = Query(False),
    context: bool = Query(False),
):
    split = lambda value: [item.strip() for item in value.replace("，", ",").split(",") if item.strip()]
    focus = split(reaches)
    highlighted = split(highlight_reaches)
    svg = network_map.render_network_svg(
        title="河网示意图",
        reaches=focus,
        highlight_reaches=highlighted,
        show_gridpoints=show_gridpoints,
        context=context,
    )
    return {
        "kind": "svg", "svg": svg,
        "summary": network_map.network_summary(),
        "scope": "reaches" if focus else "network",
    }


@app.post("/api/advanced/river/stream")
async def advanced_river_stream(body: AskBody):
    """Optional DeepAgents terminal mode for complex investigations."""
    try:
        from advanced import advanced_river_agent
    except Exception as exc:
        raise HTTPException(503, f"高级河网Agent不可用: {exc}") from exc

    async def gen():
        history = [{"role": item.role, "content": item.content} for item in body.history]
        generator = advanced_river_agent.stream_agent_answer(body.question, history)
        pending = None
        try:
            while True:
                if pending is None:
                    pending = asyncio.ensure_future(generator.__anext__())
                done, _ = await asyncio.wait({pending}, timeout=config.SSE_KEEPALIVE_SECONDS)
                if not done:
                    yield ": keepalive\n\n"
                    continue
                task, pending = pending, None
                try:
                    event = task.result()
                except StopAsyncIteration:
                    break
                yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
        finally:
            if pending and not pending.done():
                pending.cancel()
            await generator.aclose()
        yield 'data: {"type":"eof"}\n\n'

    return StreamingResponse(gen(), media_type="text/event-stream")


app.include_router(local_models.router)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("api.main:app", host="127.0.0.1", port=config.PORT, reload=False)
