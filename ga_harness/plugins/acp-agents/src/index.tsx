import { useEffect, useState, type ReactNode } from 'react';
import { T, defineReact, errorText, useHost, type PluginAPI } from '@gah/sdk';

// Composer controls for ACP direct chat. Wraps the native model picker: with no agent bound
// the native picker renders unchanged; with an agent bound the session replies through it and
// the picker position shows the agent, its model and its effort (when the agent offers them).

interface Binding { agent: string; enabled: boolean; acp_session?: string; model?: string; effort?: string; default_agent?: string }
interface Agent { id: string; name: string; available: boolean; command?: string }
interface Choice { value: string; name: string }
interface Option { id: string; current?: string; label?: string; options: Choice[] }
interface Options { model?: Option; effort?: Option; stale?: boolean }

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

function DirectSwitch({ api, sid, running, children }: { api: PluginAPI; sid: string; running: boolean; children?: ReactNode }) {
  const [binding, setBinding] = useState<Binding | null>(null);
  const [agents, setAgents] = useState<Agent[]>([]);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    let current = true;
    api.get(`direct?session_id=${encodeURIComponent(sid)}`)
      .then(data => { if (current) { setBinding(data as Binding); setFailed(false); } })
      .catch(() => { if (current) setFailed(true); });
    return () => { current = false; };
  }, [api, sid, running, retry]);
  useEffect(() => {
    let current = true;
    api.get('agents')
      .then(data => { if (current) setAgents((data as { items?: Agent[] }).items || []); })
      .catch(err => { if (current) api.notice(errorText(err)); });
    return () => { current = false; };
  }, [api, retry]);
  async function save(changes: Partial<Binding>) {
    if (!binding || failed || busy || running) return;
    setBusy(true);
    try { setBinding(await api.post('direct', { session_id: sid, ...changes }) as Binding); }
    catch (err) { api.notice(errorText(err)); }
    finally { setBusy(false); }
  }
  if (failed || !binding) {
    return (
      <span className="acp-controls">
        <button type="button" className="acp-agent" disabled={!failed} onClick={() => setRetry(n => n + 1)}>
          {failed ? T('重读 ACP 状态', 'Reload ACP state') : T('读取中…', 'Loading…')}
        </button>
        {children}
      </span>
    );
  }
  const enabled = binding.enabled && !!binding.agent;
  const disabled = busy || running;
  const known = agents.some(a => a.id === binding.agent);
  return (
    <span className="acp-controls">
      <select className={'acp-agent' + (enabled ? ' active' : '')} value={enabled ? binding.agent : ''} disabled={disabled}
        aria-label={T('回复者', 'Replies with')}
        title={enabled ? T('由该 ACP Agent 回复；切回 GAH 保留其对话', 'This ACP agent replies; switching to GAH keeps its conversation')
          : T('选择一个 ACP Agent 直接回复', 'Pick an ACP agent to reply directly')}
        onChange={event => save({ agent: event.target.value })}>
        <option value="">GAH</option>
        {enabled && !known ? <option value={binding.agent}>{binding.agent}</option> : null}
        {agents.map(a => (
          <option key={a.id} value={a.id} disabled={!a.available}
            title={a.available ? a.command || '' : T('未找到命令：', 'Command not found: ') + (a.command || '').split(' ')[0]}>
            {a.name}{a.available ? '' : T('（未安装）', ' (not installed)')}
          </option>
        ))}
      </select>
      {enabled ? <AgentOptions api={api} binding={binding} disabled={disabled} save={save} /> : children}
    </span>
  );
}

function AcpPicker({ api, children }: { api: PluginAPI; children?: ReactNode }) {
  const { state } = useHost();
  return state.session_id
    ? <DirectSwitch key={state.session_id} api={api} sid={state.session_id} running={!!state.running}>{children}</DirectSwitch>
    : <>{children}</>;
}

function Panel() { return null; }
Panel.setup = (api: PluginAPI) => {
  try {
    api.slots.wrap('web-models/picker', ({ children }: { children?: ReactNode }) => <AcpPicker api={api}>{children}</AcpPicker>);
  } catch {
    api.notice(T('ACP 直聊需要更新 GAH 前端（缺少 web-models/picker 插槽）。',
      'Update the GAH frontend to use ACP direct chat (web-models/picker slot required).'));
  }
};

defineReact('acp-agents', Panel);
