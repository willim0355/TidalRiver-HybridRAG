import React, { useMemo, useState } from 'react';
import {
  MessageSquarePlus,
  Trash2,
  Search,
  History,
  PanelLeftClose,
  PanelLeftOpen,
  X,
} from 'lucide-react';

/** Left rail listing saved conversations, newest first. */
export default function SessionSidebar({
  sessions,
  activeId,
  collapsed,
  onToggleCollapse,
  onNew,
  onSelect,
  onDelete,
  onDeleteAll,
  busy,
  runningIds,
}) {
  const [query, setQuery] = useState('');
  const runningSet = runningIds instanceof Set ? runningIds : new Set();

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return sessions;
    return sessions.filter((s) => {
      if (String(s.title || '').toLowerCase().includes(q)) return true;
      // also match the first user question inside the transcript
      const firstUser = (s.entries || []).find((e) => e.kind === 'user');
      return String(firstUser?.text || '').toLowerCase().includes(q);
    });
  }, [sessions, query]);

  if (collapsed) {
    return (
      <div className="flex w-11 shrink-0 flex-col items-center gap-3 border-r border-slate-200 bg-[#0d1117] py-3">
        <button
          type="button"
          onClick={onToggleCollapse}
          title="展开历史"
          className="rounded p-1.5 text-slate-500 hover:bg-slate-100 hover:text-slate-700"
        >
          <PanelLeftOpen size={16} />
        </button>
        <button
          type="button"
          onClick={onNew}
          title="新对话"
          className="rounded p-1.5 text-slate-500 hover:bg-slate-100 hover:text-emerald-700"
        >
          <MessageSquarePlus size={16} />
        </button>
        <div className="my-1 h-px w-6 bg-slate-100" />
        <div className="text-[10px] text-slate-500">{sessions.length}</div>
      </div>
    );
  }

  return (
    <aside className="flex w-60 shrink-0 flex-col border-r border-slate-200 bg-[#0d1117]">
      {/* header */}
      <div className="flex items-center justify-between px-3 py-2.5">
        <div className="flex items-center gap-1.5 text-[12px] text-slate-500">
          <History size={13} />
          历史对话
          <span className="text-slate-500">({sessions.length})</span>
        </div>
        <button
          type="button"
          onClick={onToggleCollapse}
          title="收起"
          className="rounded p-1 text-slate-500 hover:bg-slate-100 hover:text-slate-700"
        >
          <PanelLeftClose size={14} />
        </button>
      </div>

      {/* new + search */}
      <div className="space-y-2 px-3 pb-2">
        <button
          type="button"
          onClick={onNew}
          disabled={busy}
          className="flex w-full items-center justify-center gap-1.5 rounded border border-slate-200 bg-slate-100 px-2 py-1.5 text-[12px] text-slate-700 hover:bg-slate-100 hover:text-emerald-700 disabled:opacity-40"
        >
          <MessageSquarePlus size={13} />
          新对话
        </button>

        <div className="relative">
          <Search size={12} className="absolute left-2 top-[7px] text-slate-500" />
          <input
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="搜索对话…"
            className="w-full rounded border border-slate-200 bg-[#0b0e14] py-1 pl-6.5 pr-6 text-[11.5px] text-slate-700 outline-none placeholder:text-slate-500 focus:border-slate-200"
            style={{ paddingLeft: 24 }}
          />
          {query && (
            <button
              type="button"
              onClick={() => setQuery('')}
              className="absolute right-1.5 top-[6px] text-slate-500 hover:text-slate-500"
            >
              <X size={11} />
            </button>
          )}
        </div>
      </div>

      {/* list */}
      <div className="min-h-0 flex-1 overflow-y-auto px-2 pb-2">
        {filtered.length === 0 ? (
          <div className="px-2 py-6 text-center text-[11.5px] text-slate-500">
            {query ? '没有匹配的对话' : '还没有历史对话'}
          </div>
        ) : (
          filtered.map((session) => {
            const isActive = session.id === activeId;
            const count = (session.entries || []).filter((e) => e.kind === 'user').length;
            const isRunning = runningSet.has(session.id);
            return (
              <div
                key={session.id}
                className={`group relative mb-0.5 rounded px-2 py-1.5 ${
                  isActive
                    ? 'bg-slate-100 text-slate-800'
                    : 'text-slate-500 hover:bg-slate-100'
                }`}
              >
                <button
                  type="button"
                  onClick={() => onSelect(session.id)}
                  className="block w-full pr-5 text-left"
                >
                  <div className="flex items-center gap-1.5">
                    {isRunning && (
                      <span
                        title="此对话正在运行"
                        className="h-1.5 w-1.5 shrink-0 animate-pulse rounded-full bg-emerald-500"
                      />
                    )}
                    <span className="truncate text-[12px] leading-snug">
                      {session.title}
                    </span>
                  </div>
                  <div className="mt-0.5 flex items-center gap-1.5 text-[10px] text-slate-500">
                    <span>{formatWhen(session.updatedAt)}</span>
                    {count > 0 && <span>· {count} 轮</span>}
                    {isRunning && <span className="text-emerald-600">· 运行中</span>}
                  </div>
                </button>

                <button
                  type="button"
                  onClick={(e) => {
                    e.stopPropagation();
                    onDelete(session.id);
                  }}
                  title="删除"
                  className="absolute right-1 top-1.5 rounded p-1 text-slate-500 opacity-0 transition-opacity hover:bg-rose-950/60 hover:text-rose-700 group-hover:opacity-100"
                >
                  <Trash2 size={11} />
                </button>
              </div>
            );
          })
        )}
      </div>

      {/* footer */}
      {sessions.length > 0 && (
        <div className="border-t border-slate-200 px-3 py-2">
          <button
            type="button"
            onClick={onDeleteAll}
            className="flex w-full items-center justify-center gap-1 rounded px-2 py-1 text-[11px] text-slate-500 hover:bg-rose-100 hover:text-rose-700"
          >
            <Trash2 size={11} />
            清空全部历史
          </button>
        </div>
      )}
    </aside>
  );
}

function formatWhen(ts) {
  if (!ts) return '';
  const date = new Date(ts);
  const now = new Date();
  const sameDay =
    date.getFullYear() === now.getFullYear() &&
    date.getMonth() === now.getMonth() &&
    date.getDate() === now.getDate();

  if (sameDay) {
    return date.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' });
  }
  const yesterday = new Date(now);
  yesterday.setDate(now.getDate() - 1);
  if (
    date.getFullYear() === yesterday.getFullYear() &&
    date.getMonth() === yesterday.getMonth() &&
    date.getDate() === yesterday.getDate()
  ) {
    return '昨天';
  }
  if (date.getFullYear() === now.getFullYear()) {
    return date.toLocaleDateString('zh-CN', { month: 'numeric', day: 'numeric' });
  }
  return date.toLocaleDateString('zh-CN', { year: '2-digit', month: 'numeric', day: 'numeric' });
}
