# -*- coding: utf-8 -*-
"""重排模块（rerank）。

为什么需要重排：
第一阶段是向量召回，它排序依据是「问题与片段的整体语义距离」，
对「这段内容是否真的回答了问题」判断很弱。经典 RAG 的第二阶段是重排，
用一个更贵但更准的方式对这 K 条候选重新打分，只把最可信的几条交给生成。

实现选择（本机没有 reranker 模型/GPU 训练框架）：
- 本机 Ollama 只有 bge-m3（embedding）与聊天模型，没有 bge-reranker
- 没有 torch / sentence_transformers，无法本地跑 cross-encoder
因此采用 **LLM-as-reranker**：让对话模型对候选逐条打相关性分（0-10）。

**必须逐条打分，不能一次性把全部候选塞进去打分。** 实测（2026-11-09）：
- 把 20 条候选一次性给 9B 级本地模型，要求它输出 `{"1":x,...}` 的完整分数表，
  会得到**伪造结果**：qwen3.5 在原始顺序下输出 9,8,7,6,...0（照抄编号顺序），
  把候选打乱后变成 20 个全 0.95；bonsai-2 打乱后 20 个全 0；
  llama3.1 直接不输出 JSON、开始写答案；ornith 68 秒后返回空。
- 改为「一次只给一条候选 + 二值化打分提示」，各模型都能正确区分：
  金标准片段 8-10 分、无关片段 0-5 分。
- 逐条打分并发执行（RERANK_CONCURRENCY 路）后反而更快：12 条约 2 秒。

可替换点：若以后部署了 bge-reranker-v2-m3（Ollama 或独立服务），
只需实现一个 _score_with_crossencoder() 并在此处按配置切换。
"""
from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass

from core import config
from .retriever import Hit

RERANK_PROMPT = """问题：{query}

候选片段：
{title}｜{heading}
{text}

这段候选片段能直接回答上面这个问题吗？
只输出一个 0-10 的整数：
10=直接给出答案（含关键结论/数据/定义）
7-9=包含回答问题所需的主要信息
3-6=同主题但没答到点上
0-2=无关，或只是提到相同名词

只输出数字，不要任何其它文字、标点或解释。"""


_JSON_RE = re.compile(r'\{[\s\S]*\}')

# 实测会把 max_tokens 全部烧在 reasoning 上、content 返回空串的模型。
# 只对它们关闭思考：qwen3.5:9b / bonsai-2:9b 在默认模式下重排 100% 失败，
# 加 reasoning_effort="none" 后能稳定输出 JSON。
_THINKING_MODELS = ("qwen3.5", "bonsai")


class _EmptyRerankOutput(RuntimeError):
    """模型返回了空 content（通常是把 token 全烧在 reasoning 上）。"""


@dataclass
class RerankResult:
    hits: list[Hit]
    dropped: int
    method: str
    # 失败时的可读原因。以前这里被 `except Exception: pass` 吞掉，
    # 事件里只剩一个 "fallback"，看不出是超时、空返回还是解析失败。
    error: str = ""
    candidate_count: int = 0

    @property
    def ok(self) -> bool:
        return self.method == "llm"

    def debug(self) -> dict:
        out = {
            "method": self.method,
            "kept": len(self.hits),
            "dropped": self.dropped,
            "candidate_count": self.candidate_count or len(self.hits),
        }
        if self.error:
            out["error"] = self.error
        return out


def _client(profile=None):
    """重排使用的客户端。

    默认使用云端快速模型；若传入了 profile（例如全本地链路），则用该模型的端点。
    profile 不支持 JSON/结构化输出时，重排会自动回退到 RRF 原顺序。
    """
    from core import model_profile as model_profile_mod

    if profile is None:
        profile = model_profile_mod.resolve_fast()
    if profile.provider == "cloud" and not profile.resolved_api_key():
        raise RuntimeError("云端模型 API Key 未配置")
    return model_profile_mod.make_client(profile), profile


_LATEX_INLINE_RE = re.compile(r"\$[^$]{0,400}\$")
_LATEX_BLOCK_RE = re.compile(r"\$\$[\s\S]{0,2000}?\$\$")
_MD_IMAGE_RE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_MD_TAG_RE = re.compile(r"^\s*\|?[\s:\-|]+\|?\s*$", re.M)   # 表格分隔行 |---|---|
_MARKUP_NOISE_RE = re.compile(r"[\\{}\^_~<>`]")


