import { useEffect } from 'react';
import { useHostMeta, useHostSelector, T, defineReact, host, type Message, type PluginAPI } from '@gah/sdk';

type Variant = { order?: (number | null)[]; branches: number[]; count: number; current: number };
type Variants = Record<string, Variant>;

const MARK = 'gah-wl';

function button(label: string, title: string, onClick: () => void, disabled = false) {
  const b = document.createElement('button');
  b.type = 'button'; b.className = 'gah-wl-btn'; b.textContent = label; b.title = title; b.disabled = disabled;
  b.addEventListener('click', event => { event.stopPropagation(); onClick(); });
  return b;
}

const pending = new Set<string>();

async function act(api: PluginAPI, path: string, body: Record<string, unknown>) {
  const sid = body.session_id;
  if (typeof sid !== 'string' || pending.has(sid)) return false;
  pending.add(sid);
  repaint();
  try {
    await api.post(path, body);
    return true;
  } catch (error) {
    host.report(error);
    return false;
  } finally {
    pending.delete(sid);
    repaint();
  }
}

// The message being edited in place. It lives outside React so that repaints (state pushes,
// thread re-renders) keep the draft, caret and focus and re-attach the editor to whichever node holds it.
type Editing = { sid: string; index: number; draft: string; sending: boolean; start: number; end: number; focused: boolean; opened: boolean };
let editing: Editing | null = null;
let repaint = () => {};

function closeEditor() { editing = null; repaint(); }

const autoSize = typeof CSS !== 'undefined' && CSS.supports?.('field-sizing', 'content');

// Growing a textarea by resetting its height collapses it for a frame, which makes a long
// thread jump; remember every scrolled ancestor and put it back afterwards.
function fitArea(area: HTMLTextAreaElement) {
  if (autoSize) return;
  const kept: [Element, number][] = [];
  for (let el = area.parentElement; el; el = el.parentElement) if (el.scrollTop) kept.push([el, el.scrollTop]);
  area.style.height = 'auto';
  area.style.height = `${area.scrollHeight + 2}px`;
  for (const [el, top] of kept) el.scrollTop = top;
}

