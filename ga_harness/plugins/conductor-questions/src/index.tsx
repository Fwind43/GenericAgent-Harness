import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { CHAT_VIEW, defineReact, errorText, host, Icon, PagePanel, pages, PluginSlot, registerMessageNotice, T, useHost, useOperation, usePages, useViews, views, type HostState, type PluginAPI } from '@gah/sdk';

type QuestionSummary = { pending: number; by_session: Record<string, number>; revision: string | number };
const statuses = ['pending', 'answered', 'resolved'] as const;
type Status = typeof statuses[number];
type Round = {
  round: number; question: string; context?: string; options?: string[];
  created: number; answer?: string; answered_at?: number;
};
type Question = Omit<Round, 'round'> & {
  round?: number; history?: Round[];
  id: string; parent: string; task_id?: string;
  status: Status; resolution?: string; resolved_at?: number;
  session_title?: string; project_name?: string; disabled?: boolean;
};
type Result = { items: Question[]; total: number; counts: Record<Status, number> };
type Reply = { text: string; sending?: boolean; sent?: boolean; error?: string };
const limit = 12;
const maxAnswer = 4000;
const viewId = 'conductor-questions';
const title = (n: number) => `${T('问题单', 'Questions')} (${n})`;
const statusName = (status: Status) => ({ pending: T('待回复', 'Pending'), answered: T('已回复', 'Answered'),
  resolved: T('已解决', 'Resolved') })[status];
const keyOf = (q: Question) => JSON.stringify([q.parent, q.id, q.round ?? 1]);
const roundName = (n: number) => T(`第 ${n} 轮`, `Round ${n}`);
const canReply = (q: Question) => q.status === 'pending' && !q.disabled && !!q.parent && !!q.id
  && (q.round === undefined || (Number.isSafeInteger(q.round) && q.round > 0));

// All three surfaces can unmount while a reply is in flight. Keep drafts and locks above
// them, keyed by the actual destination, never by the session currently on screen.
function useReplies(api: PluginAPI) {
  const [drafts, setDrafts] = useState<Record<string, Reply>>({});
  const locked = useRef(new Set<string>());
  const [change, setChange] = useState(0);
  function update(key: string, reply: Reply) {
    setDrafts(old => ({ ...old, [key]: reply }));
  }
  function refresh() {
    setChange(n => n + 1);
    void host.refresh().catch(error => host.report(error));
  }
  async function send(q: Question) {
    const key = keyOf(q), text = drafts[key]?.text ?? '';
    if (!canReply(q) || !text.trim() || text.length > maxAnswer || locked.current.has(key)) return;
    locked.current.add(key);
    update(key, { text, sending: true });
    try {
      const result = await api.post<{ ok: boolean; error?: string }>('question_answer', {
        session_id: q.parent, question_id: q.id, round: q.round, answer: text.trim(),
      });
      if (api.signal.aborted) return;
      if (result.ok !== true) throw new Error(result.error || T('回复未确认，请检查最新轮次', 'Reply not confirmed. Check the latest round.'));
      // A delayed list response must not re-enable a successful submission.
      update(key, { text: '', sent: true });
    } catch (error) {
      if (api.signal.aborted) return;
      locked.current.delete(key);
      update(key, { text, error: errorText(error) });
      // Refresh may replace this row (e.g. a stale round), taking its inline error with it.
      api.notice(`${T('回复失败', 'Reply failed')} #${q.id} · ${roundName(q.round ?? 1)}: ${errorText(error)}`);
    }
    refresh();
  }
  return { drafts, update, send, change, refresh };
}

type BoardProps = { api: PluginAPI; summary: QuestionSummary; replies: ReturnType<typeof useReplies>; parent?: string };
type ChatLink = { open: (q: Question) => void; busy: boolean; current?: string };

