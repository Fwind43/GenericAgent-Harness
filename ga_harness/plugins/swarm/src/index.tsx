import { useEffect, useLayoutEffect, useMemo, useRef, useState, type FormEvent, type ReactNode, type KeyboardEvent as ReactKeyboardEvent } from 'react';
import { createPortal } from 'react-dom';
import { useHost, T, defineReact, pages, type HostState, type PluginAPI } from '@gah/sdk';

type Member = {
  name: string; role?: string; session?: string; groups?: string[]; model?: string | null; model_key?: string | null;
  effort?: string | null; status?: string; branch?: string | null; worktree?: string | null; removed?: boolean; stall?: boolean; worktree_removed?: boolean;
  runs?: number; started?: number | null; finished?: number | null; pending?: number; error?: string | null;
  brief?: string; elapsed?: number; recovery?: { attempt: number; limit: number };
  pending_settings?: { model?: string | null; model_key?: string | null; effort?: string | null } | null;
};
type ModelRow = { key?: string | null; name: string; model?: string | null };
type AgentRow = { name: string; model: string; available: boolean; models: string[] };
type Catalog = { models: ModelRow[]; acp_agents?: AgentRow[] };
type Playbook = {
  id: string; name: string; name_zh: string; description: string; description_zh: string; members: { name: string }[];
};
const EFFORTS = ['low', 'medium', 'high'];
type Post = { id: number; author: string; text: string; created: number; mentions: string[]; kind: string; reply_to?: number; via?: string };
type Edge = { from: string; to: string; count: number };
const TASK_STATES = ['open', 'ready', 'claimed', 'in_review', 'blocked', 'done', 'cancelled'] as const;
type TaskStatus = typeof TASK_STATES[number];
type Task = {
  id: string; title: string; status: TaskStatus; depends_on: string[]; owner?: string | null;
  assignee?: string | null; reviewer?: string | null; review_rounds: number; description?: string;
  acceptance?: string; note?: string; review_note?: string; deliverable?: string; evidence?: string;
};
type Pin = { key: string; title: string; content: string; author: string };
type SwarmAction = (path: string, body?: Record<string, unknown>) => Promise<boolean>;
type View = {
  id: string; me: string; enabled: boolean; awaiting_user: boolean; paused?: unknown; coordinator: Member;
  members: Member[]; groups: Record<string, string[]>; posts: Post[]; total_posts: number; edges: Edge[]; wakes: number;
  tasks?: Task[]; pins?: Pin[]; escalated?: string[][];
};
type Swarm = {
  enabled: string[]; members: Record<string, { swarm: string; name: string }>; current?: string;
  view?: View | null; limits?: Record<string, number>; running?: number; persistence_error?: string | null;
};

const COORD = 'coordinator';
const errText = (error: unknown) => String((error as Error)?.message || error);

function useSwarm(api: PluginAPI) {
  const { state } = useHost();
  const [busy, setBusy] = useState(false);
  const data = (state as unknown as { swarm?: Swarm }).swarm;
  const sid = state.session_id as string | undefined;
  const run = async (path: string, body: Record<string, unknown> = {}) => {
    if (!sid) return false;
    setBusy(true);
    try { await api.post(path, { session_id: sid, ...body }); return true; }
    catch (error) { api.notice(errText(error)); return false; }
    finally { setBusy(false); }
  };
  return { data, sid, busy, run };
}

const Icon = () => (
  <svg className="gah-sw-icon" viewBox="0 0 16 16" width="14" height="14" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="1.4">
    <circle cx="8" cy="3.2" r="1.7" /><circle cx="3.2" cy="12" r="1.7" /><circle cx="12.8" cy="12" r="1.7" />
    <path d="M7 4.7 4.2 10.4M9 4.7l2.8 5.7M4.9 12h6.2" strokeLinecap="round" />
  </svg>
);
const Check = () => (
  <svg className="gah-menu-check" viewBox="0 0 16 16" width="14" height="14" aria-hidden="true"><path d="m3.5 8.5 3 3 6-7" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" /></svg>
);

const Empty = ({ title, hint, compact }: { title: string; hint?: string; compact?: boolean }) => (
  <div className={compact ? 'gah-sw-empty compact' : 'gah-sw-empty'}>
    {compact ? null : <span className="gah-sw-empty-ico" aria-hidden="true"><Icon /></span>}
    <b>{title}</b>
    {hint ? <span>{hint}</span> : null}
  </div>
);

