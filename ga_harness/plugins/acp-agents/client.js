(function(jsxRuntime, react, sdk) {
  "use strict";
  GAH.useHostMeta ?? (GAH.useHostMeta = GAH.useHost);
  GAH.useHostSelector ?? (GAH.useHostSelector = (select) => select(GAH.useHost()));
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
  const optionRequests = /* @__PURE__ */ new Map();
  const optionData = /* @__PURE__ */ new Map();
  function loadOptions(api, agent, refresh = false) {
    let request = optionRequests.get(agent);
    if (!request || refresh) {
      request = api.get(`options?agent=${encodeURIComponent(agent)}${refresh ? "&refresh=1" : ""}`).then((data) => {
        optionData.set(agent, data);
        return data;
      });
      request.catch(() => {
        if (optionRequests.get(agent) === request) optionRequests.delete(agent);
      });
      optionRequests.set(agent, request);
    }
    return request;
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
      loadOptions(api, binding.agent, retry > 0).then((data) => {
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
    const { state } = sdk.useHostMeta();
    return state.session_id ? /* @__PURE__ */ jsxRuntime.jsx(BoundPicker, { api, sid: state.session_id, running: !!state.running, children }, state.session_id) : /* @__PURE__ */ jsxRuntime.jsx(jsxRuntime.Fragment, { children });
  }
  const ICONS = { claude: "C", codex: "X", agy: "A", opencode: "O", gemini: "G", kiro: "K" };
  function AgentIcon({ agent }) {
    return /* @__PURE__ */ jsxRuntime.jsx("span", { className: `acp-icon acp-icon-${agent.id}`, "aria-hidden": "true", children: ICONS[agent.id] || agent.name.slice(0, 1).toUpperCase() });
  }
  const nameOf = (option, value) => {
    var _a;
    return value && ((_a = option == null ? void 0 : option.options.find((o) => o.value === value)) == null ? void 0 : _a.name) || value || "";
  };
  const matchText = (q, ...texts) => !q || texts.some((s) => !!s && s.toLowerCase().includes(q));
  function Channel({ api, agent, open, toggle, bound, locked, q, pick, setEffortNow }) {
    var _a, _b, _c;
    const isBound = !!(bound == null ? void 0 : bound.enabled) && bound.agent === agent.id;
    const [options, setOptions] = react.useState(optionData.get(agent.id) || null);
    const [error, setError] = react.useState("");
    const [retry, setRetry] = react.useState(0);
    const [effort, setEffort] = react.useState(isBound ? (bound == null ? void 0 : bound.effort) || "" : "");
    react.useEffect(() => {
      if (!open || !agent.available) return;
      let current = true;
      if (retry) setOptions(null);
      setError("");
      loadOptions(api, agent.id, retry > 0).then((data) => {
        if (current) setOptions(data);
      }).catch((err) => {
        if (current) setError(sdk.errorText(err));
      });
      return () => {
        current = false;
      };
    }, [api, agent.id, agent.available, open, retry]);
    const loading = open && agent.available && !options && !error;
    const status = !agent.available ? sdk.T("未安装", "not installed") : isBound ? sdk.T("使用中", "in use") + ((bound == null ? void 0 : bound.model) ? " · " + nameOf(options == null ? void 0 : options.model, bound.model) : "") : "@" + agent.id;
    const models = ((_a = options == null ? void 0 : options.model) == null ? void 0 : _a.options) || [];
    const shownModels = matchText(q, agent.id, agent.name) ? models : models.filter((m) => matchText(q, m.value, m.name));
    const defaultName = nameOf(options == null ? void 0 : options.model, (_b = options == null ? void 0 : options.model) == null ? void 0 : _b.current);
    const efforts = ((_c = options == null ? void 0 : options.effort) == null ? void 0 : _c.options) || [];
    const chooseEffort = (value) => {
      setEffort(value);
      if (isBound) setEffortNow(value);
    };
    const currentModel = isBound ? (bound == null ? void 0 : bound.model) || "" : null;
    return /* @__PURE__ */ jsxRuntime.jsxs("div", { className: `acp-channel${open ? " open" : ""}${isBound ? " bound" : ""}`, "data-agent-id": agent.id, children: [
      /* @__PURE__ */ jsxRuntime.jsxs(
        "button",
        {
          type: "button",
          className: "gah-picker-option acp-channel-row",
          "aria-expanded": open,
          disabled: !agent.available,
          title: agent.available ? (agent.command || "") + sdk.T("\n也可在消息开头写 @", "\nOr start a message with @") + agent.id : sdk.T("未找到命令：", "Command not found: ") + (agent.command || "").split(" ")[0],
          onClick: toggle,
          children: [
            /* @__PURE__ */ jsxRuntime.jsx(AgentIcon, { agent }),
            /* @__PURE__ */ jsxRuntime.jsx("span", { className: "acp-channel-name", children: agent.name }),
            /* @__PURE__ */ jsxRuntime.jsx("small", { className: "acp-channel-status", children: status }),
            agent.available ? /* @__PURE__ */ jsxRuntime.jsx("span", { className: "acp-caret", "aria-hidden": "true", children: /* @__PURE__ */ jsxRuntime.jsx("svg", { viewBox: "0 0 16 16", width: "14", height: "14", children: /* @__PURE__ */ jsxRuntime.jsx("path", { d: "M6 3.5 10.5 8 6 12.5", fill: "none", stroke: "currentColor", strokeWidth: "1.8", strokeLinecap: "round", strokeLinejoin: "round" }) }) }) : null
          ]
        }
      ),
      open ? /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "acp-channel-body", children: [
        loading ? /* @__PURE__ */ jsxRuntime.jsx("div", { className: "acp-channel-note", children: sdk.T("正在读取模型…（首次需要启动该 Agent）", "Loading models… (starts the agent the first time)") }) : null,
        error ? /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "acp-channel-note acp-error", title: error, children: [
          sdk.T("读取失败：", "Could not load: "),
          error,
          /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", className: "acp-link", onClick: () => setRetry((n) => n + 1), children: sdk.T("重试", "Retry") })
        ] }) : null,
        options && efforts.length ? /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "acp-efforts", role: "group", "aria-label": sdk.T("推理强度", "Reasoning effort"), children: [
          /* @__PURE__ */ jsxRuntime.jsx("span", { className: "acp-efforts-label", children: sdk.T("强度", "Effort") }),
          [{ value: "", name: sdk.T("默认", "Default") }, ...efforts].map((o) => {
            var _a2;
            return /* @__PURE__ */ jsxRuntime.jsx(
              "button",
              {
                type: "button",
                className: `acp-chip${effort === o.value ? " active" : ""}`,
                "aria-pressed": effort === o.value,
                disabled: locked,
                title: o.value ? o.name : sdk.T("Agent 默认：", "Agent default: ") + (nameOf(options.effort, (_a2 = options.effort) == null ? void 0 : _a2.current) || "—"),
                onClick: () => chooseEffort(o.value),
                children: o.name
              },
              o.value || "_"
            );
          })
        ] }) : null,
        options ? /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "acp-models", role: "listbox", "aria-label": agent.name + sdk.T(" 模型", " models"), children: [
          matchText(q, agent.id, agent.name) ? /* @__PURE__ */ jsxRuntime.jsxs(
            "button",
            {
              type: "button",
              role: "option",
              "aria-selected": currentModel === "",
              className: `gah-picker-option acp-model${currentModel === "" ? " active" : ""}`,
              disabled: locked,
              onClick: () => pick(agent.id, "", effort),
              children: [
                /* @__PURE__ */ jsxRuntime.jsx("span", { children: sdk.T("跟随 Agent 默认", "Agent default") }),
                defaultName ? /* @__PURE__ */ jsxRuntime.jsx("small", { children: defaultName }) : null
              ]
            }
          ) : null,
          shownModels.map((m) => /* @__PURE__ */ jsxRuntime.jsxs(
            "button",
            {
              type: "button",
              role: "option",
              "aria-selected": currentModel === m.value,
              className: `gah-picker-option acp-model${currentModel === m.value ? " active" : ""}`,
              disabled: locked,
              title: m.value,
              onClick: () => pick(agent.id, m.value, effort),
              children: [
                /* @__PURE__ */ jsxRuntime.jsx("span", { children: m.name }),
                m.name !== m.value ? /* @__PURE__ */ jsxRuntime.jsx("small", { children: m.value }) : null
              ]
            },
            m.value
          )),
          !models.length ? /* @__PURE__ */ jsxRuntime.jsx("div", { className: "acp-channel-note", children: sdk.T("该 Agent 未提供模型列表，将使用它的默认模型。", "This agent lists no models; its default is used.") }) : null,
          /* @__PURE__ */ jsxRuntime.jsxs(
            "button",
            {
              type: "button",
              className: "acp-link acp-channel-refresh",
              disabled: loading,
              onClick: () => setRetry((n) => n + 1),
              children: [
                "↻ ",
                sdk.T("刷新模型列表", "Refresh models")
              ]
            }
          )
        ] }) : null
      ] }) : null
    ] });
  }
  function AgentMenu({ api, close, query }) {
    const { state } = sdk.useHostMeta();
    const [retry, setRetry] = react.useState(0);
    const [busy, setBusy] = react.useState(false);
    const [bound, setBound] = react.useState(null);
    const [openId, setOpenId] = react.useState(null);
    const agents = useAgents(api, retry);
    const sid = state.session_id;
    react.useEffect(() => {
      if (!sid) return;
      let current = true;
      api.get(`direct?session_id=${encodeURIComponent(sid)}`).then((data) => {
        if (!current) return;
        const b = data;
        setBound(b);
        if (b.enabled && b.agent) setOpenId((id) => id ?? b.agent);
      }).catch(() => {
        if (current) setBound(null);
      });
      const listen = (event) => {
        const { sid: changed, binding } = event.detail;
        if (changed === sid) setBound(binding);
      };
      bindings.addEventListener("change", listen);
      return () => {
        current = false;
        bindings.removeEventListener("change", listen);
      };
    }, [api, sid]);
    const q = typeof query === "string" ? query.trim().toLowerCase() : "";
    const shown = agents.filter((a) => {
      var _a, _b;
      return matchText(q, a.id, a.name) || (((_b = (_a = optionData.get(a.id)) == null ? void 0 : _a.model) == null ? void 0 : _b.options) || []).some((m) => matchText(q, m.value, m.name));
    });
    if (!sid) return null;
    if (!shown.length && q) return /* @__PURE__ */ jsxRuntime.jsx("p", { className: "acp-menu-empty", children: sdk.T("没有匹配的 Agent 或模型", "No matching agents or models") });
    const locked = busy || !!state.running;
    async function save(changes, done) {
      if (!sid || locked) return;
      setBusy(true);
      try {
        await bind(api, sid, changes);
        if (done) close == null ? void 0 : close();
      } catch (err) {
        api.notice(sdk.errorText(err));
      } finally {
        setBusy(false);
      }
    }
    const autoOpen = q && shown.length === 1 ? shown[0].id : null;
    return /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "acp-menu", children: [
      /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "acp-menu-title", children: [
        /* @__PURE__ */ jsxRuntime.jsx("span", { children: sdk.T("选中 Agent 后，本对话由它接管", "Picking an agent hands this chat to it") }),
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
      shown.map((a) => /* @__PURE__ */ jsxRuntime.jsx(
        Channel,
        {
          api,
          agent: a,
          q,
          bound,
          locked,
          open: (openId ?? autoOpen) === a.id,
          toggle: () => setOpenId((id) => (id ?? autoOpen) === a.id ? "" : a.id),
          pick: (agent, model, effort) => save({ agent, model, effort }, true),
          setEffortNow: (effort) => save({ effort })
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
