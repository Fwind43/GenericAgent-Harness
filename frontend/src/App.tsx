import { memo, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore, type CSSProperties, type FormEvent, type KeyboardEvent as ReactKeyboardEvent, type PointerEvent as ReactPointerEvent } from 'react';
import { SessionLoading } from './components/SessionLoading';
import { useMessageWindow } from './message-pagination';
import { sessionDrafts } from './session-drafts';
import { HttpError, request } from './api';
import { PendingStrip } from './components/Attachments';
import { attachmentDrafts } from './attachment-drafts';
import { errorText, save, saved, T } from './i18n';
import { host, useHost } from './store';
import { plugins } from './plugin-runtime';
import type { RunEvent, WebManifest } from './types';
import { Settings } from './components/Settings';
import { GeneralSettings } from './components/GeneralSettings';
import { UpdateSettings } from './components/UpdateSettings';
import { ElectronRetiredBanner } from './components/ElectronRetiredBanner';
import { LogSettings } from './components/LogSettings';
import { GaRootSettings } from './components/GaRootSettings';
import { ChatMessage, isHiddenMessage, useChatMessageHidden } from './components/ChatMessage';
import { failureRuns } from './failures';
import { MessageNav } from './components/MessageNav';
import { ScrollBottom } from './components/ScrollBottom';
import { ModePicker } from './components/ModePicker';
import { SessionStats } from './components/SessionStats';
import type { SlotName } from './sdk';
import { ViewTabs } from './components/ViewTabs';
import { CHAT_VIEW, showsComposer, useViews, views } from './views';
import { pages, usePages } from './pages';
import { PageNav } from './plugin-kit';
import { Slot as TypedSlot } from './slots';
// Share the server-versioned favicon URL with the sidebar.
const logoUrl = document.querySelector<HTMLLinkElement>('link[rel="icon"]')?.href || '/ui-web-assets/ga-logo.png';

// Desktop shell bridge (preload); absent in a normal browser.
const desktopShell = (window as unknown as { gahDesktop?: {
  setPluginWindows?: (list: Pick<WebManifest, 'name' | 'desktop'>[]) => void;
  confirmMigrationReady?: () => Promise<void>;
} }).gahDesktop;

// React never reconciles the children owned by a plugin.
const Slot = memo(function Slot({ name }: { name: SlotName }) {
  return <div className="gah-slot" data-slot={name} />;
});
// Desktop sidebar: collapsible and resizable, both remembered locally. Narrow screens keep the drawer.
const SIDE_MIN = 200, SIDE_MAX = 480, SIDE_DEFAULT = 260, SIDE_SNAP = 140;
const narrow = () => window.matchMedia('(max-width:760px)').matches;
const clampSide = (value: number) => Math.min(SIDE_MAX, Math.max(SIDE_MIN, Math.round(value)));
const savedSide = () => { const value = Number(saved('gah-side-width')); return value ? clampSide(value) : SIDE_DEFAULT; };
// The backend stores this default chat title untranslated; it is localized only for display.
const NEW_TITLE = '\u65b0\u4f1a\u8bdd';

