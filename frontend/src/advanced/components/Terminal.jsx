import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { ArrowDown, CornerDownLeft, Loader2, Square, Trash2 } from 'lucide-react';

import { askStream, getHealth, getTables } from '../api';
import {
  createSession,
  loadSessions,
  saveSessions,
  titleFromQuestion,
} from '../utils/storage';
import ChartCard from './ChartCard';
import FigureCard from './FigureCard';
import PlanBlock from './PlanBlock';
import SessionSidebar from './SessionSidebar';
import ShellBlock from './ShellBlock';
import SubagentBlock from './SubagentBlock';
import Timeline from './Timeline';
import WorkerPanel, {
  CollapsedHandle,
  DEFAULT_WIDTH,
  MAX_WIDTH,
  MIN_WIDTH,
  loadPanelWidth,
  savePanelWidth,
} from './WorkerPanel';

const PROMPT = 'PS D:\\RAG\\新尝试>';

const HELP_TEXT = `可用命令：
  help              显示帮助
  clear             清空当前会话终端
  new               新建对话
  sessions          查看历史对话列表
  health            检查后端与大模型配置状态
  tables            列出数据库中的表与视图
  history           查看当前会话消息数
  <自然语言>         交给智能体执行，例如：
                    2023年桃浦河的水质是否变好？
                    2023年11月整网哪条河段氨氮最高？
                    对比桃浦河与彭越浦2022和2023年的氨氮均值

操作提示：↑/↓ 翻阅历史输入，Enter 提交，Ctrl+L 清屏。
左侧栏可切换、搜索、删除历史对话。`;

let uidCounter = 0;
const nextId = () => `m${++uidCounter}`;

