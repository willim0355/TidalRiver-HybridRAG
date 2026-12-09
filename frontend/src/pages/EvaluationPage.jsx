import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  Bot, ChevronDown, ChevronRight, FileText, FlaskConical, Image as ImageIcon,
  Loader2, RefreshCw, Search, Trash2, XCircle,
} from 'lucide-react'
import {
  clearRuns, deleteRun, getRun, listReruns, listRuns,
} from '../api.js'
import MarkdownWithCitations from '../components/MarkdownWithCitations.jsx'
import ProcessTimeline from '../components/ProcessTimeline.jsx'
import ReferencePanel from '../components/ReferencePanel.jsx'

function Badge({ ok, label }) {
  return (
    <span
      className={`inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[10px] ${
        ok ? 'bg-emerald-50 text-emerald-600' : 'bg-red-50 text-red-600'
      }`}
    >
      {ok ? '✓' : '✗'} {label}
    </span>
  )
}

function ScoreBar({ score }) {
  if (!score) return <span className="text-[10px] text-slate-500">未评分</span>
  const items = [
    ['R', score.recall],
    ['P', score.precision],
    ['MRR', score.mrr],
    ['证据', score.evidence_recall],
  ].filter(([, v]) => v != null)
  return (
    <span className="flex flex-wrap items-center gap-1.5">
      {items.map(([k, v]) => (
        <span key={k} className="rounded bg-slate-100 px-1.5 py-0.5 font-mono text-[10px] text-slate-700">
          {k} {Number(v).toFixed(2)}
        </span>
      ))}
      {score.tool_ok != null && <Badge ok={score.tool_ok} label="工具" />}
    </span>
  )
}

function ModelBadge({ detail }) {
  const snap = detail.snapshot || {}
  const answerModel = detail.model_name || snap.llm_model || '未知'
  const rows = [
    ['回答模型', answerModel],
    ['嵌入模型', snap.embed_model ? `${snap.embed_model} (${snap.embed_dim}d)` : null],
    ['向量库', snap.collection ? `${snap.collection} · ${snap.chunk_count} 片段` : null],
    ['检索参数', snap.top_k != null
      ? `top_k=${snap.top_k} · recall_k=${snap.recall_k} · 重排保留 ${snap.rerank_top_n}`
      : null],
  ].filter(([, v]) => v)
  return (
    <div className="mb-3 rounded-lg border border-teal-200 bg-teal-50 px-3 py-2">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-[11px]">
        <span className="flex items-center gap-1.5 font-medium text-teal-700">
          <Bot className="h-3.5 w-3.5" />
          由 {answerModel} 生成
        </span>
        {rows.slice(1).map(([k, v]) => (
          <span key={k} className="text-slate-500">
            {k}：<span className="font-mono text-slate-500">{v}</span>
          </span>
        ))}
      </div>
    </div>
  )
}

