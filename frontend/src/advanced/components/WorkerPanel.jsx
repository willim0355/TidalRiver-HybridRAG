import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  Bot,
  Brain,
  Wrench,
  CheckCircle2,
  XCircle,
  ChevronDown,
  ChevronRight,
  PanelRightClose,
  PanelRightOpen,
  Inbox,
} from 'lucide-react';

/**
 * Right-hand panel showing only the worker (subagent) trace.
 *
 * Input: the flat trace array of the active answer, produced by the backend
 * trace handler. Worker events carry `delegation_id`, so they are grouped per
 * delegation ("任务 1", "任务 2", ...).
 */

const MIN_WIDTH = 280;
const MAX_WIDTH = 900;
const DEFAULT_WIDTH = 420;
const STORAGE_KEY = 'river-terminal.workerPanelWidth';

export function loadPanelWidth() {
  if (typeof localStorage === 'undefined') return DEFAULT_WIDTH;
  const raw = Number(localStorage.getItem(STORAGE_KEY));
  if (!Number.isFinite(raw)) return DEFAULT_WIDTH;
  return Math.min(MAX_WIDTH, Math.max(MIN_WIDTH, raw));
}

export function savePanelWidth(width) {
  if (typeof localStorage === 'undefined') return;
  try {
    localStorage.setItem(STORAGE_KEY, String(Math.round(width)));
  } catch {
    /* ignore */
  }
}

/**
 * Group raw trace events into delegations, each with its own step list.
 */
export function buildWorkerGroups(trace = []) {
  const groups = [];
  const byId = new Map();
  const openThinking = new Map(); // delegation_id -> thinking line

  const ensureGroup = (id, meta = {}) => {
    const key = id || `local-${groups.length}`;
    if (byId.has(key)) {
      const existing = byId.get(key);
      if (meta.task && !existing.task) existing.task = meta.task;
      if (meta.subagent && !existing.subagent) existing.subagent = meta.subagent;
      return existing;
    }
    const group = {
      id: key,
      subagent: meta.subagent || 'worker',
      task: meta.task || '',
      output: '',
      done: false,
      steps: [],
      startedAt: meta.t || null,
    };
    groups.push(group);
    byId.set(key, group);
    return group;
  };

  // Pass 1: create every group from delegation_start so tasks are named even if
  // the subagent produced no events (or the events arrive out of order).
  for (const evt of trace) {
    if (evt.type === 'delegation_start') {
      ensureGroup(evt.delegation_id, {
        subagent: evt.subagent,
        task: evt.task,
        t: evt.t,
      });
    }
  }

  // Pass 2: fill in worker steps.
  for (const evt of trace) {
    if (evt.agent !== 'worker') continue;
    const delegationId = evt.delegation_id || null;

    if (evt.type === 'thinking_start') {
      const group = ensureGroup(delegationId, {});
      const line = {
        kind: 'thinking',
        id: `wth-${evt.seq}`,
        text: '',
        done: false,
        tools: [],
      };
      group.steps.push(line);
      openThinking.set(delegationId || 'local', line);
      continue;
    }

    if (evt.type === 'thinking_token') {
      const line = openThinking.get(delegationId || 'local');
      if (line) line.text += evt.text || '';
      continue;
    }

    if (evt.type === 'thinking_end') {
      const line = openThinking.get(delegationId || 'local');
      if (line) {
        line.text = evt.text || line.text;
        line.tools = evt.tool_calls || [];
        line.done = true;
      }
      openThinking.delete(delegationId || 'local');
      continue;
    }

    if (evt.type === 'tool_start') {
      const group = ensureGroup(delegationId, {});
      group.steps.push({
        kind: 'tool',
        id: `wtl-${evt.seq}`,
        name: evt.name || '',
        args: evt.args,
        output: '',
        error: '',
        done: false,
      });
      continue;
    }

    if (evt.type === 'tool_end' || evt.type === 'tool_error') {
      const group = delegationId ? byId.get(delegationId) : null;
      if (!group) continue;
      for (let i = group.steps.length - 1; i >= 0; i -= 1) {
        const step = group.steps[i];
        if (step.kind === 'tool' && !step.done) {
          if (evt.type === 'tool_end') step.output = evt.output || '';
          else step.error = evt.error || '工具执行失败';
          step.done = true;
          break;
        }
      }
    }
  }

  // Pass 3: attach reports and completion.
  for (const evt of trace) {
    if (evt.type !== 'delegation_end') continue;
    const group = evt.delegation_id ? byId.get(evt.delegation_id) : null;
    if (group) {
      group.output = evt.output || '';
      group.done = true;
    }
  }

  return groups;
}

