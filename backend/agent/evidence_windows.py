"""Select traceable original-text sentences without chopping off tail facts."""
from __future__ import annotations

import re
from typing import Any


def _terms(text: str) -> set[str]:
    terms = set(re.findall(r"[a-z0-9]+(?:[.-][a-z0-9]+)*", text.lower()))
    for phrase in re.findall(r"[\u4e00-\u9fff]+", text):
        terms.update(phrase[i:i + size] for size in (2, 3)
                     for i in range(len(phrase) - size + 1))
    return terms


def select_evidence_text(text: str, query: str, key_span: str = "",
                         budget: int = 1800) -> tuple[str, dict[str, Any]]:
    """Return original sentences in source order, with exact source offsets.

    The budget is soft for a single long sentence: integrity of the first
    selected sentence takes precedence over cutting a numeric fact in half.
    Selection is query-dependent, with diminishing returns for repeated terms.
    No answer keys or corpus-specific values participate in selection.
    """
    if budget < 1:
        raise ValueError("evidence budget must be positive")
    text = str(text or "")
    spans = [(m.start(), m.end()) for m in re.finditer(
        r"[^。！？；\n]+[。！？；\n]*|[。！？；\n]+", text)]
    if len(text) <= budget:
        chosen = list(range(len(spans)))
    else:
        query_terms = _terms(query)
        sentence_terms = [_terms(text[a:b]) & query_terms for a, b in spans]
        span_start = text.find(key_span) if key_span else -1
        chosen = []
        covered: set[str] = set()
        used = 0
        while len(chosen) < len(spans):
            ranked = []
            for i, (a, b) in enumerate(spans):
                if i in chosen or (chosen and used + b - a + 3 > budget):
                    continue
                overlap = (span_start >= 0 and a < span_start + len(key_span)
                           and b > span_start)
                novelty = len(sentence_terms[i] - covered)
                score = novelty + 0.1 * len(sentence_terms[i]) + (0.25 if overlap else 0)
                ranked.append((score, -i, i))
            if not ranked:
                break
            _, _, index = max(ranked)
            chosen.append(index)
            used += spans[index][1] - spans[index][0] + 3
            covered.update(sentence_terms[index])
    ranges: list[list[int]] = []
    for index in sorted(chosen):
        a, b = spans[index]
        if ranges and ranges[-1][1] == a:
            ranges[-1][1] = b
        else:
            ranges.append([a, b])
    selected = "\n…\n".join(text[a:b] for a, b in ranges)
    retained = sum(b - a for a, b in ranges)
    return selected, {
        "method": "query_sentence_coverage_v1", "source_chars": len(text),
        "retained_source_chars": retained, "truncated": retained < len(text),
        "ranges": ranges, "budget": budget, "budget_exceeded": len(selected) > budget,
        "complete_sentences": True,
        "sentence_integrity_scope": "no_additional_selector_cut; native_chunk_may_be_incomplete",
    }
