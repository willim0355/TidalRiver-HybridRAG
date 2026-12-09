import { useEffect, useRef, useState } from 'react'
import {
  BadgeCheck, BrainCircuit, ChevronDown, ChevronRight, CircleAlert,
  Bot, Calculator, FileCheck2, ListFilter, Loader2, Search, Sparkles, Wrench,
} from 'lucide-react'

const STAGES = {
  routing: ['路由判断', BrainCircuit],
  tool_call: ['工具调用', Wrench],
  tool_result: ['工具结果', Wrench],
  model_call: ['模型调用', Bot],
  model_result: ['模型结果', Bot],
  analysis: ['分析摘要', BrainCircuit],
  terminal: ['受限终端', Wrench],
  retrieval: ['混合召回', Search],
  rerank: ['相关性重排', ListFilter],
  evidence: ['证据分析', FileCheck2],
  aggregation: ['聚合计算', Calculator],
  generation: ['回答生成', Sparkles],
  citation_validation: ['引用校验', BadgeCheck],
  evidence_alignment: ['支撑句定位', FileCheck2],
}

function StepIcon({ step }) {
  const Icon = STAGES[step.stage]?.[1] || BrainCircuit
  if (step.status === 'running') return <Loader2 className="h-3.5 w-3.5 animate-spin text-teal-600" />
  if (step.status === 'error') return <CircleAlert className="h-3.5 w-3.5 text-red-600" />
  return <Icon className="h-3.5 w-3.5 text-emerald-600" />
}

function detailText(step) {
  const d = step.detail || {}
  if (step.stage === 'aggregation') {
    const bits = []
    if (d['聚合']) bits.push(d['聚合'])
    const monthly = d['月度均值']
    if (monthly && typeof monthly === 'object') {
      const keys = Object.keys(monthly)
      bits.push(`月均 ${keys.length} 个月`)
    }
    return bits.join(' · ')
  }
  if (step.stage === 'retrieval' && step.status === 'done') {
    return `Dense ${d.dense_recalled ?? 0} · BM25 ${d.lexical_recalled ?? 0} · 融合 ${d.fused ?? 0}`
  }
  if (step.stage === 'rerank' && d.method) return `方式 ${d.method} · 保留 ${d.kept ?? 0}`
  if (step.stage === 'evidence' && d.score != null) return `置信度 ${d.score} · ${d.method || ''}`
  if (step.stage === 'citation_validation') {
    if (d.invalid_ids?.length) return `已移除越界引用 ${d.invalid_ids.join(', ')}`
    if (d.missing) return '回答没有包含有效引用'
    if (d.used_ids?.length) return `引用 ${d.used_ids.map((id) => `[${id}]`).join(' ')}`
  }
  return ''
}

function DetailBlock({ step }) {
  const d = step.detail || {}
  const summary = detailText(step)
  const rows = []

  if (d.tool) rows.push(`工具：${d.tool}`)
  if (d.model) rows.push(`模型：${d.model}`)
  if (d.command) rows.push(`命令：${d.command}`)
  if (d.cwd) rows.push(`目录：${d.cwd}`)
  if (d.exit_code !== undefined) rows.push(`退出码：${d.exit_code ?? '超时'}`)
  if (d.timing_ms != null) rows.push(`耗时：${d.timing_ms} ms`)
  if (d.arguments) {
    const args = d.arguments
    rows.push(`参数：query=${args.query || ''} · top_k=${args.top_k ?? '-'} · recall_k=${args.recall_k ?? '-'}`)
    if (args.doc_filter) rows.push(`文档过滤：${args.doc_filter}`)
  }
  if (d.reason) rows.push(`判断依据：${d.reason}`)
  if (summary) rows.push(summary)

  if (Array.isArray(d.scores)) {
    for (const item of d.scores) {
      rows.push(`重排 ${item.score ?? '-'}：${item.title || item.chunk_id}${item.reason ? ` · ${item.reason}` : ''}`)
    }
  }
  if (Array.isArray(d.selected_sources)) {
    for (const item of d.selected_sources) {
      rows.push(`证据 [${item.id}]：${item.title}${item.rerank_score != null ? ` · 重排 ${item.rerank_score}` : ''}`)
    }
  }

  const stdout = String(d.stdout || '').trim()
  const stderr = String(d.stderr || '').trim()
  if (!rows.length && !stdout && !stderr) return null
  return (
    <div className="mt-1 space-y-0.5 rounded border border-slate-200 bg-slate-50 px-2 py-1.5 font-mono text-[10px] leading-relaxed text-slate-500">
      {rows.map((row, index) => <div key={`${step.id}-detail-${index}`}>{row}</div>)}
      {stdout && (
        <details className="pt-1">
          <summary className="cursor-pointer text-slate-500">标准输出</summary>
          <pre className="mt-1 max-h-56 overflow-auto whitespace-pre-wrap break-all rounded bg-slate-100 p-2 text-[10px] text-slate-600">{stdout}</pre>
        </details>
      )}
      {stderr && (
        <details className="pt-1">
          <summary className="cursor-pointer text-amber-600">错误输出</summary>
          <pre className="mt-1 max-h-40 overflow-auto whitespace-pre-wrap break-all rounded bg-amber-50 p-2 text-[10px] text-amber-700">{stderr}</pre>
        </details>
      )}
    </div>
  )
}

export default function ProcessTimeline({ steps = [], streaming = false, defaultOpen }) {
  // 运行中默认展开（看得到实时进度）；结束后默认收起，避免把回答挤到下面
  const [open, setOpen] = useState(defaultOpen ?? streaming)
  const initialized = useRef(false)
  useEffect(() => {
    if (!initialized.current) {
      initialized.current = true
      setOpen(defaultOpen ?? streaming)
    }
  }, [defaultOpen, streaming])
  if (!steps.length) return null
  return (
    <div className="overflow-hidden rounded-lg border border-slate-200 bg-slate-50">
      <button
        type="button"
        onClick={() => setOpen((value) => !value)}
        className="flex w-full items-center gap-2 px-3 py-2 text-left"
      >
        {open ? <ChevronDown className="h-3.5 w-3.5 text-slate-500" /> : <ChevronRight className="h-3.5 w-3.5 text-slate-500" />}
        {streaming && <Loader2 className="h-3.5 w-3.5 animate-spin text-teal-600" />}
        <span className="text-xs font-medium text-slate-700">执行过程</span>
        <span className="ml-auto font-mono text-[10px] text-slate-500">{steps.length} 条</span>
      </button>

      {open && (
        <div className="space-y-0.5 border-t border-slate-200 px-3 py-2">
          {steps.map((step, index) => {
            const displayStep = !streaming && step.status === 'running'
              ? { ...step, status: 'done' }
              : step
            return (
              <div key={step.eventKey || `${step.id}-${index}`} className="grid grid-cols-[18px_90px_minmax(0,1fr)] items-start gap-2 py-1">
                <span className="pt-0.5"><StepIcon step={displayStep} /></span>
                <span className="text-[11px] text-slate-500">{STAGES[displayStep.stage]?.[0] || displayStep.stage}</span>
                <span className="min-w-0 text-[11px] leading-relaxed text-slate-700">
                  {displayStep.message}
                  <DetailBlock step={displayStep} />
                </span>
              </div>
            )
          })}
        </div>
      )}
    </div>
  )
}
