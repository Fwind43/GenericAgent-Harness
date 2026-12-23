// Run with: node --test tests/store.test.mjs (from frontend/ after npm ci).
import assert from 'node:assert/strict';
import { afterEach, beforeEach, test } from 'node:test';
import { build } from 'esbuild';
import { fileURLToPath } from 'node:url';

// Compile the real store and request layer; only React/i18n are irrelevant here.
const built = await build({
  stdin: {
    contents: "export { HostStore } from './store'; export { request, REQUEST_TIMEOUT_MS, setViewing, viewing } from './api'; export { sessionStats } from './components/SessionStats';",
    resolveDir: fileURLToPath(new URL('../src/', import.meta.url)),
  },
  bundle: true, write: false, platform: 'node', format: 'esm',
  plugins: [{ name: 'ui-stubs', setup(b) {
    b.onResolve({ filter: /^(react|\.\.?\/i18n)$/ }, args => ({ path: args.path, namespace: 'ui-stubs' }));
    b.onLoad({ filter: /.*/, namespace: 'ui-stubs' }, () => ({ contents: 'export const useEffect = () => {}; export const useState = v => [typeof v === "function" ? v() : v, () => {}]; export const useRef = current => ({ current }); export const useSyncExternalStore = () => {}; export const T = (zh, en) => en; export const errorText = e => String(e);' }));
  } }],
});
const { HostStore, request, REQUEST_TIMEOUT_MS, setViewing, viewing, sessionStats } = await import(`data:text/javascript;base64,${Buffer.from(built.outputFiles[0].text).toString('base64')}`);
let requests, timers, nextTimer, sources, originals;
const drain = async () => { for (let i = 0; i < 12; ++i) await Promise.resolve(); };
const state = (id = 'a', extra = {}) => ({ session_id: id, running: false, parallel_runs: true, messages: [], runs: [], ...extra });
const answer = async (i, data) => { requests[i].resolve({ ok: true, json: async () => data }); await drain(); };
function tick(delay) {
  for (const [id, timer] of [...timers]) if (timer.delay === delay) { timers.delete(id); timer.fn(); }
}
function connect() {
  const store = new HostStore(); store.setState(state());
  return { store, off: store.connect(), source: sources.at(-1) };
}
beforeEach(() => {
  requests = []; timers = new Map(); nextTimer = 0; sources = [];
  originals = new Map(['fetch', 'setTimeout', 'clearTimeout', 'setInterval', 'clearInterval', 'window', 'document', 'EventSource'].map(k => [k, Object.getOwnPropertyDescriptor(globalThis, k)]));
  globalThis.setTimeout = (fn, delay) => { const id = ++nextTimer; timers.set(id, { fn, delay }); return id; };
  globalThis.clearTimeout = id => timers.delete(id);
  globalThis.setInterval = () => ++nextTimer;
  globalThis.clearInterval = () => {};
  globalThis.window = { setTimeout, setInterval, addEventListener() {}, removeEventListener() {} };
  globalThis.document = { visibilityState: 'visible', addEventListener() {}, removeEventListener() {} };
  globalThis.fetch = (url, options) => new Promise((resolve, reject) => requests.push({ url, options, resolve, reject }));
  globalThis.EventSource = class {
    static CONNECTING = 0; static OPEN = 1; static CLOSED = 2;
    readyState = 1; listeners = new Map();
    constructor(url) { this.url = url; sources.push(this); }
    addEventListener(name, fn) { this.listeners.set(name, fn); }
    close() { this.readyState = 2; }
    emit(name, data) { this.listeners.get(name)?.({ data: JSON.stringify(data), lastEventId: '' }); }
  };
  setViewing('a');
});
afterEach(() => {
  for (const [key, descriptor] of originals) {
    if (descriptor) Object.defineProperty(globalThis, key, descriptor); else delete globalThis[key];
  }
});

