import { useCallback, useEffect, useLayoutEffect, useRef, useState, type RefObject } from 'react';
import { T } from './i18n';
import { host } from './store';
import type { Message } from './types';

const PAGE = 12, WINDOW = PAGE * 3, ESTIMATE = 160;
const ROW = '.gah-history-row[data-message-index]';

function scrollBox(root: HTMLElement | null) {
  for (let node = root; node; node = node.parentElement) {
    if (/(auto|scroll)/.test(getComputedStyle(node).overflowY)) return node;
  }
  return null;
}

type Window = { sid: string | undefined; low: number; first: number; end: number };
type Anchor = { index: number; top: number };
export type MessageWindowPosition = {
  win: Window; anchor: Anchor | null; heights: Map<number, number>; stick: boolean;
};

/** Shared message cache, independent measured windows for chat and process history. */
export function useMessageWindow(
  sid: string | undefined, messages: Message[], root: RefObject<HTMLElement | null>, stick: RefObject<boolean>,
  position?: RefObject<MessageWindowPosition | null>,
) {
  const tail = Math.max(0, messages.length - PAGE);
  const saved = position?.current?.win.sid === sid ? position?.current : null;
  const [win, setWin] = useState<Window | undefined>(saved?.win);
  const [loading, setLoading] = useState(false);
  const current = win?.sid === sid ? win : undefined;
  const low = current ? Math.min(current.low, tail) : tail;
  const small = messages.length - low <= WINDOW;
  const first = small ? low : Math.max(low, Math.min(current?.first ?? tail, messages.length - WINDOW));
  const end = small ? messages.length : Math.min(messages.length, first + WINDOW);
  const heights = useRef(saved?.heights ?? new Map<number, number>());
  const pending = useRef<AbortController | null>(null);
  const anchor = useRef<Anchor | null>(saved?.anchor ?? null);
  const previousSid = useRef(sid);
  if (previousSid.current !== sid) {
    previousSid.current = sid;
    heights.current.clear();
    anchor.current = null;
  }
  const size = (index: number) => heights.current.get(index) ?? ESTIMATE;
  let beforeHeight = 0, afterHeight = 0;
  for (let i = low; i < first; i++) beforeHeight += size(i);
  for (let i = end; i < messages.length; i++) afterHeight += size(i);

  const saveAnchor = useCallback(() => {
    const box = scrollBox(root.current);
    if (!box?.clientHeight) return;
    const top = box.getBoundingClientRect().top;
    for (const row of root.current?.querySelectorAll<HTMLElement>(ROW) ?? []) {
      const rect = row.getBoundingClientRect();
      if (rect.height > 0 && rect.bottom > top) {
        anchor.current = { index: Number(row.dataset.messageIndex), top: rect.top - top };
        return;
      }
    }
    anchor.current = null;
  }, [root]);

  const measure = useCallback((changes?: ResizeObserverEntry[]) => {
    const box = scrollBox(root.current);
    if (!box?.clientHeight) return;
    if (changes) {
      for (const { target } of changes) {
        if (target instanceof HTMLElement && target.matches(ROW)) {
          heights.current.set(Number(target.dataset.messageIndex), target.getBoundingClientRect().height);
        }
      }
    } else {
      for (const row of root.current?.querySelectorAll<HTMLElement>(ROW) ?? []) {
        heights.current.set(Number(row.dataset.messageIndex), row.getBoundingClientRect().height);
      }
    }
    if (stick.current) {
      box.scrollTop = box.scrollHeight;
      return;
    }
    if (anchor.current) {
      const row = root.current?.querySelector<HTMLElement>(`${ROW}[data-message-index="${anchor.current.index}"]`);
      if (row) box.scrollTop += row.getBoundingClientRect().top - box.getBoundingClientRect().top - anchor.current.top;
    }
    saveAnchor();
  }, [root, stick, saveAnchor]);

  useLayoutEffect(() => {
    if (!messages.length) { heights.current.clear(); setWin(undefined); }
    else if (!win || win.sid !== sid || win.low !== low || win.first !== first || win.end !== end) {
      setWin({ sid, low, first, end });
    }
  }, [sid, messages.length, low, first, end, win]);

  useLayoutEffect(() => {
    setLoading(false);
    return () => { pending.current?.abort(); pending.current = null; };
  }, [sid]);

  const loadEarlier = useCallback(async () => {
    if (!low || pending.current || host.getSnapshot().switchingSession) return;
    const task = pending.current = new AbortController();
    setLoading(true);
    const start = Math.max(0, low - PAGE);
    const ok = await host.loadMessages(start, low);
    if (task.signal.aborted) return;
    pending.current = null;
    setLoading(false);
    const { state, switchingSession } = host.getSnapshot();
    if (!ok || switchingSession || state.session_id !== sid || state.messages.length < low) return;
    // The reader may have scrolled while the page request was in flight.
    saveAnchor();
    stick.current = false;
    setWin({ sid, low: start, first: start, end: Math.min(state.messages.length, start + WINDOW) });
  }, [low, sid, stick, saveAnchor]);

  const jump = useCallback(async (index: number) => {
    if (host.getSnapshot().switchingSession) return;
    pending.current?.abort();
    const task = pending.current = new AbortController();
    const start = Math.max(0, index - PAGE), stop = Math.min(messages.length, start + WINDOW);
    setLoading(true);
    const ok = await host.loadMessages(start, stop);
    if (task.signal.aborted) return;
    pending.current = null;
    setLoading(false);
    if (!ok || host.getSnapshot().state.session_id !== sid || host.getSnapshot().switchingSession) return;
    stick.current = false;
    anchor.current = { index, top: 16 };
    setWin({ sid, low: Math.min(low, start), first: start, end: stop });
  }, [messages.length, sid, low, stick]);

  // ViewPanel unmounts inactive children. Keep only the reader's position in the parent.
  useLayoutEffect(() => {
    if (!position) return;
    return () => {
      position.current = { win: { sid, low, first, end }, anchor: anchor.current, heights: heights.current, stick: stick.current };
    };
  }, [position, sid, low, first, end, stick]);

  // Restore jumps and window changes before paint. Streamed text needs no layout
  // read unless a row actually resizes; the observer handles that case below.
  useLayoutEffect(() => measure(), [measure, sid, messages.length, first, end, low, win]);

  // Retire the old window's scroll handler before a jump restores scrollTop.
  // Otherwise it can prepend from the previous low and undo the jump.
  useLayoutEffect(() => {
    const box = scrollBox(root.current);
    if (!box) return;
    // Explicit anchors also cover resizing and content that expands above the viewport.
    const oldAnchor = box.style.overflowAnchor;
    box.style.overflowAnchor = 'none';
    let frame = 0, previous = box.scrollTop;
    const update = () => {
      frame = 0;
      if (!box.clientHeight || host.getSnapshot().switchingSession) return;
      const spacer = root.current?.querySelector<HTMLElement>('[data-history-before]');
      if (!spacer) return;
      const origin = spacer.getBoundingClientRect().top - box.getBoundingClientRect().top + box.scrollTop;
      const y = Math.max(0, box.scrollTop - origin);
      let index = low, height = 0;
      while (index < messages.length && height + (heights.current.get(index) ?? ESTIMATE) <= y) {
        height += heights.current.get(index) ?? ESTIMATE;
        index++;
      }
      const start = Math.max(low, Math.min(index - PAGE, messages.length - WINDOW));
      if (start !== first) {
        saveAnchor();
        setWin({ sid, low, first: start, end: Math.min(messages.length, start + WINDOW) });
      }
    };
    const schedule = () => { if (!frame) frame = requestAnimationFrame(update); };
    const onScroll = () => {
      if (!box.clientHeight) return;
      saveAnchor();
      if (box.scrollTop < previous && box.scrollTop <= 96) void loadEarlier();
      previous = box.scrollTop;
      schedule();
    };
    const observer = new ResizeObserver(entries => { measure(entries); schedule(); });
    observer.observe(box);
    for (const row of root.current?.querySelectorAll<HTMLElement>(ROW) ?? []) observer.observe(row);
    box.addEventListener('scroll', onScroll, { passive: true });
    return () => {
      observer.disconnect();
      box.removeEventListener('scroll', onScroll);
      cancelAnimationFrame(frame);
      box.style.overflowAnchor = oldAnchor;
    };
  }, [sid, low, first, end, messages.length, root, measure, saveAnchor, loadEarlier]);

  // Only mounted rows need their full bodies, including recent replies over the inline budget.
  useEffect(() => {
    for (let stop = end; stop > first;) {
      if (messages[stop - 1] && !messages[stop - 1].partial) { stop--; continue; }
      let start = stop - 1;
      while (start > first && stop - start < PAGE && (!messages[start - 1] || messages[start - 1].partial)) start--;
      void host.loadMessages(start, stop);
      stop = start;
    }
  }, [first, end, messages]);

  const count = Math.min(low, PAGE);
  const earlier = low > 0 && <button type="button" className="gah-load-earlier" disabled={loading} onClick={loadEarlier}>
    {loading ? T('正在加载…', 'Loading…') : T(`显示更早的 ${count} 条消息（还有 ${low} 条）`, `Show ${count} earlier messages (${low} hidden)`)}
  </button>;
  const before = <div className="gah-history-spacer" data-history-before="" aria-hidden="true" style={{ height: beforeHeight }} />;
  const after = <div className="gah-history-spacer" aria-hidden="true" style={{ height: afterHeight }} />;
  return { first, end, earlier, before, after, jump };
}
