import React, { useState } from 'react';
import { ChevronDown, ChevronRight, Bot, ShieldCheck } from 'lucide-react';

const CAPABILITY_STYLE = {
  inspect: 'text-teal-700 border-teal-200 bg-teal-50',
  sql: 'text-emerald-700 border-emerald-200 bg-emerald-950/40',
  shell: 'text-amber-700 border-amber-200 bg-amber-950/40',
  python: 'text-violet-700 border-violet-200 bg-violet-950/40',
};

const CAPABILITY_LABEL = {
  inspect: '只读侦察',
  sql: 'SQL 查询',
  shell: 'Shell',
  python: 'Python',
};

/** Shows one delegation to the worker subagent and the capabilities granted. */
export default function SubagentBlock({ delegation }) {
  const [open, setOpen] = useState(false);
  const { subagent = 'worker', grant = [], task = '' } = delegation || {};

  return (
    <div className="fade-in rounded border border-indigo-200 bg-indigo-50">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className="flex w-full items-start gap-2 px-2.5 py-1.5 text-left hover:bg-white/[0.03]"
      >
        <span className="mt-[3px] shrink-0 text-slate-500">
          {open ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
        </span>
        <Bot size={13} className="mt-[3px] shrink-0 text-indigo-600" />

        <span className="min-w-0 flex-1">
          <span className="text-[12px] text-indigo-700">
            派发子 agent
            <code className="ml-1.5 text-indigo-700">{subagent}</code>
          </span>

          <span className="ml-2 inline-flex flex-wrap items-center gap-1 align-middle">
            <ShieldCheck size={10} className="text-slate-500" />
            {grant.length === 0 ? (
              <span className="text-[10px] text-slate-500">(无授权能力)</span>
            ) : (
              grant.map((cap) => (
                <span
                  key={cap}
                  className={`rounded border px-1 py-[1px] text-[9.5px] ${
                    CAPABILITY_STYLE[cap] || 'text-slate-700 border-slate-200 bg-slate-100'
                  }`}
                  title={CAPABILITY_LABEL[cap] ? `${cap} — ${CAPABILITY_LABEL[cap]}` : cap}
                >
                  {cap}
                </span>
              ))
            )}
          </span>

          {task && !open && (
            <span className="mt-0.5 block truncate text-[11px] text-slate-500">{task}</span>
          )}
        </span>
      </button>

      {open && task && (
        <pre className="max-h-64 overflow-auto whitespace-pre-wrap break-words border-t border-indigo-200 px-3 py-2 text-[11.5px] leading-relaxed text-slate-500">
          {task}
        </pre>
      )}
    </div>
  );
}
