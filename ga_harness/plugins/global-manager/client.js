window.GAH.define('global-manager', api => {
  const { T, pages, host } = window.GAH;
  const statuses = {
    queued: T('已排队', 'Queued'), running: T('执行中', 'Running'), awaiting_report: T('待项目回报', 'Awaiting report'),
    waiting: T('等你决定', 'Needs decision'), reported: T('已回报', 'Reported'), failed: T('失败', 'Failed'),
  };
  const el = (tag, text) => {
    const node = document.createElement(tag);
    if (text !== undefined) node.textContent = text;
    return node;
  };
  const launch = api.slot('sidebar-foot', el('button', T('GAH 总管', 'GAH Manager')));
  launch.type = 'button';
  const panel = api.slot('composer-top', el('details'));
  panel.className = 'gah-manager-board';
  panel.hidden = true;
  const heading = panel.appendChild(el('summary'));
  const list = panel.appendChild(el('ul'));
  let manager = '', current = '', version = 0, opening = false;
  const sync = () => {
    current = api.state()?.session_id || '';
    panel.hidden = !manager || current !== manager;
    launch.setAttribute('aria-pressed', String(!panel.hidden));
  };
  async function select(sid, title) {
    const release = api.beginSessionSwitch({ id: sid, title });
    try {
      const next = await api.host.post('/api/sessions', { action: 'select', id: sid });
      api.setState(next, true); pages.home(); sync();
    } finally { release(); }
  }
  async function refresh() {
    const token = ++version;
    try {
      const data = await api.get('board');
      if (token !== version || api.signal.aborted) return;
      manager = data.session_id;
      const waiting = data.items.filter(item => item.status === 'waiting').length;
      launch.textContent = T('GAH 总管', 'GAH Manager') + (waiting ? ` · ${waiting}` : '');
      heading.textContent = `${T('项目委托', 'Commissions')} · ${data.items.length}` + (waiting ? ` · ${waiting} ${T('项等你决定', 'need a decision')}` : '');
      list.replaceChildren();
      if (!data.items.length) list.append(el('li', T('在下方说明目标和项目，总管会把工作交给对应的指挥家。', 'Tell the manager which project and what you need.')));
      for (const item of data.items) {
        const row = el('li');
        const link = el('button', `${item.project_name} › ${item.title}`);
        link.type = 'button';
        link.onclick = () => select(item.session_id, item.title).catch(err => api.notice(String(err)));
        row.append(link, el('span', statuses[item.status] || item.status));
        if (item.summary) row.append(el('p', item.summary));
        if (item.notification_error) row.append(el('p', T('通知未送达：', 'Notification not delivered: ') + item.notification_error));
        list.append(row);
      }
      sync();
    } catch (err) { if (!api.signal.aborted && token === version) api.notice(String(err)); }
  }
  launch.onclick = async () => {
    if (opening) return;
    opening = true; launch.disabled = true;
    try {
      const result = await api.post('open');
      manager = result.session_id;
      await select(manager, T('GAH 总管', 'GAH Manager')); await refresh();
    } catch (err) { if (!api.signal.aborted) api.notice(String(err)); }
    finally { opening = false; launch.disabled = false; }
  };
  api.on('changed', refresh);
  api.cleanup(host.subscribe(() => { if (current !== api.state()?.session_id) sync(); }));
  // Refresh after a reconnect so a missed board event cannot leave an old decision badge.
  api.onHost('snapshot', refresh);
  refresh();
});
