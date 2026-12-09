import { useEffect, useMemo, useState } from 'react'
import {
  CheckSquare, Download, FileJson, FileText, ListChecks, RefreshCw, Square,
} from 'lucide-react'
import { loadStore, formatTime } from '../utils/storage.js'
import {
  buildConversationBundle,
  bundleToMarkdown,
  bundleToQuestionsCsv,
  downloadText,
  exportFilename,
  sessionExportStats,
} from '../utils/exportConversations.js'

function Summary({ label, value }) {
  return (
    <div className="border-r border-slate-200 px-5 last:border-r-0">
      <div className="text-[11px] text-slate-500">{label}</div>
      <div className="mt-0.5 font-mono text-lg text-slate-800">{value}</div>
    </div>
  )
}

export default function ExportPage() {
  const [sessions, setSessions] = useState([])
  const [selected, setSelected] = useState(() => new Set())

  const refresh = () => {
    const rows = loadStore().sessions || []
    setSessions(rows)
    setSelected((current) => {
      const valid = new Set([...current].filter((id) => rows.some((session) => session.id === id)))
      return valid.size ? valid : new Set(rows.map((session) => session.id))
    })
  }

  useEffect(() => {
    refresh()
  }, [])

  const selectedSessions = useMemo(
    () => sessions.filter((session) => selected.has(session.id)),
    [sessions, selected],
  )
  const selectedStats = useMemo(
    () => selectedSessions.reduce((total, session) => {
      const stats = sessionExportStats(session)
      return {
        questions: total.questions + stats.questions,
        steps: total.steps + stats.steps,
        tools: total.tools + stats.tools,
      }
    }, { questions: 0, steps: 0, tools: 0 }),
    [selectedSessions],
  )

  const toggle = (id) => {
    setSelected((current) => {
      const next = new Set(current)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })
  }

  const exportData = (format) => {
    if (!selectedSessions.length) return
    const bundle = buildConversationBundle(selectedSessions)
    if (format === 'json') {
      downloadText(JSON.stringify(bundle, null, 2), exportFilename('json'), 'application/json')
    } else if (format === 'markdown') {
      downloadText(bundleToMarkdown(bundle), exportFilename('md'), 'text/markdown')
    } else {
      downloadText(bundleToQuestionsCsv(bundle), exportFilename('csv'), 'text/csv', true)
    }
  }

  const allSelected = sessions.length > 0 && selected.size === sessions.length

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <header className="flex shrink-0 items-center gap-3 border-b border-slate-200 px-6 py-4">
        <div>
          <h2 className="text-base font-semibold text-slate-900">导出对话记录</h2>
          <p className="mt-0.5 text-xs text-slate-500">问题、执行摘要、模型与工具调用、回答和引用来源</p>
        </div>
        <button
          type="button"
          onClick={refresh}
          className="ml-auto flex items-center gap-1.5 rounded-md border border-slate-200 px-2.5 py-1.5 text-xs text-slate-500 hover:border-slate-300 hover:text-slate-900"
        >
          <RefreshCw className="h-3.5 w-3.5" />
          刷新
        </button>
      </header>

      <div className="flex shrink-0 items-center border-b border-slate-200 bg-slate-50 py-3">
        <Summary label="已选会话" value={selectedSessions.length} />
        <Summary label="原始问题" value={selectedStats.questions} />
        <Summary label="执行步骤" value={selectedStats.steps} />
        <Summary label="工具调用" value={selectedStats.tools} />
      </div>

      <div className="flex shrink-0 flex-wrap items-center gap-2 border-b border-slate-200 px-6 py-3">
        <button
          type="button"
          onClick={() => setSelected(allSelected ? new Set() : new Set(sessions.map((session) => session.id)))}
          className="mr-auto flex items-center gap-1.5 text-xs text-slate-500 hover:text-slate-900"
        >
          {allSelected ? <CheckSquare className="h-4 w-4 text-teal-600" /> : <Square className="h-4 w-4" />}
          {allSelected ? '取消全选' : '选择全部'}
        </button>
        <button
          type="button"
          disabled={!selectedSessions.length}
          onClick={() => exportData('csv')}
          className="flex items-center gap-1.5 rounded-md border border-slate-200 px-3 py-1.5 text-xs text-slate-700 hover:border-teal-300 hover:text-teal-700 disabled:opacity-40"
        >
          <ListChecks className="h-3.5 w-3.5" />
          问题 CSV
        </button>
        <button
          type="button"
          disabled={!selectedSessions.length}
          onClick={() => exportData('markdown')}
          className="flex items-center gap-1.5 rounded-md border border-slate-200 px-3 py-1.5 text-xs text-slate-700 hover:border-teal-300 hover:text-teal-700 disabled:opacity-40"
        >
          <FileText className="h-3.5 w-3.5" />
          完整 Markdown
        </button>
        <button
          type="button"
          disabled={!selectedSessions.length}
          onClick={() => exportData('json')}
          className="flex items-center gap-1.5 rounded-md bg-teal-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-teal-700 disabled:opacity-40"
        >
          <FileJson className="h-3.5 w-3.5" />
          原始 JSON
        </button>
      </div>

      <div className="flex-1 overflow-y-auto px-6 py-4">
        {sessions.length === 0 ? (
          <div className="flex h-full flex-col items-center justify-center text-center text-slate-500">
            <Download className="mb-3 h-8 w-8" />
            <p className="text-sm">暂无可导出的对话记录</p>
          </div>
        ) : (
          <div className="mx-auto max-w-5xl space-y-2">
            {sessions.map((session) => {
              const checked = selected.has(session.id)
              const stats = sessionExportStats(session)
              return (
                <button
                  type="button"
                  key={session.id}
                  onClick={() => toggle(session.id)}
                  className={`grid w-full grid-cols-[24px_minmax(0,1fr)_auto] items-center gap-3 rounded-lg border px-4 py-3 text-left transition ${
                    checked
                      ? 'border-teal-300 bg-teal-50'
                      : 'border-slate-200 bg-white hover:border-slate-300'
                  }`}
                >
                  {checked ? <CheckSquare className="h-4 w-4 text-teal-600" /> : <Square className="h-4 w-4 text-slate-500" />}
                  <span className="min-w-0">
                    <span className="block truncate text-sm font-medium text-slate-800">{session.title || '未命名会话'}</span>
                    <span className="mt-0.5 block text-[11px] text-slate-500">更新于 {formatTime(session.updatedAt)}</span>
                  </span>
                  <span className="flex gap-3 font-mono text-[10px] text-slate-500">
                    <span>{stats.questions} 问题</span>
                    <span>{stats.steps} 步骤</span>
                    <span>{stats.tools} 工具</span>
                  </span>
                </button>
              )
            })}
          </div>
        )}
      </div>
    </div>
  )
}
