# -*- coding: utf-8 -*-
"""纯文本处理工具：切句、证据句定位、引用规范化。

这里的函数**不依赖任何 LLM / 向量库 / 数据库**，只做字符串处理，
因此可以被检索链路（`retrieval`）、编排层（`agent`）、API 层（`api`）
同时复用。它们原先散落在 `agent/rag.py` 里——那个模块的主体是已被
统一 Agent 取代的旧编排——现在把还活着的纯函数收拢到这里。

设计原则：纯函数、无副作用、可单测。
"""
from __future__ import annotations

import re

from retrieval import rag_tools

# --------------------------------------------------------------------------
# 切句
# --------------------------------------------------------------------------

_SENT_SPLIT = re.compile(r"(?<=[。！？；\n])")


def split_sentences(text: str, min_len: int = 6) -> list[str]:
    """按中文句末标点切句，丢弃过短的碎片（页码、栏目标签等）。"""
    if not text:
        return []
    parts = [p.strip() for p in _SENT_SPLIT.split(text)]
    return [p for p in parts if len(p) >= min_len]


def answer_sentences_with_cite(answer: str, cite: int) -> list[str]:
    """找出回答里引用了 ``[cite]`` 的那些句子。

    本地模型常输出“结论。 [1]”这种尾随引用，先把引用归并到前一句再切句，
    否则那句话会因为不含 ``[1]`` 而被漏掉。
    """
    normalized = re.sub(
        r"([。！？；])\s*((?:\[\s*\d+\s*\]\s*)+)",
        lambda match: f"{match.group(2).strip()}{match.group(1)}",
        answer or "",
    )
    return [s for s in split_sentences(normalized) if re.search(rf"\[\s*{cite}\s*\]", s)]


# --------------------------------------------------------------------------
# 证据句选择（词面重叠，不需要模型调用）
# --------------------------------------------------------------------------


def lexical_evidence_sentences(
    answer_sentences: list[str],
    source_sentences: list[str],
    limit: int,
) -> list[str]:
    """用词面重叠挑出支撑句，作为向量相似度不可用时的降级方案。

    打分 = 共享词数 + 3 字以上长词命中数 × 1.5。输出保持原文顺序，
    因为打乱顺序会让读者难以对照上下文。
    """
    if not source_sentences:
        return []
    answer_terms = set(rag_tools.extract_terms(" ".join(answer_sentences), limit=30))
    scored: list[tuple[float, int, str]] = []
    for index, sentence in enumerate(source_sentences):
        source_terms = set(rag_tools.extract_terms(sentence, limit=30))
        overlap = len(answer_terms & source_terms)
        phrase_hits = sum(1 for term in answer_terms if len(term) >= 3 and term in sentence)
        scored.append((overlap + phrase_hits * 1.5, -index, sentence))
    scored.sort(reverse=True)
    selected = {sentence for _, _, sentence in scored[:max(1, limit)]}
    return [sentence for sentence in source_sentences if sentence in selected]


_NUM_RE = re.compile(r"\d+(?:\.\d+)?\s*(?:%|mg/L|m|km|t|万吨|亿|个|条|处|年)?")


def retriever_terms_of(sentences: list[str]) -> list[str]:
    """从证据句里抽数值/单位，前端用来额外强调。"""
    out: list[str] = []
    for sentence in sentences:
        for match in _NUM_RE.finditer(sentence):
            value = match.group(0).strip()
            if len(value) >= 2 and value not in out:
                out.append(value)
    return out[:10]


def extract_terms(text: str, limit: int = 14) -> list[str]:
    """问题分词（转调 rag_tools，保留给设置页等非 Agent 路径）。"""
    return rag_tools.extract_terms(text, limit)


# --------------------------------------------------------------------------
# 引用编号规范化
# --------------------------------------------------------------------------

_CITATION_RE = re.compile(r"\[(\d+(?:\s*[,，\-–]\s*\d+)*)\]")


def citation_numbers(inner: str) -> list[int]:
    """把 ``[1,3-5]`` 里的 ``1,3-5`` 展开成 [1,3,4,5]。"""
    numbers: list[int] = []
    for part in re.split(r"\s*[,，]\s*", inner):
        match = re.fullmatch(r"(\d+)\s*[\-–]\s*(\d+)", part)
        if match:
            start, end = int(match.group(1)), int(match.group(2))
            if start <= end and end - start <= 20:  # 超长区间视为误写，忽略
                numbers.extend(range(start, end + 1))
            continue
        if part.strip().isdigit():
            numbers.append(int(part.strip()))
    return numbers


def normalize_answer_citations(answer: str, sources: list[dict]) -> tuple[str, dict]:
    """剔除越界引用编号，并返回机器可读的校验报告。

    报告字段：
        valid       没有越界编号、且至少引用了一条来源
        used_ids    实际引用到的编号
        invalid_ids 被剔掉的越界编号
        missing     有来源但一条都没引用
        source_count 可用来源总数
    """
    max_id = len(sources)
    if not sources:
        return answer or "", {
            "valid": True, "used_ids": [], "invalid_ids": [],
            "missing": False, "source_count": 0,
        }
    invalid: set[int] = set()
    used: set[int] = set()

    def replace(match: re.Match) -> str:
        valid_values = []
        for value in citation_numbers(match.group(1)):
            if 1 <= value <= max_id:
                used.add(value)
                if value not in valid_values:
                    valid_values.append(value)
            else:
                invalid.add(value)
        return "".join(f"[{value}]" for value in valid_values)

    cleaned = _CITATION_RE.sub(replace, answer or "")
    missing = bool(sources) and not used
    return cleaned, {
        "valid": not invalid and not missing,
        "used_ids": sorted(used),
        "invalid_ids": sorted(invalid),
        "missing": missing,
        "source_count": max_id,
    }


# --------------------------------------------------------------------------
# SSE 序列化（API 层共用）
# --------------------------------------------------------------------------


def sse(event: str, data: dict) -> str:
    """把一个事件序列化成 SSE 帧。"""
    import json

    payload = json.dumps(data, ensure_ascii=False)
    return f"event: {event}\ndata: {payload}\n\n"
