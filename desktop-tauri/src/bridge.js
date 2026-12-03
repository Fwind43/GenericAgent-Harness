(() => {
  if (window.top !== window || location.protocol !== 'http:' || location.hostname !== '127.0.0.1') return;
  const invoke = window.__TAURI_INTERNALS__?.invoke;
  if (!invoke) return;
  const call = (action, payload = null) => invoke('desktop_call', { action, payload });
  const send = (action, payload) => { call(action, payload).catch(error => console.warn(action, error)); };
  const listen = (topic, fn) => {
    const handler = e => { if (e.detail?.[0] === topic) fn(e.detail[1]); };
    window.addEventListener('gah-desktop', handler);
    return () => window.removeEventListener('gah-desktop', handler);
  };
  Object.defineProperty(window, 'gahDesktop', { value: Object.freeze({
    version: 1,
    platform: '__GAH_PLATFORM__',
    confirmMigrationReady: () => call('migration:ready'),
    pickDirectory: opts => call('directory', opts || {}),
    openPath: path => call('openPath', path),
    openExternal: url => call('openExternal', url),
    gaRoot: Object.freeze({
      info: () => call('ga:info'), choose: () => call('ga:choose'),
      set: mode => call('ga:set', mode), restart: force => call('ga:restart', !!force),
    }),
    setLanguage: lang => send('language', lang),
    // The web host hands over the windows active plugins declare (the Electron preload's name for it).
    setPluginWindows: list => send('plugin:sync', Array.isArray(list) ? list : []),
    autostart: Object.freeze({ get: () => call('autostart:get'), set: on => call('autostart:set', !!on) }),
    updates: Object.freeze({
      status: () => call('update:status'), state: () => call('update:state'), check: () => call('update:check'),
      install: () => call('update:install'), installShell: () => call('update:installShell'),
      cancel: () => call('update:cancel'), restart: () => call('update:restart'),
      configure: patch => call('update:configure', patch || {}),
      onState: fn => listen('update:state', fn), onOpen: fn => listen('update:open', fn),
    }),
    plugin: Object.freeze({
      sync: specs => send('plugin:sync', specs), open: id => send('plugin:open', id),
      layout: box => send('plugin:layout', box || {}), drag: (phase, x, y) => send('plugin:drag', { phase, x, y }),
      openMain: () => send('plugin:openMain'), notify: opts => send('plugin:notify', opts || {}),
      flashFrame: on => send('plugin:flash', on !== false),
      onState: fn => { const off = listen('plugin:state', fn); send('plugin:state'); return off; },
    }),
  }) });
  // WebView2 does not raise a new-window request for plain <a target="_blank"> clicks here, so route them out ourselves.
  document.addEventListener('click', e => {
    if (e.defaultPrevented || e.button !== 0) return;
    const a = e.target instanceof Element ? e.target.closest('a[href]') : null;
    if (!a || (a.target || '').toLowerCase() !== '_blank') return;
    let url;
    try { url = new URL(a.href, location.href); } catch { return; }
    if (!['http:', 'https:', 'mailto:'].includes(url.protocol)) return;
    e.preventDefault();
    // Backend pages (attachments, api/file) need this session's cookie: keep them in the app.
    send(url.origin === location.origin ? 'openWindow' : 'openExternal', url.href);
  }, true);
})();