export default function EvaluationPage() {
  const [reruns, setReruns] = useState([])
  const [activeRerun, setActiveRerun] = useState('')
  const [keyword, setKeyword] = useState('')
  const [rows, setRows] = useState([])
  const [total, setTotal] = useState(0)
  const [loading, setLoading] = useState(false)
  const [detail, setDetail] = useState(null)
  const [activeRef, setActiveRef] = useState(null)
  const [detailLoading, setDetailLoading] = useState(false)
  const [error, setError] = useState('')

  const loadReruns = useCallback(() => {
    listReruns()
      .then((payload) => setReruns(payload.items || []))
      .catch(() => setReruns([]))
  }, [])

  const loadRuns = useCallback(() => {
    setLoading(true)
    setError('')
    listRuns({ limit: 200, rerun: activeRerun, q: keyword })
      .then((payload) => {
        setRows(payload.items || [])
        setTotal(payload.total ?? 0)
      })
      .catch((err) => setError(String(err.message || err)))
      .finally(() => setLoading(false))
  }, [activeRerun, keyword])

  useEffect(() => { loadReruns() }, [loadReruns])
  useEffect(() => { loadRuns() }, [loadRuns])

  const openDetail = (runId) => {
    setDetailLoading(true)
    setActiveRef(null)
    getRun(runId)
      .then((payload) => setDetail(payload))
      .catch((err) => setError(String(err.message || err)))
      .finally(() => setDetailLoading(false))
  }

  const handleDelete = (runId) => {
    deleteRun(runId).then(() => {
      if (detail?.id === runId) setDetail(null)
      loadRuns()
      loadReruns()
    })
  }

  const handleClear = () => {
    if (!window.confirm('清空所有运行记录与产物？此操作不可恢复。')) return
    clearRuns().then(() => {
      setDetail(null)
      loadRuns()
      loadReruns()
    })
  }

  const summary = useMemo(() => {
    const scored = rows.filter((r) => r.score)
    if (!scored.length) return null
    const avg = (key) => {
      const vals = scored.map((r) => r.score?.[key]).filter((v) => typeof v === 'number')
      return vals.length ? vals.reduce((a, b) => a + b, 0) / vals.length : null
    }
    const toolOk = scored.filter((r) => r.score?.tool_ok === true).length
    return {
      n: scored.length,
      recall: avg('recall'),
      precision: avg('precision'),
      mrr: avg('mrr'),
      evidence: avg('evidence_recall'),
      toolAcc: toolVals(scored, toolOk),
    }
  }, [rows])

  function toolVals(scored, toolOk) {
    const withTool = scored.filter((r) => r.score?.tool_ok != null)
    return withTool.length ? toolOk / withTool.length : null
  }

  return (
    <div className="flex h-full min-h-0">
      {/* 左：批次 + 题目列表 */}
      <aside className="flex w-80 shrink-0 flex-col border-r border-slate-200 bg-slate-50">
        <div className="border-b border-slate-200 px-4 py-3">
          <div className="flex items-center gap-2 text-sm font-medium text-slate-700">
            <FlaskConical className="h-4 w-4" />
            评测结果
            <span className="ml-auto font-mono text-[10px] text-slate-500">{total}</span>
          </div>
          <select
            value={activeRerun}
            onChange={(e) => setActiveRerun(e.target.value)}
            className="mt-2 w-full rounded-md border border-slate-200 bg-white px-2 py-1.5 text-xs text-slate-700"
          >
            <option value="">全部批次</option>
            {reruns.map((r) => (
              <option key={r.rerun} value={r.rerun}>
                {r.rerun}（{r.n} 题）
              </option>
            ))}
          </select>
          <div className="relative mt-2">
            <Search className="pointer-events-none absolute left-2 top-1/2 h-3 w-3 -translate-y-1/2 text-slate-500" />
            <input
              value={keyword}
              onChange={(e) => setKeyword(e.target.value)}
              placeholder="搜索问题"
              className="w-full rounded-md border border-slate-200 bg-white py-1.5 pl-7 pr-2 text-xs text-slate-700"
            />
          </div>
          <div className="mt-2 flex gap-1.5">
            <button type="button" onClick={() => { loadRuns(); loadReruns() }}
              className="flex flex-1 items-center justify-center gap-1 rounded-md border border-slate-200 px-2 py-1 text-[11px] text-slate-500 hover:text-teal-700">
              <RefreshCw className="h-3 w-3" />刷新
            </button>
            <button type="button" onClick={handleClear}
              className="flex items-center justify-center gap-1 rounded-md border border-slate-200 px-2 py-1 text-[11px] text-slate-500 hover:border-red-300 hover:text-red-700">
              <Trash2 className="h-3 w-3" />清空
            </button>
          </div>
        </div>

        {summary && (
          <div className="grid grid-cols-3 gap-px border-b border-slate-200 bg-slate-100 text-center">
            {[
              ['Recall', summary.recall],
              ['Prec', summary.precision],
              ['MRR', summary.mrr],
              ['证据', summary.evidence],
              ['工具', summary.toolAcc],
              ['题数', summary.n],
            ].map(([k, v]) => (
              <div key={k} className="bg-white px-1 py-1.5">
                <div className="text-[9px] text-slate-500">{k}</div>
                <div className="font-mono text-[11px] text-slate-700">
                  {typeof v === 'number' ? (Number.isInteger(v) ? v : v.toFixed(3)) : v ?? '-'}
                </div>
              </div>
            ))}
          </div>
        )}

        <div className="flex-1 space-y-0.5 overflow-y-auto p-2">
          {loading && <div className="px-3 py-6 text-center text-xs text-slate-500">加载中…</div>}
          {!loading && !rows.length && (
            <div className="px-3 py-8 text-center text-xs text-slate-500">
              暂无运行记录，先跑一次评测
            </div>
          )}
          {rows.map((row) => (
            <div
              key={row.id}
              className={`group flex items-start gap-1.5 rounded-md px-2 py-1.5 ${
                detail?.id === row.id ? 'bg-teal-50' : 'hover:bg-slate-50'
              }`}
            >
              <button type="button" onClick={() => openDetail(row.id)} className="min-w-0 flex-1 text-left">
                <span className="flex items-center gap-1 text-[10px] text-slate-500">
                  {row.question_id || '—'}
                  {row.artifact_count > 0 && (
                    <span className="flex items-center gap-0.5 text-slate-500">
                      <ImageIcon className="h-2.5 w-2.5" />{row.artifact_count}
                    </span>
                  )}
                </span>
                <span className="mt-0.5 block truncate text-xs text-slate-700">{row.question}</span>
                <span className="mt-1 flex items-center gap-1.5">
                  <ScoreBar score={row.score} />
                </span>
              </button>
              <button type="button" onClick={() => handleDelete(row.id)}
                className="p-1 text-slate-400 opacity-0 transition hover:text-red-700 group-hover:opacity-100">
                <Trash2 className="h-3 w-3" />
              </button>
            </div>
          ))}
        </div>
      </aside>

      {/* 右：详情回放 */}
      <div className="flex min-h-0 min-w-0 flex-1 flex-col">
        {error && (
          <div className="flex items-center gap-2 border-b border-red-900/50 bg-red-50 px-5 py-2 text-xs text-red-700">
            <XCircle className="h-3.5 w-3.5" />{error}
          </div>
        )}
        {detailLoading && (
          <div className="flex flex-1 items-center justify-center text-xs text-slate-500">
            <Loader2 className="mr-2 h-4 w-4 animate-spin" /> 加载运行详情…
          </div>
        )}
        {!detailLoading && !detail && (
          <div className="flex flex-1 flex-col items-center justify-center gap-2 text-slate-500">
            <FileText className="h-8 w-8" />
            <p className="text-xs">选择左侧任意一条记录，回放当时的完整执行过程</p>
          </div>
        )}
        {!detailLoading && detail && (() => {
          const citation = detail.citation || {}
          const refs = detail.references || []
          return (
          <div className="min-h-0 flex-1 overflow-y-auto px-5 py-4">
            <div className="mb-3 flex flex-wrap items-center gap-2">
              <span className="rounded bg-slate-100 px-2 py-0.5 font-mono text-[11px] text-slate-700">
                {detail.question_id || detail.id}
              </span>
              {detail.rerun && (
                <span className="rounded bg-teal-50/40 px-2 py-0.5 text-[11px] text-teal-700">
                  {detail.rerun}
                </span>
              )}
              <span className="text-[11px] text-slate-500">{detail.created_at}</span>
              <span className="text-[11px] text-slate-500">
                {detail.latency_ms != null ? `${(detail.latency_ms / 1000).toFixed(1)}s` : ''}
              </span>
              <span className="ml-auto"><ScoreBar score={detail.score} /></span>
            </div>

            <h3 className="mb-2 text-sm text-slate-800">{detail.question}</h3>

            {/* 模型标识：谁生成的、用了什么模型 */}
            <ModelBadge detail={detail} />

            {/* 回答放最前，引用可点击联动 */}
            <div className="mb-4 rounded-lg border border-slate-200 bg-white">
              <div className="flex items-center gap-2 border-b border-slate-200 px-3 py-1.5">
                <Bot className="h-3.5 w-3.5 text-teal-600" />
                <span className="text-xs font-medium text-slate-700">
                  {detail.model_name || '未知模型'} 的回答
                </span>
                {citation?.used_ids?.length > 0 && (
                  <span className="ml-auto font-mono text-[10px] text-slate-500">
                    引用 {citation.used_ids.length} 处
                  </span>
                )}
              </div>
              <div className="md-body px-3 py-2.5 text-sm text-slate-800">
                <MarkdownWithCitations
                  content={detail.answer || ''}
                  references={refs}
                  onCite={(n) => setActiveRef(n)}
                />
              </div>
            </div>

            {/* 引用面板：与回答紧邻，点引用标记会高亮对应项 */}
            <div className="mb-4">
              <ReferencePanel
                references={refs}
                activeIndex={activeRef}
                onSelect={(index) => setActiveRef(index)}
              />
            </div>

            {/* 过程信息折叠，默认收起，避免淹没回答 */}
            <div className="mb-3">
              <ProcessTimeline
                steps={(detail.events || []).map((ev, i) => ({
                  id: ev.id || `e${i}`, eventKey: `${ev.id || 'e'}-${i}`,
                  stage: ev.stage, status: ev.status || 'done',
                  message: ev.message, detail: ev.detail || {},
                }))}
                streaming={false}
              />
            </div>

            {!!(detail.river_summary || []).length && (
              <details className="mb-3 rounded-lg border border-slate-200 bg-slate-50">
                <summary className="cursor-pointer px-3 py-2 text-xs text-slate-500">
                  河网服务端聚合（{detail.river_summary.length} 项）
                </summary>
                <div className="space-y-1 border-t border-slate-200 px-3 py-2 font-mono text-[11px] text-slate-500">
                  {detail.river_summary.map((s, i) => (
                    <div key={i}>
                      {s.tool} · {s.reach || '全网'} · {s.window}
                      {s.summary?.mean != null && ` · 均值 ${s.summary.mean}`}
                      {s.summary?.trend && ` · 趋势 ${s.summary.trend}`}
                      {s.summary?.lowest_month && ` · 最低月 ${s.summary.lowest_month.month}(${s.summary.lowest_month.mean})`}
                    </div>
                  ))}
                </div>
              </details>
            )}

            {!!(detail.artifacts || []).length && (
              <div className="mb-3 grid grid-cols-2 gap-2">
                {detail.artifacts.map((art) => (
                  <div key={art.id} className="rounded border border-slate-200 bg-white p-2">
                    <div className="mb-1 flex items-center gap-1 text-[10px] text-slate-500">
                      <ImageIcon className="h-3 w-3" />{art.kind} · {art.id}
                    </div>
                    <ArtifactViewer runId={detail.id} artifact={art} />
                  </div>
                ))}
              </div>
            )}

            {detail.snapshot && Object.keys(detail.snapshot).length > 0 && (
              <details className="mt-4 rounded-lg border border-slate-200 bg-slate-50">
                <summary className="cursor-pointer px-3 py-2 text-xs text-slate-500">
                  运行快照（可复现参数）
                </summary>
                <pre className="max-h-52 overflow-auto whitespace-pre-wrap break-all border-t border-slate-200 px-3 py-2 font-mono text-[10px] text-slate-500">
                  {JSON.stringify(detail.snapshot, null, 2)}
                </pre>
              </details>
            )}
          </div>
          )
        })()}
      </div>
    </div>
  )
}

