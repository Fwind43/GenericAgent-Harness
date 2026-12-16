import { host } from '../store';
import { useMessageNotice } from '../message-notices';
import { memo, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type RefObject, type UIEvent, type WheelEvent } from 'react';
import { T } from '../i18n';
import type { Message } from '../types';
import { conductorWakeLabel, isConductorWake, isHiddenMessage } from './ChatMessage';

const OUTLINE_PAGE = 40;

// Right-hand rail of message nodes: one tick per user message. Hovering expands it into a
// list of every question (current one bold with an accent tick); click scrolls the thread.
const plain = (text: string, max: number) => {
  const s = text.replace(/```[\s\S]*?```/g, ' ').replace(/[#>*_`|~\-]+/g, ' ').replace(/\s+/g, ' ').trim();
  return s.length > max ? s.slice(0, max) + '…' : s;
};
const replyOf = (m?: Message) => {
  if (!m || m.role !== 'assistant') return '';
  const turns = (m.turns ?? []).filter(Boolean);
  for (let i = turns.length - 1; i >= 0; i--) if (turns[i].reply) return turns[i].reply as string;
  return m.text || '';
};

// Summaries are cached per message object: the store keeps the identity of unchanged messages,
// so a streamed fragment re-summarises the one live reply instead of the whole session.
const questions = new WeakMap<Message, string>(), answers = new WeakMap<Message, string>();
const questionOf = (m: Message) => {
  let q = questions.get(m);
  if (q === undefined) questions.set(m, q = plain(m.text || (m.attachments?.length ? m.attachments.map(a => a.name).join(', ') : ''), 80));
  return q;
};
const answerOf = (m?: Message) => {
  if (!m) return '';
  let a = answers.get(m);
  if (a === undefined) answers.set(m, a = plain(replyOf(m), 120));
  return a;
};

type NavProps = {
  messages: Message[]; scroll: RefObject<HTMLElement | null>; first: number; jump: (index: number) => void;
};

export const MessageNav = memo(function MessageNav(props: NavProps) {
  const [open, setOpen] = useState(false);
  return <Outline {...props} open={open} setOpen={setOpen} />;
});

// A closed rail only uses user messages. Opening it must always read the latest replies,
// including fragments that arrived while the rail was reusing the previous outline.
type OutlineProps = NavProps & { open: boolean; setOpen: (open: boolean) => void };
function unchanged(a: OutlineProps, b: OutlineProps) {
  if (a.open !== b.open || a.setOpen !== b.setOpen || a.first !== b.first || a.scroll !== b.scroll || a.jump !== b.jump) return false;
  if (a.messages === b.messages) return true;
  if (b.open || a.messages.length !== b.messages.length) return false;
  for (let i = 0; i < a.messages.length; i++) {
    const prev = a.messages[i], next = b.messages[i];
    if (prev !== next && (prev?.role === 'user' || next?.role === 'user')) return false;
  }
  return true;
}

const Outline = memo(function Outline({ messages, scroll, first, jump, open, setOpen }: OutlineProps) {
  const describe = useMessageNotice();
  const hasEarlier = useMemo(() => messages.findIndex(m => !m) >= 0, [messages]);
  const [loading, setLoading] = useState(false);
  const loadingRef = useRef(false);
  const reqToken = useRef(0);
  const anchorHeight = useRef<number | null>(null);
  const lastTop = useRef(0);
  const nodes = useMemo(() => {
    const out: { index: number; question: string; answer: string }[] = [];
    messages.forEach((m, index) => {
      if (m.role !== 'user' || isHiddenMessage(m)) return;
      out.push({
        index,
        question: describe(m)?.label ?? (isConductorWake(m) ? conductorWakeLabel(m) : questionOf(m) || T('(空消息)', '(empty message)')),
        answer: open ? answerOf(messages[index + 1]) : '',
      });
    });
    return out;
  }, [messages, describe, open]);
  const [active, setActive] = useState(-1);
  const panel = useRef<HTMLDivElement | null>(null), closer = useRef<number | undefined>(undefined);
  const show = () => { window.clearTimeout(closer.current); setOpen(true); };
  const hide = (delay = 120) => { window.clearTimeout(closer.current); closer.current = window.setTimeout(() => setOpen(false), delay); };
  useEffect(() => () => window.clearTimeout(closer.current), []);
  const loadMore = useCallback(async () => {
    if (loadingRef.current || !hasEarlier) return;
    loadingRef.current = true;
    setLoading(true);
    const token = ++reqToken.current;
    anchorHeight.current = panel.current ? panel.current.scrollHeight : null;
    let step = OUTLINE_PAGE;
    let anyOk = false;
    try {
      while (reqToken.current === token) {
        const before = host.getSnapshot().state.messages;
        let end = before.length;
        while (end > 0 && before[end - 1]) end--;
        if (!end) break;
        const start = Math.max(0, end - step);
        const ok = await host.loadEarlierOutlines(step);
        if (!ok || reqToken.current !== token) break;
        anyOk = true;
        const after = host.getSnapshot().state.messages;
        let found = false;
        for (let i = start; i < end; i++) {
          const m = after[i];
          if (m && m.role === 'user' && !isHiddenMessage(m)) { found = true; break; }
        }
        if (found) break;
        step = Math.min(200, step * 2);
      }
      if (!anyOk && reqToken.current === token) anchorHeight.current = null;
    } finally {
      if (reqToken.current === token) {
        loadingRef.current = false;
        setLoading(false);
      }
    }
  }, [hasEarlier]);
  // Do not fetch the whole history on open; only fetch one page if the tail has no visible user nodes yet.
  useEffect(() => {
    if (open && hasEarlier && !nodes.length) void loadMore();
  }, [open, hasEarlier, nodes.length, loadMore]);
  // Opening the list keeps the current message in view once; later scroll-up prepends preserve scroll anchor.
  useLayoutEffect(() => {
    anchorHeight.current = null;
    if (!open || !panel.current) return;
    panel.current.querySelector<HTMLElement>('.gah-msg-nav-item.active')?.scrollIntoView({ block: 'nearest' });
    lastTop.current = panel.current.scrollTop;
  }, [open]);
  useLayoutEffect(() => {
    if (!open || anchorHeight.current === null || !panel.current) return;
    const el = panel.current;
    const delta = el.scrollHeight - anchorHeight.current;
    if (delta > 0) {
      el.scrollTop += delta;
      lastTop.current = el.scrollTop;
    }
    anchorHeight.current = null;
  }, [open, nodes.length]);
  const onPanelScroll = useCallback((e: UIEvent<HTMLDivElement>) => {
    const el = e.currentTarget;
    const top = el.scrollTop;
    const goingUp = top < lastTop.current;
    lastTop.current = top;
    if (goingUp && top <= 48 && hasEarlier) void loadMore();
  }, [hasEarlier, loadMore]);
  const onPanelWheel = useCallback((e: WheelEvent<HTMLDivElement>) => {
    const el = e.currentTarget;
    if (e.deltaY < 0 && el.scrollTop <= 2 && hasEarlier) void loadMore();
  }, [hasEarlier, loadMore]);
  const [box, setBox] = useState<{ top: number; height: number } | null>(null);
  const measure = useCallback(() => {
    const node = scroll.current;
    if (!node) return;
    const top = node.offsetTop, height = node.clientHeight;
    setBox(prev => prev && prev.top === top && prev.height === height ? prev : { top, height });
    const line = node.getBoundingClientRect().top + height / 3;
    let index = first - 1;
    for (const row of node.querySelectorAll<HTMLElement>('#thread > .gah-history-row')) {
      if (row.getBoundingClientRect().top > line) break;
      index = Number(row.dataset.messageIndex);
    }
    // A long answer may be visible while its question is outside the mounted window.
    let lo = 0, hi = nodes.length;
    while (lo < hi) {
      const mid = (lo + hi) >>> 1;
      if (nodes[mid].index <= index) lo = mid + 1; else hi = mid;
    }
    setActive(nodes[Math.max(0, lo - 1)]?.index ?? -1);
  }, [scroll, nodes, first]);
  useEffect(() => {
    const node = scroll.current;
    measure();
    if (!node) return;
    const ro = new ResizeObserver(measure);
    ro.observe(node);
    const thread = node.querySelector('#thread');
    if (thread) ro.observe(thread);
    // Measuring reads layout for every node: at most once per frame while scrolling.
    let frame = 0;
    const onScroll = () => { if (!frame) frame = requestAnimationFrame(() => { frame = 0; measure(); }); };
    node.addEventListener('scroll', onScroll, { passive: true });
    return () => { ro.disconnect(); node.removeEventListener('scroll', onScroll); cancelAnimationFrame(frame); };
  }, [measure]);
  if ((nodes.length < 2 && !hasEarlier) || !box) return null;
  const label = (i: number, q: string) => T('跳到第 ', 'Jump to message ') + (i + 1) + T(' 条：', ': ') + q;
  return <nav className={'gah-msg-nav' + (open ? ' open' : '')} aria-label={T('消息导航', 'Message navigation')}
    style={{ top: box.top + box.height / 2 }} onMouseEnter={show} onMouseLeave={() => hide()}
    onFocus={show} onBlur={e => { if (!e.currentTarget.contains(e.relatedTarget as Node | null)) hide(0); }}
    onKeyDown={e => { if (e.key === 'Escape') { setOpen(false); (document.activeElement as HTMLElement | null)?.blur(); } }}>
    <div className="gah-msg-nav-rail" aria-hidden={open || undefined}>
      {hasEarlier && !nodes.length && <button type="button" className="gah-msg-nav-node"
        aria-label={T('加载消息导航', 'Load message navigation')} onClick={show}><span /></button>}
      {nodes.map((n, i) => <button key={n.index} type="button" tabIndex={open ? -1 : 0}
        className={'gah-msg-nav-node' + (n.index === active ? ' active' : '')}
        aria-label={label(i, n.question)} aria-current={n.index === active ? 'true' : undefined}
        onClick={() => jump(n.index)}><span /></button>)}
    </div>
    {open && <div className="gah-msg-nav-panel" ref={panel} onScroll={onPanelScroll} onWheel={onPanelWheel}>
      {hasEarlier && <button type="button" className="gah-msg-nav-more" disabled={loading} onClick={() => void loadMore()}>
        {loading ? T('正在加载…', 'Loading…') : T('↑ 加载更早消息', '↑ Load earlier')}
      </button>}
      {nodes.map((n, i) => <button key={n.index} type="button"
        className={'gah-msg-nav-item' + (n.index === active ? ' active' : '')}
        aria-label={label(i, n.question)} aria-current={n.index === active ? 'true' : undefined}
        title={n.answer ? n.question + '\n\n' + n.answer : n.question}
        onClick={() => jump(n.index)}>
        <span className="t">{n.question}</span><span className="tick" />
      </button>)}
    </div>}
  </nav>;
}, unchanged);
