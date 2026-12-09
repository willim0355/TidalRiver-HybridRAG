import React, { useMemo, useState } from 'react';
import { Download, Maximize2, Minimize2 } from 'lucide-react';

/**
 * Renders an SVG figure produced by the draw_river_network tool.
 * The SVG comes from the backend already self-contained (no external assets).
 */
export default function FigureCard({ figure }) {
  // 在弹层里打开时直接摊开
  const [expanded, setExpanded] = useState(Boolean(figure?._forceExpand));
  const { svg, summary } = figure || {};

  const facts = useMemo(() => {
    if (!summary) return [];
    const bits = [];
    if (summary.scope === 'reaches') {
      const drawn = summary.reaches_drawn || [];
      if (drawn.length) bits.push(drawn.join(', '));
      const details = summary.reach_details || [];
      if (details.length === 1) {
        const d = details[0];
        if (d.length_km != null) bits.push(`${d.length_km} km`);
        if (d.gridpoint_count != null) bits.push(`${d.gridpoint_count} 个监测点`);
      }
      return bits;
    }
    if (summary.reach_count != null) bits.push(`${summary.reach_count} 条河段`);
    if (summary.node_count != null) bits.push(`${summary.node_count} 个节点`);
    if (summary.gridpoint_count != null) {
      bits.push(`${summary.gridpoint_count.toLocaleString('en-US')} 个监测点`);
    }
    if (summary.total_length_km != null) bits.push(`总长 ${summary.total_length_km} km`);
    return bits;
  }, [summary]);

  if (!svg) return null;

  const handleDownload = () => {
    const blob = new Blob([svg], { type: 'image/svg+xml;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = 'river_network.svg';
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    URL.revokeObjectURL(url);
  };

  return (
    <div className="fade-in overflow-hidden rounded border border-slate-200 bg-white">
      <div className="flex items-center justify-between border-b border-slate-200/80 px-3 py-1.5">
        <span className="text-[11px] text-slate-500">
          河网示意图
          {facts.length > 0 && (
            <span className="ml-2 text-slate-500">{facts.join(' · ')}</span>
          )}
        </span>
        <div className="flex items-center gap-1">
          <button
            type="button"
            onClick={() => setExpanded((v) => !v)}
            title={expanded ? '收起' : '放大'}
            className="rounded p-1 text-slate-500 hover:bg-slate-100 hover:text-slate-700"
          >
            {expanded ? <Minimize2 size={13} /> : <Maximize2 size={13} />}
          </button>
          <button
            type="button"
            onClick={handleDownload}
            title="下载 SVG"
            className="rounded p-1 text-slate-500 hover:bg-slate-100 hover:text-slate-700"
          >
            <Download size={13} />
          </button>
        </div>
      </div>

      <div
        className={`flex justify-center bg-white p-2 ${expanded ? 'overflow-auto' : ''}`}
        style={expanded ? { maxHeight: '80vh' } : undefined}
      >
        <div
          className="w-full [&>svg]:h-auto [&>svg]:w-full"
          style={expanded ? { minWidth: 900 } : undefined}
          // The SVG is generated server-side from database geometry only.
          dangerouslySetInnerHTML={{ __html: svg }}
        />
      </div>
    </div>
  );
}
