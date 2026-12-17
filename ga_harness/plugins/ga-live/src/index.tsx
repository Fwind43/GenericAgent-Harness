import { useEffect, useState } from 'react';
import { useHost, T, defineReact, type PluginAPI } from '@gah/sdk';

type LiveState = { enabled: boolean; live: boolean; path?: string | null; error?: string | null;
  audio_mode?: 'off' | 'unsupported' | 'on' | null };
const OFF: LiveState = { enabled: false, live: false };
const errText = (error: unknown) => (error instanceof Error ? error.message : String(error));

const Icon = ({ on }: { on: boolean }) => (
  <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="1.4">
    <rect x="1.5" y="3" width="13" height="9" rx="1.5" />
    <circle cx="8" cy="7.5" r="2" fill={on ? 'currentColor' : 'none'} />
  </svg>
);

// Per-session consent switch: while on, each GA turn receives new mic audio and the latest frame.
function MenuItem({ api }: { api: PluginAPI }) {
  const { state } = useHost();
  const sid = state.session_id as string | undefined;
  const [live, setLive] = useState<LiveState>(OFF);
  const [busy, setBusy] = useState(false);
  const [ready, setReady] = useState<string>();
  const [unavailable, setUnavailable] = useState(false);
  useEffect(() => {
    if (!sid || busy) return;
    let alive = true;
    let timer: number | undefined;
    const refresh = async () => {
      try {
        const data = await api.get(`state?session_id=${encodeURIComponent(sid)}`) as LiveState;
        if (!alive) return;
        setLive({ ...OFF, ...data });
        setReady(sid);
        setUnavailable(false);
        if (data.enabled && (state.running || data.live)) {
          timer = window.setTimeout(refresh, 1500);
        }
      } catch {
        if (!alive) return;
        setUnavailable(true);
        timer = window.setTimeout(refresh, 3000);
      }
    };
    void refresh();
    return () => { alive = false; window.clearTimeout(timer); };
  }, [api, sid, state.running, busy]);
  if (!sid) return null;
  const known = ready === sid;
  const toggle = async () => {
    const enabled = !live.enabled;
    if (enabled && !window.confirm(T(
      '任务中将录制麦克风（如已开启）和屏幕或摄像头，文件保存在本地。新音频和画面会随每轮请求发送给模型；不支持音频的模型只收到画面。空闲时会等声音或画面变化再继续，可能产生额外费用。确定开启？',
      'During a task, GA Live records the microphone (if enabled) and screen or camera to a local file. Each turn sends new audio and frames to the model. Models without audio input receive frames only. Sound or visual changes may trigger additional paid turns. Turn it on?'))) return;
    setBusy(true);
    try { setLive({ ...OFF, ...((await api.post('toggle', { session_id: sid, enabled })) as LiveState) }); }
    catch (error) { api.notice(errText(error)); }
    finally { setBusy(false); }
  };
  const label = unavailable ? T('GA Live：状态暂不可用', 'GA Live: status unavailable')
    : !known ? T('GA Live：读取状态中…', 'GA Live: checking…')
    : !live.enabled ? T('开启 GA Live', 'Turn on GA Live')
    : live.error ? T('GA Live：录制失败（点击关闭）', 'GA Live: failed (click to turn off)')
    : live.live && live.audio_mode === 'unsupported' ? T('录制中 · 模型不接收音频', 'Recording · model cannot receive audio')
    : live.live && live.audio_mode === 'off' ? T('GA Live：仅画面（未录音）', 'GA Live: video only (mic off)')
    : live.live && live.audio_mode === 'on' ? T('GA Live：音画录制中', 'GA Live: recording audio and video')
    : live.live ? T('GA Live：录制中（点击关闭）', 'GA Live: recording (click to stop)')
    : state.running ? T('GA Live：等待录制（点击关闭）', 'GA Live: pending (click to turn off)')
    : T('GA Live：等待发送消息（点击关闭）', 'GA Live: waiting for a message (click to turn off)');
  return (
    <button type="button" role="menuitemcheckbox" aria-checked={known && live.enabled} className="gah-menu-item" disabled={busy || !known || (unavailable && !live.enabled)}
      onClick={() => void toggle()}
      title={(known && live.error) || (known && live.live
        ? live.audio_mode === 'unsupported'
          ? T('录音保存在本地，当前模型只接收画面。点击关闭。', 'Audio stays local. This model only receives frames. Click to stop.')
          : T('点击关闭 GA Live', 'Click to stop GA Live')
        : T('当前或下一次任务开始录制', 'Recording starts with the current or next run'))}>
      <Icon on={known && live.live} /><span>{label}</span>
    </button>
  );
}

function GaLivePlugin({ api }: { api: PluginAPI }) {
  useEffect(() => api.mount('composer-menu', <MenuItem api={api} />), [api]);
  return null;
}

defineReact('ga-live', GaLivePlugin);
