import { useEffect, useState, type KeyboardEvent } from 'react';
import { host, useHostMeta, T, defineReact, PluginSlot, type PluginAPI } from '@gah/sdk';

type LoopState = { goal: string; round: number; max: number; next: string; until: number | null };
type Ended = { reason: string; round: number; max: number };
type Answer = { text: string; unsupported?: boolean; loop?: LoopState; ended?: Ended };
const NONE: Answer = { text: '' };

const message = (error: unknown) => error instanceof Error ? error.message : String(error);

function endedText({ reason, round, max }: Ended) {
  const why = reason === 'limit' ? T(`已到 ${max} 轮上限`, `reached the ${max}-round limit`)
    : reason === 'aborted' ? T('回复被停止', 'the reply was stopped')
    : reason === 'interrupted' ? T('回复没有正常完成，可能在等你回答', 'the reply did not finish normally; it may be waiting for you')
    : reason === 'autopilot' ? T('已开启自主推进或指挥家模式', 'Autopilot or Conductor mode was turned on')
    : reason === 'empty' ? T('没有可发送的下一条消息', 'there was no next message to send')
    : reason === 'unsupported' ? T('需要更新 GenericAgent', 'GenericAgent needs an update')
    : T('模型或发送出错', 'the model or sending failed');
  return T(`Loop 已结束（第 ${round} 轮）：${why}`, `Loop ended (round ${round}): ${why}`);
}

function Countdown({ until }: { until: number }) {
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, []);
  const left = Math.max(0, Math.ceil(until - now / 1000));
  return <>{left >= 60 ? `${Math.floor(left / 60)}:${String(left % 60).padStart(2, '0')}` : T(`${left} 秒`, `${left}s`)}</>;
}

/** Mounted per chat: the "+" menu switch and the bar above the input box. */
function LoopControl({ api, sid, loop, ended, update }: {
  api: PluginAPI; sid: string; loop?: LoopState; ended?: Ended; update: (value: Answer) => void;
}) {
  const [editing, setEditing] = useState(false), [goal, setGoal] = useState(''), [busy, setBusy] = useState(false);
  const [closed, setClosed] = useState<Ended>();
  const set = async (value: string | null) => {
    if (busy) return;
    setBusy(true);
    try {
      update(await api.post<Answer>('loop', { session_id: sid, goal: value }));
      setEditing(false); setGoal('');
      if (value !== null) setClosed(undefined); // the new Loop may end the same way
    } catch (error) {
      const text = message(error);
      api.notice(/Autopilot/.test(text) ? T('请先关闭本对话的自主推进或指挥家模式', text)
        : /goal first/.test(text) ? T('请先填写 Loop 目标', text) : text);
    } finally { setBusy(false); }
  };
  const over = ended && !(closed && closed.reason === ended.reason && closed.round === ended.round) ? ended : undefined;
  return <>
    <PluginSlot api={api} name="composer-menu">
      <button type="button" role="menuitemcheckbox" className="gah-menu-item" aria-checked={!!loop} disabled={busy}
        title={T('Loop：每次回复后由模型写出下一条消息并自动发送，最多 10 轮，会持续消耗 token',
          'Loop: after each reply the model writes the next message and sends it, for up to 10 rounds. Uses tokens each round.')}
        onClick={() => { if (loop) void set(null); else { setClosed(ended); setEditing(true); } }}>
        <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true"><path d="M4 5.5h7.5L9.6 3.6M12 10.5H4.5l1.9 1.9M2.5 8.5v-1a2 2 0 0 1 1.5-2M13.5 7.5v1a2 2 0 0 1-1.5 2"
          fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round" /></svg>
        <span>Loop</span>{loop ? <span className="gah-menu-check" style={{ flex: 'none' }}>✓</span> : null}
      </button>
    </PluginSlot>
    {(loop || editing || over) && <PluginSlot api={api} name="composer-top">
      <div className="gah-loop-bar" role="group" aria-label="Loop">
        {loop ? <>
          <b>Loop {loop.round}/{loop.max}</b>
          <span className="gah-loop-text" title={loop.next || loop.goal}>{loop.until
            ? <><Countdown until={loop.until} />{T(' 后发送：', ' until sending: ')}{loop.next}</> : loop.goal}</span>
          <button type="button" disabled={busy} title={T('不再自动发送；正在进行的回复不受影响', 'Stop sending; a reply in progress continues')}
            onClick={() => void set(null)}>{T('停止 Loop', 'Stop Loop')}</button>
        </> : editing ? <>
          <b>Loop</b>
          <input autoFocus value={goal} disabled={busy} aria-label={T('Loop 目标', 'Loop goal')}
            placeholder={T('目标（留空则沿用对话中的目标）', 'Goal (leave empty to follow the chat)')}
            onChange={event => setGoal(event.target.value)}
            onKeyDown={event => {
              if (event.nativeEvent.isComposing || event.nativeEvent.keyCode === 229) return;
              if (event.key === 'Enter') void set(goal.trim());
              else if (event.key === 'Escape') setEditing(false);
              else return;
              event.preventDefault(); event.stopPropagation();
            }} />
          <button type="button" disabled={busy} onClick={() => void set(goal.trim())}>{T('开始', 'Start')}</button>
          <button type="button" disabled={busy} onClick={() => setEditing(false)}>{T('取消', 'Cancel')}</button>
        </> : over ? <>
          <span className="gah-loop-text" role="status">{endedText(over)}</span>
          <button type="button" onClick={() => setClosed(over)}>{T('知道了', 'Dismiss')}</button>
        </> : null}
      </div>
    </PluginSlot>}
  </>;
}

