import { useMemo, useState } from 'react'
import { Image as ImageIcon, ChevronDown, ChevronRight, Search, Layers, Sigma } from 'lucide-react'
import { imageUrl } from '../api.js'
import FormulaText from './FormulaText.jsx'

/** 粗判一段文本是否含公式，用于显示 Sigma 标记 */
const HAS_FORMULA = /\$\$[\s\S]*?\$\$|\$[^$\n]{1,600}?\$|\\\[|\s*\\\(/

function FormulaBadge() {
  return (
    <span
      className="flex items-center gap-0.5 rounded bg-violet-500/15 px-1 py-0.5 text-[10px] text-violet-700"
      title="该片段包含公式，已用 KaTeX 渲染"
    >
      <Sigma className="h-2.5 w-2.5" /> 公式
    </span>
  )
}

/** 长度配色：越接近上限越暖 */
function lengthTone(len, max) {
  const r = max > 0 ? len / max : 0
  if (r > 0.95) return 'bg-amber-100 text-amber-700 border-amber-500/30'
  if (r > 0.7) return 'bg-teal-50 text-teal-700 border-teal-300'
  if (r > 0.4) return 'bg-emerald-50 text-emerald-700 border-emerald-200'
  return 'bg-slate-200 text-slate-500 border-slate-200'
}

function ChunkCard({ c, max, onOpenImage }) {
  const [open, setOpen] = useState(false)
  return (
    <div className="rounded-lg border border-slate-200 bg-white">
      <button
        onClick={() => setOpen((v) => !v)}
        className="flex w-full items-start gap-2.5 p-3 text-left"
      >
        {open ? (
          <ChevronDown className="mt-0.5 h-4 w-4 shrink-0 text-slate-500" />
        ) : (
          <ChevronRight className="mt-0.5 h-4 w-4 shrink-0 text-slate-500" />
        )}
        <span className="shrink-0 rounded bg-slate-100 px-1.5 py-0.5 font-mono text-[11px] text-slate-500">
          #{c.index}
        </span>
        <div className="min-w-0 flex-1">
          <div className="truncate text-xs text-slate-500">{c.heading_str || '(无标题路径)'}</div>
          {!open && <div className="mt-0.5 truncate text-[11px] text-slate-500">{c.preview}</div>}
        </div>
        <div className="flex shrink-0 items-center gap-1.5">
          {HAS_FORMULA.test(c.text) && <FormulaBadge />}
          {c.images.length > 0 && (
            <span className="flex items-center gap-0.5 rounded bg-emerald-50 px-1 py-0.5 text-[10px] text-emerald-600">
              <ImageIcon className="h-2.5 w-2.5" /> {c.images.length}
            </span>
          )}
          <span className={`rounded border px-1.5 py-0.5 font-mono text-[10px] ${lengthTone(c.length, max)}`}>
            {c.length} 字
          </span>
        </div>
      </button>

      {open && (
        <div className="space-y-2 border-t border-slate-200 px-3 py-3">
          <div className="rounded bg-slate-50 p-3 text-xs leading-relaxed text-slate-700">
            {/* 公式走 KaTeX，其余保持等宽文本 */}
            <FormulaText text={c.text} />
          </div>
          {c.images.length > 0 && (
            <div className="flex flex-wrap gap-2">
              {c.images.map((img) => (
                <button
                  key={img}
                  onClick={() => onOpenImage?.(imageUrl(img))}
                  className="overflow-hidden rounded border border-slate-200 hover:border-teal-400"
                  title={img}
                >
                  <img
                    src={imageUrl(img)}
                    alt=""
                    loading="lazy"
                    className="h-24 w-auto object-cover"
                  />
                </button>
              ))}
            </div>
          )}
          <div className="flex flex-wrap gap-3 font-mono text-[10px] text-slate-500">
            <span>{c.chunk_id}</span>
            <span>type={c.chunk_type}</span>
            <span>len={c.length}</span>
          </div>
        </div>
      )}
    </div>
  )
}

export default function ChunkViewer({ doc, mode = 'list', onOpenImage }) {
  const [q, setQ] = useState('')
  const max = doc.stats.max_len || 1

  const filtered = useMemo(() => {
    const needle = q.trim().toLowerCase()
    if (!needle) return doc.chunks
    return doc.chunks.filter(
      (c) =>
        c.text.toLowerCase().includes(needle) ||
        c.heading_str.toLowerCase().includes(needle),
    )
  }, [doc.chunks, q])

  if (mode === 'doc') {
    return (
      <div className="mx-auto max-w-4xl px-6 py-5">
        <div className="mb-3 text-xs text-slate-500">
          按 chunk 顺序拼接的完整正文（含【章节路径】前缀与 [图片说明]），就是实际送入向量化的文本。
        </div>
        <div className="space-y-4">
          {doc.chunks.map((c) => (
            <div key={c.chunk_id}>
              <div className="mb-1 flex items-center gap-2 text-[11px] text-slate-500">
                <span className="rounded bg-slate-100 px-1.5 py-0.5 font-mono">#{c.index}</span>
                <span>{c.length} 字</span>
                <span className="truncate">{c.heading_str}</span>
              </div>
              <div className="rounded-lg border border-slate-200 bg-white p-3 text-sm leading-relaxed text-slate-700">
                <FormulaText text={c.text} />
              </div>
            </div>
          ))}
        </div>
      </div>
    )
  }

  return (
    <div className="mx-auto max-w-4xl px-6 py-4">
      <div className="mb-3 flex items-center gap-2">
        <div className="relative flex-1">
          <Search className="pointer-events-none absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-500" />
          <input
            value={q}
            onChange={(e) => setQ(e.target.value)}
            placeholder="在切分块内容中搜索…"
            className="w-full rounded-lg border border-slate-200 bg-white py-1.5 pl-9 pr-3 text-xs text-slate-900 outline-none placeholder:text-slate-500 focus:border-teal-500"
          />
        </div>
        <div className="flex items-center gap-1 text-[11px] text-slate-500">
          <Layers className="h-3.5 w-3.5" />
          {filtered.length} / {doc.chunks.length} 块
        </div>
      </div>

      {/* 长度分布条：一眼看出哪些块接近上限 */}
      <div className="mb-4 flex h-6 w-full items-end gap-[2px] rounded bg-slate-50 px-1 pb-1">
        {doc.chunks.map((c) => (
          <div
            key={c.chunk_id}
            title={`#${c.index} · ${c.length} 字`}
            className={`flex-1 rounded-t ${
              c.length / max > 0.95
                ? 'bg-amber-500'
                : c.length / max > 0.7
                  ? 'bg-teal-500'
                  : 'bg-emerald-600'
            }`}
            style={{ height: `${Math.max(6, (c.length / max) * 100)}%` }}
          />
        ))}
      </div>

      <div className="space-y-1.5">
        {filtered.map((c) => (
          <ChunkCard key={c.chunk_id} c={c} max={max} onOpenImage={onOpenImage} />
        ))}
        {filtered.length === 0 && (
          <div className="py-12 text-center text-sm text-slate-500">没有匹配的分块</div>
        )}
      </div>
    </div>
  )
}
