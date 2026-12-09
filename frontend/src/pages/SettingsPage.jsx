import { useState } from 'react'
import { SlidersHorizontal, Play, Loader2, RotateCcw, Info } from 'lucide-react'
import { search, buildRetrievalParams } from '../api.js'

function Slider({ label, hint, value, min, max, step, onChange, display }) {
  return (
    <div className="rounded-lg border border-slate-200 bg-white p-3">
      <div className="flex items-baseline justify-between">
        <label className="text-sm text-slate-700">{label}</label>
        <span className="font-mono text-sm text-teal-700">{display ?? value}</span>
      </div>
      {hint && <p className="mt-0.5 text-[11px] leading-relaxed text-slate-500">{hint}</p>}
      <input
        type="range"
        min={min}
        max={max}
        step={step}
        value={value}
        onChange={(e) => onChange(Number(e.target.value))}
        className="mt-2 h-1 w-full accent-teal-600"
      />
    </div>
  )
}

export default function SettingsPage({ params, setParams, health }) {
  const [q, setQ] = useState('苏州河水质变化')
  const [results, setResults] = useState(null)
  const [debug, setDebug] = useState(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  const reset = () =>
    setParams({ topK: 8, recallK: 30, scoreThreshold: 0, keywordBoost: true, docFilter: null })

  const run = async () => {
    if (!q.trim()) return
    setBusy(true)
    setError('')
    try {
      const r = await search(q.trim(), buildRetrievalParams(params))
      setResults(r.hits || [])
      setDebug(r.debug)
    } catch (e) {
      setError(String(e.message || e))
      setResults(null)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="min-h-0 flex-1 overflow-y-auto">
      <div className="mx-auto max-w-4xl px-6 py-6">
        <div className="flex items-center gap-2">
          <SlidersHorizontal className="h-4 w-4 text-teal-600" />
          <h2 className="text-base font-semibold text-slate-900">检索设置</h2>
          <button
            onClick={reset}
            className="ml-auto flex items-center gap-1.5 rounded-lg border border-slate-200 px-3 py-1.5 text-xs text-slate-700 hover:bg-slate-100"
          >
            <RotateCcw className="h-3.5 w-3.5" /> 恢复默认
          </button>
        </div>
        <p className="mt-1 text-sm text-slate-500">
          这里的参数会立即作用于对话问答。右侧预览可以实时对比不同参数下的召回结果。
        </p>

        <div className="mt-5 grid gap-5 lg:grid-cols-2">
          {/* 参数 */}
          <div className="space-y-2.5">
            <Slider
              label="topK（最终返回条数）"
              hint="直接进入大模型上下文的片段数量。调大召回更全但更慢、更贵。"
              value={params.topK}
              min={1}
              max={30}
              step={1}
              onChange={(v) => setParams({ ...params, topK: v })}
            />
            <Slider
              label="召回候选数 recallK"
              hint="向量库初始召回的候选数，再从中筛选 topK。应 ≥ topK。"
              value={params.recallK}
              min={5}
              max={100}
              step={5}
              onChange={(v) => setParams({ ...params, recallK: v })}
            />
            <Slider
              label="相似度阈值"
              hint="低于该分数的片段被丢弃。调高可减少噪声，但可能漏召回。"
              value={params.scoreThreshold}
              min={0}
              max={0.9}
              step={0.05}
              display={params.scoreThreshold.toFixed(2)}
              onChange={(v) => setParams({ ...params, scoreThreshold: v })}
            />
            <label className="flex items-start gap-2 rounded-lg border border-slate-200 bg-white p-3">
              <input
                type="checkbox"
                checked={params.keywordBoost}
                onChange={(e) => setParams({ ...params, keywordBoost: e.target.checked })}
                className="mt-0.5 accent-teal-600"
              />
              <span>
                <span className="text-sm text-slate-700">关键词加权</span>
                <span className="mt-0.5 block text-[11px] leading-relaxed text-slate-500">
                  与查询有字面重合的片段额外加分（上限 0.15）。对专有名词、河道名有帮助。
                </span>
              </span>
            </label>

            {params.docFilter && (
              <div className="flex items-center gap-2 rounded-lg border border-amber-700/40 bg-amber-50 p-3 text-xs text-amber-700">
                <Info className="h-3.5 w-3.5 shrink-0" />
                当前限定文档：{params.docFilter}
                <button
                  onClick={() => setParams({ ...params, docFilter: null })}
                  className="ml-auto underline-offset-2 hover:underline"
                >
                  取消限定
                </button>
              </div>
            )}

            <div className="rounded-lg border border-slate-200 bg-white p-3 text-[11px] leading-relaxed text-slate-500">
              <div className="mb-1 font-medium text-slate-500">系统固定参数</div>
              <div className="font-mono">
                embedding = {health?.config?.embed_model ?? 'bge-m3'} · dim=
                {health?.config?.embed_dim ?? '—'}
                <br />
                chunk_max_chars = {health?.config?.chunk_max_chars ?? '—'} · overlap ={' '}
                {health?.config?.chunk_overlap ?? '—'}
                <br />
                collection = {health?.index?.name ?? '—'} · count={' '}
                {health?.index?.count ?? 0}
              </div>
            </div>
          </div>

          {/* 实时预览 */}
          <div className="rounded-lg border border-slate-200 bg-white p-3">
            <div className="text-sm text-slate-700">效果预览</div>
            <div className="mt-2 flex gap-2">
              <input
                value={q}
                onChange={(e) => setQ(e.target.value)}
                onKeyDown={(e) => e.key === 'Enter' && run()}
                placeholder="输入查询试跑检索…"
                className="flex-1 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs text-slate-900 outline-none placeholder:text-slate-500 focus:border-teal-500"
              />
              <button
                onClick={run}
                disabled={busy || !q.trim()}
                className="flex items-center gap-1 rounded-lg bg-teal-600 px-3 py-1.5 text-xs text-white hover:bg-teal-700 disabled:opacity-50"
              >
                {busy ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Play className="h-3.5 w-3.5" />}
                试跑
              </button>
            </div>

            {error && <div className="mt-2 text-xs text-red-600">{error}</div>}

            {debug && (
              <div className="mt-2 flex flex-wrap gap-1.5 font-mono text-[10px] text-slate-500">
                <span className="rounded bg-slate-100 px-1.5 py-0.5">
                  召回 {debug.recalled}
                </span>
                <span className="rounded bg-slate-100 px-1.5 py-0.5">
                  保留 {debug.kept}
                </span>
                <span className="rounded bg-slate-100 px-1.5 py-0.5">
                  top_k={debug.top_k}
                </span>
              </div>
            )}

            <div className="mt-2 max-h-[420px] space-y-1.5 overflow-y-auto">
              {(results || []).map((h) => (
                <div
                  key={h.chunk_id}
                  className="rounded border border-slate-200 bg-slate-50 px-2.5 py-2"
                >
                  <div className="flex items-center gap-2">
                    <span className="font-mono text-[11px] text-teal-700">{h.score.toFixed(3)}</span>
                    <span className="truncate text-xs text-slate-700">{h.doc_title}</span>
                  </div>
                  <div className="mt-0.5 truncate text-[10px] text-slate-500">
                    {h.heading_path || h.chunk_id}
                  </div>
                  <div className="mt-0.5 truncate text-[10px] text-slate-500">
                    {h.text.slice(0, 90).replace(/\n/g, ' ')}
                  </div>
                </div>
              ))}
              {results && results.length === 0 && (
                <div className="py-6 text-center text-xs text-slate-500">
                  没有满足条件的结果，试试调低相似度阈值
                </div>
              )}
            </div>
          </div>
        </div>
      </div>
    </div>
  )
}
