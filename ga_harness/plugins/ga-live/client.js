(function(jsxRuntime, react, sdk) {
  "use strict";
  GAH.useHostMeta ?? (GAH.useHostMeta = GAH.useHost);
  GAH.useHostSelector ?? (GAH.useHostSelector = (select) => select(GAH.useHost()));
  function SourcePicker({ api, initial, busy, running, onClose, onStart }) {
    const demo = initial.demo;
    const [control, setControl] = react.useState(false);
    const canControl = !!initial.control_supported && !running && !demo;
    const [audio, setAudio] = react.useState(demo && initial.audio !== "none" ? "default" : initial.audio);
    const [video, setVideo] = react.useState(initial.video);
    const [vision, setVision] = react.useState("");
    const [speech, setSpeech] = react.useState("");
    const [models, setModels] = react.useState({ vision_model: [], speech_model: [] });
    const [modelsLoading, setModelsLoading] = react.useState(true);
    const [modelsFailed, setModelsFailed] = react.useState(false);
    const [inputs, setInputs] = react.useState({ audio: [], video: [] });
    const [loading, setLoading] = react.useState(!demo);
    const [refresh, setRefresh] = react.useState(0);
    const [warning, setWarning] = react.useState("");
    const [error, setError] = react.useState("");
    react.useEffect(() => {
      if (demo) return;
      let active = true;
      setLoading(true);
      setWarning("");
      setError("");
      api.get("inputs").then((data) => {
        if (active) setInputs(data);
      }).catch(() => {
        if (!active) return;
        setInputs({ audio: [], video: [] });
        setWarning(sdk.T("未能读取设备，请检查 FFmpeg 或刷新重试。", "Could not list devices. Check FFmpeg or refresh to retry."));
      }).finally(() => {
        if (active) setLoading(false);
      });
      return () => {
        active = false;
      };
    }, [api, demo, refresh]);
    react.useEffect(() => {
      let active = true;
      setModelsLoading(true);
      setModelsFailed(false);
      api.get("models").then((data) => {
        if (active) setModels(data);
      }).catch(() => {
        if (!active) return;
        setModels({ vision_model: [], speech_model: [] });
        setModelsFailed(true);
      }).finally(() => {
        if (active) setModelsLoading(false);
      });
      return () => {
        active = false;
      };
    }, [api, refresh]);
    const noMic = audio === "none";
    const missing = (kind, key) => !!key && !models[kind].some(([id]) => id === key);
    const missingModel = missing("vision_model", vision) || !noMic && missing("speech_model", speech);
    const checkingSelection = modelsLoading && (!!vision || !noMic && !!speech);
    const missingMic = !["default", "none", ...inputs.audio].includes(audio);
    const missingVideo = !["screen", "camera", ...inputs.video].includes(video);
    const [continuous, setContinuous] = react.useState(false);
    const blocked = control && !canControl || busy || loading || checkingSelection || missingMic || missingVideo || missingModel;
    const title = sdk.T("GA Live · 选择来源", "GA Live · Choose sources");
    const unavailable = sdk.T("不可用", "Unavailable");
    const modelField = (kind, label, value, change) => /* @__PURE__ */ jsxRuntime.jsxs("label", { className: "model-field", style: { marginTop: 12 }, children: [
      label,
      /* @__PURE__ */ jsxRuntime.jsxs(
        "select",
        {
          name: kind,
          value,
          disabled: busy || modelsLoading,
          onChange: (event) => {
            change(event.target.value);
            setError("");
          },
          children: [
            /* @__PURE__ */ jsxRuntime.jsx("option", { value: "", children: sdk.T("直接发送给会话主模型", "Send directly to the chat model") }),
            missing(kind, value) && /* @__PURE__ */ jsxRuntime.jsxs("option", { value, disabled: true, children: [
              value,
              " (",
              unavailable,
              ")"
            ] }),
            models[kind].map(([id, name]) => /* @__PURE__ */ jsxRuntime.jsx("option", { value: id, children: name }, id))
          ]
        }
      )
    ] });
    return /* @__PURE__ */ jsxRuntime.jsxs(sdk.Modal, { className: "gah-ask ga-live-picker", label: title, busy, onClose, children: [
      /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "dialog-head", children: [
        /* @__PURE__ */ jsxRuntime.jsx("h2", { children: title }),
        /* @__PURE__ */ jsxRuntime.jsx("button", { className: "secondary", type: "button", disabled: loading || modelsLoading || busy, onClick: () => setRefresh((n) => n + 1), children: loading || modelsLoading ? sdk.T("检测中…", "Checking…") : sdk.T("刷新设备和模型", "Refresh devices and models") })
      ] }),
      /* @__PURE__ */ jsxRuntime.jsxs("form", { className: "dialog-content", onSubmit: (event) => {
        event.preventDefault();
        if (!blocked) void onStart({ audio, video, vision_model: vision, speech_model: noMic ? "" : speech, continuous }, control).catch((reason) => setError(reason instanceof Error ? reason.message : String(reason)));
      }, children: [
        /* @__PURE__ */ jsxRuntime.jsxs("label", { className: "model-field", children: [
          sdk.T("工作模式", "Mode"),
          /* @__PURE__ */ jsxRuntime.jsxs(
            "select",
            {
              name: "mode",
              value: control ? "control" : "guide",
              disabled: busy,
              onChange: (event) => {
                setControl(event.target.value === "control");
                setError("");
              },
              children: [
                /* @__PURE__ */ jsxRuntime.jsx("option", { value: "guide", children: sdk.T("引导当前或下次任务", "Guide the current or next task") }),
                /* @__PURE__ */ jsxRuntime.jsx("option", { value: "control", disabled: !canControl, children: sdk.T("电脑控制 · 立即启动新任务", "Computer control · start a new task now") })
              ]
            }
          )
        ] }),
        /* @__PURE__ */ jsxRuntime.jsx("p", { className: "model-help", children: !initial.control_supported ? sdk.T("当前后端不支持电脑控制。请更新 GA Live 至 0.8.0 或更高版本，待任务结束后重启 GAH。", "Computer control needs GA Live 0.8.0 or newer. Update and restart GAH after your tasks finish.") : demo ? sdk.T("演示模式不支持电脑控制。", "Computer control is unavailable in demo mode.") : running ? sdk.T("电脑控制需要空闲会话。请新建会话或等待当前任务结束。", "Computer control needs an idle session. Open a new session or wait for this task to finish.") : control ? sdk.T("点击启动后，主模型会用 GA 工具执行你说出或发送的指令。建议选「整个屏幕」。从「＋」关闭将停止本次控制任务。", "The chat model will use GA tools to act on spoken or typed instructions. Choose Entire screen for desktop feedback. Turn off from + to stop this task.") : sdk.T("此模式只为任务提供音画，不会自动启动任务。", "This mode supplies audio and video without starting a task.") }),
        /* @__PURE__ */ jsxRuntime.jsxs("label", { className: "model-field", children: [
          sdk.T("麦克风", "Microphone"),
          /* @__PURE__ */ jsxRuntime.jsxs("select", { name: "audio", value: audio, disabled: busy || loading, onChange: (event) => {
            setAudio(event.target.value);
            setError("");
          }, children: [
            /* @__PURE__ */ jsxRuntime.jsx("option", { value: "default", children: demo ? sdk.T("测试音", "Test tone") : sdk.T("自动选择麦克风", "Automatic microphone") }),
            /* @__PURE__ */ jsxRuntime.jsx("option", { value: "none", children: sdk.T("关闭麦克风（仅画面）", "Off (video only)") }),
            missingMic && /* @__PURE__ */ jsxRuntime.jsxs("option", { disabled: true, value: audio, children: [
              audio,
              " · ",
              unavailable
            ] }),
            inputs.audio.map((name) => /* @__PURE__ */ jsxRuntime.jsx("option", { value: name, children: name }, name))
          ] })
        ] }),
        /* @__PURE__ */ jsxRuntime.jsxs("label", { className: "model-field", style: { marginTop: 12 }, children: [
          sdk.T("画面来源", "Video source"),
          /* @__PURE__ */ jsxRuntime.jsxs("select", { name: "video", value: video, disabled: busy || loading || demo, onChange: (event) => {
            setVideo(event.target.value);
            setError("");
          }, children: [
            /* @__PURE__ */ jsxRuntime.jsx("option", { value: "screen", children: demo ? sdk.T("测试画面", "Test pattern") : sdk.T("整个屏幕", "Entire screen") }),
            !demo && /* @__PURE__ */ jsxRuntime.jsx("option", { value: "camera", children: sdk.T("自动选择摄像头", "Automatic camera") }),
            missingVideo && /* @__PURE__ */ jsxRuntime.jsxs("option", { disabled: true, value: video, children: [
              video,
              " · ",
              unavailable
            ] }),
            inputs.video.map((name) => /* @__PURE__ */ jsxRuntime.jsx("option", { value: name, children: name }, name))
          ] })
        ] }),
        !loading && (warning || missingMic || missingVideo) && /* @__PURE__ */ jsxRuntime.jsx("p", { role: "status", className: "model-help", children: warning || sdk.T("上次选的设备不可用。请重新连接并刷新，或另选来源。", "A previous device is unavailable. Reconnect and refresh, or choose another source.") }),
        modelField("vision_model", sdk.T("视觉模型（可选）", "Vision model (optional)"), vision, setVision),
        !noMic && /* @__PURE__ */ jsxRuntime.jsxs("details", { style: { marginTop: 12 }, children: [
          /* @__PURE__ */ jsxRuntime.jsx("summary", { children: speech ? sdk.T("已启用独立语音转写", "Separate transcription enabled") : sdk.T("高级：可选语音转写", "Advanced: optional transcription") }),
          modelField("speech_model", sdk.T("语音转写模型", "Speech transcription model"), speech, setSpeech)
        ] }),
        modelsFailed && /* @__PURE__ */ jsxRuntime.jsx("p", { role: "alert", className: "model-help", children: sdk.T("模型列表读取失败，请刷新或选择直送主模型。", "Cannot list models. Refresh or choose direct delivery.") }),
        missingModel && !modelsLoading && /* @__PURE__ */ jsxRuntime.jsx("p", { role: "alert", className: "model-help", children: sdk.T("所选模型已不可用，请重新选择。", "A selected model is unavailable. Please choose again.") }),
        /* @__PURE__ */ jsxRuntime.jsxs("label", { style: { display: "flex", alignItems: "center", gap: 8, marginTop: 12 }, children: [
          /* @__PURE__ */ jsxRuntime.jsx(
            "input",
            {
              type: "checkbox",
              name: "continuous",
              checked: continuous,
              disabled: busy,
              onChange: (event) => setContinuous(event.target.checked)
            }
          ),
          sdk.T("持续观察（异步）", "Continuous observation (async)")
        ] }),
        /* @__PURE__ */ jsxRuntime.jsxs("p", { className: "model-help", children: [
          continuous ? sdk.T("后台持续采集。新文字或语音会跳过尚未执行的工具，不中断正在运行的工具。", "Capture in the background. New text or speech skips pending tools, not running tools.") : sdk.T("按 GA Live 原版逐轮采集，不在后台推理。", "Like GA Live, collect each turn without background inference."),
          " ",
          vision ? sdk.T("画面仅发给所选视觉模型，主模型接收文字描述。", "Only the selected vision model receives frames. The chat model gets descriptions.") : sdk.T("画面直送会话主模型。", "Frames go directly to the chat model."),
          " ",
          noMic ? sdk.T("麦克风已关闭。", "Microphone off.") : speech ? sdk.T("新录音发送给转写模型，需支持 input_audio (WAV)。", "New audio goes to the transcription model, which must accept input_audio (WAV).") : sdk.T("新录音直送会话主模型，需主模型支持音频输入。", "Audio goes directly to the chat model if it accepts audio."),
          (vision || !noMic && speech) && sdk.T("独立模型失败时不改为直送。", " Separate model failures never switch to direct delivery."),
          " ",
          sdk.T("任务运行或待命时，发送纯文字即可引导当前任务；带附件的消息仍会排队。", "While the task is running or waiting, send plain text to guide it. Messages with attachments stay in the queue."),
          " ",
          sdk.T("录制文件保存在本机。续听和独立模型可能额外计费。", "Recordings are saved locally. Extra turns and separate models may incur charges.")
        ] }),
        error && /* @__PURE__ */ jsxRuntime.jsx("p", { role: "alert", className: "model-help", children: error }),
        /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "model-actions", children: [
          /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", className: "secondary", disabled: busy, onClick: onClose, children: sdk.T("取消", "Cancel") }),
          /* @__PURE__ */ jsxRuntime.jsx("button", { type: "submit", disabled: blocked, children: busy ? sdk.T("开启中…", "Starting…") : control ? sdk.T("启动电脑控制", "Start computer control") : sdk.T("开启 GA Live", "Turn on GA Live") })
        ] })
      ] })
    ] });
  }
  const OFF = { enabled: false, live: false, audio: "default", video: "screen" };
  const errText = (error) => error instanceof Error ? error.message : String(error);
  const Icon = ({ on }) => /* @__PURE__ */ jsxRuntime.jsxs("svg", { viewBox: "0 0 16 16", width: "14", height: "14", "aria-hidden": "true", fill: "none", stroke: "currentColor", strokeWidth: "1.4", children: [
    /* @__PURE__ */ jsxRuntime.jsx("rect", { x: "1.5", y: "3", width: "13", height: "9", rx: "1.5" }),
    /* @__PURE__ */ jsxRuntime.jsx("circle", { cx: "8", cy: "7.5", r: "2", fill: on ? "currentColor" : "none" })
  ] });
  function MenuItem({ api }) {
    const { state } = sdk.useHostMeta();
    const sid = state.session_id;
    return sid ? /* @__PURE__ */ jsxRuntime.jsx(SessionMenu, { sid, running: !!state.running, api }, sid) : null;
  }
  function SessionMenu({ api, sid, running }) {
    const [live, setLive] = react.useState(OFF);
    const [busy, setBusy] = react.useState(false);
    const [known, setKnown] = react.useState(false);
    const [choosing, setChoosing] = react.useState(false);
    const [unavailable, setUnavailable] = react.useState(false);
    react.useEffect(() => {
      if (busy) return;
      let alive = true;
      let timer;
      const refresh = async () => {
        try {
          const data = await api.get(`state?session_id=${encodeURIComponent(sid)}`);
          if (!alive) return;
          setLive({ ...OFF, ...data });
          setKnown(true);
          setUnavailable(false);
          if (data.enabled) setChoosing(false);
          if (data.control_run || data.enabled && running || data.live) timer = window.setTimeout(refresh, 1500);
        } catch {
          if (!alive) return;
          setUnavailable(true);
          timer = window.setTimeout(refresh, 3e3);
        }
      };
      void refresh();
      return () => {
        alive = false;
        window.clearTimeout(timer);
      };
    }, [api, sid, running, busy]);
    const toggle = async (choice, control = false) => {
      if (api.state().session_id !== sid || busy) return;
      setBusy(true);
      try {
        const data = await api.post(control ? "control" : "toggle", { session_id: sid, enabled: !!choice, ...choice });
        setLive({ ...OFF, ...data });
        setChoosing(false);
      } finally {
        setBusy(false);
      }
    };
    const label = unavailable ? sdk.T("GA Live：状态暂不可用", "GA Live: status unavailable") : !known ? sdk.T("GA Live：读取状态中…", "GA Live: checking…") : !live.enabled && (live.live || live.control_run) ? sdk.T("GA Live：停止中…", "GA Live: stopping…") : !live.enabled && live.error ? sdk.T("GA Live：上次任务失败（点击重试）", "GA Live: previous task failed (retry)") : !live.enabled ? sdk.T("开启 GA Live…", "Turn on GA Live…") : live.error ? sdk.T("GA Live：录制失败（点击关闭）", "GA Live: failed (click to turn off)") : live.control_run && !live.live ? sdk.T("GA Live：启动电脑控制中（点击停止）", "GA Live: starting computer control (stop)") : live.control_run && live.audio_mode === "unsupported" ? sdk.T("GA Live：电脑控制 · 请打字（不支持语音）", "GA Live: computer control · type only (no audio support)") : live.control_run && live.audio_mode === "off" ? sdk.T("GA Live：电脑控制 · 仅文字（点击停止）", "GA Live: computer control · text only (stop)") : live.control_run ? sdk.T("GA Live：电脑控制（点击停止）", "GA Live: computer control (click to stop)") : live.live && live.audio_mode === "unsupported" ? sdk.T("GA Live：录制中 · 模型不接收音频", "GA Live: recording · model cannot receive audio") : live.live && live.continuous ? live.audio_mode === "off" ? sdk.T("GA Live：持续观察 · 仅画面", "GA Live: continuous · video only") : sdk.T("GA Live：持续观察 · 语音引导", "GA Live: continuous · voice guidance") : live.live && live.audio_mode === "off" ? sdk.T("GA Live：仅画面（未录音）", "GA Live: video only (mic off)") : live.live && live.audio_mode === "transcribe" ? sdk.T("GA Live：录制中 · 独立转写", "GA Live: recording · separate transcription") : live.live && live.audio_mode === "on" ? sdk.T("GA Live：音画录制中", "GA Live: recording audio and video") : live.live ? sdk.T("GA Live：录制中（点击关闭）", "GA Live: recording (click to stop)") : running ? sdk.T("GA Live：等待录制（点击关闭）", "GA Live: pending (click to turn off)") : sdk.T("GA Live：等待发送消息（点击关闭）", "GA Live: waiting for a message (click to turn off)");
    return /* @__PURE__ */ jsxRuntime.jsxs(jsxRuntime.Fragment, { children: [
      /* @__PURE__ */ jsxRuntime.jsxs(
        "button",
        {
          type: "button",
          role: "menuitemcheckbox",
          "aria-checked": known && live.enabled,
          className: "gah-menu-item",
          disabled: busy || !known || !live.enabled && (unavailable || live.live || !!live.control_run),
          onClick: () => live.enabled ? void toggle().catch((error) => api.notice(errText(error))) : setChoosing(true),
          title: known && live.error || (known && live.live ? live.audio_mode === "unsupported" ? sdk.T("录音保存在本地，当前模型只接收画面。点击关闭。", "Audio stays local. This model only receives frames. Click to stop.") : sdk.T("点击关闭 GA Live", "Click to stop GA Live") : sdk.T("选择麦克风、画面来源和模型", "Choose microphone, video source and models")),
          children: [
            /* @__PURE__ */ jsxRuntime.jsx(Icon, { on: known && live.live }),
            /* @__PURE__ */ jsxRuntime.jsx("span", { children: label })
          ]
        }
      ),
      choosing && /* @__PURE__ */ jsxRuntime.jsx(SourcePicker, { api, initial: live, running, busy, onClose: () => setChoosing(false), onStart: toggle })
    ] });
  }
  function GaLivePlugin({ api }) {
    react.useEffect(() => api.mount("composer-menu", /* @__PURE__ */ jsxRuntime.jsx(MenuItem, { api })), [api]);
    return null;
  }
  sdk.defineReact("ga-live", GaLivePlugin);
})(GAH.jsxRuntime, GAH.React, GAH);
