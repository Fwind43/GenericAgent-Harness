(function(jsxRuntime, react, sdk) {
  "use strict";
  function SourcePicker({ api, initial, busy, onClose, onStart }) {
    const demo = initial.demo;
    const [audio, setAudio] = react.useState(demo && initial.audio !== "none" ? "default" : initial.audio);
    const [video, setVideo] = react.useState(initial.video);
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
    const missingMic = !["default", "none", ...inputs.audio].includes(audio);
    const missingVideo = !["screen", "camera", ...inputs.video].includes(video);
    const blocked = busy || loading || missingMic || missingVideo;
    const title = sdk.T("GA Live · 选择来源", "GA Live · Choose sources");
    const unavailable = sdk.T("不可用", "Unavailable");
    return /* @__PURE__ */ jsxRuntime.jsxs(sdk.Modal, { className: "gah-ask ga-live-picker", label: title, busy, onClose, children: [
      /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "dialog-head", children: [
        /* @__PURE__ */ jsxRuntime.jsx("h2", { children: title }),
        !demo && /* @__PURE__ */ jsxRuntime.jsx("button", { className: "secondary", type: "button", disabled: loading || busy, onClick: () => setRefresh((n) => n + 1), children: loading ? sdk.T("检测中…", "Checking…") : sdk.T("刷新设备", "Refresh devices") })
      ] }),
      /* @__PURE__ */ jsxRuntime.jsxs("form", { className: "dialog-content", onSubmit: (event) => {
        event.preventDefault();
        if (!blocked) void onStart({ audio, video }).catch((reason) => setError(reason instanceof Error ? reason.message : String(reason)));
      }, children: [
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
        /* @__PURE__ */ jsxRuntime.jsxs("p", { className: "model-help", children: [
          audio === "none" ? sdk.T("仅录制画面，麦克风关闭。每轮会将最新画面发送给模型。", "Microphone off. Only video is recorded. Each turn sends the latest frame to the model.") : sdk.T("每轮会将新音频和最新画面发送给模型。不支持音频的模型只接收画面。", "Each turn sends new audio and the latest frame to the model. Models without audio input receive frames only."),
          " ",
          sdk.T("录制从当前或下一次任务开始，文件保存在本机。自动续听可能产生额外费用。", "Recording starts with the current or next task and is saved locally. Additional turns may incur charges.")
        ] }),
        error && /* @__PURE__ */ jsxRuntime.jsx("p", { role: "alert", className: "model-help", children: error }),
        /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "model-actions", children: [
          /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", className: "secondary", disabled: busy, onClick: onClose, children: sdk.T("取消", "Cancel") }),
          /* @__PURE__ */ jsxRuntime.jsx("button", { type: "submit", disabled: blocked, children: busy ? sdk.T("开启中…", "Starting…") : sdk.T("开启 GA Live", "Turn on GA Live") })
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
    const { state } = sdk.useHost();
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
          if (data.enabled && running || data.live) timer = window.setTimeout(refresh, 1500);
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
    const toggle = async (choice) => {
      if (api.state().session_id !== sid || busy) return;
      setBusy(true);
      try {
        const data = await api.post("toggle", { session_id: sid, enabled: !!choice, ...choice });
        setLive({ ...OFF, ...data });
        setChoosing(false);
      } finally {
        setBusy(false);
      }
    };
    const label = unavailable ? sdk.T("GA Live：状态暂不可用", "GA Live: status unavailable") : !known ? sdk.T("GA Live：读取状态中…", "GA Live: checking…") : !live.enabled && live.live ? sdk.T("GA Live：停止中…", "GA Live: stopping…") : !live.enabled ? sdk.T("开启 GA Live…", "Turn on GA Live…") : live.error ? sdk.T("GA Live：录制失败（点击关闭）", "GA Live: failed (click to turn off)") : live.live && live.audio_mode === "unsupported" ? sdk.T("录制中 · 模型不接收音频", "Recording · model cannot receive audio") : live.live && live.audio_mode === "off" ? sdk.T("GA Live：仅画面（未录音）", "GA Live: video only (mic off)") : live.live && live.audio_mode === "on" ? sdk.T("GA Live：音画录制中", "GA Live: recording audio and video") : live.live ? sdk.T("GA Live：录制中（点击关闭）", "GA Live: recording (click to stop)") : running ? sdk.T("GA Live：等待录制（点击关闭）", "GA Live: pending (click to turn off)") : sdk.T("GA Live：等待发送消息（点击关闭）", "GA Live: waiting for a message (click to turn off)");
    return /* @__PURE__ */ jsxRuntime.jsxs(jsxRuntime.Fragment, { children: [
      /* @__PURE__ */ jsxRuntime.jsxs(
        "button",
        {
          type: "button",
          role: "menuitemcheckbox",
          "aria-checked": known && live.enabled,
          className: "gah-menu-item",
          disabled: busy || !known || !live.enabled && (unavailable || live.live),
          onClick: () => live.enabled ? void toggle().catch((error) => api.notice(errText(error))) : setChoosing(true),
          title: known && live.error || (known && live.live ? live.audio_mode === "unsupported" ? sdk.T("录音保存在本地，当前模型只接收画面。点击关闭。", "Audio stays local. This model only receives frames. Click to stop.") : sdk.T("点击关闭 GA Live", "Click to stop GA Live") : sdk.T("选择麦克风和画面来源", "Choose microphone and video source")),
          children: [
            /* @__PURE__ */ jsxRuntime.jsx(Icon, { on: known && live.live }),
            /* @__PURE__ */ jsxRuntime.jsx("span", { children: label })
          ]
        }
      ),
      choosing && /* @__PURE__ */ jsxRuntime.jsx(SourcePicker, { api, initial: live, busy, onClose: () => setChoosing(false), onStart: toggle })
    ] });
  }
  function GaLivePlugin({ api }) {
    react.useEffect(() => api.mount("composer-menu", /* @__PURE__ */ jsxRuntime.jsx(MenuItem, { api })), [api]);
    return null;
  }
  sdk.defineReact("ga-live", GaLivePlugin);
})(GAH.jsxRuntime, GAH.React, GAH);
