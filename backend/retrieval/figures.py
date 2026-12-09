# -*- coding: utf-8 -*-
"""VLM 离线图片理解管线。

为什么需要这一步：
本语料的 954 条"表N"题注对应 0 个 markdown 表格——表格全是截图。
bge-m3 对图片无能为力，必须先用 VLM 把图片转成文本，才能进入向量检索。

设计要点：
- **一次性离线任务**：结果落盘到 data/figures.jsonl，查询时零成本
- **断点续跑**：按图片相对路径做键，已完成的直接跳过
- **单图失败不影响整批**：失败也写记录（status=failed），便于排查与重试
- 提示词经过实测优化：不加"只输出表格"约束时模型会加前言，耗时从 17.6s 涨到 45.7s
"""
from __future__ import annotations

import base64
import json
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Callable

import httpx

from core import config

# 实测：短而硬的指令能显著降低输出长度与耗时
PROMPT_TABLE = (
    "Transcribe this table image into a markdown table. "
    "Output ONLY the table, no explanation, no code fence."
)
PROMPT_FIGURE = (
    "Describe this scientific figure concisely in Chinese: chart type, axes, "
    "the trend or comparison it shows, and key numbers if readable. "
    "Output only the description."
)

TABLE_HINT = ("表", "Tab", "TAB", "Table")


class VLMError(RuntimeError):
    pass


def _b64(path: Path) -> str:
    return base64.b64encode(path.read_bytes()).decode("ascii")


def _guess_prompt(caption: str, rel_path: str) -> tuple[str, str]:
    """根据图题猜类型，返回 (prompt, kind)。"""
    cap = (caption or "").strip()
    if cap.startswith("表"):
        return PROMPT_TABLE, "table"
    if cap.startswith("图"):
        return PROMPT_FIGURE, "figure"
    # 无图题：按文件名所在目录无法判断，默认按图描述
    return PROMPT_FIGURE, "figure"


def describe_image(
    image_path: Path,
    caption: str = "",
    client: httpx.Client | None = None,
) -> dict:
    """调用 VLM 描述单张图片。返回 {text, kind, ms}。"""
    prompt, kind = _guess_prompt(caption, image_path.name)
    payload = {
        "model": config.VLM_MODEL,
        "prompt": prompt,
        "images": [_b64(image_path)],
        "stream": False,
        "think": False,
        "options": {"temperature": 0, "num_predict": 1600},
    }
    started = time.time()
    own = client is None
    c = client or httpx.Client(base_url=config.OLLAMA_BASE_URL, timeout=config.VLM_TIMEOUT)
    try:
        r = c.post("/api/generate", json=payload)
        r.raise_for_status()
        text = (r.json().get("response") or "").strip()
    except Exception as exc:
        raise VLMError(str(exc)) from exc
    finally:
        if own:
            c.close()
    return {"text": text, "kind": kind, "ms": int((time.time() - started) * 1000)}


def load_done(path: Path | None = None) -> dict[str, dict]:
    """读取已完成的图片记录（用于断点续跑）。"""
    path = path or config.FIGURES_JSONL
    done: dict[str, dict] = {}
    if not path.exists():
        return done
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if rec.get("image"):
                done[rec["image"]] = rec
    return done


