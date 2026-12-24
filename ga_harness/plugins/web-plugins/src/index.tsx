import { useEffect, useRef, useState } from 'react';
import { type PluginAPI, type PluginCatalog, type PluginInfo, useHostMeta, T, SettingsPanel, useOperation, matches, confirmDialog, defineReact } from '@gah/sdk';
import { PluginDetails, type PluginChange } from './PluginDetails';
import { ImportPlugin, type ImportResult } from './ImportPlugin';
import { Market } from './Market';
import { categories, categoryOf, descriptionOf, filters, inFilter, inSource, PluginTags, sources, stateLabel, Switch } from './helpers';

export function PluginManager({ api }: { api: PluginAPI }) {
  const { state, changing } = useHostMeta();
  // Without parallel runs a running task locks plugins that are not run_safe (the server enforces
  // the same rule). With parallel runs the server does not lock, so neither does this panel.
  const { busy, working, run } = useOperation(api, true);
  const runLock = !!state.running && !state.parallel_runs;
  const lockedByRun = (plugin: PluginInfo) => runLock && !plugin.run_safe;
  const [config, setConfig] = useState<PluginCatalog | null>(null);
  const [marketApi] = useState<PluginAPI>(() => ({ ...api, name: 'web-plugins-market' }));
  const [editing, setEditing] = useState<string | null>(null), [error, setError] = useState('');
  const [query, setQuery] = useState(''), [filter, setFilter] = useState('all'), [source, setSource] = useState('all'), [category, setCategory] = useState('all');
  const cards = useRef<HTMLDivElement>(null), back = useRef<HTMLButtonElement>(null);
  const selected = config?.items.find(plugin => plugin.name === editing);
  const visible = (config?.items || []).filter(plugin => !plugin.worker_only);
  const base = visible.filter(plugin => inFilter(plugin, filter) && inSource(plugin, source) && matches(query, plugin.name, descriptionOf(plugin), categoryOf(plugin)[1], plugin.requires?.join(' '), plugin.provides?.join(' ')));
  // Category tabs count within the other filters so the numbers match what each tab will show.
  const inCategory = (plugin: PluginInfo, key: string) => key === 'all' || categoryOf(plugin)[0] === key;
  const shown = base.filter(plugin => inCategory(plugin, category));
  const present = categories.filter(([key]) => visible.some(plugin => categoryOf(plugin)[0] === key));
  const toGrid = () => {
    if (working) return;
    setEditing(null); setError('');
    requestAnimationFrame(() => { if (editing) cards.current?.querySelector<HTMLButtonElement>('[data-plugin="' + CSS.escape(editing) + '"]')?.focus(); });
  };
  const load = async () => {
    setError('');
    await run(async () => { setConfig(await api.host.get<PluginCatalog>('/api/plugins')); }, setError, true);
  };
  const toggle = (plugin: PluginInfo, enabled: boolean) => {
    if (plugin.protected || busy || lockedByRun(plugin) || !config) return;
    setError('');
    void run(async () => {
      const next = await api.host.post<PluginCatalog>('/api/plugins', { action: 'save', name: plugin.name, revision: config.revision, enabled, config: plugin.config });
      setConfig(next);
      const item = next.items.find(p => p.name === plugin.name);
      if (item?.error) setError(plugin.name + ': ' + item.error);
      else api.notice(item?.restart_required ? T('\u5df2\u4fdd\u5b58\uff1b\u4e0b\u6b21\u542f\u52a8\u65f6\u751f\u6548', 'Saved; applies on next start') : enabled ? T('\u5df2\u542f\u7528 ', 'Enabled ') + plugin.name : T('\u5df2\u505c\u7528 ', 'Disabled ') + plugin.name);
    }, setError);
  };
  const change: PluginChange = async (action, enabled, values, clearSecrets) => {
    if (!selected || selected.protected || busy || lockedByRun(selected) || !config) return;
    if (action === 'reset' && !(await confirmDialog({ title: T('\u6062\u590d\u542f\u52a8\u914d\u7f6e', 'Restore startup settings'), danger: true, message: T('\u6e05\u9664\u7f51\u9875\u8986\u76d6\u5e76\u6062\u590d\u542f\u52a8\u914d\u7f6e\uff1f\u4e0b\u6b21\u542f\u52a8\u751f\u6548\u3002', 'Clear web overrides and restore startup settings? Applies on next start.') }))) return;
    setError('');
    void run(async () => {
      const next = await api.host.post<PluginCatalog>('/api/plugins', { action, name: selected.name, revision: config.revision, ...(action === 'save' ? { enabled, config: values, clear_secrets: clearSecrets || [] } : {}) });
      setConfig(next);
      const live = !next.items.find(plugin => plugin.name === selected.name)?.restart_required;
      api.notice(live ? T('\u63d2\u4ef6\u914d\u7f6e\u5df2\u4fdd\u5b58\u5e76\u5df2\u5373\u65f6\u751f\u6548', 'Plugin settings saved and applied') : T('\u63d2\u4ef6\u914d\u7f6e\u5df2\u4fdd\u5b58\uff1b\u4e0b\u6b21\u542f\u52a8\u65f6\u751f\u6548', 'Plugin settings saved; they apply on next start'));
    }, setError);
  };
  // Package installs run in the background on the server; poll the catalog for progress
  // without the busy overlay so the panel stays usable.
  const job = config?.install_job, installing = job?.state === 'running';
  const reported = useRef<number | null>(null);
  useEffect(() => {
    if (!installing) return;
    let alive = true;
    const timer = window.setInterval(async () => {
      try {
        const next = await api.host.get<PluginCatalog>('/api/plugins');
        if (!alive) return;
        setConfig(next);
        const done = next.install_job;
        if (done && done.state !== 'running' && reported.current !== done.started) {
          reported.current = done.started;
          if (done.ok) api.notice(done.name + T('\uff1a\u4f9d\u8d56\u5df2\u5b89\u88c5', ': packages installed'));
          else setError(done.name + T('\uff1a\u4f9d\u8d56\u5b89\u88c5\u5931\u8d25\uff0c\u89c1\u4e0b\u65b9\u65e5\u5fd7', ': package installation failed; see the log below'));
        }
      } catch { /* transient; keep polling */ }
    }, 1000);
    return () => { alive = false; window.clearInterval(timer); };
  }, [installing]);
  const install = (indexUrl: string) => {
    if (!selected?.missing_packages?.length || busy || installing || lockedByRun(selected)) return;
    setError('');
    void run(async () => {
      const result = await api.host.post<{ ok: boolean; started?: boolean; catalog: PluginCatalog }>('/api/plugins', { action: 'install', name: selected.name, index_url: indexUrl });
      setConfig(result.catalog);
    }, setError);
  };
  const imported = (result: ImportResult, openDetail = true) => {
    setConfig(result);
    const { name, version, replaced, hot_reloaded, restart_required } = result.imported;
    const label = name + (version ? ' v' + version.replace(/^v/i, '') : '');
    const suffix = restart_required
      ? T('\uff1b\u91cd\u542f\u540e\u751f\u6548', '; applies after restart')
      : hot_reloaded
        ? T('\uff0c\u5df2\u70ed\u91cd\u8f7d\u751f\u6548', '; hot-reloaded')
        : replaced
          ? ''
          : T('\uff0c\u9ed8\u8ba4\u672a\u542f\u7528', '; it starts disabled');
    api.notice((replaced ? T('\u5df2\u66f4\u65b0 ', 'Updated ') : T('\u5df2\u5bfc\u5165 ', 'Imported ')) + label + suffix);
    if (openDetail && result.items.some(plugin => plugin.name === name)) { setEditing(name); requestAnimationFrame(() => back.current?.focus()); }
  };
  return <>
    {state.plugins_enabled && <SettingsPanel api={api} label={T('\u63d2\u4ef6', 'Plugins')} icon="puzzle" order={30} className="gah-plugin-dialog" onOpen={load}>
      <div className="dialog-head"><h2>{T('\u63d2\u4ef6\u7ba1\u7406', 'Plugins')}</h2></div>
      <div className="dialog-content">
        {config?.restart_required && <p className="plugin-note" role="status">{T('\u5df2\u4fdd\u5b58\uff0c\u4e0b\u6b21\u542f\u52a8\u751f\u6548', 'Saved; applies on next start')}</p>}
        <section className="plugin-catalog" hidden={!!selected}>
          <p className="plugin-note plugin-profile" hidden={!config}>{config ? T('\u914d\u7f6e\u65b9\u6848\uff1a', 'Profile: ') + config.profile + T('\u3002\u66f4\u6539\u4fdd\u5b58\u5230\u672c\u5730\uff1b\u652f\u6301\u70ed\u63d2\u62d4\u7684\u63d2\u4ef6\u7acb\u5373\u751f\u6548\uff0c\u5176\u4f59\u4e0b\u6b21\u542f\u52a8\u751f\u6548\u3002', '. Changes are saved locally; hot-pluggable plugins apply immediately, others on next start.') : ''}</p>
          <div className="plugin-toolbar"><input className="plugin-search" type="search" value={query} placeholder={T('\u641c\u7d22\u63d2\u4ef6\u540d\u79f0\u6216\u8bf4\u660e', 'Search plugin names or descriptions')} aria-label={T('\u641c\u7d22\u63d2\u4ef6', 'Search plugins')} disabled={working} onChange={event => setQuery(event.target.value)} /><button type="button" className="secondary" disabled={working || changing} onClick={() => void load()}>{T('\u5237\u65b0', 'Refresh')}</button><ImportPlugin disabled={working || changing || runLock} run={run} onError={setError} onDone={imported} /></div>
          <div className="plugin-categories" role="tablist" aria-label={T('\u6309\u5206\u7c7b\u7b5b\u9009', 'Filter by category')}>{[['all', T('\u5168\u90e8\u5206\u7c7b', 'All categories')] as const, ...present].map(([key, label]) => <button key={key} type="button" role="tab" className="plugin-category" data-category={key} aria-selected={category === key} onClick={() => setCategory(key)}>{label}<span className="plugin-count">{base.filter(plugin => inCategory(plugin, key)).length}</span></button>)}</div>
          <div className="plugin-filter-bar"><div className="plugin-filters" role="tablist" aria-label={T('\u6309\u72b6\u6001\u7b5b\u9009', 'Filter by status')}>{filters.map(([key, label]) => <button key={key} type="button" role="tab" className="plugin-filter" data-filter={key} aria-selected={filter === key} onClick={() => setFilter(key)}>{label}<span className="plugin-count">{visible.filter(plugin => inFilter(plugin, key)).length}</span></button>)}</div>
          <div className="plugin-filters plugin-sources" role="tablist" aria-label={T('\u6309\u6765\u6e90\u7b5b\u9009', 'Filter by source')}>{sources.map(([key, label]) => <button key={key} type="button" role="tab" className="plugin-filter" data-source={key} aria-selected={source === key} onClick={() => setSource(key)}>{label}<span className="plugin-count">{visible.filter(plugin => inSource(plugin, key)).length}</span></button>)}</div></div>
          {error && !selected && <p className="gah-error" role="status">{error}</p>}
          <div className="plugin-groups" ref={cards} aria-label={T('\u63d2\u4ef6\u5217\u8868', 'Plugin list')}>{categories.map(([key, label]) => {
            const items = shown.filter(plugin => categoryOf(plugin)[0] === key);
            return items.length > 0 && <section key={key} className="plugin-group" data-category={key}><h3 className="plugin-group-title">{label}<span className="plugin-count">{items.length}</span></h3><ul className="plugin-grid" aria-label={label}>{items.map(plugin => <li key={plugin.name}><button type="button" className="plugin-card" data-plugin={plugin.name} data-state={plugin.state} aria-label={plugin.name + T('\uff0c', ', ') + stateLabel(plugin)} disabled={working} onClick={() => { setEditing(plugin.name); setError(''); requestAnimationFrame(() => back.current?.focus()); }}>
              <span className="plugin-card-head"><span className="plugin-name" title={plugin.name}>{plugin.name}</span>{plugin.version && <span className="plugin-version">{'v' + plugin.version.replace(/^v/i, '')}</span>}<span className="plugin-badge" data-state={plugin.state}>{stateLabel(plugin)}</span>{(plugin.protected || plugin.hot) && <span className="plugin-switch-slot" />}</span>
              <span className="plugin-card-desc" title={descriptionOf(plugin) || undefined}>{descriptionOf(plugin) || T('\u6682\u65e0\u8bf4\u660e', 'No description')}</span>
              <span className="plugin-card-foot"><PluginTags plugin={plugin} compact /></span>
            </button>{plugin.hot && !plugin.protected && <Switch checked={plugin.enabled} disabled={working || changing || lockedByRun(plugin)} label={(plugin.enabled ? T('\u505c\u7528 ', 'Disable ') : T('\u542f\u7528 ', 'Enable ')) + plugin.name} onToggle={next => toggle(plugin, next)} />}{plugin.protected && <span className="plugin-lock" title={T('\u53d7\u4fdd\u62a4\uff1a\u5fc5\u987b\u52a0\u8f7d\uff0c\u4e0d\u53ef\u505c\u7528', 'Protected: always loaded')} aria-hidden="true"><svg viewBox="0 0 16 16" width="14" height="14"><path fill="currentColor" d="M8 1.5a3.5 3.5 0 0 0-3.5 3.5v2H4a1 1 0 0 0-1 1v5.5a1 1 0 0 0 1 1h8a1 1 0 0 0 1-1V8a1 1 0 0 0-1-1h-.5V5A3.5 3.5 0 0 0 8 1.5Zm2 5.5H6V5a2 2 0 1 1 4 0v2Z"/></svg></span>}</li>)}</ul></section>;
          })}</div>
          {!shown.length && <p className="plugin-empty">{working ? T('\u52a0\u8f7d\u4e2d...', 'Loading...') : config?.items.length ? T('\u6ca1\u6709\u7b26\u5408\u6761\u4ef6\u7684\u63d2\u4ef6', 'No matching plugins') : T('\u6ca1\u6709\u53d1\u73b0\u53ef\u7ba1\u7406\u7684\u63d2\u4ef6', 'No manageable plugins found')}</p>}
        </section>
        {selected && <section className="plugin-detail"><button ref={back} type="button" className="secondary plugin-back" disabled={working} onClick={toGrid}>{T('\u2190 \u5168\u90e8\u63d2\u4ef6', '\u2190 All plugins')}</button><PluginDetails key={selected.name + ':' + config?.revision} plugin={selected} busy={working || changing} running={lockedByRun(selected)} error={error} onChange={change} onToggle={next => toggle(selected, next)} job={job?.name === selected.name ? job : null} installing={installing} packageIndex={config?.package_index || ''} onInstall={install} /></section>}
      </div>
    </SettingsPanel>}
    {state.plugins_enabled && <Market api={marketApi} disabled={working || changing || runLock} catalog={config?.items || []} ensureCatalog={() => { if (!config) void load(); }} run={run} onDone={result => imported(result, false)} />}
  </>;
}

defineReact('web-plugins', PluginManager);