function ArtifactViewer({ runId, artifact }) {
  const [open, setOpen] = useState(false)
  const [content, setContent] = useState(null)

  useEffect(() => {
    if (!open || content != null) return
    fetch(`/api/runs/${encodeURIComponent(runId)}/artifacts/${encodeURIComponent(artifact.id)}`)
      .then((r) => r.json())
      .then((payload) => setContent(payload.content || ''))
      .catch(() => setContent(''))
  }, [open, content, runId, artifact.id])

  return (
    <div>
      <button type="button" onClick={() => setOpen((v) => !v)}
        className="flex items-center gap-1 text-[11px] text-teal-600 hover:text-teal-700">
        {open ? <ChevronDown className="h-3 w-3" /> : <ChevronRight className="h-3 w-3" />}
        {open ? '收起' : '查看'}
      </button>
      {open && content && (
        artifact.kind === 'svg' ? (
          <div className="mt-1 rounded bg-white p-1"
            dangerouslySetInnerHTML={{ __html: content }} />
        ) : (
          <pre className="mt-1 max-h-48 overflow-auto whitespace-pre-wrap break-all rounded bg-slate-100 p-1.5 text-[9px] text-slate-600">
            {content.slice(0, 2000)}
          </pre>
        )
      )}
    </div>
  )
}
