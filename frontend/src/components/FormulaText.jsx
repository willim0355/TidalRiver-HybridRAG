import { useMemo } from 'react'
import katex from 'katex'

/**
 * 把一段「原文片段」按公式 / 普通文字切开渲染。
 *
 * 为什么需要这个组件：
 * 语料里的 chunk 正文是原始 LaTeX：
 *   $$\n\begin{array}{c}...\end{array}\n$$
 *   $A_{0,j}$ 为水表面面积
 * 右侧引用面板、文档切分预览如果直接当纯文本显示，就会看到一堆
 * "\frac { \partial ..." 的代码。它们不是 Markdown 全文渲染的场景
 * （正文里有图题、章节前缀等），所以单独做一个轻量渲染器。
 *
 * 支持的写法：
 *   $$...$$  块级公式（独占一行）
 *   \[...\]  块级公式
 *   $...$    行内公式
 *   \(...\)  行内公式
 */
const FORMULA_RE = /(\$\$[\s\S]*?\$\$|\\\[[\s\S]*?\\\]|\$[^$\n]{1,600}?\$|\\\([\s\S]*?\\\))/g

/**
 * 裸 LaTeX 识别：语料里大量公式**没有**用 $ 包裹，PDF 抽取后直接是
 *   B _ { s } \frac { \partial h } { \partial t } + ... = q\tag{2-2}
 *
 * 做法：**按行处理**。一行里只要出现 \命令，且该行「像公式」
 * （字符合多数是 LaTeX 符号），就把整行当作一个公式。
 * 按行比正则更可靠 —— 实测用带 [^\n，。]*? 的正则会因为前缀贪婪
 * 把一条公式拆成十几个碎片。
 */
function looksLikeTexLine(line) {
  const t = line.trim()
  if (!t) return false
  if (!/\\[a-zA-Z]{2,}/.test(t)) return false
  // 中文密度过高 → 是正文里夹了个命令，不整行当公式
  const cjk = (t.match(/[\u4e00-\u9fff]/g) || []).length
  if (cjk > t.length * 0.35) return false
  // LaTeX 特征字符占比
  const texish = (t.match(/[\\{}^_]/g) || []).length
  return texish >= 3
}

const BLOCK_ENV_RE = /\\begin\{(array|aligned|matrix|pmatrix|bmatrix|cases)\}[\s\S]*?\\end\{\1\}/

function renderTex(tex, displayMode) {
  try {
    return katex.renderToString(tex, {
      displayMode,
      throwOnError: false,
      strict: false,
      trust: false,
      output: 'html',
    })
  } catch {
    return null
  }
}

/**
 * 括号平衡检查。
 *
 * 先把「会被 KaTeX 当作参数、但本身不该计入配对」的部分剔除：
 * - \tag{...} / \text{...} 之类命令的参数：整体替换成占位符
 * 语料里 `q\tag{2-2}` 这类写法很常见，若直接数字符，
 * \tag 的 {} 会被算成不平衡，导致整条公式被误判为截断残片而不渲染。
 */
