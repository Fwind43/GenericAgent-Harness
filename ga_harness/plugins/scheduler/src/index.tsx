import { useCallback, useEffect, useState } from 'react';
import { type PluginAPI, type HostState, type Message, PagePanel, ProcessLog, pages, T, errorText, confirmDialog, defineReact } from '@gah/sdk';

// Scheduled-task manager page: task list with status, per-task run history, the live output
// of the task's current run, and create/edit/delete of sche_tasks/*.json.
// Data comes from the scheduler plugin routes under /api/p/scheduler/.
type Stamp = number | string | null | undefined;
type Run = { id?: string; status?: string; error?: string | null; created?: Stamp; updated?: Stamp; finished?: Stamp } | null;
type TaskBody = { schedule?: string; repeat?: string; weekdays?: number[]; enabled?: boolean; prompt?: string; max_delay_hours?: number;
  session?: string; autopilot?: boolean; title?: string; model?: string; model_key?: string; effort?: string;
  [key: string]: unknown };
type Row = { id: string; enabled: boolean; schedule?: string; repeat?: string; error?: string | null; last_run?: string | null;
  due?: boolean; reason?: string; state?: { last_trigger?: number; session_id?: string; run_id?: string; error?: string | null;
  report?: string; manual?: boolean } | null; run?: Run; runs?: number; running: boolean; task?: TaskBody };
type Listing = { tasks_dir: string; enabled: boolean; tasks: Row[]; missing_root?: boolean };
type Entry = { at: number; manual?: boolean; report?: string; session_id?: string; run_id?: string; error?: string | null;
  run?: Run; report_exists?: boolean };
type Output = { session_id: string; running: boolean; run_id?: string; message: Message | null };
type Report = { path: string; text: string; truncated: boolean };
type ModelItem = { key?: string | null; name: string; model?: string; provider?: string };
type ModelList = { items: ModelItem[]; current?: string | null; current_name?: string | null;
  default_model?: string | null; default_effort?: string | null; efforts: string[] };
// A model is identified by its mykey.py key when it has one, else by its name.
const modelId = (m: { key?: string | null; name?: string }) => m.key || m.name || '';

// What the "default" model option resolves to: the plugin's default model, else the current one.
function defaultModelLabel(models: ModelList | null | undefined) {
  const key = models?.default_model;
  if (key) {
    const m = models?.items.find(x => modelId(x) === key);
    return T('默认（插件设置：', 'Default (plugin setting: ') + (m ? m.name : key + T('，不可用', ', unavailable')) + T('）', ')');
  }
  return models?.current_name ? T('默认（当前：', 'Default (current: ') + models.current_name + T('）', ')')
    : T('默认（当前模型）', 'Default (current model)');
}

const POLL_MS = 1500;
const repeats = (): [string, string][] => [['daily', T('每天', 'Every day')], ['weekday', T('工作日（周一至周五）', 'Weekdays (Mon-Fri)')],
  ['weekly', T('每周', 'Every week')], ['monthly', T('每月', 'Every month')], ['once', T('仅一次', 'Once')]];
const units = (): [string, string][] => [['m', T('分钟', 'minutes')], ['h', T('小时', 'hours')], ['d', T('天', 'days')]];
const WEEKDAYS = (): [number, string][] => [
  [0, T('周一', 'Mon')], [1, T('周二', 'Tue')], [2, T('周三', 'Wed')],
  [3, T('周四', 'Thu')], [4, T('周五', 'Fri')], [5, T('周六', 'Sat')], [6, T('周日', 'Sun')],
];
const EVERY = /^every_(\d+)([mhd])$/;
// GA accepts "8:00"; <input type="time"> needs a zero-padded "08:00".
const padTime = (v: string) => { const m = /^(\d{1,2}):(\d{2})$/.exec(v.trim()); return m ? m[1].padStart(2, '0') + ':' + m[2] : v; };
function weekdaysLabel(days?: number[]) {
  if (!Array.isArray(days) || !days.length) return '';
  const map = new Map(WEEKDAYS());
  return days.filter(d => map.has(d)).sort((a, b) => a - b).map(d => map.get(d)!).join('、');
}
function repeatLabel(r?: string, weekdays?: number[]) {
  const fixed = repeats().find(([v]) => v === r);
  const base = fixed ? fixed[1] : (() => {
    const m = EVERY.exec(r || '');
    return m ? T('每隔 ', 'Every ') + m[1] + ' ' + units().find(([u]) => u === m[2])![1] : r || '-';
  })();
  const wd = weekdaysLabel(weekdays);
  return wd ? `${base} (${wd})` : base;
}
const q = (v: string) => encodeURIComponent(v);
const base = (p?: string) => p ? p.split(/[\\/]/).pop() : '';

