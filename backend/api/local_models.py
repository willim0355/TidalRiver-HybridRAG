# -*- coding: utf-8 -*-
"""本机 Ollama 模型列表：供对话页选择本地模型回答。"""
from __future__ import annotations

from typing import Any

import httpx
from fastapi import APIRouter, HTTPException

from core import config


router = APIRouter()
EMBEDDING_MODEL_HINTS = (
    "bge-", "nomic-embed", "mxbai-embed", "all-minilm", "snowflake-arctic-embed",
)


def _is_chat_model(name: str) -> bool:
    base = (name or "").lower().split(":", 1)[0]
    return bool(base) and not any(base.startswith(hint) for hint in EMBEDDING_MODEL_HINTS)


async def get_local_chat_models() -> list[dict[str, Any]]:
    try:
        async with httpx.AsyncClient(base_url=config.OLLAMA_BASE_URL, timeout=10.0) as client:
            response = await client.get("/api/tags")
            response.raise_for_status()
            rows = response.json().get("models") or []
    except Exception as exc:
        raise HTTPException(503, f"无法连接本机 Ollama: {exc}") from exc

    models = []
    for row in rows:
        name = str(row.get("name") or row.get("model") or "")
        if not _is_chat_model(name):
            continue
        details = row.get("details") or {}
        models.append({
            "name": name,
            "size": int(row.get("size") or 0),
            "modified_at": row.get("modified_at"),
            "family": details.get("family") or details.get("families", [None])[0],
            "parameter_size": details.get("parameter_size"),
            "quantization_level": details.get("quantization_level"),
        })
    return sorted(models, key=lambda item: item["name"].lower())


@router.get("/api/local-models")
async def list_local_models():
    models = await get_local_chat_models()
    return {"models": models, "total": len(models), "ollama_base_url": config.OLLAMA_BASE_URL}