def _readable_text(t: str) -> str:
    """把 markdown/LaTeX 混排的片段压成可读正文。

    实测问题：PDF 转 markdown 后，很多片段前 300 字是公式矩阵
    （`$\\rho(\\mathrm{COD}_{cr})$ $I_{\\mathrm{Mn}}\\setminus ...`）或表格分隔线，
    重排模型看到这种东西只能靠标题猜，而同一篇文档常被切成 5+ 个同标题片段，
    于是它只能编分数。这里先剔除公式/图片/表格线，把正文露出来。
    """
    t = t or ""
    t = _LATEX_BLOCK_RE.sub(" ", t)
    t = _LATEX_INLINE_RE.sub(" ", t)
    t = _MD_IMAGE_RE.sub(" ", t)
    t = _MD_TAG_RE.sub(" ", t)
    t = _MARKUP_NOISE_RE.sub(" ", t)
    t = re.sub(r"^\s*#+\s*", "", t, flags=re.M)
    t = re.sub(r"[ \t]+", " ", t)
    return re.sub(r"\n{2,}", "\n", t).strip()


def _snippet(h: Hit, max_chars: int = 700) -> str:
    """取片段里**真正可读的正文**，不足时跳过公式段向后补。

    先清洗；若清洗后的正文不足 max_chars 的一半，说明这段几乎全是公式，
    保留清洗结果即可（此时多补也只是补公式）。
    """
    raw = (h.text or "").strip()
    clean = _readable_text(raw).replace("\n", " ")
    if len(clean) < max_chars:
        # 清洗掉了不少内容时，补上原文尾部（通常是正文，公式多在小节开头）
        tail = _readable_text(raw[len(raw) // 2:]).replace("\n", " ")
        if len(tail) > len(clean):
            clean = tail
    clean = re.sub(r"\s+", " ", clean).strip()
    return clean[:max_chars]


def _is_thinking_model(profile) -> bool:
    """判断该模型是否会在返回正文前先生成一大段 reasoning。

    只对明确会这么做、且实测会烧光 max_tokens 的模型关闭思考；
    其他模型保持默认，避免改变它们原本的行为。
    名单与判定逻辑已上移到 core.model_profile，供 agent / 对比页共用。
    """
    from core import model_profile as model_profile_mod

    return model_profile_mod.is_thinking_model(profile)


def llm_rerank(query: str, hits: list[Hit], top_n: int | None = None,
               profile=None) -> RerankResult:
    """用大模型对候选重排。失败时安全回退到原顺序（不让重排成为单点故障）。

    profile: 使用哪个模型做重排。None 表示云端快速模型；
             全本地链路时可以传入本地模型档案。

    已知坑：qwen3.5 / bonsai-2 在默认思考模式下会把 max_tokens 全部烧在
    reasoning 上，content 返回空串、finish_reason=length。实测这两个模型
    在 `reasoning_effort="none"` 下能正确输出 JSON，因此对推理型模型强制关闭思考。
    """
    top_n = top_n or config.RERANK_TOP_N
    if not hits:
        return RerankResult([], 0, "none")
    if len(hits) == 1:
        return RerankResult(hits, 0, "passthrough")
    if not config.RERANK_ENABLED:
        # 默认关闭：实测所有可用 9B 级本地模型都做不好重排
        # （一次性打分被伪造、逐条打分排序反而变差、成对比较按位置选）。
        # 保留开关是为了日后接入真正的 cross-encoder（bge-reranker）时启用。
        return RerankResult(hits[:top_n], len(hits) - min(top_n, len(hits)), "disabled")

    # 限制送入重排的候选数，控制成本
    cand = hits[: config.RERANK_CANDIDATES]
    fallback_reason = ""

    try:
        client, profile = _client(profile)
        thinking = _is_thinking_model(profile)

        def _score_one(h: Hit) -> float | None:
            """给单条候选打分。一次只问一条，模型才不会偷懒编造。"""
            prompt = RERANK_PROMPT.format(
                query=query,
                title=h.doc_title,
                heading=h.heading_path,
                # 单条给 300 字：够判断"这段能否回答"，又不会触发"写综述"。
                text=_snippet(h, 300),
            )
            kwargs = dict(
                model=profile.name,
                messages=[{"role": "user", "content": prompt}],
                temperature=0,
                # 推理型模型即使要求关思考，实测仍会先生成几千字 reasoning 再写正文，
                # max_tokens 要覆盖"思考 + 正文"，否则正文为空、finish_reason=length。
                max_tokens=8192 if thinking else 256,
            )
            if thinking:
                kwargs["reasoning_effort"] = "none"
            resp = client.chat.completions.create(**kwargs)
            raw = resp.choices[0].message.content or ""
            if not raw.strip():
                raise _EmptyRerankOutput(f"空内容（finish_reason={resp.choices[0].finish_reason}）")
            return _parse_single_score(raw)

        # 并发打分。串行 12 条约 10 秒，8 路并发约 2 秒（模型热载后）。
        scores: dict[int, dict] = {}
        with ThreadPoolExecutor(max_workers=config.RERANK_CONCURRENCY) as pool:
            futures = {pool.submit(_score_one, h): i for i, h in enumerate(cand, 1)}
            for fut in as_completed(futures):
                idx = futures[fut]
                try:
                    val = fut.result()
                except Exception:  # noqa: BLE001 —— 单条失败不影响其余候选
                    continue
                if val is not None:
                    scores[idx] = {"score": val, "reason": ""}
        if not scores:
            fallback_reason = "所有候选打分均失败（模型未返回可解析的数字）"
    except _EmptyRerankOutput as exc:
        fallback_reason = f"模型返回{exc}"
        scores = {}
    except Exception as exc:  # noqa: BLE001 —— 任何异常都不能打断主流程，但必须留痕
        fallback_reason = f"{type(exc).__name__}: {str(exc)[:200]}"
        scores = {}

    if not scores:
        return RerankResult(
            hits[:top_n],
            len(hits) - min(top_n, len(hits)),
            "fallback",
            error=fallback_reason or "unknown",
            candidate_count=len(cand),
        )

    scored: list[tuple[float, int, Hit]] = []
    for i, h in enumerate(cand, 1):
        s = scores.get(i)
        score = float(s["score"]) if s else 0.0
        scored.append((score, -i, h))
        h.rerank_score = score
        h.rerank_reason = (s or {}).get("reason", "")

    scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
    # 不能按 "score > 0" 过滤：模型全打 0 分时（实测 bonsai-2 在某些输入下如此）
    # 会把候选几乎清空，退回原来那个更差的序列。统一取排序后的前 top_n 条，
    # 全是 0 分时也保持原有相对顺序（sort 的次键 -i 保证稳定）。
    kept = [h for _, _, h in scored[:top_n]]

    dropped = len(cand) - len(kept)
    return RerankResult(kept, dropped, "llm")


def _parse_single_score(raw: str) -> float | None:
    """从单条打分结果里取出 0-10 的分数。

    期望模型只回一个数字，但实测常带前后缀（"分数：8"、"8分"、代码块、"候选1得分9"）。
    策略：找出所有独立出现的 0-10 数字，优先选**单独成行/成句**的那个；
    都没有时才退而取最后一个（后缀写法的分数通常在末尾）。
    """
    text = (raw or "").strip()
    if not text:
        return None
    # 优先：整段就是一个数字（允许前后有空白/标点/代码围栏）
    m = re.fullmatch(r"""[\s`~>*\-：:。,\"'\[\]{}\w]*?(\d{1,2})[\s`~*。，分]+""", text)
    if m and int(m.group(1)) <= 10:
        return float(m.group(1))
    lone = re.findall(r"(?<![\d.])(\d{1,2})(?![\d.])", text)
    lone = [int(x) for x in lone if int(x) <= 10]
    if not lone:
        return None
    # 单行输出（模型按要求只回数字）时 lone 只有一个元素；多数字时取最后一个
    return float(lone[-1])


def _parse_scores(raw: str) -> dict[int, dict]:
    """解析重排结果。同时接受三种写法，因为不同模型各写各的：

    - {"scores":[[1,8],[2,3]]}            —— 当前提示词要求的紧凑写法
    - {"scores":[{"id":1,"score":8}]}     —— 旧的带 reason 写法
    - {"1":8,"2":3}                        —— 少数模型会带的扁平映射
    """
    m = _JSON_RE.search(raw or "")
    if not m:
        return {}
    try:
        data = json.loads(m.group(0))
    except json.JSONDecodeError:
        return {}

    pairs: list[tuple[int, float, str]] = []

    def _add(idx: Any, sc: Any, reason: str = "") -> None:
        try:
            i = int(idx)
            v = float(sc)
        except (TypeError, ValueError):
            return
        pairs.append((i, max(0.0, min(10.0, v)), str(reason)[:120]))

    arr = data.get("scores") if isinstance(data, dict) else data
    if isinstance(arr, dict):
        # 扁平映射 {"1": 8, "2": 3}
        for k, v in arr.items():
            _add(k, v)
    elif isinstance(arr, list):
        for item in arr:
            if isinstance(item, dict):
                _add(item.get("id"), item.get("score"), item.get("reason", ""))
            elif isinstance(item, (list, tuple)) and len(item) >= 2:
                _add(item[0], item[1])
    if not pairs and isinstance(data, dict):
        for k, v in data.items():  # 顶层就是扁平映射
            if k != "scores":
                _add(k, v)

    out: dict[int, dict] = {}
    for i, v, reason in pairs:
        out[i] = {"score": v, "reason": reason}
    return out
