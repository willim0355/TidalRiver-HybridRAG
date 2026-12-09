import { useEffect, useMemo, useState } from 'react'
import { Database, Loader2, Map, RefreshCw, Search } from 'lucide-react'
import { getRiverCatalog, getRiverMap } from '../api.js'
import FigureCard from '../components/FigureCard.jsx'

export default function RiverDataPage({ onAsk }) {
  const [catalog, setCatalog] = useState(null)
  const [figure, setFigure] = useState(null)
  const [query, setQuery] = useState('')
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')

  const load = () => {
    setLoading(true)
    setError('')
    Promise.all([getRiverCatalog(), getRiverMap()])
      .then(([catalogData, mapData]) => {
        setCatalog(catalogData)
        setFigure(mapData)
      })
      .catch((err) => setError(String(err.message || err)))
      .finally(() => setLoading(false))
  }

  useEffect(load, [])

  const filtered = useMemo(() => {
    const needle = query.trim().toLowerCase()
    if (!needle) return catalog?.reaches || []
    return (catalog?.reaches || []).filter((name) => name.toLowerCase().includes(needle))
  }, [catalog, query])

  const focus = async (reach) => {
    const map = await getRiverMap({ reaches: reach, context: true, show_gridpoints: true })
    setFigure(map)
  }

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <header className="flex items-center gap-3 border-b border-slate-200 px-6 py-4">
        <Map className="h-5 w-5 text-cyan-600" />
        <div>
          <h2 className="text-base font-semibold text-slate-900">河网数据</h2>
          <p className="mt-0.5 text-xs text-slate-500">只读河网拓扑、测点与NH₃-N数据快照</p>
        </div>
        <button type="button" onClick={load} className="ml-auto rounded border border-slate-200 p-2 text-slate-500 hover:text-slate-900">
          <RefreshCw className="h-4 w-4" />
        </button>
      </header>
      {loading ? (
        <div className="flex flex-1 items-center justify-center gap-2 text-slate-500"><Loader2 className="h-5 w-5 animate-spin" />加载河网数据…</div>
      ) : error ? (
        <div className="m-6 rounded border border-red-900 bg-red-50 p-3 text-red-700">{error}</div>
      ) : (
        <div className="grid min-h-0 flex-1 grid-cols-[300px_minmax(0,1fr)]">
          <aside className="min-h-0 border-r border-slate-200 p-4">
            <div className="grid grid-cols-2 gap-2 text-center">
              {Object.entries(catalog?.counts || {}).map(([key, value]) => (
                <div key={key} className="rounded border border-slate-200 bg-white p-2">
                  <div className="font-mono text-base text-slate-800">{Number(value).toLocaleString()}</div>
                  <div className="text-[10px] text-slate-500">{key}</div>
                </div>
              ))}
            </div>
            <div className="relative mt-4">
              <Search className="absolute left-2.5 top-2.5 h-3.5 w-3.5 text-slate-500" />
              <input value={query} onChange={(event) => setQuery(event.target.value)} placeholder="搜索河段" className="w-full rounded border border-slate-200 bg-white py-2 pl-8 pr-2 text-xs text-slate-700 outline-none focus:border-cyan-800" />
            </div>
            <div className="mt-2 max-h-[calc(100vh-300px)] space-y-1 overflow-y-auto">
              {filtered.map((reach) => (
                <div key={reach} className="flex items-center gap-1 rounded hover:bg-slate-50">
                  <button type="button" onClick={() => focus(reach)} className="min-w-0 flex-1 truncate px-2 py-1.5 text-left font-mono text-xs text-slate-500 hover:text-cyan-700">{reach}</button>
                  <button type="button" onClick={() => onAsk?.(`${reach}在2023年的NH3-N水质如何变化？`)} className="p-1.5 text-slate-500 hover:text-teal-600" title="在综合问答中分析"><Database className="h-3.5 w-3.5" /></button>
                </div>
              ))}
            </div>
          </aside>
          <main className="min-h-0 overflow-y-auto p-5">
            {figure && <FigureCard figure={figure} />}
            <div className="mt-3 text-xs text-slate-500">
              数据覆盖：{catalog?.date_coverage?.min_date} 至 {catalog?.date_coverage?.max_date}
            </div>
          </main>
        </div>
      )}
    </div>
  )
}
