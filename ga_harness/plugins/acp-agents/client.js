(function(jsxRuntime, react, sdk) {
  "use strict";
  function OptionSelect({ option, value, label, disabled, onChange }) {
    var _a, _b;
    if (!((_a = option == null ? void 0 : option.options) == null ? void 0 : _a.length)) return null;
    const choices = value && !option.options.some((o) => o.value === value) ? [{ value, name: value }, ...option.options] : option.options;
    const current = option.current && (((_b = option.options.find((o) => o.value === option.current)) == null ? void 0 : _b.name) || option.current);
    return /* @__PURE__ */ jsxRuntime.jsxs(
      "select",
      {
        className: "acp-select",
        value: value || "",
        disabled,
        "aria-label": label,
        title: label,
        onChange: (event) => onChange(event.target.value),
        children: [
          /* @__PURE__ */ jsxRuntime.jsx("option", { value: "", children: current ? sdk.T("默认：", "Default: ") + current : label }),
          choices.map((o) => /* @__PURE__ */ jsxRuntime.jsx("option", { value: o.value, children: o.name }, o.value))
        ]
      }
    );
  }
  function AgentOptions({ api, binding, disabled, save }) {
    const [options, setOptions] = react.useState(null);
    const [error, setError] = react.useState("");
    const [retry, setRetry] = react.useState(0);
    react.useEffect(() => {
      let current = true;
      setOptions(null);
      setError("");
      api.get(`options?agent=${encodeURIComponent(binding.agent)}${retry ? "&refresh=1" : ""}`).then((data) => {
        if (current) setOptions(data);
      }).catch((err) => {
        if (current) setError(sdk.errorText(err));
      });
      return () => {
        current = false;
      };
    }, [api, binding.agent, retry]);
    const loading = !options && !error;
    const refresh = sdk.T("刷新模型与强度选项", "Refresh model and effort options");
    return /* @__PURE__ */ jsxRuntime.jsxs(jsxRuntime.Fragment, { children: [
      /* @__PURE__ */ jsxRuntime.jsx(
        OptionSelect,
        {
          option: options == null ? void 0 : options.model,
          value: binding.model,
          disabled: disabled || loading,
          label: sdk.T("Agent 模型", "Agent model"),
          onChange: (model) => save({ model })
        }
      ),
      /* @__PURE__ */ jsxRuntime.jsx(
        OptionSelect,
        {
          option: options == null ? void 0 : options.effort,
          value: binding.effort,
          disabled: disabled || loading,
          label: sdk.T("推理强度", "Reasoning effort"),
          onChange: (effort) => save({ effort })
        }
      ),
      /* @__PURE__ */ jsxRuntime.jsx(
        "button",
        {
          type: "button",
          className: "acp-refresh",
          disabled: disabled || loading,
          onClick: () => setRetry((n) => n + 1),
          title: error || refresh,
          "aria-label": refresh,
          children: loading ? "…" : error ? sdk.T("重试", "Retry") : "↻"
        }
      ),
      error ? /* @__PURE__ */ jsxRuntime.jsx("span", { className: "acp-error", role: "status", title: error, children: sdk.T("选项读取失败", "Could not load options") }) : null
    ] });
  }
  function DirectSwitch({ api, sid, running, children }) {
    const [binding, setBinding] = react.useState(null);
    const [agents, setAgents] = react.useState([]);
    const [busy, setBusy] = react.useState(false);
    const [failed, setFailed] = react.useState(false);
    const [retry, setRetry] = react.useState(0);
    react.useEffect(() => {
      let current = true;
      api.get(`direct?session_id=${encodeURIComponent(sid)}`).then((data) => {
        if (current) {
          setBinding(data);
          setFailed(false);
        }
      }).catch(() => {
        if (current) setFailed(true);
      });
      return () => {
        current = false;
      };
    }, [api, sid, running, retry]);
    react.useEffect(() => {
      let current = true;
      api.get("agents").then((data) => {
        if (current) setAgents(data.items || []);
      }).catch((err) => {
        if (current) api.notice(sdk.errorText(err));
      });
      return () => {
        current = false;
      };
    }, [api, retry]);
    async function save(changes) {
      if (!binding || failed || busy || running) return;
      setBusy(true);
      try {
        setBinding(await api.post("direct", { session_id: sid, ...changes }));
      } catch (err) {
        api.notice(sdk.errorText(err));
      } finally {
        setBusy(false);
      }
    }
    if (failed || !binding) {
      return /* @__PURE__ */ jsxRuntime.jsxs("span", { className: "acp-controls", children: [
        /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", className: "acp-agent", disabled: !failed, onClick: () => setRetry((n) => n + 1), children: failed ? sdk.T("重读 ACP 状态", "Reload ACP state") : sdk.T("读取中…", "Loading…") }),
        children
      ] });
    }
    const enabled = binding.enabled && !!binding.agent;
    const disabled = busy || running;
    const known = agents.some((a) => a.id === binding.agent);
    return /* @__PURE__ */ jsxRuntime.jsxs("span", { className: "acp-controls", children: [
      /* @__PURE__ */ jsxRuntime.jsxs(
        "select",
        {
          className: "acp-agent" + (enabled ? " active" : ""),
          value: enabled ? binding.agent : "",
          disabled,
          "aria-label": sdk.T("回复者", "Replies with"),
          title: enabled ? sdk.T("由该 ACP Agent 回复；切回 GAH 保留其对话", "This ACP agent replies; switching to GAH keeps its conversation") : sdk.T("选择一个 ACP Agent 直接回复", "Pick an ACP agent to reply directly"),
          onChange: (event) => save({ agent: event.target.value }),
          children: [
            /* @__PURE__ */ jsxRuntime.jsx("option", { value: "", children: "GAH" }),
            enabled && !known ? /* @__PURE__ */ jsxRuntime.jsx("option", { value: binding.agent, children: binding.agent }) : null,
            agents.map((a) => /* @__PURE__ */ jsxRuntime.jsxs(
              "option",
              {
                value: a.id,
                disabled: !a.available,
                title: a.available ? a.command || "" : sdk.T("未找到命令：", "Command not found: ") + (a.command || "").split(" ")[0],
                children: [
                  a.name,
                  a.available ? "" : sdk.T("（未安装）", " (not installed)")
                ]
              },
              a.id
            ))
          ]
        }
      ),
      enabled ? /* @__PURE__ */ jsxRuntime.jsx(AgentOptions, { api, binding, disabled, save }) : children
    ] });
  }
  function AcpPicker({ api, children }) {
    const { state } = sdk.useHost();
    return state.session_id ? /* @__PURE__ */ jsxRuntime.jsx(DirectSwitch, { api, sid: state.session_id, running: !!state.running, children }, state.session_id) : /* @__PURE__ */ jsxRuntime.jsx(jsxRuntime.Fragment, { children });
  }
  function Panel() {
    return null;
  }
  Panel.setup = (api) => {
    try {
      api.slots.wrap("web-models/picker", ({ children }) => /* @__PURE__ */ jsxRuntime.jsx(AcpPicker, { api, children }));
    } catch {
      api.notice(sdk.T(
        "ACP 直聊需要更新 GAH 前端（缺少 web-models/picker 插槽）。",
        "Update the GAH frontend to use ACP direct chat (web-models/picker slot required)."
      ));
    }
  };
  sdk.defineReact("acp-agents", Panel);
})(GAH.jsxRuntime, GAH.React, GAH);
