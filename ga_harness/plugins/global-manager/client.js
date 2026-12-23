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
  // Sessions driven by conductor, autopilot or swarm, split by whether they wait on the user.
  const attention = panel.appendChild(el('ul'));
  attention.className = 'gah-manager-attention';
  const kinds = {
    ask: T('在等你回答', 'Waiting for your answer'), blocked: T('已阻塞', 'Blocked'),
    model_failing: T('模型连续失败', 'Model keeps failing'), stalled: T('无进展，已降频重试', 'No progress, retrying slowly'),
    review: T('结果待你验收', 'Results await your review'), paused: T('已暂停', 'Paused'),
    active: T('推进中', 'In progress'), done: T('已完成', 'Done'),
  };
  const sources = { conductor: T('指挥家', 'Conductor'), autopilot: 'Autopilot', swarm: T('蜂群', 'Swarm') };
  function attentionRow(entry) {
    const row = el('li');
    const name = entry.project_name ? `${entry.project_name} › ${entry.title}` : entry.title;
    const link = el('button', name);
    link.type = 'button';
    link.onclick = () => select(entry.session_id, entry.title).catch(err => api.notice(String(err)));
    const source = sources[entry.autopilot ? 'autopilot' : entry.source] || entry.source;
    const facts = [source, kinds[entry.kind] || entry.kind];
    if (entry.running) facts.push(`${entry.running} ${T('个在跑', 'running')}`);
    if (entry.review) facts.push(`${entry.review} ${T('个待验收', 'to review')}`);
    row.append(link, el('span', facts.join(' · ')));
    const detail = entry.needs_user ? (entry.reason || entry.goal) : entry.goal;
    if (detail) row.append(el('p', detail));
    return row;
  }
  function group(label, entries, className) {
    if (!entries.length) return;
    const head = el('li', `${label} · ${entries.length}`);
    head.className = `gah-manager-group ${className}`;
    attention.append(head, ...entries.map(attentionRow));
  }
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
  const TOOL_LABELS = {
    manager_assign: () => T('正在派发后台任务…', 'Starting background task…'),
    manager_reply: () => T('正在传达给执行任务…', 'Sending update to task…'),
    manager_projects: () => T('正在查看项目列表…', 'Checking projects…'),
    manager_board: () => T('正在查看任务进度…', 'Checking assignments…'),
    manager_memory_find: () => T('正在检索总管记忆…', 'Searching manager memory…'),
    manager_memory_read: () => T('正在读取总管记忆…', 'Reading manager memory…'),
    manager_memory_sources: () => T('正在核对任务依据…', 'Checking task evidence…'),
    manager_memory_save: () => T('正在记录总管记忆…', 'Saving manager memory…'),
    manager_memory_forget: () => T('正在更新总管记忆…', 'Updating manager memory…'),
  };
  function syntheticSummary(turn) {
    const summary = turn?.summary?.trim();
    if (!summary || !turn?.thinking) return false;
    const line = turn.thinking.trim().split('\n', 1)[0].trim();
    return summary === line || (summary.endsWith('...') && line.length > 60 && line.startsWith(summary.slice(0, -3)));
  }
  function pendingLabel(turns) {
    const final = turns.at(-1);
    const activeTool = (final?.tools || []).find(tool => tool.status !== 'done');
    if (activeTool) {
      if (TOOL_LABELS[activeTool.name]) return TOOL_LABELS[activeTool.name]();
      const summary = window.GAHOutput?.toolSummary?.(activeTool.name, activeTool.args);
      if (summary?.detail) return T('正在处理：', 'Working: ') + summary.detail;
      return T('正在执行：', 'Running: ') + (activeTool.name || 'tool');
    }
    if (final?.summary?.trim() && !syntheticSummary(final)) return final.summary.trim();
    return T('总管正在回复…', 'The manager is replying…');
  }
  function findPrompt(messages, message) {
    if (!Array.isArray(messages) || !messages.length) return '';
    let idx = messages.lastIndexOf(message);
    if (idx < 0 && message.run_id) {
      idx = messages.findLastIndex(item => item.role === 'assistant' && item.run_id === message.run_id);
    }
    if (idx < 0) idx = messages.length - 1;
    for (let i = idx - 1; i >= 0; i--) {
      const item = messages[i];
      if (item?.role === 'user' && item.source !== 'global-manager' && item.text?.trim()) return item.text.trim();
    }
    return '';
  }
  // Ordinary chats must not subscribe to the full host state: it changes on every streamed token.
  function ManagerMessage(props) {
    const selected = React.useSyncExternalStore(subscribe, active);
    return selected ? h(ManagerMessageBody, props) : props.children;
  }
  function ManagerMessageBody({ message, last, children }) {
    const selected = React.useSyncExternalStore(subscribe, active);
    const { state, connected } = window.GAH.useHost();
    const [recovery, setRecovery] = React.useState({ stalled: false, error: '', checking: false, retrying: false });
    const turns = message.turns || [];
    const final = turns.at(-1);
    const steers = (message.notes || []).filter(note => note.kind === 'steer' && (note.text || (Array.isArray(note.data?.attachments) && note.data.attachments.length)));
    const running = message.status === 'running';
    const progressKey = running && last
      ? `${message.run_id || ''}:${turns.length}:${(final?.reply || '').length}:${(final?.summary || '').length}:${(final?.thinking || '').length}:${(final?.tools || []).map(t => `${t.id}:${t.status}`).join(',')}:${(message.text || '').length}:${steers.length}`
      : '';
    React.useEffect(() => {
      if (!selected || !running || !last || !connected) {
        setRecovery(prev => (prev.stalled || prev.error || prev.checking ? { ...prev, stalled: false, error: '', checking: false } : prev));
        return;
      }
      setRecovery(prev => (prev.stalled || prev.error ? { ...prev, stalled: false, error: '' } : prev));
      let alive = true;
      const stallMs = Number(window.GAH_MANAGER_STALL_MS) > 0 ? Number(window.GAH_MANAGER_STALL_MS) : 45000;
      const timer = setTimeout(async () => {
        if (!alive || api.signal.aborted) return;
        setRecovery(prev => ({ ...prev, checking: true }));
        try {
          await host.refresh();
          if (!alive || api.signal.aborted) return;
          const snap = host.getSnapshot().state;
          const still = !!snap.running && (!message.run_id || snap.run_id === message.run_id);
          setRecovery(prev => ({ ...prev, stalled: still, error: '', checking: false }));
        } catch (err) {
          if (!alive || api.signal.aborted) return;
          setRecovery(prev => ({ ...prev, stalled: true, error: String(err?.message || err), checking: false }));
        }
      }, stallMs);
      return () => { alive = false; clearTimeout(timer); };
    }, [selected, running, last, connected, progressKey, message.run_id]);
    if (!selected) return children;
    if (message.role !== 'assistant') {
      // A project report starts a manager turn. Its user-facing version is the manager's reply.
      return message.source === 'global-manager' ? null : children;
    }
    const parts = [];
    let hasSpeech = false;
    const addSteer = (note, i) => {
      const atts = Array.isArray(note.data?.attachments) ? note.data.attachments.filter(a => a && typeof a === 'object' && typeof a.url === 'string') : [];
      parts.push(h('div', { key: `steer-${i}`, className: 'talk-user' },
        atts.length ? h('div', { className: 'gah-msg-attach' }, atts.map((a, j) => a.image
          ? h('a', { key: j, href: a.url, className: 'gah-msg-img', title: a.name }, h('img', { src: a.url, alt: a.name || '', loading: 'lazy', decoding: 'async' }))
          : h('a', { key: j, href: a.url, download: a.name, className: 'gah-msg-file', title: a.name }, h('span', null, '📄'), h('span', { className: 'gah-attach-name' }, a.name || 'file')))) : null,
        note.text ? h('div', { className: 'body' }, note.text) : null));
    };
    const failed = message.status === 'error' || message.status === 'aborted';
    turns.forEach((turn, i) => {
      const tools = turn.tools || [];
      // Only the parsed reply is speech. A tool turn's planning and receipts belong in the trace.
      if (turn.reply?.trim() && !tools.length) {
        hasSpeech = true;
        parts.push(h(Markdown, { key: `reply-${i}`, text: turn.reply }));
      }
      tools.forEach((tool, j) => {
        const ask = window.GAHOutput.askUserPayload(tool.name, tool.args, tool.data);
        if (!ask?.question || (tool.status === 'done' && !tool.ok)) return;
        hasSpeech = true;
        parts.push(h(Markdown, { key: `ask-${i}-${j}`, text: ask.question }));
        if (!failed && last && turn === final && ask.candidates?.length) {
          parts.push(h('div', { key: `options-${i}-${j}`, className: 'ask-candidates' }, ask.candidates.map((option, k) =>
            h('button', { key: k, type: 'button', className: 'ask-candidate', onClick: () => host.emit('draft', option) }, option))));
        }
      });
      steers.forEach((note, index) => { if (note.turn === turn.turn) addSteer(note, index); });
    });
    steers.forEach((note, index) => { if (!turns.some(turn => turn.turn === note.turn)) addSteer(note, index); });
    if (!running && !hasSpeech && turns.length) {
      // Fallback when a finished turn emitted text alongside a tool call instead of a separate reply turn.
      const fallbackTurn = [...turns].reverse().find(turn => turn.reply?.trim());
      if (fallbackTurn) {
        hasSpeech = true;
        parts.push(h(Markdown, { key: 'reply-fallback', text: fallbackTurn.reply }));
      }
    }
    if (!turns.length && !running && message.text?.trim()) {
      hasSpeech = true;
      parts.push(h(Markdown, { key: 'legacy', text: message.text }));
    }
    const promptText = last ? findPrompt(state.messages || [], message) : '';
    const refreshNow = async () => {
      setRecovery(prev => ({ ...prev, checking: true, error: '' }));
      try {
        await host.refresh();
        const snap = host.getSnapshot().state;
        const still = !!snap.running && (!message.run_id || snap.run_id === message.run_id);
        setRecovery(prev => ({ ...prev, stalled: still, error: '', checking: false }));
      } catch (err) {
        setRecovery(prev => ({ ...prev, error: String(err?.message || err), checking: false }));
      }
    };
    const retryNow = async abortFirst => {
      if (!promptText || recovery.retrying) return;
      setRecovery(prev => ({ ...prev, retrying: true, error: '' }));
      try {
        const sid = host.getSnapshot().state.session_id || manager;
        if (abortFirst && host.getSnapshot().state.running) {
          await api.host.post('/api/abort', { run_id: host.getSnapshot().state.run_id || message.run_id, session_id: sid });
          for (let i = 0; i < 30; i++) {
            await host.refresh().catch(() => {});
            if (!host.getSnapshot().state.running) break;
            await new Promise(resolve => setTimeout(resolve, 100));
          }
        }
        await api.host.post('/api/run', { task: promptText, session_id: sid });
        if (!host.getSnapshot().connected) await host.refresh().catch(() => {});
      } catch (err) {
        api.notice(String(err?.message || err));
        host.emit('draft', promptText);
      } finally {
        setRecovery(prev => ({ ...prev, retrying: false }));
      }
    };
    const retryBtn = (abortFirst, label) => promptText
      ? h('button', { key: abortFirst ? 'stop-retry' : 'retry', type: 'button', className: 'gah-manager-action', disabled: recovery.retrying, onClick: () => retryNow(abortFirst) }, label)
      : null;
    const refreshBtn = () => h('button', { key: 'refresh', type: 'button', className: 'gah-manager-action', disabled: recovery.checking, onClick: refreshNow },
      recovery.checking ? T('刷新中…', 'Refreshing…') : T('刷新状态', 'Refresh'));
    const emptyFinished = !running && !failed && message.status !== 'interrupted' && !hasSpeech && last;
    if (failed) {
      parts.push(h('div', { key: 'status', className: `status ${message.status}` },
        h('span', null, message.error || (message.status === 'aborted' ? T('已停止', 'Stopped') : T('回复失败', 'Reply failed'))),
        last && !state.running ? retryBtn(false, T('重试', 'Retry')) : null));
    }
    if (message.status === 'interrupted') {
      parts.push(h('div', { key: 'interrupted', className: 'status' },
        h('span', null, T('回复已中断', 'Reply interrupted')),
        last && !state.running ? retryBtn(false, T('重试', 'Retry')) : null));
    }
    if (emptyFinished) {
      parts.push(h('div', { key: 'empty-reply', className: 'status error' },
        h('span', null, T('总管未返回可显示的回复', 'No reply received from the manager')),
        !state.running ? retryBtn(false, T('重试', 'Retry')) : null));
    }
    const finalTurnNo = final?.turn ?? 0;
    const finalSpeaking = !!final?.reply?.trim() && !(final.tools || []).length
      && !steers.some(note => (typeof note.turn === 'number' ? note.turn : Infinity) >= finalTurnNo);
    if (running && last) {
      if (!connected) {
        parts.push(h('div', { key: 'disconnected', className: 'gah-manager-pending warn', role: 'status' },
          h('span', null, T('与服务端的连接已断开，正在重连…', 'Connection lost, reconnecting…') + (recovery.error ? ` (${recovery.error})` : '')),
          refreshBtn()));
      } else if (recovery.stalled) {
        parts.push(h('div', { key: 'stalled', className: 'gah-manager-pending warn', role: 'status' },
          h('span', null, T('总管长时间未响应，可能已卡住或网络中断。', 'No response from the manager for a while. It may be stalled or disconnected.') + (recovery.error ? ` (${recovery.error})` : '')),
          refreshBtn(), retryBtn(true, T('停止并重试', 'Stop & Retry'))));
      } else if (!finalSpeaking) {
        parts.push(h('div', { key: 'pending', className: 'gah-manager-pending', role: 'status' }, pendingLabel(turns)));
      }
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
      const entries = data.attention || [];
      const needs = entries.filter(entry => entry.needs_user);
      const badge = waiting + needs.length;
      launch.textContent = launchLabel() + (badge ? ` · ${badge}` : '');
      heading.textContent = `${T('委托任务', 'Assignments')} · ${data.items.length}` + (waiting ? ` · ${waiting} ${T('项等你决定', 'need a decision')}` : '')
        + (needs.length ? ` · ${needs.length} ${T('个会话需要你处理', 'sessions need you')}` : '');
      attention.replaceChildren();
      group(T('需要你处理', 'Needs you'), needs, 'warn');
      group(T('系统自行推进', 'Running on its own'), entries.filter(entry => !entry.needs_user), '');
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