test('tail snapshots leave holes, retain loaded pages on append and never replace bodies with late previews', async () => {
  const store = new HostStore();
  const items = Array.from({ length: 216 }, (_, i) => ({ role: 'user', text: String(i) }));
  const tail = total => state('a', { messages_start: total - 12, messages_total: total, messages: items.slice(total - 12, total) });
  store.setState(tail(215));
  const rows = () => store.getSnapshot().state.messages;
  assert.equal(rows().length, 215);
  assert.equal(202 in rows(), false);
  assert.equal(rows()[203].text, '203');
  assert.equal(requests.length, 0);
  const previews = store.loadOutlines();
  assert.match(requests[0].url, /start=3&end=203.*outlines=1/);
  const page = store.loadMessages(191, 203);
  await answer(1, { session_id: 'a', start: 191, messages: items.slice(191, 203) });
  assert.equal(await page, true);
  store.setState(tail(216));
  const stubs = (a, b) => items.slice(a, b).map(m => ({ ...m, partial: true }));
  await answer(0, { session_id: 'a', start: 3, messages: stubs(3, 203) });
  assert.match(requests[2].url, /start=0&end=3.*outlines=1/);
  await answer(2, { session_id: 'a', start: 0, messages: stubs(0, 3) });
  await previews;
  assert.deepEqual(rows().slice(191), items.slice(191));
  assert.equal(rows()[0].partial, true);
  assert.equal(rows()[190].partial, true);
});

test('history_stats preserves full session totals across unloaded holes without double counting once loaded', () => {
  const store = new HostStore();
  const makeMsg = i => ({
    role: 'assistant',
    text: `m${i}`,
    turns: [{ turn: 1, llm: { seconds: 4, ttft: 1 }, tools: [{ seconds: 1 }], usage: { input: 100, output: 30, cache_read: 50 } }],
  });
  const all = Array.from({ length: 20 }, (_, i) => makeMsg(i));
  const historyStats = {
    end: 8, runs: 8, steps: 8, llm: 32, tools: 8, ttft: 8, ttft_n: 8,
    gen_out: 240, gen_sec: 24, input: 800, output: 240, cached: 400, usage_seen: true,
  };
  store.setState(state('a', { messages_start: 8, messages_total: 20, history_stats: historyStats, messages: all.slice(8) }));
  const snap = store.getSnapshot().state;
  const full = sessionStats(all);
  assert.deepEqual(sessionStats(snap.messages, undefined, snap.history_stats), full);
  // Once all prefix messages are hydrated, history_stats is ignored rather than double counted.
  assert.deepEqual(sessionStats(all, undefined, snap.history_stats), full);
  // Switching to another short session clears history_stats.
  store.setState(state('b', { messages: all.slice(0, 2) }));
  assert.equal(store.getSnapshot().state.history_stats, undefined);
});

test('loadEarlierOutlines fetches one chunk at a time from newest missing gap backwards', async () => {
  const store = new HostStore();
  const items = Array.from({ length: 120 }, (_, i) => ({ role: i % 2 ? 'assistant' : 'user', text: String(i) }));
  store.setState(state('a', { messages_start: 108, messages_total: 120, messages: items.slice(108) }));
  const stubs = (a, b) => items.slice(a, b).map(m => ({ ...m, partial: true }));

  const first = store.loadEarlierOutlines(40);
  assert.equal(requests.length, 1);
  assert.match(requests[0].url, /start=68&end=108.*outlines=1/);
  await answer(0, { session_id: 'a', start: 68, messages: stubs(68, 108) });
  assert.equal(await first, true);
  assert.equal(67 in store.getSnapshot().state.messages, false);
  assert.equal(store.getSnapshot().state.messages[68].text, '68');

  const second = store.loadEarlierOutlines(40);
  assert.equal(requests.length, 2);
  assert.match(requests[1].url, /start=28&end=68.*outlines=1/);
  await answer(1, { session_id: 'a', start: 28, messages: stubs(28, 68) });
  assert.equal(await second, true);

  const third = store.loadEarlierOutlines(40);
  assert.equal(requests.length, 3);
  assert.match(requests[2].url, /start=0&end=28.*outlines=1/);
  await answer(2, { session_id: 'a', start: 0, messages: stubs(0, 28) });
  assert.equal(await third, true);

  assert.equal(await store.loadEarlierOutlines(40), false);
  assert.equal(requests.length, 3);
});