const STATUS: Record<string, [string, string]> = {
  running: ['\u8fd0\u884c\u4e2d', 'Running'], starting: ['\u542f\u52a8\u4e2d', 'Starting'],
  queued: ['\u6392\u961f\u4e2d', 'Queued'], idle: ['\u7a7a\u95f2', 'Idle'],
  recovering: ['\u7b49\u5f85\u6062\u590d', 'Waiting to resume'],
  waiting: ['\u7b49\u5f85\u4e2d', 'Waiting'], error: ['\u51fa\u9519', 'Error'], removed: ['\u5df2\u79fb\u9664', 'Removed'],
};
const statusLabel = (s?: string) => { const v = STATUS[s || 'idle']; return v ? T(v[0], v[1]) : (s || ''); };
const fmtSecs = (s?: number) => s == null ? '' : s < 60 ? `${Math.round(s)}s` : s < 3600 ? `${Math.floor(s / 60)}m${Math.round(s % 60)}s` : `${Math.floor(s / 3600)}h${Math.floor((s % 3600) / 60)}m`;
const fmtTime = (t: number) => { const d = new Date(t * 1000); return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`; };

function Toggle({ api }: { api: PluginAPI }) {
  const { data, sid, busy, run } = useSwarm(api);
  if (!data || !sid || data.members?.[sid]) return null;
  const on = data.enabled.includes(sid);
  return (
    <button type="button" role="menuitemcheckbox" className="gah-menu-item" aria-checked={on} disabled={busy}
      onClick={() => run('toggle', { enabled: !on })}
      title={T('\u8702\u7fa4\u6a21\u5f0f\uff1a\u672c\u4f1a\u8bdd\u4f5c\u4e3a\u534f\u8c03\u8005\u7ec4\u5efa\u89d2\u8272\u56e2\u961f\uff0c\u6210\u5458\u5728\u5171\u4eab\u7559\u8a00\u677f\u4e0a\u4e92\u76f8 @ \u534f\u4f5c', 'Swarm mode: this session coordinates a team of roles that collaborate by @-mentioning each other on a shared board')}>
      <Icon /><span>{T('\u8702\u7fa4\u6a21\u5f0f', 'Swarm mode')}</span>
      {on ? <Check /> : null}
    </button>
  );
}

// Mentions graph: participants on a circle, arrows weighted by how often one @-ed the other.
function Graph({ view }: { view: View }) {
  const names = [COORD, ...view.members.filter(m => !m.removed).map(m => m.name)];
  for (const e of view.edges) for (const n of [e.from, e.to]) if (!names.includes(n)) names.push(n);
  const size = 300, c = size / 2, r = names.length > 1 ? size / 2 - 42 : 0;
  const pos: Record<string, [number, number]> = {};
  names.forEach((n, i) => { const a = -Math.PI / 2 + (2 * Math.PI * i) / names.length; pos[n] = [c + r * Math.cos(a), c + r * Math.sin(a)]; });
  const max = Math.max(1, ...view.edges.map(e => e.count));
  const status: Record<string, string | undefined> = { [COORD]: view.coordinator?.status };
  view.members.forEach(m => { status[m.name] = m.removed ? 'removed' : m.status; });
  if (!view.edges.length) return <Empty title={T('\u8fd8\u6ca1\u6709 @ \u4e92\u52a8', 'No @-mentions yet')} hint={T('\u6210\u5458\u4e4b\u95f4\u6bcf\u6b21 @ \u5bf9\u65b9\uff0c\u90fd\u4f1a\u5728\u8fd9\u91cc\u753b\u4e00\u6761\u5e26\u65b9\u5411\u7684\u8fde\u7ebf', 'Each time one participant @-mentions another, a directed edge appears here.')} />;
  return (
    <svg className="gah-sw-graph" viewBox={`0 0 ${size} ${size}`} role="img" aria-label={T('@ \u5173\u7cfb\u56fe', 'Mention graph')}>
      <defs><marker id="gah-sw-arrow" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="6" markerHeight="6" orient="auto"><path d="M0 0 8 4 0 8z" fill="currentColor" /></marker></defs>
      {view.edges.filter(e => pos[e.from] && pos[e.to] && e.from !== e.to).map(e => {
        const [x1, y1] = pos[e.from], [x2, y2] = pos[e.to];
        const dx = x2 - x1, dy = y2 - y1, len = Math.hypot(dx, dy) || 1, ux = dx / len, uy = dy / len;
        // offset sideways so a<->b pairs draw as two separate arrows
        const ox = -uy * 4, oy = ux * 4, pad = 20;
        return (
          <g key={`${e.from}>${e.to}`} className="gah-sw-edge">
            <line x1={x1 + ux * pad + ox} y1={y1 + uy * pad + oy} x2={x2 - ux * pad + ox} y2={y2 - uy * pad + oy}
              strokeWidth={1 + (3 * e.count) / max} markerEnd="url(#gah-sw-arrow)"><title>{`@${e.from} \u2192 @${e.to} \u00d7${e.count}`}</title></line>
          </g>
        );
      })}
      {names.map(n => (
        <g key={n} className={`gah-sw-node ${status[n] || 'idle'}`} transform={`translate(${pos[n][0]},${pos[n][1]})`}>
          <circle r="16" /><text y="4" textAnchor="middle">{n === COORD ? '\u2605' : n === 'user' ? 'U' : n.slice(0, 2)}</text>
          <text className="gah-sw-label" y="30" textAnchor="middle">@{n}</text>
        </g>
      ))}
    </svg>
  );
}

/** Wrap @mentions in rendered Markdown text nodes (outside code and links) so they keep the accent style. */
// Keep the separator as a separate split part to avoid lookbehind in older WebViews.
// Each match contributes [plain text, separator, handle].
const mentionParts = (text: string) => text.split(/(^|[^\p{L}\p{N}_@])(@[a-zA-Z][a-zA-Z0-9_-]{0,31})/u);

function markMentions(root: HTMLElement) {
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, {
    acceptNode: n => (n.parentElement?.closest('code,pre,a,.gah-sw-at') ? NodeFilter.FILTER_REJECT : (n.nodeValue || '').includes('@') ? NodeFilter.FILTER_ACCEPT : NodeFilter.FILTER_SKIP),
  });
  const nodes: Text[] = [];
  while (walker.nextNode()) nodes.push(walker.currentNode as Text);
  for (const node of nodes) {
    const frag = document.createDocumentFragment();
    for (const [i, part] of mentionParts(node.data).entries()) {
      if (!part) continue;
      if (i % 3 === 2) {
        const span = document.createElement('span');
        span.className = 'gah-sw-at'; span.textContent = part; frag.appendChild(span);
      } else frag.appendChild(document.createTextNode(part));
    }
    node.replaceWith(frag);
  }
}

function PostText({ text, clamp }: { text: string; clamp: boolean }) {
  const ref = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const node = ref.current;
    const out = (window as unknown as { GAHOutput?: { setMarkdown(n: HTMLElement, t: string): void } }).GAHOutput;
    if (!node) return;
    if (out) { out.setMarkdown(node, text); markMentions(node); }
    else node.textContent = text;
  }, [text]);
  return <div ref={ref} className={`gah-sw-text md${clamp ? ' clamp' : ''}`} />;
}

const hueOf = (name: string) => {
  let h = 0;
  for (const c of name) h = (h * 31 + c.charCodeAt(0)) % 360;
  return name === 'user' ? 'var(--accent)' : `hsl(${h} 55% 52%)`;
};

function PostRow({ post, floor, onReply }: { post: Post; floor?: number; onReply?: () => void }) {
  const [open, setOpen] = useState(false);
  const long = post.text.length > 280 || post.text.split('\n').length > 6;
  const md = post.kind !== 'system';
  return (
    <div className={`gah-sw-post ${post.kind}${post.author === 'user' ? ' user' : ''}${floor ? ' floor' : ''}${floor === 1 ? ' op' : ''}`}>
      {floor ? <span className="gah-sw-avatar" style={{ background: hueOf(post.author) }} aria-hidden="true">{(post.author[0] || '?').toUpperCase()}</span> : null}
      <div className="gah-sw-post-main">
      <div className="gah-sw-meta">
        <b>@{post.author}</b>{floor ? <span className={`gah-sw-floor${floor === 1 ? ' op' : ''}`}>{floor === 1 ? T('\u697c\u4e3b', 'OP') : T(`${floor}\u697c`, `#${floor}`)}</span> : null}<span className="gah-sw-id">#{post.id}</span>
        {post.kind === 'direct' ? <span className="gah-sw-direct" title={T('\u4f60\u5728\u6210\u5458\u4f1a\u8bdd\u91cc\u7684\u79c1\u804a\u6307\u793a\uff0c\u81ea\u52a8\u8bb0\u5f55\u5230\u7559\u8a00\u677f\uff0c\u4e0d\u4f1a\u5524\u9192\u4efb\u4f55\u4eba', 'Your private instruction in a member session, recorded here without waking anyone')}>{T('\u79c1\u804a', 'Private')}</span> : null}{post.reply_to ? <span>{'\u21aa'} #{post.reply_to}</span> : null}
        {post.via ? <span title={T('\u6765\u81ea\u975e\u8702\u7fa4\u8c03\u5ea6\u7684\u8fd0\u884c', 'Posted from a run not scheduled by the swarm')}>{post.via}</span> : null}
        <span className="gah-sw-time" title={new Date(post.created * 1000).toLocaleString()}>{fmtTime(post.created)}</span>
        {onReply ? <button type="button" className="gah-sw-reply" onClick={onReply}>{T('\u56de\u590d', 'Reply')}</button> : null}
      </div>
      {md ? <PostText text={post.text} clamp={long && !open} /> : <div className={`gah-sw-text${long && !open ? ' clamp' : ''}`}>{mentionParts(post.text).map((p, i) => i % 3 === 2 ? <span key={i} className="gah-sw-at">{p}</span> : p)}</div>}
      {long ? <button type="button" className="gah-sw-more" onClick={() => setOpen(!open)}>{open ? T('\u6536\u8d77', 'Less') : T('\u5c55\u5f00', 'More')}</button> : null}
      </div>
    </div>
  );
}

type Mention = { tag: string; hint: string; kind: 'member' | 'group' | 'all' };
function mentionOptions(view: View): Mention[] {
  const people = [view.coordinator, ...view.members].filter(m => m && !m.removed); // the board posts as "user", so every participant is a valid target
  return [
    ...people.map(m => ({ tag: m.name, hint: m.name === COORD ? T('\u534f\u8c03\u8005', 'Coordinator') : m.role || '', kind: 'member' as const })),
    ...Object.entries(view.groups || {}).map(([g, names]) => ({ tag: g, hint: names.map(n => `@${n}`).join(' '), kind: 'group' as const })),
    { tag: 'all', hint: T('\u6240\u6709\u6210\u5458', 'Everyone'), kind: 'all' as const },
  ];
}

const EMPTY_BOARD = <Empty title={T('\u7559\u8a00\u677f\u8fd8\u662f\u7a7a\u7684', 'The board is empty')} hint={T('\u5728\u4e3b\u5bf9\u8bdd\u91cc\u628a\u4efb\u52a1\u4ea4\u7ed9\u534f\u8c03\u8005\uff0c\u5b83\u4f1a\u62db\u52df\u6210\u5458\u5e76\u5728\u8fd9\u91cc\u5206\u5de5\u3002\n\u4e5f\u53ef\u4ee5\u76f4\u63a5\u53d1\u5e16\uff0c\u7528 @\u540d\u5b57 \u5524\u9192\u67d0\u4e2a\u6210\u5458\u3002', 'Hand the task to the coordinator in the main chat; it recruits members and splits the work here.\nYou can also post directly; @name wakes a member.')} />;

const BOARD_PAGE_SIZE = 200; // SNAPSHOT_POSTS in main.py

function usePosts(api: PluginAPI, view: View) {
  const [older, setOlder] = useState<Post[]>([]);
  const [loading, setLoading] = useState(false);
  const { state } = useHost();
  const [exhausted, setExhausted] = useState(false);
  const posts = useMemo(() => {
    if (!older.length) return view.posts;
    const ids = new Set(view.posts.map(p => p.id));
    return [...older.filter(p => !ids.has(p.id)), ...view.posts];
  }, [older, view.posts]);
  const more = async () => {
    if (!posts.length || loading || exhausted) return;
    setLoading(true);
    try {
      const res = await api.post<{ posts: Post[] }>('board', { session_id: state.session_id, before: posts[0].id });
      const page = res.posts || [];
      if (page.length < BOARD_PAGE_SIZE) setExhausted(true);
      if (page.length) setOlder(o => [...page, ...o]);
    } catch (error) { api.notice(errText(error)); }
    finally { setLoading(false); }
  };
  return { posts, more, loading, hasMore: !exhausted && !!posts.length && posts[0].id > 1 };
}

