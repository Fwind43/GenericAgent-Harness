import { useMessageNotice } from '../message-notices';
import { Fragment, createContext, memo, useCallback, useContext, useEffect, useState, useSyncExternalStore, type ReactNode } from 'react';
import { request } from '../api';
import { T } from '../i18n';
import { host } from '../store';
import type { Attachment, Json, Message, MessageNote, ToolCall, Turn, Usage } from '../types';
import { CopyButton, Disclosure, Markdown, format } from './Output';
import { MessageStats } from './MessageStats';
import { normalizeUsage } from './SessionStats';
import { MessageAttachments } from './Attachments';
import { FileChanges, filesData } from './FileChanges';
import { Slot } from '../slots';
import { echoesError, shownTurns } from '../failures';
import { lastAnswer } from '../standby';

// DOM and class names intentionally mirror the legacy ui-web renderer so output.css applies unchanged.
const compact = (n = 0) => n < 1000 ? String(n) : n < 1e6 ? `${Number((n / 1000).toFixed(n < 10000 ? 1 : 0))}k` : `${Number((n / 1e6).toFixed(1))}M`;
const num = (n = 0) => Number(n || 0).toLocaleString('en-US');
const STATUS: Record<string, () => string> = { aborted: () => T('已停止', 'Stopped'), error: () => T('出错', 'Error') };
const svg = (d: string) => <svg viewBox="0 0 16 16" aria-hidden="true"><path d={d} fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round" /></svg>;
// Input/output = up/down arrows; cache hit = lightning (served from cache); cache write = arrow into tray (stored to cache).
const TOKEN_ICON = { input: svg('M8 13.5V2.5M4 6.5l4-4 4 4'), output: svg('M8 2.5v11M4 9.5l4 4 4-4'), cache_read: svg('M9 1.5 3.5 9H8l-1 5.5L12.5 7H8z'), cache_write: svg('M8 2v7.5M4.8 6.5 8 9.7l3.2-3.2M2.5 10.5v2.5h11v-2.5') };
export function Tokens({ usage }: { usage?: Usage }) {
  if (!usage) return null;
  const u = normalizeUsage(usage);
  const labels = [['cache_read', T('缓存命中 ', 'Cache hit ')], ['cache_write', T('缓存写入 ', 'Cache write ')]] as const;
  const present = labels.filter(([key]) => u[key] != null);
  const title = [T('输入 ', 'In ') + num(u.input), T('输出 ', 'Out ') + num(u.output), ...present.map(([key, label]) => label + num(u[key]))].join(' · ')
    + T('（输入已包含缓存）', ' (input includes cached tokens)');
  return <span className="tok" title={title} aria-label={T('Token 用量：', 'Token usage: ') + title}>
    <span className="tok-cache">{([['input', T('输入 ', 'In ')], ['output', T('输出 ', 'Out ')], ...present] as const).map(([key, label]) =>
      <span key={key} className="tok-ico" title={label + num(u[key])}>{TOKEN_ICON[key]}{compact(u[key])}</span>)}</span>
  </span>;
}
function Thinking({ text, stream = false }: { text?: string; stream?: boolean }) {
  return text ? <Disclosure className="thinking" chevron="start" title={<span className="thinking-label">{T('思考', 'Thinking')}</span>}>
    <Markdown text={text} className="thinking-body" stream={stream} /></Disclosure> : null;
}
/**
 * GA core synthesises a missing summary from the first thinking line (clipped to 60 chars + '...').
 * Such a summary was not written by the model: the turn body hides it, while headings still
 * use it as a title, restored to the full first thinking line.
 */
