# -*- coding: utf-8 -*-
"""集中配置：环境变量加载 / 路径解析 / 参数校验。

与河网项目 (河网数据检索部分/backend/config.py) 保持相同的风格：
- .env 用 utf-8-sig 读取（容忍 Windows BOM）
- python-dotenv 缺失时有最小回退解析器，避免"key 未配置"的静默失败
- 所有路径在这里统一解析成绝对路径，下游不再拼路径
"""
from __future__ import annotations

import os
from pathlib import Path

# 本文件位于 backend/core/config.py：
#   BASE_DIR    = backend/            （代码根，.env 与数据/日志目录都在这里）
#   PROJECT_DIR = 项目根（D:\RAG\合并） （.run/、data/、logs/ 的上一级）
# 两个名字保持原语义，下游模块（shell_backend / sandbox_prompt）不用改。
BASE_DIR = Path(__file__).resolve().parent.parent
PROJECT_DIR = BASE_DIR.parent

ENV_FILE = BASE_DIR / ".env"
ENV_LOAD_ERROR = ""

try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover
    load_dotenv = None
    ENV_LOAD_ERROR = "python-dotenv not installed"

if load_dotenv is not None and ENV_FILE.exists():
    try:
        load_dotenv(ENV_FILE, override=False, encoding="utf-8-sig")
    except Exception as exc:  # pragma: no cover
        ENV_LOAD_ERROR = f"failed to load .env: {exc}"


def _read_env_fallback(name: str) -> str:
    """python-dotenv 不可用时的最小 .env 读取器。"""
    if load_dotenv is not None or not ENV_FILE.exists():
        return ""
    try:
        for line in ENV_FILE.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            if key.strip() == name:
                return value.strip().strip('"').strip("'")
    except OSError:
        pass
    return ""


def getenv(name: str, default: str = "") -> str:
    value = os.getenv(name)
    if value is None or value == "":
        value = _read_env_fallback(name)
    return value if value not in (None, "") else default


def _as_int(name: str, default: int, minimum: int = 0) -> int:
    try:
        return max(minimum, int(getenv(name, str(default))))
    except ValueError:
        return default


def _as_float(name: str, default: float) -> float:
    try:
        return float(getenv(name, str(default)))
    except ValueError:
        return default


def _as_bool(name: str, default: bool) -> bool:
    raw = getenv(name, str(default))
    return str(raw).strip().lower() in ("1", "true", "yes", "on", "y")


def _resolve(raw: str, default: Path) -> Path:
    """相对路径按项目根解析，绝对路径原样返回。"""
    if not raw:
        return default.resolve()
    p = Path(raw)
    if not p.is_absolute():
        p = PROJECT_DIR / p
    return p.resolve()


# --------------------------------------------------------------------------
# 服务
# --------------------------------------------------------------------------
PORT = _as_int("PORT", 8011, 1)

# --------------------------------------------------------------------------
# 数据路径
# --------------------------------------------------------------------------
DATA_DIR = PROJECT_DIR / "data"
LOG_DIR = PROJECT_DIR / "logs"
LOG_DIR.mkdir(parents=True, exist_ok=True)
DATA_DIR.mkdir(parents=True, exist_ok=True)

CORPUS_ROOT = _resolve(getenv("CORPUS_ROOT"), DATA_DIR / "corpus")
CHROMA_DIR = _resolve(getenv("CHROMA_DIR"), DATA_DIR / "chroma")
CHROMA_DIR.mkdir(parents=True, exist_ok=True)

# VLM 离线结果的断点续跑文件
FIGURES_JSONL = DATA_DIR / "figures.jsonl"

# --------------------------------------------------------------------------
# 河网结构化数据
# --------------------------------------------------------------------------
DB_CLEAN = DATA_DIR / "river_clean.db"
DB_RAW = DATA_DIR / "river_network.db"
RIVER_DB_PATH = _resolve(getenv("RIVER_DB_PATH"), DB_CLEAN)
# 兼容河网MVP领域模块
DB_PATH = RIVER_DB_PATH