// Composer with @-completion; multiline uses a textarea (Ctrl/Cmd+Enter sends).
function Compose({ view, busy, send, placeholder, multiline, chip }: {
  view: View; busy: boolean; send: (text: string) => Promise<boolean>; placeholder: string; multiline?: boolean; chip?: ReactNode;
}) {
  const [text, setText] = useState('');
  const [at, setAt] = useState<{ start: number; q: string } | null>(null);
  const [pick, setPick] = useState(0);
  const input = useRef<HTMLInputElement & HTMLTextAreaElement>(null);
  const submit = async (event?: FormEvent) => {
    event?.preventDefault();
    const value = text.trim();
    if (!value || busy) return;
    if (await send(value)) setText('');
  };
  // @-completion: same tag shape as the backend MENTION_RE (letter first, then [A-Za-z0-9_-]).
  const options: Mention[] = at ? mentionOptions(view).filter(o => o.tag.toLowerCase().startsWith(at.q.toLowerCase())).slice(0, 8) : [];
  const menu = at && options.length ? options : null;
  const track = (value: string, caret: number | null) => {
    const hit = /(?:^|[^\w@])@([A-Za-z0-9_-]{0,32})$/.exec(value.slice(0, caret ?? value.length));
    setAt(hit ? { start: (caret ?? value.length) - hit[1].length - 1, q: hit[1] } : null);
    setPick(0);
  };
  const choose = (o: Mention) => {
    if (!at) return;
    const rest = text.slice(at.start + 1 + at.q.length).replace(/^ /, '');
    const next = `${text.slice(0, at.start)}@${o.tag} ${rest}`;
    const caret = at.start + o.tag.length + 2;
    setText(next);
    setAt(null);
    requestAnimationFrame(() => { const el = input.current; if (el) { el.focus(); el.setSelectionRange(caret, caret); } });
  };
  const keys = (event: ReactKeyboardEvent<HTMLInputElement | HTMLTextAreaElement>) => {
    if (event.nativeEvent.isComposing) return;
    if (!menu) {
      if (multiline && event.key === 'Enter' && (event.ctrlKey || event.metaKey)) { event.preventDefault(); void submit(); }
      return;
    }
    const n = menu.length;
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') setPick(i => (i + (event.key === 'ArrowDown' ? 1 : n - 1)) % n);
    else if (event.key === 'Enter' || event.key === 'Tab') choose(menu[Math.min(pick, n - 1)]);
    else if (event.key === 'Escape') setAt(null);
    else return;
    event.preventDefault();
    event.stopPropagation();
  };
  const props = {
    ref: input, value: text, disabled: busy, maxLength: 8000, autoComplete: 'off', onKeyDown: keys, onBlur: () => setAt(null),
    onChange: (e: { target: HTMLInputElement | HTMLTextAreaElement }) => { setText(e.target.value); track(e.target.value, e.target.selectionStart); },
    onClick: (e: { currentTarget: HTMLInputElement | HTMLTextAreaElement }) => track(e.currentTarget.value, e.currentTarget.selectionStart),
    role: 'combobox', 'aria-expanded': !!menu, 'aria-controls': 'gah-sw-mention', 'aria-autocomplete': 'list' as const,
    'aria-activedescendant': menu ? `gah-sw-mention-${Math.min(pick, menu.length - 1)}` : undefined,
    placeholder, title: T('@\u540d\u5b57 / @\u7ec4 / @all \u90fd\u4f1a\u5524\u9192\u5bf9\u5e94\u6210\u5458', '@name, @group or @all wakes the matching members'),
  };
  return (
    <form className={`gah-sw-compose${multiline ? ' multi' : ''}`} onSubmit={submit}>
      {menu ? <ul className="gah-sw-mention" role="listbox" id="gah-sw-mention">{menu.map((o, i) =>
        <li key={`${o.kind}:${o.tag}`} id={`gah-sw-mention-${i}`} role="option" aria-selected={i === pick} className={i === pick ? 'on' : undefined}
          onMouseDown={e => { e.preventDefault(); choose(o); }} onMouseEnter={() => setPick(i)}>
          <b>@{o.tag}</b><span>{o.hint}</span>
        </li>)}</ul> : null}
      {chip || null}
      {multiline ? <textarea {...props} rows={6} /> : <input {...props} />}
      <button type="submit" disabled={busy || !text.trim()}>{multiline ? T('\u53d1\u5e03', 'Publish') : T('\u53d1\u9001', 'Post')}</button>
    </form>
  );
}

// Remember the position before new posts change scrollHeight.
function useFollowLatest(topic: string | number | undefined, last: number | undefined) {
  const ref = useRef<HTMLDivElement>(null);
  const follow = useRef(true);
  const onScroll = () => {
    const el = ref.current;
    if (el) follow.current = el.scrollHeight - el.scrollTop - el.clientHeight <= 80;
  };
  useLayoutEffect(() => { follow.current = true; }, [topic]);
  useLayoutEffect(() => {
    const el = ref.current;
    if (el && follow.current) el.scrollTop = el.scrollHeight;
  }, [topic, last]);
  return { ref, onScroll };
}

function Board({ api, view, run, busy }: { api: PluginAPI; view: View; run: (p: string, b?: Record<string, unknown>) => Promise<boolean>; busy: boolean }) {
  const { posts, more, loading, hasMore } = usePosts(api, view);
  const last = view.posts[view.posts.length - 1]?.id;
  const list = useFollowLatest(view.id, last);
  return (
    <>
      <div className="gah-sw-board" {...list}>
        {hasMore ? <button type="button" className="gah-sw-more" disabled={loading} onClick={more}>{T('\u52a0\u8f7d\u66f4\u65e9\u7684\u5e16\u5b50', 'Load earlier posts')}</button> : null}
        {posts.length ? posts.map(p => <PostRow key={p.id} post={p} />) : EMPTY_BOARD}
      </div>
      {view.enabled ? <Compose view={view} busy={busy} send={text => run('post', { text })}
        placeholder={T('\u53d1\u5e16\uff0c@\u540d\u5b57 \u5524\u9192\u6210\u5458', 'Post, @name wakes a member')} /> : null}
    </>
  );
}