function synthetic(turn?: { summary?: string; thinking?: string } | null) {
  const summary = turn?.summary?.trim();
  if (!summary || !turn?.thinking) return undefined;
  const line = turn.thinking.trim().split('\n', 1)[0].trim();
  return summary === line || (summary.endsWith('...') && line.length > 60 && line.startsWith(summary.slice(0, -3))) ? line : undefined;
}
/** Summary shown inside the turn body; undefined when GA synthesised it. */
function summaryOf(turn?: { summary?: string; thinking?: string } | null) {
  return synthetic(turn) ? undefined : turn?.summary?.trim() || undefined;
}
/** Heading title: the model's summary, or the full thinking line GA clipped into one. */
function titleOf(turn?: { summary?: string; thinking?: string } | null) {
  return synthetic(turn) || turn?.summary?.trim() || undefined;
}
function Summary({ text }: { text?: string }) {
  if (!text?.trim()) return null;
  // The full summary stays in the body; step headings truncate and show the full text on hover.
  return <div className="turn-summary"><svg viewBox="0 0 16 16" aria-hidden="true">
    <path d="M6 4h7M6 8h7M6 12h4M3 4h.01M3 8h.01M3 12h.01" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
  </svg><div className="turn-summary-text">{text}</div></div>;
}
// Slot "tool": a plugin may take over the rendering of the tool calls it selects.
// ``turn``/``position`` locate the call inside its message; with MessageIndex they address /api/tool-data.
type ToolProps = { tool: ToolCall; awaiting: boolean; answered?: boolean; turn?: number; position?: number };
const MessageIndex = createContext<number | null>(null);
function Tool(props: ToolProps) {
  return <Slot name="tool" props={props}><ToolView {...props} /></Slot>;
}
/** Arguments and result of a call. Long payloads arrive as previews and are fetched here when the row is first opened. */
function ToolRaw({ tool, turn, position }: Omit<ToolProps, 'awaiting'>) {
  const index = useContext(MessageIndex);
  const canFetch = index != null && turn != null && position != null;
  const needArgs = !!tool.args_lazy;
  const needData = tool.status === 'done' && !!tool.data_lazy;
  const lazy = canFetch && (needArgs || needData);
  const [full, setFull] = useState<{ args?: Json; data?: Json; hasArgs?: boolean; hasData?: boolean } | null>(null);
  const [error, setError] = useState('');
  useEffect(() => {
    if (!lazy) return;
    let alive = true;
    setFull(null); setError('');
    const sid = host.getSnapshot().state.session_id || '';
    const field = needArgs && needData ? 'both' : needArgs ? 'args' : 'data';
    const qs = field === 'data' ? '' : `&field=${field}`;
    request<{ args?: Json; data?: Json }>(`/api/tool-data?session_id=${encodeURIComponent(sid)}&index=${index}&turn=${turn}&tool=${position}${qs}`)
      .then(got => {
        if (!alive) return;
        setFull({
          args: got.args,
          data: got.data,
          hasArgs: 'args' in got,
          hasData: 'data' in got,
        });
      }, (reason: unknown) => { if (alive) setError(String((reason as Error)?.message || reason)); });
    return () => { alive = false; };
  }, [lazy, needArgs, needData, index, turn, position]);
  const renderArgs = () => {
    if (tool.args == null) return null;
    if (!needArgs || full?.hasArgs) return <pre>{format(full?.hasArgs ? full.args : tool.args)}</pre>;
    const note = error ? T('完整参数加载失败：', 'Could not load the full arguments: ') + error
      : canFetch ? T('加载完整参数…', 'Loading the full arguments…')
      : T('已截断，原长 ', 'Truncated, original ') + (tool.args_chars ?? '?') + T(' 字符', ' chars');
    return <pre>{format(tool.args) + '\n…\n\n' + note}</pre>;
  };
  const renderData = () => {
    if (!needData || full?.hasData) return <pre>{format(full?.hasData ? full.data : tool.data) || T('(空)', '(empty)')}</pre>;
    const note = error ? T('完整结果加载失败：', 'Could not load the full result: ') + error
      : canFetch ? T('加载完整结果…', 'Loading the full result…')
      : T('已截断，原长 ', 'Truncated, original ') + (tool.data_chars ?? '?') + T(' 字符', ' chars');
    return <pre>{format(tool.data) + '…\n\n' + note}</pre>;
  };
  return <>{tool.args != null && <><div className="lbl">{T('参数', 'Arguments')}</div>{renderArgs()}</>}
    {tool.status === 'done' && <><div className="lbl">{T('结果', 'Result')}</div>{renderData()}</>}</>;
}
const ToolView = memo(function ToolView({ tool, awaiting, answered = false, turn, position }: ToolProps) {
  const ask = window.GAHOutput.askUserPayload(tool.name, tool.args, tool.data);
  const receipt = { ...window.GAHOutput.toolSummary(tool.name, tool.args) };
  if (ask) receipt.target = receipt.detail = ask.question || T('等待回复', 'Awaiting reply');
  const state = ask && awaiting && (tool.status !== 'done' || tool.ok) ? 'wait' : tool.status !== 'done' ? 'run' : tool.ok ? 'ok' : 'fail';
  // An ask_user question the user has since replied to reads as answered, not as still pending.
  const replied = !!ask && answered && state === 'ok';
  const status = state === 'wait' ? T('等待回复', 'Awaiting reply') : state === 'run' ? T('执行中', 'Running') : state === 'fail' ? T('失败', 'Failed') : replied ? T('已回答', 'Answered') : ask ? T('已提问', 'Asked') : T('已完成', 'Completed');
  const seconds = tool.seconds == null ? null : Number(tool.seconds);
  const elapsed = state !== 'run' && state !== 'wait' && seconds != null && Number.isFinite(seconds) && seconds >= 0 ? ` · ${seconds.toFixed(1)}s` : '';
  const raw = <ToolRaw tool={tool} turn={turn} position={position} />;
  return <Disclosure className={'tool' + (ask ? ' ask-user' : '') + (replied ? ' answered' : '')} chevron="start" initial={!!ask && !replied} state={state}
    label={[receipt.kind, tool.name || receipt.tool, receipt.detail, status + elapsed].filter(Boolean).join(' · ')} title={<>
      <span className="tkind">{receipt.kind}</span><span className="tname" title={tool.name || receipt.tool}>{receipt.tool}</span>
      {(state !== 'ok' || replied) && <span className={'tst ' + (replied ? 'answered' : state)}>{status}</span>}
      <span className="targ" title={receipt.detail}>{receipt.target}</span>
    </>}><div className="tool-body">
      <div className={'tool-meta ' + state}>{status + elapsed}</div>
      {ask ? <>
        {ask.question ? <Markdown text={ask.question} className="ask-question" />
          : <div className="ask-hint">{T('未解析到问题，请展开原始数据查看。', 'Could not parse the question. Expand raw data to inspect it.')}</div>}
        {!!ask.candidates.length && <div className="ask-candidates" role="group" aria-label={T('候选回答', 'Suggested replies')}>
          {ask.candidates.map((candidate, i) => <button key={i} type="button" className="ask-candidate" disabled={state === 'fail' || replied}
            title={T('填入输入框，不会自动发送', 'Fill the composer without sending')} onClick={() => host.emit('draft', candidate)}>{candidate}</button>)}
        </div>}
        {awaiting && state !== 'fail' && <div className="ask-hint">{ask.candidates.length
          ? T('选择一个选项或在下方输入回答，确认后发送。', 'Choose an option or type your answer below, then send when ready.')
          : T('请在下方输入回答并发送。', 'Type your answer below and send it.')}</div>}
        <Disclosure className="ask-raw" chevron="start" title={<span>{T('原始数据', 'Raw data')}</span>}>{raw}</Disclosure>
      </> : raw}
    </div></Disclosure>;
});
const TurnBody = memo(function TurnBody({ turn, awaiting = false, stream = false }: { turn: Turn; awaiting?: boolean; stream?: boolean }) {
  return <><Thinking text={turn.thinking} stream={stream} /><Summary text={summaryOf(turn)} />
    {turn.reply && <Markdown text={turn.reply} className="reply" stream={stream} />}
    {turn.tools.map((tool, index) => <Tool key={tool.id || index} tool={tool} turn={turn.turn} position={index} awaiting={awaiting && window.GAHOutput.isAskUser(tool.name)} />)}
  </>;
});
const Step = memo(function Step({ turn, live }: { turn: Turn; live: boolean }) {
  const title = titleOf(turn) || turn.reply?.split('\n').find(line => line.trim()) || (turn.tools.length ? turn.tools.map(t => t.name).join(', ') : T('思考中…', 'Thinking…'));
  return <Disclosure className={'step' + (live ? ' running' : '')} initial={live} title={<>
    <span className="no">{T('步骤 ', 'Step ')}{turn.turn}</span><span className="ttl" title={title}>{title}</span>
    {!!turn.tools.length && <span className="cnt">{turn.tools.length}{T(' 个工具', ' tools')}</span>}<Tokens usage={turn.usage} />
  </>}><div className="step-body"><TurnBody turn={turn} stream={live} /></div></Disclosure>;
});
function MessageTime({ message }: { message: Message }) {
  if (typeof message.created_at !== 'number' || !Number.isFinite(message.created_at)) return null;
  const date = new Date(message.created_at * 1000);
  if (!Number.isFinite(date.getTime())) return null;
  const locale = T('zh-CN', 'en-US');
  const label = message.role === 'user' ? T('发送时间', 'Sent at') : T('回复开始时间', 'Response started at');
  const title = label + ': ' + date.toLocaleString(locale, {
    year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23', timeZoneName: 'short',
  });
  const pad = (value: number) => String(value).padStart(2, '0');
  const display = message.role === 'assistant'
    ? `${date.getFullYear()}/${pad(date.getMonth() + 1)}/${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`
    : date.toLocaleTimeString(locale, { hour: '2-digit', minute: '2-digit', hourCycle: 'h23' });
  return <time className="message-time" dateTime={date.toISOString()} title={title} aria-label={title}>
    {display}
  </time>;
}
function noteAttachments(note: MessageNote): Attachment[] {
  const raw = (note.data as { attachments?: unknown } | null)?.attachments;
  if (!Array.isArray(raw)) return [];
  return raw.filter((a): a is Attachment => !!a && typeof a === 'object' && typeof (a as Attachment).url === 'string');
}
function Note({ note }: { note: MessageNote }) {
  const label = note.kind === 'steer' ? T('引导', 'Steer') : note.kind === 'files' ? T('修改的文件', 'Files changed') : note.kind;
  const files = note.kind === 'files' ? filesData(note.data) : null;
  if (files) return <FileChanges data={files} label={label} />;
  if (note.kind === 'steer' && note.text?.startsWith(SWARM_HEAD)) return <SwarmWake text={note.text} steered />;
  const atts = noteAttachments(note);
  return <div className={'msg-note ' + note.kind}><span className="note-kind">{label}</span>{!!atts.length && <MessageAttachments items={atts} />}{note.text ? <div className="note-body">{note.text}</div> : null}</div>;
}
// Machine-written wake-ups are notices, not user bubbles. Child task objectives also
// use source: 'conductor', so only known wake-up headers qualify for that source.
// Keep header matching for historical messages that did not persist a source.
const WAKE_HEAD = '[Conductor] Delegated task(s) finished:';
const ACTIVE_HEAD = '[Conductor] Active mode:';
const AUTOPILOT_HEAD = '[Autopilot]';
const REVIEW_HEAD = '[Conductor] Task(s) still awaiting your review:';
const TASK_STATUS: Record<string, () => string> = { done: () => T('完成', 'done'), error: () => T('失败', 'failed'), aborted: () => T('已停止', 'stopped'), cancelled: () => T('已取消', 'cancelled'), interrupted: () => T('中断', 'interrupted') };
function conductorNotice(m: Message) {
  const notice = m.metadata?.conductor;
  return notice && ['wake', 'review', 'active', 'reflect', 'reflect_error'].includes(notice.kind) ? notice : undefined;
}
export function isConductorWake(m: Message) {
  if (m.role !== 'user') return false;
  if (conductorNotice(m)) return true;
  if (m.source === 'conductor-reflect') return true;
  // Only legacy messages without structured metadata need text matching.
  if (m.metadata?.conductor || (m.source && m.source !== 'conductor')) return false;
  return [WAKE_HEAD, ACTIVE_HEAD, AUTOPILOT_HEAD, REVIEW_HEAD].some(head => m.text?.startsWith(head));
}
// Subtask-finished wake-ups and review reminders are plumbing between the conductor and its
// workers; the agent's own reply already reports the outcome, so they stay out of the chat.
function isQuietConductorWake(m: Message) {
  const notice = conductorNotice(m);
  if (notice) return notice.kind === 'wake' || notice.kind === 'review';
  if (m.source === 'conductor-reflect') return false;
  return !!m.text && (m.text.startsWith(WAKE_HEAD) || m.text.startsWith(REVIEW_HEAD));
}
/** Wake-ups that render nothing: they add no element to the thread. */
export const isHiddenMessage = (m: Message) => (isConductorWake(m) && isQuietConductorWake(m)) || (isSwarmBossChat() && isSwarmWake(m));
/** Short label of a conductor card; the message rail shows it instead of the raw machine text. */
export function conductorWakeLabel(m: Message) {
  const text = m.text || '', kind = conductorNotice(m)?.kind;
  const reflect = kind ? kind === 'reflect' || kind === 'reflect_error' : m.source === 'conductor-reflect';
  if (kind ? kind === 'reflect_error' : reflect && text.startsWith('[Conductor event error \u00b7 ')) return T('\u4e8b\u4ef6\u6e90\u5f02\u5e38', 'Event source error');
  if (reflect) return T('\u4e8b\u4ef6\u89e6\u53d1', 'Event triggered');
  if (kind ? kind === 'active' : text.startsWith(ACTIVE_HEAD) || text.startsWith(AUTOPILOT_HEAD)) return T('\u81ea\u4e3b\u63a8\u8fdb', 'Autopilot');
  if (kind ? kind === 'wake' : text.startsWith(WAKE_HEAD)) return T('\u6307\u6325\u5bb6', 'Conductor');
  return T('\u5f85\u5ba1\u9605\u63d0\u9192', 'Review reminder');
}
function ConductorWake({ m }: { m: Message }) {
  const text = m.text || '';
  const notice = conductorNotice(m);
  const reflect = notice ? ['reflect', 'reflect_error'].includes(notice.kind) : m.source === 'conductor-reflect';
  const reflectError = notice ? notice.kind === 'reflect_error' : reflect && text.startsWith('[Conductor event error \u00b7 ');
  const reflectSource = notice?.title ?? (reflect ? /^\[Conductor event(?: error)? \u00b7 (.*?)\]$/.exec(text.split('\n', 1)[0])?.[1] : undefined);
  const active = notice ? notice.kind === 'active' : !reflect && (text.startsWith(ACTIVE_HEAD) || text.startsWith(AUTOPILOT_HEAD));
  const autopilot = active && (notice ? notice.mode === 'autopilot' : text.startsWith(AUTOPILOT_HEAD));
  const completed = notice ? notice.kind === 'wake' : !reflect && text.startsWith(WAKE_HEAD);
  const tasks = notice ? notice.tasks || [] : completed ? text.split('\n').flatMap(line => {
    const hit = /^- (\S+) \u00b7 (.*) \u00b7 (\w+)$/.exec(line.trim());
    return hit ? [{ id: hit[1], title: hit[2], status: hit[3] }] : [];
  }) : [];
  const still = notice ? notice.running || 0 : completed ? Number(/(\d+) task\(s\) still running/.exec(text)?.[1] || 0) : 0;
  const label = conductorWakeLabel(m);
  const description = reflect
    ? (reflectSource ? T(`\u6765\u81ea\u4e8b\u4ef6\u6e90\uff1a${reflectSource}`, `From event source: ${reflectSource}`) : T('\u6765\u81ea\u53cd\u5c04\u4e8b\u4ef6\u6e90', 'From a reflect event source'))
    : autopilot ? T('\u4efb\u52a1\u5c1a\u672a\u7ed3\u675f\uff0c\u81ea\u52a8\u7ee7\u7eed\u6267\u884c\u4e0b\u4e00\u6b65', 'Work is still in progress; continuing automatically')
    : active ? T('\u6307\u6325\u5bb6\u81ea\u52a8\u7ee7\u7eed\u63a8\u8fdb\u4efb\u52a1', 'Conductor is continuing the task')
    : completed ? T(`${tasks.length || ''} \u4e2a\u5b50\u4efb\u52a1\u5b8c\u6210\uff0c\u7ee7\u7eed\u5ba1\u9605`, `${tasks.length || ''} subtask(s) finished, reviewing`)
    : T('\u5b50\u4efb\u52a1\u7ed3\u679c\u5c1a\u672a\u5ba1\u9605\uff0c\u7ee7\u7eed\u68c0\u67e5', 'Subtask results are awaiting review');
  return <div className="msg conductor-wake">
    <div className="cw-head">
      <span className="cw-label">{label}</span>
      <span>{description}</span>
      {still > 0 && <span className="cw-still">{T(`\u53e6\u6709 ${still} \u4e2a\u8fd0\u884c\u4e2d`, `${still} still running`)}</span>}
      <MessageTime message={m} />
    </div>
    {tasks.length ? <ul className="cw-tasks">{tasks.map(t => <li key={t.id}>
      <span className={'cw-status ' + t.status}>{TASK_STATUS[t.status]?.() ?? t.status}</span>
      <span className="cw-title">{t.title}</span>
      <button type="button" className="cw-jump" title={T('\u5728\u4efb\u52a1\u9762\u677f\u4e2d\u67e5\u770b', 'Show in the task panel')}
        onClick={() => window.dispatchEvent(new CustomEvent('gah:conductor-task', { detail: { id: t.id } }))}><code className="cw-id">{t.id}</code></button>
    </li>)}</ul> : null}
    {text && <Disclosure className="cw-details" chevron="start" title={reflectError ? T('\u5f02\u5e38\u8be6\u60c5', 'Error details') : reflect ? T('\u4e8b\u4ef6\u6b63\u6587', 'Event content') : T('\u89e6\u53d1\u8be6\u60c5', 'Trigger details')}>
      <div className="cw-text">{text}</div>
    </Disclosure>}
  </div>;
}
// Swarm wake-ups (swarm/main.py `_wake_text`): a header line, the mentioning board
// posts as "#id @author: body" (bodies may span lines), then a fixed instruction
// for the agent. Messages without a persisted source are matched by header.
const SWARM_HEAD = '[Swarm]';
const SWARM_TAIL = 'Catch up with board_read';
export function isSwarmWake(m: Message) {
  if (m.role !== 'user') return false;
  if (m.source === 'swarm') return true;
  return !m.source && !!m.text?.startsWith(SWARM_HEAD);
}
function SwarmWake({ m, text: rawText, steered }: { m?: Message; text?: string; steered?: boolean }) {
  const text = rawText ?? m?.text ?? '';
  const lines = text.split('\n');
  const mentioned = lines[0].startsWith('[Swarm] You were mentioned');
  const direct = lines[0].startsWith('[Swarm] ') && lines[0].includes('new message(s)');
  const omitted = Number(/(\d+) older (?:ones are )?omitted/.exec(lines[0])?.[1] || 0);
  const posts: { id: string; author: string; body: string }[] = [];
  for (const line of lines.slice(1)) {
    if (line.startsWith(SWARM_TAIL) || line.startsWith('Do your part for thread ') || line.startsWith('Handle this update now.')) break;
    const legacy = /^#(\d+) @(\S+?)(?: \(re #\d+\))?: ?(.*)$/.exec(line);
    if (legacy) { posts.push({ id: legacy[1], author: '@' + legacy[2], body: legacy[3] }); continue; }
    const hit = /^#(\d+) From ([^\s\[]+)(?: \[[^\]]+\])?: ?(.*)$/.exec(line)
      || /^#(\d+) \[(Schedule|User Answer|System)\](?: \[[^\]]+\])? ?(.*)$/.exec(line);
    if (hit) posts.push({ id: hit[1], author: hit[2], body: hit[3] });
    else if (posts.length && line.trim()) posts.at(-1)!.body += (posts.at(-1)!.body ? '\n' : '') + line;
  }
  const description = steered
    ? (mentioned ? T('运行中有人在看板提到了你', 'Mentioned on the board mid-run') : T('运行中收到蜂群动态', 'Team update delivered mid-run'))
    : direct ? T('收到团队协作消息', 'New team collaboration message')
    : (mentioned ? T('看板上有人提到了你', 'You were mentioned on the board') : T('团队有新动态', 'Team update'));
  return <div className={steered ? 'msg-note steer conductor-wake swarm-wake' : 'msg conductor-wake swarm-wake'}>
    <div className="cw-head">
      <span className="cw-label">{T('蜂群', 'Swarm')}</span>
      <span>{description}</span>
      {omitted > 0 && <span className="cw-still">{mentioned ? T(`另省略 ${omitted} 条较早提及`, `${omitted} older omitted`) : T(`另省略 ${omitted} 条较早消息`, `${omitted} older omitted`)}</span>}
      {m && <MessageTime message={m} />}
    </div>
    {posts.length ? <ul className="cw-tasks">{posts.map(p => <li key={p.id} title={p.body}>
      <span className="cw-status sw-author">{p.author}</span>
      <span className="cw-title">{p.body.trim().replace(/\s+/g, ' ')}</span><code className="cw-id">#{p.id}</code>
    </li>)}</ul> : null}
    {text && <Disclosure className="cw-details" chevron="start" title={T('触发详情', 'Trigger details')}>
      <div className="cw-text">{text}</div>
    </Disclosure>}
  </div>;
}
// Slot "message": plugins may wrap a whole message.
export const ChatMessage = memo(function ChatMessage({ index, ...props }: { message: Message; last: boolean; index?: number; foldKey?: string; foldCount?: number; foldOpen?: boolean; foldHidden?: boolean; onFold?: (key: string) => void }) {
  return <MessageIndex.Provider value={index ?? null}><Slot name="message" props={props}><MessageView {...props} /></Slot></MessageIndex.Provider>;
});
// Chat view: in Conductor or Swarm Boss chats, show only what the agent says to the user --
// ``conductor_say`` / ``swarm_report`` speech, user questions, steered messages and (on user turns)
// the closing reply. Internal steps live in the Process / Team Activity tab.
const SAY_TOOLS = new Set(['conductor_say', 'swarm_report']);
const SWARM_ASK_TOOL = 'swarm_ask_user';
const FINISH_TOOL = 'conductor_finish';
function toolObjArgs(tool: ToolCall): Record<string, unknown> | null {
  let args: unknown = tool.args;
  if (typeof args === 'string') { try { args = JSON.parse(args); } catch { return null; } }
  return args && typeof args === 'object' ? args as Record<string, unknown> : null;
}
function sayText(tool: ToolCall): string {
  const args = toolObjArgs(tool);
  const text = args ? args.text : null;
  return typeof text === 'string' ? text : '';
}
/** Speech that reached the user: a failed conductor_say / swarm_report was never delivered. */
function deliveredSay(tool: ToolCall): string {
  if (!SAY_TOOLS.has(tool.name) || (tool.status === 'done' && tool.ok === false)) return '';
  return sayText(tool).trim();
}
function swarmAskText(tool: ToolCall): string {
  const args = toolObjArgs(tool);
  const q = args ? args.question : null;
  return typeof q === 'string' ? q.trim() : '';
}
function spokenText(text: string): string {
  // Keep the spoken summary and body, without exposing their leading protocol wrapper.
  return text.replace(/^\s*<summary>([\s\S]*?)<\/summary>\s*/, (_, summary: string) => summary.trim() + '\n\n');
}
type QueueFile = { name: string; image?: boolean; url?: string; mime?: string; size?: number };
function SteerBubble({ text, received, swarm = false, attachments }: { text?: string; received: boolean; swarm?: boolean; attachments?: QueueFile[] }) {
  const receipt = swarm
    ? (received ? T('老板已接收', 'Received by boss') : T('待老板接收', 'Awaiting boss receipt'))
    : (received ? T('指挥家已接收', 'Received by conductor') : T('待指挥家接收', 'Awaiting conductor receipt'));
  const rich = (attachments ?? []).filter((a): a is Attachment => typeof a.url === 'string' && !!a.url);
  const plain = rich.length ? [] : (attachments ?? []);
  return <div className="talk-user">
    {!!rich.length && <MessageAttachments items={rich} />}
    {!!plain.length && <div className="talk-user-files">{plain.map((f, i) => <span key={i} className="talk-user-file">{(f.image ? '🖼 ' : '📎 ') + f.name}</span>)}</div>}
    {text ? <div className="body">{text}</div> : null}
    <small>{receipt}</small>
  </div>;
}
type TalkItem = { at: number; order: number; key: string; node: ReactNode; user?: boolean; ambient?: boolean; copy?: string };
/** A question the user is meant to answer: ask_user that has not failed. */
const isQuestion = (tool: ToolCall) => !!window?.GAHOutput?.isAskUser?.(tool.name) && (tool.status !== 'done' || tool.ok);
const asksUser = (m?: Message) => m?.role === 'assistant' && (m.turns ?? []).some(turn => turn?.tools.some(isQuestion));
/** What became of a message's ask_user after it: the user replied ('answered'), a later
 * question took its place ('superseded'), or it is still waiting ('open'). Wake-ups,
 * event notices and conductor-sent messages are not the user's reply. */