# --------------------------------------------------------------------------
# bge-m3（Ollama）
# --------------------------------------------------------------------------
OLLAMA_BASE_URL = getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434").rstrip("/")
EMBED_MODEL = getenv("EMBED_MODEL", "bge-m3").strip()
EMBED_DIM = _as_int("EMBED_DIM", 1024, 1)
EMBED_BATCH = _as_int("EMBED_BATCH", 8, 1)

# --------------------------------------------------------------------------
# VLM（图表理解）
# --------------------------------------------------------------------------
VLM_MODEL = getenv("VLM_MODEL", "qwen3.5:9b").strip()
VLM_ENABLED = getenv("VLM_ENABLED", "1").strip() not in ("0", "false", "False", "")
VLM_TIMEOUT = _as_int("VLM_TIMEOUT", 180, 10)
VLM_CONCURRENCY = _as_int("VLM_CONCURRENCY", 1, 1)

# --------------------------------------------------------------------------
# DeepSeek
# --------------------------------------------------------------------------
DEEPSEEK_API_KEY = getenv("DEEPSEEK_API_KEY", "").strip()
DEEPSEEK_BASE_URL = getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com/v1").rstrip("/")
DEEPSEEK_MODEL = getenv("DEEPSEEK_MODEL", "deepseek-chat").strip()
# 内部廉价步骤（重排、充分性判定）用的模型；未配置则沿用主模型
DEEPSEEK_FAST_MODEL = getenv("DEEPSEEK_FAST_MODEL", DEEPSEEK_MODEL).strip()
LLM_TEMPERATURE = _as_float("LLM_TEMPERATURE", 0.0)
LLM_MAX_TOKENS = _as_int("LLM_MAX_TOKENS", 2048, 1)

# --------------------------------------------------------------------------
# 检索 / 切分
# --------------------------------------------------------------------------
TOP_K = _as_int("TOP_K", 8, 1)
RECALL_K = _as_int("RECALL_K", 30, 1)
CHUNK_MAX_CHARS = _as_int("CHUNK_MAX_CHARS", 1200, 100)
CHUNK_OVERLAP = _as_int("CHUNK_OVERLAP", 150, 0)

# ---------------- 混合检索 ----------------
BM25_ENABLED = getenv("BM25_ENABLED", "1").strip() not in ("0", "false", "False", "")
BM25_K1 = _as_float("BM25_K1", 1.5)
BM25_B = _as_float("BM25_B", 0.75)
RRF_K = _as_int("RRF_K", 60, 1)
MAX_HITS_PER_SOURCE = _as_int("MAX_HITS_PER_SOURCE", 3, 1)
# 单篇文档在最终上下文中的软上限。实测硬限 3 会把正确段落挤掉
# （候选池里单篇常有 6–13 条不同片段，命中答案的那条常在第 4 条之后）。
MAX_HITS_PER_SOURCE_SOFT = _as_int("MAX_HITS_PER_SOURCE_SOFT", 5, 1)

# ---------------- 重排（rerank） ----------------
# 是否启用 LLM 重排。关闭则退回纯向量排序（RRF 融合序）。
# 注意：这里只能有一处定义。曾因旧行 RERANK_ENABLED=getenv(...,"1") 与
# 新行重复，导致改 .env 后不生效、排查了一轮。
RERANK_ENABLED = _as_bool("RERANK_ENABLED", False)
# 送入重排的候选数上限（控制成本）
RERANK_CANDIDATES = _as_int("RERANK_CANDIDATES", 20, 1)
# 重排后保留条数
RERANK_TOP_N = _as_int("RERANK_TOP_N", 6, 1)
# 逐条打分的并发路数（仅在 RERANK_ENABLED 且走 LLM 重排时生效）。
RERANK_CONCURRENCY = _as_int("RERANK_CONCURRENCY", 8, 1)
# 重排最低分（0-10），低于此分视为不相关
RERANK_MIN_SCORE = _as_float("RERANK_MIN_SCORE", 4.0)
# 融合结果足够明确时跳过 LLM 重排
RERANK_SKIP_SCORE = _as_float("RERANK_SKIP_SCORE", 0.82)
RERANK_SKIP_GAP = _as_float("RERANK_SKIP_GAP", 0.12)

