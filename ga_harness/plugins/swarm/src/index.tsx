import { createRef, useEffect, useMemo, useRef, useState, type RefObject } from 'react';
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
type ThreadInfo = { id: string; title: string; created: number; updated: number; peer_hops: number; escalated?: boolean };
type FeedMessage = {
  id: number; thread: string; from: string; to: string; text: string;
  kind: 'message' | 'report' | 'question' | 'answer' | 'system' | 'schedule';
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
type View = {
  id: string; me: string; my_thread?: string | null; enabled: boolean; paused: boolean; workspace: string;
  boss: { session: string; status: string; runs: number; error?: string; pending: number };
  members: Member[]; threads: ThreadInfo[]; messages: FeedMessage[]; total_messages: number;
  questions: Question[]; schedules: Schedule[];
};
type SwarmState = {
  enabled: string[]; members: Record<string, { swarm: string; name: string; thread?: string }>;
  current?: string; view?: View | null; running?: number; running_workers?: number; persistence_error?: string | null;
};
type ModelRow = { key?: string | null; name: string; model?: string | null };
type AgentRow = { name: string; model: string; available: boolean; models: string[] };
type Catalog = { models: ModelRow[]; acp_agents?: AgentRow[] };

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

const STATUS_LABEL: Record<string, [string, string]> = {
  running: ['运行中', 'Running'],
  starting: ['启动中', 'Starting'],
  queued: ['排队中', 'Queued'],
  recovering: ['重试中', 'Retrying'],
  idle: ['空闲', 'Idle'],
  error: ['出错', 'Error'],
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
      <div className="gah-sw-qtext">{q.question}</div>
      {q.options?.length ? (
        <div className="gah-sw-qopts">
          {q.options.map((opt, idx) => (
            <button key={idx} type="button" className="gah-sw-opt" disabled={busy} onClick={() => void submit(opt)}>
              {opt}
            </button>
          ))}
        </div>
      ) : null}
      <form className="gah-sw-qform" onSubmit={e => { e.preventDefault(); void submit(draft); }}>
        <input
          type="text"
          value={draft}
          disabled={busy}
          onChange={e => setDraft(e.target.value)}
          placeholder={T('输入你的答复，回车发送给老板（不会打断其他员工）…', 'Reply to boss (teammates keep working)…')}
        />
        <button type="submit" className="primary" disabled={busy || !draft.trim()}>{T('回复', 'Reply')}</button>
      </form>
    </div>
  );
}