function when(value: Stamp) {
  if (value === null || value === undefined || value === '') return '-';
  const n = typeof value === 'number' ? value : Number(value);
  const date = Number.isFinite(n) ? new Date(n < 1e12 ? n * 1000 : n) : new Date(String(value));
  return Number.isNaN(date.getTime()) ? String(value) : date.toLocaleString();
}

const DONE = new Set(['done', 'completed', 'finished', 'success', 'succeeded']);
function statusOf(run: Run | undefined, running: boolean, error?: string | null) {
  if (running) return { cls: 'running', text: T('运行中', 'Running') };
  if (error) return { cls: 'error', text: T('启动失败', 'Failed to start') };
  const s = run?.status;
  if (!s) return { cls: 'idle', text: '-' };
  if (DONE.has(s)) return { cls: 'ok', text: T('完成', 'Done') };
  if (/error|fail/.test(s)) return { cls: 'error', text: T('出错', 'Error') };
  if (/cancel|abort|interrupt/.test(s)) return { cls: 'warn', text: T('已中止', 'Stopped') };
  if (s === 'running' || s === 'cancelling') return { cls: 'running', text: T('运行中', 'Running') };
  return { cls: 'idle', text: s };
}

function Badge({ run, running, error }: { run?: Run; running: boolean; error?: string | null }) {
  const s = statusOf(run, running, error);
  return <span className={'gah-sched-badge ' + s.cls} title={error || run?.error || run?.status || ''}>{s.text}</span>;
}

function useOpenChat(api: PluginAPI, setError: (e: string) => void) {
  return async (id?: string) => {
    if (!id) return;
    try { const next = await api.host.post<HostState>('/api/sessions', { action: 'select', id }); api.setState(next, true); pages.home(); }
    catch (e) { setError(errorText(e)); }
  };
}

function LiveOutput({ api, id, sessionId }: { api: PluginAPI; id: string; sessionId?: string }) {
  const [data, setData] = useState<Output | null>(null);
  const [error, setError] = useState('');
  useEffect(() => {
    let alive = true, timer = 0;
    const tick = () => {
      const sid = sessionId ? `&session_id=${q(sessionId)}` : '';
      api.get<Output>(`output?id=${q(id)}${sid}`).then(d => {
        if (!alive) return;
        setData(d); setError('');
        if (d.running) timer = window.setTimeout(tick, POLL_MS);
      }, e => { if (alive) setError(errorText(e)); });
    };
    tick();
    return () => { alive = false; clearTimeout(timer); };
  }, [api, id, sessionId]);
  if (error) return <div className="gah-sched-empty">{error}</div>;
  if (!data) return <div className="gah-sched-empty">{T('加载中…', 'Loading…')}</div>;
  return <div className="gah-sched-output">
    <div className="gah-sched-output-head">{data.running
      ? <><i className="gah-sched-dot" />{T('正在输出（每 1.5 秒刷新）', 'Streaming (refreshes every 1.5s)')}</>
      : T('最近一次回复', 'Latest reply')}</div>
    {data.message ? <ProcessLog message={data.message} /> : <div className="gah-sched-empty">{T('还没有输出。', 'No output yet.')}</div>}
    {data.message?.text && <pre className="gah-sched-text">{data.message.text}</pre>}
  </div>;
}

function ReportView({ api, path }: { api: PluginAPI; path: string }) {
  const [data, setData] = useState<Report | null>(null);
  const [error, setError] = useState('');
  useEffect(() => { setData(null); setError(''); api.get<Report>(`report?path=${q(path)}`).then(setData, e => setError(errorText(e))); }, [api, path]);
  if (error) return <div className="gah-sched-empty">{error}</div>;
  if (!data) return <div className="gah-sched-empty">{T('加载中…', 'Loading…')}</div>;
  return <div className="gah-sched-report">
    <div className="gah-sched-muted">{data.path}{data.truncated ? T('（已截断）', ' (truncated)') : ''}</div>
    <pre className="gah-sched-text">{data.text}</pre>
  </div>;
}