# ---------------- 证据充分性（sufficiency） ----------------
# 低于此判定视为"证据不足"
SUFFICIENCY_THRESHOLD = _as_float("SUFFICIENCY_THRESHOLD", 0.5)
# 仅在阈值附近调用 LLM 做充分性判断
SUFFICIENCY_LLM_MARGIN = _as_float("SUFFICIENCY_LLM_MARGIN", 0.12)
# 是否允许模型自主决定是否检索（Agent 模式）
AGENT_MODE = getenv("AGENT_MODE", "1").strip() not in ("0", "false", "False", "")
# 专业知识库默认先检索；只有明确寒暄/格式请求才跳过
RETRIEVAL_FIRST = getenv("RETRIEVAL_FIRST", "1").strip() not in ("0", "false", "False", "")

# 统一 Agent 实验开关。自主模式下，规则路由只做观测，不再决定工具或改写业务答案。
AUTONOMOUS_AGENT = _as_bool("AUTONOMOUS_AGENT", True)
LEGACY_ANSWER_REPAIR = _as_bool("LEGACY_ANSWER_REPAIR", False)
# 留空表示回答模型同时负责工具规划；可指定统一规划模型以稳定弱模型的工具调用。
AGENT_PLANNER_MODEL = getenv("AGENT_PLANNER_MODEL", "").strip()
# 终稿由回答模型自己审查；不合格时基于已有证据重写一次。
ANSWER_SELF_REVIEW = _as_bool("ANSWER_SELF_REVIEW", True)
ANSWER_SELF_REVIEW_MAX_TOKENS = _as_int("ANSWER_SELF_REVIEW_MAX_TOKENS", 3072, 512)
# 留空表示回答模型自审；可指定一个统一的本地审查模型，例如 qwen3.5:9b。
ANSWER_REVIEW_MODEL = getenv("ANSWER_REVIEW_MODEL", "").strip()

# --------------------------------------------------------------------------
# 高级河网Agent（普通问答默认使用固定类型工具）
# --------------------------------------------------------------------------
SHELL_MODE = getenv("SHELL_MODE", "restricted").strip().lower()
SHELL_ENABLED = getenv("SHELL_ENABLED", "1").strip().lower() not in {"0", "false", "no"}
SHELL_TIMEOUT_SECONDS = _as_int("SHELL_TIMEOUT_SECONDS", 120, 1)
SHELL_MAX_OUTPUT_CHARS = _as_int("SHELL_MAX_OUTPUT_CHARS", 20000, 1000)
WORKSPACE_ROOT = PROJECT_DIR.resolve()
SCRATCH_DIR = PROJECT_DIR / ".run" / "scratch"
SCRATCH_DIR.mkdir(parents=True, exist_ok=True)
AUDIT_LOG = LOG_DIR / "shell_audit.jsonl"
AGENT_NAME = "integrated-river-agent"
MAX_AGENT_ITERATIONS = _as_int("MAX_AGENT_ITERATIONS", 60, 1)
SSE_KEEPALIVE_SECONDS = _as_int("SSE_KEEPALIVE_SECONDS", 15, 1)
HOST = getenv("HOST", "127.0.0.1")
CORS_ORIGINS = [
    item.strip()
    for item in getenv(
        "CORS_ORIGINS",
        "http://localhost:5176,http://127.0.0.1:5176",
    ).split(",")
    if item.strip()
]
BLOCKED_COMMAND_PATTERNS = [
    "format-volume", "diskpart", "clear-disk", "initialize-disk",
    "remove-partition", "reg delete", "rm -rf /", "shutdown",
    "restart-computer", "stop-computer",
]
PROTECTED_PATH_MARKERS = [
    "aaa大修", "专利", "投稿", "爬虫", "文章",
    "river_clean.db", "river_network.db", "vector_rag_db",
]