function ComposerTop({ api }: { api: PluginAPI }) {
  const { data, sid, busy, post, openSession } = useSwarm(api);
  const activeView = useViews().active;
  const view = data?.view;
  if (!sid || !view) return null;

  // Inside an employee session: show a crisp back-to-boss bar.
  if (view.me !== 'boss') {
    return (
      <div className="gah-sw-strip member-banner">
        <span className="gah-sw-dot idle" />
        <span className="gah-sw-strip-text">
          {T(`团队员工：${view.me}`, `Team employee: ${view.me}`)}
          {view.my_thread ? ` · ${T('事项', 'Thread')}: ${view.my_thread}` : ''}
        </span>
        <button type="button" onClick={() => void openSession(view.id, T('老板会话', 'Boss session'))}>
          {T('返回老板会话', 'Back to Boss')}
        </button>
      </div>
    );
  }

  if (!view.enabled || activeView !== CHAT_VIEW) return null;

  const pendingQuestions = (view.questions || []).filter(q => q.status === 'pending');
  const runningWorkers = view.members.reduce((sum, m) => sum + (m.running_threads || 0), 0);
  const anyRunning = runningWorkers > 0 || view.boss.status === 'running';
  const latest = [...(view.messages || [])].reverse().find(m => m.kind === 'message' || m.kind === 'schedule');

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
      <div className="gah-sw-strip">
        <span className={`gah-sw-dot ${view.paused ? 'paused' : anyRunning ? 'running' : 'idle'}`} />
        <span className="gah-sw-strip-label">
          {view.paused ? T('团队已暂停', 'Team paused') : anyRunning ? T('团队运转中', 'Team working') : T('团队待命', 'Team idle')}
        </span>
        <span className="gah-sw-strip-meta">
          {T(`${view.members.length} 名员工`, `${view.members.length} member(s)`)}
          {runningWorkers > 0 ? T(` · ${runningWorkers} 干活中`, ` · ${runningWorkers} active`) : ''}
          {view.total_messages > 0 ? T(` · ${view.total_messages} 条动态`, ` · ${view.total_messages} msgs`) : ''}
        </span>
        {latest ? (
          <span className="gah-sw-strip-latest" title={latest.text}>
            <b>{actorLabel(latest.from)} → {actorLabel(latest.to)}</b>：{latest.text.replace(/\s+/g, ' ').slice(0, 72)}
          </span>
        ) : null}
        <div className="gah-sw-strip-actions">
          <button type="button" onClick={() => views.select(api.name)}>{T('团队动态', 'Team Activity')}</button>
          <button type="button" disabled={busy} onClick={() => void post('pause', { paused: !view.paused })}>
            {view.paused ? T('恢复', 'Resume') : T('暂停', 'Pause')}
          </button>
        </div>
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

function ActivityFeed({ view, openSession }: { view: View; openSession: (id: string, title?: string) => Promise<void> }) {
  const [threadFilter, setThreadFilter] = useState<string>('all');
  const feedRef = useRef<HTMLDivElement>(null);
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
      case 'answer': return <span className="gah-sw-badge ok">{T('答复', 'Answer')}</span>;
      case 'schedule': return <span className="gah-sw-badge info">{T('定时', 'Schedule')}</span>;
      case 'system': return <span className="gah-sw-badge muted">{T('动态', 'System')}</span>;
      default: return null;
    }
  };

  return (
    <div className="gah-sw-feed-wrap">
      {view.threads.length > 1 ? (
        <div className="gah-sw-threads">
          <button type="button" className={threadFilter === 'all' ? 'active' : ''} onClick={() => setThreadFilter('all')}>
            {T('全部事项', 'All threads')} ({view.messages.length})
          </button>
          {view.threads.map(t => (
            <button key={t.id} type="button" className={threadFilter === t.id ? 'active' : ''} onClick={() => setThreadFilter(t.id)}>
              {t.title || t.id}
            </button>
          ))}
        </div>
      ) : null}
      <div className="gah-sw-feed" ref={feedRef}>
        {!filtered.length ? (
          <div className="gah-sw-empty">
            <b>{T('暂无协作流水账', 'No team activity yet')}</b>
            <span>{T('给老板下达目标后，招人、派活以及员工之间的直接交接都会实时直播在这里。', 'Once you give the Boss a goal, hiring, delegation, and employee-to-employee handoffs stream live here.')}</span>
          </div>
        ) : filtered.map(m => (
          <article key={m.id} className={`gah-sw-msg kind-${m.kind}`}>
            <header className="gah-sw-msg-head">
              <span className="gah-sw-actor from">{actorLabel(m.from)}</span>
              <span className="gah-sw-arrow">→</span>
              <span className="gah-sw-actor to">{actorLabel(m.to)}</span>
              {kindTag(m.kind)}
              {m.thread && m.thread !== 'main' ? <span className="gah-sw-thread-chip">#{m.thread}</span> : null}
              <span className="gah-sw-time">{fmtTime(m.created)}</span>
              <div className="gah-sw-msg-jumps">
                {m.from_session && m.from !== 'boss' && m.from !== 'user' && m.from !== 'system' ? (
                  <button type="button" onClick={() => void openSession(m.from_session!, m.from)}>
                    {T(`看 ${m.from}`, `Open ${m.from}`)}
                  </button>
                ) : null}
                {m.to_session && m.to !== 'boss' && m.to !== 'user' && m.to !== 'system' ? (
                  <button type="button" onClick={() => void openSession(m.to_session!, m.to)}>
                    {T(`看 ${m.to}`, `Open ${m.to}`)}
                  </button>
                ) : null}
              </div>
            </header>
            <div className="gah-sw-msg-body">{m.text}</div>
          </article>
        ))}
      </div>
    </div>
  );
}

