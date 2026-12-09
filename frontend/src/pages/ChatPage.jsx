import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import {
  Search, Send, Loader2, FileText, AlertCircle, Cpu, ChevronDown,
  ChevronRight, SlidersHorizontal, X, Filter, PanelRight, History, Zap, Wrench,
  ArrowDown, Check,
} from 'lucide-react'
import { askStream, archivedRunIds, buildRetrievalParams, getLocalModels, imageUrl } from '../api.js'
import MarkdownWithCitations from '../components/MarkdownWithCitations.jsx'
import ReferencePanel from '../components/ReferencePanel.jsx'
import SessionSidebar from '../components/SessionSidebar.jsx'
import ProcessTimeline from '../components/ProcessTimeline.jsx'
import ChartCard from '../components/ChartCard.jsx'
import FigureCard from '../components/FigureCard.jsx'
import ArtifactOverlay from '../components/ArtifactOverlay.jsx'
import {
  loadStore, saveStore, newSession, deriveTitle,
} from '../utils/storage.js'
import { mergeProgressEvent } from '../utils/progressEvents.js'

const SAMPLES = [
  '河段日均氨氮浓度如何定义？2023年1月1日全网日均是多少？',
  '2023年全网氨氮日均值最高的是哪一天？数值多少？',
  '2023年氨氮年均浓度最高的河段是哪一条？',
  '桃浦河2023年的氨氮均值与极值分别是多少？',
  '苏州河1986—2020年氨氮浓度是如何变化的？',
  '杨浦区黄浦江流域的主要污染物是什么？',
  'GB3838—2002 中氨氮五类标准的限值分别是多少？',
  '河段日均与全网日均的统计口径有何不同？',
  '综合污染指数0.8属于哪一水质等级？',
  '当前知识库中有多少篇文档和向量片段？',
]

function ReferenceCard({ ref: r, onOpenImage }) {
  const [open, setOpen] = useState(false)
  return (
    <div className="rounded-lg border border-slate-200/80 bg-white p-3 text-sm">
      <button onClick={() => setOpen((v) => !v)} className="flex w-full items-start gap-2 text-left">
        <span className="mt-0.5 shrink-0 rounded bg-teal-100 px-1.5 py-0.5 font-mono text-xs text-teal-700">
          [{r.index}]
        </span>
        <span className="min-w-0 flex-1">
          <div className="flex items-center gap-1.5">
            <FileText className="h-3.5 w-3.5 shrink-0 text-slate-500" />
            <span className="truncate font-medium text-slate-800">{r.doc_title}</span>
            {r.images?.length > 0 && (
              <span className="shrink-0 rounded bg-emerald-50 px-1 py-0.5 text-[10px] text-emerald-600">
                {r.images.length} 图
              </span>
            )}
          </div>
          {r.heading_path && (
            <div className="mt-0.5 truncate text-xs text-slate-500">{r.heading_path}</div>
          )}
        </span>
        <span className="shrink-0 font-mono text-xs text-slate-500">{r.score?.toFixed(3)}</span>
        {open ? (
          <ChevronDown className="h-4 w-4 shrink-0 text-slate-500" />
        ) : (
          <ChevronRight className="h-4 w-4 shrink-0 text-slate-500" />
        )}
      </button>

      {open && (
        <div className="mt-2 space-y-2 border-t border-slate-200 pt-2">
          <p className="whitespace-pre-wrap text-xs leading-relaxed text-slate-500">{r.snippet}</p>
          {r.images?.length > 0 && (
            <div className="flex flex-wrap gap-2">
              {r.images.map((img) => (
                <button
                  key={img}
                  onClick={() => onOpenImage(imageUrl(img))}
                  className="group overflow-hidden rounded border border-slate-200"
                  title="点击查看原图"
                >
                  <img
                    src={imageUrl(img)}
                    alt=""
                    loading="lazy"
                    className="h-20 w-auto object-cover opacity-80 transition group-hover:opacity-100"
                  />
                </button>
              ))}
            </div>
          )}
          <div className="flex gap-3 font-mono text-[10px] text-slate-500">
            <span>{r.chunk_id}</span>
            <span>vector={r.vector_score?.toFixed(3)}</span>
            {r.bm25_score > 0 && <span>bm25={r.bm25_score?.toFixed(2)}</span>}
            {r.rrf_score > 0 && <span>rrf={r.rrf_score?.toFixed(4)}</span>}
          </div>
        </div>
      )}
    </div>
  )
}

