import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { type PluginAPI, type HostState, type RuntimeModel, useHostMeta, T, PluginSlot, useOperation, matches, useSlotEntries } from '@gah/sdk';

const providerId = (model: RuntimeModel) => model.provider_id || model.provider || '__standalone';
export function ModelPicker({ api }: { api: PluginAPI }) {
  const { Slot } = api.slots;
  return <PluginSlot api={api} name="composer">
    <Slot name="web-models/picker"><NativeModelPicker api={api} /></Slot>
  </PluginSlot>;
}

function NativeModelPicker({ api }: { api: PluginAPI }) {
  const { state } = useHostMeta(), { busy, run } = useOperation(api, true);
  const [open, setOpen] = useState(false), [query, setQuery] = useState(''), [provider, setProvider] = useState('');
  // Plugin sections (e.g. ACP agents) get their own tab instead of sharing the model list's height.
  const extra = useSlotEntries('web-models/picker-menu').length > 0;
  const [tab, setTab] = useState<'models' | 'more'>('models'), more = extra && tab === 'more';
  const trigger = useRef<HTMLButtonElement>(null), popup = useRef<HTMLDivElement>(null), search = useRef<HTMLInputElement>(null);
  // Optimistic choice: the trigger and check mark show the picked model or effort at once,
  // while the request is still in flight, instead of greying out until the server answers.
  const [pending, setPending] = useState<{ model?: string; effort?: string } | null>(null);
  const catalog = state.models, effort = state.effort, queued = state.queued;
  // While this chat runs, picks are queued server-side and applied when the run ends.
  const shown = pending?.model ?? (queued && 'model' in queued ? queued.model : catalog?.current);
  const shownEffort = pending?.effort ?? (queued && 'effort' in queued ? queued.effort || '' : effort?.current || '');
  // The server resolves the default for the current model only, not for a pick still in flight.
  const defaultEffort = shown === catalog?.current ? effort?.default || '' : '';
  const queuedText = T('\u4e0b\u4e00\u6761\u6d88\u606f\u8d77\u751f\u6548', 'Applies from the next message');
  const current = catalog?.items.find(item => item.id === shown);
  const groups = new Map<string, { name: string; count: number }>();
  for (const item of catalog?.items || []) {
    const id = providerId(item), group = groups.get(id) || { name: item.provider || T('\u72ec\u7acb\u914d\u7f6e', 'Standalone'), count: 0 };
    group.count++; groups.set(id, group);
  }
  const filter = groups.has(provider) ? provider : '';
  const items = catalog?.items.filter(item => (!filter || filter === providerId(item)) && matches(query, item.name, item.model, item.provider)) || [];
  const close = (focus = false) => { setOpen(false); if (focus) trigger.current?.focus(); };
  useEffect(() => { if (busy || !catalog) setOpen(false); }, [busy, catalog]);
  useLayoutEffect(() => {
    if (!open || !popup.current) return;
    const node = popup.current;
    const position = () => {
      const rect = trigger.current?.getBoundingClientRect(); if (!rect) return;
      const w = node.offsetWidth, h = node.offsetHeight;
      node.style.left = Math.max(12, Math.min(rect.right - w, window.innerWidth - w - 12)) + 'px';
      node.style.top = Math.max(12, Math.min(rect.top - h - 8, window.innerHeight - h - 12)) + 'px';
    };
    node.showPopover(); position(); search.current?.focus();
    // Open on the current model: centre its row in the scrolling list (only the list
    // scrolls, never the page), so long catalogs don't start at the top.
    const list = node.querySelector<HTMLElement>('.gah-picker-models');
    const chosen = list?.querySelector<HTMLElement>('.gah-picker-option[aria-pressed="true"]');
    if (list && chosen) {
      const offset = chosen.getBoundingClientRect().top - list.getBoundingClientRect().top + list.scrollTop;
      list.scrollTop = Math.max(0, offset - (list.clientHeight - chosen.offsetHeight) / 2);
    }
    window.addEventListener('resize', position);
    // Slotted sections (e.g. an expanding ACP channel) change the height after opening;
    // re-anchor so the popover keeps ending above the trigger instead of covering it.
    const resize = new ResizeObserver(position); resize.observe(node);
    return () => { resize.disconnect(); window.removeEventListener('resize', position); if (node.matches(':popover-open')) node.hidePopover(); };
  }, [open]);
  const select = (path: string, body: unknown, choice: { model?: string; effort?: string }) => {
    close(true); setPending(choice);
    void run(async () => api.setState(await api.host.post<HostState>(path, body))).finally(() => setPending(null));
  };
  if (!catalog) return null;
  const searchLabel = more ? T('\u641c\u7d22 Agent \u6216\u6a21\u578b', 'Search agents or models') : T('\u641c\u7d22\u6a21\u578b\u6216\u670d\u52a1\u5546', 'Search models or providers');
  return <>
    <div className="gah-models">
      <button ref={trigger} type="button" className="gah-model-trigger" disabled={busy && !pending} aria-busy={!!pending || undefined} aria-haspopup="dialog" aria-controls="gah-model-picker" aria-expanded={open} onClick={() => { if (pending) return; setQuery(''); setProvider(''); setTab('models'); setOpen(value => !value); }}>
        <span className="gah-model-name">{current?.name || current?.model || T('\u9009\u62e9\u6a21\u578b', 'Choose model')}</span>
        {effort && <span className="gah-model-effort">{shownEffort || defaultEffort || 'default'}</span>}{queued && <span className="gah-model-queued" title={queuedText}>{T('\u5f85\u751f\u6548', 'next')}</span>}<svg className="gah-model-caret" viewBox="0 0 10 10" width="10" height="10" aria-hidden="true"><path d="M2 3.5l3 3 3-3" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round" /></svg>
      </button>
    </div>
    {open && createPortal(<div ref={popup} popover="auto" role="dialog" aria-label={T('\u6a21\u578b\u4e0e\u601d\u8003\u5f3a\u5ea6', 'Model and reasoning effort')} id="gah-model-picker" className="gah-model-popover" onToggle={event => { if (event.newState === 'closed') setOpen(false); }} onKeyDown={event => { if (event.key === 'Escape') close(true); }}>
      <div className="gah-picker-toolbar">{extra && <div className="gah-picker-tabs" role="tablist"><button type="button" role="tab" aria-selected={!more} onClick={() => { setTab('models'); search.current?.focus(); }}>{T('\u6a21\u578b', 'Models')}</button><button type="button" role="tab" aria-selected={more} onClick={() => { setTab('more'); search.current?.focus(); }}>{T('ACP Agent', 'ACP agents')}</button></div>}
        <input ref={search} type="search" className="gah-picker-search" value={query} placeholder={searchLabel} aria-label={searchLabel} onChange={event => setQuery(event.target.value)} />
        {!more && <div className="gah-picker-filters"><select className="gah-picker-filter" value={filter} aria-label={T('\u7b5b\u9009\u670d\u52a1\u5546', 'Filter providers')} onChange={event => setProvider(event.target.value)}><option value="">{T('\u5168\u90e8\u670d\u52a1\u5546', 'All providers')}</option>{[...groups].map(([id, group]) => <option key={id} value={id}>{group.name} ({group.count})</option>)}</select><span className="gah-picker-count">{items.length} / {catalog.items.length}</span></div>}
      </div>
      {state.running && <p className="gah-picker-note">{T('\u8fd0\u884c\u4e2d\u7684\u66f4\u6539\u5c06\u4ece\u4e0b\u4e00\u6761\u6d88\u606f\u8d77\u751f\u6548', 'Changes made while running apply from the next message')}</p>}
      {more ? <div className="gah-picker-models gah-picker-more">
        {/* Extra choices from plugins (e.g. ACP agents); `close` dismisses the picker. */}
        <api.slots.Slot name="web-models/picker-menu" props={{ close: () => close(true), query }} />
      </div> : <div className="gah-picker-models">{items.map(item => <button type="button" className="gah-picker-option" key={item.id} data-model-id={item.id} aria-pressed={item.id === shown} disabled={busy} onClick={() => select('/api/models/select', { id: item.id }, { model: item.id })}><span className="gah-picker-option-copy"><span>{item.name || item.model}</span><small>{[item.provider || T('\u72ec\u7acb\u914d\u7f6e', 'Standalone'), item.name && item.model !== item.name ? item.model : ''].filter(Boolean).join(' \u00b7 ')}</small></span><span className="gah-picker-check" aria-hidden="true">{item.id === shown ? '\u2713' : ''}</span></button>)}{!items.length && <p className="gah-picker-empty">{T('\u6ca1\u6709\u5339\u914d\u7684\u6a21\u578b', 'No matching models')}</p>}</div>}
      {effort && !more && <div className="gah-picker-effort"><div className="gah-picker-label">{T('\u63a8\u7406\u5f3a\u5ea6', 'Reasoning effort')}<small>{!shownEffort && defaultEffort ? T(`\u9ed8\u8ba4\u4e3a ${defaultEffort} \u00b7 \u4ec5\u5f53\u524d\u5bf9\u8bdd`, `Default is ${defaultEffort} \u00b7 This chat only`) : T('\u4ec5\u5f53\u524d\u5bf9\u8bdd', 'This chat only')}</small></div><div className="gah-effort-options" role="group" aria-label={T('\u63a8\u7406\u5f3a\u5ea6', 'Reasoning effort')}>{['', ...effort.options].map(option => <button key={option} type="button" aria-pressed={option === shownEffort} disabled={busy} onClick={() => select('/api/effort', { value: option }, { effort: option })}>{option || 'default'}</button>)}</div></div>}
    </div>, document.body)}
  </>;
}
