import { useEffect, useState } from 'react';
import { useHostMeta, T, defineReact, type PluginAPI } from '@gah/sdk';
import { SourcePicker, type Sources } from './SourcePicker';

type LiveState = Sources & { control_supported?: boolean; control_run?: string | null; enabled: boolean; live: boolean; demo?: boolean; path?: string | null; error?: string | null;
  audio_mode?: 'off' | 'unsupported' | 'on' | 'transcribe' | null };
const OFF: LiveState = { enabled: false, live: false, audio: 'default', video: 'screen' };
const errText = (error: unknown) => (error instanceof Error ? error.message : String(error));

const Icon = ({ on }: { on: boolean }) => (
  <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="1.4">
    <rect x="1.5" y="3" width="13" height="9" rx="1.5" />
    <circle cx="8" cy="7.5" r="2" fill={on ? 'currentColor' : 'none'} />
  </svg>
);

function MenuItem({ api }: { api: PluginAPI }) {
  const { state } = useHostMeta();
  const sid = state.session_id as string | undefined;
  // Switching sessions must discard the old dialog, including outstanding async results.
  return sid ? <SessionMenu key={sid} sid={sid} running={!!state.running} api={api} /> : null;
}

function SessionMenu({ api, sid, running }: { api: PluginAPI; sid: string; running: boolean }) {
  const [live, setLive] = useState<LiveState>(OFF);
  const [busy, setBusy] = useState(false);
  const [known, setKnown] = useState(false);
  const [choosing, setChoosing] = useState(false);
  const [unavailable, setUnavailable] = useState(false);
  useEffect(() => {
    if (busy) return;
    let alive = true;
    let timer: number | undefined;
    const refresh = async () => {
      try {
        const data = await api.get<LiveState>(`state?session_id=${encodeURIComponent(sid)}`);
        if (!alive) return;
        setLive({ ...OFF, ...data });
        setKnown(true);
        setUnavailable(false);
        if (data.enabled) setChoosing(false);
        if (data.control_run || (data.enabled && running) || data.live) timer = window.setTimeout(refresh, 1500);
      } catch {
        if (!alive) return;
        setUnavailable(true);
        timer = window.setTimeout(refresh, 3000);
      }
    };
    void refresh();
    return () => { alive = false; window.clearTimeout(timer); };
  }, [api, sid, running, busy]);
  const toggle = async (choice?: Sources, control = false) => {
    if (api.state().session_id !== sid || busy) return;
    setBusy(true);
    try {
      const data = await api.post<LiveState>(control ? 'control' : 'toggle', { session_id: sid, enabled: !!choice, ...choice });
      setLive({ ...OFF, ...data });
      setChoosing(false);
    } finally { setBusy(false); }
  };
  const label = unavailable ? T('GA Live：状态暂不可用', 'GA Live: status unavailable')
    : !known ? T('GA Live：读取状态中…', 'GA Live: checking…')
    : !live.enabled && (live.live || live.control_run) ? T('GA Live：停止中…', 'GA Live: stopping…')
    : !live.enabled && live.error ? T('GA Live：上次任务失败（点击重试）', 'GA Live: previous task failed (retry)')
    : !live.enabled ? T('开启 GA Live…', 'Turn on GA Live…')
    : live.error ? T('GA Live：录制失败（点击关闭）', 'GA Live: failed (click to turn off)')
    : live.control_run && !live.live ? T('GA Live：启动电脑控制中（点击停止）', 'GA Live: starting computer control (stop)')
    : live.control_run && live.audio_mode === 'unsupported' ? T('GA Live：电脑控制 · 请打字（不支持语音）', 'GA Live: computer control · type only (no audio support)')
    : live.control_run && live.audio_mode === 'off' ? T('GA Live：电脑控制 · 仅文字（点击停止）', 'GA Live: computer control · text only (stop)')
    : live.control_run ? T('GA Live：电脑控制（点击停止）', 'GA Live: computer control (click to stop)')
    : live.live && live.audio_mode === 'unsupported' ? T('GA Live：录制中 · 模型不接收音频', 'GA Live: recording · model cannot receive audio')
    : live.live && live.continuous ? (live.audio_mode === 'off'
      ? T('GA Live：持续观察 · 仅画面', 'GA Live: continuous · video only')
      : T('GA Live：持续观察 · 语音引导', 'GA Live: continuous · voice guidance'))
    : live.live && live.audio_mode === 'off' ? T('GA Live：仅画面（未录音）', 'GA Live: video only (mic off)')
    : live.live && live.audio_mode === 'transcribe' ? T('GA Live：录制中 · 独立转写', 'GA Live: recording · separate transcription')
    : live.live && live.audio_mode === 'on' ? T('GA Live：音画录制中', 'GA Live: recording audio and video')
    : live.live ? T('GA Live：录制中（点击关闭）', 'GA Live: recording (click to stop)')
    : running ? T('GA Live：等待录制（点击关闭）', 'GA Live: pending (click to turn off)')
    : T('GA Live：等待发送消息（点击关闭）', 'GA Live: waiting for a message (click to turn off)');
  return <>
    <button type="button" role="menuitemcheckbox" aria-checked={known && live.enabled} className="gah-menu-item"
      disabled={busy || !known || (!live.enabled && (unavailable || live.live || !!live.control_run))}
      onClick={() => live.enabled ? void toggle().catch(error => api.notice(errText(error))) : setChoosing(true)}
      title={(known && live.error) || (known && live.live
        ? live.audio_mode === 'unsupported'
          ? T('录音保存在本地，当前模型只接收画面。点击关闭。', 'Audio stays local. This model only receives frames. Click to stop.')
          : T('点击关闭 GA Live', 'Click to stop GA Live')
        : T('选择麦克风、画面来源和模型', 'Choose microphone, video source and models'))}>
      <Icon on={known && live.live} /><span>{label}</span>
    </button>
    {choosing && <SourcePicker api={api} initial={live} running={running} busy={busy} onClose={() => setChoosing(false)} onStart={toggle} />}
  </>;
}

function GaLivePlugin({ api }: { api: PluginAPI }) {
  useEffect(() => api.mount('composer-menu', <MenuItem api={api} />), [api]);
  return null;
}

defineReact('ga-live', GaLivePlugin);
