import { useCallback, useEffect, useLayoutEffect, useRef, useState, type RefObject } from 'react';
import { T } from './i18n';
import { host } from './store';
import type { Message } from './types';

const PAGE = 12;

function scrollBox(root: HTMLElement | null) {
  for (let node = root; node; node = node.parentElement) {
    if (/(auto|scroll)/.test(getComputedStyle(node).overflowY)) return node;
  }
  return null;
}

/** Chat and process history share the page cache, but scroll independently. */
export function useMessageWindow(
  sid: string | undefined, messages: Message[], root: RefObject<HTMLElement | null>, stick: RefObject<boolean>,
) {
  // Pin the first absolute index so incoming messages don't evict rows being read.
  const tail = Math.max(0, messages.length - PAGE);
  const [win, setWin] = useState<{ sid: typeof sid; first: number }>();
  const [loading, setLoading] = useState(false);
  const first = win && win.sid === sid ? Math.min(win.first, tail) : tail;
  const pending = useRef<AbortController | null>(null);
  const anchor = useRef<{ height: number; top: number } | null>(null);

  useLayoutEffect(() => {
    if (!messages.length) setWin(undefined);
    else if (!win || win.sid !== sid || win.first !== first) setWin({ sid, first });
  }, [sid, messages.length, first, win]);

  useLayoutEffect(() => {
    setLoading(false);
    return () => {
      pending.current?.abort();
      pending.current = null;
      anchor.current = null;
    };
  }, [sid]);

  const loadEarlier = useCallback(async () => {
    if (!first || pending.current || host.getSnapshot().switchingSession) return;
    const task = pending.current = new AbortController();
    setLoading(true);
    const start = Math.max(0, first - PAGE);
    const ok = await host.loadMessages(start, first);
    if (task.signal.aborted) return;
    pending.current = null;
    setLoading(false);
    const { state, switchingSession } = host.getSnapshot();
    if (!ok || switchingSession || state.session_id !== sid || state.messages.length < first) return;
    // Measure after the request: the reader may have moved while the page was in flight.
    const box = scrollBox(root.current);
    if (box?.clientHeight) {
      stick.current = false;
      anchor.current = { height: box.scrollHeight, top: box.scrollTop };
    }
    setWin({ sid, first: start });
  }, [first, root, sid, stick]);

  useLayoutEffect(() => {
    const saved = anchor.current;
    if (!saved) return;
    anchor.current = null;
    const box = scrollBox(root.current);
    if (box) box.scrollTop = saved.top + box.scrollHeight - saved.height;
  }, [win, root]);

  useEffect(() => {
    const box = scrollBox(root.current);
    if (!box || !first) return;
    let previous = box.scrollTop;
    const onScroll = () => {
      const top = box.scrollTop;
      if (box.clientHeight && top < previous && top <= 96) void loadEarlier();
      previous = top;
    };
    box.addEventListener('scroll', onScroll, { passive: true });
    return () => box.removeEventListener('scroll', onScroll);
  }, [first, loadEarlier, root]);

  // A large recent reply can also exceed the server's inline byte budget.
  useEffect(() => {
    for (let end = messages.length; end > first;) {
      if (!messages[end - 1]?.partial) { end--; continue; }
      let start = end - 1;
      while (start > first && end - start < PAGE && messages[start - 1]?.partial) start--;
      void host.loadMessages(start, end);
      end = start;
    }
  }, [first, messages]);

  const count = Math.min(first, PAGE);
  const earlier = first > 0 && <button type="button" className="gah-load-earlier" disabled={loading} onClick={loadEarlier}>
    {loading ? T('正在加载…', 'Loading…') : T(`显示更早的 ${count} 条消息（还有 ${first} 条）`, `Show ${count} earlier messages (${first} hidden)`)}
  </button>;
  return { first, earlier };
}