function WebSuggest({ api }: { api: PluginAPI }) {
  const { state } = useHostMeta();
  const sid = state.session_id, running = !!state.running, model = state.models?.current;
  const [answer, setAnswer] = useState<Answer>(NONE);

  useEffect(() => {
    setAnswer(NONE);
    if (!sid) return;
    let latest = 0;
    const load = () => {
      const id = ++latest;
      const settle = (value: Answer) => { if (id === latest) setAnswer(value); };
      api.post<Answer>('current', { session_id: sid }).then(settle, () => settle(NONE));
    };
    const off = api.on<{ session_id: string }>('changed', data => { if (data.session_id === sid) load(); });
    load();
    return () => { latest = -1; off(); };
  }, [api, sid, model]); // A model change makes the host drop the suggestion.

  const text = running ? '' : answer.text;
  const outdated = !running && !!answer.unsupported;
  const hint = text ? `${text}  [Tab]`
    : outdated ? T('更新 GenericAgent 后才能使用下一句建议', 'Update GenericAgent to get next-message suggestions') : '';
  useEffect(() => {
    host.emit('composer-hint', hint);
    return () => { host.emit('composer-hint', ''); };
  }, [hint]);

  useEffect(() => api.onHost<KeyboardEvent<HTMLTextAreaElement>>('composer-key', event => {
    if (!hint || !sid || event.defaultPrevented || event.currentTarget.value) return;
    if (event.nativeEvent.isComposing || event.nativeEvent.keyCode === 229) return;
    if (event.shiftKey || event.ctrlKey || event.altKey || event.metaKey) return;
    if (event.key === 'Tab' && text) host.emit('draft', text);
    else if (event.key === 'Escape') {
      setAnswer(({ loop, ended }) => ({ text: '', loop, ended }));
      void api.post('dismiss', { session_id: sid }).catch(() => {});
    } else return;
    event.preventDefault(); event.stopPropagation();
  }), [api, sid, hint, text]);
  return sid ? <LoopControl key={sid} api={api} sid={sid} loop={answer.loop} ended={answer.ended} update={setAnswer} /> : null;
}

defineReact('web-suggest', WebSuggest);
