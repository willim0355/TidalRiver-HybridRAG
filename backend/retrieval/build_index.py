# -*- coding: utf-8 -*-
"""建库入口：md 解析 → VLM 图注注入 → 切分 → bge-m3 向量化 → ChromaDB。

用法：
    python build_index.py                # 全量建库（重建集合）
    python build_index.py --no-vlm       # 不注入 VLM 结果（纯文本 + 图题）
    python build_index.py --append       # 追加而不清空（增量）
    python build_index.py --limit 5      # 只处理前 5 篇（快速验证）
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from core import config
from . import embedding
from . import figures
from . import parser as doc_parser


def iter_chunk_payloads(doc_paths: list[Path], vlm_map: dict[str, str]):
    """产出 (chunk_id, text, metadata)。VLM 文本会被拼进 chunk 正文。"""
    for md in doc_paths:
        try:
            title, blocks = doc_parser.parse_markdown(md, config.CORPUS_ROOT)
            chunks = list(doc_parser.build_chunks(title, blocks, md.stem))
        except Exception as exc:
            print(f"  [skip] {md.name}: {exc}", file=sys.stderr)
            continue
        for ch in chunks:
            text = ch.text
            # 把 VLM 对图片的理解拼进 chunk，使图表内容可被检索
            vlm_parts = []
            for img in ch.images:
                v = vlm_map.get(img)
                if v:
                    vlm_parts.append(f"[图表内容] {v}")
            if vlm_parts:
                text = text + "\n" + "\n".join(vlm_parts)
            meta = ch.to_metadata()
            # Chroma metadata 只能是 str/int/float/bool
            meta["n_images"] = len(ch.images)
            yield ch.chunk_id, text, meta


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--append", action="store_true", help="追加不清空")
    ap.add_argument("--no-vlm", action="store_true", help="不注入 VLM 结果")
    ap.add_argument("--limit", type=int, default=0, help="只处理前 N 篇")
    args = ap.parse_args()

    started = time.time()

    if not config.corpus_ready():
        print(f"[错误] 语料目录不存在: {config.CORPUS_ROOT}", file=sys.stderr)
        return 2

    # 1) 探测 embedding 服务
    print("[1/4] 检查 bge-m3 ...")
    diag = embedding.check_embedding_service()
    if not diag["ok"]:
        print(f"  [错误] {diag.get('detail')}", file=sys.stderr)
        print(f"  可用模型: {diag.get('available_models')}", file=sys.stderr)
        return 3
    print(f"  OK  {config.EMBED_MODEL} @ {config.OLLAMA_BASE_URL} (dim={config.EMBED_DIM})")

    # 2) 收集文档
    docs = sorted(config.CORPUS_ROOT.glob("*.md"))
    if args.limit:
        docs = docs[: args.limit]
    print(f"[2/4] 文档 {len(docs)} 篇")

    # 3) VLM 结果
    vlm_map: dict[str, str] = {}
    if not args.no_vlm:
        recs = figures.load_done()
        vlm_map = figures.figure_index(recs)
        print(f"[3/4] VLM 已完成 {len(vlm_map)} 张（来自 {config.FIGURES_JSONL}）")
        if not vlm_map:
            print("      提示：先跑 `python figures.py --tables` 生成图表理解，否则表格内容不可检索")
    else:
        print("[3/4] 跳过 VLM（--no-vlm）")

    # 4) 建库
    print("[4/4] 切分 + 向量化 + 写入 Chroma ...")
    if args.append:
        col = embedding.get_collection()
        print(f"  追加模式，当前集合已有 {col.count()} 条")
    else:
        embedding.reset_collection()
        print("  已重建集合")

    # persist=False：先不刷盘，等统计完再刷（刷盘会让本进程 client 失效）
    total = embedding.upsert_chunks(iter_chunk_payloads(docs, vlm_map), persist=False)
    stats = embedding.collection_stats()
    # 收尾：把 HNSW 段写盘。必须在所有 Chroma 操作之后
    embedding.persist_and_close()
    elapsed = time.time() - started

    print()
    print(f"完成：写入 {total} 个 chunk，用时 {elapsed:.1f}s")
    print(f"集合 {stats['name']} 当前 {stats['count']} 条")
    print(f"目录 {stats['dir']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