export default function WorkerPanel({ trace = [], onClose }) {
  const groups = useMemo(() => buildWorkerGroups(trace), [trace]);
  const [collapsed, setCollapsed] = useState(() => new Set());
  const bodyRef = useRef(null);

  // Auto-scroll to newest content while a delegation is running.
  const anyRunning = groups.some((g) => !g.done);
  useEffect(() => {
    if (!anyRunning) return;
    const node = bodyRef.current;
    if (node) node.scrollTop = node.scrollHeight;
  }, [trace, anyRunning]);

  const toggle = (id) =>
    setCollapsed((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });

  return (
    <div className="flex h-full min-w-0 flex-col bg-[#0d1117]">
      <div className="flex shrink-0 items-center justify-between border-b border-slate-200 px-3 py-2">
        <div className="flex items-center gap-1.5 text-[12px] text-slate-500">
          <Bot size={13} className="text-indigo-600" />
          子 Agent 追踪
          {groups.length > 0 && (
            <span className="text-slate-500">({groups.length})</span>
          )}
        </div>
        {onClose && (
          <button
            type="button"
            onClick={onClose}
            title="收起面板"
            className="rounded p-1 text-slate-500 hover:bg-slate-100 hover:text-slate-700"
          >
            <PanelRightClose size={14} />
          </button>
        )}
      </div>

      <div ref={bodyRef} className="min-h-0 flex-1 overflow-y-auto px-2 py-2">
        {groups.length === 0 ? (
          <div className="mt-10 flex flex-col items-center gap-2 px-4 text-center text-[11.5px] text-slate-500">
            <Inbox size={22} className="text-slate-300" />
            还没有子 Agent 活动
            <span className="text-[10.5px] leading-relaxed text-slate-300">
              当主 Agent 派发任务给子 Agent 时，
              这里的思考过程、工具调用和最终报告会实时出现。
            </span>
          </div>
        ) : (
          groups.map((group, index) => (
            <Group
              key={group.id}
              group={group}
              index={index}
              collapsed={collapsed.has(group.id)}
              onToggle={() => toggle(group.id)}
            />
          ))
        )}
      </div>
    </div>
  );
}

