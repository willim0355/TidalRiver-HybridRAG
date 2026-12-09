/**
 * Conversation persistence.
 *
 * Sessions are kept in localStorage so history survives a refresh. Each session
 * holds the rendered terminal entries plus the LLM-facing message list, so
 * continuing a restored conversation still sends correct follow-up context.
 */

const STORAGE_KEY = 'river-terminal.sessions.v1';

const MAX_SESSIONS = 50;
const MAX_ENTRIES_PER_SESSION = 400;

let idCounter = 0;
const makeId = () =>
  `s${Date.now().toString(36)}${(++idCounter).toString(36)}`;

export function createSession({ title = '新对话' } = {}) {
  return {
    id: makeId(),
    title,
    createdAt: Date.now(),
    updatedAt: Date.now(),
    entries: [],
    messages: [], // [{role, content}] used for LLM follow-up context
  };
}

export function titleFromQuestion(question) {
  const text = String(question || '').replace(/\s+/g, ' ').trim();
  if (!text) return '新对话';
  return text.length > 28 ? `${text.slice(0, 28)}…` : text;
}

function safeParse(raw) {
  try {
    const data = JSON.parse(raw);
    if (!Array.isArray(data)) return [];
    return data.filter(
      (s) => s && typeof s === 'object' && typeof s.id === 'string' && Array.isArray(s.entries),
    );
  } catch {
    return [];
  }
}

export function loadSessions() {
  if (typeof localStorage === 'undefined') return [];
  const sessions = safeParse(localStorage.getItem(STORAGE_KEY) || '[]');
  return sessions
    .map((s) => ({
      ...s,
      messages: Array.isArray(s.messages) ? s.messages : [],
      entries: Array.isArray(s.entries) ? s.entries : [],
    }))
    .sort((a, b) => (b.updatedAt || 0) - (a.updatedAt || 0));
}

export function saveSessions(sessions) {
  if (typeof localStorage === 'undefined') return;
  try {
    const trimmed = sessions
      .slice(0, MAX_SESSIONS)
      .map((s) => ({
        ...s,
        entries: (s.entries || []).slice(-MAX_ENTRIES_PER_SESSION),
      }));
    localStorage.setItem(STORAGE_KEY, JSON.stringify(trimmed));
  } catch (err) {
    // Quota exceeded or private mode: keep the app usable, drop persistence.
    if (typeof console !== 'undefined') {
      console.warn('[storage] failed to persist sessions:', err?.message || err);
    }
  }
}

export function clearStorage() {
  if (typeof localStorage === 'undefined') return;
  try {
    localStorage.removeItem(STORAGE_KEY);
  } catch {
    /* ignore */
  }
}