function QuestionCenter({ api, summary, parent }: Omit<BoardProps, 'replies'>) {
  const replies = useReplies(api);
  const { state, switchingSession, changing } = useHost();
  const { busy, run } = useOperation(api, !!state.parallel_runs);
  const [target, setTarget] = useState<Question>();
  const page = pages.current(usePages());
  const chat = useViews().active === CHAT_VIEW && !page;
  const sid = state.session_id;

  function open(q: Question) {
    const id = q.parent;
    const snapshot = host.getSnapshot();
    if (!id || snapshot.switchingSession || snapshot.changing) return;
    if (snapshot.state.session_id === id) { setTarget(q); return; }
    void run(async () => {
      const finish = api.beginSessionSwitch({ id, title: q.session_title || id });
      try {
        const next = await api.host.post<HostState>('/api/sessions', { action: 'select', id });
        if (api.signal.aborted) return;
        if (next.session_id !== id) throw new Error(T('未能打开原会话', 'Could not open the original session'));
        api.setState(next, true);
        if (pages.current()?.id === api.name) setTarget(q);
      } finally { finish(); }
    });
  }

  // The script itself reloads on hot enable. Default once per parent in this
  // document, without taking the user out of chat when the same tab remounts.
  useLayoutEffect(() => {
    const key = Symbol.for('gah.conductor-questions.defaultParent');
    const page = document as Document & { [key]?: string };
    if (parent && page[key] !== parent) views.select(viewId);
    page[key] = parent;
  }, [parent]);

  // Run after the session tab's default selection, even if the host snapshot and
  // the navigation arrive in one commit. Never carry a quote into another chat.
  useLayoutEffect(() => {
    if (!target) return;
    if (target.parent !== sid) { setTarget(undefined); return; }
    views.select(CHAT_VIEW);
    pages.home();
    if (!canReply(target) || parent !== sid) setTarget(undefined);
  }, [target, sid, parent]);
  const sent = target && replies.drafts[keyOf(target)]?.sent;
  useEffect(() => { if (sent) setTarget(undefined); }, [sent]);
  const link = { open, busy: !!switchingSession || busy, current: !switchingSession && !changing ? sid : undefined };
  return <>
    {parent && <SessionQuestions api={api} summary={summary} replies={replies} parent={parent} />}
    {parent && chat && !switchingSession && (!!summary.by_session[parent] || !!target) && <PluginSlot api={api} name="composer-top">
      <ChatQuestions key={parent} api={api} summary={summary} replies={replies} parent={parent}
        target={target?.parent === parent ? target : undefined} select={setTarget} />
    </PluginSlot>}
    <PagePanel api={api} label={title(summary.pending)} icon="conductor-questions" order={10}>
      <Board api={api} summary={summary} replies={replies} link={link} />
    </PagePanel>
  </>;
}

function SessionQuestions(props: BoardProps & { parent: string }) {
  const { api, parent, summary } = props;
  const pending = summary.by_session[parent] ?? 0;
  const visible = useViews().active === viewId;
  const covered = !!pages.current(usePages());
  // Replace the label in place. Unregistering on count changes would reset the view to chat.
  const unregister = useRef<() => void>(undefined);
  useLayoutEffect(() => {
    unregister.current = views.register({ id: viewId, order: 4, label: title(pending), composer: false });
  }, [pending]);
  useLayoutEffect(() => () => unregister.current?.(), []);
  return <PluginSlot api={api} name="view">
    <section className="gah-view" id={'gah-view-' + viewId} role="tabpanel" aria-labelledby={'gah-view-tab-' + viewId} hidden={!visible}>
      {visible && <Board key={parent} {...props} covered={covered} />}
    </section>
  </PluginSlot>;
}

function useQuestionList({ api, summary, replies, parent }: BoardProps, covered = false, seek?: string) {
  const [status, setStatus] = useState<Status>('pending');
  const [offset, setOffset] = useState(0);
  const [data, setData] = useState<Result>();
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const pending = parent ? summary.by_session[parent] ?? 0 : summary.pending;

  useEffect(() => {
    if (covered) return;
    let stale = false;
    setLoading(true);
    setError('');
    const scope = parent ? { session_id: parent } : {};
    api.post<Result>('questions', { ...scope, status, offset, limit }).then(result => {
      if (stale) return;
      if (offset && offset >= result.total) {
        setOffset(Math.max(0, Math.ceil(result.total / limit) - 1) * limit);
        setData(undefined);
        return;
      }
      // A link from a later global page may point beyond the first session page.
      // Revalidate the full destination before offering a reply to a quoted question.
      if (seek && !result.items.some(q => keyOf(q) === seek) && offset + limit < result.total) {
        setOffset(offset + limit);
        setData(undefined);
        return;
      }
      setData(result);
      setLoading(false);
    }).catch(reason => {
      if (stale) return;
      setError(errorText(reason));
      setLoading(false);
    });
    return () => { stale = true; };
  }, [api, parent, covered, status, offset, summary.revision, pending, replies.change, seek]);

  function navigate(next: Status, start: number) {
    if (next === status && start === offset) return;
    setStatus(next);
    setOffset(start);
    setLoading(true);
    setError('');
    setData(undefined);
  }
  return { status, offset, data, loading, error, pending, navigate };
}

