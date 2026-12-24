import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { createRoot } from 'react-dom/client';
import type { PluginAPI, SlotName } from './sdk';
import { host, useHostMeta } from './store';
import { T, errorText } from './i18n';
import { settings, useSettings } from './settings';
import { views, useViews } from './views';
import { pages, usePages } from './pages';
import qrcode from 'qrcode-generator';

export const matches = (query: string, ...values: (string | undefined)[]) => query.trim().toLowerCase().split(/\s+/).filter(Boolean).every(word => values.join(' ').toLowerCase().includes(word));
export function PluginSlot({ api, name, children }: { api: PluginAPI; name: SlotName; children: ReactNode }) {
  const [container] = useState(() => Object.assign(document.createElement('div'), { className: 'gah-slot-wrap' }));
  useLayoutEffect(() => { api.slot(name, container); return () => container.remove(); }, [api, name, container]);
  return createPortal(children, container);
}
export function SettingsPanel({ api, label, icon, order = 0, className = '', onOpen, onBeforeLeave, children }: {
  api: PluginAPI; label: string; icon: string; order?: number; className?: string; onOpen?: () => unknown;
  onBeforeLeave?: () => boolean | Promise<boolean>; children: ReactNode;
}) {
  const id = api.name;
  const { open, active } = useSettings();
  const visible = open && active === id;
  const load = useRef(onOpen), leave = useRef(onBeforeLeave);
  useLayoutEffect(() => { load.current = onOpen; leave.current = onBeforeLeave; }, [onOpen, onBeforeLeave]);
  useLayoutEffect(() => settings.register({ id, label, icon, order }), [id, label, icon, order]);
  useLayoutEffect(() => settings.guard(id, () => leave.current?.() ?? true), [id]);
  useEffect(() => { if (visible) void load.current?.(); }, [visible]);
  return <PluginSlot api={api} name="settings"><section id={'gah-settings-panel-' + id} role="tabpanel"
    aria-labelledby={'gah-settings-tab-' + id} className={'gah-settings-panel ' + className} hidden={!visible}>
    {visible && children}
  </section></PluginSlot>;
}
// A session view tab next to the built-in chat view; children render only while the view is active.
// composer={false} hides the host composer while this view is active (default: shown).
export function ViewPanel({ api, label, order = 0, composer = true, className = '', children }: {
  api: PluginAPI; label: string; order?: number; composer?: boolean; className?: string; children: ReactNode;
}) {
  const id = api.name;
  const { active } = useViews();
  useLayoutEffect(() => views.register({ id, label, order, composer }), [id, label, order, composer]);
  const visible = active === id;
  return <PluginSlot api={api} name="view"><section id={'gah-view-' + id} role="tabpanel" aria-labelledby={'gah-view-tab-' + id}
    className={'gah-view ' + className} hidden={!visible}>{visible && children}</section></PluginSlot>;
}
// A full main-area page listed under "New chat"; children render only while the page route is active.
export function PagePanel({ api, label, icon, order = 0, hidden = false, className = '', children }: {
  api: PluginAPI; label: string; icon: string; order?: number; hidden?: boolean; className?: string; children: ReactNode;
}) {
  const id = api.name;
  const snapshot = usePages();
  useLayoutEffect(() => pages.register({ id, label, icon, order, hidden }), [id, label, icon, order, hidden]);
  const visible = pages.current(snapshot)?.id === id;
  return <PluginSlot api={api} name="page"><section id={'gah-page-' + id} aria-label={label}
    className={'gah-page ' + className} hidden={!visible}>{visible && children}</section></PluginSlot>;
}
// Sidebar entries for registered pages. The sessions plugin places it under "New chat";
// the host renders a fallback copy only while no plugin has placed one.
export function PageNav({ fallback = false, onOpen }: { fallback?: boolean; onOpen?: () => void }) {
  const snapshot = usePages();
  useLayoutEffect(() => fallback ? undefined : pages.claimNav(), [fallback]);
  const listed = snapshot.pages.filter(page => !page.hidden);
  if ((fallback && snapshot.navs > 0) || !listed.length) return null;
  const current = pages.current(snapshot)?.id;
  return <nav className="gah-page-nav" aria-label={T('\u63d2\u4ef6\u9875\u9762', 'Plugin pages')}>{listed.map(page =>
    <button key={page.id} type="button" className={'side-item gah-page-link' + (current === page.id ? ' active' : '')}
      aria-current={current === page.id ? 'page' : undefined} data-page={page.id} data-gah-close=""
      onClick={() => { pages.open(page.id); onOpen?.(); }}><Icon name={page.icon} /><span>{page.label}</span></button>)}</nav>;
}
// Shared helpers so plugin bundles do not each ship their own copy.
export function QrCode({ value, className = 'gah-qr', label }: { value: string; className?: string; label?: string }) {
  const code = qrcode(0, 'M');
  code.addData(value); code.make();
  const n = code.getModuleCount(), cells: string[] = [];
  for (let y = 0; y < n; y++) for (let x = 0; x < n; x++) if (code.isDark(y, x)) cells.push(`M${x + 2} ${y + 2}h1v1h-1z`);
  return <svg className={className} viewBox={`0 0 ${n + 4} ${n + 4}`} role="img" aria-label={label ?? T('\u4e8c\u7ef4\u7801', 'QR code')} shapeRendering="crispEdges">
    <rect width={n + 4} height={n + 4} fill="#fff" /><path d={cells.join('')} fill="#000" />
  </svg>;
}
export async function copyText(text: string) {
  try { await navigator.clipboard.writeText(text); return true; } catch { /* insecure context */ }
  const area = document.createElement('textarea');
  area.value = text; area.style.position = 'fixed'; area.style.opacity = '0';
  document.body.appendChild(area); area.select();
  const ok = document.execCommand('copy'); area.remove();
  return ok;
}
export function Icon({ name }: { name: string }) { return <span className="gah-ico" data-i={name} aria-hidden="true" />; }
export function Modal({ className, label, busy = false, onClose, children }: {
  className: string; label: string; busy?: boolean; onClose: () => void; children: ReactNode;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  useLayoutEffect(() => { const node = ref.current; node?.showModal(); return () => { node?.close(); }; }, []);
  return createPortal(<dialog ref={ref} className={'gah-dialog ' + className} aria-label={label} onCancel={event => {
    event.preventDefault(); if (!busy) onClose();
  }}>{children}</dialog>, document.body);
}
// A local ref closes the same-tick double-submit window; the host lock coordinates plugins.
export function useOperation(api: PluginAPI, allowRunning = false) {
  const { state, changing } = useHostMeta();
  const pending = useRef(false), alive = useRef(true);
  const [working, setWorking] = useState(false);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  async function run(work: () => Promise<void>, failed: (message: string) => void = api.notice, allowWhenRunning = allowRunning) {
    const snapshot = host.getSnapshot();
    if (pending.current || api.signal.aborted || (!allowWhenRunning && snapshot.state.running) || snapshot.changing) return false;
    pending.current = true; setWorking(true); api.lock(true); api.notice('');
    try { await work(); return !api.signal.aborted; }
    catch (error) { if (!api.signal.aborted) failed(errorText(error)); return false; }
    finally { pending.current = false; api.lock(false); if (alive.current) setWorking(false); }
  }
  return { busy: (!allowRunning && state.running) || changing || working, working, run };
}

// Promise-based replacements for window.alert/confirm/prompt, sharing the .gah-dialog look.
// multiline (prompt only): a growing textarea; Enter submits, Shift+Enter adds a line, Esc cancels.
export type AskOptions = { title: string; message?: string; confirm?: string; cancel?: string; danger?: boolean; placeholder?: string; multiline?: boolean };
type AskMode = 'alert' | 'confirm' | 'prompt';
function AskDialog({ mode, options, initial, done }: { mode: AskMode; options: AskOptions; initial: string; done: (value: string | null) => void }) {
  const ref = useRef<HTMLDialogElement>(null);
  const [value, setValue] = useState(initial);
  useLayoutEffect(() => { ref.current?.showModal(); }, []);
  const finish = (result: string | null) => { ref.current?.close(); done(result); };
  const ok = options.confirm ?? T('\u786e\u5b9a', 'OK');
  const multiline = mode === 'prompt' && !!options.multiline;
  return <dialog ref={ref} className={multiline ? 'gah-dialog gah-ask gah-ask-wide' : 'gah-dialog gah-ask'} aria-label={options.title} onCancel={event => { event.preventDefault(); finish(mode === 'alert' ? '' : null); }}>
    <form onSubmit={event => { event.preventDefault(); if (mode === 'prompt' && !value.trim()) return; finish(mode === 'prompt' ? value : ''); }}>
      <div className="dialog-head"><h2>{options.title}</h2></div>
      <div className="dialog-content">
        {options.message && <p className="gah-ask-msg">{options.message}</p>}
        {multiline && <textarea className="gah-ask-input gah-ask-area" autoFocus rows={3} value={value} placeholder={options.placeholder} aria-label={options.title}
          onFocus={event => { const area = event.currentTarget; area.setSelectionRange(area.value.length, area.value.length); area.scrollTop = area.scrollHeight; }}
          onChange={event => setValue(event.target.value)}
          onKeyDown={event => {
            if (event.nativeEvent.isComposing || event.keyCode === 229) return;
            if (event.key === 'Enter' && !event.shiftKey && !event.altKey) { event.preventDefault(); event.currentTarget.form?.requestSubmit(); }
          }} />}
        {mode === 'prompt' && !multiline && <input className="gah-ask-input" autoFocus value={value} placeholder={options.placeholder} aria-label={options.title} onFocus={event => event.currentTarget.select()} onChange={event => setValue(event.target.value)} />}
        <div className="gah-ask-actions">
          {multiline && <span className="gah-ask-hint">{T('Enter \u4fdd\u5b58 \u00b7 Shift+Enter \u6362\u884c \u00b7 Esc \u53d6\u6d88', 'Enter to save \u00b7 Shift+Enter for a new line \u00b7 Esc to cancel')}</span>}
          {mode !== 'alert' && <button type="button" className="secondary" onClick={() => finish(null)}>{options.cancel ?? T('\u53d6\u6d88', 'Cancel')}</button>}
          <button type="submit" className={options.danger ? 'danger' : undefined} autoFocus={mode !== 'prompt'} disabled={mode === 'prompt' && !value.trim()}>{ok}</button>
        </div>
      </div>
    </form>
  </dialog>;
}
function ask(mode: AskMode, options: AskOptions, initial = ''): Promise<string | null> {
  return new Promise(resolve => {
    const container = document.createElement('div');
    document.body.append(container);
    const root = createRoot(container);
    let settled = false;
    const done = (value: string | null) => {
      if (settled) return;
      settled = true; resolve(value);
      setTimeout(() => { root.unmount(); container.remove(); });
    };
    root.render(<AskDialog mode={mode} options={options} initial={initial} done={done} />);
  });
}
export const alertDialog = (options: AskOptions) => ask('alert', options).then(() => undefined);
export const confirmDialog = (options: AskOptions) => ask('confirm', options).then(value => value !== null);
export const promptDialog = (options: AskOptions & { value?: string }) => ask('prompt', options, options.value ?? '');
