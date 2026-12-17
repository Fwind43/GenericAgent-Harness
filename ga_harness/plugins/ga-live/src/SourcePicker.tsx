import { useEffect, useState } from 'react';
import { Modal, T, type PluginAPI } from '@gah/sdk';

type ModelKey = 'vision_model' | 'speech_model';
type Choices = Record<ModelKey, [string, string][]>;
export type Sources = { audio: string; video: string; continuous?: boolean } & Partial<Record<ModelKey, string>>;
type Inputs = { audio: string[]; video: string[] };
type Props = {
  api: PluginAPI; initial: Sources & { demo?: boolean; control_supported?: boolean }; busy: boolean; running: boolean;
  onClose: () => void; onStart: (choice: Sources, control: boolean) => Promise<void>;
};

export function SourcePicker({ api, initial, busy, running, onClose, onStart }: Props) {
  const demo = initial.demo;
  // Always require an explicit new choice, even after a previous control task.
  const [control, setControl] = useState(false);
  const canControl = !!initial.control_supported && !running && !demo;
  const [audio, setAudio] = useState(demo && initial.audio !== 'none' ? 'default' : initial.audio);
  const [video, setVideo] = useState(initial.video);
  // A previous session choice is not permission to forward media again.
  const [vision, setVision] = useState('');
  const [speech, setSpeech] = useState('');
  const [models, setModels] = useState<Choices>({ vision_model: [], speech_model: [] });
  const [modelsLoading, setModelsLoading] = useState(true);
  const [modelsFailed, setModelsFailed] = useState(false);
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

  useEffect(() => {
    let active = true;
    setModelsLoading(true);
    setModelsFailed(false);
    api.get<Choices>('models').then(data => {
      if (active) setModels(data);
    }).catch(() => {
      if (!active) return;
      setModels({ vision_model: [], speech_model: [] });
      setModelsFailed(true);
    }).finally(() => { if (active) setModelsLoading(false); });
    return () => { active = false; };
  }, [api, refresh]);

  const noMic = audio === 'none';
  const missing = (kind: ModelKey, key: string) => !!key && !models[kind].some(([id]) => id === key);
  const missingModel = missing('vision_model', vision) || (!noMic && missing('speech_model', speech));
  const checkingSelection = modelsLoading && (!!vision || (!noMic && !!speech));
  const missingMic = !['default', 'none', ...inputs.audio].includes(audio);
  const missingVideo = !['screen', 'camera', ...inputs.video].includes(video);
  const [continuous, setContinuous] = useState(false);
  const blocked = (control && !canControl) || busy || loading || checkingSelection || missingMic || missingVideo || missingModel;
  const title = T('GA Live · 选择来源', 'GA Live · Choose sources');
  const unavailable = T('不可用', 'Unavailable');
  const modelField = (kind: ModelKey, label: string, value: string, change: (key: string) => void) => (
    <label className="model-field" style={{ marginTop: 12 }}>{label}
      <select name={kind} value={value} disabled={busy || modelsLoading}
        onChange={event => { change(event.target.value); setError(''); }}>
        <option value="">{T('直接发送给会话主模型', 'Send directly to the chat model')}</option>
        {missing(kind, value) && <option value={value} disabled>{value} ({unavailable})</option>}
        {models[kind].map(([id, name]) => <option key={id} value={id}>{name}</option>)}
      </select>
    </label>
  );
  return <Modal className="gah-ask ga-live-picker" label={title} busy={busy} onClose={onClose}>
    <div className="dialog-head">
      <h2>{title}</h2>
      <button className="secondary" type="button" disabled={loading || modelsLoading || busy} onClick={() => setRefresh(n => n + 1)}>
        {loading || modelsLoading ? T('检测中…', 'Checking…') : T('刷新设备和模型', 'Refresh devices and models')}
      </button>
    </div>
    <form className="dialog-content" onSubmit={event => {
      event.preventDefault();
      if (!blocked) void onStart({ audio, video, vision_model: vision, speech_model: noMic ? '' : speech, continuous }, control).catch(reason => setError(reason instanceof Error ? reason.message : String(reason)));
    }}>
      <label className="model-field">{T('工作模式', 'Mode')}
        <select name="mode" value={control ? 'control' : 'guide'} disabled={busy}
          onChange={event => { setControl(event.target.value === 'control'); setError(''); }}>
          <option value="guide">{T('引导当前或下次任务', 'Guide the current or next task')}</option>
          <option value="control" disabled={!canControl}>{T('电脑控制 · 立即启动新任务', 'Computer control · start a new task now')}</option>
        </select>
      </label>
      <p className="model-help">{!initial.control_supported
        ? T('当前后端不支持电脑控制。请更新 GA Live 至 0.8.0 或更高版本，待任务结束后重启 GAH。', 'Computer control needs GA Live 0.8.0 or newer. Update and restart GAH after your tasks finish.')
        : demo ? T('演示模式不支持电脑控制。', 'Computer control is unavailable in demo mode.')
        : running ? T('电脑控制需要空闲会话。请新建会话或等待当前任务结束。', 'Computer control needs an idle session. Open a new session or wait for this task to finish.')
        : control ? T('点击启动后，主模型会用 GA 工具执行你说出或发送的指令。建议选「整个屏幕」。从「＋」关闭将停止本次控制任务。', 'The chat model will use GA tools to act on spoken or typed instructions. Choose Entire screen for desktop feedback. Turn off from + to stop this task.')
        : T('此模式只为任务提供音画，不会自动启动任务。', 'This mode supplies audio and video without starting a task.')}</p>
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
      {modelField('vision_model', T('视觉模型（可选）', 'Vision model (optional)'), vision, setVision)}
      {!noMic && <details style={{ marginTop: 12 }}>
        <summary>{speech ? T('已启用独立语音转写', 'Separate transcription enabled') : T('高级：可选语音转写', 'Advanced: optional transcription')}</summary>
        {modelField('speech_model', T('语音转写模型', 'Speech transcription model'), speech, setSpeech)}
      </details>}
      {modelsFailed && <p role="alert" className="model-help">{T('模型列表读取失败，请刷新或选择直送主模型。', 'Cannot list models. Refresh or choose direct delivery.')}</p>}
      {missingModel && !modelsLoading && <p role="alert" className="model-help">{T('所选模型已不可用，请重新选择。', 'A selected model is unavailable. Please choose again.')}</p>}
      <label style={{ display: 'flex', alignItems: 'center', gap: 8, marginTop: 12 }}>
        <input type="checkbox" name="continuous" checked={continuous} disabled={busy}
          onChange={event => setContinuous(event.target.checked)} />
        {T('持续观察（异步）', 'Continuous observation (async)')}
      </label>
      <p className="model-help">
        {continuous ? T('后台持续采集。新文字或语音会跳过尚未执行的工具，不中断正在运行的工具。', 'Capture in the background. New text or speech skips pending tools, not running tools.')
          : T('按 GA Live 原版逐轮采集，不在后台推理。', 'Like GA Live, collect each turn without background inference.')}
        {' '}{vision ? T('画面仅发给所选视觉模型，主模型接收文字描述。', 'Only the selected vision model receives frames. The chat model gets descriptions.')
          : T('画面直送会话主模型。', 'Frames go directly to the chat model.')}
        {' '}{noMic ? T('麦克风已关闭。', 'Microphone off.') : speech
          ? T('新录音发送给转写模型，需支持 input_audio (WAV)。', 'New audio goes to the transcription model, which must accept input_audio (WAV).')
          : T('新录音直送会话主模型，需主模型支持音频输入。', 'Audio goes directly to the chat model if it accepts audio.')}
        {(vision || (!noMic && speech)) && T('独立模型失败时不改为直送。', ' Separate model failures never switch to direct delivery.')}
        {' '}{T('任务运行或待命时，发送纯文字即可引导当前任务；带附件的消息仍会排队。', 'While the task is running or waiting, send plain text to guide it. Messages with attachments stay in the queue.')}
        {' '}{T('录制文件保存在本机。续听和独立模型可能额外计费。', 'Recordings are saved locally. Extra turns and separate models may incur charges.')}
      </p>
      {error && <p role="alert" className="model-help">{error}</p>}
      <div className="model-actions">
        <button type="button" className="secondary" disabled={busy} onClick={onClose}>{T('取消', 'Cancel')}</button>
        <button type="submit" disabled={blocked}>{busy ? T('开启中…', 'Starting…') : control ? T('启动电脑控制', 'Start computer control') : T('开启 GA Live', 'Turn on GA Live')}</button>
      </div>
    </form>
  </Modal>;
}
