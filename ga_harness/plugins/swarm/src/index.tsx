import { createRef, memo, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type RefObject } from 'react';
import {
  CHAT_VIEW, ProcessLog, T, ViewPanel, confirmDialog, defineReact, errorText, host, pages, useHostMeta, useHostSelector, useMessageWindow, useViews, views,
  type HostMeta, type HostState, type Message, type MessageWindowPosition, type PluginAPI,
} from '@gah/sdk';

type ThreadSlot = {
  thread: string; title: string; session: string; status: string;
  runs: number; error?: string; started?: number | null; finished?: number | null;
};
type Member = {
  name: string; role: string; summary: string; model?: string | null; model_key?: string | null;
  effort?: string | null; sop_file?: string; notes_file?: string;
  session?: string | null; runs?: number; error?: string;
  status: string; running_threads: number; pending: number; threads: ThreadSlot[]; last_thread?: string | null;
};

function memberSession(m: Member): { session: string; title: string; thread: string; status: string; runs: number; error: string } | null {
  const slots = m.threads || [];
  if (m.session) {
    const slot = slots.find(t => t.session === m.session) || slots[0];
    return {
      session: m.session,
      thread: slot?.thread || m.last_thread || 'main',
      title: slot?.title || m.last_thread || '',
      status: m.status,
      runs: m.runs ?? slot?.runs ?? 0,
      error: m.error || slot?.error || '',
    };
  }
  const picked = slots.find(t => t.status === 'running' || t.status === 'starting')
    || slots.find(t => t.thread === m.last_thread)
    || slots[slots.length - 1];
  if (!picked?.session) return null;
  return {
    session: picked.session,
    thread: picked.thread,
    title: picked.title || picked.thread,
    status: picked.status,
    runs: picked.runs,
    error: picked.error || '',
  };
}
type ThreadStatus = 'todo' | 'in_progress' | 'waiting' | 'blocked' | 'done';
type ChecklistItem = { id: string; text: string; done: boolean };
type ThreadMember = {
  name: string; role: string; status: string; session: string;
  runs: number; error?: string; pending?: number;
};
type ThreadLastMessage = {
  id: number; from: string; to: string; text: string; kind: string; created: number;
};
type ThreadInfo = {
  id: string; title: string; created: number; updated: number; peer_hops: number; escalated?: boolean;
  status?: ThreadStatus; waiting_on?: string; resume_when?: string; note?: string; checklist?: ChecklistItem[]; completed_at?: number | null; explicit_status?: boolean;
  members?: ThreadMember[]; pipeline?: string[]; current_owner?: string | null;
  running_count?: number; error_count?: number;
  message_count?: number; last_message?: ThreadLastMessage | null;
};
type FeedMessage = {
  id: number; thread: string; from: string; to: string; text: string;
  kind: 'message' | 'report' | 'question' | 'answer' | 'system' | 'schedule' | 'reflect';
  created: number; from_session?: string; to_session?: string;
};
type Question = {
  id: string; question: string; options: string[]; status: 'pending' | 'answered' | 'dismissed' | 'resolved';
  answer?: string | null; created: number; answered_at?: number | null;
};
type Schedule = {
  target?: string; thread?: string;
  id: string; title: string; prompt: string; interval_seconds: number;
  enabled: boolean; created: number; next_run?: number | null; last_run?: number | null; runs: number;
};
type Reflection = {
  id: string; title: string; status: string; interval: number; once?: boolean;
  triggers: number; target?: string; thread?: string; instruction?: string;
  created?: number; expires?: number | null; triggered?: number; error?: string;
};
type View = {
  id: string; me: string; my_thread?: string | null; enabled: boolean; paused: boolean; workspace: string;
  boss: { session: string; status: string; runs: number; error?: string; pending: number };
  members: Member[]; threads: ThreadInfo[]; messages: FeedMessage[]; total_messages: number;
  questions: Question[]; schedules: Schedule[]; reflections?: Reflection[];
};
type SwarmState = {
  enabled: string[]; members: Record<string, { swarm: string; name: string; thread?: string }>;
  current?: string; view?: View | null; running?: number; running_workers?: number; persistence_error?: string | null;
};
type ModelRow = {
  key?: string | null; name: string; model?: string | null;
  provider?: string | null; provider_id?: string | null;
};

// Same model names exist under several providers (failover groups, relays);
// a flat list shows indistinguishable duplicates, so group by provider.
function groupModels(rows: ModelRow[]): Array<{ label: string; rows: ModelRow[] }> {
  const groups = new Map<string, { label: string; rows: ModelRow[] }>();
  const seen = new Set<string>();
  for (const r of rows) {
    const value = r.key || r.name;
    if (seen.has(value)) continue;
    seen.add(value);
    const id = r.provider_id || r.provider || '';
    let g = groups.get(id);
    if (!g) groups.set(id, g = { label: r.provider || '', rows: [] });
    g.rows.push(r);
  }
  return [...groups.values()];
}
type AgentRow = { name: string; model: string; available: boolean; models: string[] };
type AcpChoice = { value: string; name: string };
type AcpOption = { id?: string; current?: string; label?: string; options?: AcpChoice[] };
type AcpOptions = { model?: AcpOption; effort?: AcpOption; stale?: string };
type AcpOptionsEntry = { status: 'loading' | 'ready' | 'error'; data?: AcpOptions; error?: string };
type Catalog = { models: ModelRow[]; efforts?: string[]; acp_agents?: AgentRow[] };
const DEFAULT_EFFORTS = ['low', 'medium', 'high', 'xhigh', 'max'];

function splitAcpModel(value?: string | null): { agent: string; subModel: string } | null {
  if (!value || !value.toLowerCase().startsWith('acp:')) return null;
  const rest = value.slice(4);
  const colon = rest.indexOf(':');
  const agent = (colon < 0 ? rest : rest.slice(0, colon)).trim().toLowerCase();
  if (!agent) return null;
  const subModel = colon < 0 ? '' : rest.slice(colon + 1).trim();
  return { agent, subModel };
}

const acpOptionCache = new Map<string, AcpOptions>();
const acpOptionFlights = new Map<string, Promise<AcpOptions>>();
function fetchAcpOptions(api: PluginAPI, agent: string, refresh = false): Promise<AcpOptions> {
  if (!refresh) {
    const cached = acpOptionCache.get(agent);
    if (cached) return Promise.resolve(cached);
    const pending = acpOptionFlights.get(agent);
    if (pending) return pending;
  }
  const url = `/api/p/acp-agents/options?agent=${encodeURIComponent(agent)}${refresh ? '&refresh=1' : ''}`;
  const req = api.host.get<AcpOptions>(url).then(
    data => {
      acpOptionCache.set(agent, data);
      if (acpOptionFlights.get(agent) === req) acpOptionFlights.delete(agent);
      return data;
    },
    err => {
      if (acpOptionFlights.get(agent) === req) acpOptionFlights.delete(agent);
      throw err;
    },
  );
  acpOptionFlights.set(agent, req);
  return req;
}

const SwarmIcon = () => (
  <svg className="gah-sw-icon" viewBox="0 0 16 16" width="14" height="14" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="1.4">
    <circle cx="8" cy="3.2" r="1.7" /><circle cx="3.2" cy="12" r="1.7" /><circle cx="12.8" cy="12" r="1.7" />
    <path d="M7 4.7 4.2 10.4M9 4.7l2.8 5.7M4.9 12h6.2" strokeLinecap="round" />
  </svg>
);
const CheckIcon = () => (
  <svg className="gah-menu-check" viewBox="0 0 16 16" width="14" height="14" aria-hidden="true">
    <path d="m3.5 8.5 3 3 6-7" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
  </svg>
);
const PauseIcon = () => (
  <svg className="gah-sw-btn-ico" viewBox="0 0 16 16" width="13" height="13" aria-hidden="true" fill="currentColor">
    <rect x="3.5" y="3" width="3" height="10" rx="1" /><rect x="9.5" y="3" width="3" height="10" rx="1" />
  </svg>
);
const PlayIcon = () => (
  <svg className="gah-sw-btn-ico" viewBox="0 0 16 16" width="13" height="13" aria-hidden="true" fill="currentColor">
    <path d="M4.5 3.3a.8.8 0 0 1 1.2-.68l7.3 4.7a.8.8 0 0 1 0 1.36l-7.3 4.7a.8.8 0 0 1-1.2-.68V3.3Z" />
  </svg>
);
const JumpIcon = () => (
  <svg className="gah-sw-btn-ico" viewBox="0 0 16 16" width="12" height="12" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round">
    <path d="M6 3.5h6.5V10M12.5 3.5 5 11" />
  </svg>
);
const BackIcon = () => (
  <svg className="gah-sw-btn-ico" viewBox="0 0 16 16" width="13" height="13" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round">
    <path d="M9.5 3.5 5 8l4.5 4.5" />
  </svg>
);
const SystemDotIcon = () => (
  <svg className="gah-sw-sys-ico" viewBox="0 0 16 16" width="13" height="13" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round">
    <circle cx="8" cy="8" r="5.5" />
    <path d="M8 5.5v2.6l1.7 1.1" />
  </svg>
);
const TrashIcon = () => (
  <svg className="gah-sw-btn-ico" viewBox="0 0 16 16" width="13" height="13" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round">
    <path d="M2.5 4.2h11M6 4.2V2.8a.8.8 0 0 1 .8-.8h2.4a.8.8 0 0 1 .8.8v1.4M12 4.2l-.6 8.6a1.2 1.2 0 0 1-1.2 1.1H5.8a1.2 1.2 0 0 1-1.2-1.1L4 4.2" />
  </svg>
);
const ResetIcon = () => (
  <svg className="gah-sw-btn-ico" viewBox="0 0 16 16" width="13" height="13" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="1.45" strokeLinecap="round" strokeLinejoin="round">
    <path d="M13 8a5 5 0 1 1-1.46-3.54" />
    <path d="M13 3.2v2.9h-2.9" />
  </svg>
);
const StopIcon = () => (
  <svg className="gah-sw-btn-ico" viewBox="0 0 16 16" width="11" height="11" aria-hidden="true" fill="currentColor">
    <rect x="3.5" y="3.5" width="9" height="9" rx="1.5" />
  </svg>
);
const CaretIcon = () => (
  <svg className="gah-sw-caret" viewBox="0 0 10 10" width="9" height="9" aria-hidden="true">
    <path d="M2 3.5l3 3 3-3" stroke="currentColor" strokeWidth="1.4" fill="none" strokeLinecap="round" />
  </svg>
);
const CollapsePaneIcon = () => (
  <svg className="gah-sw-btn-ico" viewBox="0 0 16 16" width="14" height="14" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round">
    <rect x="2.2" y="2.8" width="11.6" height="10.4" rx="2" />
    <path d="M9.6 2.8v10.4M6.2 6.4 7.8 8l-1.6 1.6" />
  </svg>
);

const SwarmMarkdown = memo(function SwarmMarkdown({ text, className = '' }: { text: string; className?: string }) {
  const ref = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const node = ref.current;
    if (!node) return;
    if (typeof window !== 'undefined' && window.GAHOutput?.setMarkdown) {
      window.GAHOutput.setMarkdown(node, text);
    } else {
      node.textContent = text;
    }
  }, [text]);
  return <div ref={ref} className={`${className} md`.trim()} />;
});

const FOLD_HEIGHT = 200;

const FeedBody = memo(function FeedBody({ text, expanded, onToggle }: {
  text: string; expanded: boolean; onToggle: () => void;
}) {
  const wrapRef = useRef<HTMLDivElement>(null);
  const [overflows, setOverflows] = useState<boolean | null>(null);

  useLayoutEffect(() => {
    const body = wrapRef.current?.firstElementChild;
    if (!body) return;
    // Observe the full Markdown body, even while its parent clips it. Reading
    // scrollHeight after each Markdown write forces a layout per message.
    const ro = new ResizeObserver(([entry]) => setOverflows(entry.contentRect.height > FOLD_HEIGHT + 24));
    ro.observe(body);
    return () => ro.disconnect();
  }, []);

  const collapsed = overflows !== false && !expanded;
  return (
    <div className={`gah-sw-msg-body-wrap${collapsed ? ' is-collapsed' : ''}`}>
      <div ref={wrapRef} className="gah-sw-msg-clip">
        <SwarmMarkdown text={text} className="gah-sw-msg-body" />
      </div>
      {overflows ? (
        <button
          type="button"
          className="gah-sw-fold-btn"
          aria-expanded={expanded}
          onClick={onToggle}
        >
          {expanded ? T('收起', 'Show less') : T('展开全文', 'Show more')}
        </button>
      ) : null}
    </div>
  );
});

