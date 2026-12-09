import React, { useCallback, useMemo } from 'react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import remarkMath from 'remark-math'
import rehypeKatex from 'rehype-katex'
import 'katex/dist/katex.min.css'

// 匹配文献引用 [C1]、河网证据 [N1]，并兼容历史数字引用 [1]。
const CITE_RE = /\[((?:C|N)(?:\d+|#)|\d+(?:\s*[,，\-–]\s*\d+)*)\]/g

function parseNumbers(inner) {
  if (/^(?:C|N)(?:\d+|#)$/.test(inner.trim())) return [inner.trim()]
  const nums = []
  for (const part of inner.split(/\s*[,，]\s*/)) {
    const m = part.match(/^(\d+)\s*[-–]\s*(\d+)$/)
    if (m) {
      const a = Number(m[1])
      const b = Number(m[2])
      if (b >= a && b - a < 50) {
        for (let i = a; i <= b; i++) nums.push(i)
        continue
      }
    }
    const n = Number(part.trim())
    if (Number.isFinite(n)) nums.push(n)
  }
  return nums
}

/**
 * 把一段文本切成「普通文字」与「引用序号」两类片段。
 */
function renderWithCitations(text, { onCite, validIds, resolveIndex }) {
  if (!text || typeof text !== 'string') return text
  if (!text.includes('[')) return text

  const out = []
  let last = 0
  let key = 0
  CITE_RE.lastIndex = 0
  let m
  while ((m = CITE_RE.exec(text)) !== null) {
    const nums = parseNumbers(m[1])
    const valid = nums.length > 0 && nums.every((n) => validIds.has(String(n)))
    if (!valid) continue

    if (m.index > last) out.push(text.slice(last, m.index))
    for (const n of nums) {
      // C#/N# 需要映射回 references 里的真实 index
      const target = resolveIndex ? resolveIndex(n) : n
      out.push(
        <button
          key={`c-${key++}`}
          type="button"
          data-cite={n}
          onClick={(e) => {
            e.preventDefault()
            e.stopPropagation()
            onCite?.(target)
          }}
          className="mx-0.5 inline-flex min-w-[1.25rem] items-center justify-center rounded bg-teal-100 px-1 align-baseline font-mono text-[0.72em] leading-[1.5] text-teal-700 ring-1 ring-inset ring-teal-400/30 transition hover:bg-teal-500/35 hover:text-teal-700"
          title={`查看引用 [${n}] 的原文`}
        >
          {n}
        </button>,
      )
    }
    last = m.index + m[0].length
  }
  if (last < text.length) out.push(text.slice(last))
  return out.length ? out : text
}

/** 递归处理 children；代码块与数学公式内部不做引用替换 */
function transformChildren(children, ctx) {
  return React.Children.map(children, (child) => {
    if (typeof child === 'string') {
      return <>{renderWithCitations(child, ctx)}</>
    }
    if (React.isValidElement(child)) {
      // 代码 / 行内代码 / 公式（KaTeX 生成的 span.math-*）保持原样
      const cls = String(child.props?.className || '')
      if (
        child.type === 'code' ||
        child.type === 'pre' ||
        cls.includes('math')
      ) {
        return child
      }
      const p = child.props
      if (p && p.children != null) {
        return React.cloneElement(child, {
          ...p,
          children: transformChildren(p.children, ctx),
        })
      }
    }
    return child
  })
}

/**
 * 把公式统一成 remark-math 能识别为「块级」的形式。
 *
 * 实测关键点（frontend/_mtest.mjs 验证过）：
 * remark-math 只把「$$ 前后有换行、块内独占多行」的写法解析成块级 math 节点：
 *     $$              <- 这一行
 *     a + b = 1 \tag{1}
 *     $$              <- 这一行
 * 而单行写法 `$$a+b=1$$` 会被解析成 **inlineMath**（行内公式），
 * 块内的 \tag{1-1} 编号也就不会右对齐显示。
 * 大模型输出的恰恰多是单行形式，所以这里统一改写成多行。
 */
export function normalizeMath(src) {
  if (!src) return ''
  let out = src

  // \[ ... \] -> $$ ... $$
  out = out.replace(/\\\[([\s\S]*?)\\\]/g, (_, body) => `$$${body}$$`)
  // \( ... \) -> $ ... $
  out = out.replace(/\\\(([\s\S]*?)\\\)/g, (_, body) => `$${body}$`)

  // 单行 $$...$$ 展开成独占三行（不能跨行匹配）。
  // 用全局 + 逐个替换的处理，兼容一行里出现多个 $$...$$ 的情况。
  out = out.replace(
    /^([ \t]*)((?:\$\$[^\n$]+\$\$[ \t]*)+)$/gm,
    (_, indent, seq) => {
      const parts = seq.match(/\$\$[^\n$]+\$\$/g) || []
      return parts
        .map((p) => {
          const body = p.slice(2, -2).trim()
          return `${indent}$$\n${indent}${body}\n${indent}$$`
        })
        .join('\n\n')
    },
  )

  // 逐行扫描：定位每个块公式的起止行，在块外补空行。
  // 逐行判断比正则前瞻可靠 —— 之前用正则会误把结束用的 $$ 当成起始行。
  const lines = out.split('\n')
  const isFence = (l) => /^[ \t]*\$\$[ \t]*$/.test(l)
  const blocks = [] // 记录 [startIdx, endIdx]
  let i = 0
  while (i < lines.length) {
    if (isFence(lines[i])) {
      // 找配对的结束行
      let j = i + 1
      while (j < lines.length && !isFence(lines[j])) j++
      if (j < lines.length) {
        blocks.push([i, j])
        i = j + 1
        continue
      }
    }
    i++
  }

  const result = []
  let cursor = 0
  for (const [s, e] of blocks) {
    // 块前
    for (let k = cursor; k < s; k++) result.push(lines[k])
    if (s > 0 && result.length && result[result.length - 1].trim() !== '') {
      result.push('') // 起始 $$ 前补空行
    }
    for (let k = s; k <= e; k++) result.push(lines[k])
    if (e + 1 < lines.length && lines[e + 1].trim() !== '') {
      result.push('') // 结束 $$ 后补空行
    }
    cursor = e + 1
  }
  for (let k = cursor; k < lines.length; k++) result.push(lines[k])

  return result.join('\n')
}

export default function MarkdownWithCitations({
  content,
  references = [],
  onCite,
  className = '',
}) {
  // 兜底引用：答案里出现正文根本没有的编号（如只有一个 [N1] 的证据，
  // 模型却写了 [C#]），一删就成了没有出处的裸数字。这类占位编号直接指向
  // 唯一那条证据——它本来就是模型该引的那条。
  const fallbackId = references.length === 1
    ? String(references[0].citation_id || references[0].index)
    : null
  const validIds = useMemo(() => {
    const ids = new Set()
    for (const reference of references) {
      // 同时接受纯序号与 C#/N# 形态：河网证据用 N1，文档证据用 C1
      if (reference.index != null) ids.add(String(reference.index))
      if (reference.citation_id) ids.add(String(reference.citation_id))
    }
    if (fallbackId) {
      if (/^N\d+$/.test(fallbackId)) ids.add('C#')
      if (/^C\d+$/.test(fallbackId)) ids.add('N#')
    }
    return ids
  }, [references, fallbackId])
  // "N1"/"C1" -> references 里的 index
  const resolveIndex = useCallback((token) => {
    if ((token === 'C#' || token === 'N#') && references.length === 1) {
      return references[0].index
    }
    for (const reference of references) {
      if (String(reference.citation_id) === String(token)) return reference.index
    }
    return token
  }, [references])
  const ctx = { onCite, validIds, resolveIndex }
  const body = normalizeMath(content || '')

  const hasCitations = validIds.size > 0 && body

  return (
    <div className={className}>
      <ReactMarkdown
        remarkPlugins={[remarkGfm, remarkMath]}
        rehypePlugins={[[rehypeKatex, { throwOnError: false, strict: false }]]}
        components={
          hasCitations
            ? {
                p: ({ children }) => <p>{transformChildren(children, ctx)}</p>,
                li: ({ children }) => <li>{transformChildren(children, ctx)}</li>,
                h1: ({ children }) => <h1>{transformChildren(children, ctx)}</h1>,
                h2: ({ children }) => <h2>{transformChildren(children, ctx)}</h2>,
                h3: ({ children }) => <h3>{transformChildren(children, ctx)}</h3>,
                h4: ({ children }) => <h4>{transformChildren(children, ctx)}</h4>,
                strong: ({ children }) => <strong>{transformChildren(children, ctx)}</strong>,
                em: ({ children }) => <em>{transformChildren(children, ctx)}</em>,
                blockquote: ({ children }) => (
                  <blockquote>{transformChildren(children, ctx)}</blockquote>
                ),
                td: ({ children }) => <td>{transformChildren(children, ctx)}</td>,
                th: ({ children }) => <th>{transformChildren(children, ctx)}</th>,
                // 表格外面套一层横向滚动容器
                table: ({ children }) => (
                  <div className="table-wrap">
                    <table>{children}</table>
                  </div>
                ),
              }
            : {
                table: ({ children }) => (
                  <div className="table-wrap">
                    <table>{children}</table>
                  </div>
                ),
              }
        }
      >
        {body}
      </ReactMarkdown>
    </div>
  )
}
