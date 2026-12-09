import React, { useMemo, useState } from 'react';
import {
  ChevronDown,
  ChevronRight,
  Brain,
  Wrench,
  Bot,
  Send,
  CheckCircle2,
  XCircle,
  ArrowRightLeft,
} from 'lucide-react';

/**
 * Execution timeline: every thinking block, tool call, delegation and subagent
 * step, in the order they happened, grouped by agent.
 *
 * Events arrive already ordered (they carry a monotonic `seq`); this component
 * turns the flat stream into nested groups.
 */

const AGENT_META = {
  main: { label: '主 Agent', color: 'text-emerald-600', ring: 'border-emerald-200', bg: 'bg-emerald-950/20' },
  worker: { label: '子 Agent', color: 'text-indigo-600', ring: 'border-indigo-800/60', bg: 'bg-indigo-50' },
};

/** Build a nested view from the flat event list. */
export function buildTimeline(events = []) {
  const lines = [];
  // open thinking block per agent
  const openThinking = {};
  // open delegation stack
  const delegations = [];

  const push = (line) => {
    const container = delegations.length ? delegations[delegations.length - 1].children : lines;
    container.push(line);
  };

  for (const evt of events) {
    const agent = evt.agent || 'main';
    const depth = evt.depth || 0;

    switch (evt.type) {
      case 'thinking_start': {
        const line = {
          kind: 'thinking',
          id: `th-${evt.seq}`,
          agent,
          depth,
          text: '',
          toolCalls: [],
          done: false,
        };
        openThinking[agent] = line;
        push(line);
        break;
      }

      case 'thinking_token': {
        const line = openThinking[agent];
        if (line) line.text += evt.text || '';
        break;
      }

      case 'thinking_end': {
        const line = openThinking[agent];
        if (line) {
          line.text = evt.text || line.text;
          line.toolCalls = evt.tool_calls || [];
          line.usage = evt.usage || {};
          line.done = true;
        }
        delete openThinking[agent];
        break;
      }

      case 'tool_start': {
        push({
          kind: 'tool',
          id: `tl-${evt.seq}`,
          agent,
          depth,
          name: evt.name || '',
          args: evt.args,
          output: '',
          done: false,
          error: '',
        });
        break;
      }

      case 'tool_end': {
        const line = findLastTool(events, evt, delegations, lines);
        if (line) {
          line.output = evt.output || '';
          line.done = true;
        }
        break;
      }

      case 'tool_error': {
        const line = findLastTool(events, evt, delegations, lines);
        if (line) {
          line.error = evt.error || '工具执行失败';
          line.done = true;
        }
        break;
      }

      case 'delegation_start': {
        const line = {
          kind: 'delegation',
          id: `dg-${evt.seq}`,
          agent,
          depth,
          subagent: evt.subagent || 'worker',
          task: evt.task || '',
          children: [],
          done: false,
          output: '',
        };
        push(line);
        delegations.push(line);
        break;
      }

      case 'delegation_end': {
        const open = delegations.pop();
        if (open) {
          open.output = evt.output || '';
          open.done = true;
        }
        break;
      }

      default:
        break;
    }
  }

  return lines;
}

/** Attach tool_end/tool_error output to the most recent matching tool line. */
function findLastTool(_events, evt, delegations, lines) {
  const container = delegations.length ? delegations[delegations.length - 1].children : lines;
  for (let i = container.length - 1; i >= 0; i -= 1) {
    const line = container[i];
    if (line.kind === 'tool' && !line.done && line.agent === (evt.agent || 'main')) {
      return line;
    }
  }
  // fall back to any incomplete tool line
  for (let i = container.length - 1; i >= 0; i -= 1) {
    if (container[i].kind === 'tool' && !container[i].done) return container[i];
  }
  return null;
}

export default function Timeline({ events = [], collapsed: collapsedProp }) {
  const lines = useMemo(() => buildTimeline(events), [events]);

  // Which lines the user has explicitly expanded / collapsed.
  // Default behaviour: everything collapsed EXCEPT the line currently running.
  const [overrides, setOverrides] = useState({});

  // The single in-flight line (thinking, tool or delegation) - always shown open.
  const activeId = useMemo(() => findActiveLineId(lines), [lines]);

  const isOpen = (line) => {
    const key = expandKey(line);
    if (key in overrides) return overrides[key];
    if (line.id === activeId) return true;
    return Boolean(collapsedProp === false);
  };

  const toggle = (line) => {
    const key = expandKey(line);
    setOverrides((prev) => ({ ...prev, [key]: !isOpen(line) }));
  };

  const expandAll = () => {
    const next = {};
    walkLines(lines, (line) => {
      next[expandKey(line)] = true;
    });
    setOverrides(next);
  };

  const collapseAll = () => {
    const next = {};
    walkLines(lines, (line) => {
      next[expandKey(line)] = false;
    });
    setOverrides(next);
  };

  if (lines.length === 0) return null;

  return (
    <div className="space-y-1.5">
      <div className="mb-1 flex items-center justify-end gap-2 px-0.5">
        <button
          type="button"
          onClick={expandAll}
          className="text-[10px] text-slate-500 hover:text-slate-500"
        >
          展开全部
        </button>
        <span className="text-slate-800">|</span>
        <button
          type="button"
          onClick={collapseAll}
          className="text-[10px] text-slate-500 hover:text-slate-500"
        >
          收起全部
        </button>
      </div>

      {lines.map((line) => (
        <Line
          key={line.id}
          line={line}
          open={isOpen(line)}
          onToggle={() => toggle(line)}
          isOpen={isOpen}
          onToggleChild={toggle}
          activeId={activeId}
        />
      ))}
    </div>
  );
}

