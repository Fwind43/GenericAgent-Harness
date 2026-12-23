import { useRef, useSyncExternalStore } from 'react';
import { clientId, isServerSnapshot, markServerSnapshot, request, setViewing, viewing } from './api';
import { T, errorText } from './i18n';
import { expandRows, onRows, rowsToken } from './rows';
import type { HostSnapshot, HostState, Message, NoticeAction, Session, Turn, Usage, WebManifest, RunEvent } from './types';

/** Branch changes can reuse an absolute index and even the same clipped preview. */
function matchesOutline(item: Message, full: Message) {
  if (!item?.partial || !full || full.partial || full.role !== item.role
      || (full.run_id ?? '') !== (item.run_id ?? '') || full.created_at !== item.created_at
      || full.status !== item.status) return false;
  if (item.text_digest) return item.text_digest === full.text_digest;
  return item.role !== 'user' || (item.text ?? '') === (full.text ?? '');
}

/** Keep previously hydrated messages across snapshots of the same session. */
export function keepLoaded(prev: Message[], next: Message[]): Message[] {
  return next.map((item, i) => matchesOutline(item, prev[i]) ? prev[i] : item);
}

const PARTS = ['summary', 'reply', 'thinking'] as const;
type Part = typeof PARTS[number];
/** Mirror of ``ga_harness.run_output.apply_event`` for streamed fragments, plus turn patches. */
function fold(message: Message, event: RunEvent): Message {
  const { patch, name, data } = event;
  if (patch) {
    const next: Message = { ...message, ...(patch.head ?? {}) };
    const turn = patch.turn;
    if (turn) {
      const turns = message.turns ?? [], at = turns.findLastIndex(item => item.turn === turn.turn);
      next.turns = at < 0 ? [...turns, turn] : turns.map((item, i) => i === at ? turn : item);
    }
    return next;
  }
  if (message.status !== 'running') return message;
  if (name === 'agent.chunk') return { ...message, text: (message.text ?? '') + String(data ?? '') };
  if (name !== 'assistant.delta' || !data || typeof data !== 'object' || Array.isArray(data)) return message;
  const { turn: number = 0, part, text } = data as { turn?: number; part?: string; text?: unknown };
  if (!PARTS.includes(part as Part) || typeof text !== 'string' || !text) return message;
  const key = part as Part, turns = message.turns ?? [], at = turns.findLastIndex(item => item.turn === number);
  const turn: Turn = at < 0 ? { turn: number, summary: '', reply: '', thinking: '', status: 'running', tools: [] } : turns[at];
  const updated = { ...turn, [key]: (turn[key] ?? '') + text };
  return { ...message, turns: at < 0 ? [...turns, updated] : turns.map((item, i) => i === at ? updated : item) };
}