function History({ api, row, onOpen }: { api: PluginAPI; row: Row; onOpen: (sid?: string) => void }) {
  const [items, setItems] = useState<Entry[] | null>(null);
  const [error, setError] = useState('');
  const [view, setView] = useState<{ kind: 'output' | 'report'; at: number; entry: Entry } | null>(null);
  useEffect(() => {
    api.get<{ history: Entry[] }>(`history?id=${q(row.id)}`).then(d => { setItems(d.history); setError(''); }, e => setError(errorText(e)));
  }, [api, row.id, row.state?.last_trigger, row.run?.status, row.running]);
  if (error) return <div className="gah-sched-empty">{error}</div>;
  if (!items) return <div className="gah-sched-empty">{T('加载中…', 'Loading…')}</div>;
  if (!items.length) return <div className="gah-sched-empty">{T('插件还没有触发过这个任务。', 'The plugin has not run this task yet.')}</div>;
  return <>
    <table className="gah-sched-table"><thead><tr>
      <th>{T('触发时间', 'Triggered')}</th><th>{T('方式', 'How')}</th><th>{T('状态', 'Status')}</th><th>{T('结束', 'Finished')}</th><th />
    </tr></thead><tbody>{items.map((e, i) => {
      const live = i === 0 && row.running;
      const end = e.run?.finished || (e.run?.status && !live && e.run.status !== 'running' ? e.run.updated : undefined);
      return <tr key={`${e.at}-${i}`} className={view?.at === e.at ? 'picked' : ''}>
        <td>{when(e.at)}</td>
        <td>{e.manual ? T('手动', 'Manual') : T('定时', 'Scheduled')}</td>
        <td><Badge run={e.run} running={live} error={e.error} />{e.error && <span className="gah-sched-muted"> {e.error}</span>}</td>
        <td>{when(end)}</td>
        <td className="gah-sched-actions">
          {e.session_id && <button type="button" onClick={() => setView({ kind: 'output', at: e.at, entry: e })}>{T('输出', 'Output')}</button>}
          {e.report_exists && e.report && <button type="button" onClick={() => setView({ kind: 'report', at: e.at, entry: e })}>{T('报告', 'Report')}</button>}
          {e.session_id && <button type="button" onClick={() => onOpen(e.session_id)}>{T('打开会话', 'Open chat')}</button>}
        </td>
      </tr>;
    })}</tbody></table>
    {view && <div className="gah-sched-viewer">
      <div className="gah-sched-viewer-bar">
        <b>{view.kind === 'output' ? `${T('运行输出', 'Run output')} · ${when(view.at)}` : base(view.entry.report)}</b>
        <button type="button" onClick={() => setView(null)}>{T('关闭', 'Close')}</button>
      </div>
      {view.kind === 'output'
        ? <LiveOutput key={view.at} api={api} id={row.id} sessionId={view.entry.session_id} />
        : <ReportView api={api} path={view.entry.report || ''} />}
    </div>}
  </>;
}

function RepeatField({ value, onChange }: { value: string; onChange: (v: string) => void }) {
  const every = EVERY.exec(value);
  const known = repeats().some(([v]) => v === value);
  const mode = known ? value : every ? 'every' : 'custom';
  const pick = (m: string) => onChange(m === 'every' ? (every ? value : 'every_2h') : m === 'custom' ? value : m);
  return <label><span>{T('重复', 'Repeat')}</span>
    <select value={mode} onChange={e => pick(e.target.value)}>
      {repeats().map(([v, l]) => <option key={v} value={v}>{l}</option>)}
      <option value="every">{T('每隔…', 'Every…')}</option>
      {mode === 'custom' && <option value="custom">{value || T('（空）', '(empty)')}</option>}
    </select>
    {every && <span className="gah-sched-every">
      <input type="number" min={1} step={1} required value={every[1]} aria-label={T('间隔', 'Interval')}
        onChange={e => onChange('every_' + Math.max(1, Math.floor(Number(e.target.value) || 1)) + every[2])} />
      <select value={every[2]} aria-label={T('单位', 'Unit')} onChange={e => onChange('every_' + every[1] + e.target.value)}>
        {units().map(([u, l]) => <option key={u} value={u}>{l}</option>)}
      </select></span>}
  </label>;
}