type AskFate = 'open' | 'answered' | 'superseded';
/** A message the user typed (here or through a channel), not one a plugin submitted for them. */
const isUserReply = (m: Message) => m.role === 'user' && !isConductorWake(m) && !isSwarmWake(m)
  && (!m.source || m.source === 'user' || m.source.startsWith('channel:'));
function askFate(messages: Message[] | undefined, index: number | null): AskFate {
  if (!messages || index == null) return 'open';
  for (const later of messages.slice(index + 1)) {
    if (!later) continue;
    if (isUserReply(later)) return 'answered';
    if (asksUser(later)) return 'superseded';
  }
  return 'open';
}
function hasUserSteer(m: Message, queue: QueueItem[] | undefined, quietChat: boolean, running: boolean, last: boolean): boolean {
  if ((m.notes ?? []).some(n => n.kind === 'steer' && !n.text?.startsWith(SWARM_HEAD) && (!!n.text || noteAttachments(n).length > 0))) return true;
  if (quietChat && running && last && (queue ?? []).some(q => q.state === 'steering' && (!!q.text || !!q.attachments?.length))) return true;
  return false;
}
function liveWorkLabel(turns: Turn[], swarm: boolean): string {
  const who = swarm ? T('老板', 'Boss') : T('指挥家', 'Conductor');
  const fin = turns.at(-1);
  if (!fin) return T(`${who}正在处理…`, `${who} is working…`);
  const activeTool = [...fin.tools].reverse().find(t => t.status !== 'done');
  if (activeTool) {
    const sum = window?.GAHOutput?.toolSummary?.(activeTool.name, activeTool.args);
    const label = sum?.tool || activeTool.name;
    return T(`${who}正在执行 ${label}…`, `${who} is running ${label}…`);
  }
  if (fin.thinking?.trim()) return T(`${who}正在思考…`, `${who} is thinking…`);
  if (turns.length > 1) return T(`${who}正在处理（第 ${turns.length} 步）…`, `${who} is working (step ${turns.length})…`);
  return T(`${who}正在思考…`, `${who} is thinking…`);
}
/** Run by-products (changed files, team updates delivered mid-run): shown beside speech, never speech themselves. */
const isAmbientNote = (note: MessageNote) => note.kind === 'files' || (note.kind === 'steer' && !!note.text?.startsWith(SWARM_HEAD));
function hasTalkItems(
  m: Message, turns: Turn[], running: boolean, hideClosing: boolean,
  quietChat: boolean, last: boolean, queue: QueueItem[] | undefined, swarm = false,
): boolean {
  const effectiveHide = hideClosing && !hasUserSteer(m, queue, quietChat, running, last);
  if (!effectiveHide && running && last) return true;
  for (let index = 0; index < turns.length; index++) {
    const turn = turns[index];
    for (const tool of turn.tools) {
      if (deliveredSay(tool)) return true;
      if (tool.name === SWARM_ASK_TOOL && (tool.status !== 'done' || tool.ok) && swarmAskText(tool)) return true;
      if (isQuestion(tool)) return true;
    }
    const closing = turn.reply?.trim() || '';
    if (closing && index < turns.length - 1 && turn.tools.length && turn.tools.every(tool => tool.name === FINISH_TOOL)) {
      return true;
    }
    if (swarm && closing && turn.tools.length && (turn.audience ? turn.audience === 'user' : !effectiveHide)) return true;
  }
  if (m.notes?.some(note => !effectiveHide || !isAmbientNote(note))) return true;
  const fin = turns.at(-1);
  const finHidden = swarm && fin?.audience ? fin.audience === 'process' : effectiveHide;
  if (!finHidden && fin && !running && fin.reply?.trim()) return true;
  if (quietChat && running && last && (queue ?? []).some(q => q.state === 'steering' && (!!q.text || !!q.attachments?.length))) return true;
  return false;
}
function talkItems(m: Message, turns: Turn[], running: boolean, fate: AskFate, hideClosing = false, swarm = false, last = false, wake = false): TalkItem[] {
  const items: TalkItem[] = [];
  const asks: { at: number; turn: Turn; tool: ToolCall; i: number }[] = [];
  const norm = (t: string) => t.split(/\s+/).filter(Boolean).join(' ');
  const said = new Set<string>();
  let report: { index: number; at: number; length: number } | undefined;
  turns.forEach((turn, index) => {
    const at = turn.turn ?? index + 1;
    turn.tools.forEach((tool, i) => {
      const text = deliveredSay(tool);
      if (text) said.add(norm(text));
      if (text && tool.name === 'swarm_report') report = { index, at, length: norm(text).length };
      if (text) items.push({ at, order: 1, key: `say-${at}-${i}`, copy: spokenText(text), node: <Markdown text={spokenText(text)} className="body talk-say" /> });
      if (tool.name === SWARM_ASK_TOOL && (tool.status !== 'done' || tool.ok)) {
        const q = swarmAskText(tool);
        if (q) items.push({
          at, order: 1, key: `swask-${at}-${i}`, copy: q,
          node: <div className="body talk-say talk-ask">
            <div className="talk-ask-label">{T('老板请示', 'Boss asks')}</div>
            <Markdown text={q} />
          </div>,
        });
      }
      if (isQuestion(tool)) asks.push({ at, turn, tool, i });
    });
    // Words written alongside conductor_finish are the closing message to the user.
    const closing = turn.reply?.trim() || '';
    if (closing && index < turns.length - 1 && turn.tools.length && turn.tools.every(tool => tool.name === FINISH_TOOL)
      && !said.has(norm(closing))) {
      said.add(norm(closing));
      items.push({ at, order: 1, key: `finish-${at}`, copy: closing, node: <Markdown text={closing} className="body talk-say" /> });
    }
  });
  (m.notes ?? []).forEach((note, i) => {
    const at = typeof note.turn === 'number' ? note.turn : Infinity;
    const atts = noteAttachments(note);
    const user = note.kind === 'steer' && !note.text?.startsWith(SWARM_HEAD) && (!!note.text || atts.length > 0);
    items.push({ at, order: 3, key: `note-${i}`, user, ambient: isAmbientNote(note), node: user
      ? <SteerBubble text={note.text} received swarm={swarm} attachments={atts} /> : <Note note={note} /> });
  });
  const fin = turns.at(-1);
  // After swarm_report the boss often ends with a shorter internal recap ("reported to the user,
  // ending this turn"). It stays in the process view, unless real work, a question or a user
  // message came after the report.
  const lastReport = report as { index: number; at: number; length: number } | undefined;
  const isRecap = (index: number, text: string) => swarm && !!lastReport && lastReport.index < index
    && turns.slice(lastReport.index + 1, index + 1).every(turn => turn.tools.every(tool => tool.name.startsWith('swarm_')))
    && norm(text).length < lastReport.length && !/[?\uff1f]/.test(text)
    && !items.some(item => item.user && item.at >= lastReport.at);
  // The worker marks each turn's words as for the user or not; the rules here only serve turns
  // recorded before that mark existed (and a reply still streaming).
  const muteClosing = swarm && fin?.audience ? fin.audience === 'process'
    : hideClosing || (!!fin && isRecap(turns.length - 1, fin.reply || ''));
  // The boss often answers the user in the same turn that hands out the work, then ends silently
  // with swarm_end_turn. Those words are the reply. In a background wake-up only what follows the
  // user's own message counts; the rest stays in the process view.
  if (swarm) {
    const since = wake ? Math.min(Infinity, ...items.filter(item => item.user).map(item => item.at)) : -Infinity;
    turns.forEach((turn, index) => {
      const at = turn.turn ?? index + 1;
      const text = turn.reply?.trim() || '';
      if (!text || !turn.tools.length || (index === turns.length - 1 && !running)) return;
      if (turn.audience ? turn.audience === 'process' : hideClosing || at <= since || isRecap(index, text)) return;
      if (turn.tools.some(tool => deliveredSay(tool)) || said.has(norm(text))) return;
      said.add(norm(text));
      items.push({ at, order: 0, key: `mid-${at}`, copy: text, node: <Markdown text={text} className="body talk-say" /> });
    });
  }
  // Stream the closing reply live on user-facing turns (when no tools are attached to the final turn);
  // keep background Swarm wake-ups quiet unless the user steered into them.
  const streamingReply = !muteClosing && running && !!fin && !fin.tools.length && !!fin.reply?.trim() && !said.has(norm(fin.reply));
  if (streamingReply && fin) {
    items.push({ at: fin.turn ?? turns.length, order: 2, key: 'final-live', node: <Markdown text={fin.reply!} stream className="body talk-say cursor" /> });
  } else if (!muteClosing && fin && !running && fin.reply?.trim() && !said.has(norm(fin.reply))) {
    items.push({ at: fin.turn ?? turns.length, order: 2, key: 'final', copy: fin.reply, node: <Markdown text={fin.reply} className="body talk-say" /> });
  }
  if (running && last && !hideClosing && !streamingReply) {
    items.push({
      at: Infinity, order: 5, key: 'talk-working',
      node: <div className="talk-working" role="status"><span className="process-dot" /><span>{liveWorkLabel(turns, swarm)}</span></div>,
    });
  }
  // A question to the user is conversation, wherever it falls in the run: it stays in the
  // chat (not only in the step log), waiting while open and marked answered once replied to.
  const failed = m.status === 'aborted' || m.status === 'error';
  const steers = (m.notes ?? []).filter(note => note.kind === 'steer' && !note.text?.startsWith(SWARM_HEAD) && (!!note.text || noteAttachments(note).length > 0));
  asks.forEach(({ at, turn, tool, i }, n) => {
    const latest = n === asks.length - 1;
    const answered = steers.some(note => typeof note.turn === 'number' && note.turn >= at) || (latest && fate === 'answered');
    const awaiting = latest && !answered && !failed && fate === 'open';
    items.push({ at, order: 2, key: `ask-${at}-${i}`,
      node: <Tool tool={tool} turn={turn.turn} position={i} awaiting={awaiting} answered={answered} /> });
  });
  // A background wake-up that said nothing must not leave a header over a lone file list.
  if (hideClosing && !failed && items.every(item => item.ambient)) return [];
  items.sort((a, b) => (a.at === b.at ? 0 : a.at - b.at) || a.order - b.order);
  return items;
}
function TalkBody({ items }: { items: TalkItem[] }) {
  // Speech arrives as complete messages. Run activity belongs in the process view.
  return <>{items.map(item => <Fragment key={item.key}>{item.node}</Fragment>)}</>;
}
/** Whether the open session is a conductor chat: there the chat holds only the conversation. */
const isConductorChat = () => {
  const state = host.getSnapshot().state as unknown as { session_id?: string; conductor?: { enabled?: string[] } };
  return !!state.session_id && !!state.conductor?.enabled?.includes(state.session_id);
};
const useConductorChat = () => useSyncExternalStore(host.subscribe, isConductorChat, isConductorChat);
/** Whether the open session is a Swarm boss chat: internal orchestration stays in the Team Activity tab. */
const isSwarmBossChat = () => {
  const state = host.getSnapshot().state as unknown as { session_id?: string; swarm?: { enabled?: string[] } };
  return !!state.session_id && !!state.swarm?.enabled?.includes(state.session_id);
};
const useSwarmBossChat = () => useSyncExternalStore(host.subscribe, isSwarmBossChat, isSwarmBossChat);
type QueueItem = { id: string; text: string; state?: string; attachments?: QueueFile[] };
/** Run-queue items of the open session (messages sent while a run is busy). */
const getQueue = () => (host.getSnapshot().state as unknown as { queue?: QueueItem[] }).queue;
const useQueue = () => useSyncExternalStore(host.subscribe, getQueue, getQueue);
/**
 * Whether a loaded message renders nothing in the chat thread (quiet Conductor/Swarm
 * background wake-ups and internal coordination turns with nothing spoken to the user).
 * Mirrors MessageView so chat history pagination skips hidden turns instead of rendering
 * a blank window or unmounting visible messages behind hidden tails.
 */
