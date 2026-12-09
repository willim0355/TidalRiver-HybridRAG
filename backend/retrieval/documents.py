# -*- coding: utf-8 -*-
"""文档管理：列表 / 详情 / 切分可视化 / 上传入库 / 删除。

设计要点：
- **切分可视化**必须与真实入库路径同源，否则用户看到的切分和实际检索引出的
  切分会对不上。这里统一调用 parser.build_chunks，不另写一套预览逻辑。
- 上传的文档复制到 CORPUS_ROOT 下，与原始语料并列，这样重建索引时自然包含它。
  同时记录 uploads.json 以便在界面上区分"原始语料 / 用户上传"。
- 上传后增量写入 Chroma（不重建全库），返回新增 chunk 数供前端展示进度。
"""
from __future__ import annotations

import json
import re
import shutil
import time
from pathlib import Path

from core import config
from . import embedding
from . import figures
from . import parser as doc_parser

UPLOADS_MANIFEST = config.DATA_DIR / "uploads.json"
ALLOWED_SUFFIXES = {".md", ".markdown", ".txt"}


# --------------------------------------------------------------------------
# 上传清单
# --------------------------------------------------------------------------


def _load_manifest() -> dict:
    if UPLOADS_MANIFEST.exists():
        try:
            return json.loads(UPLOADS_MANIFEST.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def _save_manifest(data: dict) -> None:
    UPLOADS_MANIFEST.parent.mkdir(parents=True, exist_ok=True)
    UPLOADS_MANIFEST.write_text(
        json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def _safe_name(name: str) -> str:
    """把上传文件名清洗成安全的名字，保留中文。"""
    name = Path(name).name
    name = re.sub(r"[\x00-\x1f<>:\"/\\|?*]", "_", name)
    name = name.strip(" .")
    return name or "untitled.md"


# --------------------------------------------------------------------------
# 文档列表 / 详情
# --------------------------------------------------------------------------


def list_documents() -> list[dict]:
    """列出所有文档（原始语料 + 用户上传），附带 chunk 数与图片数。

    chunk 数是实时切分统计，保证与入库结果一致。
    """
    manifest = _load_manifest()
    docs: list[dict] = []

    for md in sorted(config.CORPUS_ROOT.glob("*.md")):
        stem = md.stem
        try:
            title, blocks = doc_parser.parse_markdown(md, config.CORPUS_ROOT)
            chunks = list(doc_parser.build_chunks(title, blocks, stem))
        except Exception as exc:
            docs.append({
                "source_file": stem, "doc_title": stem, "size": md.stat().st_size,
                "chunks": 0, "images": 0, "origin": "corpus", "error": str(exc)[:200],
                "modified": md.stat().st_mtime,
            })
            continue
        all_imgs = {i for b in blocks for i in b.images}
        docs.append({
            "source_file": stem,
            "doc_title": title,
            "size": md.stat().st_size,
            "chunks": len(chunks),
            "images": len(all_imgs),
            "origin": "corpus",
            "modified": md.stat().st_mtime,
        })
    return docs


def get_document(source_file: str) -> dict | None:
    """取单篇文档的解析结果 + 切分明细（供前端可视化）。"""
    path = config.CORPUS_ROOT / f"{source_file}.md"
    if not path.exists():
        return None

    title, blocks = doc_parser.parse_markdown(path, config.CORPUS_ROOT)
    chunks = list(doc_parser.build_chunks(title, blocks, source_file))

    n_img_blocks = sum(1 for b in blocks if b.images)
    n_heads = sum(1 for b in blocks if b.kind == "heading")
    all_imgs = {i for b in blocks for i in b.images}

    chunk_rows = []
    for c in chunks:
        chunk_rows.append({
            "chunk_id": c.chunk_id,
            "index": c.chunk_id.rsplit("#c", 1)[-1],
            "heading_path": c.heading_path,
            "heading_str": " > ".join(c.heading_path),
            "length": len(c.text),
            "chunk_type": c.chunk_type,
            "images": c.images,
            "text": c.text,
            "preview": c.text[:160].replace("\n", " "),
        })

    return {
        "source_file": source_file,
        "doc_title": title,
        "size": path.stat().st_size,
        "stats": {
            "blocks": len(blocks),
            "headings": n_heads,
            "image_blocks": n_img_blocks,
            "unique_images": len(all_imgs),
            "chunks": len(chunks),
            "avg_len": round(sum(len(c.text) for c in chunks) / max(1, len(chunks))),
            "max_len": max((len(c.text) for c in chunks), default=0),
            "min_len": min((len(c.text) for c in chunks), default=0),
            "over_limit": sum(1 for c in chunks if len(c.text) > config.CHUNK_MAX_CHARS),
        },
        "params": {
            "chunk_max_chars": config.CHUNK_MAX_CHARS,
            "chunk_overlap": config.CHUNK_OVERLAP,
        },
        "chunks": chunk_rows,
    }


# --------------------------------------------------------------------------
# 上传入库
# --------------------------------------------------------------------------


def save_upload(filename: str, content: bytes) -> dict:
    """保存上传文件到语料目录（不立即向量化）。"""
    safe = _safe_name(filename)
    suffix = Path(safe).suffix.lower()
    if suffix not in ALLOWED_SUFFIXES:
        raise ValueError(f"不支持的文件类型 {suffix}，仅支持 .md / .markdown / .txt")

    # 统一存成 .md，避免下游只扫 *.md
    stem = Path(safe).stem
    target = config.CORPUS_ROOT / f"{stem}.md"
    # 重名不覆盖，加数字后缀
    n = 1
    while target.exists():
        n += 1
        target = config.CORPUS_ROOT / f"{stem}_{n}.md"

    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            text = content.decode("gbk")
        except UnicodeDecodeError as exc:
            raise ValueError("文件不是 UTF-8 或 GBK 编码，无法解析") from exc

    target.write_text(text, encoding="utf-8")

    manifest = _load_manifest()
    manifest[target.stem] = {
        "original_name": filename,
        "saved_as": target.name,
        "uploaded_at": time.time(),
        "size": len(content),
    }
    _save_manifest(manifest)

    return {
        "source_file": target.stem,
        "saved_path": str(target),
        "renamed": target.stem != Path(safe).stem,
        "size": len(content),
    }


def embed_document(source_file: str, use_vlm: bool = True) -> dict:
    """对单个已保存的文档做切分 + 向量化 + 写入 Chroma。"""
    path = config.CORPUS_ROOT / f"{source_file}.md"
    if not path.exists():
        raise FileNotFoundError(f"文档不存在: {source_file}.md")

    from .build_index import iter_chunk_payloads

    vlm_map = figures.figure_index() if use_vlm else {}
    payloads = list(iter_chunk_payloads([path], vlm_map))

    # build_chunks 会丢弃 < MIN_CHUNK_CHARS 的碎片（用于过滤页码等噪声）。
    # 但用户上传的可能是很短的通知/摘要，整篇都可能被丢掉 —— 这时退化为
    # "整篇作为一个 chunk"，避免静默入库 0 条。
    if not payloads:
        title, blocks = doc_parser.parse_markdown(path, config.CORPUS_ROOT)
        body = "\n".join(b.text for b in blocks if b.text.strip()).strip()
        if not body:
            raise ValueError("文档没有可提取的正文内容")
        meta = {
            "doc_title": title,
            "heading_path": "",
            "chunk_type": "text",
            "source_file": source_file,
            "images": "",
            "n_images": 0,
        }
        payloads = [(f"{source_file}#c0001", f"【{title}】\n{body}", meta)]

    # persist=False，由调用方在所有操作结束后统一刷盘
    total = embedding.upsert_chunks(payloads, persist=False)
    return {
        "source_file": source_file,
        "chunks": total,
        "with_vlm": sum(1 for _, t, _ in payloads if "[图表内容]" in t),
    }


def delete_document(source_file: str, remove_file: bool = False) -> dict:
    """从向量库删除某文档的所有 chunk，可选同时删除源文件。"""
    deleted_chunks = embedding.delete_by_source(source_file)

    removed_file = False
    manifest = _load_manifest()
    if source_file in manifest:
        path = config.CORPUS_ROOT / f"{source_file}.md"
        if remove_file and path.exists():
            path.unlink()
            removed_file = True
        manifest.pop(source_file, None)
        _save_manifest(manifest)
    elif remove_file:
        path = config.CORPUS_ROOT / f"{source_file}.md"
        if path.exists():
            path.unlink()
            removed_file = True

    return {"source_file": source_file, "deleted_chunks": deleted_chunks,
            "removed_file": removed_file}


def is_uploaded(source_file: str) -> bool:
    return source_file in _load_manifest()