/** Stable key for expand/collapse overrides. */
function expandKey(line) {
  return line.id;
}

/** Depth-first walk including delegation children. */
function walkLines(lines, visit) {
  for (const line of lines) {
    visit(line);
    if (line.children?.length) walkLines(line.children, visit);
  }
}

/**
 * Find the id of the line that is currently running.
 *
 * Preference order matters: an unfinished *thinking* or *tool* line is a real
 * in-flight action, while an unfinished delegation is just a wrapper that stays
 * open until its subagent returns. Picking the wrapper would expand every child
 * along with it, so innermost running steps win.
 */
function findActiveLineId(lines) {
  const running = [];
  const visit = (line) => {
    if (line.kind === 'thinking' && !line.done) running.push(line);
    else if (line.kind === 'tool' && !line.done) running.push(line);
    if (line.children?.length) line.children.forEach(visit);
  };
  lines.forEach(visit);
  return running.length ? running[running.length - 1].id : null;
}

// ----------------------------------------------------------------------
function Line({ line, open, onToggle, isOpen, onToggleChild, activeId }) {
  if (line.kind === 'thinking') {
    return <ThinkingLine line={line} open={open} onToggle={onToggle} />;
  }
  if (line.kind === 'tool') {
    return <ToolLine line={line} open={open} onToggle={onToggle} />;
  }
  if (line.kind === 'delegation') {
    return (
      <DelegationLine
        line={line}
        open={open}
        onToggle={onToggle}
        isOpen={isOpen}
        onToggleChild={onToggleChild}
        activeId={activeId}
      />
    );
  }
  return null;
}

function AgentTag({ agent }) {
  const meta = AGENT_META[agent] || AGENT_META.main;
  return (
    <span className={`shrink-0 rounded border px-1 py-[1px] text-[9px] ${meta.color} ${meta.ring}`}>
      {meta.label}
    </span>
  );
}

