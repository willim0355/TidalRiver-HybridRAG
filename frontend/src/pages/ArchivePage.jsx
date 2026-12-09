import { useCallback, useEffect, useMemo, useState } from 'react'
import { Archive, ArchiveRestore, Search, RefreshCw, PackageOpen, AlertCircle, CheckCircle2 } from 'lucide-react'
import { archiveRuns, listReruns, listRuns, unarchiveRuns } from '../api.js'

function fmtTime(value) {
  if (!value) return '-'
  return String(value).replace('T', ' ').slice(0, 19)
}

/**
 * 归档页：把跑过的批次收进抽屉，让"从记录库导入"只看到当前这一轮。
 *
 * 归档不是删除——记录仍在库里，评测页按批次照样查得到，
 * 只是默认列表里不再出现它们。
 */
export default function ArchivePage() {
  const [batches, setBatches] = useState([])
  const [activeBatch, setActiveBatch] = useState('')
  const [items, setItems] = useState([])
  const [total, setTotal] = useState(0)
  const [keyword, setKeyword] = useState('')
  const [loading, setLoading] = useState(false)
  const [busy, setBusy] = useState(false)
  const [notice, setNotice] = useState(null)
  const [selected, setSelected] = useState(() => new Set())

  const loadBatches = useCallback(async () => {
    try {
      const data = await listReruns()
      setBatches(data.items || [])
    } catch (err) {
      setNotice({ kind: 'error', text: `读取批次失败：${err.message}` })
    }
  }, [])

  const loadItems = useCallback(async () => {
    setLoading(true)
    try {
      const data = await listRuns({
        limit: 200,
        q: keyword.trim(),
        rerun: activeBatch,
        onlyArchived: true,
      })
      setItems(data.items || [])
      setTotal(data.total || 0)
    } catch (err) {
      setNotice({ kind: 'error', text: `读取归档失败：${err.message}` })
    } finally {
      setLoading(false)
    }
  }, [activeBatch, keyword])

  useEffect(() => { loadBatches() }, [loadBatches])
  useEffect(() => { loadItems() }, [loadItems])

  const archivedTotal = useMemo(
    () => batches.reduce((sum, b) => sum + (b.archived_n || 0), 0),
    [batches],
  )
  const pendingTotal = useMemo(
    () => batches.reduce((sum, b) => sum + ((b.n || 0) - (b.archived_n || 0)), 0),
    [batches],
  )

  const doArchiveAll = async () => {
    if (!window.confirm(`把所有未归档的 ${pendingTotal} 条记录归档？\n归档后它们不再出现在"从记录库导入"里，但仍保留在库中、取消归档即可恢复。`)) return
    setBusy(true)
    try {
      const res = await archiveRuns([])
      setNotice({
        kind: 'ok',
        text: `已归档 ${res.archived_rows || 0} 条，${res.batches?.length || 0} 个批次存档已导出到 data/archive/`,
      })
      setSelected(new Set())
      await loadBatches()
      await loadItems()
    } catch (err) {
      setNotice({ kind: 'error', text: `归档失败：${err.message}` })
    } finally {
      setBusy(false)
    }
  }

  const toggle = (id) => {
    setSelected((prev) => {
      const next = new Set(prev)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })
  }

  const doArchiveBatch = async (ids) => {
    if (!ids.length) return
    setBusy(true)
    try {
      const res = await doArchiveIds(ids)
      setNotice({ kind: 'ok', text: `已归档 ${res.archived_rows || 0} 条` })
      setSelected(new Set())
      await loadBatches()
      await loadItems()
    } catch (err) {
      setNotice({ kind: 'error', text: `归档失败：${err.message}` })
    } finally {
      setBusy(false)
    }
  }

  const doUnarchive = async (ids) => {
    const list = ids || [...selected]
    if (!list.length) return
    setBusy(true)
    try {
      const res = await unarchiveRuns(list)
      setNotice({ kind: 'ok', text: `已取消归档 ${res.unarchived_rows || 0} 条` })
      setSelected(new Set())
      await loadBatches()
      await loadItems()
    } catch (err) {
      setNotice({ kind: 'error', text: `取消归档失败：${err.message}` })
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <header className="flex shrink-0 items-center gap-3 border-b border-slate-200 px-6 py-4">
        <Archive className="h-5 w-5 text-amber-600" />
        <div>
          <h2 className="text-base font-semibold text-slate-900">归档</h2>
          <p className="mt-0.5 text-xs text-slate-500">
            把跑过的记录收起来；归档不删除数据，只让「从记录库导入」只看到新的一轮
          </p>
        </div>
        <div className="ml-auto flex items-center gap-2">
          <span className="rounded-md border border-slate-200 bg-white px-2.5 py-1 text-xs text-slate-500">
            已归档 <span className="font-mono text-slate-800">{archivedTotal}</span>
          </span>
          <span className="rounded-md border border-slate-200 bg-white px-2.5 py-1 text-xs text-slate-500">
            待归档 <span className="font-mono text-slate-800">{pendingTotal}</span>
          </span>
          <button
            type="button"
            onClick={doArchiveAll}
            disabled={busy || pendingTotal === 0}
            className="flex items-center gap-1.5 rounded-md bg-amber-600 px-3 py-1.5 text-sm font-medium text-white hover:bg-amber-500 disabled:opacity-40"
          >
            <Archive className="h-4 w-4" />
            {busy ? '处理中…' : '归档全部未归档记录'}
          </button>
        </div>
      </header>

      {notice && (
        <div className={`flex items-center gap-2 border-b px-6 py-2 text-xs ${
          notice.kind === 'ok'
            ? 'border-emerald-500/20 bg-emerald-50 text-emerald-700'
            : 'border-red-500/20 bg-red-50 text-red-700'
        }`}>
          {notice.kind === 'ok' ? <CheckCircle2 className="h-3.5 w-3.5" /> : <AlertCircle className="h-3.5 w-3.5" />}
          <span className="flex-1">{notice.text}</span>
          <button type="button" onClick={() => setNotice(null)} className="text-slate-500 hover:text-slate-700">关闭</button>
        </div>
      )}

      <div className="flex min-h-0 flex-1">
        {/* 批次列表 */}
        <aside className="flex w-80 shrink-0 flex-col border-r border-slate-200 bg-slate-50">
          <div className="flex items-center gap-2 border-b border-slate-200 px-4 py-2.5">
            <span className="text-sm font-medium text-slate-700">批次</span>
            <span className="ml-auto font-mono text-[10px] text-slate-500">{batches.length}</span>
            <button type="button" onClick={loadBatches} className="rounded p-1 text-slate-500 hover:text-slate-900" title="刷新批次">
              <RefreshCw className="h-3.5 w-3.5" />
            </button>
          </div>
          <div className="min-h-0 flex-1 overflow-y-auto p-2">
            <button
              type="button"
              onClick={() => setActiveBatch('')}
              className={`mb-1 flex w-full items-center gap-2 rounded-md border px-2.5 py-2 text-left text-xs transition ${
                activeBatch === ''
                  ? 'border-teal-300 bg-teal-50 text-teal-600'
                  : 'border-slate-200 text-slate-500 hover:bg-slate-100'
              }`}
            >
              全部批次
            </button>
            {batches.map((b) => {
              const archivedN = b.archived_n || 0
              const done = archivedN >= (b.n || 0)
              return (
                <div
                  key={b.rerun}
                  className={`group mb-1 rounded-md border px-2.5 py-2 transition ${
                    activeBatch === b.rerun
                      ? 'border-teal-300 bg-teal-50'
                      : 'border-slate-200 hover:bg-slate-100'
                  }`}
                >
                  <button
                    type="button"
                    onClick={() => setActiveBatch(b.rerun)}
                    className="block w-full text-left"
                  >
                    <span className="block truncate font-mono text-xs text-slate-800">{b.rerun}</span>
                    <span className="mt-0.5 block text-[10px] text-slate-500">
                      {b.n} 条 · {fmtTime(b.ended)}
                    </span>
                    <span className={`mt-0.5 block text-[10px] ${done ? 'text-emerald-600' : 'text-amber-600'}`}>
                      {done ? '全部已归档' : `已归档 ${archivedN} / ${b.n}`}
                    </span>
                  </button>
                  {!done && (
                    <button
                      type="button"
                      onClick={async () => {
                        const data = await listRuns({ limit: 200, rerun: b.rerun })
                        const ids = (data.items || []).map((x) => x.id).filter(Boolean)
                        await doArchiveBatch(ids)
                      }}
                      className="mt-1 text-[10px] text-amber-600 opacity-0 transition group-hover:opacity-100 hover:underline"
                    >
                      归档本批次
                    </button>
                  )}
                </div>
              )
            })}
          </div>
        </aside>

        {/* 归档记录 */}
        <div className="flex min-h-0 min-w-0 flex-1 flex-col">
          <div className="flex shrink-0 items-center gap-2 border-b border-slate-200 px-4 py-2.5">
            <Search className="h-3.5 w-3.5 text-slate-500" />
            <input
              value={keyword}
              onChange={(e) => setKeyword(e.target.value)}
              placeholder="按问题文本过滤已归档记录"
              className="w-72 rounded-md border border-slate-200 bg-white px-2 py-1 text-xs text-slate-800 placeholder:text-slate-500 focus:border-teal-300 focus:outline-none"
            />
            <span className="ml-auto text-[11px] text-slate-500">
              共 <span className="font-mono text-slate-700">{total}</span> 条
              {selected.size > 0 && <span className="ml-2 text-teal-700">已选 {selected.size}</span>}
            </span>
            <button
              type="button"
              onClick={() => doUnarchive()}
              disabled={busy || selected.size === 0}
              className="flex items-center gap-1 rounded-md border border-slate-200 px-2 py-1 text-[11px] text-slate-700 hover:bg-slate-100 disabled:opacity-40"
            >
              <ArchiveRestore className="h-3 w-3" />
              取消归档
            </button>
            <button type="button" onClick={loadItems} className="rounded p-1 text-slate-500 hover:text-slate-900" title="刷新">
              <RefreshCw className="h-3.5 w-3.5" />
            </button>
          </div>

          <div className="min-h-0 flex-1 overflow-y-auto px-4 py-3">
            {loading && <p className="text-xs text-slate-500">读取中…</p>}
            {!loading && items.length === 0 && (
              <div className="flex flex-col items-center justify-center gap-2 py-24 text-slate-500">
                <PackageOpen className="h-8 w-8" />
                <p className="text-xs">这一批还没有归档记录</p>
              </div>
            )}
            <div className="space-y-1">
              {items.map((item) => (
                <label
                  key={item.id}
                  className={`flex cursor-pointer items-start gap-3 rounded-md border px-3 py-2 transition ${
                    selected.has(item.id)
                      ? 'border-teal-300 bg-teal-50'
                      : 'border-slate-200 bg-white hover:bg-slate-100'
                  }`}
                >
                  <input
                    type="checkbox"
                    checked={selected.has(item.id)}
                    onChange={() => toggle(item.id)}
                    className="mt-1 h-3.5 w-3.5 accent-teal-600"
                  />
                  <div className="min-w-0 flex-1">
                    <p className="truncate text-xs text-slate-800">{item.question}</p>
                    <div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-0.5 text-[10px] text-slate-500">
                      <span className="font-mono">{item.model_name || '-'}</span>
                      <span className="font-mono text-slate-500">{item.rerun || '(未命名批次)'}</span>
                      {item.question_id && <span className="font-mono text-teal-600/80">{item.question_id}</span>}
                      <span>{fmtTime(item.created_at)}</span>
                      {item.artifact_count > 0 && <span>{item.artifact_count} 张图</span>}
                    </div>
                  </div>
                </label>
              ))}
            </div>
          </div>
        </div>
      </div>
    </div>
  )
}

/** 归档某个批次：先取出该批次未归档的记录 id，再统一归档。 */
function doArchiveIds(ids) {
  return archiveRuns(ids)
}
