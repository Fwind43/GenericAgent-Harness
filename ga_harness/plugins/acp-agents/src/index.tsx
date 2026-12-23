import { useEffect, useState, type KeyboardEvent, type ReactNode } from 'react';
import { T, defineReact, errorText, host, useHostMeta, PluginSlot, type PluginAPI } from '@gah/sdk';

// ACP agents in the composer, the way codeg does it — no separate "direct chat" switch:
//  * the native model menu has an "ACP channels" group below the models: one row per agent
//    (Claude Code, Codex, Antigravity…) that expands to its models and effort; picking a model makes
//    this session reply through that agent, and the picker position then shows the agent, its model and effort;
//  * typing "@agent[:model] task" sends a single message to that agent without rebinding the
//    session (the backend keeps one ACP conversation per session and agent);
//  * the Conductor dispatches to agents with the model "acp:<agent>[:<model>]".

interface Binding { agent: string; enabled: boolean; acp_session?: string; model?: string; effort?: string; default_agent?: string }
interface Agent { id: string; name: string; available: boolean; command?: string }
interface Choice { value: string; name: string }
interface Option { id: string; current?: string; label?: string; options: Choice[] }
interface Options { model?: Option; effort?: Option; stale?: boolean }

// One agent list per page (refreshed on demand) and a change signal so the model menu and the
// picker position stay in sync after either of them rebinds the session.
let agentList: Promise<Agent[]> | null = null;
function loadAgents(api: PluginAPI, refresh = false): Promise<Agent[]> {
  if (!agentList || refresh) {
    agentList = api.get('agents').then(data => (data as { items?: Agent[] }).items || []);
    agentList.catch(() => { agentList = null; });
  }
  return agentList;
}
function useAgents(api: PluginAPI, retry = 0): Agent[] {
  const [agents, setAgents] = useState<Agent[]>([]);
  useEffect(() => {
    let current = true;
    loadAgents(api, retry > 0).then(items => { if (current) setAgents(items); })
      .catch(err => { if (current) api.notice(errorText(err)); });
    return () => { current = false; };
  }, [api, retry]);
  return agents;
}
const bindings = new EventTarget();
function announce(sid: string, binding: Binding) {
  bindings.dispatchEvent(new CustomEvent('change', { detail: { sid, binding } }));
}
async function bind(api: PluginAPI, sid: string, changes: Partial<Binding>): Promise<Binding> {
  const binding = await api.post('direct', { session_id: sid, ...changes }) as Binding;
  announce(sid, binding);
  return binding;
}

// Model/effort options per agent. Reading them starts the agent once (the backend caches for an
// hour), so the page keeps the result too: the menu and the picker position share it.
const optionRequests = new Map<string, Promise<Options>>();
const optionData = new Map<string, Options>();
function loadOptions(api: PluginAPI, agent: string, refresh = false): Promise<Options> {
  let request = optionRequests.get(agent);
  if (!request || refresh) {
    request = api.get(`options?agent=${encodeURIComponent(agent)}${refresh ? '&refresh=1' : ''}`)
      .then(data => { optionData.set(agent, data as Options); return data as Options; });
    request.catch(() => { if (optionRequests.get(agent) === request) optionRequests.delete(agent); });
    optionRequests.set(agent, request);
  }
  return request;
}

function OptionSelect({ option, value, label, disabled, onChange }:
  { option?: Option; value?: string; label: string; disabled: boolean; onChange: (value: string) => void }) {
  if (!option?.options?.length) return null;
  const choices = value && !option.options.some(o => o.value === value)
    ? [{ value, name: value }, ...option.options] : option.options;
  const current = option.current && (option.options.find(o => o.value === option.current)?.name || option.current);
  return (
    <select className="acp-select" value={value || ''} disabled={disabled} aria-label={label} title={label}
      onChange={event => onChange(event.target.value)}>
      <option value="">{current ? T('默认：', 'Default: ') + current : label}</option>
      {choices.map(o => <option key={o.value} value={o.value}>{o.name}</option>)}
    </select>
  );
}