export default function Terminal() {
  const [entries, setEntries] = useState([]);
  const [input, setInput] = useState('');
  const [health, setHealth] = useState(null);
  const [historyIndex, setHistoryIndex] = useState(-1);
  const [atBottom, setAtBottom] = useState(true);

  // ---- parallel sessions ----
  // Sessions run independently: each keeps its own entries, its own in-flight
  // request and its own abort controller. `running` mirrors the set of session
  // ids that currently have a request in flight.
  const [running, setRunning] = useState(() => new Set());
  const abortMap = useRef(new Map()); // sessionId -> AbortController
  const entriesMap = useRef(new Map()); // sessionId -> entries[]
  const streamBuffers = useRef(new Map()); // sessionId -> { agentId }

  // ---- session state ----
  const [sessions, setSessions] = useState([]);
  const [activeId, setActiveId] = useState(null);
  const [sidebarCollapsed, setSidebarCollapsed] = useState(false);

  const scrollRef = useRef(null);
  const autoScrollRef = useRef(true);
  const inputRef = useRef(null);
  const abortRef = useRef(null);
  const commandHistory = useRef([]);
  const conversation = useRef([]);
  const sessionsRef = useRef([]);
  const activeIdRef = useRef(null);
  const messagesMap = useRef(new Map()); // sessionId -> messages[] for LLM context

  // keep a live ref of the active session id for use inside async callbacks
  useEffect(() => {
    activeIdRef.current = activeId;
  }, [activeId]);

  // ------------------------------------------------------------------
  // sessions: load once
  // ------------------------------------------------------------------
  useEffect(() => {
    const loaded = loadSessions();
    if (loaded.length > 0) {
      sessionsRef.current = loaded;
      setSessions(loaded);
      setActiveId(loaded[0].id);
      setEntries(loaded[0].entries || []);
      conversation.current = loaded[0].messages ? [...loaded[0].messages] : [];
    } else {
      const fresh = createSession();
      sessionsRef.current = [fresh];
      setSessions([fresh]);
      setActiveId(fresh.id);
    }
  }, []);

  // ------------------------------------------------------------------
  // sessions: persist on change
  // ------------------------------------------------------------------
  const persist = useCallback((next) => {
    sessionsRef.current = next;
    setSessions(next);
    saveSessions(next);
  }, []);

  /**
   * Update one session's entries whether or not it is the visible one.
   *
   * This is what makes parallel sessions work: a background session keeps
   * receiving SSE events and writing entries while the user looks at another.
   */
  const updateSessionEntries = useCallback(
    (sessionId, updater) => {
      // keep the in-memory mirror current
      const prevEntries = entriesMap.current.get(sessionId) || [];
      const nextEntries = updater(prevEntries);
      entriesMap.current.set(sessionId, nextEntries);

      // visible session also drives React state
      if (sessionId === activeIdRef.current) {
        setEntries(nextEntries);
      }

      const next = sessionsRef.current.map((s) =>
        s.id === sessionId
          ? {
              ...s,
              entries: nextEntries,
              messages: messagesMap.current.get(sessionId) || s.messages || [],
              updatedAt: Date.now(),
            }
          : s,
      );
      persist(next);
    },
    [persist],
  );

  const getSessionEntries = useCallback((sessionId) => {
    return entriesMap.current.get(sessionId) || [];
  }, []);

  const setSessionEntries = useCallback(
    (sessionId, nextEntries) => {
      entriesMap.current.set(sessionId, nextEntries);
      if (sessionId === activeIdRef.current) setEntries(nextEntries);
      const next = sessionsRef.current.map((s) =>
        s.id === sessionId ? { ...s, entries: nextEntries, updatedAt: Date.now() } : s,
      );
      persist(next);
    },
    [persist],
  );

  /** Write the live entries/messages of the active session back into the list. */
  const syncActiveSession = useCallback(
    (updater) => {
      const current = sessionsRef.current;
      const next = current.map((s) => (s.id === activeId ? updater(s) : s));
      persist(next);
    },
    [activeId, persist],
  );

  // keep the visible session's entries in sync while the user is talking
  useEffect(() => {
    if (!activeId) return;
    const current = sessionsRef.current;
    if (!current.some((s) => s.id === activeId)) return;
    entriesMap.current.set(activeId, entries);
    const next = current.map((s) =>
      s.id === activeId
        ? { ...s, entries, messages: conversation.current, updatedAt: Date.now() }
        : s,
    );
    persist(next);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [entries, activeId]);

  const handleNewSession = useCallback(() => {
    const current = sessionsRef.current;
    // reuse an existing empty session instead of piling up blanks
    const empty = current.find((s) => (s.entries || []).length === 0);
    if (empty) {
      setActiveId(empty.id);
      setEntries(entriesMap.current.get(empty.id) || []);
      conversation.current = [];
      return;
    }
    const fresh = createSession();
    const next = [fresh, ...current];
    persist(next);
    setActiveId(fresh.id);
    setEntries([]);
    conversation.current = [];
    autoScrollRef.current = true;
    setAtBottom(true);
  }, [persist]);

  const handleSelectSession = useCallback(
    (id) => {
      if (id === activeId) return;
      const target = sessionsRef.current.find((s) => s.id === id);
      if (!target) return;
      setActiveId(id);
      // prefer the live mirror so an in-flight background session is current
      setEntries(entriesMap.current.get(id) || target.entries || []);
      conversation.current = target.messages ? [...target.messages] : [];
      autoScrollRef.current = true;
      setAtBottom(true);
    },
    [activeId],
  );

  const handleDeleteSession = useCallback(
    (id) => {
      const next = sessionsRef.current.filter((s) => s.id !== id);
      if (next.length === 0) {
        const fresh = createSession();
        persist([fresh]);
        setActiveId(fresh.id);
        setEntries([]);
        conversation.current = [];
        return;
      }
      persist(next);
      if (id === activeId) {
        const fallback = next[0];
        setActiveId(fallback.id);
        setEntries(fallback.entries || []);
        conversation.current = fallback.messages ? [...fallback.messages] : [];
      }
    },
    [activeId, persist],
  );

  const handleDeleteAllSessions = useCallback(() => {
    const fresh = createSession();
    persist([fresh]);
    setActiveId(fresh.id);
    setEntries([]);
    conversation.current = [];
    commandHistory.current = [];
  }, [persist]);

  useEffect(() => {
    getHealth()
      .then(setHealth)
      .catch((err) =>
        setHealth({ status: 'error', error: String(err.message || err) }),
      );
  }, []);

  // Auto-follow new output ONLY while the user is already at the bottom.
  // Scrolling up pauses following so the user can read during generation.
  useEffect(() => {
    if (!autoScrollRef.current) return;
    const node = scrollRef.current;
    if (node) node.scrollTop = node.scrollHeight;
  }, [entries]);

  const handleScroll = () => {
    const node = scrollRef.current;
    if (!node) return;
    const distanceToBottom = node.scrollHeight - node.scrollTop - node.clientHeight;
    const isAtBottom = distanceToBottom < 48;
    autoScrollRef.current = isAtBottom;
    setAtBottom(isAtBottom);
  };

  const scrollToBottom = () => {
    const node = scrollRef.current;
    if (!node) return;
    node.scrollTop = node.scrollHeight;
    autoScrollRef.current = true;
    setAtBottom(true);
  };

  useEffect(() => {
    inputRef.current?.focus();
  }, []);

  // ------------------------------------------------------------------
  // entry helpers (scoped to a session so background sessions keep working)
  // ------------------------------------------------------------------
  const pushEntryTo = (sessionId, entry) => {
    updateSessionEntries(sessionId, (prev) => [
      ...prev,
      { id: nextId(), ...entry },
    ]);
  };

  const appendToEntryIn = (sessionId, entryId, appender) => {
    updateSessionEntries(sessionId, (prev) =>
      prev.map((item) => (item.id === entryId ? appender(item) : item)),
    );
  };

  // active-session convenience wrappers used by built-in commands
  const pushEntry = (entry) => {
    if (!activeIdRef.current) return;
    pushEntryTo(activeIdRef.current, entry);
  };

  // ------------------------------------------------------------------
  // ask the agent
  // ------------------------------------------------------------------
  const runQuestion = async (question, sessionIdArg) => {
    const sessionId = sessionIdArg || activeIdRef.current;
    if (!sessionId) return;

    pushEntryTo(sessionId, { kind: 'user', text: question });

    // Name the conversation after its first real question.
    const current = sessionsRef.current.find((s) => s.id === sessionId);
    const noUserEntriesYet = !(current?.entries || []).some((e) => e.kind === 'user');
    if (noUserEntriesYet) {
      const next = sessionsRef.current.map((s) =>
        s.id === sessionId
          ? { ...s, title: titleFromQuestion(question), updatedAt: Date.now() }
          : s,
      );
      persist(next);
    }

    const agentId = nextId();
    updateSessionEntries(sessionId, (prev) => [
      ...prev,
      {
        id: agentId,
        kind: 'agent',
        planText: '',
        toolCalls: [],
        subagents: [],
        trace: [],
        shells: [],
        answer: '',
        charts: [],
        figures: [],
        streaming: true,
        error: '',
      },
    ]);

    setRunning((prev) => {
      const nextSet = new Set(prev);
      nextSet.add(sessionId);
      return nextSet;
    });

    const controller = new AbortController();
    abortMap.current.set(sessionId, controller);

    const sessionMessages = messagesMap.current.get(sessionId) || current?.messages || [];
    const history = sessionMessages.slice(-8);

    try {
      await askStream(
        question,
        history,
        (event) => {
          if (event.type === 'start') return;

          // ---- trace events (thinking / tools / delegations) ----
          const TRACE_TYPES = new Set([
            'thinking_start',
            'thinking_token',
            'thinking_end',
            'tool_start',
            'tool_end',
            'tool_error',
            'delegation_start',
            'delegation_end',
          ]);
          if (TRACE_TYPES.has(event.type)) {
            appendToEntryIn(sessionId, agentId, (item) => ({
              ...item,
              trace: [...(item.trace || []), event],
            }));
            return;
          }

          if (event.type === 'plan') {
            appendToEntryIn(sessionId, agentId, (item) => ({ ...item, planText: event.text }));
            return;
          }

          if (event.type === 'shell') {
            appendToEntryIn(sessionId, agentId, (item) => ({
              ...item,
              shells: [...item.shells, event],
            }));
            return;
          }

          if (event.type === 'figure') {
            // Unified figure channel: svg (river map) or chart (ECharts spec).
            const figure = event.figure || {
              kind: event.svg ? 'svg' : 'chart',
              svg: event.svg,
              summary: event.summary,
            };
            appendToEntryIn(sessionId, agentId, (item) => ({
              ...item,
              figures: [...item.figures, figure],
            }));
            return;
          }

          if (event.type === 'token') {
            appendToEntryIn(sessionId, agentId, (item) => ({
              ...item,
              answer: item.answer + event.text,
            }));
            return;
          }

          if (event.type === 'final') {
            appendToEntryIn(sessionId, agentId, (item) => ({
              ...item,
              answer: event.answer,
              charts: event.charts || [],
              figures: event.figures?.length ? event.figures : item.figures,
              streaming: false,
            }));
            // remember context per session so follow-ups work in every window
            const prior = messagesMap.current.get(sessionId) || [];
            messagesMap.current.set(sessionId, [
              ...prior,
              { role: 'user', content: question },
              { role: 'assistant', content: event.answer },
            ]);
            if (sessionId === activeIdRef.current) {
              conversation.current = [...messagesMap.current.get(sessionId)];
            }
            return;
          }

          if (event.type === 'error') {
            appendToEntryIn(sessionId, agentId, (item) => ({
              ...item,
              streaming: false,
              error: event.message || '未知错误',
            }));
          }
        },
        controller.signal,
      );
    } catch (err) {
      if (err.name !== 'AbortError') {
        appendToEntryIn(sessionId, agentId, (item) => ({
          ...item,
          streaming: false,
          error: String(err.message || err),
        }));
      } else {
        appendToEntryIn(sessionId, agentId, (item) => ({
          ...item,
          streaming: false,
          error: '已中断',
        }));
      }
    } finally {
      appendToEntryIn(sessionId, agentId, (item) => ({ ...item, streaming: false }));
      setRunning((prev) => {
        const nextSet = new Set(prev);
        nextSet.delete(sessionId);
        return nextSet;
      });
      abortMap.current.delete(sessionId);
    }
  };

  // ------------------------------------------------------------------
  // built-in commands
  // ------------------------------------------------------------------
  const runBuiltin = async (raw) => {
    const [cmd, ...rest] = raw.trim().split(/\s+/);
    const arg = rest.join(' ');

    switch (cmd.toLowerCase()) {
      case 'help':
        pushEntry({ kind: 'system', text: HELP_TEXT });
        return;

      case 'clear':
      case 'cls':
        setEntries([]);
        return;

      case 'health': {
        pushEntry({ kind: 'system', text: '正在检查后端…' });
        try {
          const snap = await getHealth();
          const lines = [
            `状态      : ${snap.status}`,
            `模型      : ${snap.model}`,
            `API Base  : ${snap.base_url}`,
            `API Key   : ${snap.api_key_configured ? '已配置 ✓' : '未配置 ✗ （请在 backend/.env 中填写 DEEPSEEK_API_KEY）'}`,
            `数据库    : ${snap.database}`,
            `工作目录  : ${snap.workspace_root}`,
            `Shell模式 : ${snap.shell_mode}`,
          ];
          pushEntry({ kind: 'system', text: lines.join('\n') });
        } catch (err) {
          pushEntry({ kind: 'system', text: `检查失败: ${err.message || err}` });
        }
        return;
      }

      case 'tables': {
        try {
          const data = await getTables();
          if (data.error) {
            pushEntry({ kind: 'system', text: data.error });
            return;
          }
          const rows = [];
          rows.push(`数据库: ${data.database}`);
          rows.push('');
          rows.push('视图 (推荐使用):');
          for (const name of data.views || []) {
            rows.push(`  ${name.padEnd(20)} ${formatCount(data.row_counts?.[name])} 行`);
          }
          rows.push('');
          rows.push('表:');
          for (const name of data.tables || []) {
            rows.push(`  ${name.padEnd(20)} ${formatCount(data.row_counts?.[name])} 行`);
          }
          pushEntry({ kind: 'system', text: rows.join('\n') });
        } catch (err) {
          pushEntry({ kind: 'system', text: `读取失败: ${err.message || err}` });
        }
        return;
      }

      case 'history':
        pushEntry({
          kind: 'system',
          text: `当前会话已有 ${conversation.current.filter((m) => m.role === 'user').length} 轮问答。`,
        });
        return;

      case 'new':
        handleNewSession();
        pushEntry({ kind: 'system', text: '已新建对话。' });
        return;

      case 'sessions': {
        const list = sessionsRef.current;
        if (list.length === 0) {
          pushEntry({ kind: 'system', text: '还没有历史对话。' });
          return;
        }
        const rows = [`共 ${list.length} 个对话：`, ''];
        list.forEach((s, index) => {
          const turns = (s.entries || []).filter((e) => e.kind === 'user').length;
          const mark = s.id === activeId ? '▶' : ' ';
          rows.push(`${mark} ${String(index + 1).padStart(2)}. ${s.title}${turns ? `  (${turns} 轮)` : ''}`);
        });
        rows.push('', '点击左侧栏切换，或输入 new 新建。');
        pushEntry({ kind: 'system', text: rows.join('\n') });
        return;
      }

      default:
        pushEntry({ kind: 'system', text: `未知命令: ${cmd}，输入 help 查看可用命令。` });
    }
  };

  const BUILTINS = new Set([
    'help',
    'clear',
    'cls',
    'health',
    'tables',
    'history',
    'new',
    'sessions',
  ]);

  // ------------------------------------------------------------------
  // submit
  // ------------------------------------------------------------------
  const handleSubmit = async (event) => {
    event?.preventDefault?.();
    const raw = input.trim();
    if (!raw) return;

    setInput('');
    setHistoryIndex(-1);
    commandHistory.current.push(raw);

    // Submitting always jumps back to the newest output.
    autoScrollRef.current = true;
    setAtBottom(true);

    const first = raw.split(/\s+/)[0].toLowerCase();
    if (BUILTINS.has(first)) {
      await runBuiltin(raw);
      return;
    }
    await runQuestion(raw);
  };

  const handleKeyDown = (event) => {
    if (event.key === 'Enter' && !event.shiftKey) {
      handleSubmit(event);
      return;
    }
    if (event.key === 'l' && event.ctrlKey) {
      event.preventDefault();
      setEntries([]);
      return;
    }
    if (event.key === 'ArrowUp') {
      const list = commandHistory.current;
      if (list.length === 0) return;
      event.preventDefault();
      const next =
        historyIndex === -1 ? list.length - 1 : Math.max(0, historyIndex - 1);
      setHistoryIndex(next);
      setInput(list[next]);
      return;
    }
    if (event.key === 'ArrowDown') {
      const list = commandHistory.current;
      if (historyIndex === -1) return;
      event.preventDefault();
      const next = historyIndex + 1;
      if (next >= list.length) {
        setHistoryIndex(-1);
        setInput('');
      } else {
        setHistoryIndex(next);
        setInput(list[next]);
      }
    }
  };

  const stopRun = () => {
    const id = activeIdRef.current;
    if (!id) return;
    abortMap.current.get(id)?.abort();
  };

  const clearAll = () => {
    const id = activeIdRef.current;
    if (!id) return;
    abortMap.current.get(id)?.abort();
    messagesMap.current.set(id, []);
    conversation.current = [];
    setSessionEntries(id, []);
  };

  const keyConfigured = health?.api_key_configured !== false;

  // Whether the session currently on screen has a request in flight. Other
  // sessions may run concurrently without blocking this one.
  const activeRunning = activeId ? running.has(activeId) : false;

  // ---- right panel (subagent trace) ----
  const [panelWidth, setPanelWidth] = useState(() => loadPanelWidth());
  const [panelOpen, setPanelOpen] = useState(true);
  const panelWidthRef = useRef(panelWidth);
  panelWidthRef.current = panelWidth;

  const startResize = useCallback((event) => {
    event.preventDefault();
    const startX = event.clientX;
    const startWidth = panelWidthRef.current;

    const onMove = (moveEvent) => {
      // dragging left grows the panel
      const delta = startX - moveEvent.clientX;
      const next = Math.min(MAX_WIDTH, Math.max(MIN_WIDTH, startWidth + delta));
      setPanelWidth(next);
    };
    const onUp = () => {
      window.removeEventListener('mousemove', onMove);
      window.removeEventListener('mouseup', onUp);
      document.body.style.cursor = '';
      document.body.style.userSelect = '';
      savePanelWidth(panelWidthRef.current);
    };

    document.body.style.cursor = 'col-resize';
    document.body.style.userSelect = 'none';
    window.addEventListener('mousemove', onMove);
    window.addEventListener('mouseup', onUp);
  }, []);

  const resetPanelWidth = useCallback(() => {
    setPanelWidth(DEFAULT_WIDTH);
    savePanelWidth(DEFAULT_WIDTH);
  }, []);

  // worker trace of the most recent answer
  const latestWorkerTrace = useMemo(() => {
    for (let i = entries.length - 1; i >= 0; i -= 1) {
      if (entries[i].kind === 'agent' && entries[i].trace?.length) {
        return entries[i].trace;
      }
    }
    return [];
  }, [entries]);

  return (
    <div className="flex h-full w-full bg-[#0b0e14]">
      <SessionSidebar
        sessions={sessions}
        activeId={activeId}
        collapsed={sidebarCollapsed}
        onToggleCollapse={() => setSidebarCollapsed((v) => !v)}
        onNew={handleNewSession}
        onSelect={handleSelectSession}
        onDelete={handleDeleteSession}
        onDeleteAll={handleDeleteAllSessions}
        busy={false}
        runningIds={running}
      />

      <div className="flex min-w-0 flex-1 flex-col">
      {/* title bar */}
      <div className="flex items-center justify-between border-b border-slate-200 bg-[#0f131a] px-4 py-2">
        <div className="flex items-center gap-2 text-[12px] text-slate-500">
          <span className="inline-block h-2 w-2 rounded-full bg-emerald-500/80" />
          河网水质 · 智能终端
          <span className="text-slate-500">|</span>
          <span className="text-slate-500">{health?.model || 'deepseek'}</span>
          {health?.shell_mode && (
            <>
              <span className="text-slate-500">|</span>
              <span className="text-slate-500">shell: {health.shell_mode}</span>
            </>
          )}
        </div>
        <div className="flex items-center gap-2">
          {activeRunning && (
            <button
              type="button"
              onClick={stopRun}
              className="flex items-center gap-1 rounded border border-rose-200 px-2 py-1 text-[11px] text-rose-600 hover:bg-rose-100"
            >
              <Square size={10} /> 停止
            </button>
          )}
          <button
            type="button"
            onClick={clearAll}
            className="flex items-center gap-1 rounded border border-slate-200 px-2 py-1 text-[11px] text-slate-500 hover:bg-slate-100"
          >
            <Trash2 size={11} /> 清空
          </button>
        </div>
      </div>

      {!keyConfigured && (
        <div className="border-b border-amber-800/50 bg-amber-50 px-4 py-2 text-[12px] text-amber-700">
          ⚠ 未检测到 DEEPSEEK_API_KEY。请复制 <code>backend/.env.example</code> 为{' '}
          <code>backend/.env</code> 并填写密钥后重启后端。
        </div>
      )}

      {/* scroll area */}
      <div className="relative flex-1 overflow-hidden">
        <div
          ref={scrollRef}
          onScroll={handleScroll}
          className="h-full overflow-y-auto px-4 py-4"
        >
          <Welcome health={health} />

          {entries.map((entry) => (
            <EntryView key={entry.id} entry={entry} />
          ))}

          {activeRunning && (
            <div className="mt-2 flex items-center gap-2 text-[12px] text-slate-500">
              <Loader2 size={12} className="animate-spin" />
              智能体运行中…
            </div>
          )}
        </div>

        {!atBottom && (
          <button
            type="button"
            onClick={scrollToBottom}
            className="absolute bottom-3 right-5 flex items-center gap-1 rounded-full border border-slate-300 bg-slate-100 px-3 py-1.5 text-[11px] text-slate-700 shadow-lg backdrop-blur hover:bg-slate-200"
          >
            <ArrowDown size={12} /> 回到底部
            {activeRunning && <span className="ml-1 h-1.5 w-1.5 rounded-full bg-emerald-500" />}
          </button>
        )}
      </div>

      {/* input */}
      <form
        onSubmit={handleSubmit}
        className="flex items-start gap-2 border-t border-slate-200 bg-[#0f131a] px-4 py-3"
      >
        <span className="select-none whitespace-nowrap pt-[2px] text-[12.5px] text-emerald-600">
          {PROMPT}
        </span>
        <input
          ref={inputRef}
          value={input}
          onChange={(e) => setInput(e.target.value)}
          onKeyDown={handleKeyDown}
          spellCheck={false}
          autoComplete="off"
          placeholder={activeRunning ? '本窗口运行中… 可继续输入或切到其他会话并行提问' : '输入自然语言问题，或 help 查看命令…'}
          className="min-w-0 flex-1 bg-transparent text-[13px] text-slate-800 caret-emerald-400 outline-none placeholder:text-slate-500"
        />
        <button
          type="submit"
          disabled={!input.trim()}
          className="flex shrink-0 items-center gap-1 rounded border border-slate-200 px-2 py-1 text-[11px] text-slate-500 hover:bg-slate-100 disabled:opacity-40"
        >
          <CornerDownLeft size={11} /> 执行
        </button>
      </form>
      </div>

      {/* right panel: subagent trace */}
      {panelOpen ? (
        <>
          <div
            role="separator"
            aria-orientation="vertical"
            title="拖动调整宽度，双击复位"
            onMouseDown={startResize}
            onDoubleClick={resetPanelWidth}
            className="group relative w-1 shrink-0 cursor-col-resize bg-slate-100 transition-colors hover:bg-indigo-600"
          >
            <div className="absolute left-1/2 top-1/2 h-8 w-[2px] -translate-x-1/2 -translate-y-1/2 rounded bg-slate-300 group-hover:bg-indigo-500" />
          </div>
          <div
            className="min-h-0 shrink-0 overflow-hidden border-l border-slate-200"
            style={{ width: `${panelWidth}px` }}
          >
            <WorkerPanel
              trace={latestWorkerTrace}
              onClose={() => setPanelOpen(false)}
            />
          </div>
        </>
      ) : (
        <CollapsedHandle onOpen={() => setPanelOpen(true)} />
      )}
    </div>
  );
}

// ----------------------------------------------------------------------
function countTrace(trace = []) {
  let think = 0;
  let tools = 0;
  let delegations = 0;
  for (const evt of trace) {
    if (evt.type === 'thinking_end') think += 1;
    else if (evt.type === 'tool_start') tools += 1;
    else if (evt.type === 'delegation_start') delegations += 1;
  }
  const bits = [];
  if (think) bits.push(`${think} 次思考`);
  if (tools) bits.push(`${tools} 次工具调用`);
  if (delegations) bits.push(`${delegations} 次派发`);
  return bits.join(' · ');
}

function formatCount(value) {
  if (value == null) return '?';
  return value.toLocaleString('en-US');
}

function Welcome({ health }) {
  return (
    <div className="mb-4 select-text text-[12px] leading-relaxed text-slate-500">
      <div className="text-slate-500">
        River Network Terminal — LangChain DeepAgents + DeepSeek
      </div>
      <div className="mt-1">
        数据: <span className="text-slate-500">{health?.database || 'river_clean.db'}</span>
        {' · '}工作区: <span className="text-slate-500">{health?.workspace_root || '—'}</span>
      </div>
      <div className="mt-2 text-slate-500">
        直接用自然语言提问，或输入 <span className="text-slate-500">help</span> 查看命令。
        智能体会自行编写并执行查询代码。
      </div>
      <div className="mt-3 border-t border-slate-200" />
    </div>
  );
}

function EntryView({ entry }) {
  if (entry.kind === 'user') {
    return (
      <div className="mb-3 flex items-start gap-2">
        <span className="select-none whitespace-nowrap text-[12.5px] text-emerald-600">
          {PROMPT}
        </span>
        <span className="min-w-0 break-words text-[13px] text-slate-800">{entry.text}</span>
      </div>
    );
  }

  if (entry.kind === 'system') {
    return (
      <pre className="mb-3 whitespace-pre-wrap break-words text-[12px] leading-relaxed text-slate-500">
        {entry.text}
      </pre>
    );
  }

  return (
    <div className="mb-5 space-y-2 border-l-2 border-slate-200 pl-3">
      <PlanBlock planText={entry.planText} toolCalls={entry.toolCalls} />

      {/* full execution timeline: thinking, tools, delegations, subagent steps */}
      {entry.trace?.length > 0 && (
        <div className="rounded border border-slate-200 bg-[#0b0e14]/60 p-2">
          <div className="mb-1.5 flex items-center justify-between px-0.5">
            <span className="text-[10.5px] uppercase tracking-wide text-slate-500">
              执行过程
            </span>
            <span className="text-[10px] text-slate-300">
              {countTrace(entry.trace)}
            </span>
          </div>
          <Timeline events={entry.trace} />
        </div>
      )}

      {entry.shells.map((item, index) => (
        <ShellBlock key={index} item={item} />
      ))}

      {entry.error && (
        <div className="rounded border border-rose-200 bg-rose-50 px-3 py-2 text-[12px] text-rose-600">
          {entry.error}
        </div>
      )}

      {entry.answer && (
        <div className="fade-in text-[13px] leading-relaxed text-slate-800">
          <div className="markdown">
            <ReactMarkdown remarkPlugins={[remarkGfm]}>{entry.answer}</ReactMarkdown>
          </div>
        </div>
      )}

      {entry.figures?.map((figure, index) =>
        figure?.kind === 'chart' ? (
          <ChartCard key={`fig-${index}`} spec={figure} />
        ) : (
          <FigureCard key={`fig-${index}`} figure={figure} />
        ),
      )}

      {/* legacy: charts extracted from ```chart fences in the answer text */}
      {entry.charts?.map((spec, index) => (
        <ChartCard key={`chart-${index}`} spec={spec} />
      ))}

      {entry.streaming && !entry.answer && !entry.error && (
        <div className="flex items-center gap-2 text-[12px] text-slate-500">
          <Loader2 size={11} className="animate-spin" /> 正在构建回答…
        </div>
      )}
    </div>
  );
}