function RetrievedDocuments({ references, onOpenImage }) {
  const [open, setOpen] = useState(false)
  if (!references?.length) return null
  return (
    <div className="overflow-hidden rounded-lg border border-slate-200 bg-slate-50">
      <button
        type="button"
        onClick={() => setOpen((value) => !value)}
        className="flex w-full items-center gap-2 px-3 py-2 text-left"
      >
        {open ? <ChevronDown className="h-3.5 w-3.5 text-slate-500" /> : <ChevronRight className="h-3.5 w-3.5 text-slate-500" />}
        <Search className="h-3.5 w-3.5 text-teal-600" />
        <span className="text-xs text-slate-700">检索文档</span>
        <span className="ml-auto rounded bg-slate-100 px-1.5 py-0.5 font-mono text-[10px] text-slate-500">
          {references.length} 条
        </span>
      </button>
      {open && (
        <div className="space-y-1.5 border-t border-slate-200 p-2">
          {references.map((reference) => (
            <ReferenceCard key={reference.chunk_id} ref={reference} onOpenImage={onOpenImage} />
          ))}
        </div>
      )}
    </div>
  )
}

function AnalysisArtifacts({ artifacts = [] }) {
  if (!artifacts.length) return null
  return (
    <div className="grid grid-cols-1 gap-3 xl:grid-cols-2">
      {artifacts.map((artifact) => (
        artifact.kind === 'chart'
          ? <ChartCard key={artifact.id} spec={artifact.figure || artifact} />
          : <FigureCard key={artifact.id} figure={artifact} />
      ))}
    </div>
  )
}

function SufficiencyBadge({ suff }) {
  if (!suff || !suff.verdict || suff.verdict === 'unknown') return null
  const map = {
    sufficient: ['bg-emerald-50 text-emerald-700 ring-emerald-400/30', '证据充分'],
    partial: ['bg-amber-500/15 text-amber-700 ring-amber-400/30', '证据部分可用'],
    insufficient: ['bg-red-500/15 text-red-700 ring-red-400/30', '证据不足'],
  }
  const [cls, label] = map[suff.verdict] || map.partial
  return (
    <span
      className={`flex items-center gap-1 rounded px-1.5 py-0.5 text-[10px] ring-1 ring-inset ${cls}`}
      title={`${suff.reason || ''}${suff.method ? '（' + suff.method + '）' : ''}`}
    >
      {label}
      {suff.score != null && <span className="font-mono opacity-70">{suff.score}</span>}
    </span>
  )
}