function AgentOptions({ api, binding, disabled, save }:
  { api: PluginAPI; binding: Binding; disabled: boolean; save: (changes: Partial<Binding>) => void }) {
  const [options, setOptions] = useState<Options | null>(null);
  const [error, setError] = useState('');
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    let current = true;
    setOptions(null);
    setError('');
    loadOptions(api, binding.agent, retry > 0)
      .then(data => { if (current) setOptions(data); })
      .catch(err => { if (current) setError(errorText(err)); });
    return () => { current = false; };
  }, [api, binding.agent, retry]);
  const loading = !options && !error;
  const refresh = T('刷新模型与强度选项', 'Refresh model and effort options');
  return (
    <>
      <OptionSelect option={options?.model} value={binding.model} disabled={disabled || loading}
        label={T('Agent 模型', 'Agent model')} onChange={model => save({ model })} />
      <OptionSelect option={options?.effort} value={binding.effort} disabled={disabled || loading}
        label={T('推理强度', 'Reasoning effort')} onChange={effort => save({ effort })} />
      <button type="button" className="acp-refresh" disabled={disabled || loading} onClick={() => setRetry(n => n + 1)}
        title={error || refresh} aria-label={refresh}>
        {loading ? '…' : error ? T('重试', 'Retry') : '↻'}
      </button>
      {error ? <span className="acp-error" role="status" title={error}>{T('选项读取失败', 'Could not load options')}</span> : null}
    </>
  );
}

/** Picker position: the native picker until an agent is bound, then agent + its model/effort. */
function BoundPicker({ api, sid, running, children }: { api: PluginAPI; sid: string; running: boolean; children?: ReactNode }) {
  const [binding, setBinding] = useState<Binding | null>(null);
  const [busy, setBusy] = useState(false);
  const agents = useAgents(api);
  useEffect(() => {
    let current = true;
    api.get(`direct?session_id=${encodeURIComponent(sid)}`)
      .then(data => { if (current) setBinding(data as Binding); })
      .catch(() => { if (current) setBinding(null); });
    return () => { current = false; };
  }, [api, sid, running]);
  useEffect(() => {
    const listen = (event: Event) => {
      const { sid: changed, binding: next } = (event as CustomEvent<{ sid: string; binding: Binding }>).detail;
      if (changed === sid) setBinding(next);
    };
    bindings.addEventListener('change', listen);
    return () => bindings.removeEventListener('change', listen);
  }, [sid]);
  if (!binding?.enabled || !binding.agent) return <>{children}</>;
  async function save(changes: Partial<Binding>) {
    if (busy || running) return;
    setBusy(true);
    try { await bind(api, sid, changes); }
    catch (err) { api.notice(errorText(err)); }
    finally { setBusy(false); }
  }
  const disabled = busy || running;
  const known = agents.some(a => a.id === binding.agent);
  return (
    <span className="acp-controls">
      <select className="acp-agent active" value={binding.agent} disabled={disabled}
        aria-label={T('回复者', 'Replies with')}
        title={T('由该 ACP Agent 回复；选 GAH 切回模型，Agent 对话会保留', 'This ACP agent replies; pick GAH to switch back — its conversation is kept')}
        onChange={event => save({ agent: event.target.value })}>
        <option value="">GAH</option>
        {known ? null : <option value={binding.agent}>{binding.agent}</option>}
        {agents.map(a => <option key={a.id} value={a.id} disabled={!a.available}>{a.name}</option>)}
      </select>
      <AgentOptions api={api} binding={binding} disabled={disabled} save={save} />
    </span>
  );
}

function AcpPicker({ api, children }: { api: PluginAPI; children?: ReactNode }) {
  const { state } = useHostMeta();
  return state.session_id
    ? <BoundPicker key={state.session_id} api={api} sid={state.session_id} running={!!state.running}>{children}</BoundPicker>
    : <>{children}</>;
}

