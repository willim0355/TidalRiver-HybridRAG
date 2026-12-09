import { useEffect, useState } from 'react'
import ChartCard from './ChartCard.jsx'
import FigureCard from './FigureCard.jsx'

/**
 * 回放记录库里的图：artifact 只有 url，没有 figure / svg 数据。
 *
 * 实时链路里后端把 figure 对象和 svg 字符串直接塞进 SSE，卡片拿到的就是数据本身；
 * 而从记录库回放时，qa_store 只存了产物文件路径，前端拿到的是
 * `{ id, kind, summary, url }`。以前直接把这种对象交给 ChartCard，
 * 卡片是空的、标题退回成「图表」——图"在"但画不出来。
 *
 * 这里按 url 把内容拉回来，形状与实时链路的 artifact 对齐后再渲染。
 */
export default function RemoteArtifactCard({ artifact }) {
  const [loaded, setLoaded] = useState(null)
  const [failed, setFailed] = useState(false)
  const url = artifact?.url

  useEffect(() => {
    if (!url) return undefined
    let alive = true
    fetch(url)
      .then((res) => (res.ok ? res.json() : Promise.reject(new Error(String(res.status)))))
      .then((data) => {
        if (!alive) return
        const content = data?.content
        if (artifact.kind === 'chart') {
          let spec = content
          if (typeof content === 'string') {
            try { spec = JSON.parse(content) } catch { spec = null }
          }
          if (!spec || typeof spec !== 'object') { setFailed(true); return }
          setLoaded({ ...artifact, figure: spec, summary: artifact.summary || spec.title })
        } else {
          const svg = typeof content === 'string' ? content : ''
          if (!svg) { setFailed(true); return }
          setLoaded({ ...artifact, svg })
        }
      })
      .catch(() => { if (alive) setFailed(true) })
    return () => { alive = false }
  }, [url, artifact])

  if (failed) {
    return (
      <div className="rounded border border-amber-200 bg-amber-50 px-3 py-2 text-[11px] text-amber-600">
        这张图已从记录里读不回来了（产物文件缺失）
      </div>
    )
  }
  if (!loaded) {
    return <div className="h-[160px] animate-pulse rounded border border-slate-200 bg-white" />
  }
  return loaded.kind === 'chart'
    ? <ChartCard spec={loaded.figure} />
    : <FigureCard figure={loaded} />
}

/** 统一入口：有 figure / svg 直接画，没有就走 url 拉取。 */
export function ArtifactCard({ artifact }) {
  if (!artifact) return null
  if (artifact.kind === 'chart' && (artifact.figure || artifact.chart_type)) {
    return <ChartCard spec={artifact.figure || artifact} />
  }
  if (artifact.kind !== 'chart' && artifact.svg) {
    return <FigureCard figure={artifact} />
  }
  return <RemoteArtifactCard artifact={artifact} />
}