export function useChatMessageHidden() {
  const conductorChat = useConductorChat();
  const swarmBossChat = useSwarmBossChat();
  const describe = useMessageNotice();
  const queue = useQueue();
  return useCallback((messages: Message[], index: number) => {
    const m = messages[index];
    if (!m || m.partial) return false;
    if (m.role === 'user') {
      if (describe(m)) return false;
      if (isConductorWake(m)) return isQuietConductorWake(m);
      if (isSwarmWake(m)) return swarmBossChat;
      return false;
    }
    if (m.role !== 'assistant') return false;
    if (m.status === 'aborted' || m.status === 'error') return false;
    const quietChat = conductorChat || swarmBossChat;
    const turns = shownTurns(m, (m.turns ?? []).filter(Boolean));
    const running = m.status === 'running';
    const talk = quietChat || turns.some(t => t.tools.some(tool => SAY_TOOLS.has(tool.name)));
    if (talk && (turns.length > 0 || running || !!m.notes?.length)) {
      const prevMsg = index > 0 ? messages[index - 1] : undefined;
      const swarmBgWake = swarmBossChat && !!prevMsg && isSwarmWake(prevMsg);
      return !hasTalkItems(m, turns, running, swarmBgWake, quietChat, index === messages.length - 1, queue, swarmBossChat);
    }
    return !turns.length && running && !m.text?.trim();
  }, [conductorChat, swarmBossChat, describe, queue]);
}
/** A run's execution steps (thinking, tools, replies) and its totals; rendered outside the chat. */
export const ProcessLog = memo(function ProcessLog({ message: m }: { message: Message }) {
  const turns = (m.turns ?? []).filter(Boolean), running = m.status === 'running';
  // Totals also live here; a conductor chat drops them from under the reply.
  return <div className="process-log">{turns.map((turn, index) =>
    <Step key={turn.turn ?? index} turn={turn} live={running && index === turns.length - 1} />)}
    {(m.notes ?? []).map((note, i) => note.kind === 'files' ? <Note key={`note-${i}`} note={note} /> : null)}
    <MessageStats m={m} turns={turns} /></div>;
});
/** Ordinary (non-conductor) chats keep the run's steps inline, folded above the final turn. */
function StepsBody({ m, turns, running, awaiting, finalQuestion }: { m: Message; turns: Turn[]; running: boolean; awaiting: boolean; finalQuestion: boolean }) {
  const fin = turns.at(-1);
  // Once the run has stopped, its last turn is the outcome the user sees, so it stays
  // visible even when it ended on a tool call; only a live turn stays folded in the steps.
  const finalTurn = fin && ((!fin.tools.length && fin.reply) || finalQuestion
    || (!running && (fin.reply || fin.tools.length || fin.thinking))) ? fin : null;
  const steps = finalTurn ? turns.slice(0, -1) : turns;
  // Live keeps observing after it answers: the answer stays readable until the next one arrives.
  const kept = lastAnswer(turns, running);
  // A note records the last turn started when it was delivered, so it belongs after
  // that turn. Steps are split into separate collapsible groups around notes.
  const notes = (m.notes ?? []).map((note, i) => ({ note, i, at: typeof note.turn === 'number' ? note.turn : Infinity }));
  const groups: { steps: Turn[]; notes: typeof notes }[] = [{ steps: [], notes: [] }];
  let pending = notes.slice();
  for (const step of steps) {
    const before = pending.filter(n => n.at < (step.turn ?? 0));
    if (before.length) {
      groups.at(-1)!.notes.push(...before);
      pending = pending.filter(n => !before.includes(n));
      groups.push({ steps: [], notes: [] });
    }
    groups.at(-1)!.steps.push(step);
  }
  const finalAt = finalTurn ? finalTurn.turn ?? Infinity : !running && fin?.reply ? -Infinity : Infinity;
  const after = pending.filter(n => n.at >= finalAt);
  groups.at(-1)!.notes.push(...pending.filter(n => !after.includes(n)));
  return <>
    {groups.map((group, g) => {
      const active = running && g === groups.length - 1;
      return <Fragment key={g}>
        {!!group.steps.length && <Disclosure className={'steps' + (active ? ' running' : '')} initial={active} lazy={false} title={<>
          <span className="process-dot" /><span>{active ? T('执行中 · ', 'Working · ') : T('执行过程 · ', 'Steps · ')}{group.steps.length}{T(' 步', ' steps')}</span>
        </>}>{group.steps.map((turn, index) => <Step key={turn.turn} turn={turn} live={active && !finalTurn && index === group.steps.length - 1} />)}</Disclosure>}
        {group.notes.map(n => <Note key={n.i} note={n.note} />)}
      </Fragment>;
    })}
    {kept && <Disclosure key={`kept-${kept.turn}`} className="step kept-reply" initial title={<>
      <span className="no">{T('最近答复 · 步骤 ', 'Latest answer · Step ')}{kept.turn}</span>
      {titleOf(kept) && <span className="ttl" title={titleOf(kept)}>{titleOf(kept)}</span>}
    </>}><div className="step-body"><Markdown text={kept.reply!} className="body" /></div></Disclosure>}
    {finalTurn ? <><div className="final-step-label"><span className="no">{T('步骤 ', 'Step ')}{finalTurn.turn ?? turns.length}</span>
      {titleOf(finalTurn) && <span className="ttl" title={titleOf(finalTurn)}>{titleOf(finalTurn)}</span>}<Tokens usage={finalTurn.usage} /></div>
      <Thinking text={finalTurn.thinking} stream={running} /><Summary text={summaryOf(finalTurn)} />
      {finalTurn.reply && <Markdown text={finalTurn.reply} stream={running} className={'body' + (running && !finalTurn.tools.length ? ' cursor' : '')} />}
      {finalTurn.tools.map((tool, index) => <Tool key={tool.id || index} tool={tool} turn={finalTurn.turn} position={index} awaiting={awaiting && window.GAHOutput.isAskUser(tool.name)} />)}
    </> : running ? <div className="body working cursor" /> : fin?.reply ? <><Summary text={summaryOf(fin)} /><Markdown text={fin.reply} /></> : null}
    {after.map(n => <Note key={n.i} note={n.note} />)}
  </>;
}
const MessageView = memo(function MessageView({ message: m, last, foldKey, foldCount = 0, foldOpen, foldHidden, onFold }: { message: Message; last: boolean; foldKey?: string; foldCount?: number; foldOpen?: boolean; foldHidden?: boolean; onFold?: (key: string) => void }) {
  const conductorChat = useConductorChat();
  const swarmBossChat = useSwarmBossChat();
  const quietChat = conductorChat || swarmBossChat;
  const queue = useQueue();
  const index = useContext(MessageIndex);
  // A primitive snapshot, so only messages that asked the user re-render as the thread grows.
  const askState = () => asksUser(m) ? askFate((host.getSnapshot().state as unknown as { messages?: Message[] }).messages, index) : 'open';
  const fate = useSyncExternalStore(host.subscribe, askState, askState);
  const describe = useMessageNotice();
  const notice = m.role === 'user' && describe(m);
  if (notice) return <div className="msg conductor-wake">
    <div className="cw-head">
      <span className="cw-label">{notice.label}</span>
      <span>{notice.description}</span>
      <MessageTime message={m} />
    </div>
  </div>;
  if (isConductorWake(m)) return isQuietConductorWake(m) ? null : <ConductorWake m={m} />;
  if (isSwarmWake(m)) return swarmBossChat ? null : <SwarmWake m={m} />;
  const turns = shownTurns(m, (m.turns ?? []).filter(Boolean)), running = m.status === 'running', fin = turns.at(-1);
  const text = echoesError(m, m.text) ? '' : m.text || '';
  // A terminal question is user-facing output, not a hidden execution step.
  const finalQuestion = !!fin && !['aborted', 'error'].includes(m.status ?? '')
    && fin.tools.some(t => window.GAHOutput.isAskUser(t.name) && (t.status !== 'done' || t.ok));
  const awaiting = last && finalQuestion;
  const prevMsg = index != null && index > 0 ? (host.getSnapshot().state as unknown as { messages?: Message[] }).messages?.[index - 1] : undefined;
  const swarmBgWake = swarmBossChat && !!prevMsg && isSwarmWake(prevMsg);
  const hideClosing = swarmBgWake && !hasUserSteer(m, queue, quietChat, running, last);
  const talk = quietChat || turns.some(t => t.tools.some(tool => SAY_TOOLS.has(tool.name)));
  const items = talk && m.role === 'assistant' && (turns.length > 0 || running || !!m.notes?.length) ? talkItems(m, turns, running, fate, hideClosing, swarmBossChat, last, swarmBgWake) : null;
  // In a conductor/boss chat a message sent mid-run shows at once; steering it in is background work.
  if (items && quietChat && running && last) (queue ?? []).forEach(q => {
    const received = m.notes?.some(note => note.kind === 'steer' && (note.data as { steer_id?: string } | null)?.steer_id === q.id);
    if (!received && q.state === 'steering' && (q.text || q.attachments?.length)) items.push({ at: Infinity, order: 4, key: `queued-${q.id}`, user: true,
      node: <SteerBubble text={q.text} received={false} swarm={swarmBossChat} attachments={q.attachments} /> });
  });
  // Copy what the chat shows, not a closing reply it left out.
  const reply = items ? items.map(item => item.copy).filter(Boolean).join('\n\n') : (fin ? fin.reply : text) || '';
  if (items) items.sort((a, b) => (a.at === b.at ? 0 : a.at - b.at) || a.order - b.order);
  // No bubble until the agent actually says something; the work itself lives in the workbench.
  if (items && !items.length && m.status !== 'aborted' && m.status !== 'error') return null;
  // The user's mid-run messages that come before the agent's first words are shown ahead of
  // the assistant header, so a steer never leaves an empty header above the user's own text.
  const first = items ? items.findIndex(item => !item.user) : 0;
  const lead = items ? items.slice(0, first < 0 ? items.length : first) : [];
  const body = items ? items.slice(lead.length) : null;
  const failed = m.status === 'aborted' || m.status === 'error';
  // Nothing from the agent yet: show only the user's steered words, with no assistant header.
  if (m.role === 'assistant' && !failed && (body ? !body.length : !turns.length && running && !m.text?.trim())) {
    return lead.length ? <div className={'msg ' + m.role}>{lead.map(item => <Fragment key={item.key}>{item.node}</Fragment>)}</div> : null;
  }
  // Earlier failures of a run stay in the thread (child positions are relied on) but hidden.
  return <div className={'msg ' + m.role} hidden={foldHidden || undefined}>
    {lead.map(item => <Fragment key={item.key}>{item.node}</Fragment>)}
    {m.role === 'assistant' && <div className="meta"><span className="dot" /><span className="assistant-name">GenericAgent</span>
      {m.model?.trim() && <span className="model-name" title={T('使用的模型：', 'Model used: ') + m.model}>{m.model}</span>}
      {m.reasoning_effort?.trim() && <span className="reasoning-effort" title={T('本条回复的思考强度：', 'Reasoning effort for this reply: ') + m.reasoning_effort.trim()}>{m.reasoning_effort.trim()}</span>}
      <MessageTime message={m} />
    </div>}
    {m.role === 'user' ? <>{m.source === 'conductor' && <div className="msg-source conductor">{T('来自指挥家', 'From Conductor')}</div>}{m.source === 'loop' && <div className="msg-source loop">{T('来自 Loop', 'From Loop')}</div>}<MessageAttachments items={m.attachments} />{m.text ? <div className="body">{m.text}</div> : null}<MessageTime message={m} /></> : body ? <TalkBody items={body} /> : m.role === 'assistant' && turns.length ? <StepsBody m={m} turns={turns} running={running} awaiting={awaiting} finalQuestion={finalQuestion} /> : text || running ? <Markdown text={text} stream={running} className={'body' + (running ? ' cursor' : '')} /> : null}
    {m.role === 'assistant' && <div className="message-actions">
      {!quietChat && <MessageStats m={m} turns={turns} />}
      {reply && !running && <CopyButton text={reply} label={T('复制回复', 'Copy reply')} />}
      <Slot name="message.actions" props={{ message: m }} />
    </div>}
    {(m.status === 'aborted' || m.status === 'error') && <div className={'status ' + m.status}>{STATUS[m.status]()}{m.error ? T('：', ': ') + m.error : ''}</div>}
    {foldCount > 0 && foldKey && <button type="button" className="gah-fold-failures" aria-expanded={!!foldOpen} onClick={() => onFold?.(foldKey)}>
      {foldOpen ? T(`\u6536\u8d77\u524d\u9762 ${foldCount} \u6b21\u8fde\u7eed\u5931\u8d25`, `Hide the ${foldCount} earlier failures`) : T(`\u524d\u9762\u8fd8\u6709 ${foldCount} \u6b21\u8fde\u7eed\u5931\u8d25 \u00b7 \u5c55\u5f00`, `${foldCount} earlier failures in a row \u00b7 Show`)}
    </button>}
    <Slot name="message.footer" props={{ message: m }} />
  </div>;
});