test('history retries failed pages, shares requests and preserves loaded rows on append', async () => {
  const store = new HostStore();
  const stub = { role: 'user', partial: true, text: 'same preview', text_digest: 'v1' };
  const full = { role: 'user', text: 'same preview + detail', text_digest: 'v1' };
  store.setState(state('a', { messages: [stub] }));
  const failed = store.loadMessages(0, 1);
  requests[0].reject(new Error('offline'));
  assert.equal(await failed, false);
  assert.equal(store.getSnapshot().state.messages[0].partial, true);
  const retry = store.loadMessages(0, 1);
  assert.equal(store.loadMessages(0, 1), retry);
  assert.equal(requests.length, 2);
  await answer(1, { session_id: 'a', start: 0, messages: [full] });
  assert.equal(await retry, true);
  store.setState(state('a', { messages: [stub, { role: 'assistant', text: 'new' }] }));
  assert.deepEqual(store.getSnapshot().state.messages[0], full);
  assert.equal(await store.loadMessages(0, 1), true);
  assert.equal(requests.length, 2);
  store.setState(state('a', { messages: [{ ...stub, text_digest: 'v2' }] }));
  assert.equal(store.getSnapshot().state.messages[0].partial, true);
});

test('late history never fills a different chat or a changed branch, even in part', async () => {
  const store = new HostStore();
  const stub = { role: 'user', partial: true, text: 'preview', text_digest: 'v1' };
  const messages = [stub, stub];
  const full = { role: 'user', text: 'preview + old', text_digest: 'v1' };
  const page = { session_id: 'a', start: 0, messages: [full, full] };
  store.setState(state('a', { messages }));
  const old = store.loadMessages(0, 2);
  store.setState(state('b', { messages }));
  await answer(0, page);
  assert.equal(await old, false);
  assert.deepEqual(store.getSnapshot().state.messages, messages);
  store.setState(state('a', { messages }));
  const previousBranch = store.loadMessages(0, 2);
  const changed = [stub, { ...stub, text_digest: 'v2' }];
  store.setState(state('a', { messages: changed }));
  await answer(1, page);
  assert.equal(await previousBranch, false);
  assert.deepEqual(store.getSnapshot().state.messages, changed);
});

test('session-switch feedback is immediate without changing the viewed chat or its draft key', () => {
  const store = new HostStore(); store.setState(state());
  let updates = 0; const off = store.subscribe(() => ++updates);
  const previous = store.getSnapshot().state;
  const finish = store.beginSessionSwitch({ id: 'b', title: 'Chat B' });
  assert.equal(updates, 1);
  assert.deepEqual(store.getSnapshot().switchingSession, { id: 'b', title: 'Chat B' });
  assert.equal(store.getSnapshot().state, previous);
  assert.equal(viewing(), 'a');
  assert.equal(store.getSnapshot().changing, false);
  // Failure/abort just removes feedback; the previous transcript stays available.
  finish(); finish();
  assert.equal(updates, 2);
  assert.equal(store.getSnapshot().switchingSession, undefined);
  assert.equal(store.getSnapshot().state, previous);
  off();
});

test('only the newest switch owns feedback, including across intermediate snapshots', () => {
  const store = new HostStore(); store.setState(state());
  const finishB = store.beginSessionSwitch({ id: 'b', title: 'Chat B' });
  const finishC = store.beginSessionSwitch({ id: 'c', title: 'Chat C' });
  finishB();
  store.setState(state('b'));
  assert.deepEqual(store.getSnapshot().switchingSession, { id: 'c', title: 'Chat C' });
  store.setState(state('c'));
  assert.equal(store.getSnapshot().switchingSession.id, 'c');
  finishC();
  assert.equal(store.getSnapshot().switchingSession, undefined);
  assert.equal(store.getSnapshot().state.session_id, 'c');
  finishB();
  assert.equal(store.getSnapshot().state.session_id, 'c');
});

test('session-switch cleanup leaves unrelated operation locks intact', () => {
  const store = new HostStore(); store.setState(state());
  const unlock = store.lock();
  const finish = store.beginSessionSwitch({ id: 'b', title: 'Chat B' });
  finish();
  assert.equal(store.getSnapshot().changing, true);
  unlock();
  assert.equal(store.getSnapshot().changing, false);
});

test('same-view refreshes share one request and promise', async () => {
  const store = new HostStore(); store.setState(state());
  const first = store.refresh();
  for (let i = 0; i < 20; ++i) assert.equal(store.refresh(), first);
  assert.equal(requests.length, 1);
  assert.equal(requests[0].options.headers['X-GAH-Session'], 'a');
  await answer(0, state('a', { messages: [{ role: 'user', text: 'fresh' }] }));
  await first;
  assert.equal(store.getSnapshot().state.messages[0].text, 'fresh');
});

