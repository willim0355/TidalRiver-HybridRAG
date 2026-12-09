import { useEffect, useState } from 'react'
import {
  MessageSquare, Library, Upload, SlidersHorizontal, Database, Download, Network, X,
  Archive, PanelLeftClose, PanelLeftOpen,
} from 'lucide-react'
import { health } from './api.js'
import ChatPage from './pages/ChatPage.jsx'
import DocumentsPage from './pages/DocumentsPage.jsx'
import UploadPage from './pages/UploadPage.jsx'
import SettingsPage from './pages/SettingsPage.jsx'
import ExportPage from './pages/ExportPage.jsx'
import RiverDataPage from './pages/RiverDataPage.jsx'
import ArchivePage from './pages/ArchivePage.jsx'

const NAV = [
  { key: 'chat', label: '对话问答', icon: MessageSquare },
  { key: 'archive', label: '归档', icon: Archive },
  { key: 'river', label: '河网数据', icon: Network },
  { key: 'documents', label: '文档库', icon: Library },
  { key: 'upload', label: '上传文档', icon: Upload },
  { key: 'settings', label: '检索设置', icon: SlidersHorizontal },
  { key: 'export', label: '导出记录', icon: Download },
]

function Badge({ ok, label, value }) {
  return (
    <div className="flex items-center gap-1.5 rounded-md border border-slate-200/80 bg-white px-2 py-1 text-[11px]">
      <span className={`h-1.5 w-1.5 rounded-full ${ok ? 'bg-emerald-500' : 'bg-amber-500'}`} />
      <span className="text-slate-500">{label}</span>
      {value != null && <span className="font-mono text-slate-800">{value}</span>}
    </div>
  )
}

export default function App() {
  const [page, setPage] = useState(() => {
    const h = window.location.hash.replace('#', '')
    return NAV.some((n) => n.key === h) ? h : 'chat'
  })
  const [status, setStatus] = useState(null)
  const [lightbox, setLightbox] = useState(null)
  const [chatPrefill, setChatPrefill] = useState('')
  const [sidebarCollapsed, setSidebarCollapsed] = useState(() => localStorage.getItem('paper-rag.sidebar-collapsed') === '1')
  // 跨页共享：检索参数、当前聚焦文档
  const [params, setParams] = useState({
    topK: 8, recallK: 30, scoreThreshold: 0, keywordBoost: true,
    answerTemperature: 0.1, docFilter: null,
  })

  const go = (key) => {
    setPage(key)
    window.location.hash = key
  }

  useEffect(() => {
    const onHash = () => {
      const h = window.location.hash.replace('#', '')
      if (NAV.some((n) => n.key === h)) setPage(h)
    }
    window.addEventListener('hashchange', onHash)
    return () => window.removeEventListener('hashchange', onHash)
  }, [])

  useEffect(() => {
    health().then(setStatus).catch(() => setStatus({ status: 'down' }))
  }, [])

  const h = status
  const toggleSidebar = () => {
    setSidebarCollapsed((current) => {
      const next = !current
      localStorage.setItem('paper-rag.sidebar-collapsed', next ? '1' : '0')
      return next
    })
  }

  return (
    <div className="flex h-full">
      {/* 侧边栏 */}
      <aside className={`flex shrink-0 flex-col border-r border-slate-200 bg-slate-50 transition-[width] ${sidebarCollapsed ? 'w-16' : 'w-52'}`}>
        <div className={`flex gap-2.5 py-4 ${sidebarCollapsed ? 'flex-col items-center px-2' : 'items-center px-4'}`}>
          <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-gradient-to-br from-teal-500 to-emerald-600">
            <Database className="h-4 w-4 text-white" />
          </div>
          {!sidebarCollapsed && <div className="min-w-0 flex-1">
            <h1 className="truncate text-sm font-semibold text-slate-900">潮汐河网混合 RAG</h1>
            <p className="text-[11px] text-slate-500">文献知识 · 河网数据</p>
          </div>}
          <button type="button" onClick={toggleSidebar} className="rounded-md p-1.5 text-slate-500 hover:bg-slate-100 hover:text-slate-900" title={sidebarCollapsed ? '展开主导航' : '收起主导航'}>
            {sidebarCollapsed ? <PanelLeftOpen className="h-4 w-4" /> : <PanelLeftClose className="h-4 w-4" />}
          </button>
        </div>

        <nav className="flex flex-col gap-0.5 px-2">
          {NAV.map((n) => {
            const Icon = n.icon
            const active = page === n.key
            return (
              <button
                key={n.key}
                onClick={() => go(n.key)}
                title={sidebarCollapsed ? n.label : undefined}
                className={`flex items-center rounded-lg py-2 text-sm transition ${sidebarCollapsed ? 'justify-center px-2' : 'gap-2.5 px-3'} ${
                  active
                    ? 'bg-teal-50 text-teal-700 ring-1 ring-inset ring-teal-400/30'
                    : 'text-slate-500 hover:bg-slate-100 hover:text-slate-900'
                }`}
              >
                <Icon className="h-4 w-4 shrink-0" />
                {!sidebarCollapsed && n.label}
              </button>
            )
          })}
        </nav>

        {!sidebarCollapsed && <div className="mt-auto space-y-1.5 p-3">
          <Badge ok={h?.embedding?.ok} label="bge-m3" value={`${h?.config?.embed_dim ?? '—'}d`} />
          <Badge ok={(h?.index?.count ?? 0) > 0} label="索引" value={h?.index?.count ?? 0} />
          <Badge ok={!!h?.config?.llm_key_configured} label="DeepSeek" value={null} />
          {h && !h.config?.llm_key_configured && (
            <p className="px-1 pt-1 text-[10px] leading-relaxed text-amber-600">
              未配置 API Key，检索可用但不能生成回答
            </p>
          )}
        </div>}
      </aside>

      {/* 主区 */}
      <main className="flex min-w-0 flex-1 flex-col">
        {page === 'chat' && <ChatPage params={params} setParams={setParams} status={h} onOpenImage={setLightbox} initialQuestion={chatPrefill} onInitialQuestionConsumed={() => setChatPrefill('')} />}
        {page === 'archive' && <ArchivePage />}
        {page === 'river' && <RiverDataPage onAsk={(question) => { setChatPrefill(question); go('chat') }} />}
        {page === 'documents' && (
          <DocumentsPage
            health={h}
            onAskDoc={(sf) => {
              setParams((p) => ({ ...p, docFilter: sf }))
              go('chat')
            }}
          />
        )}
        {page === 'upload' && <UploadPage onDone={() => go('documents')} />}
        {page === 'settings' && (
          <SettingsPage params={params} setParams={setParams} health={h} />
        )}
        {page === 'export' && <ExportPage />}
      </main>

      {/* 图片灯箱 */}
      {lightbox && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-6"
          onClick={() => setLightbox(null)}
        >
          <button className="absolute right-5 top-5 rounded-lg bg-white/90 p-2 text-slate-700 shadow hover:bg-white">
            <X className="h-5 w-5" />
          </button>
          <img
            src={lightbox}
            alt=""
            className="max-h-full max-w-full rounded-lg shadow-2xl"
            onClick={(e) => e.stopPropagation()}
          />
        </div>
      )}
    </div>
  )
}
