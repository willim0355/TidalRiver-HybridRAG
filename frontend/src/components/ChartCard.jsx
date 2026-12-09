import React, { useMemo, useState } from 'react';
import ReactECharts from 'echarts-for-react';
import { Download, Maximize2, Minimize2 } from 'lucide-react';

const PALETTE = ['#1f63c9', '#d94f4f', '#2f9e6b', '#e08b1f', '#8b5cf6', '#0ea5e9', '#c2410c', '#64748b'];

const TYPE_LABEL = {
  line: '折线图',
  spline: '平滑折线',
  bar: '柱状图',
  hbar: '条形图',
  scatter: '散点图',
  pie: '饼图',
  area: '面积图',
  heatmap: '热力图',
  boxplot: '箱线图',
};

/**
 * Renders a chart figure produced by the render_chart tool.
 * The backend builds a declarative spec; this maps it to an ECharts option.
 */
export default function ChartCard({ spec }) {
  // 在弹层里打开时直接摊开，免得用户再点一次放大
  const [expanded, setExpanded] = useState(Boolean(spec?._forceExpand));

  const figure = spec?.figure || spec;

  const option = useMemo(() => {
    try {
      return buildOption(figure);
    } catch {
      return null;
    }
  }, [figure]);

  const typeLabel = TYPE_LABEL[figure?.chart_type] || figure?.chart_type || '图表';

  const facts = useMemo(() => {
    if (!figure) return [];
    const bits = [];
    if (figure.series?.length) {
      bits.push(`${figure.series.length} 条序列`);
      const pts = figure.series.reduce(
        (sum, s) => sum + (s.values?.length || s.pairs?.length || 0),
        0,
      );
      if (pts) bits.push(`${pts} 个数据点`);
    }
    if (figure.items?.length) bits.push(`${figure.items.length} 项`);
    if (figure.points?.length && figure.xs) bits.push(`${figure.points.length} 个格子`);
    if (figure.boxes?.length) bits.push(`${figure.boxes.length} 组`);
    return bits;
  }, [figure]);

  const handleDownload = () => {
    if (!figure) return;
    const blob = new Blob([JSON.stringify(figure, null, 2)], {
      type: 'application/json;charset=utf-8',
    });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = `chart-${figure.chart_type || 'data'}.json`;
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    URL.revokeObjectURL(url);
  };

  if (!figure) return null;

  return (
    <div className="fade-in overflow-hidden rounded border border-slate-200 bg-white">
      <div className="flex items-center justify-between border-b border-slate-200/80 px-3 py-1.5">
        <span className="truncate text-[11px] text-slate-500">
          {figure.title || typeLabel}
          <span className="ml-2 rounded bg-slate-100 px-1.5 py-0.5 text-[10px] text-slate-500">
            {typeLabel}
          </span>
          {facts.length > 0 && (
            <span className="ml-2 text-slate-500">{facts.join(' · ')}</span>
          )}
        </span>
        <div className="flex shrink-0 items-center gap-1">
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
            title="下载数据"
            className="rounded p-1 text-slate-500 hover:bg-slate-100 hover:text-slate-700"
          >
            <Download size={13} />
          </button>
        </div>
      </div>

      {option ? (
        <ReactECharts
          option={option}
          style={{ height: expanded ? 620 : 320, width: '100%' }}
          opts={{ renderer: 'canvas' }}
          notMerge
        />
      ) : (
        <div className="px-3 py-6 text-center text-[12px] text-rose-600">
          图表数据无法渲染
          <pre className="mt-2 overflow-x-auto text-left text-[10px] text-slate-500">
            {JSON.stringify(figure, null, 2).slice(0, 600)}
          </pre>
        </div>
      )}
    </div>
  );
}

// ----------------------------------------------------------------------
function baseAxis(name, isCategory, categories) {
  return {
    type: isCategory ? 'category' : 'value',
    name: name || '',
    nameTextStyle: { color: '#64748b', fontSize: 10 },
    data: isCategory ? categories : undefined,
    axisLine: { lineStyle: { color: '#cbd5e1' } },
    axisLabel: { color: '#64748b', fontSize: 10, hideOverlap: true },
    splitLine: isCategory ? { show: false } : { lineStyle: { color: 'rgba(148,163,184,0.35)' } },
  };
}