const STATUS_LABEL: Record<string, [string, string]> = {
  running: ['运行中', 'Running'],
  starting: ['启动中', 'Starting'],
  queued: ['排队中', 'Queued'],
  recovering: ['重试中', 'Retrying'],
  idle: ['空闲', 'Idle'],
  error: ['出错', 'Error'],
};
const REFLECT_STATUS_LABEL: Record<string, [string, string]> = {
  starting: ['启动中', 'Starting'],
  sleeping: ['守望中', 'Watching'],
  pending: ['已触发', 'Triggered'],
  submitting: ['唤醒中', 'Waking'],
  waiting: ['处理中', 'Handling'],
  callback: ['回调中', 'Callback'],
  done: ['已完成', 'Done'],
  stopped: ['已停止', 'Stopped'],
  error: ['出错', 'Error'],
  interrupted: ['已中断', 'Interrupted'],
};
const reflectStatusText = (s?: string) => {
  const pair = REFLECT_STATUS_LABEL[s || 'sleeping'];
  return pair ? T(pair[0], pair[1]) : (s || '');
};
const reflectDotClass = (s?: string) => {
  if (s === 'sleeping' || s === 'starting') return 'running';
  if (s === 'pending' || s === 'submitting' || s === 'waiting' || s === 'callback') return 'queued';
  if (s === 'error' || s === 'interrupted') return 'error';
  return 'idle';
};
const statusText = (s?: string) => {
  const pair = STATUS_LABEL[s || 'idle'];
  return pair ? T(pair[0], pair[1]) : (s || '');
};
const actorLabel = (name: string) => {
  if (name === 'boss') return T('老板', 'Boss');
  if (name === 'user') return T('你', 'You');
  if (name === 'system') return T('系统', 'System');
  return name;
};
const actorTone = (name: string) => {
  if (name === 'boss') return 'boss';
  if (name === 'user') return 'user';
  if (name === 'system') return 'system';
  let hash = 0;
  for (let i = 0; i < name.length; i++) hash = ((hash << 5) - hash + name.charCodeAt(i)) | 0;
  return `p${Math.abs(hash) % 5}`;
};
const actorInitial = (name: string) => {
  const label = actorLabel(name).trim();
  if (!label) return '?';
  const ch = Array.from(label)[0] || '?';
  return /[a-z]/i.test(ch) ? ch.toUpperCase() : ch;
};
const fmtTime = (t: number) => {
  const d = new Date(t * 1000);
  return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}:${String(d.getSeconds()).padStart(2, '0')}`;
};
const fmtInterval = (secs: number) => {
  if (secs < 60) return `${secs}s`;
  if (secs < 3600) return `${Math.round(secs / 60)}${T('分钟', 'm')}`;
  const h = secs / 3600;
  return `${Number.isInteger(h) ? h : h.toFixed(1)}${T('小时', 'h')}`;
};
const fmtShortTime = (t?: number | null) => {
  if (!t) return '';
  const diff = Math.max(0, Math.floor(Date.now() / 1000 - t));
  if (diff < 60) return T('刚刚', 'just now');
  if (diff < 3600) return T(`${Math.floor(diff / 60)}分钟前`, `${Math.floor(diff / 60)}m ago`);
  if (diff < 86400) return T(`${Math.floor(diff / 3600)}小时前`, `${Math.floor(diff / 3600)}h ago`);
  const d = new Date(t * 1000);
  return `${String(d.getMonth() + 1).padStart(2, '0')}/${String(d.getDate()).padStart(2, '0')} ${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`;
};
const THREAD_STATUS_META: { key: ThreadStatus; label: () => string; tone: string }[] = [
  { key: 'todo', label: () => T('待处理', 'To Do'), tone: 'todo' },
  { key: 'in_progress', label: () => T('进行中', 'In Progress'), tone: 'progress' },
  { key: 'waiting', label: () => T('等外部', 'Waiting'), tone: 'waiting' },
  { key: 'blocked', label: () => T('待确认 / 异常', 'Blocked'), tone: 'blocked' },
  { key: 'done', label: () => T('已完成', 'Done'), tone: 'done' },
];
const threadStatusOf = (t: ThreadInfo): ThreadStatus => {
  if (t.status === 'todo' || t.status === 'in_progress' || t.status === 'waiting' || t.status === 'blocked' || t.status === 'done') return t.status;
  if (t.escalated || (t.error_count || 0) > 0) return 'blocked';
  return 'in_progress';
};
const waitingText = (t: ThreadInfo) => [
  t.waiting_on ? T(`在等：${t.waiting_on}`, `Waiting on: ${t.waiting_on}`) : '',
  t.resume_when ? T(`唤起条件：${t.resume_when}`, `Resume when: ${t.resume_when}`) : '',
].filter(Boolean).join(' · ');
const isBoardThread = (t: ThreadInfo) => t.id !== 'main' || Boolean(t.members?.length) || Boolean(t.explicit_status);

function renderSystemText(text: string) {
  const parts = text.split(/\s*·\s*/);
  if (parts.length > 1) {
    const main: string[] = [];
    const chips: { kind: 'model' | 'effort'; label: string }[] = [];
    for (const part of parts) {
      const mModel = part.match(/^model:\s*(.+)$/i);
      const mEffort = part.match(/^effort:\s*(.+)$/i);
      if (mModel) chips.push({ kind: 'model', label: mModel[1] });
      else if (mEffort) chips.push({ kind: 'effort', label: mEffort[1] });
      else main.push(part);
    }
    if (chips.length) {
      return (
        <>
          <span className="gah-sw-sys-main">{main.join(' · ')}</span>
          {chips.map((c, i) => (
            <span key={i} className={c.kind === 'effort' ? 'gah-sw-sys-effort' : 'gah-sw-sys-model'}>
              {c.kind === 'effort' ? T(`强度 ${c.label}`, `effort: ${c.label}`) : c.label}
            </span>
          ))}
        </>
      );
    }
  }
  return <span className="gah-sw-sys-main">{text}</span>;
}

function useSwarm(api: PluginAPI) {
  const { state } = useHostMeta();
  const [busy, setBusy] = useState(false);
  const data = (state as unknown as { swarm?: SwarmState }).swarm;
  const sid = state.session_id as string | undefined;

  const post = async <T = unknown>(path: string, body: Record<string, unknown> = {}): Promise<T | null> => {
    if (!sid) return null;
    setBusy(true);
    try {
      return await api.post<T>(path, { session_id: sid, ...body });
    } catch (error) {
      api.notice(errorText(error));
      return null;
    } finally {
      setBusy(false);
    }
  };

  const openSession = useCallback(async (targetId: string, title?: string) => {
    if (!targetId || targetId === sid) return;
    const finish = api.beginSessionSwitch({ id: targetId, title: title || targetId });
    try {
      const next = await api.host.post<HostState>('/api/sessions', { action: 'select', id: targetId });
      if (api.signal.aborted) return;
      api.setState(next, true);
      pages.home();
      views.select(CHAT_VIEW);
    } catch (error) {
      api.notice(errorText(error));
    } finally {
      finish();
    }
  }, [api, sid]);

  return { state, data, sid, busy, post, openSession };
}

function Toggle({ api }: { api: PluginAPI }) {
  const { data, sid, busy, post } = useSwarm(api);
  if (!data || !sid || data.members?.[sid]) return null;
  const on = data.enabled.includes(sid);
  return (
    <button
      type="button"
      role="menuitemcheckbox"
      className="gah-menu-item"
      aria-checked={on}
      disabled={busy}
      onClick={() => void post('toggle', { enabled: !on })}
      title={T('蜂群模式：本会话作为老板，自行招募员工、派活、定时巡检，员工之间点对点直接协作', 'Swarm mode: this session acts as Boss, hiring employees who collaborate directly')}
    >
      <SwarmIcon />
      <span>{T('蜂群模式', 'Swarm mode')}</span>
      {on ? <CheckIcon /> : null}
    </button>
  );
}

function questionPreview(text: string): string {
  return text
    .replace(/\[([^\]]+)\]\([^)]+\)/g, '$1')
    .replace(/[`*_~#>]/g, '')
    .replace(/\s+/g, ' ')
    .trim();
}