test('switching chats never waits for or accepts the old response', async () => {
  const store = new HostStore(); store.setState(state());
  const first = store.refresh();
  store.setState(state('b'));
  const second = store.refresh();
  assert.equal(requests.length, 2);
  assert.equal(requests[1].options.headers['X-GAH-Session'], 'b');
  await answer(0, state('a'));
  await first;
  assert.equal(store.getSnapshot().state.session_id, 'b');
  assert.equal(store.refresh(), second);
  await answer(1, state('b')); await second;
});

test('newer same-chat state invalidates an in-flight refresh', async () => {
  const store = new HostStore(); store.setState(state());
  const first = store.refresh();
  store.setState(state('a', { messages: [{ role: 'user', text: 'newer' }] }));
  await answer(0, state()); await first;
  assert.equal(store.getSnapshot().state.messages[0].text, 'newer');
});

test('foreign snapshots coalesce and schedule only one trailing refresh', async () => {
  const { store, source, off } = connect();
  for (let i = 0; i < 20; ++i) source.emit('snapshot', state('foreign'));
  assert.equal(requests.length, 0);
  tick(250); assert.equal(requests.length, 1);
  for (let i = 0; i < 20; ++i) source.emit('snapshot', state('foreign'));
  tick(250); assert.equal(requests.length, 1);
  await answer(0, state());
  assert.equal([...timers.values()].filter(t => t.delay === 250).length, 1);
  tick(250); assert.equal(requests.length, 2);
  await answer(1, state());
  tick(250); assert.equal(requests.length, 2);
  assert.equal(store.getSnapshot().state.session_id, 'a');
  off();
});

test('failed refresh clears its flight so it can be retried', async () => {
  const store = new HostStore(); store.setState(state());
  const first = store.refresh();
  const rejected = assert.rejects(first, /offline/);
  requests[0].reject(new Error('offline')); await rejected;
  const second = store.refresh(); assert.equal(requests.length, 2);
  await answer(1, state()); await second;
});

test('disconnect cancels queued and trailing foreign refreshes', async () => {
  const one = connect(); one.source.emit('snapshot', state('foreign')); one.off();
  tick(250); assert.equal(requests.length, 0);
  const two = connect(); two.source.emit('snapshot', state('foreign')); tick(250);
  two.source.emit('snapshot', state('foreign')); two.off();
  await answer(0, state()); tick(250);
  assert.equal(requests.length, 1);
});

test('gap recovery cannot restore the previously viewed chat', async () => {
  const { store, source, off } = connect();
  source.emit('run.event', { run_id: 'r1', session_id: 'a', seq: 2, name: 'chunk', data: { text: 'old' } });
  assert.equal(requests.length, 1);
  store.setState(state('b'));
  source.emit('run.started', { run_id: 'r2', session_id: 'b', seq: 1, run: { id: 'r2', session_id: 'b', seq: 1, status: 'running' }, messages: [{ role: 'assistant', run_id: 'r2', text: 'new chat' }] });
  await answer(0, state('a'));
  assert.equal(store.getSnapshot().state.session_id, 'b');
  assert.equal(store.getSnapshot().state.messages[0].text, 'new chat');
  assert.equal(requests.length, 1);
  off();
});

test('gap recovery preserves newer same-chat snapshots', async () => {
  const { store, source, off } = connect();
  source.emit('run.event', { run_id: 'r1', session_id: 'a', seq: 2, name: 'chunk', data: { text: 'old' } });
  store.setState(state('a', { runs: [{ id: 'r1', session_id: 'a', status: 'running', seq: 3 }], messages: [{ role: 'assistant', run_id: 'r1', text: 'newer' }] }));
  await answer(0, state());
  assert.equal(store.getSnapshot().state.messages[0].text, 'newer');
  assert.equal(requests.length, 1);
  off();
});