function RosterPanel({ view, busy, api, post, openSession }: {
  view: View; busy: boolean; api: PluginAPI;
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

  return (
    <div className="gah-sw-roster">
      <div className="gah-sw-card boss-card">
        <div className="gah-sw-card-head">
          <span className={`gah-sw-dot ${view.boss.status}`} />
          <strong>{T('老板（本会话）', 'Boss (this session)')}</strong>
          <span className="gah-sw-status">{statusText(view.boss.status)}</span>
          <span className="gah-sw-runs">{T(`${view.boss.runs} 轮`, `${view.boss.runs} runs`)}</span>
          {view.me !== 'boss' ? (
            <button type="button" onClick={() => void openSession(view.id, T('老板会话', 'Boss'))}>{T('打开会话', 'Open')}</button>
          ) : null}
        </div>
        {view.boss.error ? <div className="gah-sw-err">{view.boss.error}</div> : null}
      </div>

      {!view.members.length ? (
        <div className="gah-sw-empty">
          <b>{T('老板还没有招募员工', 'No employees hired yet')}</b>
          <span>{T('直接告诉老板你的目标，老板会根据需要自行招募员工并分工。', 'Tell the Boss your goal and they will hire employees as needed.')}</span>
        </div>
      ) : view.members.map(m => {
        const currentModel = m.model_key || m.model || '';
        return (
          <div key={m.name} className="gah-sw-card" data-member={m.name}>
            <div className="gah-sw-card-head">
              <span className={`gah-sw-dot ${m.status}`} />
              <strong>{m.name}</strong>
              <span className="gah-sw-role">{m.role}</span>
              <span className="gah-sw-status">{statusText(m.status)}</span>
              <div className="gah-sw-card-actions">
                {catalog ? (
                  <select
                    aria-label={T(`为 ${m.name} 选择模型`, `Model for ${m.name}`)}
                    value={currentModel}
                    disabled={busy}
                    onChange={e => void post('model', { name: m.name, model: e.target.value })}
                  >
                    <option value="">{T('跟随老板默认模型', 'Inherit Boss model')}</option>
                    {catalog.models.map(r => (
                      <option key={r.key || r.name} value={r.key || r.name}>{r.name}</option>
                    ))}
                    {(catalog.acp_agents || []).filter(a => a.available).map(a => (
                      <option key={a.model} value={a.model}>{`ACP: ${a.name}`}</option>
                    ))}
                  </select>
                ) : (
                  <span className="gah-sw-model-tag">{m.model || T('默认模型', 'Default')}</span>
                )}
                {m.running_threads > 0 ? (
                  <button type="button" className="danger" disabled={busy} onClick={() => void post('cancel', { member: m.name })}>
                    {T('停止', 'Stop')}
                  </button>
                ) : null}
                <button type="button" className="danger" disabled={busy} onClick={() => void post('remove', { name: m.name })}>
                  {T('移除', 'Remove')}
                </button>
              </div>
            </div>
            {m.summary && m.summary !== m.role ? <div className="gah-sw-summary">{m.summary}</div> : null}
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
                    <span>{slot.title || slot.thread}</span>
                    <small>{statusText(slot.status)} · {slot.runs}</small>
                  </button>
                ))}
              </div>
            ) : (
              <div className="gah-sw-muted">{T('尚未派活', 'No tasks assigned yet')}</div>
            )}
          </div>
        );
      })}
    </div>
  );
}

function SchedulesPanel({ view, busy, post }: {
  view: View; busy: boolean;
  post: <T = unknown>(path: string, body?: Record<string, unknown>) => Promise<T | null>;
}) {
  if (!view.schedules.length) {
    return (
      <div className="gah-sw-empty">
        <b>{T('暂无定时巡检', 'No recurring schedules')}</b>
        <span>{T('老板可按业务需要自行设定定时巡检或定期复盘。', 'The Boss can set self-driving schedules for periodic check-ins or retrospectives.')}</span>
      </div>
    );
  }
  return (
    <div className="gah-sw-schedules">
      {view.schedules.map(s => (
        <div key={s.id} className={`gah-sw-card${s.enabled ? '' : ' disabled'}`}>
          <div className="gah-sw-card-head">
            <span className={`gah-sw-dot ${s.enabled ? 'running' : 'idle'}`} />
            <strong>{s.title}</strong>
            <span className="gah-sw-badge info">{T(`每 ${fmtInterval(s.interval_seconds)}`, `Every ${fmtInterval(s.interval_seconds)}`)}</span>
            <span className="gah-sw-runs">{T(`已触发 ${s.runs} 次`, `${s.runs} run(s)`)}</span>
            <div className="gah-sw-card-actions">
              <button type="button" disabled={busy} onClick={() => void post('schedule', { action: 'toggle', id: s.id, enabled: !s.enabled })}>
                {s.enabled ? T('停用', 'Pause') : T('启用', 'Enable')}
              </button>
              <button type="button" className="danger" disabled={busy} onClick={() => void post('schedule', { action: 'remove', id: s.id })}>
                {T('删除', 'Delete')}
              </button>
            </div>
          </div>
          <div className="gah-sw-summary">{s.prompt}</div>
        </div>
      ))}
    </div>
  );
}