// Composer "+" menu: attaching files plus plugin items mounted into the `composer-menu` slot.
// The slot stays in the DOM while closed so plugins can mount at startup; any button click inside closes it.
function ComposerMenu({ onAttach }: { onAttach: () => void }) {
  const [open, setOpen] = useState(false);
  const wrap = useRef<HTMLDivElement>(null), button = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    if (!open) return;
    const down = (event: PointerEvent) => { if (!wrap.current?.contains(event.target as Node)) setOpen(false); };
    const key = (event: KeyboardEvent) => { if (event.key === 'Escape') { setOpen(false); button.current?.focus(); } };
    document.addEventListener('pointerdown', down); document.addEventListener('keydown', key);
    return () => { document.removeEventListener('pointerdown', down); document.removeEventListener('keydown', key); };
  }, [open]);
  return <div className="gah-plus" ref={wrap}>
    <button type="button" ref={button} className={`icon-btn gah-attach-btn${open ? ' open' : ''}`} aria-haspopup="menu" aria-expanded={open}
      aria-label={T('\u6dfb\u52a0\u6587\u4ef6\u548c\u66f4\u591a', 'Add files and more')} title={T('\u6dfb\u52a0\u6587\u4ef6\u548c\u66f4\u591a', 'Add files and more')} onClick={() => setOpen(value => !value)}>
      <svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true"><path d="M8 3v10M3 8h10" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" /></svg>
    </button>
    <div className="gah-plus-menu" role="menu" hidden={!open} onClick={event => { if ((event.target as Element).closest('button')) setOpen(false); }}>
      <button type="button" role="menuitem" className="gah-menu-item" title={T('\u4e5f\u53ef\u7c98\u8d34\u6216\u62d6\u5165', 'You can also paste or drop')} onClick={onAttach}>
        <svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true"><path d="M13.5 7.6 8.1 13a3.4 3.4 0 0 1-4.8-4.8l5.6-5.6a2.25 2.25 0 0 1 3.2 3.2L6.5 11.4a1.1 1.1 0 0 1-1.6-1.6l5-5" fill="none" stroke="currentColor" strokeWidth="1.3" strokeLinecap="round" strokeLinejoin="round" /></svg>
        <span>{T('\u6dfb\u52a0\u56fe\u7247\u6216\u6587\u4ef6', 'Add images or files')}</span>
      </button>
      <Slot name="composer-menu" />
    </div>
  </div>;
}

// Whether the composer may take focus by itself: never pop up a touch keyboard, and never pull focus
// away from a dialog, a text selection or another field the user is editing.
function mayFocusComposer(): boolean {
  if (window.matchMedia('(pointer: coarse)').matches) return false;
  if (document.querySelector('dialog[open], [role="dialog"], [aria-modal="true"]')) return false;
  if (window.getSelection()?.isCollapsed === false) return false;
  const active = document.activeElement as HTMLElement | null;
  return !active || !(active.isContentEditable || /^(INPUT|TEXTAREA|SELECT|IFRAME)$/.test(active.tagName));
}

