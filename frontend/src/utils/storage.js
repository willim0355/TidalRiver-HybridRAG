/**
 * 会话持久化（localStorage）。
 * 结构：{ sessions: [{id, title, createdAt, updatedAt, messages}], activeId }
 * 与河网项目的 utils/storage.js 同一思路：本地多会话，刷新不丢。
 */
const KEY = 'paper-rag.sessions.v1'
const MAX_SESSIONS = 50

export function loadStore() {
  try {
    const raw = localStorage.getItem(KEY)
    if (!raw) return { sessions: [], activeId: null }
    const data = JSON.parse(raw)
    if (!data || !Array.isArray(data.sessions)) return { sessions: [], activeId: null }
    return data
  } catch {
    return { sessions: [], activeId: null }
  }
}

export function saveStore(store) {
  try {
    // 只保留最近 50 个会话，防止 localStorage 撑爆
    const sessions = [...(store.sessions || [])]
      .sort((a, b) => (b.updatedAt || 0) - (a.updatedAt || 0))
      .slice(0, MAX_SESSIONS)
    localStorage.setItem(KEY, JSON.stringify({ ...store, sessions }))
  } catch {
    /* 配额满或隐私模式，静默失败 */
  }
}

export function newSession() {
  const now = Date.now()
  return {
    id: `s-${now}-${Math.random().toString(36).slice(2, 7)}`,
    title: '新对话',
    createdAt: now,
    updatedAt: now,
    messages: [],
  }
}

/** 用第一条用户提问作为会话标题 */
export function deriveTitle(messages) {
  const first = messages.find((m) => m.role === 'user')
  if (!first) return '新对话'
  const t = String(first.content || '').replace(/\s+/g, ' ').trim()
  return t.length > 24 ? t.slice(0, 24) + '…' : t || '新对话'
}

export function formatTime(ts) {
  if (!ts) return ''
  const d = new Date(ts)
  const now = new Date()
  const sameDay = d.toDateString() === now.toDateString()
  const pad = (n) => String(n).padStart(2, '0')
  if (sameDay) return `${pad(d.getHours())}:${pad(d.getMinutes())}`
  if (d.getFullYear() === now.getFullYear()) {
    return `${d.getMonth() + 1}/${d.getDate()} ${pad(d.getHours())}:${pad(d.getMinutes())}`
  }
  return `${d.getFullYear()}/${d.getMonth() + 1}/${d.getDate()}`
}