function buildOption(figure) {
  if (!figure) throw new Error('no figure');

  const common = {
    backgroundColor: 'transparent',
    textStyle: { color: '#334155', fontSize: 12 },
    grid: { left: 56, right: 24, top: 36, bottom: 44, containLabel: true },
    tooltip: {
      backgroundColor: 'rgba(15,20,28,0.95)',
      borderColor: '#334155',
      textStyle: { color: '#d7dbe0', fontSize: 11 },
    },
    legend: { top: 4, right: 10, textStyle: { color: '#64748b', fontSize: 11 } },
  };

  const t = figure.chart_type;
  const categories = figure.categories || [];
  const seriesSpec = figure.series || [];
  const hasMulti = seriesSpec.length > 1;

  // ---------- pie ----------
  if (t === 'pie') {
    return {
      ...common,
      tooltip: { ...common.tooltip, trigger: 'item' },
      legend: { ...common.legend, orient: 'vertical', right: 8, top: 'middle' },
      series: [
        {
          type: 'pie',
          radius: ['38%', '66%'],
          center: ['42%', '52%'],
          itemStyle: { borderColor: '#ffffff', borderWidth: 2 },
          label: { color: '#64748b', fontSize: 10 },
          data: (figure.items || []).map((it, i) => ({
            name: it.name,
            value: it.value,
            itemStyle: { color: PALETTE[i % PALETTE.length] },
          })),
        },
      ],
    };
  }

  // ---------- heatmap ----------
  if (t === 'heatmap') {
    return {
      ...common,
      tooltip: { ...common.tooltip, position: 'top' },
      grid: { left: 70, right: 24, top: 24, bottom: 60, containLabel: true },
      xAxis: baseAxis(figure.x_name, true, figure.xs || []),
      yAxis: baseAxis(figure.y_name, true, figure.ys || []),
      visualMap: {
        min: Math.min(...(figure.points || []).map((p) => p[2])),
        max: Math.max(...(figure.points || []).map((p) => p[2])),
        calculable: true,
        orient: 'horizontal',
        left: 'center',
        bottom: 4,
        textStyle: { color: '#64748b', fontSize: 9 },
        inRange: { color: ['#e8f2ff', '#7fb4f0', '#1f63c9', '#0b3b78'] },
      },
      series: [
        {
          type: 'heatmap',
          data: figure.points || [],
          label: { show: figure.points?.length <= 60, fontSize: 9, color: '#16324f' },
        },
      ],
    };
  }

  // ---------- boxplot ----------
  if (t === 'boxplot') {
    return {
      ...common,
      xAxis: baseAxis(figure.x_name, true, figure.categories || []),
      yAxis: baseAxis(figure.y_name, false),
      series: [
        {
          type: 'boxplot',
          data: figure.boxes || [],
          itemStyle: { color: '#2f6fb5', borderColor: '#1f63c9' },
        },
      ],
    };
  }

  // ---------- scatter ----------
  if (t === 'scatter') {
    return {
      ...common,
      tooltip: { ...common.tooltip, trigger: 'item' },
      xAxis: baseAxis(figure.x_name, false),
      yAxis: baseAxis(figure.y_name, false),
      series: seriesSpec.map((s, i) => ({
        name: s.name,
        type: 'scatter',
        symbolSize: 7,
        itemStyle: { color: s.color || PALETTE[i % PALETTE.length], opacity: 0.75 },
        data: s.pairs || [],
      })),
    };
  }

  // ---------- cartesian: line / spline / area / bar / hbar ----------
  const horizontal = t === 'hbar' || figure.horizontal === true;
  const isBar = t === 'bar' || t === 'hbar';
  const isArea = t === 'area';
  const smooth = t === 'spline';

  const catAxis = baseAxis(horizontal ? figure.y_name : figure.x_name, true, categories);
  const valAxis = baseAxis(horizontal ? figure.x_name : figure.y_name, false);

  return {
    ...common,
    legend: hasMulti ? common.legend : { show: false },
    tooltip: { ...common.tooltip, trigger: 'axis', axisPointer: { type: isBar ? 'shadow' : 'line' } },
    xAxis: horizontal ? valAxis : catAxis,
    yAxis: horizontal ? catAxis : valAxis,
    dataZoom: categories.length > 60 ? [{ type: 'inside' }, { type: 'slider', height: 14, bottom: 8 }] : undefined,
    series: seriesSpec.map((s, i) => {
      const values = s.values || [];
      return {
        name: s.name,
        type: isBar ? 'bar' : 'line',
        smooth,
        showSymbol: !isBar && values.length <= 40,
        symbolSize: 4,
        stack: figure.stacked ? 'total' : undefined,
        lineStyle: { width: 1.8 },
        itemStyle: { color: s.color || PALETTE[i % PALETTE.length] },
        areaStyle: isArea ? { opacity: 0.22, color: s.color || PALETTE[i % PALETTE.length] } : undefined,
        data: values,
      };
    }),
  };
}