type Listener = () => void;
type HostListener = (data: unknown) => void;
export class HostStore {
  private snapshot: HostSnapshot = { state: { running: false, messages: [] }, connected: false, changing: false, notice: '' };
  private listeners = new Set<Listener>();
  private events = new Map<string, Set<HostListener>>();
  private locks = new Set<symbol>();
  private source: EventSource | null = null;
  private flushTimer: ReturnType<typeof setTimeout> | undefined;
  private publishedState = this.snapshot.state;
  private runSeq = new Map<string, number>();
  private acceptedSnapshots = new Set<string>();
  private refreshVersion = 0;
  private refreshFlight?: { view: string; promise: Promise<void>; again: boolean };
  private refreshTimer: ReturnType<typeof setTimeout> | undefined;
  private resyncing = false;
  private pendingRead = new Set<string>();
  private readFlight?: string;
  // Id of the last SSE event applied. A reopened stream sends it so the server replays just the
  // missed events ("resume") instead of a full snapshot, while its backlog still covers it.
  // Cleared when state is reloaded over HTTP: replaying appended chunks onto it would duplicate.
  private lastId = '';
  private pending: [string, RunEvent][] = [];
  getSnapshot = () => this.snapshot;
  subscribe = (listener: Listener) => { this.listeners.add(listener); return () => { this.listeners.delete(listener); }; };
  on(type: string, listener: HostListener) {
    const group = this.events.get(type) ?? new Set<HostListener>();
    this.events.set(type, group); group.add(listener);
    return () => { group.delete(listener); };
  }
  emit(type: string, data: unknown) {
    this.events.get(type)?.forEach(fn => { try { fn(data); } catch (e) { console.error('[gah host event]', e); } });
  }
  private flush = () => {
    clearTimeout(this.flushTimer); this.flushTimer = undefined;
    this.listeners.forEach(fn => fn());
    if (this.publishedState !== this.snapshot.state) {
      this.publishedState = this.snapshot.state; this.emit('state', this.snapshot.state);
    }
    this.emit('sync', { running: this.snapshot.state.running, changing: this.snapshot.changing });
  };
  private update(change: Partial<HostSnapshot>, batch = false) {
    this.snapshot = { ...this.snapshot, ...change };
    // Coalesce streamed events, without rAF starvation in a hidden tab.
    if (!batch) this.flush();
    else if (!this.flushTimer) this.flushTimer = setTimeout(this.flush, 50);
  }
  // Page requests must not cross a switch, rewind, or replacement of the transcript.
  private historyVersion = 0;
  get historyRevision() { return this.historyVersion; }
  private mergePage(messages: Message[], start = 0, sameSession = true) {
    const prev = this.snapshot.state.messages;
    const reusable = sameSession && start + messages.length >= prev.length && start <= prev.length
      && messages.every((item, i) => {
        const old = prev[start + i];
        if (!old) return true;
        if (old.role !== item.role || old.run_id !== item.run_id || old.created_at !== item.created_at) return false;
        if (item.role === 'user') return old.text_digest && item.text_digest
          ? old.text_digest === item.text_digest : old.text === item.text;
        return true;
      });
    if (!reusable) ++this.historyVersion;
    if (!start) return reusable ? keepLoaded(prev, messages) : messages;
    const result = reusable ? prev.slice(0, start) : new Array<Message>(start);
    messages.forEach((m, i) => {
      result[start + i] = reusable && matchesOutline(m, prev[start + i]) ? prev[start + i] : m;
    });
    return result;
  }
  setState = (state: HostState) => {
    const id = isServerSnapshot(state) ? state._snapshot_id : undefined;
    if (id) {
      // The HTTP reply and SSE notification can arrive in either order, with
      // streaming updates in between. Never replace newer state with that duplicate.
      if (this.acceptedSnapshots.has(id)) return;
      this.acceptedSnapshots.add(id);
      if (this.acceptedSnapshots.size > 64) this.acceptedSnapshots.delete(this.acceptedSnapshots.values().next().value!);
    }
    ++this.refreshVersion;
    setViewing(state.session_id);
    this.runSeq = new Map((state.runs ?? []).map(run => [run.id, run.seq]));
    const prev = this.snapshot.state;
    if (Array.isArray(state.messages)) {
      const { messages_start, messages_total, history_stats, ...rest } = state;
      const windowed = messages_total !== undefined && messages_total === (messages_start ?? 0) + state.messages.length;
      const start = windowed ? (messages_start ?? 0) : 0;
      const sameSession = prev.session_id === state.session_id;
      const merged = this.mergePage(state.messages, start, sameSession);
      const keepHistory = windowed
        ? (start ? history_stats : undefined)
        : (sameSession && merged.findIndex(m => !m) >= 0 ? (history_stats ?? prev.history_stats) : undefined);
      state = { ...rest, history_stats: keepHistory, messages: merged };
    }
    if (state.session_id && prev.session_id !== state.session_id) this.pendingRead.delete(state.session_id);
    this.update({ state });
    if (this.source && this.isPageFocused()) this.markCurrentRead();
  };
  private setRows = (sessions: Session[]) => {
    const { state } = this.snapshot;
    // Batched, so a snapshot bringing new rows still renders once.
    if (sessions !== state.sessions) this.update({ state: { ...state, sessions } }, true);
  };
  private isPageFocused(): boolean {
    if (typeof document === 'undefined' || document.visibilityState === 'hidden') return false;
    return typeof document.hasFocus === 'function' ? document.hasFocus() : false;
  }
  private markRead(sid: string) {
    if (!sid || !this.source || this.readFlight === sid) return;
    this.pendingRead.delete(sid);
    this.readFlight = sid;
    request<HostState>('/api/sessions', { action: 'read', id: sid }).then(next => {
      if (Array.isArray(next?.sessions)) this.setRows(next.sessions);
    }, () => {}).finally(() => {
      if (this.readFlight === sid) this.readFlight = undefined;
      if (this.isPageFocused()) this.markCurrentRead();
    });
  }
  private markCurrentRead() {
    const state = this.snapshot.state;
    const sid = state.session_id;
    if (!sid || !this.source || this.readFlight === sid) return;
    const unread = this.pendingRead.has(sid) || !!state.sessions?.some(s => s.id === sid && s.unread);
    if (unread) this.markRead(sid);
  }
  // The latest navigation owns the indicator; an older request's cleanup cannot dismiss it.
  private sessionSwitchToken?: symbol;
  beginSessionSwitch = (target: NonNullable<HostSnapshot['switchingSession']>) => {
    const token = this.sessionSwitchToken = Symbol();
    this.update({ switchingSession: { id: target.id, title: target.title } });
    return () => {
      if (this.sessionSwitchToken !== token) return;
      this.sessionSwitchToken = undefined;
      this.update({ switchingSession: undefined });
    };
  };
  notice = (notice = '', action?: NoticeAction) => this.update({ notice, noticeAction: notice ? action : undefined });
  lock() {
    const token = Symbol(); this.locks.add(token); this.update({ changing: true });
    return () => { if (this.locks.delete(token)) this.update({ changing: this.locks.size > 0 }); };
  }
  async action<T>(fn: () => Promise<T>): Promise<T> {
    const unlock = this.lock(); this.notice();
    try { return await fn(); } finally { unlock(); }
  }
  private last(update: (message: Message) => Message, batch = false) {
    const state = this.snapshot.state, messages = state.messages;
    const old = messages.at(-1);
    if (!old || old.role !== 'assistant') return;
    const next = messages.slice();
    next[next.length - 1] = update(old);
    this.update({ state: { ...state, messages: next } }, batch);
  }
  private acceptRun(kind: string, event: RunEvent) {
    if (this.resyncing) { this.pending.push([kind, event]); return; }
    const state = this.snapshot.state;
    const last = this.runSeq.get(event.run_id);
    if (!state.parallel_runs || event.seq <= (last ?? 0)) return;
    const current = event.session_id === state.session_id;
    // Run events carry a delta (stream fragment) or a one-turn patch, not the
    // whole message; fold them into the local copy so unchanged turns keep
    // their identity and memoized rendering.
    const folds = current && !event.messages && (kind === 'run.event' || !!event.message);
    const index = folds ? state.messages.findLastIndex(item => item?.role === 'assistant' && item.run_id === event.run_id) : -1;
    // A missed initial event or fragment cannot be folded: reload the live transcript.
    if (folds && (index < 0 || (kind === 'run.event' && last !== undefined && event.seq !== last + 1))) {
      this.resync(kind, event); return;
    }
    this.runSeq.set(event.run_id, event.seq);
    ++this.refreshVersion;
    const previous = state.runs?.find(run => run.id === event.run_id);
    const sameRunStatus = !!(previous && previous.status === (event.run?.status ?? previous.status));
    if (!current && kind === 'run.event' && sameRunStatus) {
      if (typeof previous.seq !== 'number' || event.seq > previous.seq) previous.seq = event.seq;
      this.emit(kind, event);
      return;
    }
    let runs = state.runs;
    if (kind === 'run.event' && sameRunStatus && !event.run) {
      // Keep state.runs reference stable across high-frequency streaming deltas so memoized
      // sidebar / plugin views subscribed to runs do not re-render on every token.
      if (typeof previous.seq !== 'number' || event.seq > previous.seq) previous.seq = event.seq;
    } else {
      const record = event.run ?? (previous ? { ...previous, seq: event.seq } : undefined);
      runs = record ? [record, ...(state.runs ?? []).filter(run => run.id !== record.id)] : state.runs;
    }
    let next: HostState = runs === state.runs ? { ...state } : { ...state, runs };
    if (current) {
      if (event.messages) {
        const windowed = event.messages_total !== undefined && event.messages_total === (event.messages_start ?? 0) + event.messages.length;
        const start = windowed ? (event.messages_start ?? 0) : 0;
        next.messages = this.mergePage(event.messages, start);
        next.history_stats = windowed
          ? (start ? event.history_stats : undefined)
          : (next.messages.findIndex(m => !m) >= 0 ? (event.history_stats ?? state.history_stats) : undefined);
      }
      else if (folds) {
        const old = state.messages[index], message = event.message ?? fold(old, event);
        if (message !== old) {
          next.messages = state.messages.slice();
          next.messages[index] = message;
        }
      }
      if (kind === 'run.started' || kind === 'run.cancelling') next = { ...next, running: true, run_id: event.run_id };
      if (kind === 'run.finished' && state.run_id === event.run_id) next = { ...next, running: false, run_id: null };
    }
    this.update({ state: next }, kind === 'run.event');
    this.emit(kind, event);
    if (current && kind === 'run.finished' && event.session_id) {
      if (this.isPageFocused()) this.markRead(event.session_id);
      else this.pendingRead.add(event.session_id);
    }
  }
  /** Replace state with the server snapshot, then replay events received meanwhile. */
  private resync(kind: string, event: RunEvent) {
    const version = this.refreshVersion, view = viewing();
    this.resyncing = true; this.pending.push([kind, event]);
    const done = (state?: HostState) => {
      this.resyncing = false;
      const pending = this.pending; this.pending = [];
      const current = version === this.refreshVersion && view === viewing();
      // A switch or a newer snapshot can finish while this request is in flight.
      // Replay against that newer state, never restore the previously viewed chat.
      if (state && current) { this.lastId = ''; this.setState(state); }
      if (!state && current) {
        // Never discard terminal or full-transcript events when a gap resync fails:
        // dropping run.finished leaves the UI permanently stuck in "running".
        let needsRefresh = false;
        for (const [k, e] of pending) {
          if (k === 'run.finished' || e.messages) {
            const prev = this.snapshot.state;
            const canApply = !!e.messages || e.session_id !== prev.session_id
              || prev.messages.some(item => item.role === 'assistant' && item.run_id === e.run_id);
            if (canApply) this.acceptRun(k, e);
            else needsRefresh = true;
          } else {
            needsRefresh = true;
          }
        }
        if (needsRefresh && this.snapshot.connected) this.queueRefresh();
        return;
      }
      for (const [k, e] of pending) this.acceptRun(k, e);
    };
    request<HostState>('/api/state').then(done, error => { done(); this.report(error); });
  }
  connect() {
    if (this.source) return () => {};
    // EventSource only retries on its own while CONNECTING; once it is CLOSED (an error
    // response from the server/tunnel) it never comes back, and a half-open path (tailnet or
    // LAN hiccup, sleeping laptop) can look OPEN forever without delivering data. So reopen
    // with backoff after CLOSED, treat silence > STALE_MS as dead (the server pings every 15s),
    // and retry at once when the network returns or the tab becomes visible again.
    const STALE_MS = 45000;
    let stopped = false, retry: number | undefined, delay = 1000, seen = Date.now();
    const reopen = (wait: number) => {
      if (stopped) return;
      clearTimeout(retry);
      retry = window.setTimeout(() => { retry = undefined; open(); }, wait);
    };
    // EventSource hides the status. Probe auth in parallel with the retry delay, without
    // transferring the transcript or letting a stalled probe hold up a resumed stream.
    let unauthorized = false, probe: AbortController | undefined;
    const fail = () => {
      this.source?.close(); this.update({ connected: false });
      reopen(delay); delay = Math.min(delay * 2, 30000);
      if (probe) return;
      const current = probe = new AbortController();
      fetch('/api/ping', { cache: 'no-store', signal: current.signal }).then(r => {
        if (current.signal.aborted || r.status !== 401) return;
        unauthorized = true; clearTimeout(retry);
        this.source?.close(); this.source = null;
        this.notice(T('登录已失效，请重新打开带 token 的入口链接。', 'Session expired. Reopen the access link with the token.'));
      }, () => {}).finally(() => { if (probe === current) probe = undefined; });
    };
    const onFocus = () => {
      if (stopped || unauthorized || !this.isPageFocused()) return;
      this.markCurrentRead();
    };
    const wake = () => {
      if (stopped || unauthorized || document.visibilityState === 'hidden') return;
      onFocus();
      const es = this.source;
      if (!es || es.readyState === EventSource.CLOSED || Date.now() - seen > STALE_MS) { delay = 1000; es?.close(); reopen(0); }
      else if (this.snapshot.state.running || Date.now() - seen > 15000) { this.refresh().catch(() => {}); }
    };
    const watchdog = window.setInterval(() => {
      if (this.source?.readyState !== EventSource.OPEN) return;
      if (Date.now() - seen > STALE_MS) fail();
      else if (this.snapshot.state.running && Date.now() - seen > 20000) this.refresh().catch(() => {});
    }, 10000);
    onRows(this.setRows, () => this.queueRefresh());
    const open = () => {
      if (stopped || unauthorized) return;
      const query = new URLSearchParams();
      if (this.lastId) query.set('last', this.lastId);
      if (viewing()) query.set('gah_view', viewing());
      query.set('cid', clientId());
      query.set('rows', rowsToken());
      const es = this.source = new EventSource(`/api/events?${query}`);
      seen = Date.now();
      const alive = () => { if (this.source === es) seen = Date.now(); };
      const listen = <D,>(name: string, fn: (data: D) => void) => es.addEventListener(name, event => {
        alive();
        if ((event as MessageEvent).lastEventId) this.lastId = (event as MessageEvent).lastEventId;
        try { const data = JSON.parse((event as MessageEvent<string>).data) as D; expandRows(data); fn(data); }
        catch (e) { console.error(`[gah ${name}]`, e); this.notice(T('同步数据失败，请刷新页面。', 'Unable to sync data. Please reload.')); }
      });
      es.addEventListener('ping', alive);
      es.onopen = () => {
        if (this.source !== es) return;
        probe?.abort(); probe = undefined;
        alive(); this.update({ connected: true });
      };
      es.onerror = () => {
        if (this.source !== es) return;
        // Never let the browser reconnect on its own: it would reuse this URL's stale ?last=.
        // Reopen ourselves so the request carries the id of the last event actually applied.
        fail();
      };
      // A (re)connect starts with either a full snapshot, replacing state missed while offline,
      // or "resume" followed by exactly the events missed since lastId.
      listen<unknown>('resume', () => { delay = 1000; this.update({ connected: true }); });
      listen<HostState>('snapshot', state => {
        delay = 1000;
        if (!this.snapshot.connected) this.update({ connected: true });
        // Snapshots are broadcast as one message, built for whichever page caused them. If it
        // shows another chat than this page does, fetch this page's own state instead.
        if (viewing() && state.session_id && state.session_id !== viewing()) { this.queueRefresh(); return; }
        this.setState(markServerSnapshot(state));
        this.emit('snapshot', state);
      });
      // Selecting a chat returns the full snapshot over HTTP to the caller and broadcasts only
      // lightweight session metadata over SSE so the full transcript is never sent twice.
      listen<{ session_id?: string; sessions?: Session[]; _snapshot_id?: string }>('session.selected', data => {
        delay = 1000;
        if (!this.snapshot.connected) this.update({ connected: true });
        if (data._snapshot_id && this.acceptedSnapshots.has(data._snapshot_id)) return;
        const state = this.snapshot.state;
        if (state.parallel_runs) {
          if (Array.isArray(data.sessions)) this.setRows(data.sessions);
          return;
        }
        if (data.session_id && data.session_id !== state.session_id && this.snapshot.switchingSession?.id !== data.session_id) {
          this.queueRefresh();
        } else if (Array.isArray(data.sessions)) this.setRows(data.sessions);
      });
      for (const kind of ['run.started', 'run.event', 'run.cancelling', 'run.finished']) listen<RunEvent>(kind, event => this.acceptRun(kind, event));
      listen<WebManifest[]>('web.plugins', list => this.setState({ ...this.snapshot.state, web_plugins: list }));
      listen<unknown>('plugin', data => this.emit('plugin', data));
      listen<{ task: string; model?: string; reasoning_effort?: string; created_at?: number }>('start', data => {
        const state = this.snapshot.state;
        this.setState({ ...state, running: true, messages: state.messages.concat(
          { role: 'user', text: data.task, status: 'done', created_at: data.created_at },
          { role: 'assistant', text: '', status: 'running', model: data.model, reasoning_effort: data.reasoning_effort, created_at: data.created_at },
        ) });
        this.emit('start', data);
      });
      listen<{ text: string }>('chunk', data => this.last(m => ({ ...m, text: (m.text ?? '') + data.text }), true));
      listen<{ index: number; turn: Turn }>('turn', data => this.last(m => {
        const turns = [...(m.turns ?? [])]; turns[data.index] = data.turn; return { ...m, turns };
      }));
      listen<{ index: number; turn: number; part: 'reply' | 'summary' | 'thinking'; text: string }>('delta', data => {
        if (!['reply', 'summary', 'thinking'].includes(data.part)) return;
        this.last(m => {
          const turns = [...(m.turns ?? [])];
          const turn = turns[data.index] ?? { turn: data.turn, status: 'running', tools: [] };
          turns[data.index] = { ...turn, [data.part]: (turn[data.part] ?? '') + data.text };
          return { ...m, turns };
        }, true);
      });
      listen<Usage>('usage', usage => this.last(m => ({ ...m, usage }), true));
      listen<{ text: string }>('notice', data => this.notice(data.text));
      listen<{ status: Message['status']; error?: string }>('done', data => {
        this.last(m => ({ ...m, status: data.status, error: data.error }), true);
        this.setState({ ...this.snapshot.state, running: false }); this.emit('done', data);
      });
    };
    open();
    window.addEventListener('online', wake);
    window.addEventListener('focus', onFocus);
    document.addEventListener('visibilitychange', wake);
    return () => {
      stopped = true; probe?.abort(); clearTimeout(retry); clearInterval(watchdog);
      window.removeEventListener('online', wake);
      window.removeEventListener('focus', onFocus);
      document.removeEventListener('visibilitychange', wake);
      this.source?.close(); this.source = null;
      clearTimeout(this.flushTimer); this.flushTimer = undefined;
      clearTimeout(this.refreshTimer); this.refreshTimer = undefined;
      if (this.refreshFlight) this.refreshFlight.again = false;
    };
  }
  /** Foreign-chat broadcasts can arrive in bursts from parallel runs/pages. */
  private queueRefresh() {
    if (this.refreshFlight?.view === viewing()) { this.refreshFlight.again = true; return; }
    if (this.refreshTimer !== undefined) return;
    this.refreshTimer = setTimeout(() => {
      this.refreshTimer = undefined;
      this.refresh().catch(() => {});
    }, 250);
  }
  refresh(): Promise<void> {
    const view = viewing();
    if (this.refreshFlight?.view === view) return this.refreshFlight.promise;
    clearTimeout(this.refreshTimer); this.refreshTimer = undefined;
    const version = this.refreshVersion;
    const flight = { view, again: false, promise: Promise.resolve() };
    this.refreshFlight = flight;
    flight.promise = request<HostState>('/api/state').then(state => {
      if (version === this.refreshVersion && view === viewing()) { this.lastId = ''; this.setState(state); }
    }).finally(() => {
      // A newly selected chat must not wait behind a slow request for the old one.
      if (this.refreshFlight !== flight) return;
      this.refreshFlight = undefined;
      // At most one trailing refresh captures changes broadcast during the request.
      if (flight.again && view === viewing()) this.queueRefresh();
    });
    return flight.promise;
  }
  report(error: unknown) { this.notice(errorText(error)); }
  private loadingPages = new Map<string, Promise<boolean>>();
  /** Load one page of missing outlines (newest gap first) for on-demand navigation scrolling. */
  loadEarlierOutlines(limit = 40): Promise<boolean> {
    const { messages } = this.snapshot.state;
    let end = messages.length;
    while (end > 0 && messages[end - 1]) end--;
    if (!end) return Promise.resolve(false);
    let start = end - 1;
    while (start > 0 && end - start < limit && !messages[start - 1]) start--;
    return this.loadMessages(start, end, true);
  }
  /** Only an explicit navigation or totals request needs the missing previews. */
  async loadOutlines() {
    const version = this.historyVersion;
    let end = this.snapshot.state.messages.length;
    while (end > 0 && version === this.historyVersion) {
      const { messages } = this.snapshot.state;
      while (end && messages[end - 1]) end--;
      if (!end) break;
      let start = end - 1;
      while (start && end - start < 200 && !messages[start - 1]) start--;
      if (!await this.loadMessages(start, end, true)) return;
      end = start;
    }
  }
  /** Share the same in-flight page across views. Never downgrade a hydrated message. */
  loadMessages(start: number, end: number, outlines = false): Promise<boolean> {
    const { session_id: sid = '', messages } = this.snapshot.state;
    if (start < 0 || end <= start || end > messages.length) return Promise.resolve(false);
    // Array.some skips the holes left by a tail-only snapshot.
    let i = start;
    while (i < end && messages[i] && (outlines || !messages[i].partial)) i++;
    if (i === end) return Promise.resolve(true);
    const version = this.historyVersion;
    const key = `${version}:${sid}:${start}:${end}:${outlines}`;
    const pending = this.loadingPages.get(key);
    if (pending) return pending;
    const query = new URLSearchParams({ start: String(start), end: String(end) });
    if (sid) query.set('session_id', sid);
    if (outlines) query.set('outlines', '1');
    const load = request<{ session_id?: string; start: number; messages: Message[] }>(`/api/messages?${query}`).then(page => {
      const state = this.snapshot.state;
      if (version !== this.historyVersion || (state.session_id ?? '') !== sid || (page.session_id ?? '') !== sid || page.start !== start
          || !Array.isArray(page.messages) || page.messages.length !== end - start || end > state.messages.length) return false;
      const next = state.messages.slice();
      for (const [offset, full] of page.messages.entries()) {
        const index = start + offset;
        const old = next[index];
        if (old && (outlines || !old.partial)) continue;
        if (old && !matchesOutline(old, full)) return false;
        next[index] = full;
      }
      this.update({ state: { ...state, messages: next } });
      return true;
    }, error => {
      if (version === this.historyVersion && (this.snapshot.state.session_id ?? '') === sid) this.report(error);
      return false;
    }).finally(() => this.loadingPages.delete(key));
    this.loadingPages.set(key, load);
    return load;
  }
}
export const host = new HostStore();
export const useHost = () => useSyncExternalStore(host.subscribe, host.getSnapshot, host.getSnapshot);
/** The host snapshot without the transcript. */
// Key remapping, not Omit: HostState has an index signature and Omit would drop its named fields.
type WithoutTranscript<T> = { [K in keyof T as K extends 'messages' | 'history_stats' ? never : K]: T[K] };
export type HostMeta = Omit<HostSnapshot, 'state'> & { state: WithoutTranscript<HostState> };
const sameExcept = (a: object, b: object, skip: readonly string[]) => {
  const x = a as Record<string, unknown>, y = b as Record<string, unknown>;
  return [...new Set([...Object.keys(x), ...Object.keys(y)])].every(key => skip.includes(key) || Object.is(x[key], y[key]));
};
const sameMeta = (a: HostMeta, b: HostMeta) => a === b
  || (sameExcept(a, b, ['state']) && (a.state === b.state || sameExcept(a.state, b.state, ['messages', 'history_stats'])));
const readMeta = (snapshot: HostSnapshot): HostMeta => snapshot;
/** Like useHost, but streamed reply text alone does not re-render the caller. */
export const useHostMeta = () => useHostSelector(readMeta, sameMeta);
export function useHostSelector<T>(
  selector: (snapshot: HostSnapshot) => T,
  equals: (a: T, b: T) => boolean = Object.is,
): T {
  const cache = useRef<{ init: boolean; value: T }>({ init: false, value: undefined as T });
  const get = () => {
    const next = selector(host.getSnapshot());
    if (cache.current.init && equals(cache.current.value, next)) return cache.current.value;
    cache.current = { init: true, value: next };
    return next;
  };
  return useSyncExternalStore(host.subscribe, get, get);
}