// ----------------------------------------------------------------------
function Group({ group, index, collapsed, onToggle }) {
  const toolCount = group.steps.filter((s) => s.kind === 'tool').length;
  const thinkCount = group.steps.filter((s) => s.kind === 'thinking').length;

  return (
    <div className="mb-2 overflow-hidden rounded border border-indigo-200 bg-indigo-950/10">
      <button
        type="button"
        onClick={onToggle}
        className="flex w-full items-start gap-1.5 px-2 py-1.5 text-left hover:bg-white/[0.03]"
      >
        <span className="mt-[3px] shrink-0 text-slate-500">
          {collapsed ? <ChevronRight size={12} /> : <ChevronDown size={12} />}
        </span>
        <span className="min-w-0 flex-1">
          <span className="flex items-center gap-1.5">
            <span className="text-[11.5px] text-indigo-700">任务 {index + 1}</span>
            <code className="text-[10px] text-indigo-600">{group.subagent}</code>
            {group.done ? (
              <CheckCircle2 size={10} className="text-emerald-600" />
            ) : (
              <span className="flex items-center gap-1 text-[9.5px] text-amber-600">
                <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-amber-500" />
                运行中
              </span>
            )}
          </span>
          <span className="mt-0.5 block truncate text-[10.5px] text-slate-500">
            {tips(group.task) || '(无任务描述)'}
          </span>
          <span className="mt-0.5 block text-[9.5px] text-slate-500">
            {thinkCount} 次思考 · {toolCount} 次工具调用
          </span>
        </span>
      </button>

      {!collapsed && (
        <div className="border-t border-indigo-200 px-2 py-1.5">
          {group.steps.map((step) => (
            <Step key={step.id} step={step} />
          ))}

          {group.output && (
            <div className="mt-1.5 rounded border border-slate-200 bg-white">
              <div className="border-b border-slate-200 px-2 py-1 text-[9.5px] uppercase tracking-wide text-slate-500">
                子 agent 报告
              </div>
              <pre className="max-h-64 overflow-auto whitespace-pre-wrap break-words px-2 py-1.5 text-[11px] leading-relaxed text-slate-700">
                {group.output}
              </pre>
            </div>
          )}
        </div>
      )}
    </div>
  );
}

function Step({ step }) {
  const [open, setOpen] = useState(false);

  if (step.kind === 'note') {
    return (
      <div className="mb-1 text-[10.5px] text-slate-500">{step.text}</div>
    );
  }

  if (step.kind === 'thinking') {
    const text = (step.text || '').trim();
    const preview = text.length > 90 ? `${text.slice(0, 90)}…` : text;
    return (
      <div className="mb-1 rounded border border-slate-200 bg-white">
        <button
          type="button"
          onClick={() => setOpen((v) => !v)}
          className="flex w-full items-start gap-1.5 px-2 py-1 text-left hover:bg-white/[0.03]"
        >
          <span className="mt-[3px] shrink-0 text-slate-500">
            {open ? <ChevronDown size={11} /> : <ChevronRight size={11} />}
          </span>
          <Brain size={11} className="mt-[3px] shrink-0 text-fuchsia-400" />
          <span className="min-w-0 flex-1">
            <span className="text-[10.5px] text-slate-500">思考</span>
            {!open && preview && (
              <span className="mt-0.5 block truncate text-[10.5px] text-slate-500">
                {preview}
              </span>
            )}
            {!open && !preview && (
              <span className="mt-0.5 block text-[10px] text-slate-500">思考中…</span>
            )}
          </span>
        </button>
        {open && (
          <pre className="max-h-56 overflow-auto whitespace-pre-wrap break-words border-t border-slate-200 px-2 py-1.5 text-[10.5px] leading-relaxed text-slate-700">
            {text || '(空)'}
          </pre>
        )}
      </div>
    );
  }

  // tool
  const failed = Boolean(step.error);
  return (
    <div
      className={`mb-1 rounded border ${
        failed ? 'border-rose-200 bg-rose-50' : 'border-slate-200 bg-white'
      }`}
    >
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className="flex w-full items-start gap-1.5 px-2 py-1 text-left hover:bg-white/[0.03]"
      >
        <span className="mt-[3px] shrink-0 text-slate-500">
          {open ? <ChevronDown size={11} /> : <ChevronRight size={11} />}
        </span>
        <Wrench size={11} className="mt-[3px] shrink-0 text-teal-600" />
        <code className="shrink-0 text-[10.5px] text-teal-700">{step.name}</code>
        <span className="min-w-0 flex-1 truncate text-[10px] text-slate-500">
          {compactArgs(step.args)}
        </span>
        <span className="shrink-0">
          {failed ? (
            <XCircle size={10} className="text-rose-600" />
          ) : step.done ? (
            <CheckCircle2 size={10} className="text-emerald-600" />
          ) : (
            <span className="text-[9px] text-slate-500">…</span>
          )}
        </span>
      </button>

      {open && (
        <div className="border-t border-slate-200 px-2 py-1.5">
          <div className="mb-0.5 text-[9px] uppercase tracking-wide text-slate-500">参数</div>
          <pre className="mb-1.5 max-h-32 overflow-auto whitespace-pre-wrap break-all text-[10px] text-slate-500">
            {pretty(step.args)}
          </pre>
          <div className="mb-0.5 text-[9px] uppercase tracking-wide text-slate-500">输出</div>
          <pre
            className={`max-h-56 overflow-auto whitespace-pre-wrap break-all text-[10px] ${
              failed ? 'text-rose-600' : 'text-slate-500'
            }`}
          >
            {step.error || step.output || '(无输出)'}
          </pre>
        </div>
      )}
    </div>
  );
}

