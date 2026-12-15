import { createRef, memo, useEffect, useLayoutEffect, useMemo, useRef, useState, type RefObject } from 'react';
import {
  CHAT_VIEW, ProcessLog, T, ViewPanel, defineReact, errorText, pages, useHost, useMessageWindow, useViews, views,
  type HostState, type Message, type MessageWindowPosition, type PluginAPI,
} from '@gah/sdk';

type ThreadSlot = {
  thread: string; title: string; session: string; status: string;
  runs: number; error?: string; started?: number | null; finished?: number | null;
};
type Member = {
  name: string; role: string; summary: string; model?: string | null; model_key?: string | null;
  effort?: string | null; sop_file?: string; notes_file?: string;
  status: string; running_threads: number; pending: number; threads: ThreadSlot[]; last_thread?: string | null;
};
type ThreadStatus = 'todo' | 'in_progress' | 'blocked' | 'done';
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
  status?: ThreadStatus; note?: string; checklist?: ChecklistItem[]; completed_at?: number | null; explicit_status?: boolean;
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
  id: string; question: string; options: string[]; status: 'pending' | 'answered';
  answer?: string | null; created: number; answered_at?: number | null;
};
type Schedule = {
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
type ModelRow = { key?: string | null; name: string; model?: string | null };
type AgentRow = { name: string; model: string; available: boolean; models: string[] };
type Catalog = { models: ModelRow[]; efforts?: string[]; acp_agents?: AgentRow[] };
const DEFAULT_EFFORTS = ['low', 'medium', 'high', 'xhigh', 'max'];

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

const FeedBody = memo(function FeedBody({ text }: { text: string }) {
  const wrapRef = useRef<HTMLDivElement>(null);
  const [overflows, setOverflows] = useState(false);
  const [expanded, setExpanded] = useState(false);

  useLayoutEffect(() => {
    const el = wrapRef.current;
    if (!el) return;
    const measure = () => setOverflows(el.scrollHeight > FOLD_HEIGHT + 24);
    measure();
    if (typeof ResizeObserver !== 'undefined') {
      const ro = new ResizeObserver(measure);
      ro.observe(el);
      return () => ro.disconnect();
    }
  }, [text]);

  const collapsed = overflows && !expanded;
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
          onClick={() => setExpanded(v => !v)}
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
  { key: 'blocked', label: () => T('待确认 / 异常', 'Blocked'), tone: 'blocked' },
  { key: 'done', label: () => T('已完成', 'Done'), tone: 'done' },
];
const threadStatusOf = (t: ThreadInfo): ThreadStatus => {
  if (t.status === 'todo' || t.status === 'in_progress' || t.status === 'blocked' || t.status === 'done') return t.status;
  if (t.escalated || (t.error_count || 0) > 0) return 'blocked';
  return 'in_progress';
};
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
  const { state } = useHost();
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

  const openSession = async (targetId: string, title?: string) => {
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
  };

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

function QuestionCard({ q, busy, onAnswer }: { q: Question; busy: boolean; onAnswer: (id: string, answer: string) => Promise<void> }) {
  const [draft, setDraft] = useState('');
  const submit = async (text: string) => {
    const clean = text.trim();
    if (!clean) return;
    await onAnswer(q.id, clean);
    setDraft('');
  };
  return (
    <div className="gah-sw-qcard" data-question={q.id}>
      <div className="gah-sw-qhead">
        <span className="gah-sw-badge warn">{T('老板请示', 'Boss asks')}</span>
        <span className="gah-sw-qid">#{q.id}</span>
      </div>
      <SwarmMarkdown text={q.question} className="gah-sw-qtext" />
      {q.options?.length ? (
        <div className="gah-sw-qopts">
          {q.options.map((opt, idx) => (
            <button key={idx} type="button" className="gah-sw-opt" disabled={busy} onClick={() => void submit(opt)}>
              {opt}
            </button>
          ))}
        </div>
      ) : null}
      <div className="gah-sw-qform">
        <input
          type="text"
          value={draft}
          disabled={busy}
          onChange={e => setDraft(e.target.value)}
          onKeyDown={e => {
            if (e.key === 'Enter' && !e.nativeEvent.isComposing) {
              e.preventDefault();
              void submit(draft);
            }
          }}
          placeholder={T('输入你的答复，回车发送给老板（不会打断其他员工）…', 'Reply to boss (teammates keep working)…')}
        />
        <button type="button" className="primary" disabled={busy || !draft.trim()} onClick={() => void submit(draft)}>
          {T('回复', 'Reply')}
        </button>
      </div>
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
                  const slot = m.threads.find(t => t.thread === m.last_thread) || m.threads[m.threads.length - 1];
                  return (
                    <div key={m.name} className="gah-sw-pop-member" data-member={m.name}>
                      <span className={`gah-sw-dot ${m.status}`} />
                      <span className="gah-sw-pop-mname">{m.name}</span>
                      {m.role ? <span className="gah-sw-pop-mrole">{m.role}</span> : null}
                      {m.status !== 'idle' ? <span className="gah-sw-pop-mst">{statusText(m.status)}</span> : null}
                      {slot ? (
                        <button
                          type="button"
                          className="gah-sw-pop-jump"
                          title={T(`进入 ${m.name} 的会话`, `Open ${m.name}'s session`)}
                          aria-label={T(`进入 ${m.name} 的会话`, `Open ${m.name}'s session`)}
                          onClick={() => { setOpen(false); void openSession(slot.session, `${m.name} · ${slot.title}`); }}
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
  if (!sid || !view || view.me !== 'boss' || !view.enabled || activeView !== CHAT_VIEW) return null;

  const pendingQuestions = (view.questions || []).filter(q => q.status === 'pending');
  if (!pendingQuestions.length) return null;

  return (
    <div className="gah-sw-top">
      {pendingQuestions.map(q => (
        <QuestionCard
          key={q.id}
          q={q}
          busy={busy}
          onAnswer={async (qid, ans) => { await post('answer', { question_id: qid, answer: ans }); }}
        />
      ))}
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
  let run = messages.slice(0, first).filter(m => m.role === 'assistant' && (m.stats?.steps ?? m.turns?.length)).length;
  return (
    <div className="gah-proc gah-sw-boss-proc" ref={root}>
      {earlier}
      {before}
      {items.map(({ message, index }) => {
        const text = message.text ?? '';
        const isUser = message.role === 'user' && (text || message.partial);
        const isRun = message.role === 'assistant' && (message.turns?.length || message.partial);
        if (isRun) run++;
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
                  {message.status === 'running' ? T('老板处理中', 'Boss working') : `${T('第 ', 'Run ')}${run}${T(' 轮', '')}`}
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

function ThreadDetailDrawer({
  thread, view, busy, api, post, openSession, onClose, onOpenFeed,
}: {
  thread: ThreadInfo; view: View; busy: boolean; api: PluginAPI;
  post: <T = unknown>(path: string, body?: Record<string, unknown>) => Promise<T | null>;
  openSession: (id: string, title?: string) => Promise<void>;
  onClose: () => void;
  onOpenFeed: (threadId: string) => void;
}) {
  const status = threadStatusOf(thread);
  const [note, setNote] = useState(thread.note || '');
  const [newItem, setNewItem] = useState('');
  const [dispatchTo, setDispatchTo] = useState('boss');
  const [messages, setMessages] = useState<FeedMessage[]>(() => view.messages.filter(m => m.thread === thread.id));
  const [loading, setLoading] = useState(false);

  useEffect(() => { setNote(thread.note || ''); }, [thread.id, thread.note]);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') onClose(); };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [onClose]);

  useEffect(() => {
    let alive = true;
    setLoading(true);
    api.post<{ messages?: FeedMessage[] }>('thread_messages', {
      session_id: view.id, thread: thread.id, limit: 200,
    }).then(res => {
      if (!alive) return;
      if (Array.isArray(res?.messages)) setMessages(res.messages);
    }).catch(() => {
      if (alive) setMessages(view.messages.filter(m => m.thread === thread.id));
    }).finally(() => {
      if (alive) setLoading(false);
    });
    return () => { alive = false; };
  }, [api, view.id, thread.id, thread.message_count, view.total_messages]);

  const members = thread.members || [];
  const checklist = thread.checklist || [];
  const doneCount = checklist.filter(i => i.done).length;
  const noteDirty = note.trim() !== (thread.note || '').trim();

  const submitCheckItem = async () => {
    const clean = newItem.trim();
    if (!clean) return;
    const res = await post('thread', { action: 'update', thread: thread.id, add_item: clean });
    if (res) setNewItem('');
  };

  return (
    <div className="gah-sw-drawer-backdrop" onClick={e => { if (e.target === e.currentTarget) onClose(); }}>
      <aside className="gah-sw-drawer" role="dialog" aria-label={thread.title || thread.id}>
        <div className="gah-sw-drawer-head">
          <div className="gah-sw-drawer-titles">
            <h3>{thread.title || thread.id}</h3>
            {thread.title && thread.title !== thread.id ? <span className="gah-sw-thread-chip">#{thread.id}</span> : null}
          </div>
          <button type="button" className="gah-sw-drawer-close" aria-label={T('关闭', 'Close')} onClick={onClose}>×</button>
        </div>

        <div className="gah-sw-drawer-controls">
          <label className="gah-sw-drawer-field">
            <span>{T('状态', 'Status')}</span>
            <select
              value={status}
              disabled={busy}
              aria-label={T('任务状态', 'Task status')}
              onChange={e => void post('thread', { action: 'update', thread: thread.id, status: e.target.value })}
            >
              {THREAD_STATUS_META.map(col => (
                <option key={col.key} value={col.key}>{col.label()}</option>
              ))}
            </select>
          </label>
          <div className="gah-sw-drawer-dispatch">
            <select
              value={dispatchTo}
              disabled={busy}
              aria-label={T('派工对象', 'Dispatch to')}
              onChange={e => setDispatchTo(e.target.value)}
            >
              <option value="boss">{T('老板统筹', 'Boss')}</option>
              {view.members.map(m => (
                <option key={m.name} value={m.name}>{m.name}</option>
              ))}
            </select>
            <button
              type="button"
              className="primary"
              disabled={busy}
              onClick={() => void post('thread', { action: 'dispatch', thread: thread.id, to: dispatchTo })}
            >
              {status === 'blocked' ? T('唤醒处理', 'Wake to unblock') : T('立即派工', 'Dispatch')}
            </button>
          </div>
        </div>

        <div className="gah-sw-drawer-note">
          <div className="gah-sw-drawer-note-head">
            <span>{T('任务说明 / 交付摘要', 'Summary / Deliverable')}</span>
            {noteDirty ? (
              <button
                type="button"
                className="primary"
                disabled={busy}
                onClick={() => void post('thread', { action: 'update', thread: thread.id, note })}
              >
                {T('保存', 'Save')}
              </button>
            ) : null}
          </div>
          <textarea
            rows={2}
            value={note}
            disabled={busy}
            onChange={e => setNote(e.target.value)}
            placeholder={T('记录任务目标、交付路径或阻塞原因…', 'Record deliverables, outcome, or blockers…')}
          />
        </div>

        <div className="gah-sw-drawer-check">
          <div className="gah-sw-drawer-note-head">
            <span>{T('验收清单', 'Checklist')}{checklist.length ? ` · ${doneCount}/${checklist.length}` : ''}</span>
          </div>
          {checklist.length ? (
            <ul className="gah-sw-checklist">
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
          ) : null}
          <div className="gah-sw-check-add">
            <input
              type="text"
              value={newItem}
              disabled={busy}
              onChange={e => setNewItem(e.target.value)}
              onKeyDown={e => { if (e.key === 'Enter' && !e.nativeEvent.isComposing) { e.preventDefault(); void submitCheckItem(); } }}
              placeholder={T('+ 添加子步骤或验收标准，回车添加…', '+ Add checklist item, press Enter…')}
            />
          </div>
        </div>

        {members.length ? (
          <div className="gah-sw-drawer-members">
            <div className="gah-sw-drawer-sec">{T('参与员工', 'Participants')}</div>
            <div className="gah-sw-drawer-mpills">
              {members.map(m => (
                <button
                  key={m.name}
                  type="button"
                  className={`gah-sw-slot ${m.status}`}
                  onClick={() => void openSession(m.session, `${m.name} · ${thread.title || thread.id}`)}
                  title={m.error || T(`进入 ${m.name} 在本事项的会话`, `Open ${m.name}'s session for this task`)}
                >
                  <span className={`gah-sw-dot ${m.status}`} />
                  <span className="gah-sw-slot-title">{m.name}</span>
                  {m.role ? <small>{m.role}</small> : null}
                  <JumpIcon />
                </button>
              ))}
            </div>
          </div>
        ) : null}

        <div className="gah-sw-drawer-log-head">
          <span className="gah-sw-drawer-sec">
            {T('协作记录', 'Collaboration log')} ({thread.message_count ?? messages.length})
          </span>
          <button type="button" className="gah-sw-link-btn" onClick={() => { onClose(); onOpenFeed(thread.id); }}>
            {T('在流水账中查看', 'Open in Activity')}
          </button>
        </div>

        <div className="gah-sw-drawer-log">
          {loading && !messages.length ? (
            <div className="gah-sw-drawer-empty">{T('加载中…', 'Loading…')}</div>
          ) : !messages.length ? (
            <div className="gah-sw-drawer-empty">{T('该任务还没有协作消息', 'No collaboration messages yet')}</div>
          ) : messages.map(m => (
            <div key={m.id} className={`gah-sw-drawer-msg kind-${m.kind}`}>
              <div className="gah-sw-drawer-msg-head">
                <span className="gah-sw-actor from">{actorLabel(m.from)}</span>
                <span className="gah-sw-arrow" aria-hidden="true">→</span>
                <span className={`gah-sw-actor to tone-${actorTone(m.to)}`}>{actorLabel(m.to)}</span>
                <time className="gah-sw-time">{fmtTime(m.created)}</time>
              </div>
              <FeedBody text={m.text} />
            </div>
          ))}
        </div>
      </aside>
    </div>
  );
}

function KanbanBoard({
  view, busy, api, post, openSession, onOpenFeed, creating, onCreatingChange,
}: {
  view: View; busy: boolean; api: PluginAPI;
  post: <T = unknown>(path: string, body?: Record<string, unknown>) => Promise<T | null>;
  openSession: (id: string, title?: string) => Promise<void>;
  onOpenFeed: (threadId: string) => void;
  creating: boolean;
  onCreatingChange: (next: boolean) => void;
}) {
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [newTitle, setNewTitle] = useState('');
  const [newNote, setNewNote] = useState('');
  const [newTarget, setNewTarget] = useState('none');
  const [draggingId, setDraggingId] = useState<string | null>(null);
  const [dragOverCol, setDragOverCol] = useState<ThreadStatus | null>(null);
  const [optimistic, setOptimistic] = useState<Record<string, ThreadStatus>>({});

  useEffect(() => { setOptimistic({}); }, [view.threads]);

  const boardThreads = useMemo(() => (view.threads || []).filter(isBoardThread), [view.threads]);
  const grouped = useMemo(() => {
    const map: Record<ThreadStatus, ThreadInfo[]> = { todo: [], in_progress: [], blocked: [], done: [] };
    for (const t of boardThreads) {
      const st = optimistic[t.id] || threadStatusOf(t);
      map[st].push(t);
    }
    map.done.sort((a, b) => (b.completed_at || b.updated || 0) - (a.completed_at || a.updated || 0));
    return map;
  }, [boardThreads, optimistic]);

  const selected = useMemo(
    () => (selectedId ? boardThreads.find(t => t.id === selectedId) || null : null),
    [boardThreads, selectedId],
  );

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
    const res = await post('thread', {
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
      setNewTarget('none');
      onCreatingChange(false);
    }
  };

  return (
    <div className="gah-sw-board-wrap">
      {creating ? (
        <div className="gah-sw-board-create">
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
            <option value="none">{T('仅加待处理', 'Backlog only')}</option>
            <option value="boss">{T('立即派给老板', 'Dispatch to Boss')}</option>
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
      ) : null}

      {!boardThreads.length && !creating ? (
        <div className="gah-sw-empty">
          <b>{T('暂无项目任务卡片', 'No task cards yet')}</b>
          <span>{T('给老板下达目标后，每条工作线会自动生成看板卡片并实时展示员工交接进度；也可以点右上角「+ 新建任务」直接立项派工。', 'Each task thread delegated by the Boss appears here with its live employee handoff pipeline.')}</span>
        </div>
      ) : (
        <div className="gah-sw-board-cols">
          {BOARD_COLUMNS.map(col => {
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
                    <div className="gah-sw-col-empty">
                      {isOver ? T('松手移入此列', 'Drop here') : T('暂无任务', 'No tasks')}
                    </div>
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
                    const showLatestSeparately = Boolean(t.note?.trim() && lm && col.key !== 'done');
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
                        onClick={() => setSelectedId(t.id)}
                      >
                        <div className="gah-sw-kcard-head">
                          <strong className="gah-sw-kcard-title">{t.title || t.id}</strong>
                          {running ? (
                            <span className="gah-sw-kcard-live"><span className="gah-sw-dot running" />{T('运行中', 'Live')}</span>
                          ) : errored && col.key !== 'done' ? (
                            <span className="gah-sw-kcard-alert">{T('需处理', 'Alert')}</span>
                          ) : null}
                        </div>

                        {bodyText ? (
                          <p className="gah-sw-kcard-summary" title={bodyText}>{bodyText}</p>
                        ) : null}

                        {showLatestSeparately && lm ? (
                          <div className="gah-sw-kcard-handoff-quote" title={lm.text}>
                            <span>{actorLabel(lm.from)} → {actorLabel(lm.to)}</span>
                            <span className="gah-sw-kcard-quote-txt">{lm.text.replace(/\s+/g, ' ').slice(0, 76)}</span>
                          </div>
                        ) : null}

                        {checklist.length > 0 ? (
                          <div className="gah-sw-kcard-prog" title={T(`已完成 ${checkDone}/${checklist.length} 项`, `${checkDone}/${checklist.length} completed`)}>
                            <div className="gah-sw-kcard-prog-track">
                              <div className={`gah-sw-kcard-prog-fill${checkDone === checklist.length ? ' full' : ''}`} style={{ width: `${checkPct}%` }} />
                            </div>
                            <span className="gah-sw-kcard-prog-num">{checkDone}/{checklist.length}</span>
                          </div>
                        ) : null}

                        {chain.length > 0 ? (
                          <div className="gah-sw-pipeline" aria-label={T('交接链路', 'Handoff pipeline')}>
                            {chain.map((name, idx) => {
                              const m = memberMap.get(name)!;
                              const isRunning = m.status === 'running' || m.status === 'starting';
                              const isErr = m.status === 'error';
                              const isPassed = col.key === 'done' || (!isRunning && !isErr && ownerIdx >= 0 && idx < ownerIdx);
                              const isCurrent = name === t.current_owner && col.key !== 'done';
                              return (
                                <span key={name} className="gah-sw-pipe-seg">
                                  {idx > 0 ? <span className="gah-sw-pipe-arrow" aria-hidden="true">→</span> : null}
                                  <button
                                    type="button"
                                    className={`gah-sw-pipe-node${isRunning ? ' is-running' : isErr ? ' is-error' : isPassed ? ' is-passed' : isCurrent ? ' is-current' : ''}`}
                                    title={T(`点击进入 ${name} 的会话`, `Open ${name}'s session`)}
                                    onClick={e => {
                                      e.stopPropagation();
                                      void openSession(m.session, `${name} · ${t.title || t.id}`);
                                    }}
                                  >
                                    {isPassed ? (
                                      <span className="gah-sw-pipe-check" aria-hidden="true">✓</span>
                                    ) : (
                                      <span className={`gah-sw-dot ${m.status}`} />
                                    )}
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
                                title={T('唤醒老板立即开工推进此任务', 'Wake Boss to start this task')}
                                onClick={e => {
                                  e.stopPropagation();
                                  void post('thread', { action: 'dispatch', thread: t.id, to: 'boss' });
                                }}
                              >
                                {T('派给老板', 'Dispatch')}
                              </button>
                            ) : col.key === 'blocked' ? (
                              <>
                                <button
                                  type="button"
                                  className="gah-sw-kcard-act warn"
                                  disabled={busy}
                                  title={T('唤醒老板排查并恢复推进', 'Wake Boss to unblock')}
                                  onClick={e => {
                                    e.stopPropagation();
                                    void post('thread', { action: 'dispatch', thread: t.id, to: 'boss' });
                                  }}
                                >
                                  {T('唤醒处理', 'Unblock')}
                                </button>
                                <button
                                  type="button"
                                  className="gah-sw-kcard-act"
                                  disabled={busy}
                                  onClick={e => {
                                    e.stopPropagation();
                                    void moveThread(t.id, 'done');
                                  }}
                                >
                                  {T('完成', 'Done')}
                                </button>
                              </>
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
                                {T('重开', 'Reopen')}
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

      {selected ? (
        <ThreadDetailDrawer
          thread={selected}
          view={view}
          busy={busy}
          api={api}
          post={post}
          openSession={openSession}
          onClose={() => setSelectedId(null)}
          onOpenFeed={onOpenFeed}
        />
      ) : null}
    </div>
  );
}

const BOARD_COLUMNS = THREAD_STATUS_META;

function ActivityFeed({
  view, openSession, threadFilter, onThreadFilter,
}: {
  view: View; openSession: (id: string, title?: string) => Promise<void>;
  threadFilter: string; onThreadFilter: (tid: string) => void;
}) {
  const feedRef = useRef<HTMLDivElement>(null);
  const threadCounts = useMemo(() => {
    const counts = new Map<string, number>();
    for (const m of view.messages) counts.set(m.thread, (counts.get(m.thread) || 0) + 1);
    return counts;
  }, [view.messages]);
  const visibleThreads = useMemo(
    () => view.threads.filter(t => (threadCounts.get(t.id) || 0) > 0 || t.id === threadFilter),
    [view.threads, threadCounts, threadFilter],
  );
  const filtered = useMemo(
    () => (threadFilter === 'all' ? view.messages : view.messages.filter(m => m.thread === threadFilter)),
    [view.messages, threadFilter],
  );

  useEffect(() => {
    const el = feedRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [filtered.length]);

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
    <div className="gah-sw-feed-wrap">
      {visibleThreads.length > 1 ? (
        <div className="gah-sw-threads-bar">
          <div className="gah-sw-threads" role="group" aria-label={T('按事项筛选', 'Filter by thread')}>
            <button type="button" className={threadFilter === 'all' ? 'active' : ''} onClick={() => onThreadFilter('all')}>
              <span>{T('全部事项', 'All threads')}</span>
              <span className="gah-sw-chip-n">{view.messages.length}</span>
            </button>
            {visibleThreads.map(t => {
              const cnt = threadCounts.get(t.id) || 0;
              return (
                <button key={t.id} type="button" className={threadFilter === t.id ? 'active' : ''} onClick={() => onThreadFilter(t.id)}>
                  <span>{t.title || t.id}</span>
                  {cnt > 0 ? <span className="gah-sw-chip-n">{cnt}</span> : null}
                </button>
              );
            })}
          </div>
        </div>
      ) : null}
      <div className="gah-sw-feed" ref={feedRef}>
        <div className="gah-sw-feed-inner">
          {!filtered.length ? (
            <div className="gah-sw-empty">
              <b>{T('暂无协作流水账', 'No team activity yet')}</b>
              <span>{T('给老板下达目标后，招人、派活以及员工之间的直接交接都会实时直播在这里。', 'Once you give the Boss a goal, hiring, delegation, and employee-to-employee handoffs stream live here.')}</span>
            </div>
          ) : filtered.map(m => {
            if (m.kind === 'system') {
              return (
                <article key={m.id} className="gah-sw-msg kind-system">
                  <div className="gah-sw-sys-row">
                    <SystemDotIcon />
                    <div className="gah-sw-sys-content">
                      <span className="gah-sw-sys-actor">{actorLabel(m.from)}</span>
                      <span className="gah-sw-sys-sep" aria-hidden="true">·</span>
                      <div className="gah-sw-sys-text">{renderSystemText(m.text)}</div>
                      {m.thread && m.thread !== 'main' ? <span className="gah-sw-thread-chip">#{m.thread}</span> : null}
                    </div>
                    <time className="gah-sw-time">{fmtTime(m.created)}</time>
                  </div>
                </article>
              );
            }
            const showFromJump = Boolean(m.from_session && m.from !== 'boss' && m.from !== 'user' && m.from !== 'system');
            const showToJump = Boolean(m.to_session && m.to !== 'boss' && m.to !== 'user' && m.to !== 'system');
            return (
              <article key={m.id} className={`gah-sw-msg kind-${m.kind}`}>
                <div className="gah-sw-msg-head">
                  <div className="gah-sw-msg-route">
                    <span className={`gah-sw-avatar tone-${actorTone(m.from)}`} aria-hidden="true">{actorInitial(m.from)}</span>
                    <span className="gah-sw-actor from">{actorLabel(m.from)}</span>
                    <span className="gah-sw-arrow" aria-hidden="true">→</span>
                    <span className={`gah-sw-actor to tone-${actorTone(m.to)}`}>{actorLabel(m.to)}</span>
                    {kindTag(m.kind)}
                    {m.thread && m.thread !== 'main' ? <span className="gah-sw-thread-chip">#{m.thread}</span> : null}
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
                <FeedBody text={m.text} />
              </article>
            );
          })}
        </div>
      </div>
    </div>
  );
}

function RosterPanel({ view, state, busy, api, post, openSession }: {
  view: View; state: HostState; busy: boolean; api: PluginAPI;
  post: <T = unknown>(path: string, body?: Record<string, unknown>) => Promise<T | null>;
  openSession: (id: string, title?: string) => Promise<void>;
}) {
  const [catalog, setCatalog] = useState<Catalog | null>(null);
  useEffect(() => {
    let alive = true;
    api.post<Catalog>('models', { session_id: view.id }).then(res => {
      if (alive && res) setCatalog(res);
    }).catch(() => {});
    return () => { alive = false; };
  }, [api, view.id]);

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
              const availableAcp = (catalog?.acp_agents || []).filter(a => a.available);
              const knownModel = !currentModel
                || Boolean(catalog?.models.some(r => (r.key || r.name) === currentModel))
                || availableAcp.some(a => a.model === currentModel);
              const effortOptions = m.effort && !baseEfforts.includes(m.effort)
                ? [...baseEfforts, m.effort]
                : baseEfforts;
              const showSummary = Boolean(m.summary && m.summary !== m.role);
              const showSub = showSummary || m.threads.length > 0;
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
                            className="gah-sw-model-select"
                            aria-label={T(`为 ${m.name} 选择模型`, `Model for ${m.name}`)}
                            value={currentModel}
                            disabled={busy}
                            onChange={e => void post('model', { name: m.name, model: e.target.value })}
                          >
                            <option value="">{T('跟随老板模型', 'Inherit Boss')}</option>
                            {!knownModel ? (
                              <option value={currentModel}>{m.model || currentModel}</option>
                            ) : null}
                            {catalog.models.map(r => (
                              <option key={r.key || r.name} value={r.key || r.name}>{r.name}</option>
                            ))}
                            {availableAcp.map(a => (
                              <option key={a.model} value={a.model}>{`ACP: ${a.name}`}</option>
                            ))}
                          </select>
                        ) : (
                          <span className="gah-sw-model-tag">{m.model || T('默认模型', 'Default')}</span>
                        )}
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
                      {m.threads.length ? (
                        <div className="gah-sw-member-threads">
                          {m.threads.map(slot => (
                            <button
                              key={slot.thread}
                              type="button"
                              className={`gah-sw-slot ${slot.status}`}
                              onClick={() => void openSession(slot.session, `${m.name} · ${slot.title}`)}
                              title={slot.error || T('点击进入该员工在这个事项中的完整会话', 'Open this employee session')}
                            >
                              <span className={`gah-sw-dot ${slot.status}`} />
                              <span className="gah-sw-slot-title">{slot.title || slot.thread}</span>
                              <small>{slot.runs}</small>
                              <JumpIcon />
                            </button>
                          ))}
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
  const [tab, setTab] = useState<'board' | 'feed' | 'roster' | 'boss' | 'schedules'>('board');
  const [feedThread, setFeedThread] = useState<string>('all');
  const [creatingTask, setCreatingTask] = useState(false);
  const position = useMemo(() => createRef<MessageWindowPosition>(), [sid]);
  const view = data?.view;

  if (!sid || !view || (!view.enabled && !view.messages.length && !view.members.length)) return null;

  const boardCount = (view.threads || []).filter(isBoardThread).length;
  const runningWorkers = view.members.reduce((sum, m) => sum + (m.running_threads || 0), 0);
  const label = runningWorkers > 0
    ? T(`团队动态 (${runningWorkers} 运行中)`, `Team Activity (${runningWorkers})`)
    : T('团队动态', 'Team Activity');

  const openFeedForThread = (tid: string) => {
    setFeedThread(tid);
    setTab('feed');
  };

  return (
    <ViewPanel api={api} label={label} order={6} className="gah-sw-view">
      <div className="gah-sw-shell">
        <div className="gah-sw-toolbar">
          <div className="gah-sw-toolbar-inner">
            <div className="gah-sw-subtabs" role="tablist">
              <button type="button" role="tab" aria-selected={tab === 'board'} className={tab === 'board' ? 'active' : ''} onClick={() => setTab('board')}>
                <span>{T('任务看板', 'Board')}</span>
                <span className="gah-sw-tab-count">{boardCount}</span>
              </button>
              <button type="button" role="tab" aria-selected={tab === 'feed'} className={tab === 'feed' ? 'active' : ''} onClick={() => setTab('feed')}>
                <span>{T('协作流水账', 'Activity')}</span>
                <span className="gah-sw-tab-count">{view.messages.length}</span>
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
              {tab === 'board' ? (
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
          {tab === 'board' ? (
            <KanbanBoard
              view={view}
              busy={busy}
              api={api}
              post={post}
              openSession={openSession}
              onOpenFeed={openFeedForThread}
              creating={creatingTask}
              onCreatingChange={setCreatingTask}
            />
          ) : null}
          {tab === 'feed' ? (
            <ActivityFeed view={view} openSession={openSession} threadFilter={feedThread} onThreadFilter={setFeedThread} />
          ) : null}
          {tab === 'roster' ? <RosterPanel view={view} state={state} busy={busy} api={api} post={post} openSession={openSession} /> : null}
          {tab === 'boss' && view.me === 'boss' ? (
            <div className="gah-sw-pane gah-sw-pane-proc">
              <BossProcessLog key={sid} sid={sid} messages={state.messages ?? []} position={position} />
            </div>
          ) : null}
          {tab === 'schedules' ? <SchedulesPanel view={view} busy={busy} post={post} /> : null}
        </div>
      </div>
    </ViewPanel>
  );
}

function SwarmPlugin({ api }: { api: PluginAPI }) {
  useEffect(() => api.mount('composer-menu', <Toggle api={api} />), [api]);
  useEffect(() => api.mount('header', <HeaderPanel api={api} />), [api]);
  useEffect(() => api.mount('composer-top', <ComposerTop api={api} />), [api]);
  return <TeamActivityView api={api} />;
}

defineReact('swarm', SwarmPlugin);
