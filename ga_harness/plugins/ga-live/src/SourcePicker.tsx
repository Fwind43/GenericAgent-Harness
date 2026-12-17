import { useEffect, useState } from 'react';
import { Modal, T, type PluginAPI } from '@gah/sdk';

export type Sources = { audio: string; video: string };
type Inputs = { audio: string[]; video: string[] };
type Props = {
  api: PluginAPI; initial: Sources & { demo?: boolean }; busy: boolean;
  onClose: () => void; onStart: (choice: Sources) => Promise<void>;
};

export function SourcePicker({ api, initial, busy, onClose, onStart }: Props) {
  const demo = initial.demo;
  const [audio, setAudio] = useState(demo && initial.audio !== 'none' ? 'default' : initial.audio);
  const [video, setVideo] = useState(initial.video);
  const [inputs, setInputs] = useState<Inputs>({ audio: [], video: [] });
  const [loading, setLoading] = useState(!demo);
  const [refresh, setRefresh] = useState(0);
  const [warning, setWarning] = useState('');
  const [error, setError] = useState('');
  useEffect(() => {
    if (demo) return;
    let active = true;
    setLoading(true);
    setWarning('');
    setError('');
    api.get<Inputs>('inputs').then(data => {
      if (active) setInputs(data);
    }).catch(() => {
      if (!active) return;
      setInputs({ audio: [], video: [] });
      setWarning(T('未能读取设备，请检查 FFmpeg 或刷新重试。', 'Could not list devices. Check FFmpeg or refresh to retry.'));
    }).finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [api, demo, refresh]);

  const missingMic = !['default', 'none', ...inputs.audio].includes(audio);
  const missingVideo = !['screen', 'camera', ...inputs.video].includes(video);
  const blocked = busy || loading || missingMic || missingVideo;
  const title = T('GA Live · 选择来源', 'GA Live · Choose sources');
  const unavailable = T('不可用', 'Unavailable');
  return <Modal className="gah-ask ga-live-picker" label={title} busy={busy} onClose={onClose}>
    <div className="dialog-head">
      <h2>{title}</h2>
      {!demo && <button className="secondary" type="button" disabled={loading || busy} onClick={() => setRefresh(n => n + 1)}>
        {loading ? T('检测中…', 'Checking…') : T('刷新设备', 'Refresh devices')}
      </button>}
    </div>
    <form className="dialog-content" onSubmit={event => {
      event.preventDefault();
      if (!blocked) void onStart({ audio, video }).catch(reason => setError(reason instanceof Error ? reason.message : String(reason)));
    }}>
      <label className="model-field">{T('麦克风', 'Microphone')}
        <select name="audio" value={audio} disabled={busy || loading} onChange={event => { setAudio(event.target.value); setError(''); }}>
          <option value="default">{demo ? T('测试音', 'Test tone') : T('自动选择麦克风', 'Automatic microphone')}</option>
          <option value="none">{T('关闭麦克风（仅画面）', 'Off (video only)')}</option>
          {missingMic && <option disabled value={audio}>{audio} · {unavailable}</option>}
          {inputs.audio.map(name => <option key={name} value={name}>{name}</option>)}
        </select>
      </label>
      <label className="model-field" style={{ marginTop: 12 }}>{T('画面来源', 'Video source')}
        <select name="video" value={video} disabled={busy || loading || demo} onChange={event => { setVideo(event.target.value); setError(''); }}>
          <option value="screen">{demo ? T('测试画面', 'Test pattern') : T('整个屏幕', 'Entire screen')}</option>
          {!demo && <option value="camera">{T('自动选择摄像头', 'Automatic camera')}</option>}
          {missingVideo && <option disabled value={video}>{video} · {unavailable}</option>}
          {inputs.video.map(name => <option key={name} value={name}>{name}</option>)}
        </select>
      </label>
      {!loading && (warning || missingMic || missingVideo) && <p role="status" className="model-help">
        {warning || T('上次选的设备不可用。请重新连接并刷新，或另选来源。', 'A previous device is unavailable. Reconnect and refresh, or choose another source.')}
      </p>}
      <p className="model-help">{audio === 'none'
        ? T('仅录制画面，麦克风关闭。每轮会将最新画面发送给模型。', 'Microphone off. Only video is recorded. Each turn sends the latest frame to the model.')
        : T('每轮会将新音频和最新画面发送给模型。不支持音频的模型只接收画面。', 'Each turn sends new audio and the latest frame to the model. Models without audio input receive frames only.')}
        {' '}{T('录制从当前或下一次任务开始，文件保存在本机。自动续听可能产生额外费用。', 'Recording starts with the current or next task and is saved locally. Additional turns may incur charges.')}</p>
      {error && <p role="alert" className="model-help">{error}</p>}
      <div className="model-actions">
        <button type="button" className="secondary" disabled={busy} onClick={onClose}>{T('取消', 'Cancel')}</button>
        <button type="submit" disabled={blocked}>{busy ? T('开启中…', 'Starting…') : T('开启 GA Live', 'Turn on GA Live')}</button>
      </div>
    </form>
  </Modal>;
}
