# -*- coding: utf-8 -*-
"""模型档案与客户端工厂。

目的：把"用哪个模型"从硬编码的云端常量，变成可配置、可切换的对象。

两类 provider：
  - cloud  : OpenAI 兼容的云端服务（DeepSeek / Azure / 任何 OpenAI 兼容网关）
  - ollama : 本地 Ollama，走其 OpenAI 兼容端点 /v1/chat/completions

设计原则：
  1. 不假设模型能力，能力用字段显式声明（supports_tools 等）
  2. 未安装的模型也允许登记，调用时才报错，方便预先配置实验矩阵
  3. 所有客户端都返回 AsyncOpenAI / OpenAI，调用方代码不用分支
"""
from __future__ import annotations

import dataclasses
import os
from dataclasses import dataclass, field
from typing import Any

from core import config


@dataclass(frozen=True)
class ModelProfile:
    """一个可被系统调用的模型。"""

    name: str                          # 调用名，如 "qwen3.5:9b" 或 "deepseek-chat"
    provider: str = "cloud"            # cloud | ollama
    base_url: str = ""                 # provider=cloud 时必填
    api_key: str = ""                  # provider=cloud 时必填；ollama 用占位串
    # --- 能力声明（不假设，必须显式标注）---
    supports_tools: bool = True        # 能否通过 tools 参数做函数调用
    supports_json: bool = True         # 能否稳定输出 JSON
    supports_stream: bool = True
    # --- 实验元信息 ---
    family: str = ""                   # qwen / llama / mistral / ...
    architecture: str = ""             # 架构描述
    params_b: float = 0.0              # 参数量（十亿）
    installed: bool = True             # 本机是否已安装（未装的先登记，跑时报错）
    notes: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    def resolved_base_url(self) -> str:
        if self.provider == "ollama":
            return f"{config.OLLAMA_BASE_URL.rstrip('/')}/v1"
        return self.base_url or config.DEEPSEEK_BASE_URL

    def resolved_api_key(self) -> str:
        if self.provider == "ollama":
            return self.api_key or "ollama"      # Ollama 不校验
        return self.api_key or config.DEEPSEEK_API_KEY

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "provider": self.provider,
            "base_url": self.resolved_base_url(),
            "supports_tools": self.supports_tools,
            "supports_json": self.supports_json,
            "family": self.family,
            "architecture": self.architecture,
            "params_b": self.params_b,
            "installed": self.installed,
            "notes": self.notes,
            "planner_model": self.extra.get("planner_model") or "same_as_answer_model",
            "review_model": self.extra.get("review_model") or "same_as_answer_model",
        }


# ---------------------------------------------------------------------------
# 默认档案：云端
# ---------------------------------------------------------------------------

def _cloud_default() -> ModelProfile:
    return ModelProfile(
        name=config.DEEPSEEK_MODEL,
        provider="cloud",
        base_url=config.DEEPSEEK_BASE_URL,
        api_key=config.DEEPSEEK_API_KEY,
        supports_tools=True,
        supports_json=True,
        family="deepseek",
        architecture="DeepSeek-V4.1-Flash（MoE，非对称编解码）",
        params_b=552.0,
        notes="默认云端模型，作为上界参照",
    )


def _cloud_fast() -> ModelProfile:
    """轻量模型：路由/重排/充分性判定用。"""
    name = config.DEEPSEEK_FAST_MODEL or config.DEEPSEEK_MODEL
    return ModelProfile(
        name=name,
        provider="cloud",
        base_url=config.DEEPSEEK_BASE_URL,
        api_key=config.DEEPSEEK_API_KEY,
        supports_tools=True,
        supports_json=True,
        family="deepseek",
        architecture="DeepSeek-V4.1-Flash",
        params_b=552.0,
        notes="辅助任务（路由/重排/判定）使用",
    )


# ---------------------------------------------------------------------------
# 本地模型登记表
# ---------------------------------------------------------------------------
# 已安装的（本机可跑）：
#   qwen3.5:9b  —— tools 支持，实测返回标准 tool_calls
#   mistral:7b  —— tools 支持，返回格式需兼容处理
#   gemma2:9b   —— 无 tools（HTTP 400），只能走"检索分离"降级路径
#
# 未安装的（仅登记，实验矩阵预留）：
#   llama3.1:8b / hermes3:8b / phi4:14b / command-r7b / llama2:7b

