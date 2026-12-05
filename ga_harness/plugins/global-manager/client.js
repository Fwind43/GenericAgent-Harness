window.GAH.define('global-manager', api => {
  const { T, pages, host } = window.GAH;
  const statuses = {
    queued: T('已排队', 'Queued'), running: T('执行中', 'Running'), awaiting_report: T('待回报', 'Awaiting report'),
    waiting: T('等你决定', 'Needs decision'), reported: T('已回报', 'Reported'), failed: T('失败', 'Failed'),
  };
  const el = (tag, text) => {
    const node = document.createElement(tag);
    if (text !== undefined) node.textContent = text;
    return node;
  };
  const launchLabel = () => T('GAH 总管（实验性）', 'GAH Manager (Experimental)');
  const launch = api.slot('sidebar-foot', el('button', launchLabel()));
  launch.type = 'button';
  const panel = api.slot('composer-top', el('details'));
  panel.className = 'gah-manager-board';
  panel.hidden = true;
  const heading = panel.appendChild(el('summary'));
  const list = panel.appendChild(el('ul'));
  let manager = '', current = '', version = 0, opening = false;
  const { React, Slot } = window.GAH;
  const h = React.createElement;
  const listeners = new Set();
  const subscribe = listener => { listeners.add(listener); return () => listeners.delete(listener); };
  const active = () => !!manager && manager === api.state()?.session_id;
  let savedPlaceholder;
  const sync = () => {
    current = api.state()?.session_id || '';
    panel.hidden = !active();
    launch.setAttribute('aria-pressed', String(!panel.hidden));
    const input = document.querySelector('#form #input');
    if (input && active()) {
      savedPlaceholder ??= input.placeholder;
      input.placeholder = T('给总管发消息…', 'Message the manager…');
    } else if (input && savedPlaceholder !== undefined) {
      input.placeholder = savedPlaceholder;
      savedPlaceholder = undefined;
    }
    listeners.forEach(listener => listener());
  };
  api.cleanup(() => { manager = ''; sync(); });

  function Markdown({ text }) {
    const ref = React.useRef(null);
    React.useLayoutEffect(() => { window.GAHOutput.setMarkdown(ref.current, text); }, [text]);
    return h('div', { className: 'body talk-say', ref });
  }
  function PendingFollowups({ applied }) {
    const { state } = window.GAH.useHost();
    if (state.session_id !== manager || !state.queue_manager_chat) return null;
    const seen = new Set(applied.map(note => note.data?.steer_id));
    return (state.queue || []).filter(item => item.state === 'steering' && !seen.has(item.id)).map(item =>
      h('div', { key: item.id, className: 'talk-user' }, h('div', { className: 'body' }, item.text),
        h('small', { role: 'status' }, T('发送中…', 'Sending…'))));
  }
  function ManagerMessage({ message, last, children }) {
    const selected = React.useSyncExternalStore(subscribe, active);
    if (!selected) return children;
    if (message.role !== 'assistant') {
      // A project report starts a manager turn. Its user-facing version is the manager's reply.
      return message.source === 'global-manager' ? null : children;
    }
    const turns = message.turns || [];
    const final = turns.at(-1);
    const parts = [];
    const steers = (message.notes || []).filter(note => note.kind === 'steer' && note.text);
    const addSteer = (note, i) => parts.push(h('div', { key: `steer-${i}`, className: 'talk-user' }, h('div', { className: 'body' }, note.text)));
    const running = message.status === 'running';
    const failed = message.status === 'error' || message.status === 'aborted';
    turns.forEach((turn, i) => {
      const tools = turn.tools || [];
      // Only the parsed reply is speech. A tool turn's planning and receipts belong in the trace.
      if (turn.reply?.trim() && !tools.length) parts.push(h(Markdown, { key: `reply-${i}`, text: turn.reply }));
      tools.forEach((tool, j) => {
        const ask = window.GAHOutput.askUserPayload(tool.name, tool.args, tool.data);
        if (!ask?.question || (tool.status === 'done' && !tool.ok)) return;
        parts.push(h(Markdown, { key: `ask-${i}-${j}`, text: ask.question }));
        if (!failed && last && turn === final && ask.candidates?.length) {
          parts.push(h('div', { key: `options-${i}-${j}`, className: 'ask-candidates' }, ask.candidates.map((option, k) =>
            h('button', { key: k, type: 'button', className: 'ask-candidate', onClick: () => host.emit('draft', option) }, option))));
        }
      });
      steers.forEach((note, index) => { if (note.turn === turn.turn) addSteer(note, index); });
    });
    steers.forEach((note, index) => { if (!turns.some(turn => turn.turn === note.turn)) addSteer(note, index); });
    if (!turns.length && !running && message.text?.trim()) parts.push(h(Markdown, { key: 'legacy', text: message.text }));
    if (failed) parts.push(h('div', { key: 'status', className: `status ${message.status}` },
      message.error || (message.status === 'aborted' ? T('已停止', 'Stopped') : T('回复失败', 'Reply failed'))));
    if (message.status === 'interrupted') parts.push(h('div', { key: 'interrupted', className: 'status' }, T('回复已中断', 'Reply interrupted')));
    if (running && last) {
      if (!parts.length) parts.push(h('div', { key: 'pending', className: 'gah-manager-pending', role: 'status' }, T('总管正在回复…', 'The manager is replying…')));
      parts.push(h(PendingFollowups, { key: 'followups', applied: steers }));
    }
    if (!parts.length) return null;
    return h('div', { className: 'msg assistant gah-manager-message', 'aria-label': T('GAH 总管', 'GAH Manager') },
      parts, h(Slot, { name: 'message.actions', props: { message } }), h(Slot, { name: 'message.footer', props: { message } }));
  }
  api.slots.wrap('message', ManagerMessage);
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
      launch.textContent = launchLabel() + (waiting ? ` · ${waiting}` : '');
      heading.textContent = `${T('委托任务', 'Assignments')} · ${data.items.length}` + (waiting ? ` · ${waiting} ${T('项等你决定', 'need a decision')}` : '');
      list.replaceChildren();
      if (!data.items.length) list.append(el('li', T('暂无委托任务。', 'No assignments yet.')));
      for (const item of data.items) {
        const row = el('li');
        const link = el('button', item.project_name ? `${item.project_name} › ${item.title}` : item.title);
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
