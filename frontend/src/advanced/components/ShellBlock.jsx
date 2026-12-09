import React, { useState } from 'react';
import { ChevronRight, ChevronDown, TerminalSquare, AlertTriangle } from 'lucide-react';

/** Collapsible panel showing one shell command the agent executed. */
export default function ShellBlock({ item }) {
  const [open, setOpen] = useState(false);
  const refused = Boolean(item.refused);
  const failed = !refused && item.exit_code !== 0 && item.exit_code != null;

  const accent = refused
    ? 'border-rose-700/60 bg-rose-50'
    : failed
      ? 'border-amber-700/60 bg-amber-50'
      : 'border-slate-200 bg-white';

  const labelColor = refused
    ? 'text-rose-600'
    : failed
      ? 'text-amber-700'
      : 'text-emerald-700';

  return (
    <div className={`fade-in rounded border ${accent}`}>
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className="flex w-full items-start gap-2 px-2.5 py-1.5 text-left hover:bg-white/[0.03]"
      >
        <span className="mt-[3px] shrink-0 text-slate-500">
          {open ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
        </span>
        <TerminalSquare size={13} className="mt-[3px] shrink-0 text-slate-500" />
        <code className="min-w-0 flex-1 whitespace-pre-wrap break-all text-[12px] text-slate-700">
          {item.command}
        </code>
        <span className={`shrink-0 text-[10px] ${labelColor}`}>
          {refused ? 'BLOCKED' : failed ? `exit ${item.exit_code}` : 'ok'}
          {item.duration_ms ? ` · ${item.duration_ms}ms` : ''}
        </span>
      </button>

      {open && (
        <pre className="max-h-72 overflow-auto whitespace-pre-wrap break-all border-t border-slate-200 px-3 py-2 text-[11.5px] leading-relaxed text-slate-500">
          {item.output || '(no output)'}
        </pre>
      )}

      {refused && (
        <div className="flex items-start gap-1.5 border-t border-rose-800/40 px-3 py-1.5 text-[11px] text-rose-600">
          <AlertTriangle size={12} className="mt-[2px] shrink-0" />
          <span>{item.output}</span>
        </div>
      )}
    </div>
  );
}
