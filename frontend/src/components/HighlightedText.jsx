import { useMemo } from 'react'

/**
 * 在大段正文里高亮。
 *
 * 两种模式：
 * 1) 传入 evidenceSentences（支撑回答的整句）→ 整句高亮（问题4 的主路径）
 * 2) 传入 terms（关键词）→ 词级高亮（兜底）
 *
 * 多词/多句互相包含时简单 split/join 会切错位置，因此统一：
 * 收集所有出现区间 → 按起点排序 → 合并重叠区间 → 按区间切片输出。
 */
export default function HighlightedText({
  text,
  terms = [],
  evidenceSentences = [],
  className = '',
}) {
  const segments = useMemo(() => {
    const src = text || ''
    if (!src) return [{ text: src, hit: false }]

    // 证据句优先：整句包含"。"在内的完整片段
    const needles =
      evidenceSentences.length > 0
        ? [...new Set(evidenceSentences.filter(Boolean))]
        : [...new Set((terms || []).filter(Boolean))]

    if (!needles.length) return [{ text: src, hit: false }]

    // 长串优先，避免短串先占位导致长串被切碎
    const sorted = [...needles].sort((a, b) => b.length - a.length)
    const ranges = []
    for (const w of sorted) {
      let i = src.indexOf(w)
      while (i !== -1) {
        ranges.push([i, i + w.length])
        i = src.indexOf(w, i + 1)
      }
    }
    if (!ranges.length) return [{ text: src, hit: false }]

    ranges.sort((a, b) => a[0] - b[0])
    const merged = [ranges[0]]
    for (let k = 1; k < ranges.length; k++) {
      const last = merged[merged.length - 1]
      const cur = ranges[k]
      if (cur[0] <= last[1]) last[1] = Math.max(last[1], cur[1])
      else merged.push([cur[0], cur[1]])
    }

    const out = []
    let pos = 0
    for (const [s, e] of merged) {
      if (s > pos) out.push({ text: src.slice(pos, s), hit: false })
      out.push({ text: src.slice(s, e), hit: true })
      pos = e
    }
    if (pos < src.length) out.push({ text: src.slice(pos), hit: false })
    return out
  }, [text, terms, evidenceSentences])

  const isSentenceMode = (evidenceSentences || []).length > 0

  return (
    <span className={className}>
      {segments.map((seg, i) =>
        seg.hit ? (
          <mark
            key={i}
            className={
              isSentenceMode
                ? 'rounded-sm bg-amber-100 px-0.5 text-amber-800 ring-1 ring-inset ring-amber-400/30'
                : 'rounded bg-amber-400/25 px-0.5 text-amber-700 ring-1 ring-inset ring-amber-400/30'
            }
          >
            {seg.text}
          </mark>
        ) : (
          <span key={i}>{seg.text}</span>
        ),
      )}
    </span>
  )
}