type Draft = { id: string; schedule: string; repeat: string; weekdays: number[]; enabled: boolean; prompt: string; max_delay_hours: string;
  session: string; autopilot: string; title: string; model: string; effort: string };

function toDraft(row?: Row): Draft {
  const t = row?.task || {};
  const weekdays = Array.isArray(t.weekdays)
    ? [...new Set(t.weekdays.filter((d): d is number => Number.isInteger(d) && d >= 0 && d <= 6))].sort((a, b) => a - b)
    : [];
  return { id: row?.id || '', schedule: padTime(t.schedule || '08:00'), repeat: t.repeat || 'daily', weekdays, enabled: row ? t.enabled === true : false,
    prompt: t.prompt || '', max_delay_hours: t.max_delay_hours == null ? '' : String(t.max_delay_hours),
    session: t.session || '', autopilot: t.autopilot === true ? 'on' : t.autopilot === false ? 'off' : '', title: t.title || '',
    model: t.model_key || t.model || '', effort: t.effort || '' };
}

function Editor({ api, row, onDone, onCancel }: { api: PluginAPI; row?: Row; onDone: (id: string) => void; onCancel: () => void }) {
  const [d, setD] = useState<Draft>(() => toDraft(row));
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [models, setModels] = useState<ModelList | null>(null);
  useEffect(() => { api.get<ModelList>('models').then(setModels, () => setModels({ items: [], efforts: [] })); }, [api]);
  const set = <K extends keyof Draft>(k: K, v: Draft[K]) => setD(prev => ({ ...prev, [k]: v }));
  const submit = async (ev: { preventDefault(): void }) => {
    ev.preventDefault();
    // Keep keys the form does not know about (GA task files may carry extras).
    const task: TaskBody = { ...(row?.task || {}), schedule: d.schedule.trim(), repeat: d.repeat.trim(), enabled: d.enabled, prompt: d.prompt };
    delete task.max_delay_hours; delete task.session; delete task.autopilot; delete task.title;
    delete task.model; delete task.model_key; delete task.effort; delete task.weekdays;
    if (d.repeat === 'weekly' && d.weekdays.length) task.weekdays = [...d.weekdays].sort((a, b) => a - b);
    if (d.max_delay_hours.trim()) task.max_delay_hours = Number(d.max_delay_hours);
    if (d.session) task.session = d.session;
    if (d.autopilot) task.autopilot = d.autopilot === 'on';
    if (d.title.trim()) task.title = d.title.trim();
    if (d.model) {
      const item = models?.items.find(m => modelId(m) === d.model);
      if (item) { task.model = item.name; if (item.key) task.model_key = item.key; }
      else {   // not in the current catalog: keep what the task file had
        const t = row?.task || {};
        if (t.model) task.model = t.model;
        if (t.model_key) task.model_key = t.model_key;
        if (!t.model && !t.model_key) task.model = d.model;
      }
    }
    if (d.effort) task.effort = d.effort;
    setBusy(true); setError('');
    try { const r = await api.post<{ id?: string }>('save', { id: d.id.trim(), original: row?.id, task }); onDone(r.id || d.id.trim()); }
    catch (e) { setError(errorText(e)); }
    finally { setBusy(false); }
  };
  return <form className="gah-sched-form" onSubmit={submit}>
    <h3>{row ? T('编辑任务', 'Edit task') : T('新建任务', 'New task')}</h3>
    <label><span>{T('任务 ID（文件名）', 'Task ID (file name)')}</span>
      <input value={d.id} required maxLength={80} onChange={e => set('id', e.target.value)} /></label>
    <div className="gah-sched-grid">
      <label><span>{T('时间', 'Time')}</span>
        <input type="time" value={d.schedule} required onChange={e => set('schedule', e.target.value)} /></label>
      <RepeatField value={d.repeat} onChange={v => set('repeat', v)} />
      {d.repeat === 'weekly' && <div className="gah-sched-weekdays-field">
        <span>{T('星期几（可多选，留空则按 7 天周期）', 'Days of week (optional; empty = every 7 days)')}</span>
        <div className="gah-sched-weekdays">
          {WEEKDAYS().map(([num, label]) => {
            const on = d.weekdays.includes(num);
            return <button key={num} type="button" className={on ? 'active' : ''} aria-pressed={on}
              onClick={() => set('weekdays', on ? d.weekdays.filter(x => x !== num) : [...d.weekdays, num].sort((a, b) => a - b))}>{label}</button>;
          })}
        </div>
      </div>}
      <label><span>{T('最大延迟（小时，可空）', 'Max delay (hours, optional)')}</span>
        <input type="number" min={0} step="any" value={d.max_delay_hours} onChange={e => set('max_delay_hours', e.target.value)} /></label>
      <label><span>{T('会话', 'Chat')}</span>
        <select value={d.session} onChange={e => set('session', e.target.value)}>
          <option value="">{T('默认（插件设置）', 'Default (plugin setting)')}</option>
          <option value="new">{T('每次新建', 'New each run')}</option>
          <option value="reuse">{T('复用同一个', 'Reuse one chat')}</option>
        </select></label>
      <label><span>{T('自主推进', 'Autopilot')}</span>
        <select value={d.autopilot} onChange={e => set('autopilot', e.target.value)}>
          <option value="">{T('默认（插件设置）', 'Default (plugin setting)')}</option>
          <option value="on">{T('开启', 'On')}</option>
          <option value="off">{T('关闭', 'Off')}</option>
        </select></label>
      <label><span>{T('模型', 'Model')}</span>
        <select value={d.model} onChange={e => set('model', e.target.value)}>
          <option value="">{defaultModelLabel(models)}</option>
          {models?.items.map(m => <option key={modelId(m)} value={modelId(m)}>{m.name}{m.provider ? ' · ' + m.provider : ''}</option>)}
          {d.model && models && !models.items.some(m => modelId(m) === d.model)
            && <option value={d.model}>{(row?.task?.model || d.model) + T('（不可用）', ' (unavailable)')}</option>}
        </select></label>
      <label><span>{T('推理强度', 'Reasoning effort')}</span>
        <select value={d.effort} onChange={e => set('effort', e.target.value)}>
          <option value="">{models?.default_effort
            ? T('默认（插件设置：', 'Default (plugin setting: ') + models.default_effort + T('）', ')')
            : T('默认（模型设置）', 'Default (model setting)')}</option>
          {(models?.efforts.length ? models.efforts : ['low', 'medium', 'high', 'xhigh', 'max']).map(v => <option key={v} value={v}>{v}</option>)}
          {d.effort && models?.efforts.length && !models.efforts.includes(d.effort) ? <option value={d.effort}>{d.effort}</option> : null}
        </select></label>
    </div>
    <label><span>{T('会话标题（可空）', 'Chat title (optional)')}</span>
      <input value={d.title} maxLength={120} onChange={e => set('title', e.target.value)} /></label>
    <label><span>{T('提示词', 'Prompt')}</span>
      <textarea value={d.prompt} required rows={8} onChange={e => set('prompt', e.target.value)} /></label>
    <label className="gah-sched-check"><input type="checkbox" checked={d.enabled} onChange={e => set('enabled', e.target.checked)} />
      {T('启用', 'Enabled')}</label>
    <p className="gah-sched-muted">{T('每天从设定时间开始、在最大延迟（默认 6 小时）内触发；「每隔」也从设定时间起算，间隔未满不重复触发。保存时旧文件会备份到 sche_tasks/.backup。',
      'Runs from the set time within the max delay (6 hours by default); "Every N" also starts at the set time and waits out the interval. Saving backs up the old file to sche_tasks/.backup.')}</p>
    {error && <div className="gah-sched-error">{error}</div>}
    <div className="gah-sched-actions">
      <button type="submit" className="primary" disabled={busy}>{busy ? T('保存中…', 'Saving…') : T('保存', 'Save')}</button>
      <button type="button" onClick={onCancel}>{T('取消', 'Cancel')}</button>
    </div>
  </form>;
}