LOCAL_MODELS: dict[str, ModelProfile] = {
    "llama3.1:8b-context32k": ModelProfile(
        name="llama3.1:8b-context32k", provider="ollama", supports_tools=True,
        family="llama", architecture="标准 Transformer + GQA",
        params_b=8.0, installed=True,
        notes="llama3.1:8b 的相同权重，显式 num_ctx=32768；避免工具与证据被4096上下文截断",
        extra={"base_model": "llama3.1:8b", "context_length": 32768},
    ),
    "qwen3.5:9b": ModelProfile(
        name="qwen3.5:9b", provider="ollama", supports_tools=True,
        family="qwen", architecture="混合线性注意力（Gated DeltaNet + Gated Attention）",
        params_b=9.7, installed=True,
        notes="混合注意力代表；实测：工具选择/参数/终止判断全部正确，agent 链路主力",
    ),
    "mistral:7b": ModelProfile(
        name="mistral:7b", provider="ollama", supports_tools=True,
        family="mistral", architecture="滑动窗口注意力（SWA）",
        params_b=7.2, installed=True,
        notes="稀疏注意力代表；实测：简单提示可调用，13 个工具下完全失效，不建议进实验矩阵",
    ),
    "gemma2:9b": ModelProfile(
        name="gemma2:9b", provider="ollama", supports_tools=False,
        family="gemma", architecture="滑窗 + 周期性全局注意力",
        params_b=9.2, installed=True,
        notes="不支持 tools（HTTP 400），不满足实验要求，应剔除",
    ),
    "mimo-v2.6": ModelProfile(
        name="mimo-v2.6", provider="ollama", supports_tools=True,
        family="mimo", architecture="Qwen3.5-9B 蒸馏微调（小米 MiMo-V2.6）",
        params_b=9.0, installed=True,
        notes="基于 Qwen3.5-9B 蒸馏 + agent 数据微调；与 qwen3.5 同源可做对照",
    ),
    "ornith:9b": ModelProfile(
        name="ornith:9b", provider="ollama", supports_tools=True,
        family="ornith", architecture="RL 自改进训练（Deep-Reinforce）",
        params_b=9.0, installed=True,
        notes="强化学习自改进训练，专注 agent 任务",
    ),
    "bonsai-2:9b": ModelProfile(
        name="bonsai-2:9b", provider="ollama", supports_tools=True,
        family="qwen", architecture="Qwen3.5 底座 + 三值权重（ternary -1/0/+1, Q2_0 量化）",
        params_b=9.0, installed=True,
        notes="超低比特量化路线代表；262K 上下文，模型体积仅 2.6GB（常规 4bit 的一半）",
        extra={"planner_model": "qwen3.5:9b", "review_model": "deepseek-chat"},
    ),
    "nemotron-3.5-bolt:e4b": ModelProfile(
        name="nemotron-3.5-bolt:e4b", provider="ollama", supports_tools=True,
        family="gemma", architecture="NVIDIA 基于 Gemma 4 E4B 后训练（Gemma4 底座）",
        params_b=7.5, installed=True,
        notes="跨架构补充：gemma4 底座 + NVIDIA Nemotron 后训练；65536 上下文，Q4_K_M，支持 tools/thinking/vision/audio",
        extra={"review_model": "qwen3.5:9b"},
    ),
    # --- 以下仅登记，未安装 ---
    "llama3.1:8b": ModelProfile(
        name="llama3.1:8b", provider="ollama", supports_tools=True,
        family="llama", architecture="标准 Transformer + GQA",
        params_b=8.0, installed=True,
        notes="标准基线架构；实测：工具选择正确但参数错误率高（全年 vs 6月、全网 vs 河段）",
    ),
    "hermes3:8b": ModelProfile(
        name="hermes3:8b", provider="ollama", supports_tools=True,
        family="hermes", architecture="Llama 架构 + 工具调用微调",
        params_b=8.0, installed=True,
        notes="工具专精微调代表；实测：工具选择基本正确，日期格式需归一化（2023-06）",
        extra={"planner_model": "qwen3.5:9b", "review_model": "deepseek-chat"},
    ),
    "phi4:14b": ModelProfile(
        name="phi4:14b", provider="ollama", supports_tools=True,
        family="phi", architecture="稠密 Transformer，合成数据训练",
        params_b=14.7, installed=False,
        notes="规模上界（10B+ 档）",
    ),
    "command-r7b": ModelProfile(
        name="command-r7b", provider="ollama", supports_tools=True,
        family="command-r", architecture="Cohere 架构，RAG 专项优化",
        params_b=7.0, installed=False,
        notes="RAG 场景专项模型",
    ),
    "llama2:7b": ModelProfile(
        name="llama2:7b", provider="ollama", supports_tools=False,
        family="llama", architecture="标准 Transformer",
        params_b=6.7, installed=False,
        notes="无工具调用能力的下界基线",
    ),
}