export function App() {
  const { state, connected, changing, notice, noticeAction, switchingSession } = useHost();
  const switching = !!switchingSession;
  const draft = useSyncExternalStore(sessionDrafts.subscribe, () => sessionDrafts.get(state.session_id));
  // Event subscriptions are long-lived: resolve the session at the time of input.
  const setDraft = (value: string) => {
    const snapshot = host.getSnapshot();
    if (!snapshot.switchingSession) sessionDrafts.set(snapshot.state.session_id, value);
  };
  const [sending, setSending] = useState(false);
  const [sendFailed, setSendFailed] = useState<string | null>(null);
  const [stopping, setStopping] = useState(false), [sidebar, setSidebar] = useState(false);
  // Narrow screens fold the header controls (mode + plugin `header` slot) into one "more" menu; the slot stays mounted while closed.
  const [headMenu, setHeadMenu] = useState(false);
  const headMore = useRef<HTMLButtonElement>(null), headSlot = useRef<HTMLSpanElement>(null);
  const [collapsed, setCollapsed] = useState(() => saved('gah-side-collapsed') === '1');
  const [sideWidth, setSideWidth] = useState(savedSide), [resizing, setResizing] = useState(false);
  const input = useRef<HTMLTextAreaElement>(null), scroll = useRef<HTMLElement>(null);
  const stick = useRef(true), submitting = useRef(false);
  const inFlight = useRef<{ sid: string | undefined; task: string; raw: string; keys: string[]; confirmed: boolean } | null>(null);
  const attachmentSnapshot = useSyncExternalStore(attachmentDrafts.subscribe, () => attachmentDrafts.get(state.session_id));
  const files = attachmentSnapshot.items;
  const [dragging, setDragging] = useState(false);
  const picker = useRef<HTMLInputElement>(null);
  useEffect(() => { void attachmentDrafts.load(state.session_id); }, [state.session_id]);
  const uploading = attachmentSnapshot.loading || files.some(p => !p.file && !p.error);
  const ready = files.filter(p => p.file);
  function addFiles(list: FileList | File[] | null | undefined) {
    if (host.getSnapshot().switchingSession) return;
    const picked = Array.from(list ?? []);
    if (picked.length) attachmentDrafts.add(host.getSnapshot().state.session_id, picked);
  }
  function removeFile(key: string) {
    attachmentDrafts.remove(state.session_id, [key]);
  }
  const viewState = useViews(), view = viewState.active, composer = showsComposer(viewState);
  // A plugin page route replaces the whole chat column; slots stay mounted (hidden) for plugins.
  const page = pages.current(usePages());
  const busy = state.running || changing || sending || switching;
  // Every assistant message contributes a run, even when it is only a page stub or in history_stats.
  const hasStats = state.messages.some(m => m?.role === 'assistant') || (state.history_stats?.runs ?? 0) > 0;
  // Render only the newest visible messages; switching to a long session otherwise mounts every turn at once.
  const chatHidden = useChatMessageHidden();
  const { first, indices, earlier, before, after, jump } = useMessageWindow(state.session_id, state.messages, scroll, stick, undefined, chatHidden);
  // Repeated failures in a row collapse into the last one; a run is keyed by where it starts.
  const runs = useMemo(() => failureRuns(state.messages ?? [], isHiddenMessage), [state.messages]);
  const [openRuns, setOpenRuns] = useState<string[]>([]);
  const toggleRun = useCallback((key: string) => setOpenRuns(open => open.includes(key) ? open.filter(k => k !== key) : [...open, key]), []);
  const activeSession = state.sessions?.find((session) => session.id === state.session_id);
  const currentSession = switchingSession ?? activeSession;
  const sessionTitle = !currentSession ? '' : !currentSession.title || currentSession.title === NEW_TITLE ? T(NEW_TITLE, 'New chat') : currentSession.title;
  // Confirm optimistic draft clearing as soon as the matching run.started / start event arrives.
  useEffect(() => {
    const confirmStart = (sid: string | undefined, text: string | undefined) => {
      const target = (text ?? '').trim();
      const flight = inFlight.current;
      if (flight && flight.sid === sid && (!flight.task || target === flight.task)) {
        flight.confirmed = true;
        if (flight.keys.length) attachmentDrafts.remove(sid, flight.keys);
        sessionDrafts.sent(sid, flight.raw);
        return;
      }
      if (target && sessionDrafts.get(sid).trim() === target) {
        sessionDrafts.set(sid, '');
      }
    };
    const offRun = host.on('run.started', raw => {
      const event = raw as RunEvent;
      if (event.run?.source && event.run.source !== 'user') return;
      const user = [...(event.messages ?? [])].reverse().find(m => m?.role === 'user');
      confirmStart(event.session_id, user?.text);
    });
    const offStart = host.on('start', raw => {
      const data = raw as { task?: string };
      confirmStart(host.getSnapshot().state.session_id, data?.task);
    });
    return () => { offRun(); offStart(); };
  }, []);
  useEffect(() => host.connect(), []);
  useEffect(() => {
    if (connected) desktopShell?.confirmMigrationReady?.().catch(error => console.warn('[migration] ready receipt:', error));
  }, [connected]);
  useEffect(() => {
    plugins.sync(state.web_plugins ?? []);
    // Desktop shell: hand over the windows active web plugins declare; it opens/closes them to match.
    desktopShell?.setPluginWindows?.((state.web_plugins ?? []).filter(p => p.desktop?.length).map(p => ({ name: p.name, desktop: p.desktop })));
  }, [state.web_plugins]);
  useEffect(() => () => plugins.dispose(), []);
  // A draft must land somewhere visible: leave a view that hides the composer.
  useEffect(() => host.on('draft', value => { if (!showsComposer(views.getSnapshot())) views.select(CHAT_VIEW); setDraft(String(value)); requestAnimationFrame(() => input.current?.focus()); }), []);
  useEffect(() => { host.emit('composer-draft', draft); }, [draft]);
  // Plugins may replace the empty composer's placeholder; an empty value restores the default.
  const [composerHint, setComposerHint] = useState('');
  useEffect(() => host.on('composer-hint', value => setComposerHint(typeof value === 'string' ? value : '')), []);
  // Paste files anywhere on the page (e.g. an empty new chat before the composer has
  // focus); text pastes and pastes into other editable fields are left alone.
  const addFilesRef = useRef(addFiles); addFilesRef.current = addFiles;
  useEffect(() => {
    const onPaste = (event: ClipboardEvent) => {
      const files = event.clipboardData?.files;
      if (!files?.length || event.defaultPrevented) return;
      const target = event.target as HTMLElement | null;
      if (target && target !== input.current && (target.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(target.tagName))) return;
      event.preventDefault(); addFilesRef.current(files); input.current?.focus();
    };
    document.addEventListener('paste', onPaste);
    return () => document.removeEventListener('paste', onPaste);
  }, []);
  useEffect(() => host.on('reset', () => { stick.current = true; setSidebar(false); }), []);
  useEffect(() => { setHeadMenu(false); setSendFailed(null); }, [state.session_id, switching]);
  useEffect(() => { if (!notice) setSendFailed(null); }, [notice]);
  useEffect(() => {
    if (!headMenu) return;
    const away = (event: PointerEvent) => { const target = event.target as Node; if (!headSlot.current?.contains(target) && !headMore.current?.contains(target)) setHeadMenu(false); };
    const key = (event: KeyboardEvent) => { if (event.key === 'Escape') setHeadMenu(false); };
    document.addEventListener('pointerdown', away); document.addEventListener('keydown', key);
    return () => { document.removeEventListener('pointerdown', away); document.removeEventListener('keydown', key); };
  }, [headMenu]);
  useEffect(() => {
    // Legacy plugins dispatch a non-bubbling input event after setting .value.
    const node = input.current;
    const sync = () => { if (node) setDraft(node.value); };
    node?.addEventListener('input', sync);
    return () => node?.removeEventListener('input', sync);
  }, []);
  useEffect(() => {
    const close = (event: Event) => {
      if (event.target instanceof Element && event.target.closest('[data-gah-close]')) setSidebar(false);
    };
    const key = (event: KeyboardEvent) => { if (event.key === 'Escape') setSidebar(false); };
    document.addEventListener('click', close); document.addEventListener('keydown', key);
    return () => { document.removeEventListener('click', close); document.removeEventListener('keydown', key); };
  }, []);
  useEffect(() => {
    document.body.classList.add('app');
    document.body.classList.toggle('side-open', sidebar);
    return () => document.body.classList.remove('side-open');
  }, [sidebar]);
  useEffect(() => {
    document.body.classList.toggle('side-collapsed', collapsed);
    save('gah-side-collapsed', collapsed ? '1' : '0');
  }, [collapsed]);
  useEffect(() => { document.body.classList.toggle('side-resizing', resizing); }, [resizing]);
  useEffect(() => { if (!resizing) save('gah-side-width', String(sideWidth)); }, [sideWidth, resizing]);
  // Elastic composer: grow with content up to the CSS max-height, then scroll inside.
  const fitInput = useCallback(() => {
    const node = input.current;
    if (!node || !node.isConnected) return;
    const style = getComputedStyle(node);
    const max = parseFloat(style.maxHeight) || Infinity, min = parseFloat(style.minHeight) || 0;
    node.style.height = 'auto';
    const full = node.scrollHeight;
    if (!full) { node.style.removeProperty('height'); return; } // hidden: measure again when visible
    node.style.height = `${Math.max(min, Math.min(full, max))}px`;
    node.style.overflowY = full > max + 1 ? 'auto' : 'hidden';
  }, []);
  useLayoutEffect(fitInput, [draft, fitInput]);
  useEffect(() => {
    const node = input.current;
    if (!node) return;
    // Re-measure when wrapping width or the viewport (vh-based max) changes.
    let width = node.clientWidth, frame = 0;
    const observer = new ResizeObserver(() => {
      if (node.clientWidth === width) return;
      width = node.clientWidth; cancelAnimationFrame(frame); frame = requestAnimationFrame(fitInput);
    });
    const viewport = () => { cancelAnimationFrame(frame); frame = requestAnimationFrame(fitInput); };
    observer.observe(node); window.addEventListener('resize', viewport);
    return () => { observer.disconnect(); window.removeEventListener('resize', viewport); cancelAnimationFrame(frame); };
  }, [fitInput]);
  useLayoutEffect(() => {
    const node = scroll.current;
    if (node && !switching && stick.current) node.scrollTop = node.scrollHeight;
  }, [state.messages, state.session_id, switching]);
  // The footer is inert while a session loads, which drops the composer's focus; give it back afterwards.
  const wasSwitching = useRef(false);
  useEffect(() => {
    const finished = wasSwitching.current && !switching;
    wasSwitching.current = switching;
    if (finished && !page && composer && mayFocusComposer()) input.current?.focus({ preventScroll: true });
  }, [switching, page, composer]);
  function toggleSide(open: boolean) { if (narrow()) setSidebar(open); else setCollapsed(!open); }
  function startResize(event: ReactPointerEvent<HTMLDivElement>) {
    if (event.button !== 0) return;
    event.preventDefault();
    const handle = event.currentTarget, left = handle.parentElement?.getBoundingClientRect().left ?? 0;
    handle.setPointerCapture(event.pointerId); setResizing(true);
    let raw = sideWidth;
    const move = (e: PointerEvent) => { raw = e.clientX - left; setSideWidth(clampSide(raw)); };
    const end = () => {
      handle.removeEventListener('pointermove', move); handle.removeEventListener('pointerup', end); handle.removeEventListener('pointercancel', end);
      setResizing(false);
      if (raw < SIDE_SNAP) setCollapsed(true);
    };
    handle.addEventListener('pointermove', move); handle.addEventListener('pointerup', end); handle.addEventListener('pointercancel', end);
  }
  function resizeKey(event: ReactKeyboardEvent<HTMLDivElement>) {
    const step = event.shiftKey ? 40 : 10;
    if (event.key === 'ArrowLeft') setSideWidth(w => clampSide(w - step));
    else if (event.key === 'ArrowRight') setSideWidth(w => clampSide(w + step));
    else if (event.key === 'Home') setSideWidth(SIDE_MIN);
    else if (event.key === 'End') setSideWidth(SIDE_MAX);
    else return;
    event.preventDefault();
  }
  async function send(event: FormEvent) {
    event.preventDefault();
    const snap = host.getSnapshot();
    const sid = snap.state.session_id;
    const raw = draft, task = raw.trim(), attachments = ready.map(p => p.file!), keys = ready.map(p => p.key);
    // While a task runs, plugins (e.g. run-queue) may claim the message; otherwise it is refused.
    if ((!task && !attachments.length) || snap.switchingSession || uploading || changing || sending || submitting.current) return;
    submitting.current = true; setSending(true); setSendFailed(null); host.notice();
    let flight: { sid: string | undefined; task: string; raw: string; keys: string[]; confirmed: boolean } | null = null;
    let beforeLen = 0;
    try {
      // A message with attachments is only offered to plugins that keep its files (e.g. run-queue).
      if (await plugins.claim(task, attachments)) {
        sessionDrafts.sent(sid, raw);
        attachmentDrafts.remove(sid, keys);
        stick.current = true;
        host.emit('composer-sent', { session_id: sid, text: task, attachments });
        return;
      }
      if (host.getSnapshot().state.running) { host.notice(T('任务运行中，请稍候', 'A task is running; please wait')); return; }
      beforeLen = (host.getSnapshot().state.messages ?? []).length;
      // Optimistically clear the text draft before /api/run returns so SSE start never leaves
      // already-sent text sitting in the composer; only restore once we confirm the server missed it.
      flight = { sid, task, raw, keys, confirmed: false };
      inFlight.current = flight;
      sessionDrafts.sent(sid, raw);
      await request('/api/run', { task, session_id: sid, attachments });
      if (!host.getSnapshot().connected) void host.refresh().catch(() => {});
      attachmentDrafts.remove(sid, keys);
      stick.current = true;
      host.emit('composer-sent', { session_id: sid, text: task, attachments });
    } catch (error) {
      if (flight?.confirmed) {
        attachmentDrafts.remove(sid, keys);
        stick.current = true;
        host.emit('composer-sent', { session_id: sid, text: task, attachments });
        return;
      }
      const restore = () => {
        if (raw && !sessionDrafts.get(sid)) sessionDrafts.set(sid, raw);
      };
      if (!flight || error instanceof HttpError) {
        restore();
        host.report(error);
        setSendFailed(sid ?? '');
        return;
      }
      // Ambiguous network/timeout failure: probe server state before restoring to avoid double sends.
      let confirmedMissing = false;
      let confirmedSent = false;
      if (host.getSnapshot().state.session_id === sid) {
        try {
          await host.refresh();
          if (host.getSnapshot().state.session_id === sid) {
            const added = (host.getSnapshot().state.messages ?? []).slice(beforeLen);
            confirmedSent = added.some(m => m?.role === 'user'
              && (task ? (m.text ?? '').trim() === task : (m.attachments?.length ?? 0) === attachments.length));
            confirmedMissing = !confirmedSent;
          }
        } catch { /* Still unreachable: offer manual restore instead of risking a duplicate send. */ }
      }
      if (confirmedSent) {
        attachmentDrafts.remove(sid, keys);
        stick.current = true;
        host.emit('composer-sent', { session_id: sid, text: task, attachments });
      } else if (confirmedMissing) {
        restore();
        host.report(error);
        setSendFailed(sid ?? '');
      } else {
        host.notice(
          T('无法确认消息是否已发出：', 'Could not confirm whether the message was sent: ') + errorText(error),
          raw ? {
            label: T('恢复草稿', 'Restore draft'),
            onClick: () => { restore(); host.notice(); input.current?.focus(); },
          } : undefined,
        );
      }
    } finally {
      if (flight && inFlight.current === flight) inFlight.current = null;
      submitting.current = false; setSending(false); input.current?.focus();
    }
  }
  async function abort() {
    if (host.getSnapshot().switchingSession) return;
    setStopping(true);
    try { await request('/api/abort', { run_id: state.run_id, session_id: state.session_id }); } catch (error) { host.report(error); }
    finally { setStopping(false); }
  }
  return <>
    <aside className="sidebar" id="sidebar" style={{ '--side-w': `${sideWidth}px` } as CSSProperties}>
      <div className="side-head"><img className="side-logo" src={logoUrl} width={28} height={28} alt="" /><h1>GenericAgent-Harness</h1><button type="button" className="icon-btn side-close" data-gah-close onClick={() => { if (!narrow()) setCollapsed(true); }} title={T('收起侧边栏', 'Collapse sidebar')} aria-label={T('收起侧边栏', 'Close sidebar')}>×</button></div>
      <div className="side-body"><PageNav fallback /><Slot name="sidebar" /></div>
      <div className="side-resize" role="separator" aria-orientation="vertical" aria-controls="sidebar" aria-valuemin={SIDE_MIN} aria-valuemax={SIDE_MAX} aria-valuenow={sideWidth} aria-label={T('拖动调整侧边栏宽度', 'Resize sidebar')} title={T('拖动调整宽度，双击恢复默认', 'Drag to resize, double-click to reset')} tabIndex={0} onPointerDown={startResize} onKeyDown={resizeKey} onDoubleClick={() => setSideWidth(SIDE_DEFAULT)} />
      <div className="side-foot"><Slot name="sidebar-foot" /><Settings><GeneralSettings /><GaRootSettings /><UpdateSettings /><LogSettings /><Slot name="settings" /></Settings><div className="side-conn"><span id="dot" className={'dot' + (connected ? ' live' : '')} /><span id="conn">{connected ? T('已连接', 'Connected') : T('连接中…', 'Connecting…')}</span></div></div>
    </aside>
    <div className="scrim" data-gah-close />
    <div className={'main-col' + (page ? ' gah-on-page' : '')}>
      <ElectronRetiredBanner />
      <header><button type="button" className="icon-btn" id="sideOpen" aria-controls="sidebar" aria-expanded={sidebar} aria-label={T('打开侧边栏', 'Open sidebar')} title={T('展开侧边栏', 'Expand sidebar')} onClick={() => toggleSide(true)}>☰</button>
        {page ? <h2 className="session-title gah-page-title" title={page.label}>{page.label}</h2> : null}
        <span className="gah-chat-head" hidden={!!page}>{sessionTitle ? <h2 className="session-title" title={sessionTitle}>{sessionTitle}</h2> : null}{sessionTitle ? <ModePicker disabled={busy} head /> : null}</span><span className="spacer" />
        {page ? <button type="button" className="icon-btn gah-page-close" title={T('\u8fd4\u56de\u5bf9\u8bdd', 'Back to chat')} aria-label={T('\u8fd4\u56de\u5bf9\u8bdd', 'Back to chat')} onClick={pages.home}>×</button> : null}<button type="button" ref={headMore} className="icon-btn gah-head-more" hidden={!!page} disabled={switching} aria-haspopup="true" aria-expanded={headMenu} aria-label={T('\u66f4\u591a\u64cd\u4f5c', 'More actions')} title={T('\u66f4\u591a\u64cd\u4f5c', 'More actions')} onClick={() => setHeadMenu(value => !value)}>{'\u22ef'}</button><span ref={headSlot} className={headMenu ? 'gah-chat-head gah-head-slot open' : 'gah-chat-head gah-head-slot'} hidden={!!page} inert={switching}>{sessionTitle ? <span className="gah-head-mode"><ModePicker disabled={busy} head /></span> : null}<Slot name="header" /></span>
      </header>
      <div className="gah-chat-only" hidden={!!page} inert={switching}><ViewTabs /></div>
      <nav className="toolbar gah-bar" hidden={!!page} inert={switching} aria-label={T('工具栏', 'Toolbar')}><Slot name="toolbar" /></nav>
      <div id="notice" role="status" hidden={!notice}><span className="notice-text">{notice}</span>{noticeAction ? <button type="button" className="notice-retry" onClick={noticeAction.onClick}>{noticeAction.label}</button> : sendFailed !== null && sendFailed === (state.session_id ?? '') && !sending && (draft.trim() || ready.length > 0) ? <button type="button" className="notice-retry" onClick={() => input.current?.form?.requestSubmit()}>{T('重试发送', 'Retry')}</button> : null}</div>
      {!page && <SessionLoading current={activeSession} target={switchingSession} view={view} title={sessionTitle}
        sessions={state.sessions} />}
      <main id="scroll" ref={scroll} className={switching ? undefined : 'gah-session-ready'} hidden={!!page || view !== CHAT_VIEW || switching} inert={switching} aria-busy={switching} onScroll={() => { const node = scroll.current; if (node && !host.getSnapshot().switchingSession) stick.current = node.scrollHeight - node.scrollTop - node.clientHeight < 100; }}>
        {earlier}
        <div id="thread">
          {before}
          {state.messages.length ? indices.map((index) => {
            const message = state.messages[index];
            if (!message) return null;
            const run = runs.get(index);
            const foldKey = run ? `${state.session_id ?? ''}:${run.first}` : undefined;
            const foldOpen = !!foldKey && openRuns.includes(foldKey);
            return <div className="gah-history-row" data-message-index={index} key={`${state.session_id ?? ''}:${index}`}>
              <ChatMessage message={message} index={index} last={index === state.messages.length - 1}
                foldKey={foldKey} foldCount={run && index === run.last ? run.size - 1 : 0} foldOpen={foldOpen}
                foldHidden={!!run && index !== run.last && !foldOpen} onFold={toggleRun} />
            </div>;
          }) : <EmptyState />}
          {after}
        </div>
      </main>
      {!page && !switching && view === CHAT_VIEW && <MessageNav messages={state.messages} scroll={scroll} first={first} jump={jump} />}
      {!page && !switching && view === CHAT_VIEW && <ScrollBottom scroll={scroll} stick={stick} deps={[state.messages, state.session_id]} />}
      <div className={'gah-view-area' + (switching ? '' : ' gah-session-ready')} hidden={!!page || view === CHAT_VIEW || switching} inert={switching}><Slot name="view" /></div>
      <div className="gah-page-area" hidden={!page}><Slot name="page" /></div>
      <footer hidden={!!page || !composer} inert={switching} className={switching ? 'gah-session-wait' : undefined}>{state.messages.length ? null : <div className="new-chat-bar"><ModePicker disabled={busy} /></div>}<form id="form" className={dragging ? 'dragging' : undefined} onSubmit={send}
        onDragOver={event => { if (event.dataTransfer.types.includes('Files')) { event.preventDefault(); setDragging(true); } }}
        onDragLeave={event => { if (!event.currentTarget.contains(event.relatedTarget as Node)) setDragging(false); }}
        onDrop={event => { if (!event.dataTransfer.files.length) return; event.preventDefault(); setDragging(false); addFiles(event.dataTransfer.files); input.current?.focus(); }}>
        <Slot name="composer-top" />
        <PendingStrip items={files} onRemove={removeFile} />
        <textarea id="input" ref={input} rows={1} autoFocus value={draft} placeholder={composerHint || T('给 GenericAgent 发消息…', 'Message GenericAgent…')} aria-label={T('消息', 'Message')} onChange={event => setDraft(event.target.value)} onPaste={event => { if (event.clipboardData.files.length) { event.preventDefault(); addFiles(event.clipboardData.files); } }} onFocus={() => host.emit('composer-focus', true)} onBlur={() => host.emit('composer-focus', false)} onKeyDown={event => {
          host.emit('composer-key', event);
          if (event.defaultPrevented) return;
          if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing && event.nativeEvent.keyCode !== 229) { event.preventDefault(); event.currentTarget.form?.requestSubmit(); }
        }} />
        <div className="composer-row">
          <input ref={picker} type="file" multiple hidden onChange={event => { addFiles(event.target.files); event.target.value = ''; }} />
          <ComposerMenu onAttach={() => picker.current?.click()} />
          <Slot name="composer" /><span className="spacer" />
          <button type="button" id="stop" className="stop" hidden={!state.running} disabled={stopping} onClick={abort}>{T('停止', 'Stop')}</button>
          <button type="submit" id="send" disabled={switching || changing || sending || uploading || (!draft.trim() && !ready.length)}>{T('发送', 'Send')}</button>
        </div>
      </form>{hasStats ? <SessionStats messages={state.messages} history={state.history_stats} /> : <div className="hint">{T('Enter 发送 · Shift+Enter 换行 · 同一时间只运行一个任务', 'Enter to send · Shift+Enter for a new line · one task at a time')}</div>}</footer>
    </div><Slot name="right" /><Slot name="overlay" />
  </>;
}

