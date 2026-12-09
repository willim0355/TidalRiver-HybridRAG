import { useEffect, useMemo, useRef, useState } from 'react'
import {
  X, FileText, Image as ImageIcon, ChevronLeft, ChevronRight, Copy, Check,
  MapPin, Hash, Target, Sigma, Maximize2,
} from 'lucide-react'
import HighlightedText from './HighlightedText.jsx'
import FormulaText from './FormulaText.jsx'
import ChartCard from './ChartCard.jsx'
import FigureCard from './FigureCard.jsx'
import { ArtifactCard } from './RemoteArtifactCard.jsx'
import { imageUrl } from '../api.js'

function CopyButton({ text, label = '复制' }) {
  const [done, setDone] = useState(false)
  return (
    <button
      onClick={async () => {
        try {
          await navigator.clipboard.writeText(text)
          setDone(true)
          setTimeout(() => setDone(false), 1500)
        } catch {
          /* 剪贴板不可用时静默失败 */
        }
      }}
      className="flex items-center gap-1 rounded px-1.5 py-0.5 text-[11px] text-slate-500 hover:bg-slate-100 hover:text-slate-900"
      title={label}
    >
      {done ? <Check className="h-3 w-3 text-emerald-600" /> : <Copy className="h-3 w-3" />}
      {done ? '已复制' : label}
    </button>
  )
}

/**
 * 引用来源侧栏。
 * 点击正文里的 [n] 序号后打开，展示该片段完整正文并高亮关键信息。
 */