test('failed gap resync still applies pending run.finished instead of leaving running stuck', async () => {
  const { store, source, off } = connect();
  store.setState(state('a', {
    running: true, run_id: 'r1',
    runs: [{ id: 'r1', session_id: 'a', status: 'running', seq: 1 }],
    messages: [
      { role: 'user', text: '今天天气如何', run_id: 'r1' },
      { role: 'assistant', text: '', status: 'running', turns: [], run_id: 'r1' },
    ],
  }));
  // Missing seq 2 triggers resync GET /api/state; run.finished arrives while it is in flight.
  source.emit('run.event', { run_id: 'r1', session_id: 'a', seq: 3, name: 'assistant.delta', data: { turn: 1, part: 'reply', text: 'hi' } });
  source.emit('run.finished', {
    run_id: 'r1', session_id: 'a', seq: 4,
    run: { id: 'r1', session_id: 'a', status: 'done', seq: 4 },
    message: { role: 'assistant', status: 'done', run_id: 'r1', turns: [{ turn: 1, status: 'done', reply: '北京今天晴', tools: [] }] },
  });
  requests[0].reject(new Error('network blip'));
  await drain();
  assert.equal(store.getSnapshot().state.running, false);
  assert.equal(store.getSnapshot().state.run_id, null);
  assert.equal(store.getSnapshot().state.messages[1].status, 'done');
  assert.equal(store.getSnapshot().state.messages[1].turns[0].reply, '北京今天晴');
  off();
});

test('request rejects with timeout error when fetch hangs past timeout', async () => {
  globalThis.fetch = (url, options) => new Promise((resolve, reject) => {
    requests.push({ url, options, resolve, reject });
    options.signal?.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')), { once: true });
  });
  const pending = request('/api/run', { task: '今天天气如何', session_id: 'a' });
  assert.equal(requests.length, 1);
  tick(REQUEST_TIMEOUT_MS);
  await assert.rejects(pending, /timed out/i);
});

test('visibility wake refreshes state immediately while a run is active', async () => {
  const listeners = new Map();
  globalThis.document = {
    visibilityState: 'visible',
    addEventListener(type, fn) { listeners.set(type, fn); },
    removeEventListener(type) { listeners.delete(type); },
  };
  const { store, off } = connect();
  store.setState(state('a', { running: true, run_id: 'r1' }));
  listeners.get('visibilitychange')?.();
  assert.equal(requests.length, 1);
  assert.equal(requests[0].url, '/api/state');
  await answer(0, state('a', { running: false, run_id: null }));
  assert.equal(store.getSnapshot().state.running, false);
  off();
});

test('session.selected updates sessions without switching another parallel tab or refetching', () => {
  const { store, source, off } = connect();
  store.setState(state('a', { parallel_runs: true, sessions: [{ id: 'a', title: 'A' }, { id: 'b', title: 'B', unread: true }] }));
  source.emit('session.selected', {
    session_id: 'b',
    sessions: [{ id: 'a', title: 'A' }, { id: 'b', title: 'B', unread: false }],
    _snapshot_id: 'snap-b',
  });
  tick(250);
  assert.equal(requests.length, 0);
  assert.equal(store.getSnapshot().state.session_id, 'a');
  assert.equal(store.getSnapshot().state.sessions[1].unread, false);
  off();
});

test('session.selected refreshes in non-parallel mode unless already switching to that chat', async () => {
  const { store, source, off } = connect();
  store.setState(state('a', { parallel_runs: false, sessions: [{ id: 'a', title: 'A' }, { id: 'b', title: 'B' }] }));
  // Already switching to b: do not queue a duplicate refresh.
  const finish = store.beginSessionSwitch({ id: 'b', title: 'B' });
  source.emit('session.selected', { session_id: 'b', sessions: [{ id: 'a', title: 'A' }, { id: 'b', title: 'B' }], _snapshot_id: 'snap-1' });
  tick(250);
  assert.equal(requests.length, 0);
  finish();
  // Another client selects c: non-parallel tab queues a refresh.
  source.emit('session.selected', { session_id: 'c', sessions: [{ id: 'a', title: 'A' }, { id: 'c', title: 'C' }], _snapshot_id: 'snap-2' });
  tick(250);
  assert.equal(requests.length, 1);
  assert.equal(requests[0].url, '/api/state');
  await answer(0, state('c', { parallel_runs: false }));
  assert.equal(store.getSnapshot().state.session_id, 'c');
  off();
});