function ChatQuestions({ target, select, ...props }: BoardProps & {
  target?: Question; select: (q?: Question) => void;
}) {
  const { parent, replies } = props;
  const seek = target && keyOf(target);
  const { data, loading, error, offset, navigate, pending } = useQuestionList(props, false, seek);
  const items = data?.items.filter(q => q.parent === parent && !replies.drafts[keyOf(q)]?.sent) ?? [];
  // Only the current session's pending list can authorize a quote. A replaced
  // round must never inherit the previous text or select a different question.
  const quoted = seek && items.find(q => keyOf(q) === seek && canReply(q));
  const cancel = () => select(undefined);
  const label = T('引用问题', 'Quote a question');
  if (!target && !error && !loading && !items.length && !offset) return null;
  return <section className="gah-questions gq-chat" aria-label={label} aria-busy={loading}>
    {error && <div className="gq-error" role="alert">{error}
      <button type="button" onClick={replies.refresh}>{T('重试', 'Retry')}</button>
    </div>}
    {target ? quoted && !error
      ? <QuestionRow key={seek} q={quoted} replies={replies} chat cancel={cancel} />
      : <div className="gq-meta">
          {!error && <span role="status">{loading ? T('正在核对问题…', 'Checking question…')
            : T('该问题已更新或无法回复，请重新选择。', 'This question changed or is unavailable. Select again.')}</span>}
          <button className="gq-chat-cancel" type="button" onClick={cancel}>{T('取消', 'Cancel')}</button>
        </div>
      : <>
          <div className="gq-chat-list">
            <strong>{label} ({data?.total ?? pending})</strong>
            {items.map(q => <button key={keyOf(q)} type="button" className="gq-chat-pick" disabled={!canReply(q)}
              title={q.question} onClick={() => select(q)}>
              {q.round != null && <span>{roundName(q.round)} · </span>}{q.question}
            </button>)}
          </div>
          {data && <Pager total={data.total} offset={offset} move={start => navigate('pending', start)} />}
        </>}
  </section>;
}

function Board({ covered, link, ...props }: BoardProps & { covered?: boolean; link?: ChatLink }) {
  const { replies } = props;
  const { status, offset, data, loading, error, pending, navigate } = useQuestionList(props, covered);
  const refresh = T('刷新问题单', 'Refresh questions');
  return <div className="gah-questions">
    <div className="gq-bar">
      <div className="gq-filters" role="group" aria-label={T('问题状态', 'Question status')}>
        {statuses.map(s => <button type="button" key={s} aria-pressed={status === s} onClick={() => navigate(s, 0)}>
          {statusName(s)} <span>{data?.counts[s] ?? (s === 'pending' ? pending : '·')}</span>
        </button>)}
      </div>
      <button type="button" className="gq-refresh" title={refresh} aria-label={refresh} disabled={loading} onClick={replies.refresh}>
        <Icon name="refresh" />
      </button>
    </div>
    <div className="gq-scroll" key={`${status}:${offset}`} aria-busy={loading}>
      {error && <div role="alert" className="gq-error">{T('问题加载失败：', 'Could not load questions: ')}{error}{' '}
        <button type="button" onClick={replies.refresh}>{T('重试', 'Retry')}</button></div>}
      {loading && !data && <p className="gq-empty" role="status">{T('正在加载问题…', 'Loading questions…')}</p>}
      {data?.total === 0 && <p className="gq-empty" role="status">{status === 'pending' ? T('暂无待回复问题', 'No questions awaiting a reply')
        : status === 'answered' ? T('暂无已回复问题', 'No answered questions') : T('暂无已解决问题', 'No resolved questions')}</p>}
      {data?.items.map(q => <QuestionRow key={keyOf(q)} q={q} replies={replies} link={link} />)}
      {data && <Pager total={data.total} offset={offset} move={start => navigate(status, start)} />}
    </div>
  </div>;
}

function Pager({ total, offset, move }: { total: number; offset: number; move: (offset: number) => void }) {
  return total > limit && <div className="gq-pages">
    <button type="button" aria-label={T('上一页', 'Previous page')} disabled={!offset} onClick={() => move(offset - limit)}><Icon name="chevron-left" /></button>
    <span>{offset / limit + 1} / {Math.ceil(total / limit)}</span>
    <button type="button" aria-label={T('下一页', 'Next page')} disabled={offset + limit >= total} onClick={() => move(offset + limit)}><Icon name="chevron-right" /></button>
  </div>;
}

function Stamp({ seconds }: { seconds: number }) {
  const date = new Date(seconds * 1000);
  return <time dateTime={date.toISOString()} title={date.toLocaleString()}>
    {date.toLocaleString(T('zh-CN', 'en'), { dateStyle: 'medium', timeStyle: 'short' })}
  </time>;
}

