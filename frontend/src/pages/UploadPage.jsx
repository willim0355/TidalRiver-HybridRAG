import { useRef, useState } from 'react'
import {
  UploadCloud, FileText, CheckCircle2, XCircle, Loader2, AlertCircle, ArrowRight,
} from 'lucide-react'
import { uploadDocument, formatBytes } from '../api.js'

const ACCEPT = '.md,.markdown,.txt'

function Row({ item }) {
  const icon = {
    pending: <FileText className="h-4 w-4 text-slate-500" />,
    uploading: <Loader2 className="h-4 w-4 animate-spin text-teal-600" />,
    embedding: <Loader2 className="h-4 w-4 animate-spin text-amber-600" />,
    done: <CheckCircle2 className="h-4 w-4 text-emerald-600" />,
    error: <XCircle className="h-4 w-4 text-red-600" />,
  }[item.state]

  const label = {
    pending: '等待中',
    uploading: `上传中 ${item.progress ?? 0}%`,
    embedding: '向量化中…',
    done: `完成 · ${item.result?.chunks ?? 0} chunks`,
    error: item.error || '失败',
  }[item.state]

  return (
    <div className="flex items-center gap-3 rounded-lg border border-slate-200 bg-white px-3 py-2.5">
      {icon}
      <div className="min-w-0 flex-1">
        <div className="truncate text-sm text-slate-800">{item.name}</div>
        <div className="mt-0.5 flex items-center gap-2 text-[11px]">
          <span className="text-slate-500">{formatBytes(item.size)}</span>
          <span
            className={
              item.state === 'done'
                ? 'text-emerald-600'
                : item.state === 'error'
                  ? 'text-red-600'
                  : item.state === 'embedding'
                    ? 'text-amber-600'
                    : 'text-slate-500'
            }
          >
            {label}
          </span>
          {item.result?.renamed && (
            <span className="text-amber-600">（重名，已另存为 {item.result.source_file}.md）</span>
          )}
        </div>
        {item.result?.embedded && (
          <div className="mt-0.5 font-mono text-[10px] text-slate-500">
            source_file={item.result.source_file} · with_vlm={item.result.with_vlm ?? 0}
          </div>
        )}
        {item.result?.embed_error && (
          <div className="mt-0.5 text-[10px] text-red-600">入库失败：{item.result.embed_error}</div>
        )}
        {item.state === 'uploading' && (
          <div className="mt-1 h-1 overflow-hidden rounded bg-slate-100">
            <div
              className="h-full bg-teal-500 transition-all"
              style={{ width: `${item.progress ?? 0}%` }}
            />
          </div>
        )}
      </div>
    </div>
  )
}