// Plugin-level default model / effort for tasks that do not pick their own. Saved through the
// scheduler's own route so a running task does not block it and the plugin is not remounted.
function DefaultsBar({ api, setError }: { api: PluginAPI; setError: (e: string) => void }) {
  const [models, setModels] = useState<ModelList | null>(null);
  const [saving, setSaving] = useState(false);
  const load = useCallback(() => api.get<ModelList>('models').then(setModels, e => setError(errorText(e))), [api, setError]);
  useEffect(() => { load(); }, [load]);
  if (!models) return null;
  const model = models.default_model || '';
  const effort = models.default_effort || '';
  const keyed = models.items.filter(m => m.key);
  const save = async (next: { model: string; effort: string }) => {
    setSaving(true); setError('');
    try { await api.post('defaults', next); await load(); } catch (e) { setError(errorText(e)); } finally { setSaving(false); }
  };
  return <div className="gah-sched-defaults">
    <label>{T('默认模型', 'Default model')}
      <select value={model} disabled={saving} onChange={e => save({ model: e.target.value, effort })}>
        <option value="">{models.current_name ? T('跟随当前模型（', 'Follow current model (') + models.current_name + T('）', ')')
          : T('跟随当前模型', 'Follow current model')}</option>
        {keyed.map(m => <option key={m.key!} value={m.key!}>{m.name}{m.provider ? ' · ' + m.provider : ''}</option>)}
        {model && !keyed.some(m => m.key === model) ? <option value={model}>{model + T('（不可用）', ' (unavailable)')}</option> : null}
      </select></label>
    <label>{T('默认推理强度', 'Default effort')}
      <select value={effort} disabled={saving} onChange={e => save({ model, effort: e.target.value })}>
        <option value="">{T('跟随模型设置', 'Model setting')}</option>
        {(models.efforts.length ? models.efforts : ['low', 'medium', 'high', 'xhigh', 'max']).map(v => <option key={v} value={v}>{v}</option>)}
      </select></label>
    <span className="gah-sched-muted">{T('任务未单独选择模型/强度时使用', 'Used by tasks that do not pick a model / effort')}</span>
  </div>;
}