# ---------------------------------------------------------------------------
# 解析
# ---------------------------------------------------------------------------

def _normalize_model_name(name: str) -> str:
    """`mimo-v2.6:latest` 与 `mimo-v2.6` 视为同一个模型。

    Ollama 的 /api/tags 返回带 `:latest` 的全名，而登记表可能只写了短名；
    不归一就会落到"未登记 -> 按云端处理"的分支，把本地模型请求发去 DeepSeek。
    """
    n = str(name or "").strip()
    if n.endswith(":latest"):
        n = n[: -len(":latest")]
    return n


def resolve(name: str | None = None) -> ModelProfile:
    """按名字解析模型档案。None/空 -> 默认云端模型。"""
    if not name:
        return _cloud_default()
    if name in LOCAL_MODELS:
        prof = LOCAL_MODELS[name]
        # 登记名与调用名一致时也要保留调用方的写法（可能是带 :latest 的全名）
        return dataclasses.replace(prof, name=str(name)) if str(name) != prof.name else prof
    short = _normalize_model_name(name)
    if short in LOCAL_MODELS:
        return dataclasses.replace(LOCAL_MODELS[short], name=str(name))
    # 短名登记、调用时带 :latest（或反过来）的情况。
    # 必须保留调用方传进来的原始名——Ollama 那边注册的是全名，
    # 只把档案里的短名传过去会报 model not found。
    for key, prof in LOCAL_MODELS.items():
        if _normalize_model_name(key) == short:
            return dataclasses.replace(prof, name=str(name))
    # 未登记的名字：当作云端 OpenAI 兼容模型处理（便于临时接入）
    return ModelProfile(
        name=name, provider="cloud",
        base_url=config.DEEPSEEK_BASE_URL, api_key=config.DEEPSEEK_API_KEY,
        notes="未登记的模型，按云端 OpenAI 兼容处理",
    )


def resolve_fast() -> ModelProfile:
    """辅助任务（路由/重排/判定）使用的模型。"""
    return _cloud_fast()


def all_profiles() -> list[dict[str, Any]]:
    """列出所有已登记模型，供前端/实验脚本使用。"""
    items = [_cloud_default().to_dict()]
    items.extend(p.to_dict() for p in LOCAL_MODELS.values())
    return items


# ---------------------------------------------------------------------------
# 客户端
# ---------------------------------------------------------------------------

# 实测会"先写几千字 reasoning 再写正文"的模型。这类模型在 OpenAI 兼容端点上
# 若不显式关闭思考，max_tokens 会被 reasoning 烧光，content 直接返回空串。
# 证据：qwen3.5:9b 在 20 条候选的重排任务上 eval_count=3928、thinking=13811 字、
# content 长度 0、done_reason=length； bonsai-2:9b 同现象。
THINKING_MODEL_HINTS = ("qwen3.5", "bonsai")


def is_thinking_model(profile: ModelProfile | None) -> bool:
    """该模型是否会在返回正文前先生成一大段 reasoning。"""
    name = (getattr(profile, "name", "") or "").lower()
    return any(k in name for k in THINKING_MODEL_HINTS)


def thinking_kwargs(profile: ModelProfile | None, *, max_tokens: int = 2048) -> dict[str, Any]:
    """返回生成答案时该补的 OpenAI 兼容参数。

    对推理型模型关闭思考并放大 max_tokens（思考 + 正文都要容得下）；
    其他模型保持默认，避免改变它们原本的行为。
    """
    if not is_thinking_model(profile):
        return {}
    return {"reasoning_effort": "none", "max_tokens": max_tokens}


def make_client(profile: ModelProfile):
    """同步客户端（rerank / 充分性判定等离线调用）。"""
    from openai import OpenAI

    return OpenAI(
        api_key=profile.resolved_api_key(),
        base_url=profile.resolved_base_url(),
    )


def make_async_client(profile: ModelProfile):
    """异步客户端（agent 主循环 / 流式回答）。"""
    from openai import AsyncOpenAI

    # Evaluation runs need a transport-level deadline so a stalled Ollama
    # stream cannot outlive the per-item checkpoint timeout.
    timeout = float(os.environ.get("RAG_EVAL_HTTP_TIMEOUT_SECONDS", "600"))
    if timeout <= 0:
        raise ValueError("RAG_EVAL_HTTP_TIMEOUT_SECONDS must be positive")
    return AsyncOpenAI(
        api_key=profile.resolved_api_key(),
        base_url=profile.resolved_base_url(),
        timeout=timeout,
    )


