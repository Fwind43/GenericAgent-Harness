import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type RefObject } from 'react';
import { T } from './i18n';
import { host, useHostSelector } from './store';
import type { Message } from './types';

const PAGE = 12, WINDOW = PAGE * 3, ESTIMATE = 160;
const SCAN_MAX_PAGE = 160;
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
export type MessageHiddenFn = (messages: Message[], index: number) => boolean;

function visibleIndices(messages: Message[], low: number, hidden?: MessageHiddenFn): number[] {
  const out: number[] = [];
  for (let i = low; i < messages.length; i++) {
    const m = messages[i];
    if (hidden && m && !m.partial && hidden(messages, i)) continue;
    out.push(i);
  }
  return out;
}

/** Shared message cache, independent measured windows for chat and process history. */
export function useMessageWindow(
  sid: string | undefined, messages: Message[], root: RefObject<HTMLElement | null>, stick: RefObject<boolean>,
  position?: RefObject<MessageWindowPosition | null>, hidden?: MessageHiddenFn,
) {
  const switching = useHostSelector(s => !!s.switchingSession);
  const tail = Math.max(0, messages.length - PAGE);
  const saved = position?.current?.win.sid === sid ? position?.current : null;
  const [win, setWin] = useState<Window | undefined>(saved?.win);
  const [loading, setLoading] = useState(false);
  const current = win?.sid === sid ? win : undefined;
  let low = current ? Math.min(current.low, tail) : tail;
  // A non-reusable reconnect/refresh snapshot replaces older slots with sparse holes; snap back
  // to the new tail so hidden-tail auto-backfill uses exponential paging instead of a hole waterfall.
  if (low < tail) {
    let hasLoaded = false;
    for (let i = low; i < tail; i++) {
      if (messages[i]) { hasLoaded = true; break; }
    }
    if (!hasLoaded) low = tail;
  }
  // Every streamed token replaces `messages`. Keep the same array while the rows are unchanged,
  // so the scroll and resize observers below are not torn down and rebuilt per token.
  const visibleRef = useRef<number[]>([]);
  const visible = useMemo(() => {
    const next = visibleIndices(messages, low, hidden), prev = visibleRef.current;
    if (next.length === prev.length && next.every((value, i) => value === prev[i])) return prev;
    return visibleRef.current = next;
  }, [messages, low, hidden]);
  const small = visible.length <= WINDOW;
  let vStart = 0;
  if (!small) {
    const targetFirst = current?.first ?? tail;
    let pos = visible.findIndex(idx => idx >= targetFirst);
    if (pos < 0) pos = visible.length - WINDOW;
    vStart = Math.max(0, Math.min(pos, visible.length - WINDOW));
  }
  const vEnd = small ? visible.length : Math.min(visible.length, vStart + WINDOW);
  const indices = useMemo(() => (small ? visible : visible.slice(vStart, vEnd)), [small, visible, vStart, vEnd]);
  const first = indices[0] ?? low;
  const end = indices.length ? indices[indices.length - 1] + 1 : messages.length;
  const heights = useRef(saved?.heights ?? new Map<number, number>());
  const pending = useRef<AbortController | null>(null);
  const anchor = useRef<Anchor | null>(saved?.anchor ?? null);
  const hiddenRef = useRef(hidden);
  hiddenRef.current = hidden;
  const autoFailedLow = useRef<number | null>(null);
  const previousSid = useRef(sid);
  const previousLen = useRef(messages.length);
  if (previousSid.current !== sid) {
    previousSid.current = sid;
    previousLen.current = messages.length;
    heights.current.clear();
    anchor.current = null;
    autoFailedLow.current = null;
  } else if (previousLen.current !== messages.length) {
    previousLen.current = messages.length;
    autoFailedLow.current = null;
  }
  const size = (index: number) => heights.current.get(index) ?? ESTIMATE;
  let beforeHeight = 0, afterHeight = 0;
  for (let k = 0; k < vStart; k++) beforeHeight += size(visible[k]);
  for (let k = vEnd; k < visible.length; k++) afterHeight += size(visible[k]);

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

  const fetchEarlier = useCallback(async (keepStick: boolean) => {
    if (!low || pending.current || host.getSnapshot().switchingSession) return;
    if (!keepStick) autoFailedLow.current = null;
    const task = pending.current = new AbortController();
    setLoading(true);
    let cursor = low;
    let step = keepStick ? WINDOW : PAGE;
    let fetched = false;
    let ok = false;
    const hiddenFn = hiddenRef.current;
    try {
      while (cursor > 0) {
        let start = Math.max(0, cursor - step);
        const startRev = host.historyRevision;
        ok = await host.loadMessages(start, cursor);
        if (task.signal.aborted) return;
        let snap = host.getSnapshot();
        if (snap.switchingSession || snap.state.session_id !== sid) return;
        if (!ok || snap.state.messages.length < cursor) {
          // Only latch auto-backfill failure on a genuine request error, never on a concurrent snapshot reset.
          if (keepStick && !fetched && host.historyRevision === startRev) autoFailedLow.current = low;
          return;
        }
        // If a page boundary splits a Swarm wake user message from its assistant reply,
        // fetch that leading user message too so background-wake hiding stays accurate.
        if (hiddenFn && start > 0 && snap.state.messages[start]?.role === 'assistant' && !snap.state.messages[start - 1]) {
          const prevOk = await host.loadMessages(start - 1, start);
          if (task.signal.aborted) return;
          snap = host.getSnapshot();
          if (prevOk && !snap.switchingSession && snap.state.session_id === sid) start -= 1;
        }
        fetched = true;
        let foundVisible = !hiddenFn;
        if (hiddenFn) {
          for (let i = start; i < cursor; i++) {
            const m = snap.state.messages[i];
            if (m && !m.partial && !hiddenFn(snap.state.messages, i)) {
              foundVisible = true;
              break;
            }
          }
        }
        cursor = start;
        if (foundVisible) break;
        // All messages in this page were hidden (e.g. Swarm/Conductor background wake-ups):
        // widen the step so long background runs do not cause a waterfall of tiny requests.
        step = Math.min(SCAN_MAX_PAGE, step * 2);
      }
    } finally {
      if (pending.current === task) {
        pending.current = null;
        setLoading(false);
      }
    }
    if (!fetched || task.signal.aborted) return;
    const { state, switchingSession } = host.getSnapshot();
    if (switchingSession || state.session_id !== sid || state.messages.length < low) return;
    autoFailedLow.current = null;
    const nextVisible = visibleIndices(state.messages, cursor, hiddenFn);
    let nextFirst = cursor;
    let nextEnd = Math.min(state.messages.length, cursor + WINDOW);
    if (keepStick) {
      if (nextVisible.length > WINDOW) {
        const s = nextVisible.length - WINDOW;
        nextFirst = nextVisible[s];
        nextEnd = nextVisible[nextVisible.length - 1] + 1;
      } else if (nextVisible.length) {
        nextFirst = nextVisible[0];
        nextEnd = nextVisible[nextVisible.length - 1] + 1;
      }
    } else {
      // The reader may have scrolled while the page request was in flight.
      saveAnchor();
      stick.current = false;
      if (nextVisible.length > WINDOW) {
        const oldPos = nextVisible.findIndex(idx => idx >= low);
        const s = oldPos >= 0 ? Math.max(0, oldPos - PAGE) : Math.max(0, nextVisible.length - WINDOW);
        nextFirst = nextVisible[s];
        nextEnd = nextVisible[Math.min(nextVisible.length, s + WINDOW) - 1] + 1;
      } else if (nextVisible.length) {
        nextFirst = nextVisible[0];
        nextEnd = nextVisible[nextVisible.length - 1] + 1;
      }
    }
    setWin({ sid, low: cursor, first: nextFirst, end: nextEnd });
  }, [low, sid, stick, saveAnchor]);

  const loadEarlier = useCallback(() => void fetchEarlier(false), [fetchEarlier]);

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
  useLayoutEffect(() => measure(), [measure, sid, messages.length, first, end, low, win, indices]);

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
      if (!box.clientHeight || host.getSnapshot().switchingSession || visible.length <= WINDOW) return;
      const spacer = root.current?.querySelector<HTMLElement>('[data-history-before]');
      if (!spacer) return;
      const origin = spacer.getBoundingClientRect().top - box.getBoundingClientRect().top + box.scrollTop;
      const y = Math.max(0, box.scrollTop - origin);
      let pos = 0, height = 0;
      while (pos < visible.length && height + (heights.current.get(visible[pos]) ?? ESTIMATE) <= y) {
        height += heights.current.get(visible[pos]) ?? ESTIMATE;
        pos++;
      }
      const nextStart = Math.max(0, Math.min(pos - PAGE, visible.length - WINDOW));
      const nextFirst = visible[nextStart];
      const nextEnd = visible[Math.min(visible.length, nextStart + WINDOW) - 1] + 1;
      if (nextFirst !== first) {
        saveAnchor();
        setWin({ sid, low, first: nextFirst, end: nextEnd });
      }
    };
    const schedule = () => { if (!frame) frame = requestAnimationFrame(update); };
    const onScroll = () => {
      if (!box.clientHeight) return;
      saveAnchor();
      if (box.scrollTop < previous && box.scrollTop <= 96) loadEarlier();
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
  }, [sid, low, first, end, visible, root, measure, saveAnchor, loadEarlier]);

  // Only mounted rows need their full bodies, including recent replies over the inline budget.
  useEffect(() => {
    if (switching) return;
    for (let k = indices.length; k > 0;) {
      const stopIdx = indices[k - 1];
      if (messages[stopIdx] && !messages[stopIdx].partial) { k--; continue; }
      let startIdx = stopIdx;
      k--;
      while (k > 0 && stopIdx + 1 - startIdx < PAGE) {
        const prevIdx = indices[k - 1];
        if (prevIdx !== startIdx - 1 || (messages[prevIdx] && !messages[prevIdx].partial)) break;
        startIdx = prevIdx;
        k--;
      }
      void host.loadMessages(startIdx, stopIdx + 1);
    }
  }, [switching, indices, messages]);

  // If the tail page starts on an assistant message, load its immediate predecessor so
  // background-wake hiding (Swarm/Conductor) can classify that leading reply accurately.
  const needsLeadContext = !!hidden && low > 0 && messages[low]?.role === 'assistant'
    && (!messages[low - 1] || !!messages[low - 1]?.partial);
  useEffect(() => {
    if (!switching && needsLeadContext) {
      void host.loadMessages(low - 1, low);
    }
  }, [switching, needsLeadContext, low]);

  // When the entire loaded tail consists of hidden turns (e.g. Swarm/Conductor background
  // wake-ups), automatically step back until visible conversation appears instead of
  // leaving the chat blank with only a "Show earlier" button.
  const allLoaded = useMemo(() => {
    if (needsLeadContext) return false;
    for (let i = low; i < messages.length; i++) {
      if (!messages[i] || messages[i].partial) return false;
    }
    return true;
  }, [low, messages, needsLeadContext]);
  const wantsAutoBackfill = !switching && !!hidden && low > 0 && visible.length === 0
    && allLoaded && autoFailedLow.current !== low;
  useEffect(() => {
    if (wantsAutoBackfill && !loading) {
      void fetchEarlier(true);
    }
  }, [wantsAutoBackfill, loading, fetchEarlier]);

  const count = Math.min(low, PAGE);
  const busyLoading = loading || (wantsAutoBackfill && visible.length === 0);
  const earlier = low > 0 && <button type="button" className="gah-load-earlier" disabled={busyLoading} onClick={loadEarlier}>
    {busyLoading ? T('正在加载…', 'Loading…') : T(`显示更早的 ${count} 条消息（还有 ${low} 条）`, `Show ${count} earlier messages (${low} hidden)`)}
  </button>;
  const before = <div className="gah-history-spacer" data-history-before="" aria-hidden="true" style={{ height: beforeHeight }} />;
  const after = <div className="gah-history-spacer" aria-hidden="true" style={{ height: afterHeight }} />;
  return { first, end, indices, earlier, before, after, jump };
}