def build_figures(
    limit: int | None = None,
    only_tables: bool = False,
    workers: int | None = None,
    progress: Callable[[int, int, str], None] | None = None,
) -> dict:
    """批量跑 VLM。

    only_tables: 只处理图题为"表N"的图片（954 张，约 1-2 小时）
    limit:       只处理前 N 张（用于先抽样验证）
    """
    corpus = config.CORPUS_ROOT
    img_root = corpus / "images"
    if not img_root.is_dir():
        raise VLMError(f"图片目录不存在: {img_root}")

    # 从 md 里收集「图片 -> 图题」的映射
    from . import parser as doc_parser

    caption_map: dict[str, str] = {}
    for md in sorted(corpus.glob("*.md")):
        _, blocks = doc_parser.parse_markdown(md, corpus)
        for b in blocks:
            if not b.images:
                continue
            cap = b.figure_caption or b.table_caption
            for img in b.images:
                if cap and img not in caption_map:
                    caption_map[img] = cap

    # 收集待处理图片
    targets: list[tuple[str, Path, str]] = []
    for img in sorted(img_root.rglob("*.jpg")):
        rel = img.relative_to(corpus).as_posix()
        cap = caption_map.get(rel, "")
        if only_tables and not cap.startswith("表"):
            continue
        targets.append((rel, img, cap))

    done = load_done()
    pending = [t for t in targets if t[0] not in done]
    if limit:
        pending = pending[:limit]

    workers = workers or config.VLM_CONCURRENCY
    stats = {"total": len(targets), "skipped": len(targets) - len(pending),
             "todo": len(pending), "ok": 0, "failed": 0}
    if not pending:
        stats["message"] = "没有待处理图片（全部已完成）"
        return stats

    out_path = config.FIGURES_JSONL
    lock_f = out_path.open("a", encoding="utf-8")

    def work(item: tuple[str, Path, str]) -> dict:
        rel, path, cap = item
        rec_base = {"image": rel, "caption": cap, "model": config.VLM_MODEL}
        try:
            res = describe_image(path, cap)
            return {**rec_base, "text": res["text"], "kind": res["kind"],
                    "ms": res["ms"], "status": "ok" if res["text"] else "empty"}
        except Exception as exc:
            return {**rec_base, "text": "", "kind": "unknown", "ms": 0,
                    "status": "failed", "error": str(exc)[:300]}

    try:
        with ThreadPoolExecutor(max_workers=workers) as ex:
            futures = {ex.submit(work, t): t for t in pending}
            for i, fut in enumerate(as_completed(futures), 1):
                rec = fut.result()
                out_path_write = json.dumps(rec, ensure_ascii=False)
                lock_f.write(out_path_write + "\n")
                lock_f.flush()
                if rec["status"] in ("ok", "empty"):
                    stats["ok"] += 1
                else:
                    stats["failed"] += 1
                if progress and (i % 10 == 0 or i == len(pending)):
                    progress(i, len(pending), rec["image"])
    finally:
        lock_f.close()
    return stats


def figure_index(records: dict[str, dict] | None = None) -> dict[str, str]:
    """返回 {图片相对路径: VLM 文本}，供入库时拼进 chunk。"""
    recs = records if records is not None else load_done()
    return {k: v.get("text", "") for k, v in recs.items() if v.get("text")}


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------


def main() -> int:
    """用法：
        python figures.py --limit 5     # 先跑 5 张验证效果
        python figures.py --tables      # 只跑图题为"表N"的图片（约 954 张）
        python figures.py               # 全部
        python figures.py --status      # 只看进度
    """
    import argparse
    import sys

    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0, help="只处理前 N 张")
    ap.add_argument("--tables", action="store_true", help="只处理表格类图片")
    ap.add_argument("--workers", type=int, default=0, help="并发数")
    ap.add_argument("--status", action="store_true", help="只看进度统计")
    args = ap.parse_args()

    done = load_done()
    ok = sum(1 for v in done.values() if v.get("status") == "ok")
    failed = sum(1 for v in done.values() if v.get("status") == "failed")

    if args.status:
        print(f"已完成记录: {len(done)} 条（成功 {ok} / 失败 {failed}）")
        print(f"结果文件: {config.FIGURES_JSONL}")
        return 0

    if not config.VLM_ENABLED:
        print("[错误] VLM_ENABLED=0，请在 .env 中开启", file=sys.stderr)
        return 2

    print(f"模型 {config.VLM_MODEL} @ {config.OLLAMA_BASE_URL}")
    print(f"已有记录 {len(done)} 条（成功 {ok} / 失败 {failed}），将跳过已完成项")
    print()

    def prog(i: int, total: int, name: str) -> None:
        pct = i / total * 100 if total else 0
        print(f"  [{i}/{total}] {pct:5.1f}%  {name[:60]}")

    stats = build_figures(
        limit=args.limit or None,
        only_tables=args.tables,
        workers=args.workers or None,
        progress=prog,
    )
    print()
    print(f"总数 {stats['total']}，跳过 {stats['skipped']}，本次处理 {stats['todo']}")
    print(f"成功 {stats['ok']}，失败 {stats['failed']}")
    if stats.get("message"):
        print(stats["message"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
