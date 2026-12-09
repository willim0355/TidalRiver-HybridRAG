import { useEffect, useMemo, useState } from 'react'
import {
  FileText, Loader2, Search, Image as ImageIcon, Layers, Trash2,
  ArrowLeft, ChevronRight, AlertCircle, MessageSquarePlus, RefreshCw, Upload,
} from 'lucide-react'
import {
  listDocuments, getDocument, deleteDocument, embedDocument, formatBytes,
} from '../api.js'
import ChunkViewer from '../components/ChunkViewer.jsx'

function StatPill({ icon: Icon, label, value, tone = 'slate' }) {
  const tones = {
    slate: 'text-slate-700',
    sky: 'text-teal-700',
    amber: 'text-amber-700',
    emerald: 'text-emerald-700',
  }
  return (
    <div className="flex items-center gap-2 rounded-lg border border-slate-200 bg-white px-3 py-2">
      <Icon className="h-4 w-4 text-slate-500" />
      <div className="min-w-0">
        <div className="text-[10px] uppercase tracking-wide text-slate-500">{label}</div>
        <div className={`font-mono text-sm ${tones[tone]}`}>{value}</div>
      </div>
    </div>
  )
}

/* ---------------- 文档详情：切分可视化 ---------------- */
function DocumentDetail({ sourceFile, onBack, onAskDoc, health }) {
  const [doc, setDoc] = useState(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [tab, setTab] = useState('list') // list | doc

  const load = async () => {
    setBusy(true)
    setError('')
    try {
      setDoc(await getDocument(sourceFile))
    } catch (e) {
      setError(String(e.message || e))
    } finally {
      setBusy(false)
    }
  }

  useEffect(() => {
    load()
  }, [sourceFile])

  if (error) {
    return (
      <div className="p-6">
        <button onClick={onBack} className="mb-4 flex items-center gap-1 text-sm text-slate-500 hover:text-slate-900">
          <ArrowLeft className="h-4 w-4" /> 返回文档库
        </button>
        <div className="flex items-start gap-2 rounded-lg border border-red-200 bg-red-50 p-4 text-sm text-red-700">
          <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
          {error}
        </div>
      </div>
    )
  }

  if (!doc) {
    return (
      <div className="flex flex-1 items-center justify-center text-slate-500">
        <Loader2 className="mr-2 h-4 w-4 animate-spin" /> 解析文档与切分…
      </div>
    )
  }

  const s = doc.stats

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      {/* 头部 */}
      <div className="shrink-0 border-b border-slate-200 px-6 py-4">
        <button onClick={onBack} className="mb-3 flex items-center gap-1 text-xs text-slate-500 hover:text-slate-700">
          <ArrowLeft className="h-3.5 w-3.5" /> 文档库
        </button>
        <div className="flex items-start gap-3">
          <div className="mt-0.5 flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-slate-100">
            <FileText className="h-4.5 w-4.5 text-teal-600" />
          </div>
          <div className="min-w-0 flex-1">
            <h2 className="text-base font-semibold text-slate-900">{doc.doc_title}</h2>
            <div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-slate-500">
              <span className="font-mono">{doc.source_file}.md</span>
              <span>{formatBytes(doc.size)}</span>
              <span
                className={`rounded px-1.5 py-0.5 ${
                  doc.origin === 'uploaded'
                    ? 'bg-emerald-50 text-emerald-600'
                    : 'bg-slate-200 text-slate-500'
                }`}
              >
                {doc.origin === 'uploaded' ? '用户上传' : '原始语料'}
              </span>
              <span className={doc.indexed > 0 ? 'text-emerald-600' : 'text-amber-600'}>
                {doc.indexed > 0 ? `已入库 ${doc.indexed} chunks` : '未入库'}
              </span>
            </div>
          </div>
          <div className="flex shrink-0 gap-2">
            <button
              onClick={() => onAskDoc(doc.source_file)}
              className="flex items-center gap-1.5 rounded-lg bg-teal-600 px-3 py-1.5 text-xs text-white hover:bg-teal-700"
            >
              <MessageSquarePlus className="h-3.5 w-3.5" /> 针对本文提问
            </button>
            <button
              onClick={load}
              disabled={busy}
              className="flex items-center gap-1.5 rounded-lg border border-slate-200 px-3 py-1.5 text-xs text-slate-700 hover:bg-slate-100 disabled:opacity-50"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${busy ? 'animate-spin' : ''}`} /> 刷新
            </button>
          </div>
        </div>

        <div className="mt-4 grid grid-cols-2 gap-2 sm:grid-cols-4 lg:grid-cols-7">
          <StatPill icon={Layers} label="切分块" value={s.chunks} tone="sky" />
          <StatPill icon={FileText} label="标题" value={s.headings} />
          <StatPill icon={ImageIcon} label="图片块" value={s.image_blocks} />
          <StatPill icon={ImageIcon} label="唯一图片" value={s.unique_images} />
          <StatPill icon={Layers} label="平均长度" value={s.avg_len} />
          <StatPill icon={Layers} label="最长/最短" value={`${s.max_len}/${s.min_len}`}
            tone={s.over_limit > 0 ? 'amber' : 'emerald'} />
          <StatPill icon={Layers} label="超限块" value={s.over_limit}
            tone={s.over_limit > 0 ? 'amber' : 'emerald'} />
        </div>
      </div>

      {/* 页签 */}
      <div className="flex shrink-0 items-center gap-1 border-b border-slate-200 px-6">
        {[
          ['list', '切分列表'],
          ['doc', '合并正文'],
        ].map(([k, label]) => (
          <button
            key={k}
            onClick={() => setTab(k)}
            className={`border-b-2 px-3 py-2 text-sm transition ${
              tab === k
                ? 'border-teal-400 text-teal-700'
                : 'border-transparent text-slate-500 hover:text-slate-700'
            }`}
          >
            {label}
          </button>
        ))}
        <div className="ml-auto font-mono text-[11px] text-slate-500">
          chunk_max_chars={doc.params.chunk_max_chars} · overlap={doc.params.chunk_overlap}
        </div>
      </div>

      <div className="min-h-0 flex-1 overflow-y-auto">
        <ChunkViewer doc={doc} mode={tab} onOpenImage={(u) => window.open(u, '_blank')} />
      </div>
    </div>
  )
}

/* ---------------- 文档列表 ---------------- */
export default function DocumentsPage({ onAskDoc, health }) {
  const [data, setData] = useState(null)
  const [error, setError] = useState('')
  const [q, setQ] = useState('')
  const [onlyUploaded, setOnlyUploaded] = useState(false)
  const [sortBy, setSortBy] = useState('chunks')
  const [selected, setSelected] = useState(null)
  const [busyId, setBusyId] = useState(null)

  const load = async () => {
    setError('')
    try {
      setData(await listDocuments())
    } catch (e) {
      setError(String(e.message || e))
    }
  }

  useEffect(() => {
    load()
  }, [])

  const docs = useMemo(() => {
    let list = data?.documents || []
    if (onlyUploaded) list = list.filter((d) => d.origin === 'uploaded')
    if (q.trim()) {
      const needle = q.trim().toLowerCase()
      list = list.filter(
        (d) =>
          d.doc_title.toLowerCase().includes(needle) ||
          d.source_file.toLowerCase().includes(needle),
      )
    }
    const copy = [...list]
    if (sortBy === 'chunks') copy.sort((a, b) => b.chunks - a.chunks)
    else if (sortBy === 'size') copy.sort((a, b) => b.size - a.size)
    else if (sortBy === 'images') copy.sort((a, b) => b.images - a.images)
    else copy.sort((a, b) => a.doc_title.localeCompare(b.doc_title, 'zh'))
    return copy
  }, [data, q, onlyUploaded, sortBy])

  const onDelete = async (d) => {
    if (!window.confirm(`确定删除《${d.doc_title}》？\n将移除其在向量库中的全部 chunk${d.origin === 'uploaded' ? '，并删除源文件' : '，源文件保留'}。`)) return
    setBusyId(d.source_file)
    try {
      await deleteDocument(d.source_file, d.origin === 'uploaded')
      await load()
    } catch (e) {
      window.alert(`删除失败：${e.message}`)
    } finally {
      setBusyId(null)
    }
  }

  const onEmbed = async (d) => {
    setBusyId(d.source_file)
    try {
      const r = await embedDocument(d.source_file)
      window.alert(`已入库 ${r.chunks} 个 chunk`)
      await load()
    } catch (e) {
      window.alert(`入库失败：${e.message}`)
    } finally {
      setBusyId(null)
    }
  }

  if (selected) {
    return (
      <DocumentDetail
        sourceFile={selected}
        onBack={() => setSelected(null)}
        onAskDoc={onAskDoc}
        health={health}
      />
    )
  }

  const totalChunks = (data?.documents || []).reduce((a, d) => a + (d.chunks || 0), 0)

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <div className="shrink-0 border-b border-slate-200 px-6 py-4">
        <div className="flex items-center gap-3">
          <h2 className="text-base font-semibold text-slate-900">文档库</h2>
          <span className="rounded bg-slate-100 px-1.5 py-0.5 font-mono text-[11px] text-slate-500">
            {data?.total ?? '—'} 篇
          </span>
          <span className="rounded bg-slate-100 px-1.5 py-0.5 font-mono text-[11px] text-slate-500">
            {totalChunks} chunks
          </span>
          <button
            onClick={load}
            className="ml-auto flex items-center gap-1.5 rounded-lg border border-slate-200 px-3 py-1.5 text-xs text-slate-700 hover:bg-slate-100"
          >
            <RefreshCw className="h-3.5 w-3.5" /> 刷新
          </button>
        </div>

        <div className="mt-3 flex flex-wrap items-center gap-2">
          <div className="relative flex-1 min-w-[220px]">
            <Search className="pointer-events-none absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-500" />
            <input
              value={q}
              onChange={(e) => setQ(e.target.value)}
              placeholder="按标题或文件名搜索…"
              className="w-full rounded-lg border border-slate-200 bg-white py-2 pl-9 pr-3 text-sm text-slate-900 outline-none placeholder:text-slate-500 focus:border-teal-500"
            />
          </div>
          <select
            value={sortBy}
            onChange={(e) => setSortBy(e.target.value)}
            className="rounded-lg border border-slate-200 bg-white px-2 py-2 text-xs text-slate-700 outline-none focus:border-teal-500"
          >
            <option value="chunks">按切分块数</option>
            <option value="size">按文件大小</option>
            <option value="images">按图片数</option>
            <option value="title">按标题</option>
          </select>
          <label className="flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-2.5 py-2 text-xs text-slate-700">
            <input
              type="checkbox"
              checked={onlyUploaded}
              onChange={(e) => setOnlyUploaded(e.target.checked)}
              className="accent-teal-600"
            />
            仅看我上传的
          </label>
        </div>
      </div>

      {error && (
        <div className="m-6 flex items-start gap-2 rounded-lg border border-red-200 bg-red-50 p-4 text-sm text-red-700">
          <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
          {error}
        </div>
      )}

      <div className="min-h-0 flex-1 overflow-y-auto px-6 py-4">
        {!data && !error && (
          <div className="flex items-center justify-center py-20 text-slate-500">
            <Loader2 className="mr-2 h-4 w-4 animate-spin" /> 加载文档列表…
          </div>
        )}
        {data && docs.length === 0 && (
          <div className="py-20 text-center text-sm text-slate-500">没有匹配的文档</div>
        )}

        <div className="space-y-1.5">
          {docs.map((d) => (
            <div
              key={d.source_file}
              className="group flex items-center gap-3 rounded-lg border border-slate-200 bg-white px-3 py-2.5 transition hover:border-slate-300 hover:bg-slate-50"
            >
              <button
                onClick={() => setSelected(d.source_file)}
                className="flex min-w-0 flex-1 items-center gap-3 text-left"
              >
                <FileText className="h-4 w-4 shrink-0 text-slate-500" />
                <div className="min-w-0 flex-1">
                  <div className="flex items-center gap-2">
                    <span className="truncate text-sm text-slate-800">{d.doc_title}</span>
                    {d.origin === 'uploaded' && (
                      <span className="shrink-0 rounded bg-emerald-50 px-1 py-0.5 text-[10px] text-emerald-600">
                        上传
                      </span>
                    )}
                  </div>
                  <div className="mt-0.5 flex items-center gap-3 text-[11px] text-slate-500">
                    <span className="font-mono">{d.source_file}</span>
                    <span className="flex items-center gap-0.5">
                      <Layers className="h-3 w-3" /> {d.chunks} 块
                    </span>
                    {d.images > 0 && (
                      <span className="flex items-center gap-0.5">
                        <ImageIcon className="h-3 w-3" /> {d.images}
                      </span>
                    )}
                    <span>{formatBytes(d.size)}</span>
                    {d.error && <span className="text-red-600">解析失败</span>}
                  </div>
                </div>
              </button>

              <div className="flex shrink-0 items-center gap-1 opacity-0 transition group-hover:opacity-100">
                <button
                  onClick={() => onAskDoc(d.source_file)}
                  title="针对本文提问"
                  className="rounded p-1.5 text-slate-500 hover:bg-teal-700/20 hover:text-teal-700"
                >
                  <MessageSquarePlus className="h-3.5 w-3.5" />
                </button>
                <button
                  onClick={() => onEmbed(d)}
                  disabled={busyId === d.source_file}
                  title="重新入库"
                  className="rounded p-1.5 text-slate-500 hover:bg-slate-200 hover:text-slate-900 disabled:opacity-40"
                >
                  {busyId === d.source_file ? (
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  ) : (
                    <Upload className="h-3.5 w-3.5" />
                  )}
                </button>
                <button
                  onClick={() => onDelete(d)}
                  disabled={busyId === d.source_file}
                  title="删除"
                  className="rounded p-1.5 text-slate-500 hover:bg-red-100 hover:text-red-700 disabled:opacity-40"
                >
                  <Trash2 className="h-3.5 w-3.5" />
                </button>
              </div>
              <ChevronRight className="h-4 w-4 shrink-0 text-slate-500 group-hover:text-slate-500" />
            </div>
          ))}
        </div>
      </div>
    </div>
  )
}