export default function UploadPage({ onDone }) {
  const [items, setItems] = useState([])
  const [dragging, setDragging] = useState(false)
  const [embedNow, setEmbedNow] = useState(true)
  const [busy, setBusy] = useState(false)
  const inputRef = useRef(null)

  const patch = (id, fn) =>
    setItems((prev) => prev.map((it) => (it.id === id ? fn(it) : it)))

  const handleFiles = async (fileList) => {
    const files = Array.from(fileList || []).filter((f) =>
      /\.(md|markdown|txt)$/i.test(f.name),
    )
    if (!files.length) {
      window.alert('仅支持 .md / .markdown / .txt 文件')
      return
    }

    const newItems = files.map((f) => ({
      id: `${Date.now()}-${Math.random().toString(36).slice(2)}`,
      file: f,
      name: f.name,
      size: f.size,
      state: 'pending',
      progress: 0,
    }))
    setItems((prev) => [...prev, ...newItems])
    setBusy(true)

    for (const it of newItems) {
      patch(it.id, (x) => ({ ...x, state: 'uploading' }))
      try {
        const result = await uploadDocument(it.file, {
          embedNow,
          onProgress: (p) =>
            patch(it.id, (x) => ({
              ...x,
              progress: p,
              // 文件传完后进入向量化阶段
              state: p >= 100 ? 'embedding' : x.state,
            })),
        })
        patch(it.id, (x) => ({
          ...x,
          state: result.embed_error ? 'error' : 'done',
          error: result.embed_error,
          result,
          progress: 100,
        }))
      } catch (e) {
        patch(it.id, (x) => ({ ...x, state: 'error', error: String(e.message || e) }))
      }
    }
    setBusy(false)
  }

  const doneCount = items.filter((i) => i.state === 'done').length
  const errCount = items.filter((i) => i.state === 'error').length

  return (
    <div className="min-h-0 flex-1 overflow-y-auto">
      <div className="mx-auto max-w-3xl px-6 py-6">
        <h2 className="text-base font-semibold text-slate-900">上传文档</h2>
        <p className="mt-1 text-sm text-slate-500">
          上传 Markdown 文档，系统会自动切分、用 bge-m3 向量化并写入 ChromaDB，立即可被检索。
        </p>

        <div
          onDragOver={(e) => {
            e.preventDefault()
            setDragging(true)
          }}
          onDragLeave={() => setDragging(false)}
          onDrop={(e) => {
            e.preventDefault()
            setDragging(false)
            handleFiles(e.dataTransfer.files)
          }}
          onClick={() => inputRef.current?.click()}
          className={`mt-5 cursor-pointer rounded-xl border-2 border-dashed p-10 text-center transition ${
            dragging
              ? 'border-teal-400 bg-teal-500/5'
              : 'border-slate-200 bg-white hover:border-slate-300'
          }`}
        >
          <UploadCloud className="mx-auto h-9 w-9 text-slate-500" />
          <div className="mt-3 text-sm text-slate-700">
            拖拽文件到这里，或<span className="text-teal-600"> 点击选择 </span>
          </div>
          <div className="mt-1 text-xs text-slate-500">支持 .md / .markdown / .txt，可多选</div>
          <input
            ref={inputRef}
            type="file"
            accept={ACCEPT}
            multiple
            className="hidden"
            onChange={(e) => {
              handleFiles(e.target.files)
              e.target.value = ''
            }}
          />
        </div>

        <label className="mt-3 flex items-center gap-2 text-xs text-slate-500">
          <input
            type="checkbox"
            checked={embedNow}
            onChange={(e) => setEmbedNow(e.target.checked)}
            className="accent-teal-600"
          />
          上传后立即向量化（取消勾选则只存文件，之后可在文档库手动入库）
        </label>

        {items.length > 0 && (
          <div className="mt-6">
            <div className="mb-2 flex items-center gap-3 text-xs text-slate-500">
              <span>共 {items.length} 个文件</span>
              {doneCount > 0 && <span className="text-emerald-600">成功 {doneCount}</span>}
              {errCount > 0 && <span className="text-red-600">失败 {errCount}</span>}
              {busy && <span className="text-teal-600">处理中…</span>}
              {!busy && doneCount > 0 && (
                <button
                  onClick={onDone}
                  className="ml-auto flex items-center gap-1 rounded bg-teal-600 px-2.5 py-1 text-xs text-white hover:bg-teal-700"
                >
                  去文档库查看 <ArrowRight className="h-3 w-3" />
                </button>
              )}
            </div>
            <div className="space-y-1.5">
              {items.map((it) => (
                <Row key={it.id} item={it} />
              ))}
            </div>
          </div>
        )}

        <div className="mt-8 rounded-lg border border-slate-200 bg-white p-4">
          <div className="flex items-start gap-2 text-xs text-slate-500">
            <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
            <div className="space-y-1">
              <p>文件会保存到语料目录 `{'{CORPUS_ROOT}'}` 下，与原始论文并列，重建全量索引时一并包含。</p>
              <p>同名文件不会覆盖，自动追加 `_2`、`_3` 后缀。</p>
              <p>图片类图表请先把图片放进语料目录并随 md 一起引用，VLM 理解需运行 `python figures.py`。</p>
            </div>
          </div>
        </div>
      </div>
    </div>
  )
}