function ThinkingLine({ line, open, onToggle }) {
  const text = (line.text || '').trim();
  const preview = text.length > 110 ? `${text.slice(0, 110)}…` : text;

  return (
    <div className={`rounded border ${AGENT_META[line.agent]?.ring || 'border-slate-200'} bg-white`}>
      <button
        type="button"
        onClick={onToggle}
        className="flex w-full items-start gap-2 px-2.5 py-1.5 text-left hover:bg-white/[0.03]"
      >
        <span className="mt-[3px] shrink-0 text-slate-500">
          {open ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
        </span>
        <Brain size={12} className="mt-[3px] shrink-0 text-fuchsia-400" />
        <AgentTag agent={line.agent} />
        <span className="min-w-0 flex-1">
          <span className="text-[11.5px] text-slate-500">
            思考
            {!line.done && (
              <span className="ml-1.5 inline-flex items-center gap-1 text-[10px] text-amber-600">
                <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-amber-500" />
                进行中
              </span>
            )}
          </span>
          {line.toolCalls?.length > 0 && (
            <span className="ml-1.5 text-[10px] text-slate-500">
              → {line.toolCalls.map((c) => c.name).join(', ')}
            </span>
          )}
          {!open && preview && (
            <span className="mt-0.5 block truncate text-[11.5px] text-slate-500">{preview}</span>
          )}
          {!open && !preview && !line.done && (
            <span className="mt-0.5 block text-[11px] text-slate-500">思考中…</span>
          )}
        </span>
      </button>

      {open && (
        <pre className="max-h-80 overflow-auto whitespace-pre-wrap break-words border-t border-slate-200 px-3 py-2 text-[11.5px] leading-relaxed text-slate-700">
          {text || '(空)'}
        </pre>
      )}
    </div>
  );
}

function ToolLine({ line, open, onToggle }) {
  const failed = Boolean(line.error);
  const argsText = formatArgs(line.args);

  return (
    <div
      className={`rounded border ${
        failed ? 'border-rose-200 bg-rose-50' : 'border-slate-200 bg-white'
      }`}
    >
      <button
        type="button"
        onClick={onToggle}
        className="flex w-full items-start gap-2 px-2.5 py-1.5 text-left hover:bg-white/[0.03]"
      >
        <span className="mt-[3px] shrink-0 text-slate-500">
          {open ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
        </span>
        <Wrench size={12} className="mt-[3px] shrink-0 text-teal-600" />
        <AgentTag agent={line.agent} />
        <code className="shrink-0 text-[11.5px] text-teal-700">{line.name}</code>
        <span className="min-w-0 flex-1 truncate text-[11px] text-slate-500">{argsText}</span>
        <span className="shrink-0">
          {failed ? (
            <XCircle size={12} className="text-rose-600" />
          ) : line.done ? (
            <CheckCircle2 size={12} className="text-emerald-600" />
          ) : (
            <span className="text-[10px] text-slate-500">…</span>
          )}
        </span>
      </button>

      {open && (
        <div className="border-t border-slate-200 px-3 py-2">
          {argsText && (
            <>
              <div className="mb-1 text-[10px] uppercase tracking-wide text-slate-500">参数</div>
              <pre className="mb-2 max-h-40 overflow-auto whitespace-pre-wrap break-all text-[11px] text-slate-500">
                {argsText}
              </pre>
            </>
          )}
          <div className="mb-1 text-[10px] uppercase tracking-wide text-slate-500">输出</div>
          <pre
            className={`max-h-72 overflow-auto whitespace-pre-wrap break-all text-[11px] ${
              failed ? 'text-rose-600' : 'text-slate-500'
            }`}
          >
            {line.error || line.output || '(无输出)'}
          </pre>
        </div>
      )}
    </div>
  );
}

function DelegationLine({ line, open, onToggle, isOpen, onToggleChild, activeId }) {
  const steps = line.children?.length || 0;

  return (
    <div className="rounded border border-indigo-900/60 bg-indigo-950/15">
      <button
        type="button"
        onClick={onToggle}
        className="flex w-full items-start gap-2 px-2.5 py-1.5 text-left hover:bg-white/[0.03]"
      >
        <span className="mt-[3px] shrink-0 text-slate-500">
          {open ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
        </span>
        <Send size={12} className="mt-[3px] shrink-0 text-indigo-600" />
        <AgentTag agent={line.agent} />
        <span className="text-[11.5px] text-indigo-700">
          派发 <code className="text-indigo-700">{line.subagent}</code>
        </span>
        <span className="min-w-0 flex-1 truncate text-[11px] text-slate-500">
          {firstMeaningfulLine(line.task)}
        </span>
        <span className="shrink-0 text-[10px] text-slate-500">
          {line.done ? `${steps} 步` : '运行中…'}
        </span>
      </button>

      {open && (
        <div className="border-t border-indigo-200 px-3 py-2">
          {line.task && (
            <>
              <div className="mb-1 text-[10px] uppercase tracking-wide text-slate-500">任务内容</div>
              <pre className="mb-2 max-h-40 overflow-auto whitespace-pre-wrap break-words text-[11px] text-slate-500">
                {line.task}
              </pre>
            </>
          )}

          {line.children?.length > 0 && (
            <>
              <div className="mb-1 flex items-center gap-1 text-[10px] uppercase tracking-wide text-slate-500">
                <ArrowRightLeft size={9} /> 子 agent 执行过程
              </div>
              <div className="space-y-1 border-l border-indigo-200 pl-2">
                {line.children.map((child) => (
                  <Line
                    key={child.id}
                    line={child}
                    open={isOpen(child)}
                    onToggle={() => onToggleChild(child)}
                    isOpen={isOpen}
                    onToggleChild={onToggleChild}
                    activeId={activeId}
                  />
                ))}
              </div>
            </>
          )}

          {line.done && line.output && (
            <>
              <div className="mb-1 mt-2 text-[10px] uppercase tracking-wide text-slate-500">
                子 agent 报告
              </div>
              <pre className="max-h-72 overflow-auto whitespace-pre-wrap break-words text-[11.5px] leading-relaxed text-slate-700">
                {line.output}
              </pre>
            </>
          )}
        </div>
      )}
    </div>
  );
}

// ----------------------------------------------------------------------
function formatArgs(args) {
  if (args == null) return '';
  if (typeof args === 'string') return args.replace(/\s+/g, ' ').slice(0, 160);
  try {
    return JSON.stringify(args).slice(0, 160);
  } catch {
    return String(args).slice(0, 160);
  }
}

function firstMeaningfulLine(text) {
  const lines = String(text || '')
    .split('\n')
    .map((l) => l.trim())
    .filter((l) => l && !/^(GRANT|授予能力|DENY|禁止)\s*[:：]/i.test(l));
  const picked = lines[0] || '';
  return picked.replace(/^(TASK|任务)\s*[:：]\s*/i, '').slice(0, 100);
}
