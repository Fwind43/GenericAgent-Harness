(function(jsxRuntime, react, sdk) {
  "use strict";
  let agentList = null;
  function loadAgents(api, refresh = false) {
    if (!agentList || refresh) {
      agentList = api.get("agents").then((data) => data.items || []);
      agentList.catch(() => {
        agentList = null;
      });
    }
    return agentList;
  }
  function useAgents(api, retry = 0) {
    const [agents, setAgents] = react.useState([]);
    react.useEffect(() => {
      let current = true;
      loadAgents(api, retry > 0).then((items) => {
        if (current) setAgents(items);
      }).catch((err) => {
        if (current) api.notice(sdk.errorText(err));
      });
      return () => {
        current = false;
      };
    }, [api, retry]);
    return agents;
  }
  const bindings = new EventTarget();
  function announce(sid, binding) {
    bindings.dispatchEvent(new CustomEvent("change", { detail: { sid, binding } }));
  }
  async function bind(api, sid, changes) {
    const binding = await api.post("direct", { session_id: sid, ...changes });
    announce(sid, binding);
    return binding;
  }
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
  function BoundPicker({ api, sid, running, children }) {
    const [binding, setBinding] = react.useState(null);
    const [busy, setBusy] = react.useState(false);
    const agents = useAgents(api);
    react.useEffect(() => {
      let current = true;
      api.get(`direct?session_id=${encodeURIComponent(sid)}`).then((data) => {
        if (current) setBinding(data);
      }).catch(() => {
        if (current) setBinding(null);
      });
      return () => {
        current = false;
      };
    }, [api, sid, running]);
    react.useEffect(() => {
      const listen = (event) => {
        const { sid: changed, binding: next } = event.detail;
        if (changed === sid) setBinding(next);
      };
      bindings.addEventListener("change", listen);
      return () => bindings.removeEventListener("change", listen);
    }, [sid]);
    if (!(binding == null ? void 0 : binding.enabled) || !binding.agent) return /* @__PURE__ */ jsxRuntime.jsx(jsxRuntime.Fragment, { children });
    async function save(changes) {
      if (busy || running) return;
      setBusy(true);
      try {
        await bind(api, sid, changes);
      } catch (err) {
        api.notice(sdk.errorText(err));
      } finally {
        setBusy(false);
      }
    }
    const disabled = busy || running;
    const known = agents.some((a) => a.id === binding.agent);
    return /* @__PURE__ */ jsxRuntime.jsxs("span", { className: "acp-controls", children: [
      /* @__PURE__ */ jsxRuntime.jsxs(
        "select",
        {
          className: "acp-agent active",
          value: binding.agent,
          disabled,
          "aria-label": sdk.T("回复者", "Replies with"),
          title: sdk.T("由该 ACP Agent 回复；选 GAH 切回模型，Agent 对话会保留", "This ACP agent replies; pick GAH to switch back — its conversation is kept"),
          onChange: (event) => save({ agent: event.target.value }),
          children: [
            /* @__PURE__ */ jsxRuntime.jsx("option", { value: "", children: "GAH" }),
            known ? null : /* @__PURE__ */ jsxRuntime.jsx("option", { value: binding.agent, children: binding.agent }),
            agents.map((a) => /* @__PURE__ */ jsxRuntime.jsx("option", { value: a.id, disabled: !a.available, children: a.name }, a.id))
          ]
        }
      ),
      /* @__PURE__ */ jsxRuntime.jsx(AgentOptions, { api, binding, disabled, save })
    ] });
  }
  function AcpPicker({ api, children }) {
    const { state } = sdk.useHost();
    return state.session_id ? /* @__PURE__ */ jsxRuntime.jsx(BoundPicker, { api, sid: state.session_id, running: !!state.running, children }, state.session_id) : /* @__PURE__ */ jsxRuntime.jsx(jsxRuntime.Fragment, { children });
  }
  function AgentMenu({ api, close, query }) {
    const { state } = sdk.useHost();
    const [retry, setRetry] = react.useState(0);
    const [busy, setBusy] = react.useState(false);
    const agents = useAgents(api, retry);
    const sid = state.session_id;
    const q = typeof query === "string" ? query.trim().toLowerCase() : "";
    const shown = agents.filter((a) => !q || a.id.includes(q) || a.name.toLowerCase().includes(q));
    if (!sid || !shown.length && q) return null;
    async function pick(agent) {
      if (!sid || busy || state.running || !agent.available) return;
      setBusy(true);
      try {
        await bind(api, sid, { agent: agent.id });
        close == null ? void 0 : close();
      } catch (err) {
        api.notice(sdk.errorText(err));
      } finally {
        setBusy(false);
      }
    }
    return /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "acp-menu", children: [
      /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "acp-menu-title", children: [
        /* @__PURE__ */ jsxRuntime.jsx("span", { children: sdk.T("ACP Agent", "ACP agents") }),
        /* @__PURE__ */ jsxRuntime.jsx(
          "button",
          {
            type: "button",
            className: "acp-refresh",
            title: sdk.T("重新检测已安装的 Agent", "Detect installed agents again"),
            onClick: () => setRetry((n) => n + 1),
            children: "↻"
          }
        )
      ] }),
      shown.map((a) => /* @__PURE__ */ jsxRuntime.jsxs(
        "button",
        {
          type: "button",
          className: "gah-picker-option acp-menu-item",
          "data-agent-id": a.id,
          disabled: busy || !!state.running || !a.available,
          title: a.available ? (a.command || "") + sdk.T("\n也可在消息开头写 @", "\nOr start a message with @") + a.id : sdk.T("未找到命令：", "Command not found: ") + (a.command || "").split(" ")[0],
          onClick: () => pick(a),
          children: [
            /* @__PURE__ */ jsxRuntime.jsx("span", { children: a.name }),
            /* @__PURE__ */ jsxRuntime.jsx("small", { children: a.available ? "@" + a.id : sdk.T("未安装", "not installed") })
          ]
        },
        a.id
      ))
    ] });
  }
  function Mentions({ api }) {
    const agents = useAgents(api);
    const [draft, setDraft] = react.useState("");
    const [focused, setFocused] = react.useState(false);
    const [active, setActive] = react.useState(0);
    const [dismissed, setDismissed] = react.useState(false);
    react.useEffect(() => api.onHost("composer-draft", (value) => {
      setDraft(value);
      setActive(0);
      setDismissed(false);
    }), [api]);
    react.useEffect(() => api.onHost("composer-focus", setFocused), [api]);
    const match = /^\s*@([a-z0-9_-]*)$/i.exec(draft);
    const q = match ? match[1].toLowerCase() : "";
    const items = match && focused && !dismissed ? agents.filter((a) => a.available && (a.id.startsWith(q) || a.name.toLowerCase().startsWith(q))) : [];
    const selected = Math.min(active, Math.max(items.length - 1, 0));
    const pick = (index) => {
      const item = items[index];
      if (item) sdk.host.emit("draft", `@${item.id} `);
    };
    react.useEffect(() => api.onHost("composer-key", (event) => {
      if (!items.length || event.nativeEvent.isComposing || event.nativeEvent.keyCode === 229) return;
      if (event.key === "ArrowDown" || event.key === "ArrowUp") setActive((selected + (event.key === "ArrowDown" ? 1 : items.length - 1)) % items.length);
      else if (event.key === "Tab" || event.key === "Enter" && !event.shiftKey) pick(selected);
      else if (event.key === "Escape") setDismissed(true);
      else return;
      event.preventDefault();
      event.stopPropagation();
    }), [api, items, selected]);
    return /* @__PURE__ */ jsxRuntime.jsx(sdk.PluginSlot, { api, name: "composer-top", children: /* @__PURE__ */ jsxRuntime.jsx("div", { className: "acp-mention-anchor", children: items.length ? /* @__PURE__ */ jsxRuntime.jsx("div", { className: "acp-mention", role: "listbox", "aria-label": sdk.T("ACP Agent", "ACP agents"), children: items.map((a, index) => /* @__PURE__ */ jsxRuntime.jsxs(
      "div",
      {
        className: "acp-mention-item" + (index === selected ? " active" : ""),
        role: "option",
        "aria-selected": index === selected,
        onMouseDown: (event) => {
          event.preventDefault();
          pick(index);
        },
        children: [
          /* @__PURE__ */ jsxRuntime.jsxs("span", { children: [
            "@",
            a.id
          ] }),
          /* @__PURE__ */ jsxRuntime.jsxs("small", { children: [
            a.name,
            sdk.T(" · 本条消息交给它", " · sends this message to it")
          ] })
        ]
      },
      a.id
    )) }) : null }) });
  }
  function Panel({ api }) {
    return /* @__PURE__ */ jsxRuntime.jsx(Mentions, { api });
  }
  Panel.setup = (api) => {
    try {
      api.slots.wrap("web-models/picker", ({ children }) => /* @__PURE__ */ jsxRuntime.jsx(AcpPicker, { api, children }));
      api.slots.add("web-models/picker-menu", (props) => /* @__PURE__ */ jsxRuntime.jsx(AgentMenu, { api, close: typeof props.close === "function" ? props.close : void 0, query: props.query }));
    } catch {
      api.notice(sdk.T(
        "ACP Agent 需要更新 GAH 前端（缺少 web-models/picker 插槽）。",
        "Update the GAH frontend to use ACP agents (web-models/picker slots required)."
      ));
    }
  };
  sdk.defineReact("acp-agents", Panel);
})(GAH.jsxRuntime, GAH.React, GAH);