export default function ReferencePanel({
  references = [],
  artifacts = [],
  activeIndex,
  onSelect,
  onClose,
  onOpenImage,
  onOpenArtifact,
  query = '',
}) {
  const scrollRef = useRef(null)
  const [local, setLocal] = useState(activeIndex ?? references[0]?.index ?? 1)

  // 外部点击序号时同步
  useEffect(() => {
    if (activeIndex != null) setLocal(activeIndex)
  }, [activeIndex])

  const current = useMemo(
    () => references.find((r) => r.index === local) || references[0],
    [references, local],
  )

  // 每条证据能关联到的分析图。
  // 后端给图挂的是 evidence_ids（如 ["N1"]），而引用面板里的序号可能是 1 或 "N1"，
  // 两边口径不一致时图就一张也匹配不上——所以这里把三种写法都归一。
  // 另外补一条「按河段兜底」：模型查了两次同一条河（一次全年、一次整月）时，
  // 图只挂在后一条证据上，点开前一条就看不到图了；同一河段的分析图本就该互相可见。
  const linkedArtifacts = useMemo(() => {
    if (!current) return []
    const norm = (x) => String(x).replace(/^\[(.*)\]$/, '$1')
    const mine = new Set(
      [current.index, current.citation_id, `N${current.index}`, `C${current.index}`]
        .filter((x) => x != null && x !== '')
        .map(norm),
    )
    // 河段名可能出现在三个地方：证据对象的 reach 字段、工具返回的 river_result.reach、
    // 以及标题/摘要里的英文 id。中文原名也要认——模型常把「桃浦河」原样写进标题。
    const riverResult = current.river_result || {}
    const reachCandidates = [
      current.reach,
      riverResult.reach,
      riverResult.reach_name,
      (current.detail || {}).reach,
      current.reach_name,
    ].filter(Boolean).map((x) => String(x))
    const labelOf = (artifact) => [
      artifact.summary, artifact.title, artifact.figure?.title, artifact.figure?.name,
    ].filter(Boolean).join(' ')
    const reachIn = (text) => Boolean(
      text && reachCandidates.some((reach) => (
        text.includes(reach) || text.includes(reach.toUpperCase())
      )),
    )
    // 旧记录（以及回放重建出来的对象）可能根本没有 evidence_ids：
    // 但图 id 本身就是按证据编号起的（F-N1 / M-N1 = 这条证据的图和地图），
    // 从 id 反推编号，别让历史记录永远看不见图。
    const idsOf = (artifact) => {
      const declared = (artifact.evidence_ids || []).map(norm)
      if (declared.length) return declared
      const derived = String(artifact.id || '').match(/^[A-Z]-(.+)$/)
      return derived ? [norm(derived[1])] : []
    }
    const hit = []
    artifacts.forEach((artifact) => {
      const ids = idsOf(artifact)
      if (ids.some((id) => mine.has(id))) {
        hit.push({ artifact, byId: true })
        return
      }
      // 河网示意图是全网图、标题里写的是统计口径，不该挂到某条河的证据下面；
      // 只有"这条河自己的时序图/对比图"才按河段名归到对应证据。
      if (artifact.generated_by === 'network_context') return
      if (reachIn(labelOf(artifact))) hit.push({ artifact, byId: false })
    })
    // 有按编号精确命中的，就只显示精确的，别把同一条河的其它图糊上来
    const exact = hit.filter((x) => x.byId)
    return exact.length ? exact.map((x) => x.artifact) : hit.map((x) => x.artifact)
  }, [artifacts, current])

  // 切换引用时回到顶部
  useEffect(() => {
    scrollRef.current?.scrollTo({ top: 0 })
  }, [local])

  useEffect(() => {
    const onKey = (e) => {
      if (e.key === 'Escape') onClose?.()
      if (e.key === 'ArrowDown' || e.key === 'ArrowRight') {
        e.preventDefault()
        const i = references.findIndex((r) => r.index === local)
        if (i < references.length - 1) {
          setLocal(references[i + 1].index)
          onSelect?.(references[i + 1].index)
        }
      }
      if (e.key === 'ArrowUp' || e.key === 'ArrowLeft') {
        e.preventDefault()
        const i = references.findIndex((r) => r.index === local)
        if (i > 0) {
          setLocal(references[i - 1].index)
          onSelect?.(references[i - 1].index)
        }
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [references, local, onClose, onSelect])

  if (!current) return null

  const idxPos = references.findIndex((r) => r.index === current.index)
  // 优先高亮「支撑最终回答的整句/整段」；没有则退回关键词
  const evidence = current.evidence_sentences || []
  const terms = useMemo(() => {
    if (evidence.length) return evidence
    const base = current.terms?.length ? current.terms : []
    if (base.length) return base
    return [
      ...new Set(
        (query || '')
          .split(/[\s,，。？?、;；：:]+/)
          .filter((x) => x.length >= 2 && x.length <= 8),
      ),
    ]
  }, [current, query, evidence])

  const hasEvidence = evidence.length > 0

  return (
    <aside className="flex w-[400px] shrink-0 flex-col border-l border-slate-200 bg-slate-50">
      {/* 头部 */}
      <div className="flex shrink-0 items-center gap-2 border-b border-slate-200 px-3 py-2.5">
        <Target className="h-4 w-4 shrink-0 text-amber-600" />
        <span className="text-sm font-medium text-slate-800">引用来源</span>
        <span className="rounded bg-slate-100 px-1.5 py-0.5 font-mono text-[11px] text-slate-500">
          {idxPos + 1} / {references.length}
        </span>
        <div className="ml-auto flex items-center gap-0.5">
          <button
            disabled={idxPos <= 0}
            onClick={() => {
              const n = references[idxPos - 1]
              setLocal(n.index)
              onSelect?.(n.index)
            }}
            className="rounded p-1 text-slate-500 hover:bg-slate-100 disabled:opacity-30"
            title="上一条 (↑)"
          >
            <ChevronLeft className="h-4 w-4" />
          </button>
          <button
            disabled={idxPos >= references.length - 1}
            onClick={() => {
              const n = references[idxPos + 1]
              setLocal(n.index)
              onSelect?.(n.index)
            }}
            className="rounded p-1 text-slate-500 hover:bg-slate-100 disabled:opacity-30"
            title="下一条 (↓)"
          >
            <ChevronRight className="h-4 w-4" />
          </button>
          <button
            onClick={onClose}
            className="ml-1 rounded p-1 text-slate-500 hover:bg-slate-100"
            title="关闭 (Esc)"
          >
            <X className="h-4 w-4" />
          </button>
        </div>
      </div>

      {/* 序号快切 */}
      <div className="flex shrink-0 flex-wrap gap-1 border-b border-slate-200 px-3 py-2">
        {references.map((r) => (
          <button
            key={r.chunk_id}
            onClick={() => {
              setLocal(r.index)
              onSelect?.(r.index)
            }}
            className={`rounded px-1.5 py-0.5 font-mono text-[11px] transition ${
              r.index === current.index
                ? 'bg-teal-100 text-teal-700 ring-1 ring-inset ring-teal-400/40'
                : 'bg-slate-100 text-slate-500 hover:bg-slate-200 hover:text-slate-900'
            }`}
            title={r.doc_title}
          >
            [{r.citation_id || r.index}]
          </button>
        ))}
      </div>

      {/* 正文 */}
      <div ref={scrollRef} className="min-h-0 flex-1 overflow-y-auto px-3 py-3">
        <div className="mb-2 flex items-start gap-2">
          <span
            className="mt-0.5 shrink-0 rounded bg-amber-100 px-1.5 py-0.5 font-mono text-[11px] text-amber-700"
            title={current.citation_id && String(current.citation_id) !== String(current.index)
              ? `正文里标的是 [${current.citation_id}]` : undefined}
          >
            [{current.citation_id || current.index}]
          </span>
          <div className="min-w-0">
            <div className="flex items-center gap-1.5">
              <FileText className="h-3.5 w-3.5 shrink-0 text-slate-500" />
              <span className="text-sm font-medium leading-snug text-slate-800">
                {current.doc_title}
              </span>
            </div>
            {current.heading_path && (
              <div className="mt-1 flex items-start gap-1 text-[11px] text-slate-500">
                <MapPin className="mt-0.5 h-3 w-3 shrink-0" />
                <span className="break-all">{current.heading_path}</span>
              </div>
            )}
            <div className="mt-1 flex items-center gap-2 font-mono text-[10px] text-slate-500">
              <span className="flex items-center gap-0.5">
                <Hash className="h-2.5 w-2.5" />
                {current.chunk_id}
              </span>
              <span>相似度 {current.score?.toFixed(3)}</span>
            </div>
          </div>
        </div>

        {linkedArtifacts.length > 0 && (
          <div className="mb-3 rounded-lg border border-emerald-200 bg-emerald-500/5 p-2">
            <div className="mb-1.5 flex items-center gap-1 text-[11px] font-medium text-emerald-700">
              <ImageIcon className="h-3.5 w-3.5" />
              这条证据画出来的图
              <span className="rounded bg-emerald-500/20 px-1 font-mono text-[10px]">
                {linkedArtifacts.length}
              </span>
            </div>
            <div className="space-y-2">
              {linkedArtifacts.map((artifact) => (
                <ArtifactCard key={artifact.id} artifact={artifact} />
              ))}
            </div>
            <div className="mt-1.5 flex items-center gap-1 text-[10px] text-slate-500">
              图由该条证据的工具返回自己算出，与回答里的图是同一份数据
              <button
                onClick={() => onOpenArtifact?.(linkedArtifacts[0])}
                className="ml-auto flex items-center gap-1 rounded px-1.5 py-0.5 text-emerald-600 hover:bg-emerald-500/15"
                title="在全屏里看这张图"
              >
                <Maximize2 className="h-3 w-3" />
                放大查看
              </button>
            </div>
          </div>
        )}

        {hasEvidence ? (
          <div className="mb-2 rounded-lg border border-amber-200 bg-amber-50 px-2 py-1.5">
            <div className="mb-1 flex items-center gap-1 text-[10px] text-amber-600">
              <Target className="h-2.5 w-2.5" />
              支撑该回答的证据句（已在下方高亮）
            </div>
            <ul className="space-y-0.5">
              {evidence.map((s, i) => (
                <li
                  key={i}
                  className="line-clamp-2 text-[10px] leading-relaxed text-amber-700"
                >
                  · {s}
                </li>
              ))}
            </ul>
          </div>
        ) : (
          terms.length > 0 && (
            <div className="mb-2 flex flex-wrap items-center gap-1 rounded-lg border border-amber-200 bg-amber-50 px-2 py-1.5">
              <span className="text-[10px] text-amber-600">命中关键词</span>
              {terms.slice(0, 10).map((t) => (
                <span
                  key={t}
                  className="rounded bg-amber-100 px-1 py-0.5 text-[10px] text-amber-700"
                >
                  {t}
                </span>
              ))}
            </div>
          )
        )}

        <div className="relative rounded-lg border border-slate-200 bg-white p-3">
          <div className="absolute right-2 top-1.5">
            <CopyButton text={current.text || ''} />
          </div>
          <div className="mt-3 text-[13px] leading-[1.85] text-slate-700">
            {/* 公式用 KaTeX 渲染；只有文本段参与高亮，公式内部绝不插入 <mark> */}
            <FormulaText
              text={current.text || current.snippet || ''}
              highlight={(chunk) => (
                <HighlightedText
                  text={chunk}
                  terms={terms}
                  evidenceSentences={evidence}
                />
              )}
            />
          </div>
        </div>

        {current.images?.length > 0 && (
          <div className="mt-3">
            <div className="mb-1.5 flex items-center gap-1 text-[11px] text-slate-500">
              <ImageIcon className="h-3 w-3" /> 关联图表 {current.images.length} 张
            </div>
            <div className="grid grid-cols-2 gap-2">
              {current.images.map((img) => (
                <button
                  key={img}
                  onClick={() => onOpenImage?.(imageUrl(img))}
                  className="overflow-hidden rounded border border-slate-200 hover:border-teal-400"
                  title="点击查看原图"
                >
                  <img
                    src={imageUrl(img)}
                    alt=""
                    loading="lazy"
                    className="h-24 w-full object-cover"
                  />
                </button>
              ))}
            </div>
          </div>
        )}
      </div>

      <div className="shrink-0 border-t border-slate-200 px-3 py-1.5 text-[10px] text-slate-500">
        键盘 ↑ / ↓ 切换引用 · Esc 关闭
      </div>
    </aside>
  )
}