function texBalanced(tex) {
  // 去掉 \tag{...}、\label{...}、\text{...}、\mathrm{...} 等命令的参数内容
  const stripped = tex.replace(
    /\\[a-zA-Z]+\s*\{[^{}]*(?:\{[^{}]*\}[^{}]*)*\}/g,
    (m) => (/^\\[a-zA-Z]+\s*\{/.test(m) && !/^\\(frac|dfrac|tfrac|binom|sqrt)/.test(m) ? '{}' : m),
  )
  let d = 0
  for (const ch of stripped) {
    if (ch === '{') d++
    else if (ch === '}') d--
    if (d < 0) return false
  }
  return d === 0
}

/**
 * 严格渲染：先做括号平衡检查，再尝试 KaTeX。
 *
 * 两个实测坑（都来自真实语料）：
 * 1. `\tag{}` 只能在 displayMode 下使用，行内公式带 \tag 会直接抛
 *    "KaTeX parse error: \tag works only in display equations"。
 *    所以含 \tag 的一律按块级渲染。
 * 2. 语料里的公式常被 chunk 边界切开（括号不配对），
 *    这种残片应退回原样显示，而不是渲染成红色报错。
 */
function renderStrict(tex, displayMode) {
  const needsDisplay = /\\tag\s*\{/.test(tex) || /\\begin\{(array|aligned|matrix|cases)/.test(tex)
  const mode = displayMode || needsDisplay
  if (!texBalanced(tex)) return null
  return renderTex(tex, mode)
}

/** 判断一段以 $ 包裹的内容是否「真的像公式」，避免把金额 $5 当公式 */
function looksLikeFormula(inner) {
  if (!inner) return false
  // 含反斜杠命令、上下标、花括号、希腊字母 → 认为是公式
  return /[\\^_{}]/.test(inner) || /[\u0370-\u03ff]/.test(inner)
}

export default function FormulaText({ text, highlight = null, className = '' }) {
  const parts = useMemo(() => {
    const src = text || ''
    if (!src) return []

    const out = []
    let last = 0
    let key = 0
    let m
    FORMULA_RE.lastIndex = 0

    while ((m = FORMULA_RE.exec(src)) !== null) {
      const token = m[0]
      let inner = ''
      let display = false

      if (token.startsWith('$$')) {
        inner = token.slice(2, -2)
        display = true
      } else if (token.startsWith('\\[')) {
        inner = token.slice(2, -2)
        display = true
      } else if (token.startsWith('\\(')) {
        inner = token.slice(2, -2)
      } else {
        inner = token.slice(1, -1)
        // 行内 $...$：不像公式就还原成原文
        if (!looksLikeFormula(inner)) {
          continue
        }
      }

      const tex = inner.trim()
      if (!tex) continue
      const html = renderTex(tex, display)
      if (!html) continue

      if (m.index > last) {
        out.push({ kind: 'text', value: src.slice(last, m.index), key: key++ })
      }
      out.push({ kind: display ? 'block' : 'inline', html, key: key++, tex })
      last = m.index + token.length
    }

    if (last < src.length) {
      out.push({ kind: 'text', value: src.slice(last), key: key++ })
    }

    // 第二轮：逐行处理残余文本里的裸 LaTeX
    const refined = []
    for (const p of out) {
      if (p.kind !== 'text') {
        refined.push(p)
        continue
      }
      const value = p.value
      if (!value.includes('\\')) {
        refined.push(p)
        continue
      }

      // 先把 \begin{env}...\end{env} 整块拆出来
      const lines = value.split('\n')
      let bufText = []

      const flushText = () => {
        if (bufText.length) {
          refined.push({ kind: 'text', value: bufText.join('\n'), key: key++ })
          bufText = []
        }
      }

      let i = 0
      while (i < lines.length) {
        const line = lines[i]
        // 多行块环境：从这一行开始收集到 \end{...}
        if (BLOCK_ENV_RE.test(line)) {
          flushText()
          refined.push({
            kind: 'block',
            html: renderStrict(line.trim(), true),
            tex: line.trim(),
            key: key++,
          })
          i++
          continue
        }
        // 单行裸公式
        if (looksLikeTexLine(line)) {
          const html = renderStrict(line.trim(), false)
          if (html) {
            flushText()
            refined.push({ kind: 'inline', html, tex: line.trim(), key: key++ })
            i++
            continue
          }
        }
        bufText.push(line)
        i++
      }
      flushText()
    }

    return refined.filter((p) => !(p.kind === 'block' && !p.html))
  }, [text])

  // 没有公式：走纯文本（可选高亮）
  const plain = parts.length === 0 || parts.every((p) => p.kind === 'text')

  if (plain) {
    return (
      <span className={className}>
        {highlight ? highlight(text || '') : (text || '')}
      </span>
    )
  }

  return (
    <span className={className}>
      {parts.map((p) => {
        if (p.kind === 'text') {
          return (
            <span key={p.key} className="whitespace-pre-wrap">
              {highlight ? highlight(p.value) : p.value}
            </span>
          )
        }
        if (p.kind === 'block') {
          return (
            <div
              key={p.key}
              className="formula-block"
              title={p.tex.slice(0, 200)}
              dangerouslySetInnerHTML={{ __html: p.html }}
            />
          )
        }
        return (
          <span
            key={p.key}
            className="formula-inline"
            dangerouslySetInnerHTML={{ __html: p.html }}
          />
        )
      })}
    </span>
  )
}
