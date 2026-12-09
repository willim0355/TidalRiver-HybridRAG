# -*- coding: utf-8 -*-
"""bge-m3 向量化（走本机 Ollama）+ ChromaDB 读写。

设计要点（与 README 里的注意事项一致）：
- **不使用** Chroma 内置的 embedding function。单独 pip 安装的 chromadb 只带
  onnxruntime 的默认 MiniLM（384 维），与 bge-m3（1024 维）向量空间不兼容，
  会自动产出垃圾检索结果且不报错。这里自己调 Ollama 生成向量再 upsert。
- 集合名带模型名（config.COLLECTION_NAME），换模型即换集合，避免新旧向量混用。
- 距离用 cosine；Chroma 返回的 distance ∈ [0,2]，转相似度 = 1 - distance。
"""
from __future__ import annotations

import hashlib
from typing import Iterable, Sequence

import httpx

from core import config


class EmbedError(RuntimeError):
    pass


def _client() -> httpx.Client:
    return httpx.Client(base_url=config.OLLAMA_BASE_URL, timeout=300.0)


def check_embedding_service() -> dict:
    """探测 Ollama 与 bge-m3 是否可用，返回诊断信息。"""
    try:
        with _client() as c:
            r = c.get("/api/tags")
            r.raise_for_status()
            models = [m.get("name", "") for m in r.json().get("models", [])]
            want = config.EMBED_MODEL
            hit = any(m == want or m.startswith(want + ":") for m in models)
            return {
                "ok": hit,
                "base_url": config.OLLAMA_BASE_URL,
                "model": want,
                "available_models": models,
                "detail": "" if hit else f"模型 {want} 不在 Ollama 列表里",
            }
    except Exception as exc:
        return {"ok": False, "base_url": config.OLLAMA_BASE_URL, "model": config.EMBED_MODEL,
                "detail": f"无法连接 Ollama: {exc}", "available_models": []}


def embed_texts(texts: Sequence[str], batch_size: int | None = None) -> list[list[float]]:
    """批量向量化。返回与输入等长的向量列表。"""
    if not texts:
        return []
    bs = batch_size or config.EMBED_BATCH
    out: list[list[float]] = []
    with _client() as c:
        for i in range(0, len(texts), bs):
            chunk = list(texts[i : i + bs])
            # 空文本会让 bge-m3 产生无意义向量，用占位符兜底
            chunk = [t if t.strip() else "(空)" for t in chunk]
            try:
                r = c.post(
                    "/api/embed",
                    json={"model": config.EMBED_MODEL, "input": chunk},
                )
                r.raise_for_status()
                data = r.json()
            except Exception as exc:
                raise EmbedError(f"Ollama embedding 失败 (batch {i//bs}): {exc}") from exc
            vecs = data.get("embeddings") or []
            if len(vecs) != len(chunk):
                raise EmbedError(
                    f"返回向量数不匹配: 期望 {len(chunk)} 实得 {len(vecs)}"
                )
            for v in vecs:
                if len(v) != config.EMBED_DIM:
                    raise EmbedError(
                        f"向量维度 {len(v)} != 期望 {config.EMBED_DIM}。"
                        f"请检查 EMBED_MODEL 是否真的是 bge-m3"
                    )
            out.extend(vecs)
    return out


def embed_query(text: str) -> list[float]:
    vecs = embed_texts([text])
    return vecs[0]


# --------------------------------------------------------------------------
# ChromaDB
# --------------------------------------------------------------------------


def get_client():
    import chromadb

    return chromadb.PersistentClient(path=str(config.CHROMA_DIR))


def close_client(client) -> None:
    """把待写的 HNSW 段刷盘并关闭。

    Chroma 1.5.x (Rust 后端) 不会在 upsert 返回时立刻把 HNSW 图写进
    <segment>/data_level0.bin —— 它要等 compaction。进程若在 compaction
    前直接退出，磁盘上只剩 index_metadata.pickle，下次打开就会报
    "Error loading hnsw index"。

    `_system.stop()` 是唯一的显式刷盘入口，实测会写出 data_level0.bin /
    header.bin / link_lists.bin。**副作用**：它会同时让当前进程里所有
    Chroma client 失效（再建 client 会报 tenant 不存在），所以必须在
    本进程所有 Chroma 操作结束后才调用。
    """
    system = getattr(client, "_system", None)
    if system is not None and hasattr(system, "stop"):
        system.stop()


_ACTIVE_CLIENT = None
_COLLECTION_REVISION = 0


def _bump_collection_revision() -> None:
    global _COLLECTION_REVISION
    _COLLECTION_REVISION += 1


def collection_revision() -> int:
    """Return the process-local collection revision for retrieval caches."""
    return _COLLECTION_REVISION


def _shared_client():
    """进程内复用同一个 client，避免多处 PersistentClient 各自持有句柄。"""
    global _ACTIVE_CLIENT
    if _ACTIVE_CLIENT is None:
        _ACTIVE_CLIENT = get_client()
    return _ACTIVE_CLIENT