function editor(api: PluginAPI, current: Editing, busy: boolean) {
  const box = document.createElement('div');
  box.className = 'gah-wl-edit';
  const area = document.createElement('textarea');
  area.className = 'gah-wl-edit-input';
  area.value = current.draft;
  area.rows = 3;
  area.spellcheck = false;
  area.setAttribute('aria-label', T('\u7f16\u8f91\u6d88\u606f', 'Edit message'));
  if (autoSize) box.classList.add('gah-wl-auto');
  const foot = document.createElement('div');
  foot.className = 'gah-wl-edit-foot';
  const hint = document.createElement('span');
  hint.className = 'gah-wl-edit-hint';
  const actions = document.createElement('div');
  actions.className = 'gah-wl-edit-actions';
  const cancel = Object.assign(document.createElement('button'), { type: 'button', className: 'gah-wl-edit-cancel', textContent: T('\u53d6\u6d88', 'Cancel') });
  const send = Object.assign(document.createElement('button'), { type: 'button', className: 'gah-wl-edit-send', textContent: T('\u53d1\u9001', 'Send') });
  const sync = (running: boolean) => {
    send.disabled = running || current.sending || !area.value.trim();
    // Only touch text when it changes: every DOM mutation here wakes the thread observer.
    const label = current.sending ? T('\u53d1\u9001\u4e2d\u2026', 'Sending\u2026') : T('\u53d1\u9001', 'Send');
    if (send.textContent !== label) send.textContent = label;
    const tip = current.sending ? T('\u6b63\u5728\u521b\u5efa\u65b0\u4e16\u754c\u7ebf\u2026', 'Starting a new worldline\u2026')
      : running ? T('\u5f53\u524d\u56de\u590d\u7ed3\u675f\u540e\u624d\u80fd\u53d1\u9001', 'You can send once the current reply finishes')
      : T('Enter \u53d1\u9001 \u00b7 Shift+Enter \u6362\u884c \u00b7 Esc \u53d6\u6d88', 'Enter to send \u00b7 Shift+Enter for a new line \u00b7 Esc to cancel');
    if (hint.textContent !== tip) hint.textContent = tip;
    box.classList.toggle('gah-wl-busy', running && !current.sending);
  };
  const remember = () => { current.draft = area.value; current.start = area.selectionStart; current.end = area.selectionEnd; };
  const submit = async () => {
    if (send.disabled) return;
    current.sending = true; area.readOnly = true; sync(busy);
    const ok = await act(api, 'fork', { session_id: current.sid, index: current.index, text: area.value });
    current.sending = false; area.readOnly = false;
    if (ok && editing === current) closeEditor(); else { sync(busy); area.focus(); }
  };
  area.addEventListener('input', () => { remember(); fitArea(area); sync(busy); });
  area.addEventListener('select', remember);
  area.addEventListener('keyup', remember);
  area.addEventListener('mouseup', remember);
  area.addEventListener('focus', () => { current.focused = true; });
  area.addEventListener('blur', () => { remember(); current.focused = false; });
  area.addEventListener('keydown', event => {
    if (event.isComposing || event.keyCode === 229) return;
    if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); closeEditor(); }
    else if (event.key === 'Enter' && !event.shiftKey && !event.altKey) { event.preventDefault(); void submit(); }
  });
  // Keep clicks inside the editor away from message-level handlers (fold, select, copy...).
  box.addEventListener('click', event => event.stopPropagation());
  cancel.addEventListener('click', () => closeEditor());
  send.addEventListener('click', () => void submit());
  actions.append(cancel, send);
  foot.append(hint, actions);
  box.append(area, foot);
  (box as HTMLElement & { gahSync?: (running: boolean) => void }).gahSync = running => { busy = running; sync(running); };
  sync(busy);
  requestAnimationFrame(() => {
    fitArea(area);
    // Only take focus when the editor was just opened or already had it before a re-render.
    if (current.opened && !current.focused) return;
    const first = !current.opened;
    current.opened = true;
    area.focus({ preventScroll: true });
    area.setSelectionRange(current.start, current.end);
    if (first) {
      area.scrollTop = area.scrollHeight;
      box.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
    }
  });
  return box;
}

function bar(api: PluginAPI, sid: string, index: number, text: string, info: Variant | undefined, busy: boolean) {
  const box = document.createElement('div');
  box.className = 'gah-wl-bar';
  box.append(button('\u270e', T('\u7f16\u8f91\u5e76\u91cd\u53d1', 'Edit and resend'), () => {
    editing = { sid, index, draft: text, sending: false, start: text.length, end: text.length, focused: false, opened: false };
    repaint();
  }, busy));
  box.append(button('\u21bb', T('\u91cd\u65b0\u751f\u6210', 'Regenerate'), () => act(api, 'fork', { session_id: sid, index }), busy));
  if (info && info.count > 1) {
    const order = info.order ?? [...info.branches, null];
    const prev = order[info.current - 2], next = order[info.current];
    const go = (id: number | null | undefined) => () => { if (typeof id === 'number') void act(api, 'switch', { session_id: sid, branch_id: id }); };
    const nav = document.createElement('span');
    nav.className = 'gah-wl-nav';
    nav.append(
      button('\u2039', T('\u4e0a\u4e00\u6761\u4e16\u754c\u7ebf', 'Previous worldline'), go(prev), busy || typeof prev !== 'number'),
      Object.assign(document.createElement('span'), { className: 'gah-wl-count', textContent: `${info.current}/${info.count}` }),
      button('\u203a', T('\u4e0b\u4e00\u6761\u4e16\u754c\u7ebf', 'Next worldline'), go(next), busy || typeof next !== 'number'),
    );
    box.append(nav);
  }
  return box;
}

const BRANCH_SVG = '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="6" cy="5" r="2"/><circle cx="6" cy="19" r="2"/><circle cx="18" cy="7" r="2"/><path d="M6 7v10M18 9c0 5-12 3-12 8"/></svg>';