function QuestionRow({ q, replies, link, chat = false, cancel }: {
  q: Question; replies: BoardProps['replies']; link?: ChatLink; chat?: boolean; cancel?: () => void;
}) {
  const key = keyOf(q), draft = replies.drafts[key];
  const text = draft?.text ?? '';
  const pending = q.status === 'pending' && !draft?.sent;
  const editable = pending && canReply(q);
  const reply = T('回复并执行', 'Reply and run');
  const controls = editable && <>
    <textarea rows={2} maxLength={maxAnswer} value={text} disabled={draft?.sending}
      aria-label={`${T('回复', 'Reply')}: ${q.question}`} placeholder={T('输入回复…', 'Write a reply…')}
      onChange={e => replies.update(key, { text: e.target.value })} />
    {draft?.error && <div className="gq-error" role="alert">{T('回复失败：', 'Reply failed: ')}{draft.error}</div>}
    <div className="gq-actions">
      <span className={text.length > maxAnswer ? 'gq-error' : ''}>{text.length} / {maxAnswer}</span>
      <button type={chat ? 'button' : 'submit'} disabled={draft?.sending || !text.trim() || text.length > maxAnswer}
        className={chat ? 'gq-chat-send' : undefined} onClick={chat ? () => void replies.send(q) : undefined}>
        {draft?.sending ? T('正在提交…', 'Sending…') : reply}
      </button>
    </div>
  </>;
  return <article className="gq-row">
    <div className="gq-meta">
      <span className={'gq-status' + (pending ? ' pending' : '')}>{statusName(draft?.sent && q.status === 'pending' ? 'answered' : q.status)}</span>
      <span className="gq-source">{q.project_name && <>{q.project_name} / </>}{q.session_title || q.parent}
        {q.session_title && <small> · {q.parent}</small>}</span>
      {q.task_id && <span>{T('任务', 'Task')} {q.task_id}</span>}
      {q.round != null && <span className="gq-round">{roundName(q.round)}</span>}
      <Stamp seconds={q.created} />
      {link && <button type="button" className="gq-go-chat" disabled={!q.parent || (link.busy && link.current !== q.parent)}
        onClick={() => link.open(q)}>{T('去对话', 'Go to chat')}</button>}
      {cancel && <button type="button" className="gq-chat-cancel" onClick={cancel}>{T('取消', 'Cancel')}</button>}
    </div>
    <h3>{q.question}</h3>
    {q.context && <div className="gq-context"><strong>{T('背景', 'Context')}</strong> {q.context}</div>}
    {!!q.history?.length && <details className="gq-rounds">
      <summary>{T('历史问答', 'Previous rounds')} ({q.history.length})</summary>
      {q.history.map((item, index) => <div className="gq-history" key={item.round ?? index}>
        <strong>{roundName(item.round ?? index + 1)}</strong><div>{item.question}</div>
        {item.context && <div className="gq-context">{item.context}</div>}
        {item.answer && <div><strong>{T('回复', 'Reply')}</strong>{item.answer}</div>}
      </div>)}
    </details>}
    {!!q.options?.length && <div className="gq-options">{q.options.map((option, i) => editable
      ? <button type="button" key={i} aria-pressed={text === option} disabled={draft?.sending}
          onClick={() => replies.update(key, { text: option })}>{option}</button>
      : <span key={i}>{option}</span>)}</div>}
    {(q.answer || q.answered_at) && <div className="gq-history"><strong>{T('回复', 'Reply')}</strong>
      {q.answered_at && <Stamp seconds={q.answered_at} />}<div>{q.answer}</div></div>}
    {(q.resolution || q.resolved_at) && <div className="gq-history"><strong>{T('解决结果', 'Resolution')}</strong>
      {q.resolved_at && <Stamp seconds={q.resolved_at} />}<div>{q.resolution}</div></div>}
    {pending && !editable && <p className="gq-disabled">{T('此问题暂不可回复', 'Replies are disabled for this question')}</p>}
    {/* composer-top is already inside the host's form. Only its own button can send a quoted reply. */}
    {editable && (chat ? <div className="gq-reply gq-chat-reply">{controls}</div>
      : <form className="gq-reply" onSubmit={e => { e.preventDefault(); void replies.send(q); }}>{controls}</form>)}
  </article>;
}

type QuestionState = {
  conductor?: { enabled?: string[]; children?: Record<string, unknown> };
  'conductor-questions'?: { question_summary?: QuestionSummary };
};

function QuestionsPlugin({ api }: { api: PluginAPI }) {
  const { state } = useHost();
  const { conductor, 'conductor-questions': questions } = state as QuestionState;
  const summary = questions?.question_summary;
  if (!summary) return null;
  const sid = state.session_id;
  const parent = sid && conductor?.enabled?.includes(sid) && !conductor.children?.[sid] ? sid : undefined;
  return <QuestionCenter api={api} summary={summary} parent={parent} />;
}

QuestionsPlugin.setup = () => registerMessageNotice(message => {
  if (message.role !== 'user' || message.source !== 'conductor' || message.metadata?.conductor?.kind !== 'question_answer') return;
  return { label: T('问题单回复', 'Question reply'), description: T('用户回复了问题单', 'The user replied to the question') };
});

defineReact(viewId, QuestionsPlugin);
