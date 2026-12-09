import React, { useMemo, useState } from 'react';
import { ChevronRight, ChevronDown, ListChecks, Wrench } from 'lucide-react';

/** The agent's plan (write_todos) and tool-call trace, collapsed by default. */
export default function PlanBlock({ planText, toolCalls = [] }) {
  const [open, setOpen] = useState(true);

  const todoLines = useMemo(() => {
    if (!planText) return [];
    const text = String(planText);
    // write_todos content is usually a list already; otherwise split on newlines
    const lines = text
      .split('\n')
      .map((line) => line.replace(/^\s*[-*•]\s*/, '').trim())
      .filter(Boolean);
    return lines.slice(0, 12);
  }, [planText]);

  if (todoLines.length === 0 && toolCalls.length === 0) return null;

  return (
    <div className="fade-in rounded border border-teal-200 bg-teal-50">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className="flex w-full items-center gap-2 px-2.5 py-1.5 text-left hover:bg-white/[0.03]"
      >
        <span className="text-slate-500">
          {open ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
        </span>
        <ListChecks size={13} className="text-teal-600" />
        <span className="text-[12px] text-teal-700">
          执行计划
          {toolCalls.length > 0 && (
            <span className="ml-2 text-teal-600/70">· {toolCalls.length} 步</span>
          )}
        </span>
      </button>

      {open && (
        <div className="border-t border-teal-200 px-3 py-2">
          {todoLines.length > 0 && (
            <ul className="mb-1 space-y-1">
              {todoLines.map((line, index) => (
                <li key={index} className="flex gap-2 text-[11.5px] text-slate-500">
                  <span className="shrink-0 text-teal-600/80">{index + 1}.</span>
                  <span className="min-w-0">{line}</span>
                </li>
              ))}
            </ul>
          )}

          {toolCalls.length > 0 && (
            <div className="mt-1 space-y-1">
              {toolCalls.map((call, index) => (
                <div key={index} className="flex items-start gap-1.5 text-[11.5px] text-slate-500">
                  <Wrench size={11} className="mt-[3px] shrink-0 text-slate-500" />
                  <code className="break-all">
                    {call.name}
                    {call.args && Object.keys(call.args).length > 0
                      ? `(${JSON.stringify(call.args).slice(0, 160)})`
                      : '()'}
                  </code>
                </div>
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