function escapeRegExp(s: string): string {
  return s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

function applyOptionToDraft(currentDraft: string, qid: string, option: string, prevPicked: string | undefined, multi: boolean): string {
  const clean = currentDraft.trim();
  if (!multi) {
    if (!clean || (prevPicked && clean === prevPicked.trim())) return option;
    if (prevPicked && clean.startsWith(prevPicked.trim())) {
      return option + clean.slice(prevPicked.trim().length);
    }
    return `${option}\n${clean}`;
  }
  const line = `#${qid}: ${option}`;
  const re = new RegExp(`^#${escapeRegExp(qid)}\\s*[:：].*$`, 'mi');
  if (!clean) return line;
  if (re.test(currentDraft)) return currentDraft.replace(re, line);
  return `${currentDraft.replace(/\s+$/, '')}\n${line}`;
}

function QuestionItem({
  q, multi, selected, picked, busy, onToggleSelect, onPickOption, onDismiss,
}: {
  q: Question;
  multi: boolean;
  selected: boolean;
  picked?: string;
  busy: boolean;
  onToggleSelect: () => void;
  onPickOption: (opt: string) => void;
  onDismiss: () => void;
}) {
  return (
    <div className={`gah-sw-qcard${selected ? ' is-selected' : ''}`} data-question={q.id}>
      {multi ? (
        <div className="gah-sw-qhead">
          <label className="gah-sw-qcheck" title={T('勾选后随下方输入框消息一并答复结单', 'Include this question when sending from the composer below')}>
            <input type="checkbox" checked={selected} disabled={busy} onChange={onToggleSelect} />
            <span className="gah-sw-qid">#{q.id}</span>
          </label>
          <span className="gah-sw-qhead-spacer" />
          <button
            type="button"
            className="gah-sw-qdismiss"
            disabled={busy}
            title={T('已在别处处理或无需回复，直接关闭（不唤醒老板）', 'Dismiss without waking the boss (already handled elsewhere)')}
            aria-label={T(`忽略请示 #${q.id}`, `Dismiss question #${q.id}`)}
            onClick={onDismiss}
          >
            {T('忽略', 'Dismiss')}
          </button>
        </div>
      ) : null}
      <SwarmMarkdown text={q.question} className="gah-sw-qtext" />
      {q.options?.length ? (
        <div className="gah-sw-qopts">
          {q.options.map((opt, idx) => {
            const active = picked === opt;
            return (
              <button
                key={idx}
                type="button"
                className={`gah-sw-opt${active ? ' is-picked' : ''}`}
                aria-pressed={active}
                disabled={busy}
                title={multi
                  ? T(`点击写入下方输入框（#${q.id}），可继续选其他问题合并回复`, `Insert into composer for #${q.id}; pick more to reply together`)
                  : T('点击填入下方输入框，可补充说明后发送', 'Insert into composer below; edit or press Enter to send')}
                onClick={() => onPickOption(opt)}
              >
                {active ? <span className="gah-sw-opt-mark" aria-hidden="true">✓</span> : null}
                <span>{opt}</span>
              </button>
            );
          })}
        </div>
      ) : null}
    </div>
  );
}

function HeaderPanel({ api }: { api: PluginAPI }) {
  const { data, sid, busy, post, openSession } = useSwarm(api);
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  const pop = useRef<HTMLDivElement>(null);
  const view = data?.view;

  useLayoutEffect(() => {
    if (!open) return;
    const fit = () => {
      const el = pop.current;
      if (!el) return;
      el.style.transform = '';
      const rect = el.getBoundingClientRect();
      const vw = document.documentElement.clientWidth || window.innerWidth;
      const pad = 12;
      let dx = 0;
      if (rect.left < pad) dx = pad - rect.left;
      else if (rect.right > vw - pad) dx = vw - pad - rect.right;
      if (dx) el.style.transform = `translateX(${Math.round(dx)}px)`;
    };
    fit();
    window.addEventListener('resize', fit);
    return () => window.removeEventListener('resize', fit);
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const down = (event: Event) => { if (!box.current?.contains(event.target as Node)) setOpen(false); };
    const key = (event: KeyboardEvent) => { if (event.key === 'Escape') setOpen(false); };
    document.addEventListener('mousedown', down);
    document.addEventListener('touchstart', down, { passive: true });
    document.addEventListener('keydown', key);
    return () => {
      document.removeEventListener('mousedown', down);
      document.removeEventListener('touchstart', down);
      document.removeEventListener('keydown', key);
    };
  }, [open]);

  useEffect(() => { setOpen(false); }, [sid]);

  if (!sid || !view) return null;

  // Inside an employee session: compact header chip to jump back to the Boss session.
  if (view.me !== 'boss') {
    return (
      <div className="gah-sw-head-group">
        <button
          type="button"
          className="gah-sw-chip member"
          onClick={() => void openSession(view.id, T('老板会话', 'Boss session'))}
          title={T('点击返回老板会话', 'Click to return to Boss session')}
        >
          <SwarmIcon />
          <span className="gah-sw-chip-label">{T(`员工 · ${view.me}`, `Employee · ${view.me}`)}</span>
          {view.my_thread && view.my_thread !== 'main' ? (
            <span className="gah-sw-chip-tag">#{view.my_thread}</span>
          ) : null}
          <span className="gah-sw-chip-back">
            <BackIcon />
            <span>{T('返回老板', 'Back to Boss')}</span>
          </span>
        </button>
      </div>
    );
  }

  if (!view.enabled) return null;

  const runningWorkers = view.members.reduce((sum, m) => sum + (m.running_threads || 0), 0);
  const anyRunning = runningWorkers > 0 || view.boss.status === 'running';
  const reflectCount = (view.reflections || []).length;
  const latest = [...(view.messages || [])].reverse().find(m => m.kind === 'message' || m.kind === 'schedule' || m.kind === 'reflect');
  const statusLabel = view.paused
    ? T('团队已暂停', 'Team paused')
    : anyRunning ? T('团队运转中', 'Team working') : T('团队待命', 'Team idle');
  const countTag = runningWorkers > 0
    ? T(`${runningWorkers}/${view.members.length} 干活中`, `${runningWorkers}/${view.members.length} active`)
    : view.members.length > 0 ? T(`${view.members.length} 人`, `${view.members.length}`) : '';
  const chipTitle = latest
    ? `${statusLabel} · ${actorLabel(latest.from)} → ${actorLabel(latest.to)}: ${latest.text.replace(/\s+/g, ' ').slice(0, 80)}`
    : statusLabel;

  return (
    <div className="gah-sw-head-group" ref={box}>
      <div className="gah-sw-anchor">
        <button
          type="button"
          className={`gah-sw-chip${anyRunning && !view.paused ? ' on' : ''}${view.paused ? ' paused' : ''}${open ? ' open' : ''}`}
          aria-expanded={open}
          aria-haspopup="dialog"
          onClick={() => setOpen(v => !v)}
          title={chipTitle}
        >
          <span className={`gah-sw-dot ${view.paused ? 'paused' : anyRunning ? 'running' : 'idle'}`} />
          <span className="gah-sw-chip-label">{statusLabel}</span>
          {countTag ? <span className="gah-sw-chip-tag">{countTag}</span> : null}
          <CaretIcon />
        </button>
        {open ? (
          <div className="gah-sw-pop" ref={pop} role="dialog" aria-label={T('蜂群团队状态', 'Swarm team status')}>
            <div className="gah-sw-pop-bar">
              <span className="gah-sw-pop-badge"><SwarmIcon />{T('蜂群团队', 'Swarm team')}</span>
              <span className="gah-sw-pop-meta">
                {T(`${view.members.length} 名员工`, `${view.members.length} member(s)`)}
                {runningWorkers > 0 ? T(` · ${runningWorkers} 干活中`, ` · ${runningWorkers} active`) : ''}
                {reflectCount > 0 ? T(` · ${reflectCount} 个监听`, ` · ${reflectCount} monitor(s)`) : ''}
                {view.total_messages > 0 ? T(` · ${view.total_messages} 条动态`, ` · ${view.total_messages} msgs`) : ''}
              </span>
            </div>
            {data?.persistence_error ? (
              <div className="gah-sw-pop-err" role="alert">
                <b>{T('状态尚未保存', 'State is not saved')}</b>
                <p>{data.persistence_error}</p>
              </div>
            ) : null}
            {latest ? (
              <div className="gah-sw-pop-latest" title={latest.text}>
                <b>{actorLabel(latest.from)} → {actorLabel(latest.to)}</b>：{latest.text.replace(/\s+/g, ' ').slice(0, 120)}
              </div>
            ) : null}
            {view.members.length ? (
              <div className="gah-sw-pop-list">
                {view.members.map(m => {
                  const info = memberSession(m);
                  return (
                    <div key={m.name} className="gah-sw-pop-member" data-member={m.name}>
                      <span className={`gah-sw-dot ${m.status}`} />
                      <span className="gah-sw-pop-mname">{m.name}</span>
                      {m.role ? <span className="gah-sw-pop-mrole">{m.role}</span> : null}
                      {m.status !== 'idle' ? <span className="gah-sw-pop-mst">{statusText(m.status)}</span> : null}
                      {info ? (
                        <button
                          type="button"
                          className="gah-sw-pop-jump"
                          title={T(`进入 ${m.name} 的会话`, `Open ${m.name}'s session`)}
                          aria-label={T(`进入 ${m.name} 的会话`, `Open ${m.name}'s session`)}
                          onClick={() => { setOpen(false); void openSession(info.session, m.name); }}
                        >
                          <JumpIcon />
                        </button>
                      ) : null}
                    </div>
                  );
                })}
              </div>
            ) : (
              <div className="gah-sw-pop-empty">{T('还没有招募员工，直接给老板下达目标即可。', 'No employees hired yet. Tell the Boss your goal to start.')}</div>
            )}
            <div className="gah-sw-pop-actions">
              <button type="button" className="primary" onClick={() => { setOpen(false); views.select(api.name); }}>
                {T('团队动态', 'Team Activity')}
              </button>
              <button type="button" disabled={busy} onClick={() => void post('pause', { paused: !view.paused })}>
                {view.paused ? T('恢复', 'Resume') : T('暂停', 'Pause')}
              </button>
            </div>
          </div>
        ) : null}
      </div>
    </div>
  );
}

function ComposerTop({ api }: { api: PluginAPI }) {
  const { data, sid, busy, post } = useSwarm(api);
  const activeView = useViews().active;
  const view = data?.view;
  const [collapsed, setCollapsed] = useState(false);
  const [unchecked, setUnchecked] = useState<Set<string>>(() => new Set());
  const [hidden, setHidden] = useState<Set<string>>(() => new Set());
  const [picked, setPicked] = useState<Record<string, string>>({});
  const draftRef = useRef('');

  useEffect(() => api.onHost<string>('composer-draft', value => {
    const next = typeof value === 'string' ? value : '';
    draftRef.current = next;
    if (!next.trim()) setPicked({});
  }), [api]);

  // Reset per-session UI state when switching sessions.
  useEffect(() => {
    setCollapsed(false);
    setUnchecked(new Set());
    setHidden(new Set());
    setPicked({});
  }, [sid]);

  const rawPending = useMemo(
    () => (sid && view && view.me === 'boss' && view.enabled && activeView === CHAT_VIEW
      ? (view.questions || []).filter(q => q.status === 'pending')
      : []),
    [sid, view, activeView],
  );
  const pendingQuestions = useMemo(
    () => rawPending.filter(q => !hidden.has(`${sid}:${q.id}`)),
    [rawPending, hidden, sid],
  );
  const selectedIds = useMemo(
    () => pendingQuestions.filter(q => !unchecked.has(`${sid}:${q.id}`)).map(q => q.id),
    [pendingQuestions, unchecked, sid],
  );

  // Drop stale hidden keys once the server snapshot confirms the question is no longer pending.
  useEffect(() => {
    if (!sid || !hidden.size) return;
    const stillPending = new Set(rawPending.map(q => `${sid}:${q.id}`));
    let changed = false;
    const next = new Set<string>();
    for (const k of hidden) {
      if (stillPending.has(k)) next.add(k);
      else changed = true;
    }
    if (changed) setHidden(next);
  }, [sid, rawPending, hidden]);

  const selectedRef = useRef<string[]>([]);
  selectedRef.current = selectedIds;
  const sidRef = useRef<string | undefined>(sid);
  sidRef.current = sid;

  // When the user sends a message from the main composer, mark all checked pending questions
  // as answered (silent=true because the main composer message already goes to the boss).
  useEffect(() => api.onHost<{ session_id?: string; text?: string }>('composer-sent', payload => {
    const curSid = sidRef.current;
    const ids = selectedRef.current;
    if (!curSid || !ids.length || payload?.session_id !== curSid) return;
    const keys = ids.map(id => `${curSid}:${id}`);
    setHidden(prev => {
      const next = new Set(prev);
      for (const k of keys) next.add(k);
      return next;
    });
    const text = (payload?.text || '').trim();
    void api.post('answer', {
      session_id: curSid,
      question_ids: ids,
      answer: text || T('(附带附件回复)', '(replied with attachments)'),
      silent: true,
    }).catch(error => {
      setHidden(prev => {
        const next = new Set(prev);
        for (const k of keys) next.delete(k);
        return next;
      });
      api.notice(errorText(error));
    });
  }), [api]);

  if (!sid || !pendingQuestions.length) return null;

  const multi = pendingQuestions.length > 1;
  const allSelected = selectedIds.length === pendingQuestions.length;

  const toggleOne = (qid: string) => {
    const k = `${sid}:${qid}`;
    setUnchecked(prev => {
      const next = new Set(prev);
      if (next.has(k)) next.delete(k);
      else next.add(k);
      return next;
    });
  };

  const toggleAll = () => {
    if (allSelected) {
      setUnchecked(new Set(pendingQuestions.map(q => `${sid}:${q.id}`)));
    } else {
      setUnchecked(new Set());
    }
  };

  const pickOption = (q: Question, opt: string) => {
    const k = `${sid}:${q.id}`;
    // Ensure the question whose option was picked is included in the reply.
    setUnchecked(prev => {
      if (!prev.has(k)) return prev;
      const next = new Set(prev);
      next.delete(k);
      return next;
    });
    const nextDraft = applyOptionToDraft(draftRef.current, q.id, opt, picked[k], multi);
    setPicked(prev => ({ ...prev, [k]: opt }));
    draftRef.current = nextDraft;
    host.emit('draft', nextDraft);
  };

  const dismissIds = async (ids: string[]) => {
    if (!ids.length) return;
    const keys = ids.map(id => `${sid}:${id}`);
    setHidden(prev => {
      const next = new Set(prev);
      for (const k of keys) next.add(k);
      return next;
    });
    const res = await post('dismiss', { question_ids: ids });
    if (!res) {
      setHidden(prev => {
        const next = new Set(prev);
        for (const k of keys) next.delete(k);
        return next;
      });
    }
  };

  const firstPreview = questionPreview(pendingQuestions[0].question);

  return (
    <div className="gah-sw-top">
      <div className={`gah-sw-qtray${collapsed ? ' is-collapsed' : ''}`}>
        <div className="gah-sw-qtray-bar">
          <button
            type="button"
            className="gah-sw-qtray-title"
            aria-expanded={!collapsed}
            onClick={() => setCollapsed(v => !v)}
          >
            <span className="gah-sw-badge warn">{T('老板请示', 'Boss asks')}</span>
            {multi ? (
              <span className="gah-sw-qcount">{T(`${pendingQuestions.length} 条待确认`, `${pendingQuestions.length} pending`)}</span>
            ) : (
              <span className="gah-sw-qid">#{pendingQuestions[0].id}</span>
            )}
            {collapsed && firstPreview ? (
              <span className="gah-sw-qpreview">{firstPreview}</span>
            ) : null}
          </button>
          <div className="gah-sw-qtray-actions">
            <button
              type="button"
              className={`gah-sw-qtray-btn${selectedIds.length ? ' is-active' : ''}`}
              disabled={busy}
              aria-pressed={selectedIds.length > 0}
              title={T('切换是否在下方发送消息时自动结单这些请示', 'Toggle auto-closing selected questions when sending below')}
              onClick={toggleAll}
            >
              {multi
                ? T(`合并答复 ${selectedIds.length}/${pendingQuestions.length}`, `Reply ${selectedIds.length}/${pendingQuestions.length}`)
                : selectedIds.length ? T('随发送结单', 'Close on send') : T('暂不结单', 'Keep open')}
            </button>
            <button
              type="button"
              className="gah-sw-qtray-btn"
              disabled={busy}
              title={T('已在别处处理或无需回复，全部关闭（不唤醒老板）', 'Dismiss all pending questions without waking the boss')}
              onClick={() => void dismissIds(pendingQuestions.map(q => q.id))}
            >
              {multi ? T('全部忽略', 'Dismiss all') : T('忽略', 'Dismiss')}
            </button>
            <button
              type="button"
              className="gah-sw-qtray-btn gah-sw-qtray-fold"
              aria-expanded={!collapsed}
              onClick={() => setCollapsed(v => !v)}
            >
              {collapsed ? T('展开', 'Expand') : T('收起', 'Collapse')}
            </button>
          </div>
        </div>

        {!collapsed ? (
          <>
            <div className="gah-sw-qlist">
              {pendingQuestions.map(q => (
                <QuestionItem
                  key={`${sid}:${q.id}`}
                  q={q}
                  multi={multi}
                  selected={!unchecked.has(`${sid}:${q.id}`)}
                  picked={picked[`${sid}:${q.id}`]}
                  busy={busy}
                  onToggleSelect={() => toggleOne(q.id)}
                  onPickOption={opt => pickOption(q, opt)}
                  onDismiss={() => void dismissIds([q.id])}
                />
              ))}
            </div>
            <div className="gah-sw-qtray-foot">
              {selectedIds.length ? (
                <span>
                  {T(
                    `点选项填入下方输入框，或直接回复并发送（将同时结单：${selectedIds.map(id => `#${id}`).join('、')}）`,
                    `Click an option to fill the composer, or reply below (will close: ${selectedIds.map(id => `#${id}`).join(', ')})`,
                  )}
                </span>
              ) : (
                <span>
                  {T(
                    '未勾选请示：下方发送为普通消息，请示会保持打开',
                    'No question selected: sending below will keep questions open',
                  )}
                </span>
              )}
            </div>
          </>
        ) : null}
      </div>
    </div>
  );
}

function BossProcessLog({ sid, messages, position }: {
  sid: string; messages: Message[]; position: RefObject<MessageWindowPosition | null>;
}) {
  const root = useRef<HTMLDivElement>(null);
  const stick = useRef(position.current?.stick ?? true);
  const { first, end, earlier, before, after } = useMessageWindow(sid, messages, root, stick, position);
  const items = messages.slice(first, end).map((message, i) => ({ message, index: first + i }));
  if (!items.length && !first) {
    return <div className="gah-sw-empty">{T('老板还没有执行记录', 'No boss execution steps yet')}</div>;
  }
  // Missing pages have no run counts. Use the absolute message number until the prefix is known.
  let run: number | null = 0;
  for (let i = 0; i < first; i++) {
    const m = messages[i];
    if (!m) { run = null; break; }
    if (m.role === 'assistant' && (m.stats?.steps ?? m.turns?.length)) run++;
  }
  return (
    <div className="gah-proc gah-sw-boss-proc" ref={root}>
      {earlier}
      {before}
      {items.map(({ message, index }) => {
        const text = message.text ?? '';
        const isUser = message.role === 'user' && (text || message.partial);
        const isRun = message.role === 'assistant' && (message.turns?.length || message.partial);
        if (isRun && run !== null) run++;
        return (
          <div key={index} className="gah-history-row" data-message-index={index}>
            {isUser ? (
              <details className="gah-proc-event">
                <summary>
                  <span className="gah-proc-event-tag">
                    {message.source === 'swarm' || text.startsWith('[Swarm]') ? T('团队唤醒', 'Team wake') : T('用户消息', 'User')}
                  </span>
                  <span className="gah-proc-event-text">{text.replace(/\s+/g, ' ').trim().slice(0, 220)}</span>
                </summary>
                <div className="gah-proc-event-body">{text}</div>
              </details>
            ) : isRun ? (
              <section className="gah-proc-run">
                <div className="gah-proc-head">
                  {message.status === 'running' ? T('老板处理中', 'Boss working') : run === null ? `${T('消息 ', 'Message ')}${index + 1}` : `${T('第 ', 'Run ')}${run}${T(' 轮', '')}`}
                  {' · '}{message.turns?.length ?? 0}{T(' 步', ' steps')}
                </div>
                <ProcessLog message={message} />
              </section>
            ) : null}
          </div>
        );
      })}
      {after}
    </div>
  );
}

const TASK_GROUP_ORDER: { key: ThreadStatus; label: () => string; tone: string }[] = [
  { key: 'blocked', label: () => T('需关注', 'Needs Attention'), tone: 'blocked' },
  { key: 'in_progress', label: () => T('进行中', 'In Progress'), tone: 'progress' },
  { key: 'waiting', label: () => T('等外部', 'Waiting'), tone: 'waiting' },
  { key: 'todo', label: () => T('待处理', 'To Do'), tone: 'todo' },
  { key: 'done', label: () => T('已完成', 'Done'), tone: 'done' },
];

// Keep a lightweight box per event so the browser can anchor the scroll
// position when older history arrives or the server's fixed-size window slides.
// Only boxes near the viewport need Markdown, controls and resize observers.
function useFeedWindow(messages: FeedMessage[]) {
  const feedRef = useRef<HTMLDivElement>(null);
  const follow = useRef(true);
  const pinnedTop = useRef(0);
  const input = useRef({ at: -Infinity, held: false });
  const setFollow = (value: boolean) => {
    follow.current = value;
    // Native anchoring preserves the reader's position in history. At the
    // tail it competes with pinning when placeholders or fold buttons resize.
    feedRef.current!.style.overflowAnchor = value ? 'none' : 'auto';
  };
  const heights = useRef(new Map<number, number>());
  const [visible, setVisible] = useState(() => new Set<number>());
  const first = messages[0]?.id;
  const last = messages.at(-1)?.id;

  useLayoutEffect(() => {
    const feed = feedRef.current!;
    const inner = feed.firstElementChild!;
    const pin = () => {
      if (!follow.current) return;
      feed.scrollTop = feed.scrollHeight;
      pinnedTop.current = feed.scrollTop;
    };
    setFollow(follow.current);
    pin();
    const resize = new ResizeObserver(pin);
    resize.observe(feed);
    resize.observe(inner);
    return () => resize.disconnect();
  }, [first, last]);

  useLayoutEffect(() => {
    const feed = feedRef.current!;
    const boxes = feed.querySelectorAll<HTMLElement>('[data-feed-id]');
    const ids = new Set(messages.map(m => m.id));
    for (const id of heights.current.keys()) if (!ids.has(id)) heights.current.delete(id);
    const observer = new IntersectionObserver(entries => {
      for (const entry of entries) {
        if (!entry.isIntersecting && entry.boundingClientRect.height && entry.target.classList.contains('gah-sw-msg')) {
          heights.current.set(Number((entry.target as HTMLElement).dataset.feedId), entry.boundingClientRect.height);
        }
      }
      setVisible(previous => {
        const next = new Set(previous);
        for (const entry of entries) {
          const id = Number((entry.target as HTMLElement).dataset.feedId);
          if (entry.isIntersecting) next.add(id);
          else next.delete(id);
        }
        for (const id of next) if (!ids.has(id)) next.delete(id);
        return next.size === previous.size && [...next].every(id => previous.has(id)) ? previous : next;
      });
    }, { root: feed, rootMargin: '540px 0px' });
    boxes.forEach(box => observer.observe(box));
    return () => observer.disconnect();
  }, [first, last, messages.length]);

  useEffect(() => {
    const feed = feedRef.current!;
    const mark = () => { input.current.at = performance.now(); };
    const press = () => { input.current.held = true; };
    // Releasing is not scrolling: a click on a fold button must not count.
    const release = () => { input.current.held = false; };
    const key = (event: KeyboardEvent) => {
      if ((event.target as HTMLElement | null)?.closest?.('input, textarea, select, [contenteditable]')) return;
      if (['ArrowUp', 'ArrowDown', 'PageUp', 'PageDown', 'Home', 'End', ' '].includes(event.key)) mark();
    };
    feed.addEventListener('wheel', mark, { passive: true });
    feed.addEventListener('touchmove', mark, { passive: true });
    feed.addEventListener('pointerdown', press);
    window.addEventListener('pointerup', release);
    window.addEventListener('pointercancel', release);
    window.addEventListener('keydown', key);
    return () => {
      feed.removeEventListener('wheel', mark);
      feed.removeEventListener('touchmove', mark);
      feed.removeEventListener('pointerdown', press);
      window.removeEventListener('pointerup', release);
      window.removeEventListener('pointercancel', release);
      window.removeEventListener('keydown', key);
    };
  }, []);

  const onScroll = () => {
    const feed = feedRef.current!;
    // A delayed scroll event from pin() can arrive after the fold controls
    // grow but before the next resize notification. The reader hasn't moved.
    if (follow.current && feed.scrollTop === pinnedTop.current) return;
    const gap = feed.scrollHeight - feed.clientHeight - feed.scrollTop;
    const atBottom = gap < 24;
    // Swapping rows for placeholders can shrink the list for one layout, and
    // the browser clamps scrollTop. Only the reader (or a long jump, such as
    // find in page) stops following; otherwise return to the tail.
    if (follow.current && !atBottom && gap < feed.clientHeight
      && !input.current.held && performance.now() - input.current.at > 500) {
      feed.scrollTop = feed.scrollHeight;
      pinnedTop.current = feed.scrollTop;
      return;
    }
    if (atBottom !== follow.current) setFollow(atBottom);
  };
  return { feedRef, follow, setFollow, visible, heights, onScroll };
}

const MessageTimeline = memo(function MessageTimeline({
  messages, openSession, showThreadChip = false, emptyTitle, emptyHint,
}: {
  messages: FeedMessage[];
  openSession: (id: string, title?: string) => Promise<void>;
  showThreadChip?: boolean;
  emptyTitle?: string;
  emptyHint?: string;
}) {
  const { feedRef, follow, setFollow, visible, heights, onScroll } = useFeedWindow(messages);
  const [expanded, setExpanded] = useState(() => new Set<number>());
  const toggle = (id: number) => {
    setFollow(false);
    setExpanded(previous => {
      const next = new Set(previous);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const kindTag = (kind: FeedMessage['kind']) => {
    switch (kind) {
      case 'report': return <span className="gah-sw-badge ok">{T('汇报', 'Report')}</span>;
      case 'question': return <span className="gah-sw-badge warn">{T('请示', 'Question')}</span>;
      case 'answer': return <span className="gah-sw-badge info">{T('答复', 'Answer')}</span>;
      case 'schedule': return <span className="gah-sw-badge info">{T('定时', 'Schedule')}</span>;
      case 'reflect': return <span className="gah-sw-badge reflect">{T('监听', 'Reflect')}</span>;
      case 'system': return <span className="gah-sw-badge muted">{T('动态', 'System')}</span>;
      default: return null;
    }
  };

  return (
    <div className="gah-sw-feed" ref={feedRef} onScroll={onScroll}>
      <div className="gah-sw-feed-inner">
        {!messages.length ? (
          <div className="gah-sw-empty">
            <b>{emptyTitle || T('暂无协作记录', 'No activity yet')}</b>
            <span>{emptyHint || T('员工之间的交接、进度回报和系统动态会实时显示在这里。', 'Handoffs, progress updates, and system events stream live here.')}</span>
          </div>
        ) : messages.map((m, index) => {
          if (!visible.has(m.id) && !(follow.current && index >= messages.length - 6)) {
            const height = heights.current.get(m.id) ?? (m.kind === 'system' ? 36 : 150);
            return <article key={m.id} data-feed-id={m.id} aria-hidden="true" style={{ height }} />;
          }
          if (m.kind === 'system') {
            return (
              <article key={m.id} data-feed-id={m.id} className="gah-sw-msg kind-system">
                <div className="gah-sw-sys-row">
                  <SystemDotIcon />
                  <div className="gah-sw-sys-content">
                    <span className="gah-sw-sys-actor">{actorLabel(m.from)}</span>
                    <span className="gah-sw-sys-sep" aria-hidden="true">·</span>
                    <div className="gah-sw-sys-text">{renderSystemText(m.text)}</div>
                    {showThreadChip && m.thread && m.thread !== 'main' ? <span className="gah-sw-thread-chip">#{m.thread}</span> : null}
                  </div>
                  <time className="gah-sw-time">{fmtTime(m.created)}</time>
                </div>
              </article>
            );
          }
          const showFromJump = Boolean(m.from_session && m.from !== 'boss' && m.from !== 'user' && m.from !== 'system');
          const showToJump = Boolean(m.to_session && m.to !== 'boss' && m.to !== 'user' && m.to !== 'system');
          return (
            <article key={m.id} data-feed-id={m.id} className={`gah-sw-msg kind-${m.kind}`}>
              <div className="gah-sw-msg-head">
                <div className="gah-sw-msg-route">
                  <span className={`gah-sw-avatar tone-${actorTone(m.from)}`} aria-hidden="true">{actorInitial(m.from)}</span>
                  <span className="gah-sw-actor from">{actorLabel(m.from)}</span>
                  <span className="gah-sw-arrow" aria-hidden="true">→</span>
                  <span className={`gah-sw-actor to tone-${actorTone(m.to)}`}>{actorLabel(m.to)}</span>
                  {kindTag(m.kind)}
                  {showThreadChip && m.thread && m.thread !== 'main' ? <span className="gah-sw-thread-chip">#{m.thread}</span> : null}
                </div>
                <div className="gah-sw-msg-meta">
                  {(showFromJump || showToJump) ? (
                    <div className="gah-sw-msg-jumps">
                      {showFromJump ? (
                        <button type="button" onClick={() => void openSession(m.from_session!, m.from)}>
                          <span>{T(`看 ${m.from}`, `Open ${m.from}`)}</span>
                          <JumpIcon />
                        </button>
                      ) : null}
                      {showToJump ? (
                        <button type="button" onClick={() => void openSession(m.to_session!, m.to)}>
                          <span>{T(`看 ${m.to}`, `Open ${m.to}`)}</span>
                          <JumpIcon />
                        </button>
                      ) : null}
                    </div>
                  ) : null}
                  <time className="gah-sw-time">{fmtTime(m.created)}</time>
                </div>
              </div>
              <FeedBody text={m.text} expanded={expanded.has(m.id)} onToggle={() => toggle(m.id)} />
            </article>
          );
        })}
      </div>
    </div>
  );
});

const THREAD_LIMIT = 200;

// The team snapshot only contains the most recent events across all threads.
// Keep the older part of this task's history while the two slices overlap.
function useThreadMessages(api: PluginAPI, view: View, thread: ThreadInfo) {
  const recent = view.messages.filter(m => m.thread === thread.id);
  const [messages, setMessages] = useState(recent);
  const count = Math.min(thread.message_count ?? THREAD_LIMIT, THREAD_LIMIT);
  const latest = recent.at(-1)?.id ?? thread.last_message?.id;

  useEffect(() => {
    if (recent.length >= count) {
      setMessages(recent);
      return;
    }
    const last = messages.at(-1)?.id;
    const overlap = recent.findIndex(m => m.id === last);
    if (overlap >= 0) {
      const merged = messages.concat(recent.slice(overlap + 1));
      if (merged.length >= count) {
        setMessages(merged.slice(-count));
        return;
      }
    } else if (last != null && last === latest && messages.length >= count) {
      // Older entries may age out of the server's rolling log.
      setMessages(messages.slice(-count));
      return;
    }

    let alive = true;
    api.post<{ messages?: FeedMessage[] }>('thread_messages', {
      session_id: view.id, thread: thread.id, limit: THREAD_LIMIT,
    }).then(res => {
      if (alive && Array.isArray(res?.messages)) setMessages(res.messages);
    }).catch(() => {
      if (alive) setMessages(recent);
    });
    return () => { alive = false; };
  }, [api, view.id, thread.id, count, latest]);

  return messages;
}

function TaskDetailPane({
  thread, view, busy, api, post, openSession, onMobileBack, onCollapse,
}: {
  thread: ThreadInfo; view: View; busy: boolean; api: PluginAPI;
  post: <T = unknown>(path: string, body?: Record<string, unknown>) => Promise<T | null>;
  openSession: (id: string, title?: string) => Promise<void>;
  onMobileBack: () => void;
  onCollapse: () => void;
}) {
  const status = threadStatusOf(thread);
  const [note, setNote] = useState(thread.note || '');
  const [newItem, setNewItem] = useState('');
  const [showAddCheck, setShowAddCheck] = useState(false);
  const messages = useThreadMessages(api, view, thread);

  useEffect(() => { setNote(thread.note || ''); }, [thread.note]);

  const members = thread.members || [];
  const memberMap = new Map(members.map(m => [m.name, m]));
  const chain = (thread.pipeline?.length ? thread.pipeline : members.map(m => m.name)).filter(n => memberMap.has(n));
  const ownerIdx = thread.current_owner ? chain.indexOf(thread.current_owner) : chain.length - 1;
  const checklist = thread.checklist || [];
  const checkDone = checklist.filter(i => i.done).length;
  const checkPct = checklist.length ? Math.round((checkDone / checklist.length) * 100) : 0;
  const running = (thread.running_count || 0) > 0;
  const noteDirty = note.trim() !== (thread.note || '').trim();

  const submitCheckItem = async () => {
    const clean = newItem.trim();
    if (!clean) return;
    const res = await post('thread', { action: 'update', thread: thread.id, add_item: clean });
    if (res) setNewItem('');
  };

  return (
    <div className="gah-sw-detail" data-detail-thread={thread.id}>
      <div className="gah-sw-detail-head">
        <div className="gah-sw-detail-top">
          <div className="gah-sw-detail-title-wrap">
            <button type="button" className="gah-sw-mobile-back" onClick={onMobileBack}>
              <BackIcon />
              <span>{T('任务', 'Tasks')}</span>
            </button>
            <h3 className="gah-sw-detail-title">{thread.title || thread.id}</h3>
            {running ? (
              <span className="gah-sw-kcard-live"><span className="gah-sw-dot running" />{T(`${thread.running_count} 运行中`, `${thread.running_count} active`)}</span>
            ) : status === 'blocked' ? (
              <span className="gah-sw-kcard-alert">{T('需关注', 'Needs attention')}</span>
            ) : null}
            {status === 'waiting' && waitingText(thread) ? <small>{waitingText(thread)}</small> : null}
          </div>
          <div className="gah-sw-detail-actions">
            <select
              className="gah-sw-detail-status"
              value={status}
              disabled={busy}
              aria-label={T('任务状态', 'Task status')}
              onChange={e => void post('thread', { action: 'update', thread: thread.id, status: e.target.value })}
            >
              {THREAD_STATUS_META.map(col => (
                <option key={col.key} value={col.key}>{col.label()}</option>
              ))}
            </select>
            {status === 'todo' ? (
              <button
                type="button"
                className="gah-sw-kcard-act primary"
                disabled={busy}
                onClick={() => void post('thread', { action: 'dispatch', thread: thread.id, to: 'boss' })}
              >
                {T('派给老板', 'Dispatch')}
              </button>
            ) : status === 'blocked' ? (
              <>
                <button
                  type="button"
                  className="gah-sw-kcard-act warn"
                  disabled={busy}
                  onClick={() => void post('thread', { action: 'dispatch', thread: thread.id, to: 'boss' })}
                >
                  {T('唤醒处理', 'Unblock')}
                </button>
                <button
                  type="button"
                  className="gah-sw-kcard-act"
                  disabled={busy}
                  onClick={() => void post('thread', { action: 'update', thread: thread.id, status: 'done' })}
                >
                  {T('标记完成', 'Done')}
                </button>
              </>
            ) : status === 'in_progress' ? (
              <button
                type="button"
                className="gah-sw-kcard-act"
                disabled={busy}
                onClick={() => void post('thread', { action: 'update', thread: thread.id, status: 'done' })}
              >
                {T('标记完成', 'Done')}
              </button>
            ) : (
              <button
                type="button"
                className="gah-sw-kcard-act"
                disabled={busy}
                onClick={() => void post('thread', { action: 'update', thread: thread.id, status: 'in_progress' })}
              >
                {status === 'waiting' ? T('恢复推进', 'Resume') : T('重开', 'Reopen')}
              </button>
            )}
            <button
              type="button"
              className="gah-sw-collapse-btn"
              title={T('收起右侧详情，展开任务看板', 'Collapse detail pane to Kanban board')}
              aria-label={T('收起右侧详情，展开任务看板', 'Collapse detail pane to Kanban board')}
              onClick={onCollapse}
            >
              <CollapsePaneIcon />
              <span>{T('看板', 'Board')}</span>
            </button>
          </div>
        </div>

        <div className="gah-sw-detail-note-row">
          <input
            type="text"
            className="gah-sw-detail-note-input"
            value={note}
            disabled={busy}
            onChange={e => setNote(e.target.value)}
            onKeyDown={e => {
              if (e.key === 'Enter' && noteDirty && !e.nativeEvent.isComposing) {
                e.preventDefault();
                void post('thread', { action: 'update', thread: thread.id, note });
              }
            }}
            placeholder={T('点击补充任务目标、交付结论或阻塞原因…', 'Add task summary, deliverable, or blocker…')}
          />
          {noteDirty ? (
            <button
              type="button"
              className="gah-sw-kcard-act primary"
              disabled={busy}
              onClick={() => void post('thread', { action: 'update', thread: thread.id, note })}
            >
              {T('保存', 'Save')}
            </button>
          ) : null}
        </div>

        <div className="gah-sw-detail-subbar">
          {chain.length > 0 ? (
            <div className="gah-sw-pipeline" aria-label={T('交接链路', 'Handoff pipeline')}>
              {chain.map((name, idx) => {
                const m = memberMap.get(name)!;
                const isRunning = m.status === 'running' || m.status === 'starting';
                const isErr = m.status === 'error';
                const isPassed = status === 'done' || (!isRunning && !isErr && ownerIdx >= 0 && idx < ownerIdx);
                const isCurrent = name === thread.current_owner && status !== 'done';
                return (
                  <span key={name} className="gah-sw-pipe-seg">
                    {idx > 0 ? <span className="gah-sw-pipe-arrow" aria-hidden="true">→</span> : null}
                    <button
                      type="button"
                      className={`gah-sw-pipe-node${isRunning ? ' is-running' : isErr ? ' is-error' : isPassed ? ' is-passed' : isCurrent ? ' is-current' : ''}`}
                      title={T(`进入 ${name} 的会话`, `Open ${name}'s session`)}
                      onClick={() => void openSession(m.session, `${name} · ${thread.title || thread.id}`)}
                    >
                      {isPassed ? <span className="gah-sw-pipe-check" aria-hidden="true">✓</span> : <span className={`gah-sw-dot ${m.status}`} />}
                      <span>{name}</span>
                      <JumpIcon />
                    </button>
                  </span>
                );
              })}
            </div>
          ) : (
            <span className="gah-sw-detail-muted">{T('尚未指派员工', 'No employee assigned yet')}</span>
          )}
          <div className="gah-sw-detail-stats">
            {!checklist.length && !showAddCheck ? (
              <button type="button" className="gah-sw-link-btn" onClick={() => setShowAddCheck(true)}>
                {T('+ 验收清单', '+ Checklist')}
              </button>
            ) : null}
            <span>{T(`${thread.message_count ?? messages.length} 条协作`, `${thread.message_count ?? messages.length} msgs`)}</span>
            {thread.completed_at || thread.updated ? <span>{fmtShortTime(thread.completed_at || thread.updated)}</span> : null}
          </div>
        </div>

        {(checklist.length > 0 || showAddCheck) ? (
          <div className="gah-sw-detail-check">
            {checklist.length > 0 ? (
              <>
                <div className="gah-sw-kcard-prog">
                  <span className="gah-sw-detail-check-lbl">{T('验收进度', 'Checklist')}</span>
                  <div className="gah-sw-kcard-prog-track">
                    <div className={`gah-sw-kcard-prog-fill${checkDone === checklist.length ? ' full' : ''}`} style={{ width: `${checkPct}%` }} />
                  </div>
                  <span className="gah-sw-kcard-prog-num">{checkDone}/{checklist.length}</span>
                </div>
                <ul className="gah-sw-checklist compact">
                  {checklist.map(item => (
                    <li key={item.id} className={item.done ? 'is-done' : ''}>
                      <label>
                        <input
                          type="checkbox"
                          checked={item.done}
                          disabled={busy}
                          onChange={() => void post('thread', { action: 'update', thread: thread.id, toggle_item: item.id })}
                        />
                        <span>{item.text}</span>
                      </label>
                      <button
                        type="button"
                        className="gah-sw-check-del"
                        aria-label={T('删除项', 'Remove item')}
                        disabled={busy}
                        onClick={() => void post('thread', { action: 'update', thread: thread.id, remove_item: item.id })}
                      >
                        ×
                      </button>
                    </li>
                  ))}
                </ul>
              </>
            ) : null}
            <div className="gah-sw-check-add">
              <input
                type="text"
                value={newItem}
                disabled={busy}
                onChange={e => setNewItem(e.target.value)}
                onKeyDown={e => {
                  if (e.key === 'Enter' && !e.nativeEvent.isComposing) { e.preventDefault(); void submitCheckItem(); }
                  if (e.key === 'Escape' && !checklist.length) setShowAddCheck(false);
                }}
                placeholder={T('+ 添加子步骤或验收项，回车保存…', '+ Add checklist item, press Enter…')}
              />
            </div>
          </div>
        ) : null}
      </div>

      <div className="gah-sw-detail-feed">
        <MessageTimeline
          messages={messages}
          openSession={openSession}
          emptyTitle={T('该任务还没有协作记录', 'No activity on this task yet')}
          emptyHint={T('点击右上角「派给老板」即可立即唤醒团队开始推进。', 'Click Dispatch above to wake the Boss and start working on this task.')}
        />
      </div>
    </div>
  );
}

function TasksWorkspace({
  view, busy, api, post, openSession, creating, onCreatingChange,
}: {
  view: View; busy: boolean; api: PluginAPI;
  post: <T = unknown>(path: string, body?: Record<string, unknown>) => Promise<T | null>;
  openSession: (id: string, title?: string) => Promise<void>;
  creating: boolean;
  onCreatingChange: (next: boolean) => void;
}) {
  const boardThreads = useMemo(() => (view.threads || []).filter(isBoardThread), [view.threads]);
  const [optimistic, setOptimistic] = useState<Record<string, ThreadStatus>>({});
  useEffect(() => { setOptimistic({}); }, [view.threads]);

  const grouped = useMemo(() => {
    const map: Record<ThreadStatus, ThreadInfo[]> = { blocked: [], in_progress: [], waiting: [], todo: [], done: [] };
    for (const t of boardThreads) {
      const st = optimistic[t.id] || threadStatusOf(t);
      map[st].push(t);
    }
    map.done.sort((a, b) => (b.completed_at || b.updated || 0) - (a.completed_at || a.updated || 0));
    return map;
  }, [boardThreads, optimistic]);

  const defaultSelected = useMemo(() => {
    const first = grouped.blocked[0] || grouped.in_progress[0] || grouped.waiting[0] || grouped.todo[0] || grouped.done[0];
    return first ? first.id : 'all';
  }, [grouped]);

  const [selectedId, setSelectedId] = useState<string>(() => defaultSelected);
  const [detailOpen, setDetailOpen] = useState<boolean>(true);
  const [mobileDetail, setMobileDetail] = useState(false);
  const [doneCollapsed, setDoneCollapsed] = useState(false);
  const [draggingId, setDraggingId] = useState<string | null>(null);
  const [dragOverCol, setDragOverCol] = useState<ThreadStatus | null>(null);
  const [newTitle, setNewTitle] = useState('');
  const [newNote, setNewNote] = useState('');
  const [newTarget, setNewTarget] = useState('boss');

  useEffect(() => {
    if (selectedId !== 'all' && !boardThreads.some(t => t.id === selectedId)) {
      setSelectedId(defaultSelected);
    }
  }, [boardThreads, selectedId, defaultSelected]);

  const selected = useMemo(
    () => (selectedId === 'all' ? null : boardThreads.find(t => t.id === selectedId) || null),
    [boardThreads, selectedId],
  );

  const selectTask = (id: string) => {
    setSelectedId(id);
    setDetailOpen(true);
    setMobileDetail(true);
  };

  const moveThread = async (tid: string, nextStatus: ThreadStatus) => {
    const cur = boardThreads.find(t => t.id === tid);
    if (!cur) return;
    const prevStatus = optimistic[tid] || threadStatusOf(cur);
    if (prevStatus === nextStatus) return;
    setOptimistic(prev => ({ ...prev, [tid]: nextStatus }));
    const res = await post('thread', { action: 'update', thread: tid, status: nextStatus });
    if (!res) {
      setOptimistic(prev => {
        const copy = { ...prev };
        delete copy[tid];
        return copy;
      });
    }
  };

  const createTask = async () => {
    const title = newTitle.trim();
    if (!title) return;
    const slug = `task-${Date.now().toString(36).slice(-5)}`;
    const dispatch = newTarget !== 'none';
    const res = await post<{ thread?: ThreadInfo }>('thread', {
      action: 'update',
      thread: slug,
      title,
      status: dispatch ? 'in_progress' : 'todo',
      note: newNote.trim(),
      dispatch,
      ...(dispatch ? { to: newTarget } : {}),
    });
    if (res) {
      setNewTitle('');
      setNewNote('');
      onCreatingChange(false);
      setSelectedId(res.thread?.id || slug);
      setDetailOpen(true);
      setMobileDetail(true);
    }
  };

  const createBar = creating ? (
    <div className="gah-sw-board-create gah-sw-split-create">
      <input
        type="text"
        autoFocus
        value={newTitle}
        disabled={busy}
        onChange={e => setNewTitle(e.target.value)}
        onKeyDown={e => {
          if (e.key === 'Enter' && !e.nativeEvent.isComposing) { e.preventDefault(); void createTask(); }
          if (e.key === 'Escape') onCreatingChange(false);
        }}
        placeholder={T('任务标题（例如：12-15 直播高光精剪）', 'Task title…')}
      />
      <input
        type="text"
        value={newNote}
        disabled={busy}
        onChange={e => setNewNote(e.target.value)}
        onKeyDown={e => { if (e.key === 'Enter' && !e.nativeEvent.isComposing) { e.preventDefault(); void createTask(); } }}
        placeholder={T('要求或验收标准（可选）', 'Brief / acceptance criteria (optional)')}
      />
      <select
        value={newTarget}
        disabled={busy}
        aria-label={T('派工方式', 'Dispatch mode')}
        onChange={e => setNewTarget(e.target.value)}
      >
        <option value="boss">{T('立即派给老板', 'Dispatch to Boss')}</option>
        <option value="none">{T('仅加待处理', 'Backlog only')}</option>
        {view.members.map(m => (
          <option key={m.name} value={m.name}>{T(`直派 ${m.name}`, `Assign ${m.name}`)}</option>
        ))}
      </select>
      <button type="button" className="primary" disabled={busy || !newTitle.trim()} onClick={() => void createTask()}>
        {newTarget === 'none' ? T('添加', 'Add') : T('创建并开工', 'Create & Run')}
      </button>
      <button type="button" className="gah-sw-create-cancel" onClick={() => onCreatingChange(false)}>
        {T('取消', 'Cancel')}
      </button>
    </div>
  ) : null;

  // Collapsed right pane -> expands smoothly into full-width Kanban board; clicking any card re-opens split detail.
  if (!detailOpen) {
    return (
      <div className="gah-sw-board-wrap">
        <div className="gah-sw-board-topbar">
          <span className="gah-sw-board-hint">
            {T('拖拽卡片可切换状态，点击任意卡片展开右侧实时协作详情', 'Drag cards across columns; click any card to open its live collaboration detail')}
          </span>
          <div className="gah-sw-board-topacts">
            <button type="button" className="gah-sw-kcard-act" onClick={() => selectTask('all')}>
              {T(`全部动态 (${view.messages.length})`, `All activity (${view.messages.length})`)}
            </button>
            <button type="button" className="gah-sw-kcard-act" onClick={() => setDetailOpen(true)}>
              {T('展开分栏', 'Split view')}
            </button>
          </div>
        </div>
        {createBar}
        {!boardThreads.length && !creating ? (
          <div className="gah-sw-empty">
            <b>{T('暂无项目任务', 'No tasks yet')}</b>
            <span>{T('给老板下达目标后，每条工作线会自动生成任务卡片；也可以点右上角「+ 新建任务」直接立项派工。', 'Each task thread delegated by the Boss appears here automatically.')}</span>
          </div>
        ) : (
          <div className="gah-sw-board-cols">
            {THREAD_STATUS_META.map(col => {
              const list = grouped[col.key];
              const isOver = dragOverCol === col.key && draggingId !== null;
              return (
                <section
                  key={col.key}
                  className={`gah-sw-col col-${col.tone}${isOver ? ' is-drop-target' : ''}`}
                  data-column={col.key}
                  onDragOver={e => {
                    e.preventDefault();
                    e.dataTransfer.dropEffect = 'move';
                    if (dragOverCol !== col.key) setDragOverCol(col.key);
                  }}
                  onDragLeave={e => {
                    if (!e.currentTarget.contains(e.relatedTarget as Node) && dragOverCol === col.key) {
                      setDragOverCol(null);
                    }
                  }}
                  onDrop={e => {
                    e.preventDefault();
                    const tid = e.dataTransfer.getData('text/plain') || draggingId;
                    setDraggingId(null);
                    setDragOverCol(null);
                    if (tid) void moveThread(tid, col.key);
                  }}
                >
                  <header className="gah-sw-col-head">
                    <span className={`gah-sw-col-dot col-${col.tone}`} />
                    <span className="gah-sw-col-title">{col.label()}</span>
                    <span className="gah-sw-col-count">{list.length}</span>
                    {col.key === 'todo' ? (
                      <button
                        type="button"
                        className="gah-sw-col-add"
                        title={T('新建任务', 'New task')}
                        aria-label={T('新建任务', 'New task')}
                        onClick={() => onCreatingChange(!creating)}
                      >
                        +
                      </button>
                    ) : null}
                  </header>
                  <div className="gah-sw-col-list">
                    {!list.length ? (
                      <div className="gah-sw-col-empty">{isOver ? T('松手移入此列', 'Drop here') : T('暂无任务', 'No tasks')}</div>
                    ) : list.map(t => {
                      const running = (t.running_count || 0) > 0;
                      const errored = (t.error_count || 0) > 0 || Boolean(t.escalated);
                      const members = t.members || [];
                      const memberMap = new Map(members.map(m => [m.name, m]));
                      const chain = (t.pipeline?.length ? t.pipeline : members.map(m => m.name)).filter(n => memberMap.has(n));
                      const ownerIdx = t.current_owner ? chain.indexOf(t.current_owner) : chain.length - 1;
                      const checklist = t.checklist || [];
                      const checkDone = checklist.filter(i => i.done).length;
                      const checkPct = checklist.length ? Math.round((checkDone / checklist.length) * 100) : 0;
                      const lm = t.last_message;
                      const bodyText = t.note?.trim() || (lm ? `${actorLabel(lm.from)} → ${actorLabel(lm.to)}：${lm.text.replace(/\s+/g, ' ')}` : '');
                      return (
                        <article
                          key={t.id}
                          draggable={!busy}
                          className={`gah-sw-kcard${running ? ' is-running' : ''}${errored && col.key !== 'done' ? ' is-error' : ''}${col.key === 'done' ? ' is-done' : ''}${draggingId === t.id ? ' is-dragging' : ''}`}
                          data-thread={t.id}
                          onDragStart={e => {
                            e.dataTransfer.setData('text/plain', t.id);
                            e.dataTransfer.effectAllowed = 'move';
                            setDraggingId(t.id);
                          }}
                          onDragEnd={() => { setDraggingId(null); setDragOverCol(null); }}
                          onClick={() => selectTask(t.id)}
                        >
                          <div className="gah-sw-kcard-head">
                            <strong className="gah-sw-kcard-title">{t.title || t.id}</strong>
                            {running ? (
                              <span className="gah-sw-kcard-live"><span className="gah-sw-dot running" />{T('运行中', 'Live')}</span>
                            ) : errored && col.key !== 'done' ? (
                              <span className="gah-sw-kcard-alert">{T('需处理', 'Alert')}</span>
                            ) : null}
                          </div>
                          {col.key === 'waiting' && waitingText(t) ? <p className="gah-sw-kcard-summary" title={waitingText(t)}>{waitingText(t)}</p> : null}
                          {bodyText ? <p className="gah-sw-kcard-summary" title={bodyText}>{bodyText}</p> : null}
                          {checklist.length > 0 ? (
                            <div className="gah-sw-kcard-prog">
                              <div className="gah-sw-kcard-prog-track">
                                <div className={`gah-sw-kcard-prog-fill${checkDone === checklist.length ? ' full' : ''}`} style={{ width: `${checkPct}%` }} />
                              </div>
                              <span className="gah-sw-kcard-prog-num">{checkDone}/{checklist.length}</span>
                            </div>
                          ) : null}
                          {chain.length > 0 ? (
                            <div className="gah-sw-pipeline">
                              {chain.map((name, idx) => {
                                const m = memberMap.get(name)!;
                                const isRunning = m.status === 'running' || m.status === 'starting';
                                const isErr = m.status === 'error';
                                const isPassed = col.key === 'done' || (!isRunning && !isErr && ownerIdx >= 0 && idx < ownerIdx);
                                return (
                                  <span key={name} className="gah-sw-pipe-seg">
                                    {idx > 0 ? <span className="gah-sw-pipe-arrow" aria-hidden="true">→</span> : null}
                                    <button
                                      type="button"
                                      className={`gah-sw-pipe-node${isRunning ? ' is-running' : isErr ? ' is-error' : isPassed ? ' is-passed' : ''}`}
                                      onClick={e => {
                                        e.stopPropagation();
                                        void openSession(m.session, `${name} · ${t.title || t.id}`);
                                      }}
                                    >
                                      {isPassed ? <span className="gah-sw-pipe-check" aria-hidden="true">✓</span> : <span className={`gah-sw-dot ${m.status}`} />}
                                      <span>{name}</span>
                                    </button>
                                  </span>
                                );
                              })}
                            </div>
                          ) : null}
                          <div className="gah-sw-kcard-foot">
                            <span className="gah-sw-kcard-meta">
                              {(t.message_count ?? 0) > 0 ? T(`${t.message_count} 条`, `${t.message_count} msgs`) : T('未开始', 'Not started')}
                              {t.completed_at || t.updated ? ` · ${fmtShortTime(t.completed_at || t.updated)}` : ''}
                            </span>
                            <div className="gah-sw-kcard-acts">
                              {col.key === 'todo' ? (
                                <button
                                  type="button"
                                  className="gah-sw-kcard-act primary"
                                  disabled={busy}
                                  onClick={e => {
                                    e.stopPropagation();
                                    void post('thread', { action: 'dispatch', thread: t.id, to: 'boss' });
                                  }}
                                >
                                  {T('派给老板', 'Dispatch')}
                                </button>
                              ) : col.key === 'blocked' ? (
                                <button
                                  type="button"
                                  className="gah-sw-kcard-act warn"
                                  disabled={busy}
                                  onClick={e => {
                                    e.stopPropagation();
                                    void post('thread', { action: 'dispatch', thread: t.id, to: 'boss' });
                                  }}
                                >
                                  {T('唤醒处理', 'Unblock')}
                                </button>
                              ) : col.key === 'in_progress' ? (
                                <button
                                  type="button"
                                  className="gah-sw-kcard-act"
                                  disabled={busy}
                                  onClick={e => {
                                    e.stopPropagation();
                                    void moveThread(t.id, 'done');
                                  }}
                                >
                                  {T('标记完成', 'Done')}
                                </button>
                              ) : (
                                <button
                                  type="button"
                                  className="gah-sw-kcard-act"
                                  disabled={busy}
                                  onClick={e => {
                                    e.stopPropagation();
                                    void moveThread(t.id, 'in_progress');
                                  }}
                                >
                                  {col.key === 'waiting' ? T('恢复推进', 'Resume') : T('重开', 'Reopen')}
                                </button>
                              )}
                            </div>
                          </div>
                        </article>
                      );
                    })}
                  </div>
                </section>
              );
            })}
          </div>
        )}
      </div>
    );
  }

  return (
    <div className={`gah-sw-split${mobileDetail ? ' is-detail' : ''}`}>
      <aside className="gah-sw-split-nav" aria-label={T('任务列表', 'Task list')}>
        <div className="gah-sw-split-nav-scroll">
          <button
            type="button"
            className={`gah-sw-trow gah-sw-trow-all${selectedId === 'all' ? ' active' : ''}`}
            data-nav-thread="all"
            onClick={() => selectTask('all')}
          >
            <div className="gah-sw-trow-top">
              <span className="gah-sw-trow-title">{T('全部协作动态', 'All activity')}</span>
              <span className="gah-sw-trow-badge">{view.messages.length}</span>
            </div>
          </button>

          {TASK_GROUP_ORDER.map(group => {
            const list = grouped[group.key];
            if (!list.length) return null;
            const isDoneGroup = group.key === 'done';
            const collapsed = isDoneGroup && doneCollapsed;
            return (
              <div key={group.key} className={`gah-sw-tgroup group-${group.tone}`} data-group={group.key}>
                <button
                  type="button"
                  className="gah-sw-tgroup-head"
                  aria-expanded={!collapsed}
                  onClick={() => { if (isDoneGroup) setDoneCollapsed(v => !v); }}
                >
                  <span className={`gah-sw-col-dot col-${group.tone}`} />
                  <span className="gah-sw-tgroup-label">{group.label()}</span>
                  <span className="gah-sw-tgroup-cnt">{list.length}</span>
                  {isDoneGroup ? <span className="gah-sw-tgroup-chev">{collapsed ? '▸' : '▾'}</span> : null}
                </button>
                {!collapsed ? (
                  <div className="gah-sw-tgroup-list">
                    {list.map(t => {
                      const running = (t.running_count || 0) > 0;
                      const checklist = t.checklist || [];
                      const checkDone = checklist.filter(i => i.done).length;
                      const pipe = t.pipeline?.length ? t.pipeline : (t.members || []).map(m => m.name);
                      const subtitle = pipe.length
                        ? pipe.join(' → ')
                        : (t.note || t.last_message?.text || T('待分配', 'Unassigned')).replace(/\s+/g, ' ');
                      return (
                        <button
                          key={t.id}
                          type="button"
                          className={`gah-sw-trow${selectedId === t.id ? ' active' : ''}${running ? ' is-running' : ''}${group.key === 'done' ? ' is-done' : ''}`}
                          data-thread={t.id}
                          onClick={() => selectTask(t.id)}
                        >
                          <div className="gah-sw-trow-top">
                            {group.key === 'done' ? (
                              <span className="gah-sw-pipe-check" aria-hidden="true">✓</span>
                            ) : (
                              <span className={`gah-sw-dot ${running ? 'running' : group.key === 'blocked' ? 'error' : 'idle'}`} />
                            )}
                            <span className="gah-sw-trow-title">{t.title || t.id}</span>
                            {running ? (
                              <span className="gah-sw-trow-live">{T('运行中', 'Live')}</span>
                            ) : checklist.length > 0 ? (
                              <span className="gah-sw-trow-prog">{checkDone}/{checklist.length}</span>
                            ) : t.updated ? (
                              <span className="gah-sw-trow-time">{fmtShortTime(t.completed_at || t.updated)}</span>
                            ) : null}
                          </div>
                          <div className="gah-sw-trow-sub">{subtitle}</div>
                        </button>
                      );
                    })}
                  </div>
                ) : null}
              </div>
            );
          })}

          {!boardThreads.length ? (
            <div className="gah-sw-split-empty-nav">
              {T('还没有任务，给老板发目标或点「+ 新建任务」即可创建。', 'No tasks yet. Tell the Boss a goal or click + New task.')}
            </div>
          ) : null}
        </div>
      </aside>

      <section className="gah-sw-split-main">
        {createBar}
        {selected ? (
          <TaskDetailPane
            key={`${view.id}:${selected.id}`}
            thread={selected}
            view={view}
            busy={busy}
            api={api}
            post={post}
            openSession={openSession}
            onMobileBack={() => setMobileDetail(false)}
            onCollapse={() => setDetailOpen(false)}
          />
        ) : (
          <div className="gah-sw-detail" data-detail-thread="all">
            <div className="gah-sw-detail-all-head">
              <button type="button" className="gah-sw-mobile-back" onClick={() => setMobileDetail(false)}>
                <BackIcon />
                <span>{T('任务', 'Tasks')}</span>
              </button>
              <h3>{T('全部协作动态', 'All Team Activity')}</h3>
              <span className="gah-sw-detail-muted">{T(`最近 ${view.messages.length} 条`, `Latest ${view.messages.length}`)}</span>
              <button
                type="button"
                className="gah-sw-collapse-btn"
                style={{ marginLeft: 'auto' }}
                title={T('收起右侧详情，展开任务看板', 'Collapse detail pane to Kanban board')}
                onClick={() => setDetailOpen(false)}
              >
                <CollapsePaneIcon />
                <span>{T('看板', 'Board')}</span>
              </button>
            </div>
            <div className="gah-sw-detail-feed">
              <MessageTimeline messages={view.messages} openSession={openSession} showThreadChip />
            </div>
          </div>
        )}
      </section>
    </div>
  );
}

function RosterPanel({ view, state, busy, api, post, openSession }: {
  view: View; state: HostMeta['state']; busy: boolean; api: PluginAPI;
  post: <T = unknown>(path: string, body?: Record<string, unknown>) => Promise<T | null>;
  openSession: (id: string, title?: string) => Promise<void>;
}) {
  const [catalog, setCatalog] = useState<Catalog | null>(null);
  const [acpOptions, setAcpOptions] = useState<Record<string, AcpOptionsEntry>>(() => {
    const init: Record<string, AcpOptionsEntry> = {};
    for (const [k, data] of acpOptionCache) init[k] = { status: 'ready', data };
    return init;
  });
  useEffect(() => {
    let alive = true;
    api.post<Catalog>('models', { session_id: view.id }).then(res => {
      if (alive && res) setCatalog(res);
    }).catch(() => {});
    return () => { alive = false; };
  }, [api, view.id]);

  const activeAcpKey = useMemo(() => {
    const available = new Set((catalog?.acp_agents || []).filter(a => a.available).map(a => a.name));
    if (!available.size) return '';
    const ids = new Set<string>();
    for (const m of view.members) {
      const parsed = splitAcpModel(m.model);
      if (parsed && available.has(parsed.agent)) ids.add(parsed.agent);
    }
    return [...ids].sort().join(',');
  }, [view.members, catalog?.acp_agents]);

  const loadAgentOptions = useCallback((agent: string, refresh = false) => {
    setAcpOptions(prev => {
      if (!refresh && (prev[agent]?.status === 'ready' || prev[agent]?.status === 'loading')) return prev;
      return { ...prev, [agent]: { status: 'loading', data: prev[agent]?.data } };
    });
    fetchAcpOptions(api, agent, refresh).then(data => {
      setAcpOptions(prev => ({ ...prev, [agent]: { status: 'ready', data } }));
    }).catch(err => {
      setAcpOptions(prev => ({ ...prev, [agent]: { status: 'error', data: prev[agent]?.data, error: errorText(err) } }));
    });
  }, [api]);

  useEffect(() => {
    if (!activeAcpKey) return;
    for (const agent of activeAcpKey.split(',')) {
      if (agent) loadAgentOptions(agent);
    }
  }, [activeAcpKey, loadAgentOptions]);

  const baseEfforts = catalog?.efforts?.length
    ? catalog.efforts
    : (state.effort?.options?.length ? state.effort.options : DEFAULT_EFFORTS);
  const bossModelItem = view.me === 'boss'
    ? state.models?.items?.find(it => it.id === state.models?.current)
    : undefined;
  const bossModelName = bossModelItem?.name || bossModelItem?.model || '';
  const bossEffort = view.me === 'boss' ? (state.effort?.current || '') : '';

  const runningCount = view.members.filter(m => m.running_threads > 0 || m.status === 'running').length;

  return (
    <div className="gah-sw-pane">
      <div className="gah-sw-roster">
        <div className="gah-sw-boss-bar">
          <div className="gah-sw-boss-left">
            <span className="gah-sw-avatar tone-boss" aria-hidden="true">{actorInitial('boss')}</span>
            <strong className="gah-sw-boss-name">{T('老板', 'Boss')}</strong>
            <span className="gah-sw-boss-tag">{T('本会话', 'this session')}</span>
            <span className={`gah-sw-status-pill state-${view.boss.status}`}>
              <span className={`gah-sw-dot ${view.boss.status}`} />
              {statusText(view.boss.status)}
            </span>
            <span className="gah-sw-runs">{T(`${view.boss.runs} 轮`, `${view.boss.runs} runs`)}</span>
            {bossModelName ? <span className="gah-sw-meta-pill">{bossModelName}</span> : null}
            {bossEffort ? <span className="gah-sw-meta-pill accent">{T(`强度 ${bossEffort}`, `effort ${bossEffort}`)}</span> : null}
          </div>
          <div className="gah-sw-boss-right">
            <span className="gah-sw-roster-sum">
              {T(`${view.members.length} 名员工`, `${view.members.length} member(s)`)}
              {runningCount > 0 ? T(` · ${runningCount} 运行中`, ` · ${runningCount} active`) : ''}
            </span>
            {view.me !== 'boss' ? (
              <button type="button" className="gah-sw-ctrl-btn" onClick={() => void openSession(view.id, T('老板会话', 'Boss'))}>
                <span>{T('打开会话', 'Open')}</span>
                <JumpIcon />
              </button>
            ) : null}
          </div>
          {view.boss.error ? <div className="gah-sw-err">{view.boss.error}</div> : null}
        </div>

        {!view.members.length ? (
          <div className="gah-sw-empty">
            <b>{T('老板还没有招募员工', 'No employees hired yet')}</b>
            <span>{T('直接告诉老板你的目标，老板会根据需要自行招募员工并分工。', 'Tell the Boss your goal and they will hire employees as needed.')}</span>
          </div>
        ) : (
          <div className="gah-sw-roster-list">
            {view.members.map(m => {
              const currentModel = m.model_key || m.model || '';
              const acp = splitAcpModel(m.model);
              const selectValue = acp ? `acp:${acp.agent}` : currentModel;
              const availableAcp = (catalog?.acp_agents || []).filter(a => a.available);
              const acpRow = acp ? (catalog?.acp_agents || []).find(a => a.name === acp.agent) : undefined;
              const acpEntry = acp ? acpOptions[acp.agent] : undefined;
              const rawAcpChoices: AcpChoice[] = acpEntry?.data?.model?.options?.length
                ? acpEntry.data.model.options
                : (acpRow?.models || []).map(v => ({ value: v, name: v }));
              const acpChoices: AcpChoice[] = acp?.subModel && !rawAcpChoices.some(o => o.value === acp.subModel)
                ? [{ value: acp.subModel, name: acp.subModel }, ...rawAcpChoices]
                : rawAcpChoices;
              const acpDefaultId = acpEntry?.data?.model?.current || '';
              const acpDefaultName = acpDefaultId
                ? (acpChoices.find(o => o.value === acpDefaultId)?.name || acpDefaultId)
                : '';
              const acpLoading = Boolean(acp && acpEntry?.status === 'loading' && !acpChoices.length);
              const acpError = Boolean(acp && acpEntry?.status === 'error' && !acpChoices.length);
              const knownModel = !selectValue
                || Boolean(catalog?.models.some(r => (r.key || r.name) === selectValue))
                || availableAcp.some(a => a.model === selectValue);
              const acpEfforts = (acpEntry?.data?.effort?.options || [])
                .map(o => o.value)
                .filter(v => /^[a-z]{2,12}$/i.test(v));
              const memberBaseEfforts = acpEfforts.length ? acpEfforts : baseEfforts;
              const effortOptions = m.effort && !memberBaseEfforts.includes(m.effort)
                ? [...memberBaseEfforts, m.effort]
                : memberBaseEfforts;
              const showSummary = Boolean(m.summary && m.summary !== m.role);
              const sess = memberSession(m);
              const showSub = showSummary || Boolean(sess);
              const sessLabel = sess && sess.title && sess.thread !== 'main'
                ? T(`员工会话 · ${sess.title}`, `Session · ${sess.title}`)
                : T('员工会话', 'Employee session');
              return (
                <div key={m.name} className={`gah-sw-card gah-sw-member-row state-${m.status}`} data-member={m.name}>
                  <div className="gah-sw-member-top">
                    <div className="gah-sw-member-id">
                      <span className="gah-sw-avatar-wrap">
                        <span className={`gah-sw-avatar tone-${actorTone(m.name)}`} aria-hidden="true">{actorInitial(m.name)}</span>
                        <span className={`gah-sw-dot ${m.status}`} title={statusText(m.status)} />
                      </span>
                      <strong className="gah-sw-member-name">{m.name}</strong>
                      {m.role ? <span className="gah-sw-member-role">{m.role}</span> : null}
                      {m.status !== 'idle' ? (
                        <span className={`gah-sw-status-pill state-${m.status}`}>
                          {statusText(m.status)}
                        </span>
                      ) : null}
                    </div>
                    <div className="gah-sw-member-controls">
                      <div className="gah-sw-model-group">
                        {catalog ? (
                          <select
                            className={`gah-sw-model-select${acp ? ' is-acp' : ''}`}
                            aria-label={T(`为 ${m.name} 选择模型`, `Model for ${m.name}`)}
                            value={selectValue}
                            disabled={busy}
                            onChange={e => void post('model', { name: m.name, model: e.target.value })}
                          >
                            <option value="">{T('跟随老板模型', 'Inherit Boss')}</option>
                            {!knownModel ? (
                              <option value={selectValue}>{acp ? acp.agent : (m.model || selectValue)}</option>
                            ) : null}
                            {groupModels(catalog.models).map((g, gi) => {
                              const opts = g.rows.map(r => (
                                <option key={r.key || r.name} value={r.key || r.name}
                                  title={g.label ? `${g.label} · ${r.model || r.name}` : (r.model || r.name)}>{r.name}</option>
                              ));
                              return g.label
                                ? <optgroup key={`p${gi}`} label={g.label}>{opts}</optgroup>
                                : opts;
                            })}
                            {availableAcp.length ? (
                              <optgroup label="ACP Agent">
                                {availableAcp.map(a => (
                                  <option key={a.model} value={a.model}>{a.name}</option>
                                ))}
                              </optgroup>
                            ) : null}
                          </select>
                        ) : (
                          <span className="gah-sw-model-tag">{m.model || T('默认模型', 'Default')}</span>
                        )}
                        {catalog && acp ? (
                          <>
                            <span className="gah-sw-model-div" aria-hidden="true" />
                            <select
                              className="gah-sw-acp-model-select"
                              aria-label={T(`为 ${m.name} 选择 ${acp.agent} 模型`, `${acp.agent} model for ${m.name}`)}
                              title={acpChoices.length ? T(`${acp.agent} 模型`, `${acp.agent} model`) : (acpEntry?.error || T(`加载 ${acp.agent} 可用模型`, `Load ${acp.agent} models`))}
                              value={acp.subModel}
                              disabled={busy || acpLoading}
                              onChange={e => {
                                const sub = e.target.value;
                                void post('model', { name: m.name, model: sub ? `acp:${acp.agent}:${sub}` : `acp:${acp.agent}` });
                              }}
                            >
                              <option value="">
                                {acpLoading
                                  ? T('加载模型中…', 'Loading…')
                                  : acpDefaultName
                                    ? T(`默认: ${acpDefaultName}`, `Default: ${acpDefaultName}`)
                                    : T('模型: 默认', 'Model: default')}
                              </option>
                              {acpChoices.map(opt => (
                                <option key={opt.value} value={opt.value}>{opt.name}</option>
                              ))}
                            </select>
                            {acpError ? (
                              <button
                                type="button"
                                className="gah-sw-acp-retry"
                                disabled={busy}
                                title={acpEntry?.error || T('重试加载模型', 'Retry loading models')}
                                aria-label={T('重试加载模型', 'Retry loading models')}
                                onClick={() => loadAgentOptions(acp.agent, true)}
                              >↻</button>
                            ) : null}
                          </>
                        ) : null}
                        <span className="gah-sw-model-div" aria-hidden="true" />
                        <select
                          className={`gah-sw-effort-select${m.effort ? ' is-set' : ''}`}
                          aria-label={T(`为 ${m.name} 选择推理强度`, `Reasoning effort for ${m.name}`)}
                          title={T('推理强度（选“默认”则跟随老板或模型默认）', 'Reasoning effort (default inherits Boss/model default)')}
                          value={m.effort || ''}
                          disabled={busy}
                          onChange={e => void post('model', { name: m.name, effort: e.target.value })}
                        >
                          <option value="">{T('强度: 默认', 'Effort: default')}</option>
                          {effortOptions.map(lv => (
                            <option key={lv} value={lv}>{T(`强度: ${lv}`, `Effort: ${lv}`)}</option>
                          ))}
                        </select>
                      </div>
                      {m.running_threads > 0 ? (
                        <button
                          type="button"
                          className="gah-sw-row-btn danger"
                          disabled={busy}
                          title={T(`停止 ${m.name}`, `Stop ${m.name}`)}
                          onClick={() => void post('cancel', { member: m.name })}
                        >
                          <StopIcon />
                          <span>{T('停止', 'Stop')}</span>
                        </button>
                      ) : sess ? (
                        <button
                          type="button"
                          className="gah-sw-row-btn"
                          disabled={busy}
                          title={T(`重置 ${m.name} 的会话上下文（保留岗位 SOP 与笔记）`, `Reset ${m.name}'s session context (keeps SOP & notes)`)}
                          onClick={() => void (async () => {
                            const ok = await confirmDialog({
                              title: T(`重置 ${m.name} 的会话？`, `Reset ${m.name}'s session?`),
                              message: T('将清空该员工当前会话上下文并开一个干净会话；其岗位 SOP、团队规则和个人笔记都会保留。', 'This replaces the employee session with a fresh empty context. Their role SOP, team rules, and personal notes are preserved.'),
                              confirm: T('重置会话', 'Reset session'),
                            });
                            if (ok) await post('reset', { name: m.name });
                          })()}
                        >
                          <ResetIcon />
                          <span>{T('重置会话', 'Reset')}</span>
                        </button>
                      ) : null}
                      <button
                        type="button"
                        className="gah-sw-ghost-danger"
                        disabled={busy}
                        aria-label={T(`移除 ${m.name}`, `Remove ${m.name}`)}
                        title={T(`移除 ${m.name}`, `Remove ${m.name}`)}
                        onClick={() => void post('remove', { name: m.name })}
                      >
                        <TrashIcon />
                      </button>
                    </div>
                  </div>
                  {showSub ? (
                    <div className="gah-sw-member-sub">
                      {showSummary ? (
                        <div className="gah-sw-member-summary" title={m.summary}>{m.summary}</div>
                      ) : null}
                      {sess ? (
                        <div className="gah-sw-member-threads">
                          <button
                            type="button"
                            className={`gah-sw-slot ${sess.status}`}
                            onClick={() => void openSession(sess.session, m.name)}
                            title={sess.error || T(`点击进入 ${m.name} 的完整会话`, `Open ${m.name}'s session`)}
                          >
                            <span className={`gah-sw-dot ${sess.status}`} />
                            <span className="gah-sw-slot-title">{sessLabel}</span>
                            <small>{sess.runs}</small>
                            <JumpIcon />
                          </button>
                        </div>
                      ) : null}
                    </div>
                  ) : null}
                </div>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
}

function SchedulesPanel({ view, busy, post }: {
  view: View; busy: boolean;
  post: <T = unknown>(path: string, body?: Record<string, unknown>) => Promise<T | null>;
}) {
  const reflections = view.reflections || [];
  const schedules = view.schedules || [];
  if (!reflections.length && !schedules.length) {
    return (
      <div className="gah-sw-pane">
        <div className="gah-sw-empty">
          <b>{T('暂无事件监听与定时巡检', 'No event monitors or schedules')}</b>
          <span>{T('老板可通过事件监听（零 token 守望外部条件，命中才唤醒）或定时巡检（固定周期复盘）驱动团队自动运转。', 'The Boss can register zero-token event monitors (swarm_reflect) or recurring schedules (swarm_schedule) to keep the team self-driving.')}</span>
        </div>
      </div>
    );
  }
  const showSections = reflections.length > 0 && schedules.length > 0;
  return (
    <div className="gah-sw-pane">
      <div className="gah-sw-schedules">
        {reflections.length ? (
          <>
            {showSections ? (
              <div className="gah-sw-sec-head">
                <span>{T('事件监听 (Reflect)', 'Event Monitors (Reflect)')}</span>
                <small>{reflections.length}</small>
              </div>
            ) : null}
            {reflections.map(r => (
              <div key={r.id} className="gah-sw-card" data-reflect={r.id}>
                <div className="gah-sw-card-head">
                  <span className={`gah-sw-dot ${reflectDotClass(r.status)}`} />
                  <div className="gah-sw-card-title">
                    <div className="gah-sw-card-name">
                      <strong>{r.title}</strong>
                      <span className="gah-sw-badge reflect">{T('事件监听', 'Reflect')}</span>
                      <span className="gah-sw-meta-pill">→ {actorLabel(r.target || 'boss')}</span>
                      {r.thread && r.thread !== 'main' ? <span className="gah-sw-thread-chip">#{r.thread}</span> : null}
                    </div>
                    <div className="gah-sw-boss-meta">
                      <span className="gah-sw-runs">{reflectStatusText(r.status)}</span>
                      <span className="gah-sw-runs">{T(`每 ${fmtInterval(r.interval || 5)} 检查`, `Check every ${fmtInterval(r.interval || 5)}`)}</span>
                      <span className="gah-sw-runs">{T(`已触发 ${r.triggers || 0} 次`, `${r.triggers || 0} trigger(s)`)}</span>
                      {r.once ? <span className="gah-sw-meta-pill">{T('单次', 'Once')}</span> : null}
                      {!r.expires ? <span className="gah-sw-meta-pill">{T('长期', 'Permanent')}</span> : null}
                      <span className="gah-sw-qid">{r.id}</span>
                    </div>
                  </div>
                  <div className="gah-sw-card-actions">
                    <button type="button" className="danger" disabled={busy} onClick={() => void post('reflect', { action: 'stop', reflect_id: r.id })}>
                      {T('停止', 'Stop')}
                    </button>
                  </div>
                </div>
                {r.instruction ? <div className="gah-sw-schedule-prompt">{r.instruction}</div> : null}
                {r.error ? <div className="gah-sw-err">{r.error}</div> : null}
              </div>
            ))}
          </>
        ) : null}

        {schedules.length ? (
          <>
            {showSections ? (
              <div className="gah-sw-sec-head">
                <span>{T('定时巡检 (Schedule)', 'Recurring Schedules')}</span>
                <small>{schedules.length}</small>
              </div>
            ) : null}
            {schedules.map(s => (
              <div key={s.id} className={`gah-sw-card${s.enabled ? '' : ' disabled'}`}>
                <div className="gah-sw-card-head">
                  <span className={`gah-sw-dot ${s.enabled ? 'running' : 'idle'}`} />
                  <div className="gah-sw-card-title">
                    <div className="gah-sw-card-name">
                      <strong>{s.title}</strong>
                      <span className="gah-sw-badge info">{T(`每 ${fmtInterval(s.interval_seconds)}`, `Every ${fmtInterval(s.interval_seconds)}`)}</span>
                      <span className="gah-sw-badge">→ {!s.target || s.target === 'boss' ? T('老板', 'Boss') : s.target}</span>
                      <span className="gah-sw-runs">{T(`已触发 ${s.runs} 次`, `${s.runs} run(s)`)}</span>
                    </div>
                  </div>
                  <div className="gah-sw-card-actions">
                    <button type="button" disabled={busy} onClick={() => void post('schedule', { action: 'toggle', id: s.id, enabled: !s.enabled })}>
                      {s.enabled ? T('停用', 'Pause') : T('启用', 'Enable')}
                    </button>
                    <button type="button" className="danger" disabled={busy} onClick={() => void post('schedule', { action: 'remove', id: s.id })}>
                      {T('删除', 'Delete')}
                    </button>
                  </div>
                </div>
                <div className="gah-sw-schedule-prompt">{s.prompt}</div>
              </div>
            ))}
          </>
        ) : null}
      </div>
    </div>
  );
}

function TeamActivityView({ api }: { api: PluginAPI }) {
  const { state, data, sid, busy, post, openSession } = useSwarm(api);
  const [tab, setTab] = useState<'tasks' | 'roster' | 'boss' | 'schedules'>('tasks');
  const [creatingTask, setCreatingTask] = useState(false);
  const position = useMemo(() => createRef<MessageWindowPosition>(), [sid]);
  const view = data?.view;

  if (!sid || !view || (!view.enabled && !view.messages.length && !view.members.length)) return null;

  const taskCount = (view.threads || []).filter(isBoardThread).length;
  const runningWorkers = view.members.reduce((sum, m) => sum + (m.running_threads || 0), 0);
  const label = runningWorkers > 0
    ? T(`团队动态 (${runningWorkers} 运行中)`, `Team Activity (${runningWorkers})`)
    : T('团队动态', 'Team Activity');

  return (
    <ViewPanel api={api} label={label} order={6} className="gah-sw-view">
      <div className="gah-sw-shell">
        <div className="gah-sw-toolbar">
          <div className="gah-sw-toolbar-inner">
            <div className="gah-sw-subtabs" role="tablist">
              <button type="button" role="tab" aria-selected={tab === 'tasks'} className={tab === 'tasks' ? 'active' : ''} onClick={() => setTab('tasks')}>
                <span>{T('任务与协作', 'Tasks')}</span>
                <span className="gah-sw-tab-count">{taskCount || view.messages.length}</span>
              </button>
              <button type="button" role="tab" aria-selected={tab === 'roster'} className={tab === 'roster' ? 'active' : ''} onClick={() => setTab('roster')}>
                <span>{T('员工花名册', 'Roster')}</span>
                <span className="gah-sw-tab-count">{view.members.length}</span>
              </button>
              {view.me === 'boss' ? (
                <button type="button" role="tab" aria-selected={tab === 'boss'} className={tab === 'boss' ? 'active' : ''} onClick={() => setTab('boss')}>
                  <span>{T('老板执行过程', 'Boss Log')}</span>
                </button>
              ) : null}
              <button type="button" role="tab" aria-selected={tab === 'schedules'} className={tab === 'schedules' ? 'active' : ''} onClick={() => setTab('schedules')}>
                <span>{T('定时与监听', 'Monitors & Schedules')}</span>
                <span className="gah-sw-tab-count">{view.schedules.length + (view.reflections?.length || 0)}</span>
              </button>
            </div>
            <div className="gah-sw-controls">
              {tab === 'tasks' ? (
                <button type="button" className="gah-sw-ctrl-btn gah-sw-new-btn" onClick={() => setCreatingTask(v => !v)}>
                  <span>{creatingTask ? T('取消新建', 'Cancel') : T('+ 新建任务', '+ New task')}</span>
                </button>
              ) : null}
              {view.me !== 'boss' ? (
                <button type="button" className="gah-sw-ctrl-btn" onClick={() => void openSession(view.id, T('老板会话', 'Boss'))}>
                  <BackIcon />
                  <span>{T('返回老板会话', 'Back to Boss')}</span>
                </button>
              ) : null}
              <button
                type="button"
                className={`gah-sw-ctrl-btn${view.paused ? ' is-paused' : ''}`}
                disabled={busy}
                onClick={() => void post('pause', { paused: !view.paused })}
              >
                {view.paused ? <PlayIcon /> : <PauseIcon />}
                <span>{view.paused ? T('恢复团队', 'Resume team') : T('暂停团队', 'Pause team')}</span>
              </button>
            </div>
          </div>
        </div>

        <div className="gah-sw-body">
          {tab === 'tasks' ? (
            <TasksWorkspace
              view={view}
              busy={busy}
              api={api}
              post={post}
              openSession={openSession}
              creating={creatingTask}
              onCreatingChange={setCreatingTask}
            />
          ) : null}
          {tab === 'roster' ? <RosterPanel view={view} state={state} busy={busy} api={api} post={post} openSession={openSession} /> : null}
          {tab === 'boss' && view.me === 'boss' ? (
            <div className="gah-sw-pane gah-sw-pane-proc">
              <LiveBossLog key={sid} sid={sid} position={position} />
            </div>
          ) : null}
          {tab === 'schedules' ? <SchedulesPanel view={view} busy={busy} post={post} /> : null}
        </div>
      </div>
    </ViewPanel>
  );
}

/** Subscribes to the transcript on its own so streamed text re-renders only the log, not the whole view. */
function LiveBossLog({ sid, position }: { sid: string; position: RefObject<MessageWindowPosition | null> }) {
  const messages = useHostSelector(s => s.state.messages);
  return <BossProcessLog sid={sid} messages={messages ?? []} position={position} />;
}

function SwarmPlugin({ api }: { api: PluginAPI }) {
  useEffect(() => api.mount('composer-menu', <Toggle api={api} />), [api]);
  useEffect(() => api.mount('header', <HeaderPanel api={api} />), [api]);
  useEffect(() => api.mount('composer-top', <ComposerTop api={api} />), [api]);
  return <TeamActivityView api={api} />;
}

defineReact('swarm', SwarmPlugin);
