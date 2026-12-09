# -*- coding: utf-8 -*-
"""问答运行记录持久化（run 级全量留痕）。

设计目标：**测试全过程的数据都能在前端回看**，包括
  - 路由计划
  - 全量 progress 事件（模型调用、检索、重排、聚合、生成…）
  - 工具调用与完整返回值
  - 检索分阶段快照（recall / rerank / final）
  - 河网服务端聚合明细
  - 图表 / 地图（SVG 落盘，表里存路径）
  - 引用原文全文
  - 运行快照（模型、索引、参数），保证可复现
  - 评测元数据（题号、批次、金标准、得分）

存储策略：
  - 结构化数据 -> SQLite `runs` 表
  - 大体积产物（SVG 等）-> data/runs/<日期>/<run_id>_artN.svg，表里只存相对路径

所有写操作都必须**吞掉异常**，绝不能影响问答主流程。
"""
from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

_DB_LOCK = threading.Lock()
_INITIALIZED = False

DEFAULT_PATH = Path(__file__).resolve().parents[2] / "data" / "qa_records.db"
DEFAULT_RUN_DIR = Path(__file__).resolve().parents[2] / "data" / "runs"


def _db_path() -> Path:
    raw = os.getenv("QA_DB_PATH", "").strip()
    path = Path(raw) if raw else DEFAULT_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _run_dir() -> Path:
    raw = os.getenv("QA_RUN_DIR", "").strip()
    path = Path(raw) if raw else DEFAULT_RUN_DIR
    path.mkdir(parents=True, exist_ok=True)
    return path


def enabled() -> bool:
    return os.getenv("QA_PERSIST", "1").strip() not in ("0", "false", "False", "")


SCHEMA = """
-- 旧表：保留兼容，前端不再依赖
CREATE TABLE IF NOT EXISTS qa_records (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    question            TEXT NOT NULL,
    model_name          TEXT,
    retrieved_chunks    TEXT,
    answer              TEXT,
    created_at          TEXT,
    question_group_key  TEXT,
    river_context       TEXT,
    answer_evaluation   TEXT
);

-- 新的 run 级全量记录
CREATE TABLE IF NOT EXISTS runs (
    id              TEXT PRIMARY KEY,
    question        TEXT NOT NULL,
    question_id     TEXT,
    rerun           TEXT,
    created_at      TEXT,
    model_name      TEXT,
    snapshot        TEXT,   -- 运行快照：模型/索引/参数
    plan            TEXT,   -- 路由计划
    events          TEXT,   -- 全量 progress 事件（按时间序）
    tool_calls      TEXT,   -- 工具调用 + 完整 result
    retrieval       TEXT,   -- 检索分阶段快照
    river_summary   TEXT,   -- 河网服务端聚合明细
    artifacts       TEXT,   -- [{id, kind, path, summary}]，path 为相对路径
    answer          TEXT,
    "references"    TEXT,   -- 引用原文全文（REFERENCES 是 SQL 保留字，必须加引号）
    citation        TEXT,   -- 引用校验
    latency_ms      INTEGER,
    timing          TEXT,   -- 耗时拆解：{llm_calls, llm_ms, tool_calls, tool_ms}
    history         TEXT,   -- 多轮对话历史（不含本轮），供 judge 判指代消解
    thinking        TEXT,   -- 每步模型的原始推理文本：[{iteration, thinking, content, tool_calls}]
    gold            TEXT,   -- 金标准（评测题才有）
    score           TEXT,   -- 评测得分（评测完成后回填）
    archived        INTEGER DEFAULT 0  -- 归档标记（1=已归档，不再出现在"从记录库导入"里）
);
CREATE INDEX IF NOT EXISTS idx_runs_created ON runs(created_at);
CREATE INDEX IF NOT EXISTS idx_runs_rerun   ON runs(rerun);
CREATE INDEX IF NOT EXISTS idx_runs_qid     ON runs(question_id);

-- 普通对话问答运行记录。字段与 runs 一致，但不承载脚本评测批次。
CREATE TABLE IF NOT EXISTS chat_runs (
    id TEXT PRIMARY KEY, question TEXT NOT NULL, question_id TEXT, rerun TEXT,
    created_at TEXT, model_name TEXT, snapshot TEXT, plan TEXT, events TEXT,
    tool_calls TEXT, retrieval TEXT, river_summary TEXT, artifacts TEXT,
    answer TEXT, "references" TEXT, citation TEXT, latency_ms INTEGER,
    timing TEXT, history TEXT, thinking TEXT, gold TEXT, score TEXT,
    archived INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_chat_runs_created ON chat_runs(created_at);
"""