function TeamActivityView({ api }: { api: PluginAPI }) {
  const { state, data, sid, busy, post, openSession } = useSwarm(api);
  const [tab, setTab] = useState<'feed' | 'roster' | 'boss' | 'schedules'>('feed');
  const position = useMemo(() => createRef<MessageWindowPosition>(), [sid]);
  const view = data?.view;

  if (!sid || !view || (!view.enabled && !view.messages.length && !view.members.length)) return null;

  const runningWorkers = view.members.reduce((sum, m) => sum + (m.running_threads || 0), 0);
  const label = runningWorkers > 0
    ? T(`团队动态 (${runningWorkers} 运行中)`, `Team Activity (${runningWorkers})`)
    : T('团队动态', 'Team Activity');

  return (
    <ViewPanel api={api} label={label} order={6} className="gah-sw-view">
      <div className="gah-sw-shell">
        <div className="gah-sw-toolbar">
          <div className="gah-sw-subtabs" role="tablist">
            <button type="button" role="tab" aria-selected={tab === 'feed'} className={tab === 'feed' ? 'active' : ''} onClick={() => setTab('feed')}>
              {T('协作流水账', 'Activity')} ({view.messages.length})
            </button>
            <button type="button" role="tab" aria-selected={tab === 'roster'} className={tab === 'roster' ? 'active' : ''} onClick={() => setTab('roster')}>
              {T('员工花名册', 'Roster')} ({view.members.length})
            </button>
            {view.me === 'boss' ? (
              <button type="button" role="tab" aria-selected={tab === 'boss'} className={tab === 'boss' ? 'active' : ''} onClick={() => setTab('boss')}>
                {T('老板执行过程', 'Boss Log')}
              </button>
            ) : null}
            <button type="button" role="tab" aria-selected={tab === 'schedules'} className={tab === 'schedules' ? 'active' : ''} onClick={() => setTab('schedules')}>
              {T('定时巡检', 'Schedules')} ({view.schedules.length})
            </button>
          </div>
          <div className="gah-sw-controls">
            {view.me !== 'boss' ? (
              <button type="button" onClick={() => void openSession(view.id, T('老板会话', 'Boss'))}>
                {T('返回老板会话', 'Back to Boss')}
              </button>
            ) : null}
            <button type="button" disabled={busy} onClick={() => void post('pause', { paused: !view.paused })}>
              {view.paused ? T('恢复团队', 'Resume team') : T('暂停团队', 'Pause team')}
            </button>
          </div>
        </div>

        <div className="gah-sw-body">
          {tab === 'feed' ? <ActivityFeed view={view} openSession={openSession} /> : null}
          {tab === 'roster' ? <RosterPanel view={view} busy={busy} api={api} post={post} openSession={openSession} /> : null}
          {tab === 'boss' && view.me === 'boss' ? (
            <BossProcessLog key={sid} sid={sid} messages={state.messages ?? []} position={position} />
          ) : null}
          {tab === 'schedules' ? <SchedulesPanel view={view} busy={busy} post={post} /> : null}
        </div>
      </div>
    </ViewPanel>
  );
}

function SwarmPlugin({ api }: { api: PluginAPI }) {
  useEffect(() => api.mount('composer-menu', <Toggle api={api} />), [api]);
  useEffect(() => api.mount('composer-top', <ComposerTop api={api} />), [api]);
  return <TeamActivityView api={api} />;
}

defineReact('swarm', SwarmPlugin);