// Small monogram per channel; colours live in client.css (.acp-icon-<id>).
const ICONS: Record<string, string> = { claude: 'C', codex: 'X', agy: 'A', opencode: 'O', gemini: 'G', kiro: 'K' };
function AgentIcon({ agent }: { agent: Agent }) {
  return <span className={`acp-icon acp-icon-${agent.id}`} aria-hidden="true">{ICONS[agent.id] || agent.name.slice(0, 1).toUpperCase()}</span>;
}
const nameOf = (option: Option | undefined, value: string | undefined) =>
  (value && option?.options.find(o => o.value === value)?.name) || value || '';
const matchText = (q: string, ...texts: (string | undefined)[]) => !q || texts.some(s => !!s && s.toLowerCase().includes(q));

/** One channel (agent) in the model menu: a row that expands to its models and effort levels. */
function Channel({ api, agent, open, toggle, bound, locked, q, pick, setEffortNow }: {
  api: PluginAPI; agent: Agent; open: boolean; toggle: () => void; bound: Binding | null; locked: boolean; q: string;
  pick: (agent: string, model: string, effort: string) => void; setEffortNow: (effort: string) => void;
}) {
  const isBound = !!bound?.enabled && bound.agent === agent.id;
  const [options, setOptions] = useState<Options | null>(optionData.get(agent.id) || null);
  const [error, setError] = useState('');
  const [retry, setRetry] = useState(0);
  const [effort, setEffort] = useState(isBound ? bound?.effort || '' : '');
  useEffect(() => {
    if (!open || !agent.available) return;
    let current = true;
    if (retry) setOptions(null);
    setError('');
    loadOptions(api, agent.id, retry > 0)
      .then(data => { if (current) setOptions(data); })
      .catch(err => { if (current) setError(errorText(err)); });
    return () => { current = false; };
  }, [api, agent.id, agent.available, open, retry]);
  const loading = open && agent.available && !options && !error;
  const status = !agent.available ? T('未安装', 'not installed')
    : isBound ? T('使用中', 'in use') + (bound?.model ? ' · ' + nameOf(options?.model, bound.model) : '')
      : '@' + agent.id;
  const models = options?.model?.options || [];
  const shownModels = matchText(q, agent.id, agent.name) ? models : models.filter(m => matchText(q, m.value, m.name));
  const defaultName = nameOf(options?.model, options?.model?.current);
  const efforts = options?.effort?.options || [];
  const chooseEffort = (value: string) => {
    setEffort(value);
    if (isBound) setEffortNow(value);
  };
  const currentModel = isBound ? bound?.model || '' : null;
  return (
    <div className={`acp-channel${open ? ' open' : ''}${isBound ? ' bound' : ''}`} data-agent-id={agent.id}>
      <button type="button" className="gah-picker-option acp-channel-row" aria-expanded={open}
        disabled={!agent.available}
        title={agent.available ? (agent.command || '') + T('\n也可在消息开头写 @', '\nOr start a message with @') + agent.id
          : T('未找到命令：', 'Command not found: ') + (agent.command || '').split(' ')[0]}
        onClick={toggle}>
        <AgentIcon agent={agent} />
        <span className="acp-channel-name">{agent.name}</span>
        <small className="acp-channel-status">{status}</small>
        {agent.available ? <span className="acp-caret" aria-hidden="true"><svg viewBox="0 0 16 16" width="14" height="14"><path d="M6 3.5 10.5 8 6 12.5" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" /></svg></span> : null}
      </button>
      {open ? (
        <div className="acp-channel-body">
          {loading ? <div className="acp-channel-note">{T('正在读取模型…（首次需要启动该 Agent）', 'Loading models… (starts the agent the first time)')}</div> : null}
          {error ? (
            <div className="acp-channel-note acp-error" title={error}>
              {T('读取失败：', 'Could not load: ')}{error}
              <button type="button" className="acp-link" onClick={() => setRetry(n => n + 1)}>{T('重试', 'Retry')}</button>
            </div>
          ) : null}
          {options && efforts.length ? (
            <div className="acp-efforts" role="group" aria-label={T('推理强度', 'Reasoning effort')}>
              <span className="acp-efforts-label">{T('强度', 'Effort')}</span>
              {[{ value: '', name: T('默认', 'Default') }, ...efforts].map(o => (
                <button type="button" key={o.value || '_'} className={`acp-chip${effort === o.value ? ' active' : ''}`}
                  aria-pressed={effort === o.value} disabled={locked}
                  title={o.value ? o.name : T('Agent 默认：', 'Agent default: ') + (nameOf(options.effort, options.effort?.current) || '—')}
                  onClick={() => chooseEffort(o.value)}>{o.name}</button>
              ))}
            </div>
          ) : null}
          {options ? (
            <div className="acp-models" role="listbox" aria-label={agent.name + T(' 模型', ' models')}>
              {matchText(q, agent.id, agent.name) ? (
                <button type="button" role="option" aria-selected={currentModel === ''}
                  className={`gah-picker-option acp-model${currentModel === '' ? ' active' : ''}`} disabled={locked}
                  onClick={() => pick(agent.id, '', effort)}>
                  <span>{T('跟随 Agent 默认', 'Agent default')}</span>
                  {defaultName ? <small>{defaultName}</small> : null}
                </button>
              ) : null}
              {shownModels.map(m => (
                <button type="button" role="option" key={m.value} aria-selected={currentModel === m.value}
                  className={`gah-picker-option acp-model${currentModel === m.value ? ' active' : ''}`} disabled={locked}
                  title={m.value} onClick={() => pick(agent.id, m.value, effort)}>
                  <span>{m.name}</span>
                  {m.name !== m.value ? <small>{m.value}</small> : null}
                </button>
              ))}
              {!models.length ? <div className="acp-channel-note">{T('该 Agent 未提供模型列表，将使用它的默认模型。', 'This agent lists no models; its default is used.')}</div> : null}
              <button type="button" className="acp-link acp-channel-refresh" disabled={loading}
                onClick={() => setRetry(n => n + 1)}>↻ {T('刷新模型列表', 'Refresh models')}</button>
            </div>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}

/** "ACP channels" group in the native model menu: one row per agent, expanded to pick model + effort. */
function AgentMenu({ api, close, query }: { api: PluginAPI; close?: () => void; query?: unknown }) {
  const { state } = useHostMeta();
  const [retry, setRetry] = useState(0);
  const [busy, setBusy] = useState(false);
  const [bound, setBound] = useState<Binding | null>(null);
  const [openId, setOpenId] = useState<string | null>(null);
  const agents = useAgents(api, retry);
  const sid = state.session_id;
  useEffect(() => {
    if (!sid) return;
    let current = true;
    api.get(`direct?session_id=${encodeURIComponent(sid)}`)
      .then(data => {
        if (!current) return;
        const b = data as Binding;
        setBound(b);
        if (b.enabled && b.agent) setOpenId(id => id ?? b.agent);
      })
      .catch(() => { if (current) setBound(null); });
    const listen = (event: Event) => {
      const { sid: changed, binding } = (event as CustomEvent<{ sid: string; binding: Binding }>).detail;
      if (changed === sid) setBound(binding);
    };
    bindings.addEventListener('change', listen);
    return () => { current = false; bindings.removeEventListener('change', listen); };
  }, [api, sid]);
  const q = typeof query === 'string' ? query.trim().toLowerCase() : '';
  const shown = agents.filter(a => matchText(q, a.id, a.name)
    || (optionData.get(a.id)?.model?.options || []).some(m => matchText(q, m.value, m.name)));
  if (!sid) return null;
  if (!shown.length && q) return <p className="acp-menu-empty">{T('没有匹配的 Agent 或模型', 'No matching agents or models')}</p>;
  const locked = busy || !!state.running;
  async function save(changes: Partial<Binding>, done?: boolean) {
    if (!sid || locked) return;
    setBusy(true);
    try { await bind(api, sid, changes); if (done) close?.(); }
    catch (err) { api.notice(errorText(err)); }
    finally { setBusy(false); }
  }
  // When filtering, open the only match so its models are visible right away.
  const autoOpen = q && shown.length === 1 ? shown[0].id : null;
  return (
    <div className="acp-menu">
      <div className="acp-menu-title">
        <span>{T('选中 Agent 后，本对话由它接管', 'Picking an agent hands this chat to it')}</span>
        <button type="button" className="acp-refresh" title={T('重新检测已安装的 Agent', 'Detect installed agents again')}
          onClick={() => setRetry(n => n + 1)}>↻</button>
      </div>
      {shown.map(a => (
        <Channel key={a.id} api={api} agent={a} q={q} bound={bound} locked={locked}
          open={(openId ?? autoOpen) === a.id}
          toggle={() => setOpenId(id => ((id ?? autoOpen) === a.id ? '' : a.id))}
          pick={(agent, model, effort) => save({ agent, model, effort }, true)}
          setEffortNow={effort => save({ effort })} />
      ))}
    </div>
  );
}

/** "@agent" completion at the start of the composer draft. */
function Mentions({ api }: { api: PluginAPI }) {
  const agents = useAgents(api);
  const [draft, setDraft] = useState('');
  const [focused, setFocused] = useState(false);
  const [active, setActive] = useState(0);
  const [dismissed, setDismissed] = useState(false);
  useEffect(() => api.onHost<string>('composer-draft', value => { setDraft(value); setActive(0); setDismissed(false); }), [api]);
  useEffect(() => api.onHost<boolean>('composer-focus', setFocused), [api]);
  const match = /^\s*@([a-z0-9_-]*)$/i.exec(draft);
  const q = match ? match[1].toLowerCase() : '';
  const items = match && focused && !dismissed
    ? agents.filter(a => a.available && (a.id.startsWith(q) || a.name.toLowerCase().startsWith(q))) : [];
  const selected = Math.min(active, Math.max(items.length - 1, 0));
  const pick = (index: number) => { const item = items[index]; if (item) host.emit('draft', `@${item.id} `); };
  useEffect(() => api.onHost<KeyboardEvent<HTMLTextAreaElement>>('composer-key', event => {
    if (!items.length || event.nativeEvent.isComposing || event.nativeEvent.keyCode === 229) return;
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') setActive((selected + (event.key === 'ArrowDown' ? 1 : items.length - 1)) % items.length);
    else if (event.key === 'Tab' || (event.key === 'Enter' && !event.shiftKey)) pick(selected);
    else if (event.key === 'Escape') setDismissed(true);
    else return;
    event.preventDefault(); event.stopPropagation();
  }), [api, items, selected]);
  return (
    <PluginSlot api={api} name="composer-top">
      <div className="acp-mention-anchor">
        {items.length ? (
          <div className="acp-mention" role="listbox" aria-label={T('ACP Agent', 'ACP agents')}>
            {items.map((a, index) => (
              <div key={a.id} className={'acp-mention-item' + (index === selected ? ' active' : '')} role="option"
                aria-selected={index === selected} onMouseDown={event => { event.preventDefault(); pick(index); }}>
                <span>@{a.id}</span>
                <small>{a.name}{T(' · 本条消息交给它', ' · sends this message to it')}</small>
              </div>
            ))}
          </div>
        ) : null}
      </div>
    </PluginSlot>
  );
}

function Panel({ api }: { api: PluginAPI }) { return <Mentions api={api} />; }
Panel.setup = (api: PluginAPI) => {
  try {
    api.slots.wrap('web-models/picker', ({ children }: { children?: ReactNode }) => <AcpPicker api={api}>{children}</AcpPicker>);
    api.slots.add('web-models/picker-menu', (props: Record<string, unknown>) =>
      <AgentMenu api={api} close={typeof props.close === 'function' ? props.close as () => void : undefined} query={props.query} />);
  } catch {
    api.notice(T('ACP Agent 需要更新 GAH 前端（缺少 web-models/picker 插槽）。',
      'Update the GAH frontend to use ACP agents (web-models/picker slots required).'));
  }
};

defineReact('acp-agents', Panel);