def _connect() -> sqlite3.Connection:
    con = sqlite3.connect(str(_db_path()), timeout=15)
    con.execute("PRAGMA journal_mode=WAL")
    return con


def init() -> None:
    global _INITIALIZED
    if _INITIALIZED:
        return
    with _DB_LOCK:
        if _INITIALIZED:
            return
        try:
            con = _connect()
            try:
                con.executescript(SCHEMA)
                # 旧库补列：CREATE TABLE IF NOT EXISTS 不会给已有表加新字段
                _ensure_columns(con, "runs", {
                    "timing": "TEXT",
                    "history": "TEXT",
                    "thinking": "TEXT",
                    "archived": "INTEGER DEFAULT 0",
                })
                _ensure_columns(con, "chat_runs", {
                    "timing": "TEXT", "history": "TEXT", "thinking": "TEXT",
                    "archived": "INTEGER DEFAULT 0",
                })
                con.execute(
                    """INSERT OR IGNORE INTO chat_runs SELECT * FROM runs
                       WHERE COALESCE(rerun, '') = ''
                         AND COALESCE(question_id, '') = '' AND gold IS NULL"""
                )
                con.execute(
                    """DELETE FROM runs WHERE COALESCE(rerun, '') = ''
                       AND COALESCE(question_id, '') = '' AND gold IS NULL"""
                )
                con.commit()
            finally:
                con.close()
            _INITIALIZED = True
        except Exception as exc:  # pragma: no cover
            log.warning("运行记录库初始化失败: %s", exc)


def _ensure_columns(con: sqlite3.Connection, table: str, columns: dict[str, str]) -> None:
    """给已存在的表补齐缺失列（幂等）。"""
    try:
        existing = {row[1] for row in con.execute(f"PRAGMA table_info({table})")}
    except Exception:
        return
    for name, decl in columns.items():
        if name not in existing:
            try:
                con.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")
            except Exception as exc:  # pragma: no cover
                log.warning("补列 %s.%s 失败: %s", table, name, exc)


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def new_run_id() -> str:
    return f"run_{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"


def _store_artifact(run_id: str, index: int, artifact: dict[str, Any]) -> dict[str, Any]:
    """把体积大的产物写到磁盘，返回带相对路径的元数据。"""
    kind = artifact.get("kind") or "raw"
    rel_dir = time.strftime("%Y-%m-%d")
    target_dir = _run_dir() / rel_dir
    target_dir.mkdir(parents=True, exist_ok=True)

    summary = artifact.get("summary")
    rel_path = None
    if artifact.get("svg"):
        rel_path = f"{rel_dir}/{run_id}_art{index}.svg"
        (_run_dir() / rel_path).write_text(str(artifact["svg"]), encoding="utf-8")
    elif artifact.get("figure"):
        rel_path = f"{rel_dir}/{run_id}_art{index}.json"
        (_run_dir() / rel_path).write_text(
            json.dumps(artifact["figure"], ensure_ascii=False), encoding="utf-8"
        )
    return {
        "id": artifact.get("id") or f"A{index}",
        "kind": kind,
        "path": rel_path,
        "evidence_ids": artifact.get("evidence_ids") or [],
        "summary": summary if isinstance(summary, (dict, list, str, type(None))) else None,
    }