def health_check(profile: ModelProfile) -> dict[str, Any]:
    """检查模型是否可用（不实际推理，只探测端点/模型是否存在）。"""
    import httpx

    out: dict[str, Any] = {"name": profile.name, "provider": profile.provider, "ok": False}
    try:
        if profile.provider == "ollama":
            resp = httpx.get(f"{config.OLLAMA_BASE_URL}/api/tags", timeout=5)
            resp.raise_for_status()
            names = {m.get("name") for m in resp.json().get("models", [])}
            out["installed"] = profile.name in names
            out["ok"] = out["installed"]
            out["available"] = sorted(n for n in names if n)
        else:
            out["ok"] = bool(profile.resolved_api_key())
            out["has_key"] = out["ok"]
    except Exception as exc:
        out["error"] = f"{type(exc).__name__}: {exc}"
    return out


# ---------------------------------------------------------------------------
# 工具调用兼容层
# ---------------------------------------------------------------------------
# 部分本地模型（实测 mistral:7b）不会填 tool_calls 字段，
# 而是把调用写成 content 里的 JSON：
#   [{"name":"rank_reaches","arguments":{"start":"2023-06-01", ...}}]
# 这里在客户端解析层统一识别出来，转成标准 tool_calls 结构，
# 否则上层 agent 会认为"模型没调工具"，直接拿空证据编答案。

import json as _json
import re as _re

_TOOL_JSON_RE = _re.compile(r"\[\s*\{\s*\"name\"\s*:\s*\"[^\"]+\"[\s\S]*\}\s*\]")

# mistral 在复杂提示下会输出伪工具调用文本，形如：
#   [event: get_network_timeseries, start="2023-01-01", end="2023-06-30"]
#   [event: river-catalog]
_EVENT_CALL_RE = _re.compile(
    r"\[\s*event\s*:\s*([A-Za-z_][\w\-]*)\s*(?:,\s*([^\]]*))?\]",
    _re.IGNORECASE,
)
_KV_RE = _re.compile(r"([A-Za-z_]\w*)\s*=\s*\"?([^,\"]+)\"?")


def _canonical_tool_name(name: str, valid_names: set[str] | None) -> str | None:
    """把模型写出的工具名归一化到真实工具名。

    本地小模型常把下划线写成连字符（river-catalog vs get_river_catalog），
    或省略 get_ 前缀。这里做容错匹配，匹配不到返回 None。
    """
    if not name:
        return None
    if not valid_names:
        return name
    if name in valid_names:
        return name
    norm = name.lower().replace("-", "_")
    # 1) 直接归一化后相等
    for v in valid_names:
        if v.lower().replace("-", "_") == norm:
            return v
    # 2) 补 get_ 前缀
    for cand in (f"get_{norm}", f"rank_{norm}"):
        for v in valid_names:
            if v.lower() == cand:
                return v
    # 3) 子串包含（宽松兜底，取最短匹配）
    hits = [v for v in valid_names if norm in v.lower().replace("-", "_")]
    if hits:
        return min(hits, key=len)
    return None


def _parse_event_style_calls(content: str, valid_names: set[str] | None = None) -> list[dict[str, Any]]:
    """解析 [event: tool, key=value] 形式的伪工具调用。"""
    if not content or "event" not in content.lower():
        return []
    out: list[dict[str, Any]] = []
    for i, m in enumerate(_EVENT_CALL_RE.finditer(content)):
        name = _canonical_tool_name((m.group(1) or "").strip(), valid_names)
        if not name:
            continue
        args: dict[str, Any] = {}
        for kv in _KV_RE.finditer(m.group(2) or ""):
            args[kv.group(1)] = kv.group(2).strip()
        out.append({
            "id": f"call_event_{i}",
            "type": "function",
            "function": {"name": name, "arguments": _json.dumps(args, ensure_ascii=False)},
        })
    return out