function branchButton(api: PluginAPI, sid: string, index: number, busy: boolean) {
  const label = T('\u5728\u65b0\u5bf9\u8bdd\u4e2d\u5206\u652f', 'Branch in new chat');
  const b = button('', label, () => act(api, 'branch', { session_id: sid, index }), busy);
  b.className = 'output-copy gah-wl-branch';
  b.setAttribute('aria-label', label);
  b.innerHTML = BRANCH_SVG;
  return b;
}

function textOf(message: unknown) {
  const m = message as { content?: unknown; text?: unknown } | undefined;
  const content = typeof m?.text === 'string' ? m.text : m?.content;
  return typeof content === 'string' ? content : '';
}

/** Same roles and user texts: streamed assistant text does not change where bars and branches go. */
const sameRows = (a: readonly Message[], b: readonly Message[]) => a === b || (a.length === b.length && a.every((m, i) =>
  m === b[i] || (m?.role === b[i]?.role && (m?.role !== 'user' || textOf(m) === textOf(b[i])))));

function Worldline({ api }: { api: PluginAPI }) {
  const { state } = useHostMeta();
  const messages = useHostSelector(s => s.state.messages, sameRows);
  const variants = ((state as unknown as { worldline?: Variants }).worldline || {});
  const conducting = !!state.session_id
    && !!(state as unknown as { conductor?: { enabled?: string[] } }).conductor?.enabled?.includes(state.session_id);
  const wlKey = [
    state.session_id || '',
    conducting ? 'c' : '',
    state.running ? '1' : '0',
    messages.length,
    messages.map((m, i) => m?.role === 'user' ? `${i}:u:${textOf(m)}` : `${i}:${m?.role || ''}`).join('\u0001'),
    JSON.stringify(variants),
  ].join('\u0002');
  useEffect(() => {
    const thread = document.getElementById('thread');
    const sid = state.session_id;
    if (!thread || !sid) return;
    const paint = () => {
      observer.disconnect();
      // The host only renders the latest window of messages, so DOM position != message index.
      const busy = state.running || pending.has(sid);
      const nodes = thread.querySelectorAll<HTMLElement>(':scope > .msg, :scope > .gah-history-row > .msg');
      const offset = Math.max(0, messages.length - nodes.length); // Older hosts without row indices.
      let lastUser = -1, previous = -1;
      nodes.forEach((node, position) => {
        const index = Number(node.parentElement?.dataset.messageIndex ?? offset + position);
        // The turn can start before the window or in a hidden wake-up between rows.
        for (let i = index - 1; i > previous; i--) {
          if (messages[i]?.role === 'user') { lastUser = i; break; }
        }
        previous = index;
        node.querySelector(':scope > .gah-wl-bar')?.remove();
        node.querySelector('.gah-wl-branch')?.remove();
        const message = messages[index];
        const mine = !!editing && editing.sid === sid && editing.index === index && message?.role === 'user';
        const open = node.querySelector(':scope > .gah-wl-edit') as (HTMLElement & { gahSync?: (running: boolean) => void }) | null;
        if (conducting) {
          // Conductor tasks live outside the chat and cannot be rewound with it: no bar, no branch.
          open?.remove();
          node.classList.remove('gah-wl-editing', MARK);
          return;
        }
        if (!mine && open) open.remove();
        node.classList.toggle('gah-wl-editing', mine);
        if (mine && editing) {
          if (open) open.gahSync?.(busy);
          else node.append(editor(api, editing, busy));
        }
        if (message?.role === 'assistant' && lastUser >= 0 && !state.running) {
          const actions = node.querySelector('.message-actions');
          if (actions) actions.append(branchButton(api, sid, lastUser, busy));
          return;
        }
        if (message?.role !== 'user') return;
        // A conductor wake-up is a user message drawn as a notice: it starts a turn but gets no bar.
        lastUser = index;
        if (!node.classList.contains('user')) return;
        node.classList.add(MARK);
        node.append(bar(api, sid, index, textOf(message), variants[String(index)], busy));
      });
      observer.observe(thread, { childList: true, subtree: !state.running });
    };
    const observer = new MutationObserver(paint);
    repaint = paint;
    paint();
    return () => { observer.disconnect(); if (repaint === paint) repaint = () => {}; };
  }, [api, wlKey]);
  return null;
}

defineReact('worldline', Worldline);