test('marks the open chat read immediately when focused on run.finished and on focus return when blurred', async () => {
  let focused = true;
  const winListeners = new Map();
  globalThis.window = {
    setTimeout, setInterval,
    addEventListener(type, fn) { winListeners.set(type, fn); },
    removeEventListener(type) { winListeners.delete(type); },
  };
  globalThis.document = {
    visibilityState: 'visible',
    hasFocus: () => focused,
    addEventListener() {},
    removeEventListener() {},
  };
  const { store, source, off } = connect();
  store.setState(state('a', {
    running: true, run_id: 'r1',
    runs: [{ id: 'r1', session_id: 'a', status: 'running', seq: 1 }],
    sessions: [{ id: 'a', title: 'A', unread: false }, { id: 'b', title: 'B', unread: false }],
  }));

  // Focused on chat a: finishing r1 immediately marks a read.
  source.emit('run.finished', {
    run_id: 'r1', session_id: 'a', seq: 2,
    run: { id: 'r1', session_id: 'a', status: 'done', seq: 2 },
  });
  assert.equal(requests.length, 1);
  assert.equal(requests[0].url, '/api/sessions');
  assert.deepEqual(JSON.parse(requests[0].options.body), { action: 'read', id: 'a' });
  await answer(0, state('a', { sessions: [{ id: 'a', title: 'A', unread: false }, { id: 'b', title: 'B', unread: false }] }));

  // Foreign chat finishing must not be marked read.
  source.emit('run.finished', {
    run_id: 'r-other', session_id: 'b', seq: 2,
    run: { id: 'r-other', session_id: 'b', status: 'done', seq: 2 },
  });
  assert.equal(requests.length, 1);

  // Unfocused when r2 finishes in chat a: wait until focus returns, then mark read.
  focused = false;
  store.setState(state('a', {
    running: true, run_id: 'r2',
    runs: [{ id: 'r2', session_id: 'a', status: 'running', seq: 1 }],
    sessions: [{ id: 'a', title: 'A', unread: false }, { id: 'b', title: 'B', unread: true }],
  }));
  source.emit('run.finished', {
    run_id: 'r2', session_id: 'a', seq: 2,
    run: { id: 'r2', session_id: 'a', status: 'done', seq: 2 },
  });
  assert.equal(requests.length, 1);

  focused = true;
  winListeners.get('focus')?.();
  assert.equal(requests.length, 2);
  assert.deepEqual(JSON.parse(requests[1].options.body), { action: 'read', id: 'a' });
  await answer(1, state('a', { sessions: [{ id: 'a', title: 'A', unread: false }, { id: 'b', title: 'B', unread: true }] }));
  assert.equal(store.getSnapshot().state.sessions[0].unread, false);
  assert.equal(store.getSnapshot().state.sessions[1].unread, true);
  off();
});

test('the session list follows revisions: patches, late replies, and a patch that does not fit', async () => {
  const { store, source, off } = connect();
  const rows = (...ids) => ids.map(id => ({ id, title: id.toUpperCase() }));
  const list = () => store.getSnapshot().state.sessions;
  const titles = () => list().map(row => row.title).join();
  const patch = (since, rev, total, changed, gone = []) => source.emit('session.selected', {
    session_id: 'a', sessions_patch: { since, rev: `r-${rev}`, total, rows: changed, gone },
  });
  assert.match(source.url, /&rows=1$/);

  source.emit('snapshot', state('a', { sessions: rows('a', 'b', 'c'), sessions_rev: 'r-1' }));
  const [a, b] = list();
  patch(1, 2, 3, [[0, { id: 'c', title: 'C2' }]]);
  assert.equal(titles(), 'C2,A,B');
  assert.ok(list()[1] === a && list()[2] === b, 'unchanged rows stay the same objects');

  // A reply built before the latest event must not bring the removed chat back.
  const refreshed = store.refresh();
  assert.equal(requests[0].options.headers['X-GAH-Rows'], 'r-2');
  patch(2, 3, 2, [], ['b']);
  const latest = list();
  await answer(0, state('a', { sessions: rows('a', 'b', 'c'), sessions_rev: 'r-2' }));
  await refreshed;
  assert.equal(list(), latest);
  assert.equal(titles(), 'C2,A');

  // Revisions 4 to 7 never arrived: keep the list and load the full one.
  patch(7, 8, 2, [[0, { id: 'a', title: 'A8' }]]);
  assert.equal(titles(), 'C2,A');
  tick(250);
  assert.equal(requests[1].options.headers['X-GAH-Rows'], '1');
  await answer(1, state('a', { sessions: rows('a'), sessions_rev: 'r-8' }));
  assert.equal(titles(), 'A');
  off();
});