function Manager({ api }: { api: PluginAPI }) {
  const [data, setData] = useState<Listing | null>(null);
  const [error, setError] = useState('');
  const [picked, setPicked] = useState('');
  const [tab, setTab] = useState<'output' | 'history'>('output');
  const [editing, setEditing] = useState<Row | 'new' | null>(null);
  const [busy, setBusy] = useState('');
  const openChat = useOpenChat(api, setError);
  const load = useCallback(() => api.get<Listing>('').then(d => { setData(d); setError(''); }, e => setError(errorText(e))), [api]);
  const anyRunning = !!data?.tasks.some(t => t.running);
  useEffect(() => {
    load();
    const timer = window.setInterval(load, anyRunning ? POLL_MS : 10000);
    return () => clearInterval(timer);
  }, [load, anyRunning]);
  const row = data?.tasks.find(t => t.id === picked);
  const act = async (label: string, fn: () => Promise<unknown>) => {
    setBusy(label); setError('');
    try { await fn(); await load(); } catch (e) { setError(errorText(e)); } finally { setBusy(''); }
  };
  const runNow = (r: Row) => act('run', async () => { await api.post('run', { id: r.id }); setPicked(r.id); setTab('output'); });
  const toggle = (r: Row) => { if (r.task) act('toggle', () => api.post('save', { id: r.id, original: r.id, task: { ...r.task, enabled: !r.enabled } })); };
  const remove = async (r: Row) => {
    const ok = await confirmDialog({ title: T('删除任务', 'Delete task'), danger: true,
      message: T(`把 ${r.id}.json 移到 sche_tasks/.trash？`, `Move ${r.id}.json to sche_tasks/.trash?`) });
    if (ok) act('delete', async () => { await api.post('delete', { id: r.id }); if (picked === r.id) setPicked(''); });
  };
  if (editing) return <div className="gah-sched">
    <Editor api={api} row={editing === 'new' ? undefined : editing} onCancel={() => setEditing(null)}
      onDone={id => { setEditing(null); setPicked(id); load(); }} />
  </div>;
  return <div className="gah-sched">
    <div className="gah-sched-bar">
      <div className="gah-sched-muted">{data && !data.missing_root && <>{T('任务目录：', 'Tasks folder: ')}<code>{data.tasks_dir}</code>
        {!data.enabled && <b className="gah-sched-warn">{T('（插件设置里已关闭调度）', ' (scheduling is off in plugin settings)')}</b>}</>}</div>
      <div className="gah-sched-actions">
        <button type="button" className="primary" disabled={!data || !!data.missing_root} onClick={() => setEditing('new')}>{T('新建任务', 'New task')}</button>
        <button type="button" onClick={load}>{T('刷新', 'Refresh')}</button>
      </div>
    </div>
    <DefaultsBar api={api} setError={setError} />
    {error && <div className="gah-sched-error">{error}</div>}
    {!data && !error && <div className="gah-sched-empty">{T('加载中…', 'Loading…')}</div>}
    {data?.missing_root && <div className="gah-sched-empty">{T('尚未设置 GenericAgent 目录，定时任务暂不可用。请在设置中指定 GenericAgent 目录（或在插件设置里填写任务目录），设置后会自动生效。',
      'No GenericAgent folder is set, so scheduled tasks are unavailable. Set the GenericAgent folder in Settings (or the Tasks folder in plugin settings); it takes effect automatically.')}</div>}
    {data && !data.missing_root && !data.tasks.length && <div className="gah-sched-empty">{T('还没有任务。', 'No tasks yet.')}</div>}
    {data && data.tasks.length > 0 && <table className="gah-sched-table gah-sched-tasks"><thead><tr>
      <th>{T('任务', 'Task')}</th><th>{T('计划', 'Schedule')}</th><th>{T('启用', 'On')}</th><th>{T('上次运行', 'Last run')}</th>
      <th>{T('状态', 'Status')}</th><th>{T('说明', 'Note')}</th><th />
    </tr></thead><tbody>{data.tasks.map(r => <tr key={r.id} className={r.id === picked ? 'picked' : ''} onClick={() => setPicked(r.id)}>
      <td><b>{r.id}</b>{r.task?.title ? <div className="gah-sched-muted">{r.task.title}</div> : null}</td>
      <td>{r.task ? <>{r.schedule || '00:00'} · {repeatLabel(r.repeat, r.task.weekdays)}</> : <span className="gah-sched-warn">{r.error}</span>}</td>
      <td onClick={e => e.stopPropagation()}><input type="checkbox" checked={r.enabled} disabled={!r.task || !!busy} onChange={() => toggle(r)} /></td>
      <td>{r.state?.last_trigger ? when(r.state.last_trigger) : (r.last_run || '-')}{r.runs ? <span className="gah-sched-muted"> ×{r.runs}</span> : null}</td>
      <td><Badge run={r.run} running={r.running} error={r.state?.error} /></td>
      <td className="gah-sched-muted">{r.task && r.error ? r.error : r.due ? T('已到期，等待调度', 'Due, waiting for tick') : (r.reason || '-')}</td>
      <td className="gah-sched-actions" onClick={e => e.stopPropagation()}>
        <button type="button" disabled={!r.task || r.running || !!busy} onClick={() => runNow(r)}>{T('立即运行', 'Run now')}</button>
        <button type="button" disabled={!r.task} onClick={() => setEditing(r)}>{T('编辑', 'Edit')}</button>
        <button type="button" className="danger" disabled={r.running || !!busy} onClick={() => remove(r)}>{T('删除', 'Delete')}</button>
      </td>
    </tr>)}</tbody></table>}
    {row && <section className="gah-sched-detail">
      <div className="gah-sched-tabs" role="tablist">
        <b>{row.id}</b>
        <button type="button" role="tab" aria-selected={tab === 'output'} className={tab === 'output' ? 'active' : ''} onClick={() => setTab('output')}>{T('当前输出', 'Current output')}</button>
        <button type="button" role="tab" aria-selected={tab === 'history'} className={tab === 'history' ? 'active' : ''} onClick={() => setTab('history')}>{T('执行记录', 'Run history')}</button>
        {row.state?.session_id && <button type="button" onClick={() => openChat(row.state?.session_id)}>{T('打开会话', 'Open chat')}</button>}
      </div>
      {tab === 'output'
        ? (row.state?.session_id
          ? <LiveOutput key={`${row.state.session_id}-${row.state.last_trigger}-${row.running}`} api={api} id={row.id} />
          : <div className="gah-sched-empty">{T('插件还没有触发过这个任务。', 'The plugin has not run this task yet.')}</div>)
        : <History api={api} row={row} onOpen={openChat} />}
    </section>}
  </div>;
}

function SchedulerPage({ api }: { api: PluginAPI }) {
  return <PagePanel api={api} label={T('定时任务', 'Scheduled tasks')} icon="schedule" order={20}><Manager api={api} /></PagePanel>;
}

defineReact('scheduler', SchedulerPage);