// Empty-chat landing: a clear heading plus a few starter prompts. Chips only fill
// the composer (via the shared 'draft' event) and never send on their own.
const STARTERS = (): [string, string][] => [
  [T('整理文件', 'Tidy files'), T('帮我整理当前目录，按类型归档并列出改动', 'Tidy the current directory by type and list what changed')],
  [T('排查问题', 'Debug'), T('帮我排查这个报错，先定位原因再给修复方案：', 'Help me debug this error, find the cause first, then propose a fix: ')],
  [T('查资料', 'Research'), T('帮我搜索并总结关于这个主题的最新资料：', 'Search and summarise the latest information on: ')],
  [T('写脚本', 'Write a script'), T('帮我写一个脚本，实现：', 'Write a script that: ')],
];
// Slot "empty": one plugin may replace the empty-chat landing.
function EmptyState() { return <TypedSlot name="empty" props={{}}><EmptyView /></TypedSlot>; }
function EmptyView() {
  return <div className="empty"><b>{T('今天想让 GenericAgent 做什么？', 'What should GenericAgent do today?')}</b>
    <span>{T('描述目标即可，它会自己规划步骤、调用工具并汇报结果。', 'Describe the goal; it plans the steps, uses tools and reports back.')}</span>
    <div className="gah-starters">{STARTERS().map(([label, prompt]) => <button key={label} type="button" className="gah-starter"
      title={T('填入输入框，不会自动发送', 'Fill the composer without sending')} onClick={() => host.emit('draft', prompt)}>{label}</button>)}</div>
  </div>;
}