def persist_and_close() -> None:
    """在进程收尾（建库结束）时调用：刷盘并使 client 失效。"""
    global _ACTIVE_CLIENT
    if _ACTIVE_CLIENT is not None:
        close_client(_ACTIVE_CLIENT)
        _ACTIVE_CLIENT = None


def get_collection(create: bool = True):
    client = _shared_client()
    if create:
        return client.get_or_create_collection(
            name=config.COLLECTION_NAME,
            metadata={"hnsw:space": "cosine", "embed_model": config.EMBED_MODEL},
        )
    return client.get_collection(config.COLLECTION_NAME)


def reset_collection() -> None:
    """删除并重建集合（重建索引用）。

    注意：这里不能 close_client —— 调用方（build_index）随后会继续用
    新的 client 写入，提前关闭会让 tenant 连接失效。
    """
    client = _shared_client()
    try:
        client.delete_collection(config.COLLECTION_NAME)
    except Exception:
        pass
    collection = client.get_or_create_collection(
        name=config.COLLECTION_NAME,
        metadata={"hnsw:space": "cosine", "embed_model": config.EMBED_MODEL},
    )
    _bump_collection_revision()
    return collection


def collection_stats() -> dict:
    try:
        col = get_collection(create=False)
        return {
            "exists": True,
            "name": config.COLLECTION_NAME,
            "count": col.count(),
            "dir": str(config.CHROMA_DIR),
        }
    except Exception as exc:
        return {
            "exists": False,
            "name": config.COLLECTION_NAME,
            "count": 0,
            "dir": str(config.CHROMA_DIR),
            "detail": str(exc)[:200],
        }


def upsert_chunks(items: Iterable[tuple[str, str, dict]], batch: int = 64,
                  persist: bool = True) -> int:
    """写入 chunk。

    items: (chunk_id, text, metadata) 迭代器。
    分批调用 Ollama 生成向量后 upsert，避免一次性占满内存。

    persist=True 时在**写完后**刷盘（调用方此进程不应再有 Chroma 操作）。
    若调用方还要继续查询，传 persist=False，最后自行调用
    persist_and_close()。
    """
    client = _shared_client()
    col = client.get_or_create_collection(
        name=config.COLLECTION_NAME,
        metadata={"hnsw:space": "cosine", "embed_model": config.EMBED_MODEL},
    )
    buf_ids: list[str] = []
    buf_texts: list[str] = []
    buf_metas: list[dict] = []
    total = 0

    def flush() -> None:
        nonlocal total
        if not buf_ids:
            return
        vecs = embed_texts(buf_texts)
        col.upsert(ids=buf_ids, embeddings=vecs, documents=buf_texts, metadatas=buf_metas)
        total += len(buf_ids)
        buf_ids.clear()
        buf_texts.clear()
        buf_metas.clear()

    for cid, text, meta in items:
        buf_ids.append(cid)
        buf_texts.append(text)
        buf_metas.append(meta)
        if len(buf_ids) >= batch:
            flush()
    flush()
    if total:
        _bump_collection_revision()
    if persist:
        persist_and_close()
    return total


def count_by_source(source_file: str) -> int:
    """统计某文档已入库的 chunk 数。"""
    try:
        col = get_collection(create=False)
        res = col.get(where={"source_file": source_file})
        return len(res.get("ids") or [])
    except Exception:
        return 0


def query(embedding: list[float], n_results: int, where: dict | None = None) -> list[dict]:
    """向量检索，返回 [{id, text, metadata, score}]。"""
    col = get_collection(create=False)
    res = col.query(
        query_embeddings=[embedding],
        n_results=max(1, n_results),
        where=where or None,
        include=["documents", "metadatas", "distances"],
    )
    out: list[dict] = []
    ids = (res.get("ids") or [[]])[0]
    docs = (res.get("documents") or [[]])[0]
    metas = (res.get("metadatas") or [[]])[0]
    dists = (res.get("distances") or [[]])[0]
    for i, cid in enumerate(ids):
        dist = dists[i] if i < len(dists) else 1.0
        out.append(
            {
                "id": cid,
                "text": docs[i] if i < len(docs) else "",
                "metadata": metas[i] if i < len(metas) else {},
                "distance": dist,
                "score": max(0.0, 1.0 - float(dist)),
            }
        )
    return out


def all_documents() -> list[dict]:
    """Return all indexed documents for the in-memory lexical index."""
    col = get_collection(create=False)
    res = col.get(include=["documents", "metadatas"])
    ids = res.get("ids") or []
    docs = res.get("documents") or []
    metas = res.get("metadatas") or []
    return [
        {
            "id": cid,
            "text": docs[i] if i < len(docs) else "",
            "metadata": metas[i] if i < len(metas) else {},
        }
        for i, cid in enumerate(ids)
    ]


def delete_by_source(source_file: str) -> int:
    """Delete all chunks for one source and invalidate retrieval caches."""
    col = get_collection(create=False)
    existing = col.get(where={"source_file": source_file})
    ids = existing.get("ids") or []
    if ids:
        col.delete(ids=ids)
        _bump_collection_revision()
    return len(ids)