type Thread = { root: Post; posts: Post[]; last: number };
// Group posts into threads by following reply_to to the earliest loaded ancestor; system notices are left out.
function threadsOf(posts: Post[]): Thread[] {
  const byId = new Map(posts.map(p => [p.id, p]));
  const rootOf = (p: Post) => { let cur = p; const seen = new Set<number>(); while (cur.reply_to && byId.has(cur.reply_to) && !seen.has(cur.id)) { seen.add(cur.id); cur = byId.get(cur.reply_to)!; } return cur.id; };
  const map = new Map<number, Thread>();
  for (const p of posts) {
    if (p.kind === 'system') continue;
    const r = rootOf(p);
    const root = byId.get(r)!;
    if (root.kind === 'system') continue;
    const t = map.get(r) || { root, posts: [], last: 0 };
    t.posts.push(p);
    t.last = Math.max(t.last, p.created);
    map.set(r, t);
  }
  return [...map.values()].sort((a, b) => b.last - a.last);
}
const titleOf = (text: string) => {
  const line = text.split('\n').map(l => l.replace(/^[#>*\-\s]+/, '').replace(/[*_`]/g, '').trim()).find(Boolean) || '';
  return line.length > 80 ? `${line.slice(0, 80)}\u2026` : line;
};

function Forum({ api, view, run, busy }: { api: PluginAPI; view: View; run: (p: string, b?: Record<string, unknown>) => Promise<boolean>; busy: boolean }) {
  const { posts, more, loading, hasMore } = usePosts(api, view);
  const threads = threadsOf(posts);
  const [sel, setSel] = useState<number | 'new' | null>(null);
  const [reply, setReply] = useState<number | null>(null);
  const [waitNew, setWaitNew] = useState<number | null>(null);
  const current = typeof sel === 'number' ? threads.find(t => t.root.id === sel) : undefined;
  const shown = sel === 'new' ? null : current || (sel === null ? threads[0] : undefined);
  useEffect(() => { setSel(null); setReply(null); }, [view.id]);
  useEffect(() => { setReply(null); }, [shown?.root.id]);
  useEffect(() => {
    // After publishing, jump to the new topic once it shows up in the snapshot.
    if (waitNew === null) return;
    const t = threads.find(x => x.root.author === 'user' && x.root.id > waitNew);
    if (t) { setSel(t.root.id); setWaitNew(null); }
  }, [waitNew, threads]);
  const lastFloor = shown?.posts[shown.posts.length - 1]?.id;
  const floors = useFollowLatest(shown?.root.id, lastFloor);
  const maxId = posts.length ? posts[posts.length - 1].id : 0;
  const publish = async (text: string) => {
    const ok = await run('post', { text });
    if (ok) setWaitNew(maxId);
    return ok;
  };
  const target = shown ? (reply && shown.posts.some(p => p.id === reply) ? reply : shown.root.id) : null;
  const targetPost = shown?.posts.find(p => p.id === target);
  return (
    <div className="gah-sw-forum">
      <nav className="gah-sw-topics">
        {view.enabled ? <button type="button" className={`gah-sw-newtopic${sel === 'new' ? ' on' : ''}`} onClick={() => setSel('new')}>+ {T('\u65b0\u5efa\u5e16\u5b50', 'New topic')}</button> : null}
        {threads.map(t => (
          <button type="button" key={t.root.id} className={`gah-sw-topic${shown?.root.id === t.root.id ? ' on' : ''}${t.root.author === 'user' ? ' user' : ''}`} onClick={() => setSel(t.root.id)}>
            <span className="gah-sw-topic-title">{titleOf(t.root.text) || `#${t.root.id}`}</span>
            <span className="gah-sw-topic-meta">
              <span>@{t.root.author}</span>
              <span>{T(`${t.posts.length - 1} \u56de\u590d`, `${t.posts.length - 1} replies`)}</span>
              <span>{fmtTime(t.last)}</span>
            </span>
          </button>
        ))}
        {hasMore ? <button type="button" className="gah-sw-more" disabled={loading} onClick={more}>{T('\u52a0\u8f7d\u66f4\u65e9\u7684\u5e16\u5b50', 'Load earlier posts')}</button> : null}
        {!threads.length && !hasMore ? <div className="gah-sw-topics-empty">{T('\u8fd8\u6ca1\u6709\u5e16\u5b50', 'No topics yet')}</div> : null}
      </nav>
      <section className="gah-sw-thread">
        {sel === 'new' || (!shown && view.enabled) ? (
          <div className="gah-sw-newform">
            <b>{T('\u65b0\u5efa\u5e16\u5b50', 'New topic')}</b>
            <span className="gah-sw-hint">{T('\u7b2c\u4e00\u884c\u662f\u6807\u9898\uff0c\u4e0b\u9762\u5199\u4efb\u52a1\u7ec6\u8282\u3002\u7528 @\u540d\u5b57 / @\u7ec4 / @all \u6307\u6d3e\u6210\u5458\uff1b\u4e0d @ \u4efb\u4f55\u4eba\u65f6\u53ea\u662f\u53d1\u5e16\uff0c\u4e0d\u4f1a\u5524\u9192\u8c01\uff08\u534f\u8c03\u8005\u5728\u7b49\u4f60\u56de\u590d\u65f6\u9664\u5916\uff09\u3002Ctrl+Enter \u53d1\u5e03\u3002', 'The first line is the title; details go below. Use @name / @group / @all to assign members; without a mention nobody is woken (unless the coordinator is awaiting your reply). Ctrl+Enter publishes.')}</span>
            <Compose view={view} busy={busy} send={publish} multiline placeholder={T('\u6807\u9898\n\n\u4efb\u52a1\u63cf\u8ff0\u2026 @\u540d\u5b57 \u6307\u6d3e', 'Title\n\nTask details\u2026 @name to assign')} />
          </div>
        ) : shown ? (
          <>
            <header className="gah-sw-thread-head">
              <h3 className="gah-sw-thread-title">{titleOf(shown.root.text) || `#${shown.root.id}`}</h3>
              <div className="gah-sw-thread-meta">
                <span>@{shown.root.author}</span>
                <span>{T(`${shown.posts.length - 1} \u56de\u590d`, `${shown.posts.length - 1} replies`)}</span>
                <span>{T(`${new Set(shown.posts.map(p => p.author)).size} \u4eba\u53c2\u4e0e`, `${new Set(shown.posts.map(p => p.author)).size} participants`)}</span>
                <span>{T('\u6700\u540e\u6d3b\u52a8 ', 'Last active ')}{fmtTime(shown.last)}</span>
              </div>
            </header>
            <div className="gah-sw-floors" {...floors}>
              {shown.posts.map((p, i) => <PostRow key={p.id} post={p} floor={i + 1} onReply={view.enabled ? () => setReply(p.id) : undefined} />)}
            </div>
            {view.enabled ? <Compose view={view} busy={busy} send={text => run('post', { text, reply_to: target })}
              chip={targetPost && targetPost.id !== shown.root.id ? <span className="gah-sw-replychip">{'\u21aa'} #{targetPost.id} @{targetPost.author}<button type="button" onClick={() => setReply(null)} aria-label={T('\u53d6\u6d88', 'Cancel')}>{'\u00d7'}</button></span> : null}
              placeholder={T(`\u56de\u590d #${target} @${targetPost?.author || ''}\uff08\u4f1a\u5524\u9192\u8be5\u697c\u4f5c\u8005\uff09`, `Reply to #${target} @${targetPost?.author || ''} (wakes its author)`)} /> : null}
          </>
        ) : <div className="gah-sw-room-empty">{EMPTY_BOARD}</div>}
      </section>
    </div>
  );
}

function ModelEdit({ m, busy, models, save }: {
  m: Member; busy: boolean; models: Catalog | null; save: (m: Member, model: string, effort: string) => Promise<boolean>;
}) {
  const cur = m.pending_settings || m;
  const [model, setModel] = useState(cur.model_key || cur.model || '');
  const [effort, setEffort] = useState(cur.effort || '');
  const efforts = effort && !EFFORTS.includes(effort) ? [...EFFORTS, effort] : EFFORTS;
  const rows = models?.models || [];
  const agents = (models?.acp_agents || []).filter(a => a.available);
  const known = !model || rows.some(r => (r.key || r.name) === model) || agents.some(a => a.model === model || a.models.includes(model));
  const dirty = model !== (cur.model_key || cur.model || '') || effort !== (cur.effort || '');
  return (
    <div className="gah-sw-model">
      <label>
        <span>{T('\u6a21\u578b', 'Model')}</span>
        <select value={model} disabled={busy || models === null} onChange={e => setModel(e.target.value)}>
          <option value="">{T('\u9ed8\u8ba4\u6a21\u578b', 'Default model')}</option>
          {!known ? <option value={model}>{model}</option> : null}
          {rows.length ? <optgroup label={T('\u914d\u7f6e\u6a21\u578b', 'Configured models')}>
            {rows.map(r => <option key={r.key || r.name} value={r.key || r.name}>{r.name}</option>)}
          </optgroup> : null}
          {agents.map(a => <optgroup key={a.model} label={T(`ACP \u4ee3\u7406 \xb7 ${a.name}`, `ACP Agent \xb7 ${a.name}`)}>
            <option value={a.model}>{T(`\u9ed8\u8ba4 \xb7 ${a.model}`, `Default \xb7 ${a.model}`)}</option>
            {a.models.map(id => <option key={id} value={id}>{id}</option>)}
          </optgroup>)}
        </select>
      </label>
      <label>
        <span>{T('\u63a8\u7406', 'Effort')}</span>
        <select value={effort} disabled={busy} onChange={e => setEffort(e.target.value)}>
          <option value="">{T('\u9ed8\u8ba4', 'Default')}</option>
          {efforts.map(v => <option key={v} value={v}>{v}</option>)}
        </select>
      </label>
      <button type="button" className="gah-sw-on" disabled={busy || !dirty} onClick={() => void save(m, model, effort)}>{T('\u5e94\u7528', 'Apply')}</button>
      {m.pending_settings ? <div className="gah-sw-model-note">{T('\u5f53\u524d\u8fd0\u884c\u7ed3\u675f\u540e\u751f\u6548', 'Takes effect after the current run')}</div> : null}
      {models !== null && !rows.length && !agents.length ? <div className="gah-sw-model-note">{T('\u6ca1\u6709\u53ef\u9009\u7684\u6a21\u578b\u76ee\u5f55', 'No model catalog available')}</div> : null}
    </div>
  );
}

function Playbooks({ api, view, run, busy }: { api: PluginAPI; view: View; run: SwarmAction; busy: boolean }) {
  const [items, setItems] = useState<Playbook[]>([]);
  const [open, setOpen] = useState(() => !view.members.some(m => !m.removed));
  useEffect(() => {
    let active = true;
    api.post<{ templates: Playbook[] }>('templates', {})
      .then(res => { if (active) setItems(res.templates); })
      .catch(error => { if (active) api.notice(errText(error)); });
    return () => { active = false; };
  }, [api]);
  return (
    <details className="gah-sw-playbooks" open={open} onToggle={e => setOpen(e.currentTarget.open)}>
      <summary>{T('\u5957\u7528\u56e2\u961f\u6a21\u677f', 'Team playbooks')}</summary>
      {items.map(item => (
        <button type="button" key={item.id} disabled={!view.enabled || busy}
          onClick={() => void run('apply_template', { session_id: view.id, template: item.id })}>
          <strong>{T(item.name_zh, item.name)}</strong>
          <span>{item.members.map(m => `@${m.name}`).join(' \xb7 ')}</span>
          <span>{T(item.description_zh, item.description)}</span>
        </button>
      ))}
    </details>
  );
}

const OpenSessionIcon = () => (
  <svg viewBox="0 0 16 16" width="13" height="13" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round">
    <path d="M5 11 11 5M6.5 5H11v4.5" />
  </svg>
);
const StopRunIcon = () => (
  <svg viewBox="0 0 16 16" width="13" height="13" aria-hidden="true">
    <rect x="4" y="4" width="8" height="8" rx="1.5" fill="currentColor" />
  </svg>
);
const RemoveMemberIcon = () => (
  <svg viewBox="0 0 16 16" width="13" height="13" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round">
    <path d="M3.5 4.5h9M6.2 4.5V3.3a.8.8 0 0 1 .8-.8h2a.8.8 0 0 1 .8.8v1.2M5 4.5l.6 7.7a1 1 0 0 0 1 .8h2.8a1 1 0 0 0 1-.8L11 4.5" />
  </svg>
);

function MemberRow({ m, me, busy, act, enter, models, loadModels, save }: {
  m: Member; me: string; busy: boolean; act: (path: string, m: Member) => void; enter: (m: Member) => void;
  models: Catalog | null; loadModels: () => void; save: (m: Member, model: string, effort: string) => Promise<boolean>;
}) {
  const [open, setOpen] = useState(false);
  const st = m.removed ? 'removed' : m.status || 'idle';
  const openLabel = T(`\u6253\u5f00 @${m.name} \u4f1a\u8bdd\uff08\u79c1\u804a\u4e0d\u4f1a\u53d1\u5230\u7559\u8a00\u677f\uff09`, `Open @${m.name} session (private chat stays off the board)`);
  const stopLabel = st === 'recovering' ? T(`\u53d6\u6d88 @${m.name} \u6062\u590d`, `Cancel recovery for @${m.name}`) : T(`\u505c\u6b62 @${m.name} \u5f53\u524d\u8fd0\u884c`, `Stop current run for @${m.name}`);
  const removeLabel = T(`\u5c06 @${m.name} \u79fb\u51fa\u8702\u7fa4`, `Remove @${m.name} from swarm`);
  const groupsText = m.groups?.length ? m.groups.map(g => `@${g}`).join(' ') : '';
  const rolePart = [m.role, m.branch && `\u2387 ${m.branch}`].filter(Boolean).join(' \u00b7 ');
  const modelPart = [m.model || T('\u9ed8\u8ba4\u6a21\u578b', 'Default model'), m.effort].filter(Boolean).join(' \u00b7 ');
  const detail = [rolePart, modelPart].filter(Boolean).join(' \u00b7 ');
  const stText = `${statusLabel(st)}${m.recovery ? ` ${m.recovery.attempt}/${m.recovery.limit}` : ''}${st === 'running' && m.elapsed != null ? ` ${fmtSecs(m.elapsed)}` : ''}${m.pending ? ` +${m.pending}` : ''}`;
  const stTitle = m.error ? `${stText} \u00b7 ${m.error}` : m.stall ? `${stText} \u00b7 ${T('\u8fd0\u884c\u4e2d\u957f\u65f6\u95f4\u65e0\u8fdb\u5c55', 'Running without recent progress')}` : stText;
  const canOpen = Boolean(m.session && m.name !== me);
  const canStop = st === 'running' || st === 'recovering';
  const canRemove = !m.removed && m.name !== COORD;
  return (
    <div className={`gah-sw-member${m.removed ? ' removed' : ''}${m.name === me ? ' me' : ''}${open ? ' open' : ''}`}>
      <div className="gah-sw-row">
        <button type="button" className="gah-sw-name" onClick={() => { if (!open) loadModels(); setOpen(!open); }} aria-expanded={open}>
          <span className="gah-sw-main-top">
            <span className={`gah-sw-dot ${st}`} aria-hidden="true" />
            <b className="gah-sw-handle" title={`@${m.name}`}>@{m.name}</b>
            {m.name === me ? <span className="gah-sw-me" title={T('\u5f53\u524d\u4f1a\u8bdd', 'Current session')}>{T('\u5f53\u524d', 'Current')}</span> : null}
            {groupsText ? <span className="gah-sw-groups" title={groupsText}>{groupsText}</span> : null}
          </span>
          <span className={`gah-sw-st ${st}`} title={stTitle}>
            {m.stall ? <span className="gah-sw-stall" title={T('\u8fd0\u884c\u4e2d\u957f\u65f6\u95f4\u65e0\u8fdb\u5c55', 'Running without recent progress')}>{T('\u5361\u987f', 'Stalled')}</span> : null}
            <span className="gah-sw-st-text">{stText}</span>
          </span>
          <span className="gah-sw-detail" title={detail}>
            {rolePart ? <span className="gah-sw-role" title={rolePart}>{rolePart}</span> : null}
            {rolePart && modelPart ? <span className="gah-sw-sep" aria-hidden="true">{'\u00b7'}</span> : null}
            {modelPart ? <span className="gah-sw-model-tag" title={modelPart}>{modelPart}</span> : null}
          </span>
        </button>
        <div className="gah-sw-acts">
          {canOpen ? <button type="button" className="gah-sw-act gah-sw-act-open" title={openLabel} aria-label={openLabel} onClick={() => enter(m)}><OpenSessionIcon /></button> : null}
          {canStop ? <button type="button" className="gah-sw-act gah-sw-act-stop" disabled={busy} title={stopLabel} aria-label={stopLabel} onClick={() => act('cancel', m)}><StopRunIcon /></button> : null}
          {canRemove ? <button type="button" className="gah-sw-act gah-sw-act-danger" disabled={busy} title={removeLabel} aria-label={removeLabel} onClick={() => act('remove', m)}><RemoveMemberIcon /></button> : null}
        </div>
      </div>
      {open ? (
        <div className="gah-sw-brief">
          {m.brief ? <div className="gah-sw-brief-text">{m.brief}</div> : null}
          <div className="gah-sw-facts">
            <span className="gah-sw-facts-meta">
              {T('\u8fd0\u884c', 'Runs')} {m.runs || 0}
              {m.worktree ? <> {'\u00b7'} <code title={m.worktree}>{m.worktree}</code></> : null}
            </span>
            {canRemove ? (
              <button type="button" className="gah-sw-off gah-sw-respawn" disabled={busy || st === 'running' || st === 'starting'} onClick={() => act('respawn', m)}>
                {T('\u91cd\u7f6e\u4f1a\u8bdd\uff08\u6362\u8840\uff09', 'Respawn')}
              </button>
            ) : null}
          </div>
          {m.error ? <div className="gah-sw-err">{m.error}</div> : null}
          {!m.removed ? <ModelEdit key={`${m.model_key || m.model || ''}|${m.effort || ''}|${JSON.stringify(m.pending_settings || null)}`} m={m} busy={busy} models={models} save={save} /> : null}
        </div>
      ) : null}
    </div>
  );
}

function Pins({ view, run, busy }: { view: View; run: SwarmAction; busy: boolean }) {
  const pins = view.pins ?? [];
  const empty = { key: '', title: '', content: '' };
  const [draft, setDraft] = useState<typeof empty | null>(null);
  const save = async (e: FormEvent) => {
    e.preventDefault();
    if (draft && !busy && await run('pin', { action: 'set', ...draft })) setDraft(null);
  };
  return (
    <details className="gah-sw-pins">
      <summary>{T('\u7f6e\u9876\u4e8b\u5b9e', 'Pinned facts')} <span className="gah-sw-tab-n">{pins.length}</span></summary>
      <div className="gah-sw-pin-list">
        {pins.map(p => <article key={p.key} className="gah-sw-pin">
          <div className="gah-sw-pin-head"><b>{p.title}</b><small>{p.key} \u00b7 @{p.author}</small>
            <button type="button" className="gah-sw-off" disabled={busy} onClick={() => setDraft({ key: p.key, title: p.title, content: p.content })}>{T('\u7f16\u8f91', 'Edit')}</button>
            <button type="button" className="gah-sw-off" disabled={busy} onClick={() => {
              if (window.confirm(T(`\u53d6\u6d88\u7f6e\u9876 ${p.title}\uff1f`, `Unpin ${p.title}?`))) void run('pin', { action: 'delete', key: p.key });
            }}>{T('\u53d6\u6d88\u7f6e\u9876', 'Unpin')}</button>
          </div>
          <p>{p.content}</p>
        </article>)}
      </div>
      {draft ? <form className="gah-sw-pin-form" onSubmit={save}>
        <label>{T('\u77ed\u6807\u8bc6', 'Key')}<input value={draft.key} required pattern="[a-zA-Z][a-zA-Z0-9_\-]{0,31}" maxLength={32} placeholder="api-contract" onChange={e => setDraft({ ...draft, key: e.target.value })} /></label>
        <label>{T('\u6807\u9898', 'Title')}<input value={draft.title} maxLength={200} onChange={e => setDraft({ ...draft, title: e.target.value })} /></label>
        <label>{T('\u5185\u5bb9', 'Content')}<textarea value={draft.content} required maxLength={2000} rows={3} onChange={e => setDraft({ ...draft, content: e.target.value })} /></label>
        <div><button className="gah-sw-on" disabled={busy}>{T('\u4fdd\u5b58', 'Save')}</button> <button type="button" className="gah-sw-off" onClick={() => setDraft(null)}>{T('\u53d6\u6d88', 'Cancel')}</button></div>
      </form> : <button type="button" className="gah-sw-off" disabled={busy} onClick={() => setDraft(empty)}>{T('\u65b0\u589e\u7f6e\u9876', 'Add pin')}</button>}
    </details>
  );
}

function Cooldowns({ view, run, busy }: { view: View; run: SwarmAction; busy: boolean }) {
  if (!view.escalated?.length) return null;
  return <div className="gah-sw-note gah-sw-cooldowns">
    <span>{T('\u5c40\u90e8\u5524\u9192\u51b7\u5374\uff1a', 'Wake-ups on hold: ')}{view.escalated.map(group => group.map(n => `@${n}`).join(' / ')).join(' \u00b7 ')}</span>
    <button type="button" className="gah-sw-off" disabled={busy || view.awaiting_user || !view.enabled} onClick={() => run('resume')}>{T('\u89e3\u9664\u51b7\u5374', 'Clear cooldowns')}</button>
  </div>;
}

function Tasks({ view }: { view: View }) {
  const [filter, setFilter] = useState<TaskStatus | 'all'>('all');
  const labels: Record<TaskStatus, string> = {
    open: T('\u7b49\u5f85\u4f9d\u8d56', 'Waiting on dependencies'), ready: T('\u5f85\u8ba4\u9886', 'Ready'),
    claimed: T('\u8fdb\u884c\u4e2d', 'Claimed'), in_review: T('\u9a8c\u6536\u4e2d', 'In review'),
    blocked: T('\u53d7\u963b', 'Blocked'), done: T('\u5df2\u5b8c\u6210', 'Done'), cancelled: T('\u5df2\u53d6\u6d88', 'Cancelled'),
  };
  const tasks = view.tasks ?? [];
  const taskById = new Map(tasks.map(task => [task.id, task]));
  const groups = TASK_STATES.filter(status => filter === 'all' || filter === status)
    .map(status => ({ status, items: tasks.filter(task => task.status === status) })).filter(group => group.items.length);
  return <div className="gah-sw-tasks">
    <label className="gah-sw-task-filter">{T('\u72b6\u6001', 'Status')}
      <select value={filter} onChange={e => setFilter(e.target.value as typeof filter)}>
        <option value="all">{T('\u5168\u90e8', 'All')} ({tasks.length})</option>
        {TASK_STATES.map(status => <option key={status} value={status}>{labels[status]}</option>)}
      </select>
    </label>
    <div className="gah-sw-task-list">
      {!groups.length ? <Empty compact title={T('\u6ca1\u6709\u5339\u914d\u7684\u4efb\u52a1', 'No matching tasks')} /> : null}
      {groups.map(({ status, items }) => <section key={status}>
        <h3>{labels[status]} <span className="gah-sw-tab-n">{items.length}</span></h3>
        {items.map(task => {
          const details = [
            [T('\u8bf4\u660e', 'Description'), task.description], [T('\u9a8c\u6536\u6807\u51c6', 'Acceptance'), task.acceptance],
            [T('\u4ea7\u51fa\u7269', 'Deliverable'), task.deliverable], [T('\u9a8c\u8bc1\u8bc1\u636e', 'Evidence'), task.evidence],
            [T('\u8fdb\u5c55\u5907\u6ce8', 'Progress note'), task.note], [T('\u9a8c\u6536\u610f\u89c1', 'Review note'), task.review_note],
          ].filter(([, value]) => value);
          return <article key={task.id} className="gah-sw-task">
            <div className="gah-sw-task-head"><code>{task.id}</code><b>{task.title}</b><span className={`gah-sw-task-badge ${status}`}>{labels[status]}</span></div>
            <div className="gah-sw-task-meta">
              <span>{T('\u8d1f\u8d23\u4eba', 'Owner')}: {task.owner ? `@${task.owner}` : '\u2013'}</span>
              <span>{T('\u9a8c\u6536\u4eba', 'Reviewer')}: {task.reviewer ? `@${task.reviewer}` : '\u2013'}</span>
              {task.assignee ? <span>{T('\u6307\u6d3e', 'Assigned')}: @{task.assignee}</span> : null}
              <span>{T('\u6253\u56de', 'Changes requested')}: {task.review_rounds}</span>
            </div>
            {task.depends_on.length ? <div className="gah-sw-task-meta">
              <span>{T('\u4f9d\u8d56', 'Depends on')}:</span>
              {task.depends_on.map(id => <code key={id} className="gah-sw-task-badge" title={taskById.get(id)?.title}>{id}{taskById.get(id)?.status === 'done' ? ' \u2713' : ''}</code>)}
            </div> : null}
            {details.length ? <details><summary>{T('\u4efb\u52a1\u8be6\u60c5', 'Task details')}</summary><dl>
              {details.map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}
            </dl></details> : null}
          </article>;
        })}
      </section>)}
    </div>
  </div>;
}

function Panel({ api }: { api: PluginAPI }) {
  const { data, sid, busy, run } = useSwarm(api);
  const [open, setOpen] = useState(false);
  const [tab, setTab] = useState<'board' | 'tasks' | 'members' | 'graph'>('board');
  const box = useRef<HTMLDivElement>(null);
  const pop = useRef<HTMLDivElement>(null);
  const kebab = useRef<HTMLDivElement>(null);
  const [menu, setMenu] = useState(false);
  const [models, setModels] = useState<Catalog | null>(null);
  const modelsLoading = useRef(false);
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
    return () => { document.removeEventListener('mousedown', down); document.removeEventListener('touchstart', down); document.removeEventListener('keydown', key); };
  }, [open]);
  useEffect(() => { setOpen(false); }, [sid]);
  useEffect(() => { if (!open) setMenu(false); }, [open]);
  useEffect(() => {
    if (!menu) return;
    const down = (event: Event) => { if (!kebab.current?.contains(event.target as Node)) setMenu(false); };
    const key = (event: KeyboardEvent) => { if (event.key === 'Escape') { event.stopPropagation(); setMenu(false); } };
    document.addEventListener('mousedown', down);
    document.addEventListener('keydown', key, true);
    return () => { document.removeEventListener('mousedown', down); document.removeEventListener('keydown', key, true); };
  }, [menu]);
  const swid = data?.view?.id || '';
  const tail = data?.view?.posts || [];
  const lastId = tail.length ? tail[tail.length - 1].id : 0;
  const [seen, setSeen] = useState<number | null>(null);
  useEffect(() => {
    if (!swid) { setSeen(null); return; }
    let stored: string | null = null;
    try { stored = localStorage.getItem(`gah-sw-seen:${swid}`); } catch { /* storage unavailable */ }
    setSeen(stored === null ? null : Number(stored) || 0);
  }, [swid]);
  useEffect(() => {
    // First sight of a swarm counts its existing history as read; after that, reading the board marks it read.
    if (!swid || (seen !== null && !(open && tab === 'board' && lastId > seen))) return;
    setSeen(lastId);
    try { localStorage.setItem(`gah-sw-seen:${swid}`, String(lastId)); } catch { /* storage unavailable */ }
  }, [swid, seen, open, tab, lastId]);
  // Always refetch on expand (stale list stays visible meanwhile), and refetch when the host model catalog changes.
  const loadModels = () => {
    if (modelsLoading.current) return;
    modelsLoading.current = true;
    api.post<Catalog>('models', { session_id: sid })
      .then(setModels)
      .catch(error => { api.notice(errText(error)); setModels(null); })
      .finally(() => { modelsLoading.current = false; });
  };
  const save = (m: Member, model: string, effort: string) => run('model', { name: m.name, model, effort });
  const { state: host } = useHost();
  const modelSig = `${sid}|${JSON.stringify((((host as unknown as { models?: { items?: ModelRow[] } })?.models?.items) || []).map(r => [r.key, r.name, r.model]))}`;
  const seenSig = useRef(modelSig);
  useEffect(() => {
    if (seenSig.current === modelSig) return;
    seenSig.current = modelSig;
    if (models !== null) loadModels();
  }, [modelSig]); // eslint-disable-line react-hooks/exhaustive-deps
  const view = data?.view;
  if (!data || !sid || !view) return null;
  const isCoord = view.me === COORD;
  const live = view.members.filter(m => !m.removed);
  const running = live.filter(m => m.status === 'running').length + (view.coordinator?.status === 'running' ? 1 : 0);
  const act = async (path: string, m: Member) => {
    if (path === 'respawn') {
      const handoff = window.prompt(T(`\u4e3a @${m.name} \u65b0\u5efa\u4f1a\u8bdd\uff0c\u4fdd\u7559\u65e7\u4f1a\u8bdd\u548c\u4efb\u52a1\u3002\u4ea4\u63a5\u6458\u8981\uff08\u53ef\u9009\uff0c\u6700\u591a 4000 \u5b57\uff09`,
        `Start a fresh session for @${m.name}, keeping the old session and tasks. Optional handoff (up to 4000 characters)`));
      if (handoff !== null) await run(path, { session_id: view.id, name: m.name, handoff });
      return;
    }
    if (path === 'remove' && !window.confirm(T(`\u786e\u5b9a\u628a @${m.name} \u79fb\u51fa\u8702\u7fa4\uff1f`, `Remove @${m.name} from the swarm?`))) return;
    const removeWorktree = path === 'remove' && !!m.worktree && !m.worktree_removed && window.confirm(
      T('\u540c\u65f6\u56de\u6536\u5e72\u51c0\u7684\u5de5\u4f5c\u6811\u5e76\u4fdd\u7559\u5206\u652f\uff1f\u9009\u62e9\u53d6\u6d88\u4f1a\u4fdd\u7559\u5de5\u4f5c\u6811\u3002', 'Also remove the clean worktree and keep its branch? Cancel to keep the worktree.'),
    );
    await run(path, { name: m.name, ...(path === 'remove' ? { remove_worktree: removeWorktree } : {}) });
  };
  const enter = async (m: Member) => {
    if (!m.session) return;
    setOpen(false);
    try { api.setState(await api.host.post<HostState>('/api/sessions', { action: 'select', id: m.session }), true); pages.home(); }
    catch (error) { api.notice(errText(error)); }
  };
  const fresh = seen === null ? [] : view.posts.filter(p => p.id > seen && p.author !== 'user');
  const latest = fresh[fresh.length - 1];
  const gist = latest ? `@${latest.author}: ${latest.text.replace(/\s+/g, ' ').trim()}` : '';
  const label = isCoord ? T('\u8702\u7fa4', 'Swarm') : `@${view.me}`;
  const state = !view.enabled ? T('\u5df2\u5173\u95ed', 'Off') : view.awaiting_user ? T('\u7b49\u5f85\u4f60\u7684\u56de\u590d', 'Awaiting your reply') : view.paused ? T('\u5df2\u6682\u505c', 'Paused') : '';
  return (
    <div className="gah-sw-anchor" ref={box}>
      <button type="button" className={`gah-sw-chip${view.enabled ? ' on' : ''}${open ? ' open' : ''}`} aria-expanded={open} onClick={() => setOpen(!open)}
        title={isCoord ? T('\u8702\u7fa4\u6a21\u5f0f\uff1a\u672c\u4f1a\u8bdd\u662f\u534f\u8c03\u8005', 'Swarm mode: this session is the coordinator') : T('\u672c\u4f1a\u8bdd\u662f\u8702\u7fa4\u6210\u5458\uff1b\u5728\u8fd9\u91cc\u79c1\u804a\u4e0d\u4f1a\u53d1\u5230\u7559\u8a00\u677f', 'This session is a swarm member; chatting here stays off the board')}>
        <Icon /><span>{label}</span>
        <span className="gah-sw-count">{running ? `${running}/${live.length + 1}` : live.length + 1}</span>
        {state ? <span className="gah-sw-state">{state}</span> : null}
        {fresh.length && !open ? <span className="gah-sw-latest" title={gist}><span className="gah-sw-gist">{gist}</span></span> : null}
        <svg className="gah-sw-caret" viewBox="0 0 16 16" width="10" height="10" aria-hidden="true"><path d="m4 6 4 4 4-4" fill="none" stroke="currentColor" strokeWidth="1.6" /></svg>
      </button>
      {open ? (
        <div className="gah-sw" ref={pop} role="dialog" aria-label={T('\u8702\u7fa4', 'Swarm')}>
          <div className="gah-sw-bar">
            <div className="gah-sw-tabs" role="tablist">
              {(['board', 'tasks', 'members', 'graph'] as const).map(k => (
                <button key={k} type="button" role="tab" aria-selected={tab === k} className={tab === k ? 'on' : ''} onClick={() => setTab(k)}>
                  {k === 'board' ? T('\u7559\u8a00\u677f', 'Board') : k === 'tasks' ? T('\u4efb\u52a1', 'Tasks') : k === 'members' ? T('\u6210\u5458', 'Members') : T('\u5173\u7cfb', 'Graph')}
                  <span className="gah-sw-tab-n">{k === 'board' ? view.total_posts : k === 'tasks' ? (view.tasks?.length ?? 0) : k === 'members' ? live.length + 1 : view.edges.length}</span>
                </button>
              ))}
            </div>
            {view.enabled && view.paused && !view.awaiting_user ? <button type="button" className="gah-sw-on" disabled={busy} onClick={() => run('resume')} title={String(view.paused)}>{T('\u7ee7\u7eed', 'Resume')}</button> : null}
            {isCoord && !view.enabled ? <button type="button" className="gah-sw-on" disabled={busy} onClick={() => run('toggle', { enabled: true })}>{T('\u91cd\u65b0\u5f00\u542f\u8702\u7fa4', 'Turn swarm on')}</button> : null}
            <button type="button" className="gah-sw-kebab-btn gah-sw-popout" title={T('\u5728\u65b0\u7a97\u53e3\u6253\u5f00\u7fa4\u804a', 'Open group chat in a new window')}
              aria-label={T('\u5f39\u51fa\u7fa4\u804a\u7a97\u53e3', 'Pop out group chat')} onClick={() => { setOpen(false); popout(view.id, sid); }}>
              <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true"><path d="M9 2.5h4.5V7M13.5 2.5 8 8M11.5 9.5v3a1 1 0 0 1-1 1h-7a1 1 0 0 1-1-1v-7a1 1 0 0 1 1-1h3" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round" /></svg>
            </button>
            {isCoord && view.enabled ? (
              <div className="gah-sw-kebab" ref={kebab}>
                <button type="button" className={`gah-sw-kebab-btn${menu ? ' open' : ''}`} aria-haspopup="menu" aria-expanded={menu} aria-label={T('\u66f4\u591a', 'More')} title={T('\u66f4\u591a', 'More')} onClick={() => setMenu(!menu)}>
                  <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true"><circle cx="3.5" cy="8" r="1.3" fill="currentColor" /><circle cx="8" cy="8" r="1.3" fill="currentColor" /><circle cx="12.5" cy="8" r="1.3" fill="currentColor" /></svg>
                </button>
                {menu ? (
                  <div className="gah-sw-menu" role="menu">
                    <button type="button" role="menuitem" className="gah-sw-danger" disabled={busy} onClick={() => { setMenu(false); void run('toggle', { enabled: false }); }}>
                      <b>{T('\u5173\u95ed\u8702\u7fa4', 'Turn off swarm')}</b>
                      <span>{T('\u505c\u6b62\u81ea\u52a8\u5524\u9192\u6210\u5458\uff0c\u7559\u8a00\u548c\u4f1a\u8bdd\u90fd\u4fdd\u7559\n\u53ef\u4ee5\u968f\u65f6\u91cd\u65b0\u5f00\u542f', 'Stops auto-waking members; posts and sessions are kept.\nYou can turn it back on anytime.')}</span>
                    </button>
                  </div>
                ) : null}
              </div>
            ) : null}
          </div>
          {view.enabled && view.paused && !view.awaiting_user ? <div className="gah-sw-note">{T('\u5df2\u6682\u505c\u81ea\u52a8\u5524\u9192\uff1a', 'Auto-wake paused: ')}{String(view.paused)}</div> : null}
          {view.enabled && view.awaiting_user ? <div className="gah-sw-note">{T('\u81ea\u52a8\u5524\u9192\u5df2\u6682\u505c\u3002\u5728\u534f\u8c03\u8005\u5bf9\u8bdd\u4e2d\u56de\u590d\uff0c\u6216\u5728\u770b\u677f\u53d1\u5e16\u5373\u53ef\u7ee7\u7eed\u3002', 'Automatic wake-ups are on hold. Reply in the coordinator chat or post on the board to continue.')}</div> : null}
          {data.persistence_error ? <div className="gah-sw-note err">{data.persistence_error}</div> : null}
          <Cooldowns view={view} run={run} busy={busy} />
          {tab === 'board' || tab === 'tasks' ? <Pins key={`pins:${view.id}`} view={view} run={run} busy={busy} /> : null}
          {tab === 'tasks' ? <Tasks key={`tasks:${view.id}`} view={view} /> : null}
          {tab === 'board' ? <Board key={view.id} api={api} view={view} run={run} busy={busy} /> : null}
          {tab === 'members' ? (
            <div className="gah-sw-members-panel">
              <Playbooks key={view.id} api={api} view={view} run={run} busy={busy} />
              <div className="gah-sw-list">
                <MemberRow m={{ ...view.coordinator, name: COORD, role: T('\u534f\u8c03\u8005', 'Coordinator') }} me={view.me} busy={busy} act={act} enter={enter} models={models} loadModels={loadModels} save={save} />
                {live.map(m => <MemberRow key={m.session || m.name} m={m} me={view.me} busy={busy || !view.enabled} act={act} enter={enter} models={models} loadModels={loadModels} save={save} />)}
                {!live.length ? <Empty compact title={T('\u8fd8\u6ca1\u6709\u62db\u52df\u5176\u4ed6\u6210\u5458', 'No other members yet')} hint={T('\u534f\u8c03\u8005\u4f1a\u6309\u4efb\u52a1\u9700\u8981\u62db\u52df\u89d2\u8272\uff0c\u6bcf\u4e2a\u6210\u5458\u90fd\u6709\u72ec\u7acb\u4f1a\u8bdd', 'The coordinator recruits roles as needed; each member gets its own session.')} /> : null}
              </div>
              {data.limits ? (
                <div className="gah-sw-list-foot">
                  <span>{T('\u5168\u5c40\u8fd0\u884c', 'Running globally')}</span>
                  <b>{data.running ?? 0}{data.limits.global_max ? ` / ${data.limits.global_max}` : ''}</b>
                </div>
              ) : null}
            </div>
          ) : null}
          {tab === 'graph' ? <Graph view={view} /> : null}
        </div>
      ) : null}
    </div>
  );
}

// "/swarm" (on), "/swarm off", "/swarm resume", "/swarm <text>" (post to the board as @user).
function Slash({ api }: { api: PluginAPI }) {
  const { data, sid, run } = useSwarm(api);
  const latest = useRef({ data, sid, run });
  useLayoutEffect(() => { latest.current = { data, sid, run }; }, [data, sid, run]);
  useEffect(() => api.intercept(text => {
    const { data, sid, run } = latest.current;
    const match = /^\/swarm(?:\s+([\s\S]*))?$/i.exec(text.trim());
    if (!match || !sid || !data) return false;
    const arg = (match[1] || '').trim();
    const low = arg.toLowerCase();
    const view = data.view;
    if (!arg || low === 'on') void run('toggle', { enabled: true });
    else if (low === 'off' || low === T('\u5173\u95ed', 'off')) void run('toggle', { enabled: false });
    else if (low === 'resume') void run('resume');
    else if (!view) throw new Error(T('\u5f53\u524d\u4f1a\u8bdd\u4e0d\u5728\u8702\u7fa4\u4e2d\uff0c\u5148\u7528 /swarm \u5f00\u542f', 'This session is not in a swarm; start one with /swarm'));
    else void run('post', { text: arg });
    return true;
  }), [api]);
  return null;
}

// Pop-out "group chat" window: same app, opened with ?gah_swarm=<id>&s=<session>, showing only the swarm.
const ROOM = (() => { try { const q = new URLSearchParams(window.location.search); return q.get('gah_swarm') ? { id: q.get('gah_swarm') || '', sid: q.get('s') || '' } : null; } catch { return null; } })();
function popout(id: string, sid: string) {
  const url = `${window.location.pathname}?gah_swarm=${encodeURIComponent(id)}&s=${encodeURIComponent(sid)}`;
  const w = window.open(url, `gah-swarm-${id}`, 'popup=yes,width=980,height=780');
  if (w) w.focus();
}

function Room({ api }: { api: PluginAPI }) {
  const { data, sid, busy, run } = useSwarm(api);
  const switching = useRef(false);
  useEffect(() => {
    // The pop-out normally inherits the opener's chat; if not, point this window at the swarm session.
    if (!ROOM?.sid || !sid || sid === ROOM.sid || switching.current) return;
    switching.current = true;
    api.host.post<HostState>('/api/sessions', { action: 'select', id: ROOM.sid })
      .then(st => api.setState(st, true)).catch(error => api.notice(errText(error)));
  }, [api, sid]);
  const view = data?.view;
  type RoomMode = 'forum' | 'chat' | 'tasks';
  const [mode, setMode] = useState<RoomMode>(() => {
    try { const saved = localStorage.getItem('gah-sw-room-mode'); return saved === 'chat' || saved === 'tasks' ? saved : 'forum'; }
    catch { return 'forum'; }
  });
  const pickMode = (m: RoomMode) => { setMode(m); try { localStorage.setItem('gah-sw-room-mode', m); } catch { /* ignore */ } };
  useEffect(() => { document.title = `${T('\u8702\u7fa4\u7fa4\u804a', 'Swarm chat')}${view ? ` \u00b7 ${view.members.filter(m => !m.removed).length + 1}` : ''}`; }, [view]);
  let body;
  if (!data || !sid) body = <div className="gah-sw-room-empty">{T('\u52a0\u8f7d\u4e2d\u2026', 'Loading\u2026')}</div>;
  else if (!view) body = <div className="gah-sw-room-empty">{T('\u5f53\u524d\u4f1a\u8bdd\u4e0d\u5728\u8702\u7fa4\u4e2d', 'This session is not in a swarm')}</div>;
  else {
    const people = [{ ...view.coordinator, name: COORD, role: T('\u534f\u8c03\u8005', 'Coordinator') } as Member, ...view.members.filter(m => !m.removed)];
    const state = !view.enabled ? T('\u5df2\u5173\u95ed', 'Off') : view.awaiting_user ? T('\u7b49\u5f85\u4f60\u7684\u56de\u590d', 'Awaiting your reply') : view.paused ? T('\u5df2\u6682\u505c', 'Paused') : '';
    body = (
      <>
        <header className="gah-sw-room-head">
          <Icon /><b>{T('\u8702\u7fa4\u7fa4\u804a', 'Swarm chat')}</b>
          <span className="gah-sw-room-sub">{view.me === COORD ? '' : `@${view.me} \u00b7 `}{T(`${people.length} \u4f4d\u6210\u5458`, `${people.length} members`)}</span>
          {state ? <span className="gah-sw-state">{state}</span> : null}
          <span className="gah-sw-modes" role="tablist">
            <button type="button" role="tab" aria-selected={mode === 'forum'} className={mode === 'forum' ? 'on' : undefined} onClick={() => pickMode('forum')}>{T('\u8bba\u575b', 'Forum')}</button>
            <button type="button" role="tab" aria-selected={mode === 'chat'} className={mode === 'chat' ? 'on' : undefined} onClick={() => pickMode('chat')}>{T('\u7fa4\u804a', 'Chat')}</button>
            <button type="button" role="tab" aria-selected={mode === 'tasks'} className={mode === 'tasks' ? 'on' : undefined} onClick={() => pickMode('tasks')}>{T('\u4efb\u52a1', 'Tasks')}</button>
          </span>
          {view.enabled && view.paused && !view.awaiting_user ? <button type="button" className="gah-sw-on" disabled={busy} onClick={() => run('resume')}>{T('\u7ee7\u7eed', 'Resume')}</button> : null}
        </header>
        <div className="gah-sw-room-body">
          <aside className="gah-sw-room-roster">
            {people.map(m => (
              <div key={m.name} className="gah-sw-room-person" title={m.error || m.role || ''}>
                <span className={`gah-sw-dot ${m.status || 'idle'}`} />
                <span className="gah-sw-room-name">@{m.name}{m.name === view.me ? <i>{T('\uff08\u6211\uff09', ' (me)')}</i> : null}</span>
                <span className="gah-sw-room-role">{m.role || ''}</span>
                <span className="gah-sw-room-st">{m.stall ? <span className="gah-sw-stall">{T('\u5361\u987f', 'Stalled')}</span> : statusLabel(m.status)}</span>
              </div>
            ))}
          </aside>
          <main className={`gah-sw-room-main ${mode}`}>
            {data.persistence_error ? <div className="gah-sw-note err">{data.persistence_error}</div> : null}
            <Cooldowns view={view} run={run} busy={busy} />
            <Pins key={`pins:${view.id}`} view={view} run={run} busy={busy} />
            {mode === 'tasks' ? <Tasks key={`tasks:${view.id}`} view={view} /> : mode === 'forum' ? <Forum key={view.id} api={api} view={view} run={run} busy={busy} /> : <Board key={view.id} api={api} view={view} run={run} busy={busy} />}
          </main>
        </div>
      </>
    );
  }
  return createPortal(<div className="gah-sw-room">{body}</div>, document.body);
}

function SwarmPlugin({ api }: { api: PluginAPI }) {
  useEffect(() => api.mount('composer-menu', <Toggle api={api} />), [api]);
  useEffect(() => ROOM ? undefined : api.mount('header', <Panel api={api} />), [api]);
  useEffect(() => {
    if (!ROOM) return;
    document.documentElement.classList.add('gah-sw-room-mode');
    return () => document.documentElement.classList.remove('gah-sw-room-mode');
  }, []);
  return ROOM ? <><Slash api={api} /><Room api={api} /></> : <Slash api={api} />;
}

defineReact('swarm', SwarmPlugin);
