# -*- coding: utf-8 -*-
"""中文关键词抽取（无分词器依赖）。

环境里没有 jieba，这里用「停用词/停用字切分 + 长词首尾窗口」近似分词：
  引清调度如何改善平原河网水质？
    → 切掉「如何」「改善」→ 引清调度 / 平原河网水质
    → 长词再取首尾窗口 → 平原河网 / 河网水质 / 水质
得到的是真实检索词，而不是「调度如何」这类跨词碎片。
"""
from __future__ import annotations

import re

_TERM_RE = re.compile(r"[\u4e00-\u9fff]+|[A-Za-z][A-Za-z0-9\-]{1,}")

_STOPWORDS = {
    "如何", "什么", "怎么", "哪些", "为什么", "是否", "可以", "已经", "进行",
    "问题", "影响", "情况", "这是", "以及", "或者", "但是", "这个", "那个",
    "我们", "他们", "由于", "因此", "所以", "如果", "根据", "方式", "主要",
    "一个", "没有", "不是", "就是", "还是", "方面", "相关", "具体", "一般",
    "改善", "研究", "分析", "方法", "变化", "统计",
}

_STOP_CHARS = set(
    "的了是在和有与及或对从被把为以这种那些个之其也就都而且要会能可该你我他她它吗呢吧啊"
)

_EN_STOP = {"the", "and", "for", "with", "that", "this", "from", "are", "was"}


def _segment_cjk(run: str) -> list[str]:
    """用停用词/停用字切分，再从长块取首尾窗口。"""
    # 1) 多字停用词切分
    chunks: list[str] = []
    buf = ""
    i = 0
    while i < len(run):
        hit = None
        for w in _STOPWORDS:
            if run.startswith(w, i):
                hit = w
                break
        if hit:
            if buf:
                chunks.append(buf)
            buf = ""
            i += len(hit)
        else:
            buf += run[i]
            i += 1
    if buf:
        chunks.append(buf)

    out: list[str] = []
    for c in chunks:
        # 2) 单字停用字切分
        parts: list[str] = []
        seg = ""
        for ch in c:
            if ch in _STOP_CHARS:
                if seg:
                    parts.append(seg)
                seg = ""
            else:
                seg += ch
        if seg:
            parts.append(seg)

        for p in parts:
            if len(p) < 2:
                continue
            if len(p) <= 4:
                out.append(p)
                continue
            # 3) 长块：整体 + 首尾窗口
            out.append(p)
            for size in (4, 3, 2):
                for cand in (p[-size:], p[:size]):
                    if cand not in out:
                        out.append(cand)
    return out


def extract_terms(text: str, limit: int = 14) -> list[str]:
    """从问题里抽取关键词（用于高亮 / 二次检索建议）。"""
    text = text or ""
    candidates: list[str] = []
    for run in _TERM_RE.findall(text):
        if run.isascii():
            low = run.lower()
            if len(low) >= 2 and low not in _EN_STOP:
                candidates.append(run)
            continue
        candidates.extend(_segment_cjk(run))

    seen: set[str] = set()
    uniq: list[str] = []
    for t in candidates:
        t = t.strip()
        if len(t) < 2 or t in _STOPWORDS:
            continue
        key = t.lower()
        if key in seen:
            continue
        seen.add(key)
        uniq.append(t)

    # 长词优先（更具体），但保留包含关系里的短词
    uniq.sort(key=lambda x: -len(x))
    result: list[str] = []
    for t in uniq:
        if len(t) > 12:
            continue
        result.append(t)
        if len(result) >= limit:
            break
    return result