// ----------------------------------------------------------------------
function tips(text) {
  const lines = String(text || '')
    .split('\n')
    .map((l) => l.trim())
    .filter((l) => l && !/^(GRANT|授予能力|DENY|禁止)\s*[:：]/i.test(l));
  const first = lines[0] || '';
  return first.replace(/^(TASK|任务)\s*[:：]\s*/i, '');
}

function compactArgs(args) {
  if (args == null) return '';
  try {
    if (typeof args === 'object' && args.action) {
      const params = args.params;
      let extra = '';
      if (typeof params === 'string') {
        try {
          const parsed = JSON.parse(params);
          extra = parsed.name || parsed.sql || parsed.view || parsed.command || '';
        } catch {
          extra = params;
        }
      }
      return `${args.action}${extra ? ` · ${String(extra).replace(/\s+/g, ' ').slice(0, 60)}` : ''}`;
    }
    return JSON.stringify(args).replace(/\s+/g, ' ').slice(0, 70);
  } catch {
    return String(args).slice(0, 70);
  }
}

function pretty(args) {
  if (args == null) return '';
  if (typeof args === 'string') return args;
  try {
    return JSON.stringify(args, null, 2);
  } catch {
    return String(args);
  }
}

// ----------------------------------------------------------------------
export function ResizeHandle({ onDrag, onDoubleClick }) {
  const dragging = useRef(false);

  useEffect(() => {
    const move = (e) => {
      if (!dragging.current || !onDrag) return;
      onDrag(e);
    };
    const up = () => {
      dragging.current = false;
      document.body.style.cursor = '';
      document.body.style.userSelect = '';
    };
    window.addEventListener('mousemove', move);
    window.addEventListener('mouseup', up);
    return () => {
      window.removeEventListener('mousemove', move);
      window.removeEventListener('mouseup', up);
    };
  }, [onDrag]);

  return (
    <div
      role="separator"
      aria-orientation="vertical"
      title="拖动调整宽度，双击复位"
      onMouseDown={(e) => {
        e.preventDefault();
        dragging.current = true;
        document.body.style.cursor = 'col-resize';
        document.body.style.userSelect = 'none';
      }}
      onDoubleClick={onDoubleClick}
      className="group relative w-1 shrink-0 cursor-col-resize bg-slate-100 transition-colors hover:bg-indigo-600"
    >
      <div className="absolute left-1/2 top-1/2 h-8 w-[2px] -translate-x-1/2 -translate-y-1/2 rounded bg-slate-300 group-hover:bg-indigo-500" />
    </div>
  );
}

export function CollapsedHandle({ onOpen }) {
  return (
    <button
      type="button"
      onClick={onOpen}
      title="展开子 Agent 追踪"
      className="flex h-full w-9 shrink-0 flex-col items-center gap-2 border-l border-slate-200 bg-[#0d1117] pt-3 text-slate-500 hover:bg-slate-100 hover:text-indigo-700"
    >
      <PanelRightOpen size={14} />
      <Bot size={13} />
      <span className="mt-1 text-[10px] text-slate-500 [writing-mode:vertical-rl]">
        子 Agent
      </span>
    </button>
  );
}

export { DEFAULT_WIDTH, MIN_WIDTH, MAX_WIDTH };
