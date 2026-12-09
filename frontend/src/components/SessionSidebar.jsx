import { useState } from 'react'
import { Plus, Trash2, MessageSquare, Search, X, Check } from 'lucide-react'
import { formatTime } from '../utils/storage.js'

export default function SessionSidebar({
  sessions,
  hiddenCount = 0,
  activeId,
  onSelect,
  onNew,
  onDelete,
  onRename,
}) {
  const [q, setQ] = useState('')
  const [editingId, setEditingId] = useState(null)
  const [draft, setDraft] = useState('')

  const filtered = q.trim()
    ? sessions.filter(
        (s) =>
          (s.title || '').toLowerCase().includes(q.trim().toLowerCase()) ||
          s.messages?.some((m) =>
            String(m.content || '')
              .toLowerCase()
              .includes(q.trim().toLowerCase()),
          ),
      )
    : sessions

  const commitRename = (id) => {
    const t = draft.trim()
    if (t) onRename?.(id, t)
    setEditingId(null)
  }

  return (
    <div className="flex w-60 shrink-0 flex-col border-r border-slate-200 bg-slate-50">
      <div className="shrink-0 p-2.5">
        <button
          onClick={onNew}
          className="flex w-full items-center justify-center gap-1.5 rounded-lg bg-teal-600 px-3 py-2 text-xs font-medium text-white transition hover:bg-teal-700"
        >
          <Plus className="h-3.5 w-3.5" /> 新建对话
        </button>
        <div className="relative mt-2">
          <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3 w-3 -translate-y-1/2 text-slate-500" />
          <input
            value={q}
            onChange={(e) => setQ(e.target.value)}
            placeholder="搜索历史…"
            className="w-full rounded-md border border-slate-200 bg-white py-1.5 pl-7 pr-6 text-xs text-slate-800 outline-none placeholder:text-slate-500 focus:border-teal-500"
          />
          {q && (
            <button
              onClick={() => setQ('')}
              className="absolute right-1.5 top-1/2 -translate-y-1/2 text-slate-500 hover:text-slate-700"
            >
              <X className="h-3 w-3" />
            </button>
          )}
        </div>
      </div>

      <div className="min-h-0 flex-1 overflow-y-auto px-1.5 pb-2">
        {filtered.length === 0 && (
          <div className="px-2 py-8 text-center text-[11px] text-slate-500">
            {q ? '没有匹配的会话' : '还没有历史对话'}
          </div>
        )}
        {filtered.map((s) => {
          const active = s.id === activeId
          const count = s.messages?.length ?? 0
          return (
            <div
              key={s.id}
              className={`group mb-0.5 flex items-center gap-1.5 rounded-md px-2 py-1.5 transition ${
                active
                  ? 'bg-teal-50 ring-1 ring-inset ring-teal-400/30'
                  : 'hover:bg-slate-100'
              }`}
            >
              <MessageSquare
                className={`h-3.5 w-3.5 shrink-0 ${active ? 'text-teal-600' : 'text-slate-500'}`}
              />
              {editingId === s.id ? (
                <>
                  <input
                    autoFocus
                    value={draft}
                    onChange={(e) => setDraft(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter') commitRename(s.id)
                      if (e.key === 'Escape') setEditingId(null)
                    }}
                    className="min-w-0 flex-1 rounded border border-teal-400 bg-white px-1 py-0.5 text-xs text-slate-900 outline-none"
                  />
                  <button onClick={() => commitRename(s.id)} className="text-emerald-600">
                    <Check className="h-3 w-3" />
                  </button>
                </>
              ) : (
                <button
                  onClick={() => onSelect(s.id)}
                  onDoubleClick={() => {
                    setEditingId(s.id)
                    setDraft(s.title || '')
                  }}
                  className="min-w-0 flex-1 text-left"
                  title={`${s.title}\n双击重命名`}
                >
                  <div
                    className={`truncate text-xs ${active ? 'text-slate-900' : 'text-slate-700'}`}
                  >
                    {s.title || '新对话'}
                  </div>
                  <div className="flex items-center gap-1.5 text-[10px] text-slate-500">
                    <span>{formatTime(s.updatedAt)}</span>
                    {count > 0 && <span>· {count} 条</span>}
                  </div>
                </button>
              )}
              <button
                onClick={() => {
                  if (window.confirm(`删除会话「${s.title || '新对话'}」？`)) onDelete?.(s.id)
                }}
                className="shrink-0 rounded p-0.5 text-slate-500 opacity-0 transition hover:bg-red-100 hover:text-red-700 group-hover:opacity-100"
                title="删除会话"
              >
                <Trash2 className="h-3 w-3" />
              </button>
            </div>
          )
        })}
      </div>

      {hiddenCount > 0 && (
        <div className="shrink-0 border-t border-slate-200 bg-amber-50 px-2.5 py-2 text-[10px] leading-relaxed text-amber-600">
          有 {hiddenCount} 个会话已归档，这里不再显示
          <br />
          到「归档」页可撤销归档
        </div>
      )}
    </div>
  )
}