function Message({ msg, onOpenImage, onCite, activeCite }) {  if (msg.role === 'user') {
    return (
      <div className="flex justify-end">
        <div className="max-w-[80%] rounded-2xl rounded-br-sm bg-teal-600/90 px-4 py-2.5 text-sm text-white">
          {msg.content}
        </div>
      </div>
    )
  }
  return (
    <div className="flex gap-3">
      <div className="mt-1 flex h-7 w-7 shrink-0 items-center justify-center rounded-lg bg-gradient-to-br from-teal-500 to-emerald-600">
        <Cpu className="h-4 w-4 text-white" />
      </div>
      <div className="min-w-0 flex-1 space-y-2">
        <ProcessTimeline steps={msg.steps || []} streaming={msg.streaming} />

        {msg.model && (
          <div className="flex items-center gap-1.5 text-[10px] text-slate-400">
            <Cpu className="h-3 w-3" />
            <span className="truncate">{msg.model}</span>
          </div>
        )}

        {(msg.usedSearch != null || msg.usedRiver || msg.usedTerminal || msg.sufficiency) && (
          <div className="flex flex-wrap items-center gap-2 text-[11px]">
            {msg.usedSearch === false && !msg.usedRiver && (
              <span className="flex items-center gap-1 rounded bg-slate-100 px-1.5 py-0.5 text-slate-500">
                <Zap className="h-2.5 w-2.5" />
                未调用检索工具
              </span>
            )}
            {msg.usedSearch === true && (
              <span className="flex items-center gap-1 rounded bg-teal-50 px-1.5 py-0.5 text-teal-600">
                <Search className="h-2.5 w-2.5" />
                已调用检索工具
                {msg.toolCalls?.length > 1 && ` ×${msg.toolCalls.length}`}
              </span>
            )}
            {msg.usedTerminal === true && (
              <span className="flex items-center gap-1 rounded bg-emerald-50 px-1.5 py-0.5 text-emerald-600">
                <Wrench className="h-2.5 w-2.5" />
                已调用受限终端
              </span>
            )}
            {msg.usedRiver === true && (
              <span className="flex items-center gap-1 rounded bg-cyan-500/10 px-1.5 py-0.5 text-cyan-600">
                <Search className="h-2.5 w-2.5" />
                已调用河网数据工具
              </span>
            )}
            <SufficiencyBadge suff={msg.sufficiency} />
          </div>
        )}

        {msg.debug && (
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1 font-mono text-[10px] text-slate-500">
            <span className="rounded bg-slate-100 px-1.5 py-0.5">top_k={msg.debug.top_k}</span>
            <span className="rounded bg-slate-100 px-1.5 py-0.5">
              召回 {msg.debug.recalled} → 保留 {msg.debug.kept}
            </span>
            {msg.debug.score_threshold > 0 && (
              <span className="rounded bg-slate-100 px-1.5 py-0.5">
                阈值 {msg.debug.score_threshold}
              </span>
            )}
            {msg.debug.doc_filter && (
              <span className="rounded bg-amber-50 px-1.5 py-0.5 text-amber-600">
                限定文档: {msg.debug.doc_filter}
              </span>
            )}
          </div>
        )}

        <RetrievedDocuments references={msg.references} onOpenImage={onOpenImage} />
        <AnalysisArtifacts artifacts={msg.artifacts || []} />

        {msg.citationValidation && !msg.citationValidation.valid && (
          <div className="flex items-start gap-2 rounded-lg border border-amber-200 bg-amber-50 p-2 text-xs text-amber-700">
            <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
            <span>
              {msg.citationValidation.missing
                ? '回答未生成有效引用，请结合检索文档核对。'
                : '回答中的越界引用已自动移除。'}
            </span>
          </div>
        )}

        {msg.error && (
          <div className="flex items-start gap-2 rounded-lg border border-red-200 bg-red-50 p-3 text-sm text-red-700">
            <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
            <span>{msg.error}</span>
          </div>
        )}

        {msg.content && (
          <div className={`md-body text-sm text-slate-800 ${msg.streaming ? 'caret' : ''}`}>
            <MarkdownWithCitations
              content={msg.content}
              references={msg.references || []}
              onCite={(n) => onCite?.(n, msg)}
            />
          </div>
        )}

        {msg.streaming && !msg.content && !msg.error && (
          <div className="flex items-center gap-2 text-sm text-slate-500">
            <Loader2 className="h-4 w-4 animate-spin" />
            正在检索与生成…
          </div>
        )}
      </div>
    </div>
  )
}

function ModelPicker({ model, defaultModel, localModels, onChange, disabled }) {
  const [open, setOpen] = useState(false)
  const ref = useRef(null)

  useEffect(() => {
    if (!open) return undefined
    const onDown = (e) => {
      if (ref.current && !ref.current.contains(e.target)) setOpen(false)
    }
    document.addEventListener('mousedown', onDown)
    return () => document.removeEventListener('mousedown', onDown)
  }, [open])

  const options = [
    { value: defaultModel, label: defaultModel, kind: '云端' },
    ...localModels
      .filter((name) => name !== defaultModel)
      .map((name) => ({ value: name, label: name, kind: '本地' })),
  ]
  const current = options.find((o) => o.value === model) || options[0]
  const isLocal = current?.kind === '本地'

  return (
    <div ref={ref} className="relative">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        disabled={disabled}
        className="flex items-center gap-1.5 rounded-lg px-2 py-1 text-[11px] text-slate-500 transition hover:bg-slate-100 hover:text-slate-900 disabled:opacity-50"
        title="选择回答模型"
      >
        <Cpu className="h-3.5 w-3.5" />
        <span
          className={`rounded px-1 py-0.5 text-[10px] ring-1 ring-inset ${
            isLocal
              ? 'bg-emerald-50 text-emerald-700 ring-emerald-300/50'
              : 'bg-teal-50 text-teal-700 ring-teal-300/50'
          }`}
        >
          {current?.kind || '云端'}
        </span>
        <span className="max-w-[160px] truncate font-medium text-slate-700">{current?.label}</span>
        <ChevronDown className={`h-3 w-3 transition ${open ? 'rotate-180' : ''}`} />
      </button>

      {open && (
        <div className="absolute bottom-full left-0 z-20 mb-1.5 max-h-72 w-64 overflow-y-auto rounded-lg border border-slate-200 bg-white p-1 shadow-lg">
          <div className="px-2 py-1 text-[10px] font-medium uppercase tracking-wide text-slate-400">
            云端模型
          </div>
          {options.filter((o) => o.kind === '云端').map((o) => (
            <ModelOption key={o.value} option={o} active={o.value === model}
              onPick={() => { onChange(o.value); setOpen(false) }} />
          ))}
          <div className="mt-1 px-2 py-1 text-[10px] font-medium uppercase tracking-wide text-slate-400">
            本地模型 {localModels.length === 0 && <span className="normal-case text-slate-400">（未检测到）</span>}
          </div>
          {options.filter((o) => o.kind === '本地').map((o) => (
            <ModelOption key={o.value} option={o} active={o.value === model}
              onPick={() => { onChange(o.value); setOpen(false) }} />
          ))}
        </div>
      )}
    </div>
  )
}

