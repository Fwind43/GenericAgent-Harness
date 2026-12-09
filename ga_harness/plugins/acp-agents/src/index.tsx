import { useEffect, useState, type KeyboardEvent, type ReactNode } from 'react';
import { T, defineReact, errorText, host, useHost, PluginSlot, type PluginAPI } from '@gah/sdk';

// ACP agents in the composer, the way codeg does it — no separate "direct chat" switch:
//  * the native model menu lists ACP agents below the models; picking one makes this session
//    reply through that agent, and the picker position then shows the agent, its model and effort;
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
    api.get(`options?agent=${encodeURIComponent(binding.agent)}${retry ? '&refresh=1' : ''}`)
      .then(data => { if (current) setOptions(data as Options); })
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
  const { state } = useHost();
  return state.session_id
    ? <BoundPicker key={state.session_id} api={api} sid={state.session_id} running={!!state.running}>{children}</BoundPicker>
    : <>{children}</>;
}

/** Extra group in the native model menu: the ACP agents, picked like a model. */
function AgentMenu({ api, close, query }: { api: PluginAPI; close?: () => void; query?: unknown }) {
  const { state } = useHost();
  const [retry, setRetry] = useState(0);
  const [busy, setBusy] = useState(false);
  const agents = useAgents(api, retry);
  const sid = state.session_id;
  const q = typeof query === 'string' ? query.trim().toLowerCase() : '';
  const shown = agents.filter(a => !q || a.id.includes(q) || a.name.toLowerCase().includes(q));
  if (!sid || (!shown.length && q)) return null;
  async function pick(agent: Agent) {
    if (!sid || busy || state.running || !agent.available) return;
    setBusy(true);
    try { await bind(api, sid, { agent: agent.id }); close?.(); }
    catch (err) { api.notice(errorText(err)); }
    finally { setBusy(false); }
  }
  return (
    <div className="acp-menu">
      <div className="acp-menu-title">
        <span>{T('ACP Agent', 'ACP agents')}</span>
        <button type="button" className="acp-refresh" title={T('重新检测已安装的 Agent', 'Detect installed agents again')}
          onClick={() => setRetry(n => n + 1)}>↻</button>
      </div>
      {shown.map(a => (
        <button type="button" className="gah-picker-option acp-menu-item" key={a.id} data-agent-id={a.id}
          disabled={busy || !!state.running || !a.available}
          title={a.available ? (a.command || '') + T('\n也可在消息开头写 @', '\nOr start a message with @') + a.id
            : T('未找到命令：', 'Command not found: ') + (a.command || '').split(' ')[0]}
          onClick={() => pick(a)}>
          <span>{a.name}</span>
          <small>{a.available ? '@' + a.id : T('未安装', 'not installed')}</small>
        </button>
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