# 向量集合名：模型名进集合名，避免换模型后新旧向量混用
COLLECTION_NAME = f"papers_{(EMBED_MODEL or 'bge-m3').replace(':', '_')}".replace(".", "_")

if CHUNK_OVERLAP >= CHUNK_MAX_CHARS:
    CHUNK_OVERLAP = CHUNK_MAX_CHARS // 10


def _is_ascii_path(p: Path) -> bool:
    """Chroma 1.5.x 的 Rust 后端在非 ASCII 路径下静默丢失 HNSW 索引。

    实测：同样的写入，路径 D:\\RAG\\zhongwen 正常落盘 4 个 .bin，
    路径 D:\\RAG\\中文目录 只写出 chroma.sqlite3，且不报任何错误；
    下次打开即 "Error loading hnsw index"。
    """
    try:
        str(p).encode("ascii")
        return True
    except UnicodeEncodeError:
        return False


def corpus_ready() -> bool:
    return CORPUS_ROOT.is_dir()


CHROMA_PATH_IS_ASCII = _is_ascii_path(CHROMA_DIR)
CHROMA_PATH_WARNING = (
    ""
    if CHROMA_PATH_IS_ASCII
    else (
        f"CHROMA_DIR 含非 ASCII 字符（{CHROMA_DIR}）。"
        "Chroma 的 Rust 后端在这种路径下会静默丢失 HNSW 索引，"
        "请改为纯英文路径，例如 D:\\RAG\\vector_rag_db"
    )
)
if CHROMA_PATH_WARNING:
    import sys as _sys

    print(f"[警告] {CHROMA_PATH_WARNING}", file=_sys.stderr)


def summary() -> dict:
    """非敏感配置快照（给 /api/health / /api/config）。"""
    return {
        "corpus_root": str(CORPUS_ROOT),
        "corpus_ready": corpus_ready(),
        "chroma_dir": str(CHROMA_DIR),
        "collection": COLLECTION_NAME,
        "embed_model": EMBED_MODEL,
        "embed_dim": EMBED_DIM,
        "ollama_base_url": OLLAMA_BASE_URL,
        "vlm_model": VLM_MODEL,
        "vlm_enabled": VLM_ENABLED,
        "llm_model": DEEPSEEK_MODEL,
        "llm_key_configured": bool(DEEPSEEK_API_KEY),
        "top_k": TOP_K,
        "recall_k": RECALL_K,
        "bm25_enabled": BM25_ENABLED,
        "rrf_k": RRF_K,
        "max_hits_per_source": MAX_HITS_PER_SOURCE,
        "retrieval_first": RETRIEVAL_FIRST,
        "autonomous_agent": AUTONOMOUS_AGENT,
        "agent_planner_model": AGENT_PLANNER_MODEL or "same_as_answer_model",
        "legacy_answer_repair": LEGACY_ANSWER_REPAIR,
        "answer_self_review": ANSWER_SELF_REVIEW,
        "answer_review_model": ANSWER_REVIEW_MODEL or "same_as_answer_model",
        "sufficiency_threshold": SUFFICIENCY_THRESHOLD,
        "chunk_max_chars": CHUNK_MAX_CHARS,
        "chunk_overlap": CHUNK_OVERLAP,
        "river_db": str(RIVER_DB_PATH),
        "river_db_ready": RIVER_DB_PATH.exists(),
        "advanced_agent_enabled": SHELL_ENABLED,
        "env_load_error": ENV_LOAD_ERROR,
    }


def config_report() -> dict:
    """Compatibility snapshot for the migrated advanced river agent."""
    return {
        "model": DEEPSEEK_MODEL,
        "base_url": DEEPSEEK_BASE_URL,
        "api_key_configured": bool(DEEPSEEK_API_KEY),
        "db_path": str(DB_PATH),
        "db_kind": "cleaned" if DB_PATH == DB_CLEAN else "raw",
        "db_exists": DB_PATH.exists(),
        "shell_mode": SHELL_MODE,
        "shell_enabled": SHELL_ENABLED,
        "workspace_root": str(WORKSPACE_ROOT),
        "audit_log": str(AUDIT_LOG),
    }