def save_run(
    question: str,
    answer: str,
    *,
    question_id: str = "",
    rerun: str = "",
    model_name: str = "",
    snapshot: dict[str, Any] | None = None,
    plan: dict[str, Any] | None = None,
    events: list[dict[str, Any]] | None = None,
    tool_calls: list[dict[str, Any]] | None = None,
    retrieval_stages: list[dict[str, Any]] | None = None,
    river_summaries: list[dict[str, Any]] | None = None,
    artifacts: list[dict[str, Any]] | None = None,
    references: list[dict[str, Any]] | None = None,
    citation_validation: dict[str, Any] | None = None,
    latency_ms: int | None = None,
    timing: dict[str, Any] | None = None,
    history: list[dict[str, Any]] | None = None,
    thinking: list[dict[str, Any]] | None = None,
    gold: dict[str, Any] | None = None,
) -> str:
    """写入一条 run 记录，返回 run_id（失败时返回空串）。"""
    if not enabled():
        return ""
    init()
    run_id = new_run_id()
    table = "runs" if (rerun or question_id or gold) else "chat_runs"
    try:
        stored_artifacts = [
            _store_artifact(run_id, i, art)
            for i, art in enumerate(artifacts or [], 1)
            if isinstance(art, dict)
        ]
    except Exception as exc:  # pragma: no cover
        log.warning("产物落盘失败: %s", exc)
        stored_artifacts = []

    try:
        with _DB_LOCK:
            con = _connect()
            try:
                con.execute(
                    f"""INSERT INTO {table}
                       (id, question, question_id, rerun, created_at, model_name, snapshot,
                        plan, events, tool_calls, retrieval, river_summary,
                        artifacts, answer, "references", citation, latency_ms, timing,
                        history, thinking, gold, score)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        run_id,
                        question,
                        question_id or None,
                        rerun or None,
                        _now(),
                        model_name,
                        json.dumps(snapshot or {}, ensure_ascii=False),
                        json.dumps(plan or {}, ensure_ascii=False),
                        json.dumps(events or [], ensure_ascii=False),
                        json.dumps(tool_calls or [], ensure_ascii=False),
                        json.dumps(retrieval_stages or [], ensure_ascii=False),
                        json.dumps(river_summaries or [], ensure_ascii=False),
                        json.dumps(stored_artifacts, ensure_ascii=False),
                        answer,
                        json.dumps(references or [], ensure_ascii=False),
                        json.dumps(citation_validation or {}, ensure_ascii=False),
                        latency_ms,
                        json.dumps(timing or {}, ensure_ascii=False) if timing else None,
                        json.dumps(history or [], ensure_ascii=False),
                        json.dumps(thinking or [], ensure_ascii=False),
                        json.dumps(gold, ensure_ascii=False) if gold else None,
                        None,
                    ),
                )
                con.commit()
            finally:
                con.close()
        return run_id
    except Exception as exc:  # pragma: no cover
        log.warning("run 记录写入失败: %s", exc)
        return ""


def _row_get(row: sqlite3.Row, key: str, default: Any = None) -> Any:
    """安全取列：老库可能还没补上新列。"""
    try:
        return row[key]
    except (IndexError, KeyError):
        return default


def _loads(raw: Any, default: Any) -> Any:
    if raw in (None, ""):
        return default
    try:
        return json.loads(raw)
    except Exception:
        return default


_LIST_FIELDS = (
    "id, question, question_id, rerun, created_at, model_name, latency_ms,"
    " timing, score, artifacts, archived"
)


def list_runs(limit: int = 50, offset: int = 0, keyword: str = "", rerun: str = "",
              include_archived: bool = False, only_archived: bool = False,
              category: str = "") -> dict[str, Any]:
    """分页列出 run（不含大字段），用于列表页。

    默认只返回未归档的记录——归档的作用就是让"从记录库导入"只看新一批，
    历史归档的老结果另开一页单独查。
    """
    init()
    limit = max(1, min(int(limit or 50), 200))
    offset = max(0, int(offset or 0))
    clauses, args = [], []
    table = "chat_runs" if category.strip().lower() == "manual" else "runs"
    if keyword.strip():
        clauses.append("question LIKE ?")
        args.append(f"%{keyword.strip()}%")
    if rerun.strip():
        clauses.append("rerun = ?")
        args.append(rerun.strip())
    if only_archived:
        clauses.append("COALESCE(archived, 0) = 1")
    elif not include_archived:
        clauses.append("COALESCE(archived, 0) = 0")
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    try:
        con = _connect()
        con.row_factory = sqlite3.Row
        try:
            total = con.execute(f"SELECT COUNT(*) FROM {table} {where}", args).fetchone()[0]
            rows = con.execute(
                f"SELECT {_LIST_FIELDS} FROM {table} {where} ORDER BY created_at DESC, rowid DESC LIMIT ? OFFSET ?",
                [*args, limit, offset],
            ).fetchall()
        finally:
            con.close()
    except Exception as exc:
        log.warning("读取 run 列表失败: %s", exc)
        return {"total": 0, "items": []}

    items = []
    for row in rows:
        artifacts = _loads(row["artifacts"], [])
        items.append({
            "id": row["id"],
            "question": row["question"],
            "question_id": row["question_id"],
            "rerun": row["rerun"],
            "created_at": row["created_at"],
            "model_name": row["model_name"],
            "latency_ms": row["latency_ms"],
            "timing": _loads(row["timing"], {}),
            "score": _loads(row["score"], None),
            "artifact_count": len(artifacts),
            "archived": bool(row["archived"] or 0),
        })
    return {"total": total, "items": items}


def get_run(run_id: str) -> dict[str, Any] | None:
    """读取单条 run 的完整内容。"""
    init()
    try:
        con = _connect()
        con.row_factory = sqlite3.Row
        try:
            row = con.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
            if row is None:
                row = con.execute("SELECT * FROM chat_runs WHERE id = ?", (run_id,)).fetchone()
        finally:
            con.close()
    except Exception as exc:
        log.warning("读取 run 失败: %s", exc)
        return None
    if not row:
        return None
    return {
        "id": row["id"],
        "question": row["question"],
        "question_id": row["question_id"],
        "rerun": row["rerun"],
        "created_at": row["created_at"],
        "model_name": row["model_name"],
        "snapshot": _loads(row["snapshot"], {}),
        "plan": _loads(row["plan"], {}),
        "events": _loads(row["events"], []),
        "tool_calls": _loads(row["tool_calls"], []),
        "retrieval": _loads(row["retrieval"], []),
        "river_summary": _loads(row["river_summary"], []),
        "artifacts": _loads(row["artifacts"], []),
        "answer": row["answer"] or "",
        "references": _loads(row["references"], []),
        "citation": _loads(row["citation"], {}),
        "latency_ms": row["latency_ms"],
        "timing": _loads(row["timing"], {}),
        "history": _loads(_row_get(row, "history"), []),
        "thinking": _loads(_row_get(row, "thinking"), []),
        "gold": _loads(row["gold"], None),
        "score": _loads(row["score"], None),
        "archived": bool(_row_get(row, "archived") or 0),
    }


def read_artifact(rel_path: str) -> str | None:
    """按相对路径读取产物内容（限制在 run 目录内，防目录穿越）。"""
    if not rel_path or ".." in rel_path.replace("\\", "/").split("/"):
        return None
    base = _run_dir().resolve()
    target = (base / rel_path).resolve()
    if not str(target).startswith(str(base)) or not target.is_file():
        return None
    try:
        return target.read_text(encoding="utf-8")
    except Exception:
        return None


def list_reruns() -> list[dict[str, Any]]:
    """列出所有评测批次及统计。"""
    init()
    try:
        con = _connect()
        con.row_factory = sqlite3.Row
        try:
            rows = con.execute(
                """SELECT rerun, COUNT(*) n, MIN(created_at) started, MAX(created_at) ended,
                          AVG(latency_ms) avg_ms,
                          SUM(COALESCE(archived, 0)) archived_n,
                          GROUP_CONCAT(DISTINCT model_name) models
                   FROM runs WHERE rerun IS NOT NULL AND rerun != ''
                   GROUP BY rerun ORDER BY MAX(created_at) DESC"""
            ).fetchall()
        finally:
            con.close()
    except Exception as exc:
        log.warning("读取批次失败: %s", exc)
        return []
    return [dict(r) for r in rows]


def update_scores(scores: dict[str, dict[str, Any]], rerun: str = "") -> int:
    """把评测得分回填到 runs.score。

    scores: {question_id: {recall, precision, mrr, evidence_recall, tool_ok, ...}}
    """
    init()
    updated = 0
    try:
        with _DB_LOCK:
            con = _connect()
            try:
                for qid, score in scores.items():
                    if not qid:
                        continue
                    if rerun:
                        cur = con.execute(
                            "UPDATE runs SET score = ? WHERE question_id = ? AND rerun = ?",
                            (json.dumps(score, ensure_ascii=False), qid, rerun),
                        )
                    else:
                        cur = con.execute(
                            "UPDATE runs SET score = ? WHERE question_id = ?",
                            (json.dumps(score, ensure_ascii=False), qid),
                        )
                    updated += cur.rowcount or 0
                con.commit()
            finally:
                con.close()
    except Exception as exc:
        log.warning("回填得分失败: %s", exc)
    return updated


def set_archived(run_ids: list[str], archived: bool = True) -> int:
    """把若干 run 标记为已归档（或取消归档），返回受影响行数。"""
    init()
    ids = [str(r) for r in (run_ids or []) if r]
    if not ids:
        return 0
    updated = 0
    try:
        with _DB_LOCK:
            con = _connect()
            try:
                placeholders = ",".join("?" for _ in ids)
                for table in ("runs", "chat_runs"):
                    cur = con.execute(
                        f"UPDATE {table} SET archived = ? WHERE id IN ({placeholders})",
                        [1 if archived else 0, *ids],
                    )
                    updated += cur.rowcount or 0
                con.commit()
            finally:
                con.close()
    except Exception as exc:
        log.warning("归档失败: %s", exc)
    return updated


def archived_ids(run_ids: list[str]) -> list[str]:
    """在给定 id 里挑出已归档的，供前端过滤左侧会话列表。"""
    init()
    ids = [str(r) for r in (run_ids or []) if r]
    if not ids:
        return []
    try:
        with _DB_LOCK:
            con = _connect()
            try:
                placeholders = ",".join("?" for _ in ids)
                rows = []
                for table in ("runs", "chat_runs"):
                    rows.extend(con.execute(
                        f"SELECT id FROM {table} WHERE COALESCE(archived,0)=1 AND id IN ({placeholders})",
                        ids,
                    ).fetchall())
            finally:
                con.close()
        # _connect() 不设 row_factory，这里按行下标取
        return [row[0] for row in rows]
    except Exception as exc:
        log.warning("查询归档状态失败: %s", exc)
        return []


def archive_all_unarchived(output_dir: str = "") -> dict[str, Any]:
    """把所有未归档的 run 一次性归档，并为每个批次导出一份 md 存档。

    归档不是删除：记录仍在库里，只是不再出现在"从记录库导入"列表里，
    归档页可以单独查看，评测页也仍然按 rerun 批次查得到。
    """
    init()
    result: dict[str, Any] = {"archived_rows": 0, "batches": [], "output_dir": output_dir}
    try:
        con = _connect()
        con.row_factory = sqlite3.Row
        try:
            pending = con.execute(
                "SELECT COUNT(*) FROM runs WHERE COALESCE(archived, 0) = 0"
            ).fetchone()[0]
            rows = con.execute(
                """SELECT COALESCE(rerun, '(未命名批次)') AS batch, COUNT(*) AS n,
                          MIN(created_at) AS first_at, MAX(created_at) AS last_at,
                          GROUP_CONCAT(DISTINCT model_name) AS models
                   FROM runs WHERE COALESCE(archived, 0) = 0
                   GROUP BY batch ORDER BY last_at DESC"""
            ).fetchall()
        finally:
            con.close()
    except Exception as exc:
        log.warning("归档前统计失败: %s", exc)
        return result

    out = Path(output_dir) if output_dir else _run_dir().parent / "archive"
    out.mkdir(parents=True, exist_ok=True)
    for row in rows:
        batch = row["batch"] or "(未命名批次)"
        entry = {
            "batch": batch,
            "runs": row["n"],
            "first_at": row["first_at"],
            "last_at": row["last_at"],
            "models": [m for m in (row["models"] or "").split(",") if m],
        }
        safe = "".join(c if (c.isalnum() or c in "-_.") else "_" for c in batch)[:80]
        try:
            data = list_runs(limit=200, offset=0, rerun=row["batch"])
            text = [
                f"# 归档批次：{batch}",
                "",
                f"- 记录数：{row['n']}",
                f"- 时间范围：{row['first_at']} ~ {row['last_at']}",
                f"- 模型：{', '.join(entry['models']) or '-'}",
                "",
                "| 时间 | 题号 | 模型 | 问题 |",
                "| --- | --- | --- | --- |",
            ]
            for item in data.get("items", []):
                q = (item.get("question") or "").replace("|", "\\|")[:80]
                text.append(
                    f"| {item.get('created_at') or ''} | {item.get('question_id') or '-'} "
                    f"| {item.get('model_name') or '-'} | {q} |"
                )
            (out / f"{safe}.md").write_text("\n".join(text), encoding="utf-8")
            entry["file"] = str(out / f"{safe}.md")
        except Exception as exc:  # pragma: no cover
            log.warning("导出归档 %s 失败: %s", batch, exc)
        result["batches"].append(entry)

    result["archived_rows"] = set_archived_all()
    result["pending_before"] = pending
    return result


def set_archived_all() -> int:
    """把所有未归档的 run 标记为已归档，返回受影响行数。"""
    init()
    try:
        with _DB_LOCK:
            con = _connect()
            try:
                cur = con.execute(
                    "UPDATE runs SET archived = 1 WHERE COALESCE(archived, 0) = 0"
                )
                n = cur.rowcount or 0
                con.commit()
            finally:
                con.close()
        return n
    except Exception as exc:
        log.warning("批量归档失败: %s", exc)
        return 0


def delete_run(run_id: str) -> bool:
    try:
        with _DB_LOCK:
            con = _connect()
            try:
                cur = con.execute("DELETE FROM runs WHERE id = ?", (run_id,))
                deleted = cur.rowcount or 0
                cur = con.execute("DELETE FROM chat_runs WHERE id = ?", (run_id,))
                deleted += cur.rowcount or 0
                con.commit()
                return deleted > 0
            finally:
                con.close()
    except Exception as exc:
        log.warning("删除 run 失败: %s", exc)
        return False


def clear_all() -> dict[str, int]:
    """清空所有 run 记录与落盘产物（用于重跑）。"""
    init()
    removed_files = 0
    try:
        base = _run_dir().resolve()
        if base.exists():
            for path in base.rglob("*"):
                if path.is_file():
                    path.unlink()
                    removed_files += 1
    except Exception as exc:
        log.warning("清理产物失败: %s", exc)
    deleted = 0
    try:
        with _DB_LOCK:
            con = _connect()
            try:
                cur = con.execute("DELETE FROM runs")
                deleted = cur.rowcount or 0
                con.execute("DELETE FROM qa_records")
                con.commit()
            finally:
                con.close()
    except Exception as exc:
        log.warning("清空记录失败: %s", exc)
    return {"deleted_rows": deleted, "deleted_files": removed_files}


def stats() -> dict[str, int]:
    init()
    try:
        con = _connect()
        try:
            runs = con.execute("SELECT COUNT(*) FROM runs").fetchone()[0]
            qa = con.execute("SELECT COUNT(*) FROM qa_records").fetchone()[0]
        finally:
            con.close()
        return {"runs": runs, "qa_records": qa}
    except Exception:
        return {"runs": 0, "qa_records": 0}


# ---------------------------------------------------------------------------
# 兼容层：旧调用点仍然可用
# ---------------------------------------------------------------------------

def save(question: str, answer: str, **kwargs) -> str:
    """向后兼容：把旧签名映射到 save_run。"""
    artifacts = kwargs.pop("artifacts", None)
    return save_run(question, answer, artifacts=artifacts, **kwargs)


def list_records(limit: int = 50, offset: int = 0, keyword: str = "") -> dict[str, Any]:
    """向后兼容旧接口：返回 run 列表。"""
    return list_runs(limit=limit, offset=offset, keyword=keyword)


def delete_record(record_id: Any) -> bool:
    return delete_run(str(record_id))
