import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { errorText, host, Icon, PagePanel, pages, PluginSlot, T, usePages, useViews, views, type PluginAPI } from '@gah/sdk';

export type QuestionSummary = { pending: number; by_session: Record<string, number>; revision: string | number };
const statuses = ['pending', 'answered', 'resolved'] as const;
type Status = typeof statuses[number];
type Question = {
  id: string; parent: string; question: string; context?: string; options?: string[]; task_id?: string;
  status: Status; created: number; answer?: string; answered_at?: number; resolution?: string; resolved_at?: number;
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
const keyOf = (q: Question) => JSON.stringify([q.parent, q.id]);

// Both routes can unmount while a reply is in flight. Keep drafts and locks above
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
    if (q.disabled || q.status !== 'pending' || !q.parent || !q.id || !text.trim() || text.length > maxAnswer || locked.current.has(key)) return;
    locked.current.add(key);
    update(key, { text, sending: true });
    try {
      const result = await api.post<{ ok: boolean }>('question_answer', {
        session_id: q.parent, question_id: q.id, answer: text.trim(),
      });
      if (!result.ok) throw new Error(T('回复未确认', 'Reply not confirmed'));
      // A delayed list response must not re-enable a successful submission.
      update(key, { text: '', sent: true });
    } catch (error) {
      locked.current.delete(key);
      update(key, { text, error: errorText(error) });
    }
    refresh();
  }
  return { drafts, update, send, change, refresh };
}

type BoardProps = { api: PluginAPI; summary: QuestionSummary; replies: ReturnType<typeof useReplies>; parent?: string };

export function QuestionCenter({ api, summary, parent }: Omit<BoardProps, 'replies'>) {
  const replies = useReplies(api);
  return <>
    {parent && <SessionQuestions api={api} summary={summary} replies={replies} parent={parent} />}
    <PagePanel api={api} label={title(summary.pending)} icon="conductor-questions" order={10}>
      <Board api={api} summary={summary} replies={replies} />
    </PagePanel>
  </>;
}

function SessionQuestions(props: BoardProps & { parent: string }) {
  const { api, parent, summary } = props;
  const pending = summary.by_session[parent] ?? 0;
  const visible = useViews().active === viewId;
  const covered = !!pages.current(usePages());
  // ViewPanel owns the plugin's primary id (execution process). Register a
  // second tab and replace its label in place: unregistering resets to chat.
  const unregister = useRef<() => void>(undefined);
  useLayoutEffect(() => {
    unregister.current = views.register({ id: viewId, order: 4, label: title(pending), composer: false });
  }, [pending]);
  useLayoutEffect(() => () => unregister.current?.(), []);
  useLayoutEffect(() => views.select(viewId), [parent]);
  return <PluginSlot api={api} name="view">
    <section className="gah-view" id={'gah-view-' + viewId} role="tabpanel" aria-labelledby={'gah-view-tab-' + viewId} hidden={!visible}>
      {visible && <Board key={parent} {...props} covered={covered} />}
    </section>
  </PluginSlot>;
}

function Board({ api, summary, replies, parent, covered }: BoardProps & { covered?: boolean }) {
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
      setData(result);
      setLoading(false);
    }).catch(reason => {
      if (stale) return;
      setError(errorText(reason));
      setLoading(false);
    });
    return () => { stale = true; };
  }, [api, parent, covered, status, offset, summary.revision, pending, replies.change]);

  function navigate(next: Status, start: number) {
    if (next === status && start === offset) return;
    setStatus(next);
    setOffset(start);
    setLoading(true);
    setError('');
    setData(undefined);
  }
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
      {data?.items.map(q => <QuestionRow key={keyOf(q)} q={q} replies={replies} />)}
      {data && data.total > limit && <div className="gq-pages">
        <button type="button" aria-label={T('上一页', 'Previous page')} disabled={!offset} onClick={() => navigate(status, offset - limit)}><Icon name="chevron-left" /></button>
        <span>{offset / limit + 1} / {Math.ceil(data.total / limit)}</span>
        <button type="button" aria-label={T('下一页', 'Next page')} disabled={offset + limit >= data.total} onClick={() => navigate(status, offset + limit)}><Icon name="chevron-right" /></button>
      </div>}
    </div>
  </div>;
}

function Stamp({ seconds }: { seconds: number }) {
  const date = new Date(seconds * 1000);
  return <time dateTime={date.toISOString()} title={date.toLocaleString()}>
    {date.toLocaleString(T('zh-CN', 'en'), { dateStyle: 'medium', timeStyle: 'short' })}
  </time>;
}

function QuestionRow({ q, replies }: { q: Question; replies: BoardProps['replies'] }) {
  const key = keyOf(q), draft = replies.drafts[key];
  const text = draft?.text ?? '';
  const pending = q.status === 'pending' && !draft?.sent;
  const editable = pending && !q.disabled && !!q.parent && !!q.id;
  const reply = T('回复并执行', 'Reply and run');
  return <article className="gq-row">
    <div className="gq-meta">
      <span className={'gq-status' + (pending ? ' pending' : '')}>{statusName(draft?.sent && q.status === 'pending' ? 'answered' : q.status)}</span>
      <span className="gq-source">{q.project_name && <>{q.project_name} / </>}{q.session_title || q.parent}
        {q.session_title && <small> · {q.parent}</small>}</span>
      {q.task_id && <span>{T('任务', 'Task')} {q.task_id}</span>}
      <Stamp seconds={q.created} />
    </div>
    <h3>{q.question}</h3>
    {q.context && <div className="gq-context"><strong>{T('背景', 'Context')}</strong> {q.context}</div>}
    {!!q.options?.length && <div className="gq-options">{q.options.map((option, i) => editable
      ? <button type="button" key={i} aria-pressed={text === option} disabled={draft?.sending}
          onClick={() => replies.update(key, { text: option })}>{option}</button>
      : <span key={i}>{option}</span>)}</div>}
    {(q.answer || q.answered_at) && <div className="gq-history"><strong>{T('回复', 'Reply')}</strong>
      {q.answered_at && <Stamp seconds={q.answered_at} />}<div>{q.answer}</div></div>}
    {(q.resolution || q.resolved_at) && <div className="gq-history"><strong>{T('解决结果', 'Resolution')}</strong>
      {q.resolved_at && <Stamp seconds={q.resolved_at} />}<div>{q.resolution}</div></div>}
    {pending && !editable && <p className="gq-disabled">{T('此问题暂不可回复', 'Replies are disabled for this question')}</p>}
    {editable && <form className="gq-reply" onSubmit={e => { e.preventDefault(); void replies.send(q); }}>
      <textarea rows={2} maxLength={maxAnswer} value={text} disabled={draft?.sending}
        aria-label={`${T('回复', 'Reply')}: ${q.question}`} placeholder={T('输入回复…', 'Write a reply…')}
        onChange={e => replies.update(key, { text: e.target.value })} />
      {draft?.error && <div className="gq-error" role="alert">{T('回复失败：', 'Reply failed: ')}{draft.error}</div>}
      <div className="gq-actions">
        <span className={text.length > maxAnswer ? 'gq-error' : ''}>{text.length} / {maxAnswer}</span>
        <button type="submit" disabled={draft?.sending || !text.trim() || text.length > maxAnswer}>
          {draft?.sending ? T('正在提交…', 'Sending…') : reply}
        </button>
      </div>
    </form>}
  </article>;
}