def _parse_content_tool_calls(content: str, valid_names: set[str] | None = None) -> list[dict[str, Any]]:
    """从 content 文本里解析工具调用，返回 OpenAI 格式的 tool_calls 列表。"""
    if not content or "name" not in content:
        return []
    m = _TOOL_JSON_RE.search(content)
    if not m:
        return []
    try:
        raw = _json.loads(m.group(0))
    except _json.JSONDecodeError:
        return []
    out: list[dict[str, Any]] = []
    for i, item in enumerate(raw):
        if not isinstance(item, dict):
            continue
        name = _canonical_tool_name(str(item.get("name") or ""), valid_names)
        if not name:
            continue
        # Preserve either supported argument spelling. An invalid or conflicting
        # payload must never become an empty call or a partially executed batch.
        payloads = []
        for key in ("arguments", "parameters"):
            if key not in item:
                continue
            value = item[key]
            if isinstance(value, str):
                try:
                    value = _json.loads(value)
                except _json.JSONDecodeError:
                    return []
            if not isinstance(value, dict):
                return []
            try:
                canonical = _json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False)
            except (ValueError, TypeError):
                return []
            payloads.append((value, canonical))
        if len(payloads) == 2 and payloads[0][1] != payloads[1][1]:
            return []
        args = payloads[0][0] if payloads else {}
        out.append({
            "id": f"call_local_{i}",
            "type": "function",
            "function": {"name": name, "arguments": _json.dumps(args or {}, ensure_ascii=False)},
        })
    return out


def normalize_tool_calls(message: Any, valid_names: set[str] | None = None) -> tuple[list[Any], str]:
    """把不同模型返回的工具调用统一成标准 tool_calls。

    返回 (tool_calls, cleaned_content)：
      - tool_calls 为空时，尝试从 content 解析
      - 解析成功则把 content 里的工具 JSON 去掉，避免模型复述调用
    """
    calls = list(getattr(message, "tool_calls", None) or [])
    if calls:
        return calls, str(getattr(message, "content", "") or "")

    content = str(getattr(message, "content", "") or "")

    # 依次尝试两种伪格式
    parsed = _parse_content_tool_calls(content, valid_names)
    if not parsed:
        parsed = _parse_event_style_calls(content, valid_names)
    if not parsed:
        return [], content

    # 从 content 中移除已解析的工具调用片段
    cleaned = _TOOL_JSON_RE.sub("", content)
    cleaned = _EVENT_CALL_RE.sub("", cleaned).strip()
    # 用轻量对象模拟 OpenAI 的 tool_call 结构
    from types import SimpleNamespace

    shaped = [
        SimpleNamespace(
            id=c["id"],
            type="function",
            function=SimpleNamespace(name=c["function"]["name"], arguments=c["function"]["arguments"]),
        )
        for c in parsed
    ]
    return shaped, cleaned

# R2 registered context aliases; source weights preserved.
LOCAL_MODELS['r2-llama3.1:ctx32k'] = dataclasses.replace(resolve('llama3.1:8b-context32k'), name='r2-llama3.1:ctx32k', extra={**resolve('llama3.1:8b-context32k').extra, "base_model": 'llama3.1:8b-context32k', "context_length": 32768})
LOCAL_MODELS['r2-qwen3.5:ctx32k'] = dataclasses.replace(resolve('qwen3.5:9b'), name='r2-qwen3.5:ctx32k', extra={**resolve('qwen3.5:9b').extra, "base_model": 'qwen3.5:9b', "context_length": 32768})
LOCAL_MODELS['r2-hermes3:ctx32k'] = dataclasses.replace(resolve('hermes3:8b'), name='r2-hermes3:ctx32k', extra={**resolve('hermes3:8b').extra, "base_model": 'hermes3:8b', "context_length": 32768})
LOCAL_MODELS['r2-mimo-v2.6:ctx32k'] = dataclasses.replace(resolve('mimo-v2.6:latest'), name='r2-mimo-v2.6:ctx32k', extra={**resolve('mimo-v2.6:latest').extra, "base_model": 'mimo-v2.6:latest', "context_length": 32768})
LOCAL_MODELS['r2-ornith:ctx32k'] = dataclasses.replace(resolve('ornith:9b'), name='r2-ornith:ctx32k', extra={**resolve('ornith:9b').extra, "base_model": 'ornith:9b', "context_length": 32768})
LOCAL_MODELS['r2-bonsai-2:ctx32k'] = dataclasses.replace(resolve('bonsai-2:9b'), name='r2-bonsai-2:ctx32k', extra={**resolve('bonsai-2:9b').extra, "base_model": 'bonsai-2:9b', "context_length": 32768})
LOCAL_MODELS['r2-nemotron-3.5-bolt:ctx32k'] = dataclasses.replace(resolve('nemotron-3.5-bolt:e4b'), name='r2-nemotron-3.5-bolt:ctx32k', extra={**resolve('nemotron-3.5-bolt:e4b').extra, "base_model": 'nemotron-3.5-bolt:e4b', "context_length": 32768})