function ModelOption({ option, active, onPick }) {
  return (
    <button
      type="button"
      onClick={onPick}
      className={`flex w-full items-center gap-2 rounded px-2 py-1.5 text-left text-xs transition ${
        active ? 'bg-teal-50 text-teal-700' : 'text-slate-700 hover:bg-slate-100'
      }`}
    >
      <span className="min-w-0 flex-1 truncate">{option.label}</span>
      {active && <Check className="h-3.5 w-3.5 shrink-0" />}
    </button>
  )
}

export default function ChatPage({ params, setParams, status, onOpenImage = () => {}, initialQuestion = '', onInitialQuestionConsumed }) {
  // ---- 会话状态（localStorage 持久化） ----
  const [store, setStore] = useState(() => {
    const s = loadStore()
    if (s.sessions.length === 0) {
      const ns = newSession()
      return { sessions: [ns], activeId: ns.id }
    }
    return s
  })
  const activeSession = useMemo(
    () => store.sessions.find((s) => s.id === store.activeId) || store.sessions[0],
    [store],
  )
  const messages = activeSession?.messages ?? []

  const setMessages = (updater) => {
    setStore((prev) => {
      const sessions = prev.sessions.map((s) => {
        if (s.id !== prev.activeId) return s
        const next = typeof updater === 'function' ? updater(s.messages || []) : updater
        return {
          ...s,
          messages: next,
          title: s.title === '新对话' ? deriveTitle(next) : s.title,
          updatedAt: Date.now(),
        }
      })
      const next = { ...prev, sessions }
      saveStore(next)
      return next
    })
  }

  const newChat = () => {
    const ns = newSession()
    setStore((prev) => {
      const next = { sessions: [ns, ...prev.sessions], activeId: ns.id }
      saveStore(next)
      return next
    })
    setPanel({ messageId: null, index: null })
  }

  const selectSession = (id) => {
    setStore((prev) => {
      const next = { ...prev, activeId: id }
      saveStore(next)
      return next
    })
    setPanel({ messageId: null, index: null })
  }

  const deleteSession = (id) => {
    setStore((prev) => {
      let sessions = prev.sessions.filter((s) => s.id !== id)
      if (sessions.length === 0) sessions = [newSession()]
      const activeId = prev.activeId === id ? sessions[0].id : prev.activeId
      const next = { sessions, activeId }
      saveStore(next)
      return next
    })
  }

  const renameSession = (id, title) => {
    setStore((prev) => {
      const next = {
        ...prev,
        sessions: prev.sessions.map((s) => (s.id === id ? { ...s, title } : s)),
      }
      saveStore(next)
      return next
    })
  }

  const [input, setInput] = useState('')
  const [busy, setBusy] = useState(false)
  const [showParams, setShowParams] = useState(false)

  // ---- 回答模型：云端固定为默认模型，另有本机 Ollama 上可用的对话模型 ----
  const defaultModel = status?.config?.llm_model || 'deepseek-chat'
  const [model, setModel] = useState(defaultModel)
  // 只把已安装的本地模型放进下拉；未安装的登记项调用时会失败，不展示
  const [localModels, setLocalModels] = useState([])
  useEffect(() => {
    let alive = true
    getLocalModels()
      .then((res) => {
        if (alive) setLocalModels((res?.models || []).map((m) => m.name).filter(Boolean))
      })
      .catch(() => {
        /* Ollama 不可用时只保留云端模型，不阻断对话 */
      })
    return () => {
      alive = false
    }
  }, [])
  const [showHistory, setShowHistory] = useState(true)
  // 引用侧栏：activeIndex 为 null 表示关闭
  const [panel, setPanel] = useState({ messageId: null, index: null })
  // 引用面板里点「放大查看」时全屏展示的那张图
  const [fullArtifact, setFullArtifact] = useState(null)
  const abortRef = useRef(null)
  const scrollRef = useRef(null)
  // 用户是否"停在底部"。只有贴近底部时才自动跟随新内容；
  // 一旦用户往上翻，就停止跟随，等他自己滚回底部再恢复。
  // 用 ref 存值是为了让 effect 读到最新状态而不用把它放进依赖数组。
  const stickToBottomRef = useRef(true)
  const [showJumpLatest, setShowJumpLatest] = useState(false)

  // ---- 归档过滤：已归档的会话不进左侧栏（除非撤销归档） ----
  // 每个 assistant 消息在落库后会收到 run_saved 事件，带上 run_id；
  // 这里只拿这些 id 去问后端"哪些已归档"，避免把上千条记录拉下来。
  const [archivedRuns, setArchivedRuns] = useState(() => new Set())
  const sessionRunIds = useMemo(() => {
    const ids = []
    for (const s of store.sessions) {
      for (const m of s.messages || []) {
        if (m.runId) ids.push(m.runId)
      }
    }
    return Array.from(new Set(ids))
  }, [store.sessions])
  const sessionRunKey = sessionRunIds.join(',')

  useEffect(() => {
    if (!sessionRunKey) {
      setArchivedRuns(new Set())
      return
    }
    let alive = true
    archivedRunIds(sessionRunKey.split(','))
      .then((res) => {
        if (alive) setArchivedRuns(new Set(res?.archived || []))
      })
      .catch(() => {
        /* 后端不可用时不做过滤，宁可多显示也不误藏 */
      })
    return () => {
      alive = false
    }
  }, [sessionRunKey])

  // 一个会话只要有任意一条回答被归档，就认为它已归档
  const isSessionArchived = useCallback(
    (session) =>
      (session.messages || []).some((m) => m.runId && archivedRuns.has(m.runId)),
    [archivedRuns],
  )

  const visibleSessions = useMemo(
    () => store.sessions.filter((s) => !isSessionArchived(s)),
    [store.sessions, isSessionArchived],
  )

  // 距底部小于这个像素数视为"在底部"（容忍亚像素与 smooth 动画中间态）
  const BOTTOM_THRESHOLD = 80

  const updateStickiness = useCallback(() => {
    const node = scrollRef.current
    if (!node) return
    const distance = node.scrollHeight - node.scrollTop - node.clientHeight
    const atBottom = distance <= BOTTOM_THRESHOLD
    stickToBottomRef.current = atBottom
    setShowJumpLatest(!atBottom)
  }, [])

  const scrollToBottom = useCallback((behavior = 'smooth') => {
    const node = scrollRef.current
    if (!node) return
    node.scrollTo({ top: node.scrollHeight, behavior })
    stickToBottomRef.current = true
    setShowJumpLatest(false)
  }, [])

  useEffect(() => {
    if (initialQuestion) {
      setInput(initialQuestion)
      onInitialQuestionConsumed?.()
    }
  }, [initialQuestion, onInitialQuestionConsumed])

  // 侧栏对应的那条回答
  const panelMsg = panel.messageId
    ? messages.find((m) => m.id === panel.messageId)
    : null
  const panelRefs = panelMsg?.references || []
  const panelIdxOpen = panel.index != null && !!panelMsg

  const openCite = (n, msg) => {
    setPanel({ messageId: msg.id, index: n })
  }

  // 只在"用户仍停在底部"时才跟随内容增长。
  // 用 useLayoutEffect 是为了在浏览器绘制前完成滚动，避免长回答流式
  // 输出时的抖动。依赖 messages 的"末条内容长度"，这样任何 token、
  // 进度事件、引用更新都能触发，但用户上翻后不再强行拽回。
  useLayoutEffect(() => {
    if (!stickToBottomRef.current) return
    const node = scrollRef.current
    if (!node) return
    node.scrollTop = node.scrollHeight
  }, [messages])

  // 切换会话时回到顶部并重新开启跟随，避免沿用上一个会话的滚动位置
  useEffect(() => {
    stickToBottomRef.current = true
    setShowJumpLatest(false)
    const node = scrollRef.current
    if (node) node.scrollTop = node.scrollHeight
  }, [store.activeId])

  const submit = (text) => {
    const q = (text ?? input).trim()
    if (!q || busy) return
    setInput('')
    setBusy(true)

    const createdAt = Date.now()
    const history = messages
      .filter((message) => (message.role === 'user' || message.role === 'assistant') && message.content)
      .slice(-12)
      .map((message) => ({ role: message.role, content: message.content }))
    const assistantId = `a-${createdAt}`
    setMessages((prev) => [
      ...prev,
      { id: `u-${createdAt}`, role: 'user', content: q, createdAt },
      {
        id: assistantId,
        role: 'assistant',
        content: '',
        references: [],
        artifacts: [],
        steps: [],
        streaming: true,
        question: q,
        model,
        createdAt,
      },
    ])

    const patch = (fn) =>
      setMessages((prev) => prev.map((m) => (m.id === assistantId ? fn(m) : m)))

    abortRef.current = askStream(q, { ...buildRetrievalParams(params), model }, {
      onEvent: (event, data) => {
        if (event === 'progress') {
          patch((m) => {
            const steps = mergeProgressEvent(m.steps || [], data)
            return { ...m, steps }
          })
        } else if (event === 'context') {
          patch((m) => ({
            ...m,
            references: data.references || [],
            artifacts: data.artifacts || [],
            plan: data.plan,
            toolCalls: data.tool_calls || [],
            debug: data.debug || {},
            usedSearch: (data.references || []).some((reference) => reference.evidence_type === 'document'),
            usedRiver: (data.references || []).some((reference) => reference.evidence_type === 'river_data'),
          }))
        } else if (event === 'agent') {
          patch((m) => ({
            ...m,
            usedSearch: data.used_search,
            usedTerminal: data.used_terminal,
            sufficiency: data.sufficiency,
            toolCalls: data.tool_calls || [],
            debug: data.debug || m.debug,
          }))
        } else if (event === 'references') {
          patch((m) => ({
            ...m,
            references: data.references || [],
            debug: data.debug,
            sufficiency: data.sufficiency ?? m.sufficiency,
          }))
        } else if (event === 'token') {
          patch((m) => ({ ...m, content: m.content + (data.text || '') }))
        } else if (event === 'final') {
          patch((m) => {
            // 用最终引用反向推断是否真的检索过，避免 used_search 字段缺失时误显示"未检索"
            const refs = data.references?.length ? data.references : m.references
            const tools = data.tool_calls || m.toolCalls || []
            const derivedSearch = (refs || []).some((r) => r.evidence_type === 'document')
            const derivedRiver = (refs || []).some((r) => r.evidence_type === 'river_data')
            return {
              ...m,
              content: data.answer || m.content,
              references: refs,
              artifacts: data.artifacts?.length ? data.artifacts : m.artifacts,
              plan: data.plan || m.plan,
              toolCalls: tools,
              sufficiency: data.sufficiency ?? m.sufficiency,
              usedSearch: data.used_search ?? (derivedSearch || m.usedSearch),
              usedRiver: data.used_river ?? (derivedRiver || m.usedRiver),
              usedTerminal: data.used_terminal ?? m.usedTerminal,
              citationValidation: data.citation_validation,
            }
          })
        } else if (event === 'run_saved') {
          // 落库成功后后端补一个 run_id：左侧栏按它判断该会话是否已归档
          if (data?.run_id) patch((m) => ({ ...m, runId: data.run_id }))
        } else if (event === 'error') {
          patch((m) => ({ ...m, error: data.message || '未知错误' }))
        } else if (event === 'eof') {
          patch((m) => ({ ...m, streaming: false }))
        }
      },
      onError: (err) => patch((m) => ({ ...m, error: String(err.message || err), streaming: false })),
      onDone: () => {
        patch((m) => ({ ...m, streaming: false }))
        setBusy(false)
      },
    }, history)
  }

  const onKeyDown = (e) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault()
      submit()
    }
  }

  return (
    <div className="flex min-h-0 flex-1">
      {/* 会话历史侧栏 */}
      {showHistory && (
        <SessionSidebar
          sessions={visibleSessions}
          hiddenCount={store.sessions.length - visibleSessions.length}
          activeId={store.activeId}
          onSelect={selectSession}
          onNew={newChat}
          onDelete={deleteSession}
          onRename={renameSession}
        />
      )}

      {/* 对话主区 */}
      <div className="relative flex min-h-0 min-w-0 flex-1 flex-col">
      {/* 工具栏：topK 等参数 */}
      <div className="flex shrink-0 items-center gap-3 border-b border-slate-200 px-5 py-2">
        <button
          onClick={() => setShowHistory((v) => !v)}
          className={`flex items-center gap-1.5 rounded-md px-2 py-1 text-xs transition ${
            showHistory ? 'text-slate-700' : 'text-slate-500 hover:text-slate-700'
          }`}
          title={showHistory ? '隐藏历史会话' : '显示历史会话'}
        >
          <History className="h-3.5 w-3.5" />
        </button>
        <button
          onClick={() => setShowParams((v) => !v)}
          className={`flex items-center gap-1.5 rounded-md px-2 py-1 text-xs transition ${
            showParams ? 'bg-teal-50 text-teal-700' : 'text-slate-500 hover:text-slate-900'
          }`}
        >
          <SlidersHorizontal className="h-3.5 w-3.5" />
          检索参数
        </button>

        <div className="flex items-center gap-2 text-xs text-slate-500">
          <Filter className="h-3.5 w-3.5" />
          <span>topK</span>
          <input
            type="range"
            min="1"
            max="30"
            value={params.topK}
            onChange={(e) => setParams({ ...params, topK: Number(e.target.value) })}
            className="h-1 w-28 accent-teal-600"
          />
          <span className="w-6 font-mono text-teal-700">{params.topK}</span>
        </div>

        {params.docFilter && (
          <div className="flex items-center gap-1 rounded bg-amber-50 px-2 py-0.5 text-xs text-amber-600">
            <span className="max-w-[220px] truncate">仅搜: {params.docFilter}</span>
            <button onClick={() => setParams({ ...params, docFilter: null })}>
              <X className="h-3 w-3" />
            </button>
          </div>
        )}

        <div className="ml-auto flex items-center gap-2">
          <button
            onClick={() => {
              // 打开面板：优先用最后一条有引用的回答
              const withRefs = [...messages].reverse().find((m) => m.references?.length)
              if (withRefs) {
                setPanel({ messageId: withRefs.id, index: withRefs.references[0].index })
              }
            }}
            disabled={!messages.some((m) => m.references?.length)}
            className={`flex items-center gap-1.5 rounded-md px-2 py-1 text-xs transition ${
              panelIdxOpen
                ? 'bg-teal-50 text-teal-700'
                : 'text-slate-500 hover:text-slate-900 disabled:opacity-40'
            }`}
            title="查看引用来源"
          >
            <PanelRight className="h-3.5 w-3.5" />
            引用来源
          </button>
          <span className="text-[11px] text-slate-500">
            {status?.index?.count ?? 0} chunks · bge-m3
          </span>
        </div>
      </div>

      {showParams && (
        <div className="shrink-0 border-b border-slate-200 bg-white px-5 py-3">
          <div className="flex flex-wrap items-center gap-5">
            <label className="flex items-center gap-2 text-xs text-slate-500">
              <span className="w-16">topK</span>
              <input
                type="range" min="1" max="30" value={params.topK}
                onChange={(e) => setParams({ ...params, topK: Number(e.target.value) })}
                className="h-1 w-32 accent-teal-600"
              />
              <span className="w-6 font-mono text-teal-700">{params.topK}</span>
            </label>
            <label className="flex items-center gap-2 text-xs text-slate-500">
              <span className="w-16">召回数</span>
              <input
                type="range" min="5" max="100" step="5" value={params.recallK}
                onChange={(e) => setParams({ ...params, recallK: Number(e.target.value) })}
                className="h-1 w-32 accent-teal-600"
              />
              <span className="w-8 font-mono text-teal-700">{params.recallK}</span>
            </label>
            <label className="flex items-center gap-2 text-xs text-slate-500">
              <span className="w-16">相似度阈值</span>
              <input
                type="range" min="0" max="0.9" step="0.05" value={params.scoreThreshold}
                onChange={(e) => setParams({ ...params, scoreThreshold: Number(e.target.value) })}
                className="h-1 w-32 accent-teal-600"
              />
              <span className="w-8 font-mono text-teal-700">{params.scoreThreshold.toFixed(2)}</span>
            </label>
            <label className="flex items-center gap-2 text-xs text-slate-500">
              <input
                type="checkbox"
                checked={params.keywordBoost}
                onChange={(e) => setParams({ ...params, keywordBoost: e.target.checked })}
                className="accent-teal-600"
              />
              关键词加权
            </label>
            <label className="flex items-center gap-2 text-xs text-slate-500">
              <span className="w-16">回答温度</span>
              <input
                type="range" min="0" max="1" step="0.1" value={params.answerTemperature ?? 0.1}
                onChange={(e) => setParams({ ...params, answerTemperature: Number(e.target.value) })}
                className="h-1 w-32 accent-teal-600"
              />
              <span className="w-8 font-mono text-teal-700">{(params.answerTemperature ?? 0.1).toFixed(1)}</span>
            </label>
            <button
              onClick={() => setParams((p) => ({ ...p, topK: 8, recallK: 30, scoreThreshold: 0, keywordBoost: true, answerTemperature: 0.1 }))}
              className="text-xs text-slate-500 underline-offset-2 hover:text-slate-700 hover:underline"
            >
              重置
            </button>
          </div>
        </div>
      )}

      <div
        ref={scrollRef}
        onScroll={updateStickiness}
        className="flex-1 overflow-y-auto px-5 py-6"
      >
        <div className="mx-auto max-w-3xl space-y-6">
          {messages.length === 0 && (
            <div className="space-y-5 pt-6 text-center">
              <div className="mx-auto flex h-14 w-14 items-center justify-center rounded-2xl border border-teal-300 bg-gradient-to-br from-teal-500 to-emerald-600/20">
                <Search className="h-6 w-6 text-teal-600" />
              </div>
              <div>
                <h2 className="text-lg font-medium text-slate-800">潮汐河网双源问答</h2>
                <p className="mt-1 text-sm text-slate-500">
                  文献检索 + 河网数据库，回答同时标注 [C] 文献与 [N] 数据来源
                </p>
              </div>
              <div className="mx-auto grid max-w-2xl grid-cols-1 gap-2 sm:grid-cols-2">
                {SAMPLES.map((s) => (
                  <button
                    key={s}
                    onClick={() => submit(s)}
                    className="flex min-h-12 items-center rounded-lg border border-slate-200 bg-white px-3 py-2.5 text-left text-sm text-slate-500 transition hover:border-teal-300 hover:text-slate-900"
                  >
                    {s}
                  </button>
                ))}
              </div>
            </div>
          )}

          {messages.map((m) => (
            <Message key={m.id} msg={m} onOpenImage={onOpenImage} onCite={openCite} />
          ))}
        </div>
      </div>

      {/* 往上翻之后出现的"回到最新"，恢复自动跟随 */}
      {showJumpLatest && (
        <button
          onClick={() => scrollToBottom('smooth')}
          className="absolute bottom-24 left-1/2 z-10 flex -translate-x-1/2 items-center gap-1.5 rounded-full border border-teal-200 bg-white px-3.5 py-2 text-xs text-teal-700 shadow-lg backdrop-blur transition hover:border-teal-400 hover:text-teal-700"
        >
          <ArrowDown className="h-3.5 w-3.5" />
          {busy ? '回到最新（回答生成中）' : '回到最新'}
        </button>
      )}

      <footer className="shrink-0 border-t border-slate-200 px-5 py-3">
        <div className="mx-auto flex max-w-3xl items-end gap-2">
          <textarea
            value={input}
            onChange={(e) => setInput(e.target.value)}
            onKeyDown={onKeyDown}
            rows={1}
            placeholder={busy ? '回答生成中，可上翻查看历史（Enter 排队）' : '问点什么… (Enter 发送，Shift+Enter 换行)'}
            className="max-h-40 min-h-[44px] flex-1 resize-none rounded-xl border border-slate-200 bg-white px-4 py-3 text-sm text-slate-900 outline-none transition placeholder:text-slate-500 focus:border-teal-500"
          />
          <button
            onClick={() => submit()}
            disabled={busy || !input.trim()}
            className="flex h-11 w-11 shrink-0 items-center justify-center rounded-xl bg-teal-600 text-white transition hover:bg-teal-700 disabled:cursor-not-allowed disabled:bg-slate-100 disabled:text-slate-500"
          >
            {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <Send className="h-4 w-4" />}
          </button>
        </div>
        <div className="mx-auto mt-1.5 flex max-w-3xl items-center justify-end gap-1 px-1">
          <span className="text-[11px] text-slate-400">回答模型</span>
          <ModelPicker
            model={model}
            defaultModel={defaultModel}
            localModels={localModels}
            onChange={setModel}
            disabled={busy}
          />
        </div>
      </footer>
      </div>

      {/* 右侧：引用来源面板 */}
      {panelIdxOpen && panelRefs.length > 0 && (
        <ReferencePanel
          references={panelRefs}
          artifacts={panelMsg?.artifacts || []}
          activeIndex={panel.index}
          onSelect={(i) => setPanel((p) => ({ ...p, index: i }))}
          onClose={() => setPanel({ messageId: null, index: null })}
          onOpenImage={onOpenImage}
          onOpenArtifact={setFullArtifact}
          query={panelMsg?.question || ''}
        />
      )}
      {fullArtifact && (
        <ArtifactOverlay artifact={fullArtifact} onClose={() => setFullArtifact(null)} />
      )}
    </div>
  )
}
