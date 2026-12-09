import { useEffect } from 'react'
import { X } from 'lucide-react'
import ChartCard from './ChartCard.jsx'
import FigureCard from './FigureCard.jsx'

/**
 * 全屏查看一张分析图（折线/条形或河网示意图）。
 * 引用面板里点「放大查看」时打开；Esc 或点背景关闭。
 */
export default function ArtifactOverlay({ artifact, onClose }) {
  useEffect(() => {
    if (!artifact) return undefined
    // 捕获阶段拦 Esc：引用面板自己也在 window 上监听 Esc（用来关面板），
    // 冒泡阶段会先被它接走，弹层关不掉。这里在捕获阶段处理并阻断后续监听。
    const onKey = (e) => {
      if (e.key !== 'Escape') return
      e.stopPropagation()
      e.preventDefault()
      onClose?.()
    }
    window.addEventListener('keydown', onKey, true)
    return () => window.removeEventListener('keydown', onKey, true)
  }, [artifact, onClose])

  if (!artifact) return null
  const title = artifact.kind === 'chart'
    ? (artifact.figure?.title || artifact.title || '分析图')
    : (artifact.summary?.scope === 'reaches'
      ? `河网定位图：${(artifact.summary?.reaches_drawn || []).join('、')}`
      : '河网示意图')

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-50 p-6 backdrop-blur-sm"
      onClick={onClose}
      role="dialog"
      aria-modal="true"
    >
      <div
        className="flex max-h-full w-full max-w-5xl flex-col overflow-hidden rounded-xl border border-slate-200 bg-white"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex shrink-0 items-center gap-2 border-b border-slate-200 px-4 py-2.5">
          <span className="text-sm font-medium text-slate-800">{title}</span>
          <button
            onClick={onClose}
            className="ml-auto rounded p-1 text-slate-500 hover:bg-slate-100 hover:text-slate-900"
            title="关闭 (Esc)"
          >
            <X className="h-4 w-4" />
          </button>
        </div>
        <div className="min-h-0 flex-1 overflow-auto p-3">
          {artifact.kind === 'chart'
            ? <ChartCard spec={{ ...(artifact.figure || artifact), _forceExpand: true }} />
            : <FigureCard figure={{ ...artifact, _forceExpand: true }} />}
        </div>
      </div>
    </div>
  )
}
