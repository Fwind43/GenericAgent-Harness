(function(jsxRuntime, react, sdk) {
  "use strict";
  GAH.useHostMeta ?? (GAH.useHostMeta = GAH.useHost);
  GAH.useHostSelector ?? (GAH.useHostSelector = (select) => select(GAH.useHost()));
  function memberSession(m) {
    const slots = m.threads || [];
    if (m.session) {
      const slot = slots.find((t) => t.session === m.session) || slots[0];
      return {
        session: m.session,
        thread: (slot == null ? void 0 : slot.thread) || m.last_thread || "main",
        title: (slot == null ? void 0 : slot.title) || m.last_thread || "",
        status: m.status,
        runs: m.runs ?? (slot == null ? void 0 : slot.runs) ?? 0,
        error: m.error || (slot == null ? void 0 : slot.error) || ""
      };
    }
    const picked = slots.find((t) => t.status === "running" || t.status === "starting") || slots.find((t) => t.thread === m.last_thread) || slots[slots.length - 1];
    if (!(picked == null ? void 0 : picked.session)) return null;
    return {
      session: picked.session,
      thread: picked.thread,
      title: picked.title || picked.thread,
      status: picked.status,
      runs: picked.runs,
      error: picked.error || ""
    };
  }
  function groupModels(rows) {
    const groups = /* @__PURE__ */ new Map();
    const seen = /* @__PURE__ */ new Set();
    for (const r of rows) {
      const value = r.key || r.name;
      if (seen.has(value)) continue;
      seen.add(value);
      const id = r.provider_id || r.provider || "";
      let g = groups.get(id);
      if (!g) groups.set(id, g = { label: r.provider || "", rows: [] });
      g.rows.push(r);
    }
    return [...groups.values()];
  }
  const DEFAULT_EFFORTS = ["low", "medium", "high", "xhigh", "max"];
  function splitAcpModel(value) {
    if (!value || !value.toLowerCase().startsWith("acp:")) return null;
    const rest = value.slice(4);
    const colon = rest.indexOf(":");
    const agent = (colon < 0 ? rest : rest.slice(0, colon)).trim().toLowerCase();
    if (!agent) return null;
    const subModel = colon < 0 ? "" : rest.slice(colon + 1).trim();
    return { agent, subModel };
  }
  const acpOptionCache = /* @__PURE__ */ new Map();
  const acpOptionFlights = /* @__PURE__ */ new Map();
  function fetchAcpOptions(api, agent, refresh = false) {
    if (!refresh) {
      const cached = acpOptionCache.get(agent);
      if (cached) return Promise.resolve(cached);
      const pending = acpOptionFlights.get(agent);
      if (pending) return pending;
    }
    const url = `/api/p/acp-agents/options?agent=${encodeURIComponent(agent)}${refresh ? "&refresh=1" : ""}`;
    const req = api.host.get(url).then(
      (data) => {
        acpOptionCache.set(agent, data);
        if (acpOptionFlights.get(agent) === req) acpOptionFlights.delete(agent);
        return data;
      },
      (err) => {
        if (acpOptionFlights.get(agent) === req) acpOptionFlights.delete(agent);
        throw err;
      }
    );
    acpOptionFlights.set(agent, req);
    return req;
  }
  const SwarmIcon = () => /* @__PURE__ */ jsxRuntime.jsxs("svg", { className: "gah-sw-icon", viewBox: "0 0 16 16", width: "14", height: "14", "aria-hidden": "true", fill: "none", stroke: "currentColor", strokeWidth: "1.4", children: [
    /* @__PURE__ */ jsxRuntime.jsx("circle", { cx: "8", cy: "3.2", r: "1.7" }),
    /* @__PURE__ */ jsxRuntime.jsx("circle", { cx: "3.2", cy: "12", r: "1.7" }),
    /* @__PURE__ */ jsxRuntime.jsx("circle", { cx: "12.8", cy: "12", r: "1.7" }),
    /* @__PURE__ */ jsxRuntime.jsx("path", { d: "M7 4.7 4.2 10.4M9 4.7l2.8 5.7M4.9 12h6.2", strokeLinecap: "round" })
  ] });
  const CheckIcon = () => /* @__PURE__ */ jsxRuntime.jsx("svg", { className: "gah-menu-check", viewBox: "0 0 16 16", width: "14", height: "14", "aria-hidden": "true", children: /* @__PURE__ */ jsxRuntime.jsx("path", { d: "m3.5 8.5 3 3 6-7", fill: "none", stroke: "currentColor", strokeWidth: "1.6", strokeLinecap: "round", strokeLinejoin: "round" }) });
  const PauseIcon = () => /* @__PURE__ */ jsxRuntime.jsxs("svg", { className: "gah-sw-btn-ico", viewBox: "0 0 16 16", width: "13", height: "13", "aria-hidden": "true", fill: "currentColor", children: [
    /* @__PURE__ */ jsxRuntime.jsx("rect", { x: "3.5", y: "3", width: "3", height: "10", rx: "1" }),
    /* @__PURE__ */ jsxRuntime.jsx("rect", { x: "9.5", y: "3", width: "3", height: "10", rx: "1" })
  ] });
  const PlayIcon = () => /* @__PURE__ */ jsxRuntime.jsx("svg", { className: "gah-sw-btn-ico", viewBox: "0 0 16 16", width: "13", height: "13", "aria-hidden": "true", fill: "currentColor", children: /* @__PURE__ */ jsxRuntime.jsx("path", { d: "M4.5 3.3a.8.8 0 0 1 1.2-.68l7.3 4.7a.8.8 0 0 1 0 1.36l-7.3 4.7a.8.8 0 0 1-1.2-.68V3.3Z" }) });
  const JumpIcon = () => /* @__PURE__ */ jsxRuntime.jsx("svg", { className: "gah-sw-btn-ico", viewBox: "0 0 16 16", width: "12", height: "12", "aria-hidden": "true", fill: "none", stroke: "currentColor", strokeWidth: "1.5", strokeLinecap: "round", strokeLinejoin: "round", children: /* @__PURE__ */ jsxRuntime.jsx("path", { d: "M6 3.5h6.5V10M12.5 3.5 5 11" }) });
  const BackIcon = () => /* @__PURE__ */ jsxRuntime.jsx("svg", { className: "gah-sw-btn-ico", viewBox: "0 0 16 16", width: "13", height: "13", "aria-hidden": "true", fill: "none", stroke: "currentColor", strokeWidth: "1.5", strokeLinecap: "round", strokeLinejoin: "round", children: /* @__PURE__ */ jsxRuntime.jsx("path", { d: "M9.5 3.5 5 8l4.5 4.5" }) });
  const SystemDotIcon = () => /* @__PURE__ */ jsxRuntime.jsxs("svg", { className: "gah-sw-sys-ico", viewBox: "0 0 16 16", width: "13", height: "13", "aria-hidden": "true", fill: "none", stroke: "currentColor", strokeWidth: "1.5", strokeLinecap: "round", strokeLinejoin: "round", children: [
    /* @__PURE__ */ jsxRuntime.jsx("circle", { cx: "8", cy: "8", r: "5.5" }),
    /* @__PURE__ */ jsxRuntime.jsx("path", { d: "M8 5.5v2.6l1.7 1.1" })
  ] });
  const TrashIcon = () => /* @__PURE__ */ jsxRuntime.jsx("svg", { className: "gah-sw-btn-ico", viewBox: "0 0 16 16", width: "13", height: "13", "aria-hidden": "true", fill: "none", stroke: "currentColor", strokeWidth: "1.4", strokeLinecap: "round", strokeLinejoin: "round", children: /* @__PURE__ */ jsxRuntime.jsx("path", { d: "M2.5 4.2h11M6 4.2V2.8a.8.8 0 0 1 .8-.8h2.4a.8.8 0 0 1 .8.8v1.4M12 4.2l-.6 8.6a1.2 1.2 0 0 1-1.2 1.1H5.8a1.2 1.2 0 0 1-1.2-1.1L4 4.2" }) });
  const ResetIcon = () => /* @__PURE__ */ jsxRuntime.jsxs("svg", { className: "gah-sw-btn-ico", viewBox: "0 0 16 16", width: "13", height: "13", "aria-hidden": "true", fill: "none", stroke: "currentColor", strokeWidth: "1.45", strokeLinecap: "round", strokeLinejoin: "round", children: [
    /* @__PURE__ */ jsxRuntime.jsx("path", { d: "M13 8a5 5 0 1 1-1.46-3.54" }),
    /* @__PURE__ */ jsxRuntime.jsx("path", { d: "M13 3.2v2.9h-2.9" })
  ] });
  const StopIcon = () => /* @__PURE__ */ jsxRuntime.jsx("svg", { className: "gah-sw-btn-ico", viewBox: "0 0 16 16", width: "11", height: "11", "aria-hidden": "true", fill: "currentColor", children: /* @__PURE__ */ jsxRuntime.jsx("rect", { x: "3.5", y: "3.5", width: "9", height: "9", rx: "1.5" }) });
  const CaretIcon = () => /* @__PURE__ */ jsxRuntime.jsx("svg", { className: "gah-sw-caret", viewBox: "0 0 10 10", width: "9", height: "9", "aria-hidden": "true", children: /* @__PURE__ */ jsxRuntime.jsx("path", { d: "M2 3.5l3 3 3-3", stroke: "currentColor", strokeWidth: "1.4", fill: "none", strokeLinecap: "round" }) });
  const CollapsePaneIcon = () => /* @__PURE__ */ jsxRuntime.jsxs("svg", { className: "gah-sw-btn-ico", viewBox: "0 0 16 16", width: "14", height: "14", "aria-hidden": "true", fill: "none", stroke: "currentColor", strokeWidth: "1.4", strokeLinecap: "round", strokeLinejoin: "round", children: [
    /* @__PURE__ */ jsxRuntime.jsx("rect", { x: "2.2", y: "2.8", width: "11.6", height: "10.4", rx: "2" }),
    /* @__PURE__ */ jsxRuntime.jsx("path", { d: "M9.6 2.8v10.4M6.2 6.4 7.8 8l-1.6 1.6" })
  ] });
  const SwarmMarkdown = react.memo(function SwarmMarkdown2({ text, className = "" }) {
    const ref = react.useRef(null);
    react.useLayoutEffect(() => {
      var _a;
      const node = ref.current;
      if (!node) return;
      if (typeof window !== "undefined" && ((_a = window.GAHOutput) == null ? void 0 : _a.setMarkdown)) {
        window.GAHOutput.setMarkdown(node, text);
      } else {
        node.textContent = text;
      }
    }, [text]);
    return /* @__PURE__ */ jsxRuntime.jsx("div", { ref, className: `${className} md`.trim() });
  });
  const FOLD_HEIGHT = 200;
  const FeedBody = react.memo(function FeedBody2({ text, expanded, onToggle }) {
    const wrapRef = react.useRef(null);
    const [overflows, setOverflows] = react.useState(null);
    react.useLayoutEffect(() => {
      var _a;
      const body = (_a = wrapRef.current) == null ? void 0 : _a.firstElementChild;
      if (!body) return;
      const ro = new ResizeObserver(([entry]) => setOverflows(entry.contentRect.height > FOLD_HEIGHT + 24));
      ro.observe(body);
      return () => ro.disconnect();
    }, []);
    const collapsed = overflows !== false && !expanded;
    return /* @__PURE__ */ jsxRuntime.jsxs("div", { className: `gah-sw-msg-body-wrap${collapsed ? " is-collapsed" : ""}`, children: [
      /* @__PURE__ */ jsxRuntime.jsx("div", { ref: wrapRef, className: "gah-sw-msg-clip", children: /* @__PURE__ */ jsxRuntime.jsx(SwarmMarkdown, { text, className: "gah-sw-msg-body" }) }),
      overflows ? /* @__PURE__ */ jsxRuntime.jsx(
        "button",
        {
          type: "button",
          className: "gah-sw-fold-btn",
          "aria-expanded": expanded,
          onClick: onToggle,
          children: expanded ? sdk.T("收起", "Show less") : sdk.T("展开全文", "Show more")
        }
      ) : null
    ] });
  });
  const STATUS_LABEL = {
    running: ["运行中", "Running"],
    starting: ["启动中", "Starting"],
    queued: ["排队中", "Queued"],
    recovering: ["重试中", "Retrying"],
    idle: ["空闲", "Idle"],
    error: ["出错", "Error"]
  };
  const REFLECT_STATUS_LABEL = {
    starting: ["启动中", "Starting"],
    sleeping: ["守望中", "Watching"],
    pending: ["已触发", "Triggered"],
    submitting: ["唤醒中", "Waking"],
    waiting: ["处理中", "Handling"],
    callback: ["回调中", "Callback"],
    done: ["已完成", "Done"],
    stopped: ["已停止", "Stopped"],
    error: ["出错", "Error"],
    interrupted: ["已中断", "Interrupted"]
  };
  const reflectStatusText = (s) => {
    const pair = REFLECT_STATUS_LABEL[s || "sleeping"];
    return pair ? sdk.T(pair[0], pair[1]) : s || "";
  };
  const reflectDotClass = (s) => {
    if (s === "sleeping" || s === "starting") return "running";
    if (s === "pending" || s === "submitting" || s === "waiting" || s === "callback") return "queued";
    if (s === "error" || s === "interrupted") return "error";
    return "idle";
  };
  const statusText = (s) => {
    const pair = STATUS_LABEL[s || "idle"];
    return pair ? sdk.T(pair[0], pair[1]) : s || "";
  };
  const actorLabel = (name) => {
    if (name === "boss") return sdk.T("老板", "Boss");
    if (name === "user") return sdk.T("你", "You");
    if (name === "system") return sdk.T("系统", "System");
    return name;
  };
  const actorTone = (name) => {
    if (name === "boss") return "boss";
    if (name === "user") return "user";
    if (name === "system") return "system";
    let hash = 0;
    for (let i = 0; i < name.length; i++) hash = (hash << 5) - hash + name.charCodeAt(i) | 0;
    return `p${Math.abs(hash) % 5}`;
  };
  const actorInitial = (name) => {
    const label = actorLabel(name).trim();
    if (!label) return "?";
    const ch = Array.from(label)[0] || "?";
    return /[a-z]/i.test(ch) ? ch.toUpperCase() : ch;
  };
  const fmtTime = (t) => {
    const d = new Date(t * 1e3);
    return `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}:${String(d.getSeconds()).padStart(2, "0")}`;
  };
  const fmtInterval = (secs) => {
    if (secs < 60) return `${secs}s`;
    if (secs < 3600) return `${Math.round(secs / 60)}${sdk.T("分钟", "m")}`;
    const h = secs / 3600;
    return `${Number.isInteger(h) ? h : h.toFixed(1)}${sdk.T("小时", "h")}`;
  };
  const fmtShortTime = (t) => {
    if (!t) return "";
    const diff = Math.max(0, Math.floor(Date.now() / 1e3 - t));
    if (diff < 60) return sdk.T("刚刚", "just now");
    if (diff < 3600) return sdk.T(`${Math.floor(diff / 60)}分钟前`, `${Math.floor(diff / 60)}m ago`);
    if (diff < 86400) return sdk.T(`${Math.floor(diff / 3600)}小时前`, `${Math.floor(diff / 3600)}h ago`);
    const d = new Date(t * 1e3);
    return `${String(d.getMonth() + 1).padStart(2, "0")}/${String(d.getDate()).padStart(2, "0")} ${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
  };
  const THREAD_STATUS_META = [
    { key: "todo", label: () => sdk.T("待处理", "To Do"), tone: "todo" },
    { key: "in_progress", label: () => sdk.T("进行中", "In Progress"), tone: "progress" },
    { key: "waiting", label: () => sdk.T("等外部", "Waiting"), tone: "waiting" },
    { key: "blocked", label: () => sdk.T("待确认 / 异常", "Blocked"), tone: "blocked" },
    { key: "done", label: () => sdk.T("已完成", "Done"), tone: "done" }
  ];
  const threadStatusOf = (t) => {
    if (t.status === "todo" || t.status === "in_progress" || t.status === "waiting" || t.status === "blocked" || t.status === "done") return t.status;
    if (t.escalated || (t.error_count || 0) > 0) return "blocked";
    return "in_progress";
  };
  const waitingText = (t) => [
    t.waiting_on ? sdk.T(`在等：${t.waiting_on}`, `Waiting on: ${t.waiting_on}`) : "",
    t.resume_when ? sdk.T(`唤起条件：${t.resume_when}`, `Resume when: ${t.resume_when}`) : ""
  ].filter(Boolean).join(" · ");
  const isBoardThread = (t) => {
    var _a;
    return t.id !== "main" || Boolean((_a = t.members) == null ? void 0 : _a.length) || Boolean(t.explicit_status);
  };
  function renderSystemText(text) {
    const parts = text.split(/\s*·\s*/);
    if (parts.length > 1) {
      const main = [];
      const chips = [];
      for (const part of parts) {
        const mModel = part.match(/^model:\s*(.+)$/i);
        const mEffort = part.match(/^effort:\s*(.+)$/i);
        if (mModel) chips.push({ kind: "model", label: mModel[1] });
        else if (mEffort) chips.push({ kind: "effort", label: mEffort[1] });
        else main.push(part);
      }
      if (chips.length) {
        return /* @__PURE__ */ jsxRuntime.jsxs(jsxRuntime.Fragment, { children: [
          /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-sys-main", children: main.join(" · ") }),
          chips.map((c, i) => /* @__PURE__ */ jsxRuntime.jsx("span", { className: c.kind === "effort" ? "gah-sw-sys-effort" : "gah-sw-sys-model", children: c.kind === "effort" ? sdk.T(`强度 ${c.label}`, `effort: ${c.label}`) : c.label }, i))
        ] });
      }
    }
    return /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-sys-main", children: text });
  }
  function useSwarm(api) {
    const { state } = sdk.useHostMeta();
    const [busy, setBusy] = react.useState(false);
    const data = state.swarm;
    const sid = state.session_id;
    const post = async (path, body = {}) => {
      if (!sid) return null;
      setBusy(true);
      try {
        return await api.post(path, { session_id: sid, ...body });
      } catch (error) {
        api.notice(sdk.errorText(error));
        return null;
      } finally {
        setBusy(false);
      }
    };
    const openSession = react.useCallback(async (targetId, title) => {
      if (!targetId || targetId === sid) return;
      const finish = api.beginSessionSwitch({ id: targetId, title: title || targetId });
      try {
        const next = await api.host.post("/api/sessions", { action: "select", id: targetId });
        if (api.signal.aborted) return;
        api.setState(next, true);
        sdk.pages.home();
        sdk.views.select(sdk.CHAT_VIEW);
      } catch (error) {
        api.notice(sdk.errorText(error));
      } finally {
        finish();
      }
    }, [api, sid]);
    return { state, data, sid, busy, post, openSession };
  }
  function Toggle({ api }) {
    var _a;
    const { data, sid, busy, post } = useSwarm(api);
    if (!data || !sid || ((_a = data.members) == null ? void 0 : _a[sid])) return null;
    const on = data.enabled.includes(sid);
    return /* @__PURE__ */ jsxRuntime.jsxs(
      "button",
      {
        type: "button",
        role: "menuitemcheckbox",
        className: "gah-menu-item",
        "aria-checked": on,
        disabled: busy,
        onClick: () => void post("toggle", { enabled: !on }),
        title: sdk.T("蜂群模式：本会话作为老板，自行招募员工、派活、定时巡检，员工之间点对点直接协作", "Swarm mode: this session acts as Boss, hiring employees who collaborate directly"),
        children: [
          /* @__PURE__ */ jsxRuntime.jsx(SwarmIcon, {}),
          /* @__PURE__ */ jsxRuntime.jsx("span", { children: sdk.T("蜂群模式", "Swarm mode") }),
          on ? /* @__PURE__ */ jsxRuntime.jsx(CheckIcon, {}) : null
        ]
      }
    );
  }
  function questionPreview(text) {
    return text.replace(/\[([^\]]+)\]\([^)]+\)/g, "$1").replace(/[`*_~#>]/g, "").replace(/\s+/g, " ").trim();
  }
  function escapeRegExp(s) {
    return s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  }
  function applyOptionToDraft(currentDraft, qid, option, prevPicked, multi) {
    const clean = currentDraft.trim();
    if (!multi) {
      if (!clean || prevPicked && clean === prevPicked.trim()) return option;
      if (prevPicked && clean.startsWith(prevPicked.trim())) {
        return option + clean.slice(prevPicked.trim().length);
      }
      return `${option}
${clean}`;
    }
    const line = `#${qid}: ${option}`;
    const re = new RegExp(`^#${escapeRegExp(qid)}\\s*[:：].*$`, "mi");
    if (!clean) return line;
    if (re.test(currentDraft)) return currentDraft.replace(re, line);
    return `${currentDraft.replace(/\s+$/, "")}
${line}`;
  }
  function QuestionItem({
    q,
    multi,
    selected,
    picked,
    busy,
    onToggleSelect,
    onPickOption,
    onDismiss
  }) {
    var _a;
    return /* @__PURE__ */ jsxRuntime.jsxs("div", { className: `gah-sw-qcard${selected ? " is-selected" : ""}`, "data-question": q.id, children: [
      multi ? /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-qhead", children: [
        /* @__PURE__ */ jsxRuntime.jsxs("label", { className: "gah-sw-qcheck", title: sdk.T("勾选后随下方输入框消息一并答复结单", "Include this question when sending from the composer below"), children: [
          /* @__PURE__ */ jsxRuntime.jsx("input", { type: "checkbox", checked: selected, disabled: busy, onChange: onToggleSelect }),
          /* @__PURE__ */ jsxRuntime.jsxs("span", { className: "gah-sw-qid", children: [
            "#",
            q.id
          ] })
        ] }),
        /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-qhead-spacer" }),
        /* @__PURE__ */ jsxRuntime.jsx(
          "button",
          {
            type: "button",
            className: "gah-sw-qdismiss",
            disabled: busy,
            title: sdk.T("已在别处处理或无需回复，直接关闭（不唤醒老板）", "Dismiss without waking the boss (already handled elsewhere)"),
            "aria-label": sdk.T(`忽略请示 #${q.id}`, `Dismiss question #${q.id}`),
            onClick: onDismiss,
            children: sdk.T("忽略", "Dismiss")
          }
        )
      ] }) : null,
      /* @__PURE__ */ jsxRuntime.jsx(SwarmMarkdown, { text: q.question, className: "gah-sw-qtext" }),
      ((_a = q.options) == null ? void 0 : _a.length) ? /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sw-qopts", children: q.options.map((opt, idx) => {
        const active = picked === opt;
        return /* @__PURE__ */ jsxRuntime.jsxs(
          "button",
          {
            type: "button",
            className: `gah-sw-opt${active ? " is-picked" : ""}`,
            "aria-pressed": active,
            disabled: busy,
            title: multi ? sdk.T(`点击写入下方输入框（#${q.id}），可继续选其他问题合并回复`, `Insert into composer for #${q.id}; pick more to reply together`) : sdk.T("点击填入下方输入框，可补充说明后发送", "Insert into composer below; edit or press Enter to send"),
            onClick: () => onPickOption(opt),
            children: [
              active ? /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-opt-mark", "aria-hidden": "true", children: "✓" }) : null,
              /* @__PURE__ */ jsxRuntime.jsx("span", { children: opt })
            ]
          },
          idx
        );
      }) }) : null
    ] });
  }
  function HeaderPanel({ api }) {
    const { data, sid, busy, post, openSession } = useSwarm(api);
    const [open, setOpen] = react.useState(false);
    const box = react.useRef(null);
    const pop = react.useRef(null);
    const view = data == null ? void 0 : data.view;
    react.useLayoutEffect(() => {
      if (!open) return;
      const fit = () => {
        const el = pop.current;
        if (!el) return;
        el.style.transform = "";
        const rect = el.getBoundingClientRect();
        const vw = document.documentElement.clientWidth || window.innerWidth;
        const pad = 12;
        let dx = 0;
        if (rect.left < pad) dx = pad - rect.left;
        else if (rect.right > vw - pad) dx = vw - pad - rect.right;
        if (dx) el.style.transform = `translateX(${Math.round(dx)}px)`;
      };
      fit();
      window.addEventListener("resize", fit);
      return () => window.removeEventListener("resize", fit);
    }, [open]);
    react.useEffect(() => {
      if (!open) return;
      const down = (event) => {
        var _a;
        if (!((_a = box.current) == null ? void 0 : _a.contains(event.target))) setOpen(false);
      };
      const key = (event) => {
        if (event.key === "Escape") setOpen(false);
      };
      document.addEventListener("mousedown", down);
      document.addEventListener("touchstart", down, { passive: true });
      document.addEventListener("keydown", key);
      return () => {
        document.removeEventListener("mousedown", down);
        document.removeEventListener("touchstart", down);
        document.removeEventListener("keydown", key);
      };
    }, [open]);
    react.useEffect(() => {
      setOpen(false);
    }, [sid]);
    if (!sid || !view) return null;
    if (view.me !== "boss") {
      return /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sw-head-group", children: /* @__PURE__ */ jsxRuntime.jsxs(
        "button",
        {
          type: "button",
          className: "gah-sw-chip member",
          onClick: () => void openSession(view.id, sdk.T("老板会话", "Boss session")),
          title: sdk.T("点击返回老板会话", "Click to return to Boss session"),
          children: [
            /* @__PURE__ */ jsxRuntime.jsx(SwarmIcon, {}),
            /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-chip-label", children: sdk.T(`员工 · ${view.me}`, `Employee · ${view.me}`) }),
            view.my_thread && view.my_thread !== "main" ? /* @__PURE__ */ jsxRuntime.jsxs("span", { className: "gah-sw-chip-tag", children: [
              "#",
              view.my_thread
            ] }) : null,
            /* @__PURE__ */ jsxRuntime.jsxs("span", { className: "gah-sw-chip-back", children: [
              /* @__PURE__ */ jsxRuntime.jsx(BackIcon, {}),
              /* @__PURE__ */ jsxRuntime.jsx("span", { children: sdk.T("返回老板", "Back to Boss") })
            ] })
          ]
        }
      ) });
    }
    if (!view.enabled) return null;
    const runningWorkers = view.members.reduce((sum, m) => sum + (m.running_threads || 0), 0);
    const anyRunning = runningWorkers > 0 || view.boss.status === "running";
    const reflectCount = (view.reflections || []).length;
    const latest = [...view.messages || []].reverse().find((m) => m.kind === "message" || m.kind === "schedule" || m.kind === "reflect");
    const statusLabel = view.paused ? sdk.T("团队已暂停", "Team paused") : anyRunning ? sdk.T("团队运转中", "Team working") : sdk.T("团队待命", "Team idle");
    const countTag = runningWorkers > 0 ? sdk.T(`${runningWorkers}/${view.members.length} 干活中`, `${runningWorkers}/${view.members.length} active`) : view.members.length > 0 ? sdk.T(`${view.members.length} 人`, `${view.members.length}`) : "";
    const chipTitle = latest ? `${statusLabel} · ${actorLabel(latest.from)} → ${actorLabel(latest.to)}: ${latest.text.replace(/\s+/g, " ").slice(0, 80)}` : statusLabel;
    return /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sw-head-group", ref: box, children: /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-anchor", children: [
      /* @__PURE__ */ jsxRuntime.jsxs(
        "button",
        {
          type: "button",
          className: `gah-sw-chip${anyRunning && !view.paused ? " on" : ""}${view.paused ? " paused" : ""}${open ? " open" : ""}`,
          "aria-expanded": open,
          "aria-haspopup": "dialog",
          onClick: () => setOpen((v) => !v),
          title: chipTitle,
          children: [
            /* @__PURE__ */ jsxRuntime.jsx("span", { className: `gah-sw-dot ${view.paused ? "paused" : anyRunning ? "running" : "idle"}` }),
            /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-chip-label", children: statusLabel }),
            countTag ? /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-chip-tag", children: countTag }) : null,
            /* @__PURE__ */ jsxRuntime.jsx(CaretIcon, {})
          ]
        }
      ),
      open ? /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-pop", ref: pop, role: "dialog", "aria-label": sdk.T("蜂群团队状态", "Swarm team status"), children: [
        /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-pop-bar", children: [
          /* @__PURE__ */ jsxRuntime.jsxs("span", { className: "gah-sw-pop-badge", children: [
            /* @__PURE__ */ jsxRuntime.jsx(SwarmIcon, {}),
            sdk.T("蜂群团队", "Swarm team")
          ] }),
          /* @__PURE__ */ jsxRuntime.jsxs("span", { className: "gah-sw-pop-meta", children: [
            sdk.T(`${view.members.length} 名员工`, `${view.members.length} member(s)`),
            runningWorkers > 0 ? sdk.T(` · ${runningWorkers} 干活中`, ` · ${runningWorkers} active`) : "",
            reflectCount > 0 ? sdk.T(` · ${reflectCount} 个监听`, ` · ${reflectCount} monitor(s)`) : "",
            view.total_messages > 0 ? sdk.T(` · ${view.total_messages} 条动态`, ` · ${view.total_messages} msgs`) : ""
          ] })
        ] }),
        (data == null ? void 0 : data.persistence_error) ? /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-pop-err", role: "alert", children: [
          /* @__PURE__ */ jsxRuntime.jsx("b", { children: sdk.T("状态尚未保存", "State is not saved") }),
          /* @__PURE__ */ jsxRuntime.jsx("p", { children: data.persistence_error })
        ] }) : null,
        latest ? /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-pop-latest", title: latest.text, children: [
          /* @__PURE__ */ jsxRuntime.jsxs("b", { children: [
            actorLabel(latest.from),
            " → ",
            actorLabel(latest.to)
          ] }),
          "：",
          latest.text.replace(/\s+/g, " ").slice(0, 120)
        ] }) : null,
        view.members.length ? /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sw-pop-list", children: view.members.map((m) => {
          const info = memberSession(m);
          return /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-pop-member", "data-member": m.name, children: [
            /* @__PURE__ */ jsxRuntime.jsx("span", { className: `gah-sw-dot ${m.status}` }),
            /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-pop-mname", children: m.name }),
            m.role ? /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-pop-mrole", children: m.role }) : null,
            m.status !== "idle" ? /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-pop-mst", children: statusText(m.status) }) : null,
            info ? /* @__PURE__ */ jsxRuntime.jsx(
              "button",
              {
                type: "button",
                className: "gah-sw-pop-jump",
                title: sdk.T(`进入 ${m.name} 的会话`, `Open ${m.name}'s session`),
                "aria-label": sdk.T(`进入 ${m.name} 的会话`, `Open ${m.name}'s session`),
                onClick: () => {
                  setOpen(false);
                  void openSession(info.session, m.name);
                },
                children: /* @__PURE__ */ jsxRuntime.jsx(JumpIcon, {})
              }
            ) : null
          ] }, m.name);
        }) }) : /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sw-pop-empty", children: sdk.T("还没有招募员工，直接给老板下达目标即可。", "No employees hired yet. Tell the Boss your goal to start.") }),
        /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-pop-actions", children: [
          /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", className: "primary", onClick: () => {
            setOpen(false);
            sdk.views.select(api.name);
          }, children: sdk.T("团队动态", "Team Activity") }),
          /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", disabled: busy, onClick: () => void post("pause", { paused: !view.paused }), children: view.paused ? sdk.T("恢复", "Resume") : sdk.T("暂停", "Pause") })
        ] })
      ] }) : null
    ] }) });
  }
  function ComposerTop({ api }) {
    const { data, sid, busy, post } = useSwarm(api);
    const activeView = sdk.useViews().active;
    const view = data == null ? void 0 : data.view;
    const [collapsed, setCollapsed] = react.useState(false);
    const [unchecked, setUnchecked] = react.useState(() => /* @__PURE__ */ new Set());
    const [hidden, setHidden] = react.useState(() => /* @__PURE__ */ new Set());
    const [picked, setPicked] = react.useState({});
    const draftRef = react.useRef("");
    react.useEffect(() => api.onHost("composer-draft", (value) => {
      const next = typeof value === "string" ? value : "";
      draftRef.current = next;
      if (!next.trim()) setPicked({});
    }), [api]);
    react.useEffect(() => {
      setCollapsed(false);
      setUnchecked(/* @__PURE__ */ new Set());
      setHidden(/* @__PURE__ */ new Set());
      setPicked({});
    }, [sid]);
    const rawPending = react.useMemo(
      () => sid && view && view.me === "boss" && view.enabled && activeView === sdk.CHAT_VIEW ? (view.questions || []).filter((q) => q.status === "pending") : [],
      [sid, view, activeView]
    );
    const pendingQuestions = react.useMemo(
      () => rawPending.filter((q) => !hidden.has(`${sid}:${q.id}`)),
      [rawPending, hidden, sid]
    );
    const selectedIds = react.useMemo(
      () => pendingQuestions.filter((q) => !unchecked.has(`${sid}:${q.id}`)).map((q) => q.id),
      [pendingQuestions, unchecked, sid]
    );
    react.useEffect(() => {
      if (!sid || !hidden.size) return;
      const stillPending = new Set(rawPending.map((q) => `${sid}:${q.id}`));
      let changed = false;
      const next = /* @__PURE__ */ new Set();
      for (const k of hidden) {
        if (stillPending.has(k)) next.add(k);
        else changed = true;
      }
      if (changed) setHidden(next);
    }, [sid, rawPending, hidden]);
    const selectedRef = react.useRef([]);
    selectedRef.current = selectedIds;
    const sidRef = react.useRef(sid);
    sidRef.current = sid;
    react.useEffect(() => api.onHost("composer-sent", (payload) => {
      const curSid = sidRef.current;
      const ids = selectedRef.current;
      if (!curSid || !ids.length || (payload == null ? void 0 : payload.session_id) !== curSid) return;
      const keys = ids.map((id) => `${curSid}:${id}`);
      setHidden((prev) => {
        const next = new Set(prev);
        for (const k of keys) next.add(k);
        return next;
      });
      const text = ((payload == null ? void 0 : payload.text) || "").trim();
      void api.post("answer", {
        session_id: curSid,
        question_ids: ids,
        answer: text || sdk.T("(附带附件回复)", "(replied with attachments)"),
        silent: true
      }).catch((error) => {
        setHidden((prev) => {
          const next = new Set(prev);
          for (const k of keys) next.delete(k);
          return next;
        });
        api.notice(sdk.errorText(error));
      });
    }), [api]);
    if (!sid || !pendingQuestions.length) return null;
    const multi = pendingQuestions.length > 1;
    const allSelected = selectedIds.length === pendingQuestions.length;
    const toggleOne = (qid) => {
      const k = `${sid}:${qid}`;
      setUnchecked((prev) => {
        const next = new Set(prev);
        if (next.has(k)) next.delete(k);
        else next.add(k);
        return next;
      });
    };
    const toggleAll = () => {
      if (allSelected) {
        setUnchecked(new Set(pendingQuestions.map((q) => `${sid}:${q.id}`)));
      } else {
        setUnchecked(/* @__PURE__ */ new Set());
      }
    };
    const pickOption = (q, opt) => {
      const k = `${sid}:${q.id}`;
      setUnchecked((prev) => {
        if (!prev.has(k)) return prev;
        const next = new Set(prev);
        next.delete(k);
        return next;
      });
      const nextDraft = applyOptionToDraft(draftRef.current, q.id, opt, picked[k], multi);
      setPicked((prev) => ({ ...prev, [k]: opt }));
      draftRef.current = nextDraft;
      sdk.host.emit("draft", nextDraft);
    };
    const dismissIds = async (ids) => {
      if (!ids.length) return;
      const keys = ids.map((id) => `${sid}:${id}`);
      setHidden((prev) => {
        const next = new Set(prev);
        for (const k of keys) next.add(k);
        return next;
      });
      const res = await post("dismiss", { question_ids: ids });
      if (!res) {
        setHidden((prev) => {
          const next = new Set(prev);
          for (const k of keys) next.delete(k);
          return next;
        });
      }
    };
    const firstPreview = questionPreview(pendingQuestions[0].question);
    return /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sw-top", children: /* @__PURE__ */ jsxRuntime.jsxs("div", { className: `gah-sw-qtray${collapsed ? " is-collapsed" : ""}`, children: [
      /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-qtray-bar", children: [
        /* @__PURE__ */ jsxRuntime.jsxs(
          "button",
          {
            type: "button",
            className: "gah-sw-qtray-title",
            "aria-expanded": !collapsed,
            onClick: () => setCollapsed((v) => !v),
            children: [
              /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-badge warn", children: sdk.T("老板请示", "Boss asks") }),
              multi ? /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-qcount", children: sdk.T(`${pendingQuestions.length} 条待确认`, `${pendingQuestions.length} pending`) }) : /* @__PURE__ */ jsxRuntime.jsxs("span", { className: "gah-sw-qid", children: [
                "#",
                pendingQuestions[0].id
              ] }),
              collapsed && firstPreview ? /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-qpreview", children: firstPreview }) : null
            ]
          }
        ),
        /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-qtray-actions", children: [
          /* @__PURE__ */ jsxRuntime.jsx(
            "button",
            {
              type: "button",
              className: `gah-sw-qtray-btn${selectedIds.length ? " is-active" : ""}`,
              disabled: busy,
              "aria-pressed": selectedIds.length > 0,
              title: sdk.T("切换是否在下方发送消息时自动结单这些请示", "Toggle auto-closing selected questions when sending below"),
              onClick: toggleAll,
              children: multi ? sdk.T(`合并答复 ${selectedIds.length}/${pendingQuestions.length}`, `Reply ${selectedIds.length}/${pendingQuestions.length}`) : selectedIds.length ? sdk.T("随发送结单", "Close on send") : sdk.T("暂不结单", "Keep open")
            }
          ),
          /* @__PURE__ */ jsxRuntime.jsx(
            "button",
            {
              type: "button",
              className: "gah-sw-qtray-btn",
              disabled: busy,
              title: sdk.T("已在别处处理或无需回复，全部关闭（不唤醒老板）", "Dismiss all pending questions without waking the boss"),
              onClick: () => void dismissIds(pendingQuestions.map((q) => q.id)),
              children: multi ? sdk.T("全部忽略", "Dismiss all") : sdk.T("忽略", "Dismiss")
            }
          ),
          /* @__PURE__ */ jsxRuntime.jsx(
            "button",
            {
              type: "button",
              className: "gah-sw-qtray-btn gah-sw-qtray-fold",
              "aria-expanded": !collapsed,
              onClick: () => setCollapsed((v) => !v),
              children: collapsed ? sdk.T("展开", "Expand") : sdk.T("收起", "Collapse")
            }
          )
        ] })
      ] }),
      !collapsed ? /* @__PURE__ */ jsxRuntime.jsxs(jsxRuntime.Fragment, { children: [
        /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sw-qlist", children: pendingQuestions.map((q) => /* @__PURE__ */ jsxRuntime.jsx(
          QuestionItem,
          {
            q,
            multi,
            selected: !unchecked.has(`${sid}:${q.id}`),
            picked: picked[`${sid}:${q.id}`],
            busy,
            onToggleSelect: () => toggleOne(q.id),
            onPickOption: (opt) => pickOption(q, opt),
            onDismiss: () => void dismissIds([q.id])
          },
          `${sid}:${q.id}`
        )) }),
        /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sw-qtray-foot", children: selectedIds.length ? /* @__PURE__ */ jsxRuntime.jsx("span", { children: sdk.T(
          `点选项填入下方输入框，或直接回复并发送（将同时结单：${selectedIds.map((id) => `#${id}`).join("、")}）`,
          `Click an option to fill the composer, or reply below (will close: ${selectedIds.map((id) => `#${id}`).join(", ")})`
        ) }) : /* @__PURE__ */ jsxRuntime.jsx("span", { children: sdk.T(
          "未勾选请示：下方发送为普通消息，请示会保持打开",
          "No question selected: sending below will keep questions open"
        ) }) })
      ] }) : null
    ] }) });
  }
  function BossProcessLog({ sid, messages, position }) {
    var _a, _b, _c;
    const root = react.useRef(null);
    const stick = react.useRef(((_a = position.current) == null ? void 0 : _a.stick) ?? true);
    const { first, end, earlier, before, after } = sdk.useMessageWindow(sid, messages, root, stick, position);
    const items = messages.slice(first, end).map((message, i) => ({ message, index: first + i }));
    if (!items.length && !first) {
      return /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sw-empty", children: sdk.T("老板还没有执行记录", "No boss execution steps yet") });
    }
    let run = 0;
    for (let i = 0; i < first; i++) {
      const m = messages[i];
      if (!m) {
        run = null;
        break;
      }
      if (m.role === "assistant" && (((_b = m.stats) == null ? void 0 : _b.steps) ?? ((_c = m.turns) == null ? void 0 : _c.length))) run++;
    }
    return /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-proc gah-sw-boss-proc", ref: root, children: [
      earlier,
      before,
      items.map(({ message, index }) => {
        var _a2, _b2;
        const text = message.text ?? "";
        const isUser = message.role === "user" && (text || message.partial);
        const isRun = message.role === "assistant" && (((_a2 = message.turns) == null ? void 0 : _a2.length) || message.partial);
        if (isRun && run !== null) run++;
        return /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-history-row", "data-message-index": index, children: isUser ? /* @__PURE__ */ jsxRuntime.jsxs("details", { className: "gah-proc-event", children: [
          /* @__PURE__ */ jsxRuntime.jsxs("summary", { children: [
            /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-proc-event-tag", children: message.source === "swarm" || text.startsWith("[Swarm]") ? sdk.T("团队唤醒", "Team wake") : sdk.T("用户消息", "User") }),
            /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-proc-event-text", children: text.replace(/\s+/g, " ").trim().slice(0, 220) })
          ] }),
          /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-proc-event-body", children: text })
        ] }) : isRun ? /* @__PURE__ */ jsxRuntime.jsxs("section", { className: "gah-proc-run", children: [
          /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-proc-head", children: [
            message.status === "running" ? sdk.T("老板处理中", "Boss working") : run === null ? `${sdk.T("消息 ", "Message ")}${index + 1}` : `${sdk.T("第 ", "Run ")}${run}${sdk.T(" 轮", "")}`,
            " · ",
            ((_b2 = message.turns) == null ? void 0 : _b2.length) ?? 0,
            sdk.T(" 步", " steps")
          ] }),
          /* @__PURE__ */ jsxRuntime.jsx(sdk.ProcessLog, { message })
        ] }) : null }, index);
      }),
      after
    ] });
  }
  const TASK_GROUP_ORDER = [
    { key: "blocked", label: () => sdk.T("需关注", "Needs Attention"), tone: "blocked" },
    { key: "in_progress", label: () => sdk.T("进行中", "In Progress"), tone: "progress" },
    { key: "waiting", label: () => sdk.T("等外部", "Waiting"), tone: "waiting" },
    { key: "todo", label: () => sdk.T("待处理", "To Do"), tone: "todo" },
    { key: "done", label: () => sdk.T("已完成", "Done"), tone: "done" }
  ];
  function useFeedWindow(messages) {
    var _a, _b;
    const feedRef = react.useRef(null);
    const follow = react.useRef(true);
    const pinnedTop = react.useRef(0);
    const input = react.useRef({ at: -Infinity, held: false });
    const setFollow = (value) => {
      follow.current = value;
      feedRef.current.style.overflowAnchor = value ? "none" : "auto";
    };
    const heights = react.useRef(/* @__PURE__ */ new Map());
    const [visible, setVisible] = react.useState(() => /* @__PURE__ */ new Set());
    const first = (_a = messages[0]) == null ? void 0 : _a.id;
    const last = (_b = messages.at(-1)) == null ? void 0 : _b.id;
    react.useLayoutEffect(() => {
      const feed = feedRef.current;
      const inner = feed.firstElementChild;
      const pin = () => {
        if (!follow.current) return;
        feed.scrollTop = feed.scrollHeight;
        pinnedTop.current = feed.scrollTop;
      };
      setFollow(follow.current);
      pin();
      const resize = new ResizeObserver(pin);
      resize.observe(feed);
      resize.observe(inner);
      return () => resize.disconnect();
    }, [first, last]);
    react.useLayoutEffect(() => {
      const feed = feedRef.current;
      const boxes = feed.querySelectorAll("[data-feed-id]");
      const ids = new Set(messages.map((m) => m.id));
      for (const id of heights.current.keys()) if (!ids.has(id)) heights.current.delete(id);
      const observer = new IntersectionObserver((entries) => {
        for (const entry of entries) {
          if (!entry.isIntersecting && entry.boundingClientRect.height && entry.target.classList.contains("gah-sw-msg")) {
            heights.current.set(Number(entry.target.dataset.feedId), entry.boundingClientRect.height);
          }
        }
        setVisible((previous) => {
          const next = new Set(previous);
          for (const entry of entries) {
            const id = Number(entry.target.dataset.feedId);
            if (entry.isIntersecting) next.add(id);
            else next.delete(id);
          }
          for (const id of next) if (!ids.has(id)) next.delete(id);
          return next.size === previous.size && [...next].every((id) => previous.has(id)) ? previous : next;
        });
      }, { root: feed, rootMargin: "540px 0px" });
      boxes.forEach((box) => observer.observe(box));
      return () => observer.disconnect();
    }, [first, last, messages.length]);
    react.useEffect(() => {
      const feed = feedRef.current;
      const mark = () => {
        input.current.at = performance.now();
      };
      const press = () => {
        input.current.held = true;
      };
      const release = () => {
        input.current.held = false;
      };
      const key = (event) => {
        var _a2, _b2;
        if ((_b2 = (_a2 = event.target) == null ? void 0 : _a2.closest) == null ? void 0 : _b2.call(_a2, "input, textarea, select, [contenteditable]")) return;
        if (["ArrowUp", "ArrowDown", "PageUp", "PageDown", "Home", "End", " "].includes(event.key)) mark();
      };
      feed.addEventListener("wheel", mark, { passive: true });
      feed.addEventListener("touchmove", mark, { passive: true });
      feed.addEventListener("pointerdown", press);
      window.addEventListener("pointerup", release);
      window.addEventListener("pointercancel", release);
      window.addEventListener("keydown", key);
      return () => {
        feed.removeEventListener("wheel", mark);
        feed.removeEventListener("touchmove", mark);
        feed.removeEventListener("pointerdown", press);
        window.removeEventListener("pointerup", release);
        window.removeEventListener("pointercancel", release);
        window.removeEventListener("keydown", key);
      };
    }, []);
    const onScroll = () => {
      const feed = feedRef.current;
      if (follow.current && feed.scrollTop === pinnedTop.current) return;
      const gap = feed.scrollHeight - feed.clientHeight - feed.scrollTop;
      const atBottom = gap < 24;
      if (follow.current && !atBottom && gap < feed.clientHeight && !input.current.held && performance.now() - input.current.at > 500) {
        feed.scrollTop = feed.scrollHeight;
        pinnedTop.current = feed.scrollTop;
        return;
      }
      if (atBottom !== follow.current) setFollow(atBottom);
    };
    return { feedRef, follow, setFollow, visible, heights, onScroll };
  }
  const MessageTimeline = react.memo(function MessageTimeline2({
    messages,
    openSession,
    showThreadChip = false,
    emptyTitle,
    emptyHint
  }) {
    const { feedRef, follow, setFollow, visible, heights, onScroll } = useFeedWindow(messages);
    const [expanded, setExpanded] = react.useState(() => /* @__PURE__ */ new Set());
    const toggle = (id) => {
      setFollow(false);
      setExpanded((previous) => {
        const next = new Set(previous);
        if (next.has(id)) next.delete(id);
        else next.add(id);
        return next;
      });
    };
    const kindTag = (kind) => {
      switch (kind) {
        case "report":
          return /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-badge ok", children: sdk.T("汇报", "Report") });
        case "question":
          return /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-badge warn", children: sdk.T("请示", "Question") });
        case "answer":
          return /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-badge info", children: sdk.T("答复", "Answer") });
        case "schedule":
          return /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-badge info", children: sdk.T("定时", "Schedule") });
        case "reflect":
          return /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-badge reflect", children: sdk.T("监听", "Reflect") });
        case "system":
          return /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-badge muted", children: sdk.T("动态", "System") });
        default:
          return null;
      }
    };
    return /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sw-feed", ref: feedRef, onScroll, children: /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sw-feed-inner", children: !messages.length ? /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-empty", children: [
      /* @__PURE__ */ jsxRuntime.jsx("b", { children: emptyTitle || sdk.T("暂无协作记录", "No activity yet") }),
      /* @__PURE__ */ jsxRuntime.jsx("span", { children: emptyHint || sdk.T("员工之间的交接、进度回报和系统动态会实时显示在这里。", "Handoffs, progress updates, and system events stream live here.") })
    ] }) : messages.map((m, index) => {
      if (!visible.has(m.id) && !(follow.current && index >= messages.length - 6)) {
        const height = heights.current.get(m.id) ?? (m.kind === "system" ? 36 : 150);
        return /* @__PURE__ */ jsxRuntime.jsx("article", { "data-feed-id": m.id, "aria-hidden": "true", style: { height } }, m.id);
      }
      if (m.kind === "system") {
        return /* @__PURE__ */ jsxRuntime.jsx("article", { "data-feed-id": m.id, className: "gah-sw-msg kind-system", children: /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-sys-row", children: [
          /* @__PURE__ */ jsxRuntime.jsx(SystemDotIcon, {}),
          /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-sys-content", children: [
            /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-sys-actor", children: actorLabel(m.from) }),
            /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-sys-sep", "aria-hidden": "true", children: "·" }),
            /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sw-sys-text", children: renderSystemText(m.text) }),
            showThreadChip && m.thread && m.thread !== "main" ? /* @__PURE__ */ jsxRuntime.jsxs("span", { className: "gah-sw-thread-chip", children: [
              "#",
              m.thread
            ] }) : null
          ] }),
          /* @__PURE__ */ jsxRuntime.jsx("time", { className: "gah-sw-time", children: fmtTime(m.created) })
        ] }) }, m.id);
      }
      const showFromJump = Boolean(m.from_session && m.from !== "boss" && m.from !== "user" && m.from !== "system");
      const showToJump = Boolean(m.to_session && m.to !== "boss" && m.to !== "user" && m.to !== "system");
      return /* @__PURE__ */ jsxRuntime.jsxs("article", { "data-feed-id": m.id, className: `gah-sw-msg kind-${m.kind}`, children: [
        /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-msg-head", children: [
          /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-msg-route", children: [
            /* @__PURE__ */ jsxRuntime.jsx("span", { className: `gah-sw-avatar tone-${actorTone(m.from)}`, "aria-hidden": "true", children: actorInitial(m.from) }),
            /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-actor from", children: actorLabel(m.from) }),
            /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-arrow", "aria-hidden": "true", children: "→" }),
            /* @__PURE__ */ jsxRuntime.jsx("span", { className: `gah-sw-actor to tone-${actorTone(m.to)}`, children: actorLabel(m.to) }),
            kindTag(m.kind),
            showThreadChip && m.thread && m.thread !== "main" ? /* @__PURE__ */ jsxRuntime.jsxs("span", { className: "gah-sw-thread-chip", children: [
              "#",
              m.thread
            ] }) : null
          ] }),
          /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-msg-meta", children: [
            showFromJump || showToJump ? /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-msg-jumps", children: [
              showFromJump ? /* @__PURE__ */ jsxRuntime.jsxs("button", { type: "button", onClick: () => void openSession(m.from_session, m.from), children: [
                /* @__PURE__ */ jsxRuntime.jsx("span", { children: sdk.T(`看 ${m.from}`, `Open ${m.from}`) }),
                /* @__PURE__ */ jsxRuntime.jsx(JumpIcon, {})
              ] }) : null,
              showToJump ? /* @__PURE__ */ jsxRuntime.jsxs("button", { type: "button", onClick: () => void openSession(m.to_session, m.to), children: [
                /* @__PURE__ */ jsxRuntime.jsx("span", { children: sdk.T(`看 ${m.to}`, `Open ${m.to}`) }),
                /* @__PURE__ */ jsxRuntime.jsx(JumpIcon, {})
              ] }) : null
            ] }) : null,
            /* @__PURE__ */ jsxRuntime.jsx("time", { className: "gah-sw-time", children: fmtTime(m.created) })
          ] })
        ] }),
        /* @__PURE__ */ jsxRuntime.jsx(FeedBody, { text: m.text, expanded: expanded.has(m.id), onToggle: () => toggle(m.id) })
      ] }, m.id);
    }) }) });
  });
  const THREAD_LIMIT = 200;
  function useThreadMessages(api, view, thread) {
    var _a, _b;
    const recent = view.messages.filter((m) => m.thread === thread.id);
    const [messages, setMessages] = react.useState(recent);
    const count = Math.min(thread.message_count ?? THREAD_LIMIT, THREAD_LIMIT);
    const latest = ((_a = recent.at(-1)) == null ? void 0 : _a.id) ?? ((_b = thread.last_message) == null ? void 0 : _b.id);
    react.useEffect(() => {
      var _a2;
      if (recent.length >= count) {
        setMessages(recent);
        return;
      }
      const last = (_a2 = messages.at(-1)) == null ? void 0 : _a2.id;
      const overlap = recent.findIndex((m) => m.id === last);
      if (overlap >= 0) {
        const merged = messages.concat(recent.slice(overlap + 1));
        if (merged.length >= count) {
          setMessages(merged.slice(-count));
          return;
        }
      } else if (last != null && last === latest && messages.length >= count) {
        setMessages(messages.slice(-count));
        return;
      }
      let alive = true;
      api.post("thread_messages", {
        session_id: view.id,
        thread: thread.id,
        limit: THREAD_LIMIT
      }).then((res) => {
        if (alive && Array.isArray(res == null ? void 0 : res.messages)) setMessages(res.messages);
      }).catch(() => {
        if (alive) setMessages(recent);
      });
      return () => {
        alive = false;
      };
    }, [api, view.id, thread.id, count, latest]);
    return messages;
  }
  function TaskDetailPane({
    thread,
    view,
    busy,
    api,
    post,
    openSession,
    onMobileBack,
    onCollapse
  }) {
    var _a;
    const status = threadStatusOf(thread);
    const [note, setNote] = react.useState(thread.note || "");
    const [newItem, setNewItem] = react.useState("");
    const [showAddCheck, setShowAddCheck] = react.useState(false);
    const messages = useThreadMessages(api, view, thread);
    react.useEffect(() => {
      setNote(thread.note || "");
    }, [thread.note]);
    const members = thread.members || [];
    const memberMap = new Map(members.map((m) => [m.name, m]));
    const chain = (((_a = thread.pipeline) == null ? void 0 : _a.length) ? thread.pipeline : members.map((m) => m.name)).filter((n) => memberMap.has(n));
    const ownerIdx = thread.current_owner ? chain.indexOf(thread.current_owner) : chain.length - 1;
    const checklist = thread.checklist || [];
    const checkDone = checklist.filter((i) => i.done).length;
    const checkPct = checklist.length ? Math.round(checkDone / checklist.length * 100) : 0;
    const running = (thread.running_count || 0) > 0;
    const noteDirty = note.trim() !== (thread.note || "").trim();
    const submitCheckItem = async () => {
      const clean = newItem.trim();
      if (!clean) return;
      const res = await post("thread", { action: "update", thread: thread.id, add_item: clean });
      if (res) setNewItem("");
    };
    return /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-detail", "data-detail-thread": thread.id, children: [
      /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-detail-head", children: [
        /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-detail-top", children: [
          /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-detail-title-wrap", children: [
            /* @__PURE__ */ jsxRuntime.jsxs("button", { type: "button", className: "gah-sw-mobile-back", onClick: onMobileBack, children: [
              /* @__PURE__ */ jsxRuntime.jsx(BackIcon, {}),
              /* @__PURE__ */ jsxRuntime.jsx("span", { children: sdk.T("任务", "Tasks") })
            ] }),
            /* @__PURE__ */ jsxRuntime.jsx("h3", { className: "gah-sw-detail-title", children: thread.title || thread.id }),
            running ? /* @__PURE__ */ jsxRuntime.jsxs("span", { className: "gah-sw-kcard-live", children: [
              /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-dot running" }),
              sdk.T(`${thread.running_count} 运行中`, `${thread.running_count} active`)
            ] }) : status === "blocked" ? /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-kcard-alert", children: sdk.T("需关注", "Needs attention") }) : null,
            status === "waiting" && waitingText(thread) ? /* @__PURE__ */ jsxRuntime.jsx("small", { children: waitingText(thread) }) : null
          ] }),
          /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-detail-actions", children: [
            /* @__PURE__ */ jsxRuntime.jsx(
              "select",
              {
                className: "gah-sw-detail-status",
                value: status,
                disabled: busy,
                "aria-label": sdk.T("任务状态", "Task status"),
                onChange: (e) => void post("thread", { action: "update", thread: thread.id, status: e.target.value }),
                children: THREAD_STATUS_META.map((col) => /* @__PURE__ */ jsxRuntime.jsx("option", { value: col.key, children: col.label() }, col.key))
              }
            ),
            status === "todo" ? /* @__PURE__ */ jsxRuntime.jsx(
              "button",
              {
                type: "button",
                className: "gah-sw-kcard-act primary",
                disabled: busy,
                onClick: () => void post("thread", { action: "dispatch", thread: thread.id, to: "boss" }),
                children: sdk.T("派给老板", "Dispatch")
              }
            ) : status === "blocked" ? /* @__PURE__ */ jsxRuntime.jsxs(jsxRuntime.Fragment, { children: [
              /* @__PURE__ */ jsxRuntime.jsx(
                "button",
                {
                  type: "button",
                  className: "gah-sw-kcard-act warn",
                  disabled: busy,
                  onClick: () => void post("thread", { action: "dispatch", thread: thread.id, to: "boss" }),
                  children: sdk.T("唤醒处理", "Unblock")
                }
              ),
              /* @__PURE__ */ jsxRuntime.jsx(
                "button",
                {
                  type: "button",
                  className: "gah-sw-kcard-act",
                  disabled: busy,
                  onClick: () => void post("thread", { action: "update", thread: thread.id, status: "done" }),
                  children: sdk.T("标记完成", "Done")
                }
              )
            ] }) : status === "in_progress" ? /* @__PURE__ */ jsxRuntime.jsx(
              "button",
              {
                type: "button",
                className: "gah-sw-kcard-act",
                disabled: busy,
                onClick: () => void post("thread", { action: "update", thread: thread.id, status: "done" }),
                children: sdk.T("标记完成", "Done")
              }
            ) : /* @__PURE__ */ jsxRuntime.jsx(
              "button",
              {
                type: "button",
                className: "gah-sw-kcard-act",
                disabled: busy,
                onClick: () => void post("thread", { action: "update", thread: thread.id, status: "in_progress" }),
                children: status === "waiting" ? sdk.T("恢复推进", "Resume") : sdk.T("重开", "Reopen")
              }
            ),
            /* @__PURE__ */ jsxRuntime.jsxs(
              "button",
              {
                type: "button",
                className: "gah-sw-collapse-btn",
                title: sdk.T("收起右侧详情，展开任务看板", "Collapse detail pane to Kanban board"),
                "aria-label": sdk.T("收起右侧详情，展开任务看板", "Collapse detail pane to Kanban board"),
                onClick: onCollapse,
                children: [
                  /* @__PURE__ */ jsxRuntime.jsx(CollapsePaneIcon, {}),
                  /* @__PURE__ */ jsxRuntime.jsx("span", { children: sdk.T("看板", "Board") })
                ]
              }
            )
          ] })
        ] }),
        /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-detail-note-row", children: [
          /* @__PURE__ */ jsxRuntime.jsx(
            "input",
            {
              type: "text",
              className: "gah-sw-detail-note-input",
              value: note,
              disabled: busy,
              onChange: (e) => setNote(e.target.value),
              onKeyDown: (e) => {
                if (e.key === "Enter" && noteDirty && !e.nativeEvent.isComposing) {
                  e.preventDefault();
                  void post("thread", { action: "update", thread: thread.id, note });
                }
              },
              placeholder: sdk.T("点击补充任务目标、交付结论或阻塞原因…", "Add task summary, deliverable, or blocker…")
            }
          ),
          noteDirty ? /* @__PURE__ */ jsxRuntime.jsx(
            "button",
            {
              type: "button",
              className: "gah-sw-kcard-act primary",
              disabled: busy,
              onClick: () => void post("thread", { action: "update", thread: thread.id, note }),
              children: sdk.T("保存", "Save")
            }
          ) : null
        ] }),
        /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-detail-subbar", children: [
          chain.length > 0 ? /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sw-pipeline", "aria-label": sdk.T("交接链路", "Handoff pipeline"), children: chain.map((name, idx) => {
            const m = memberMap.get(name);
            const isRunning = m.status === "running" || m.status === "starting";
            const isErr = m.status === "error";
            const isPassed = status === "done" || !isRunning && !isErr && ownerIdx >= 0 && idx < ownerIdx;
            const isCurrent = name === thread.current_owner && status !== "done";
            return /* @__PURE__ */ jsxRuntime.jsxs("span", { className: "gah-sw-pipe-seg", children: [
              idx > 0 ? /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-pipe-arrow", "aria-hidden": "true", children: "→" }) : null,
              /* @__PURE__ */ jsxRuntime.jsxs(
                "button",
                {
                  type: "button",
                  className: `gah-sw-pipe-node${isRunning ? " is-running" : isErr ? " is-error" : isPassed ? " is-passed" : isCurrent ? " is-current" : ""}`,
                  title: sdk.T(`进入 ${name} 的会话`, `Open ${name}'s session`),
                  onClick: () => void openSession(m.session, `${name} · ${thread.title || thread.id}`),
                  children: [
                    isPassed ? /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-pipe-check", "aria-hidden": "true", children: "✓" }) : /* @__PURE__ */ jsxRuntime.jsx("span", { className: `gah-sw-dot ${m.status}` }),
                    /* @__PURE__ */ jsxRuntime.jsx("span", { children: name }),
                    /* @__PURE__ */ jsxRuntime.jsx(JumpIcon, {})
                  ]
                }
              )
            ] }, name);
          }) }) : /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-detail-muted", children: sdk.T("尚未指派员工", "No employee assigned yet") }),
          /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-detail-stats", children: [
            !checklist.length && !showAddCheck ? /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", className: "gah-sw-link-btn", onClick: () => setShowAddCheck(true), children: sdk.T("+ 验收清单", "+ Checklist") }) : null,
            /* @__PURE__ */ jsxRuntime.jsx("span", { children: sdk.T(`${thread.message_count ?? messages.length} 条协作`, `${thread.message_count ?? messages.length} msgs`) }),
            thread.completed_at || thread.updated ? /* @__PURE__ */ jsxRuntime.jsx("span", { children: fmtShortTime(thread.completed_at || thread.updated) }) : null
          ] })
        ] }),
        checklist.length > 0 || showAddCheck ? /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-detail-check", children: [
          checklist.length > 0 ? /* @__PURE__ */ jsxRuntime.jsxs(jsxRuntime.Fragment, { children: [
            /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-kcard-prog", children: [
              /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-detail-check-lbl", children: sdk.T("验收进度", "Checklist") }),
              /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sw-kcard-prog-track", children: /* @__PURE__ */ jsxRuntime.jsx("div", { className: `gah-sw-kcard-prog-fill${checkDone === checklist.length ? " full" : ""}`, style: { width: `${checkPct}%` } }) }),
              /* @__PURE__ */ jsxRuntime.jsxs("span", { className: "gah-sw-kcard-prog-num", children: [
                checkDone,
                "/",
                checklist.length
              ] })
            ] }),
            /* @__PURE__ */ jsxRuntime.jsx("ul", { className: "gah-sw-checklist compact", children: checklist.map((item) => /* @__PURE__ */ jsxRuntime.jsxs("li", { className: item.done ? "is-done" : "", children: [
              /* @__PURE__ */ jsxRuntime.jsxs("label", { children: [
                /* @__PURE__ */ jsxRuntime.jsx(
                  "input",
                  {
                    type: "checkbox",
                    checked: item.done,
                    disabled: busy,
                    onChange: () => void post("thread", { action: "update", thread: thread.id, toggle_item: item.id })
                  }
                ),
                /* @__PURE__ */ jsxRuntime.jsx("span", { children: item.text })
              ] }),
              /* @__PURE__ */ jsxRuntime.jsx(
                "button",
                {
                  type: "button",
                  className: "gah-sw-check-del",
                  "aria-label": sdk.T("删除项", "Remove item"),
                  disabled: busy,
                  onClick: () => void post("thread", { action: "update", thread: thread.id, remove_item: item.id }),
                  children: "×"
                }
              )
            ] }, item.id)) })
          ] }) : null,
          /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sw-check-add", children: /* @__PURE__ */ jsxRuntime.jsx(
            "input",
            {
              type: "text",
              value: newItem,
              disabled: busy,
              onChange: (e) => setNewItem(e.target.value),
              onKeyDown: (e) => {
                if (e.key === "Enter" && !e.nativeEvent.isComposing) {
                  e.preventDefault();
                  void submitCheckItem();
                }
                if (e.key === "Escape" && !checklist.length) setShowAddCheck(false);
              },
              placeholder: sdk.T("+ 添加子步骤或验收项，回车保存…", "+ Add checklist item, press Enter…")
            }
          ) })
        ] }) : null
      ] }),
      /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sw-detail-feed", children: /* @__PURE__ */ jsxRuntime.jsx(
        MessageTimeline,
        {
          messages,
          openSession,
          emptyTitle: sdk.T("该任务还没有协作记录", "No activity on this task yet"),
          emptyHint: sdk.T("点击右上角「派给老板」即可立即唤醒团队开始推进。", "Click Dispatch above to wake the Boss and start working on this task.")
        }
      ) })
    ] });
  }
  function TasksWorkspace({
    view,
    busy,
    api,
    post,
    openSession,
    creating,
    onCreatingChange
  }) {
    const boardThreads = react.useMemo(() => (view.threads || []).filter(isBoardThread), [view.threads]);
    const [optimistic, setOptimistic] = react.useState({});
    react.useEffect(() => {
      setOptimistic({});
    }, [view.threads]);
    const grouped = react.useMemo(() => {
      const map = { blocked: [], in_progress: [], waiting: [], todo: [], done: [] };
      for (const t of boardThreads) {
        const st = optimistic[t.id] || threadStatusOf(t);
        map[st].push(t);
      }
      map.done.sort((a, b) => (b.completed_at || b.updated || 0) - (a.completed_at || a.updated || 0));
      return map;
    }, [boardThreads, optimistic]);
    const defaultSelected = react.useMemo(() => {
      const first = grouped.blocked[0] || grouped.in_progress[0] || grouped.waiting[0] || grouped.todo[0] || grouped.done[0];
      return first ? first.id : "all";
    }, [grouped]);
    const [selectedId, setSelectedId] = react.useState(() => defaultSelected);
    const [detailOpen, setDetailOpen] = react.useState(true);
    const [mobileDetail, setMobileDetail] = react.useState(false);
    const [doneCollapsed, setDoneCollapsed] = react.useState(false);
    const [draggingId, setDraggingId] = react.useState(null);
    const [dragOverCol, setDragOverCol] = react.useState(null);
    const [newTitle, setNewTitle] = react.useState("");
    const [newNote, setNewNote] = react.useState("");
    const [newTarget, setNewTarget] = react.useState("boss");
    react.useEffect(() => {
      if (selectedId !== "all" && !boardThreads.some((t) => t.id === selectedId)) {
        setSelectedId(defaultSelected);
      }
    }, [boardThreads, selectedId, defaultSelected]);
    const selected = react.useMemo(
      () => selectedId === "all" ? null : boardThreads.find((t) => t.id === selectedId) || null,
      [boardThreads, selectedId]
    );
    const selectTask = (id) => {
      setSelectedId(id);
      setDetailOpen(true);
      setMobileDetail(true);
    };
    const moveThread = async (tid, nextStatus) => {
      const cur = boardThreads.find((t) => t.id === tid);
      if (!cur) return;
      const prevStatus = optimistic[tid] || threadStatusOf(cur);
      if (prevStatus === nextStatus) return;
      setOptimistic((prev) => ({ ...prev, [tid]: nextStatus }));
      const res = await post("thread", { action: "update", thread: tid, status: nextStatus });
      if (!res) {
        setOptimistic((prev) => {
          const copy = { ...prev };
          delete copy[tid];
          return copy;
        });
      }
    };
    const createTask = async () => {
      var _a;
      const title = newTitle.trim();
      if (!title) return;
      const slug = `task-${Date.now().toString(36).slice(-5)}`;
      const dispatch = newTarget !== "none";
      const res = await post("thread", {
        action: "update",
        thread: slug,
        title,
        status: dispatch ? "in_progress" : "todo",
        note: newNote.trim(),
        dispatch,
        ...dispatch ? { to: newTarget } : {}
      });
      if (res) {
        setNewTitle("");
        setNewNote("");
        onCreatingChange(false);
        setSelectedId(((_a = res.thread) == null ? void 0 : _a.id) || slug);
        setDetailOpen(true);
        setMobileDetail(true);
      }
    };
    const createBar = creating ? /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-board-create gah-sw-split-create", children: [
      /* @__PURE__ */ jsxRuntime.jsx(
        "input",
        {
          type: "text",
          autoFocus: true,
          value: newTitle,
          disabled: busy,
          onChange: (e) => setNewTitle(e.target.value),
          onKeyDown: (e) => {
            if (e.key === "Enter" && !e.nativeEvent.isComposing) {
              e.preventDefault();
              void createTask();
            }
            if (e.key === "Escape") onCreatingChange(false);
          },
          placeholder: sdk.T("任务标题（例如：12-15 直播高光精剪）", "Task title…")
        }
      ),
      /* @__PURE__ */ jsxRuntime.jsx(
        "input",
        {
          type: "text",
          value: newNote,
          disabled: busy,
          onChange: (e) => setNewNote(e.target.value),
          onKeyDown: (e) => {
            if (e.key === "Enter" && !e.nativeEvent.isComposing) {
              e.preventDefault();
              void createTask();
            }
          },
          placeholder: sdk.T("要求或验收标准（可选）", "Brief / acceptance criteria (optional)")
        }
      ),
      /* @__PURE__ */ jsxRuntime.jsxs(
        "select",
        {
          value: newTarget,
          disabled: busy,
          "aria-label": sdk.T("派工方式", "Dispatch mode"),
          onChange: (e) => setNewTarget(e.target.value),
          children: [
            /* @__PURE__ */ jsxRuntime.jsx("option", { value: "boss", children: sdk.T("立即派给老板", "Dispatch to Boss") }),
            /* @__PURE__ */ jsxRuntime.jsx("option", { value: "none", children: sdk.T("仅加待处理", "Backlog only") }),
            view.members.map((m) => /* @__PURE__ */ jsxRuntime.jsx("option", { value: m.name, children: sdk.T(`直派 ${m.name}`, `Assign ${m.name}`) }, m.name))
          ]
        }
      ),
      /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", className: "primary", disabled: busy || !newTitle.trim(), onClick: () => void createTask(), children: newTarget === "none" ? sdk.T("添加", "Add") : sdk.T("创建并开工", "Create & Run") }),
      /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", className: "gah-sw-create-cancel", onClick: () => onCreatingChange(false), children: sdk.T("取消", "Cancel") })
    ] }) : null;
    if (!detailOpen) {
      return /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-board-wrap", children: [
        /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-board-topbar", children: [
          /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-board-hint", children: sdk.T("拖拽卡片可切换状态，点击任意卡片展开右侧实时协作详情", "Drag cards across columns; click any card to open its live collaboration detail") }),
          /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-board-topacts", children: [
            /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", className: "gah-sw-kcard-act", onClick: () => selectTask("all"), children: sdk.T(`全部动态 (${view.messages.length})`, `All activity (${view.messages.length})`) }),
            /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", className: "gah-sw-kcard-act", onClick: () => setDetailOpen(true), children: sdk.T("展开分栏", "Split view") })
          ] })
        ] }),
        createBar,
        !boardThreads.length && !creating ? /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-empty", children: [
          /* @__PURE__ */ jsxRuntime.jsx("b", { children: sdk.T("暂无项目任务", "No tasks yet") }),
          /* @__PURE__ */ jsxRuntime.jsx("span", { children: sdk.T("给老板下达目标后，每条工作线会自动生成任务卡片；也可以点右上角「+ 新建任务」直接立项派工。", "Each task thread delegated by the Boss appears here automatically.") })
        ] }) : /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sw-board-cols", children: THREAD_STATUS_META.map((col) => {
          const list = grouped[col.key];
          const isOver = dragOverCol === col.key && draggingId !== null;
          return /* @__PURE__ */ jsxRuntime.jsxs(
            "section",
            {
              className: `gah-sw-col col-${col.tone}${isOver ? " is-drop-target" : ""}`,
              "data-column": col.key,
              onDragOver: (e) => {
                e.preventDefault();
                e.dataTransfer.dropEffect = "move";
                if (dragOverCol !== col.key) setDragOverCol(col.key);
              },
              onDragLeave: (e) => {
                if (!e.currentTarget.contains(e.relatedTarget) && dragOverCol === col.key) {
                  setDragOverCol(null);
                }
              },
              onDrop: (e) => {
                e.preventDefault();
                const tid = e.dataTransfer.getData("text/plain") || draggingId;
                setDraggingId(null);
                setDragOverCol(null);
                if (tid) void moveThread(tid, col.key);
              },
              children: [
                /* @__PURE__ */ jsxRuntime.jsxs("header", { className: "gah-sw-col-head", children: [
                  /* @__PURE__ */ jsxRuntime.jsx("span", { className: `gah-sw-col-dot col-${col.tone}` }),
                  /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-col-title", children: col.label() }),
                  /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-col-count", children: list.length }),
                  col.key === "todo" ? /* @__PURE__ */ jsxRuntime.jsx(
                    "button",
                    {
                      type: "button",
                      className: "gah-sw-col-add",
                      title: sdk.T("新建任务", "New task"),
                      "aria-label": sdk.T("新建任务", "New task"),
                      onClick: () => onCreatingChange(!creating),
                      children: "+"
                    }
                  ) : null
                ] }),
                /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sw-col-list", children: !list.length ? /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sw-col-empty", children: isOver ? sdk.T("松手移入此列", "Drop here") : sdk.T("暂无任务", "No tasks") }) : list.map((t) => {
                  var _a, _b;
                  const running = (t.running_count || 0) > 0;
                  const errored = (t.error_count || 0) > 0 || Boolean(t.escalated);
                  const members = t.members || [];
                  const memberMap = new Map(members.map((m) => [m.name, m]));
                  const chain = (((_a = t.pipeline) == null ? void 0 : _a.length) ? t.pipeline : members.map((m) => m.name)).filter((n) => memberMap.has(n));
                  const ownerIdx = t.current_owner ? chain.indexOf(t.current_owner) : chain.length - 1;
                  const checklist = t.checklist || [];
                  const checkDone = checklist.filter((i) => i.done).length;
                  const checkPct = checklist.length ? Math.round(checkDone / checklist.length * 100) : 0;
                  const lm = t.last_message;
                  const bodyText = ((_b = t.note) == null ? void 0 : _b.trim()) || (lm ? `${actorLabel(lm.from)} → ${actorLabel(lm.to)}：${lm.text.replace(/\s+/g, " ")}` : "");
                  return /* @__PURE__ */ jsxRuntime.jsxs(
                    "article",
                    {
                      draggable: !busy,
                      className: `gah-sw-kcard${running ? " is-running" : ""}${errored && col.key !== "done" ? " is-error" : ""}${col.key === "done" ? " is-done" : ""}${draggingId === t.id ? " is-dragging" : ""}`,
                      "data-thread": t.id,
                      onDragStart: (e) => {
                        e.dataTransfer.setData("text/plain", t.id);
                        e.dataTransfer.effectAllowed = "move";
                        setDraggingId(t.id);
                      },
                      onDragEnd: () => {
                        setDraggingId(null);
                        setDragOverCol(null);
                      },
                      onClick: () => selectTask(t.id),
                      children: [
                        /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-kcard-head", children: [
                          /* @__PURE__ */ jsxRuntime.jsx("strong", { className: "gah-sw-kcard-title", children: t.title || t.id }),
                          running ? /* @__PURE__ */ jsxRuntime.jsxs("span", { className: "gah-sw-kcard-live", children: [
                            /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-dot running" }),
                            sdk.T("运行中", "Live")
                          ] }) : errored && col.key !== "done" ? /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-kcard-alert", children: sdk.T("需处理", "Alert") }) : null
                        ] }),
                        col.key === "waiting" && waitingText(t) ? /* @__PURE__ */ jsxRuntime.jsx("p", { className: "gah-sw-kcard-summary", title: waitingText(t), children: waitingText(t) }) : null,
                        bodyText ? /* @__PURE__ */ jsxRuntime.jsx("p", { className: "gah-sw-kcard-summary", title: bodyText, children: bodyText }) : null,
                        checklist.length > 0 ? /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-kcard-prog", children: [
                          /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sw-kcard-prog-track", children: /* @__PURE__ */ jsxRuntime.jsx("div", { className: `gah-sw-kcard-prog-fill${checkDone === checklist.length ? " full" : ""}`, style: { width: `${checkPct}%` } }) }),
                          /* @__PURE__ */ jsxRuntime.jsxs("span", { className: "gah-sw-kcard-prog-num", children: [
                            checkDone,
                            "/",
                            checklist.length
                          ] })
                        ] }) : null,
                        chain.length > 0 ? /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sw-pipeline", children: chain.map((name, idx) => {
                          const m = memberMap.get(name);
                          const isRunning = m.status === "running" || m.status === "starting";
                          const isErr = m.status === "error";
                          const isPassed = col.key === "done" || !isRunning && !isErr && ownerIdx >= 0 && idx < ownerIdx;
                          return /* @__PURE__ */ jsxRuntime.jsxs("span", { className: "gah-sw-pipe-seg", children: [
                            idx > 0 ? /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-pipe-arrow", "aria-hidden": "true", children: "→" }) : null,
                            /* @__PURE__ */ jsxRuntime.jsxs(
                              "button",
                              {
                                type: "button",
                                className: `gah-sw-pipe-node${isRunning ? " is-running" : isErr ? " is-error" : isPassed ? " is-passed" : ""}`,
                                onClick: (e) => {
                                  e.stopPropagation();
                                  void openSession(m.session, `${name} · ${t.title || t.id}`);
                                },
                                children: [
                                  isPassed ? /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-pipe-check", "aria-hidden": "true", children: "✓" }) : /* @__PURE__ */ jsxRuntime.jsx("span", { className: `gah-sw-dot ${m.status}` }),
                                  /* @__PURE__ */ jsxRuntime.jsx("span", { children: name })
                                ]
                              }
                            )
                          ] }, name);
                        }) }) : null,
                        /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-kcard-foot", children: [
                          /* @__PURE__ */ jsxRuntime.jsxs("span", { className: "gah-sw-kcard-meta", children: [
                            (t.message_count ?? 0) > 0 ? sdk.T(`${t.message_count} 条`, `${t.message_count} msgs`) : sdk.T("未开始", "Not started"),
                            t.completed_at || t.updated ? ` · ${fmtShortTime(t.completed_at || t.updated)}` : ""
                          ] }),
                          /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sw-kcard-acts", children: col.key === "todo" ? /* @__PURE__ */ jsxRuntime.jsx(
                            "button",
                            {
                              type: "button",
                              className: "gah-sw-kcard-act primary",
                              disabled: busy,
                              onClick: (e) => {
                                e.stopPropagation();
                                void post("thread", { action: "dispatch", thread: t.id, to: "boss" });
                              },
                              children: sdk.T("派给老板", "Dispatch")
                            }
                          ) : col.key === "blocked" ? /* @__PURE__ */ jsxRuntime.jsx(
                            "button",
                            {
                              type: "button",
                              className: "gah-sw-kcard-act warn",
                              disabled: busy,
                              onClick: (e) => {
                                e.stopPropagation();
                                void post("thread", { action: "dispatch", thread: t.id, to: "boss" });
                              },
                              children: sdk.T("唤醒处理", "Unblock")
                            }
                          ) : col.key === "in_progress" ? /* @__PURE__ */ jsxRuntime.jsx(
                            "button",
                            {
                              type: "button",
                              className: "gah-sw-kcard-act",
                              disabled: busy,
                              onClick: (e) => {
                                e.stopPropagation();
                                void moveThread(t.id, "done");
                              },
                              children: sdk.T("标记完成", "Done")
                            }
                          ) : /* @__PURE__ */ jsxRuntime.jsx(
                            "button",
                            {
                              type: "button",
                              className: "gah-sw-kcard-act",
                              disabled: busy,
                              onClick: (e) => {
                                e.stopPropagation();
                                void moveThread(t.id, "in_progress");
                              },
                              children: col.key === "waiting" ? sdk.T("恢复推进", "Resume") : sdk.T("重开", "Reopen")
                            }
                          ) })
                        ] })
                      ]
                    },
                    t.id
                  );
                }) })
              ]
            },
            col.key
          );
        }) })
      ] });
    }
    return /* @__PURE__ */ jsxRuntime.jsxs("div", { className: `gah-sw-split${mobileDetail ? " is-detail" : ""}`, children: [
      /* @__PURE__ */ jsxRuntime.jsx("aside", { className: "gah-sw-split-nav", "aria-label": sdk.T("任务列表", "Task list"), children: /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-split-nav-scroll", children: [
        /* @__PURE__ */ jsxRuntime.jsx(
          "button",
          {
            type: "button",
            className: `gah-sw-trow gah-sw-trow-all${selectedId === "all" ? " active" : ""}`,
            "data-nav-thread": "all",
            onClick: () => selectTask("all"),
            children: /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-trow-top", children: [
              /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-trow-title", children: sdk.T("全部协作动态", "All activity") }),
              /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-trow-badge", children: view.messages.length })
            ] })
          }
        ),
        TASK_GROUP_ORDER.map((group) => {
          const list = grouped[group.key];
          if (!list.length) return null;
          const isDoneGroup = group.key === "done";
          const collapsed = isDoneGroup && doneCollapsed;
          return /* @__PURE__ */ jsxRuntime.jsxs("div", { className: `gah-sw-tgroup group-${group.tone}`, "data-group": group.key, children: [
            /* @__PURE__ */ jsxRuntime.jsxs(
              "button",
              {
                type: "button",
                className: "gah-sw-tgroup-head",
                "aria-expanded": !collapsed,
                onClick: () => {
                  if (isDoneGroup) setDoneCollapsed((v) => !v);
                },
                children: [
                  /* @__PURE__ */ jsxRuntime.jsx("span", { className: `gah-sw-col-dot col-${group.tone}` }),
                  /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-tgroup-label", children: group.label() }),
                  /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-tgroup-cnt", children: list.length }),
                  isDoneGroup ? /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-tgroup-chev", children: collapsed ? "▸" : "▾" }) : null
                ]
              }
            ),
            !collapsed ? /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sw-tgroup-list", children: list.map((t) => {
              var _a, _b;
              const running = (t.running_count || 0) > 0;
              const checklist = t.checklist || [];
              const checkDone = checklist.filter((i) => i.done).length;
              const pipe = ((_a = t.pipeline) == null ? void 0 : _a.length) ? t.pipeline : (t.members || []).map((m) => m.name);
              const subtitle = pipe.length ? pipe.join(" → ") : (t.note || ((_b = t.last_message) == null ? void 0 : _b.text) || sdk.T("待分配", "Unassigned")).replace(/\s+/g, " ");
              return /* @__PURE__ */ jsxRuntime.jsxs(
                "button",
                {
                  type: "button",
                  className: `gah-sw-trow${selectedId === t.id ? " active" : ""}${running ? " is-running" : ""}${group.key === "done" ? " is-done" : ""}`,
                  "data-thread": t.id,
                  onClick: () => selectTask(t.id),
                  children: [
                    /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-trow-top", children: [
                      group.key === "done" ? /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-pipe-check", "aria-hidden": "true", children: "✓" }) : /* @__PURE__ */ jsxRuntime.jsx("span", { className: `gah-sw-dot ${running ? "running" : group.key === "blocked" ? "error" : "idle"}` }),
                      /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-trow-title", children: t.title || t.id }),
                      running ? /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-trow-live", children: sdk.T("运行中", "Live") }) : checklist.length > 0 ? /* @__PURE__ */ jsxRuntime.jsxs("span", { className: "gah-sw-trow-prog", children: [
                        checkDone,
                        "/",
                        checklist.length
                      ] }) : t.updated ? /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-trow-time", children: fmtShortTime(t.completed_at || t.updated) }) : null
                    ] }),
                    /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sw-trow-sub", children: subtitle })
                  ]
                },
                t.id
              );
            }) }) : null
          ] }, group.key);
        }),
        !boardThreads.length ? /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sw-split-empty-nav", children: sdk.T("还没有任务，给老板发目标或点「+ 新建任务」即可创建。", "No tasks yet. Tell the Boss a goal or click + New task.") }) : null
      ] }) }),
      /* @__PURE__ */ jsxRuntime.jsxs("section", { className: "gah-sw-split-main", children: [
        createBar,
        selected ? /* @__PURE__ */ jsxRuntime.jsx(
          TaskDetailPane,
          {
            thread: selected,
            view,
            busy,
            api,
            post,
            openSession,
            onMobileBack: () => setMobileDetail(false),
            onCollapse: () => setDetailOpen(false)
          },
          `${view.id}:${selected.id}`
        ) : /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-detail", "data-detail-thread": "all", children: [
          /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-detail-all-head", children: [
            /* @__PURE__ */ jsxRuntime.jsxs("button", { type: "button", className: "gah-sw-mobile-back", onClick: () => setMobileDetail(false), children: [
              /* @__PURE__ */ jsxRuntime.jsx(BackIcon, {}),
              /* @__PURE__ */ jsxRuntime.jsx("span", { children: sdk.T("任务", "Tasks") })
            ] }),
            /* @__PURE__ */ jsxRuntime.jsx("h3", { children: sdk.T("全部协作动态", "All Team Activity") }),
            /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-detail-muted", children: sdk.T(`最近 ${view.messages.length} 条`, `Latest ${view.messages.length}`) }),
            /* @__PURE__ */ jsxRuntime.jsxs(
              "button",
              {
                type: "button",
                className: "gah-sw-collapse-btn",
                style: { marginLeft: "auto" },
                title: sdk.T("收起右侧详情，展开任务看板", "Collapse detail pane to Kanban board"),
                onClick: () => setDetailOpen(false),
                children: [
                  /* @__PURE__ */ jsxRuntime.jsx(CollapsePaneIcon, {}),
                  /* @__PURE__ */ jsxRuntime.jsx("span", { children: sdk.T("看板", "Board") })
                ]
              }
            )
          ] }),
          /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sw-detail-feed", children: /* @__PURE__ */ jsxRuntime.jsx(MessageTimeline, { messages: view.messages, openSession, showThreadChip: true }) })
        ] })
      ] })
    ] });
  }
  function RosterPanel({ view, state, busy, api, post, openSession }) {
    var _a, _b, _c, _d, _e, _f;
    const [catalog, setCatalog] = react.useState(null);
    const [acpOptions, setAcpOptions] = react.useState(() => {
      const init = {};
      for (const [k, data] of acpOptionCache) init[k] = { status: "ready", data };
      return init;
    });
    react.useEffect(() => {
      let alive = true;
      api.post("models", { session_id: view.id }).then((res) => {
        if (alive && res) setCatalog(res);
      }).catch(() => {
      });
      return () => {
        alive = false;
      };
    }, [api, view.id]);
    const activeAcpKey = react.useMemo(() => {
      const available = new Set(((catalog == null ? void 0 : catalog.acp_agents) || []).filter((a) => a.available).map((a) => a.name));
      if (!available.size) return "";
      const ids = /* @__PURE__ */ new Set();
      for (const m of view.members) {
        const parsed = splitAcpModel(m.model);
        if (parsed && available.has(parsed.agent)) ids.add(parsed.agent);
      }
      return [...ids].sort().join(",");
    }, [view.members, catalog == null ? void 0 : catalog.acp_agents]);
    const loadAgentOptions = react.useCallback((agent, refresh = false) => {
      setAcpOptions((prev) => {
        var _a2, _b2, _c2;
        if (!refresh && (((_a2 = prev[agent]) == null ? void 0 : _a2.status) === "ready" || ((_b2 = prev[agent]) == null ? void 0 : _b2.status) === "loading")) return prev;
        return { ...prev, [agent]: { status: "loading", data: (_c2 = prev[agent]) == null ? void 0 : _c2.data } };
      });
      fetchAcpOptions(api, agent, refresh).then((data) => {
        setAcpOptions((prev) => ({ ...prev, [agent]: { status: "ready", data } }));
      }).catch((err) => {
        setAcpOptions((prev) => {
          var _a2;
          return { ...prev, [agent]: { status: "error", data: (_a2 = prev[agent]) == null ? void 0 : _a2.data, error: sdk.errorText(err) } };
        });
      });
    }, [api]);
    react.useEffect(() => {
      if (!activeAcpKey) return;
      for (const agent of activeAcpKey.split(",")) {
        if (agent) loadAgentOptions(agent);
      }
    }, [activeAcpKey, loadAgentOptions]);
    const baseEfforts = ((_a = catalog == null ? void 0 : catalog.efforts) == null ? void 0 : _a.length) ? catalog.efforts : ((_c = (_b = state.effort) == null ? void 0 : _b.options) == null ? void 0 : _c.length) ? state.effort.options : DEFAULT_EFFORTS;
    const bossModelItem = view.me === "boss" ? (_e = (_d = state.models) == null ? void 0 : _d.items) == null ? void 0 : _e.find((it) => {
      var _a2;
      return it.id === ((_a2 = state.models) == null ? void 0 : _a2.current);
    }) : void 0;
    const bossModelName = (bossModelItem == null ? void 0 : bossModelItem.name) || (bossModelItem == null ? void 0 : bossModelItem.model) || "";
    const bossEffort = view.me === "boss" ? ((_f = state.effort) == null ? void 0 : _f.current) || "" : "";
    const runningCount = view.members.filter((m) => m.running_threads > 0 || m.status === "running").length;
    return /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sw-pane", children: /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-roster", children: [
      /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-boss-bar", children: [
        /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-boss-left", children: [
          /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-avatar tone-boss", "aria-hidden": "true", children: actorInitial("boss") }),
          /* @__PURE__ */ jsxRuntime.jsx("strong", { className: "gah-sw-boss-name", children: sdk.T("老板", "Boss") }),
          /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-boss-tag", children: sdk.T("本会话", "this session") }),
          /* @__PURE__ */ jsxRuntime.jsxs("span", { className: `gah-sw-status-pill state-${view.boss.status}`, children: [
            /* @__PURE__ */ jsxRuntime.jsx("span", { className: `gah-sw-dot ${view.boss.status}` }),
            statusText(view.boss.status)
          ] }),
          /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-runs", children: sdk.T(`${view.boss.runs} 轮`, `${view.boss.runs} runs`) }),
          bossModelName ? /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-meta-pill", children: bossModelName }) : null,
          bossEffort ? /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-meta-pill accent", children: sdk.T(`强度 ${bossEffort}`, `effort ${bossEffort}`) }) : null
        ] }),
        /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-boss-right", children: [
          /* @__PURE__ */ jsxRuntime.jsxs("span", { className: "gah-sw-roster-sum", children: [
            sdk.T(`${view.members.length} 名员工`, `${view.members.length} member(s)`),
            runningCount > 0 ? sdk.T(` · ${runningCount} 运行中`, ` · ${runningCount} active`) : ""
          ] }),
          view.me !== "boss" ? /* @__PURE__ */ jsxRuntime.jsxs("button", { type: "button", className: "gah-sw-ctrl-btn", onClick: () => void openSession(view.id, sdk.T("老板会话", "Boss")), children: [
            /* @__PURE__ */ jsxRuntime.jsx("span", { children: sdk.T("打开会话", "Open") }),
            /* @__PURE__ */ jsxRuntime.jsx(JumpIcon, {})
          ] }) : null
        ] }),
        view.boss.error ? /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sw-err", children: view.boss.error }) : null
      ] }),
      !view.members.length ? /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-empty", children: [
        /* @__PURE__ */ jsxRuntime.jsx("b", { children: sdk.T("老板还没有招募员工", "No employees hired yet") }),
        /* @__PURE__ */ jsxRuntime.jsx("span", { children: sdk.T("直接告诉老板你的目标，老板会根据需要自行招募员工并分工。", "Tell the Boss your goal and they will hire employees as needed.") })
      ] }) : /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sw-roster-list", children: view.members.map((m) => {
        var _a2, _b2, _c2, _d2, _e2, _f2, _g, _h;
        const currentModel = m.model_key || m.model || "";
        const acp = splitAcpModel(m.model);
        const selectValue = acp ? `acp:${acp.agent}` : currentModel;
        const availableAcp = ((catalog == null ? void 0 : catalog.acp_agents) || []).filter((a) => a.available);
        const acpRow = acp ? ((catalog == null ? void 0 : catalog.acp_agents) || []).find((a) => a.name === acp.agent) : void 0;
        const acpEntry = acp ? acpOptions[acp.agent] : void 0;
        const rawAcpChoices = ((_c2 = (_b2 = (_a2 = acpEntry == null ? void 0 : acpEntry.data) == null ? void 0 : _a2.model) == null ? void 0 : _b2.options) == null ? void 0 : _c2.length) ? acpEntry.data.model.options : ((acpRow == null ? void 0 : acpRow.models) || []).map((v) => ({ value: v, name: v }));
        const acpChoices = (acp == null ? void 0 : acp.subModel) && !rawAcpChoices.some((o) => o.value === acp.subModel) ? [{ value: acp.subModel, name: acp.subModel }, ...rawAcpChoices] : rawAcpChoices;
        const acpDefaultId = ((_e2 = (_d2 = acpEntry == null ? void 0 : acpEntry.data) == null ? void 0 : _d2.model) == null ? void 0 : _e2.current) || "";
        const acpDefaultName = acpDefaultId ? ((_f2 = acpChoices.find((o) => o.value === acpDefaultId)) == null ? void 0 : _f2.name) || acpDefaultId : "";
        const acpLoading = Boolean(acp && (acpEntry == null ? void 0 : acpEntry.status) === "loading" && !acpChoices.length);
        const acpError = Boolean(acp && (acpEntry == null ? void 0 : acpEntry.status) === "error" && !acpChoices.length);
        const knownModel = !selectValue || Boolean(catalog == null ? void 0 : catalog.models.some((r) => (r.key || r.name) === selectValue)) || availableAcp.some((a) => a.model === selectValue);
        const acpEfforts = (((_h = (_g = acpEntry == null ? void 0 : acpEntry.data) == null ? void 0 : _g.effort) == null ? void 0 : _h.options) || []).map((o) => o.value).filter((v) => /^[a-z]{2,12}$/i.test(v));
        const memberBaseEfforts = acpEfforts.length ? acpEfforts : baseEfforts;
        const effortOptions = m.effort && !memberBaseEfforts.includes(m.effort) ? [...memberBaseEfforts, m.effort] : memberBaseEfforts;
        const showSummary = Boolean(m.summary && m.summary !== m.role);
        const sess = memberSession(m);
        const showSub = showSummary || Boolean(sess);
        const sessLabel = sess && sess.title && sess.thread !== "main" ? sdk.T(`员工会话 · ${sess.title}`, `Session · ${sess.title}`) : sdk.T("员工会话", "Employee session");
        return /* @__PURE__ */ jsxRuntime.jsxs("div", { className: `gah-sw-card gah-sw-member-row state-${m.status}`, "data-member": m.name, children: [
          /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-member-top", children: [
            /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-member-id", children: [
              /* @__PURE__ */ jsxRuntime.jsxs("span", { className: "gah-sw-avatar-wrap", children: [
                /* @__PURE__ */ jsxRuntime.jsx("span", { className: `gah-sw-avatar tone-${actorTone(m.name)}`, "aria-hidden": "true", children: actorInitial(m.name) }),
                /* @__PURE__ */ jsxRuntime.jsx("span", { className: `gah-sw-dot ${m.status}`, title: statusText(m.status) })
              ] }),
              /* @__PURE__ */ jsxRuntime.jsx("strong", { className: "gah-sw-member-name", children: m.name }),
              m.role ? /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-member-role", children: m.role }) : null,
              m.status !== "idle" ? /* @__PURE__ */ jsxRuntime.jsx("span", { className: `gah-sw-status-pill state-${m.status}`, children: statusText(m.status) }) : null
            ] }),
            /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-member-controls", children: [
              /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-model-group", children: [
                catalog ? /* @__PURE__ */ jsxRuntime.jsxs(
                  "select",
                  {
                    className: `gah-sw-model-select${acp ? " is-acp" : ""}`,
                    "aria-label": sdk.T(`为 ${m.name} 选择模型`, `Model for ${m.name}`),
                    value: selectValue,
                    disabled: busy,
                    onChange: (e) => void post("model", { name: m.name, model: e.target.value }),
                    children: [
                      /* @__PURE__ */ jsxRuntime.jsx("option", { value: "", children: sdk.T("跟随老板模型", "Inherit Boss") }),
                      !knownModel ? /* @__PURE__ */ jsxRuntime.jsx("option", { value: selectValue, children: acp ? acp.agent : m.model || selectValue }) : null,
                      groupModels(catalog.models).map((g, gi) => {
                        const opts = g.rows.map((r) => /* @__PURE__ */ jsxRuntime.jsx(
                          "option",
                          {
                            value: r.key || r.name,
                            title: g.label ? `${g.label} · ${r.model || r.name}` : r.model || r.name,
                            children: r.name
                          },
                          r.key || r.name
                        ));
                        return g.label ? /* @__PURE__ */ jsxRuntime.jsx("optgroup", { label: g.label, children: opts }, `p${gi}`) : opts;
                      }),
                      availableAcp.length ? /* @__PURE__ */ jsxRuntime.jsx("optgroup", { label: "ACP Agent", children: availableAcp.map((a) => /* @__PURE__ */ jsxRuntime.jsx("option", { value: a.model, children: a.name }, a.model)) }) : null
                    ]
                  }
                ) : /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-model-tag", children: m.model || sdk.T("默认模型", "Default") }),
                catalog && acp ? /* @__PURE__ */ jsxRuntime.jsxs(jsxRuntime.Fragment, { children: [
                  /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-model-div", "aria-hidden": "true" }),
                  /* @__PURE__ */ jsxRuntime.jsxs(
                    "select",
                    {
                      className: "gah-sw-acp-model-select",
                      "aria-label": sdk.T(`为 ${m.name} 选择 ${acp.agent} 模型`, `${acp.agent} model for ${m.name}`),
                      title: acpChoices.length ? sdk.T(`${acp.agent} 模型`, `${acp.agent} model`) : (acpEntry == null ? void 0 : acpEntry.error) || sdk.T(`加载 ${acp.agent} 可用模型`, `Load ${acp.agent} models`),
                      value: acp.subModel,
                      disabled: busy || acpLoading,
                      onChange: (e) => {
                        const sub = e.target.value;
                        void post("model", { name: m.name, model: sub ? `acp:${acp.agent}:${sub}` : `acp:${acp.agent}` });
                      },
                      children: [
                        /* @__PURE__ */ jsxRuntime.jsx("option", { value: "", children: acpLoading ? sdk.T("加载模型中…", "Loading…") : acpDefaultName ? sdk.T(`默认: ${acpDefaultName}`, `Default: ${acpDefaultName}`) : sdk.T("模型: 默认", "Model: default") }),
                        acpChoices.map((opt) => /* @__PURE__ */ jsxRuntime.jsx("option", { value: opt.value, children: opt.name }, opt.value))
                      ]
                    }
                  ),
                  acpError ? /* @__PURE__ */ jsxRuntime.jsx(
                    "button",
                    {
                      type: "button",
                      className: "gah-sw-acp-retry",
                      disabled: busy,
                      title: (acpEntry == null ? void 0 : acpEntry.error) || sdk.T("重试加载模型", "Retry loading models"),
                      "aria-label": sdk.T("重试加载模型", "Retry loading models"),
                      onClick: () => loadAgentOptions(acp.agent, true),
                      children: "↻"
                    }
                  ) : null
                ] }) : null,
                /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-model-div", "aria-hidden": "true" }),
                /* @__PURE__ */ jsxRuntime.jsxs(
                  "select",
                  {
                    className: `gah-sw-effort-select${m.effort ? " is-set" : ""}`,
                    "aria-label": sdk.T(`为 ${m.name} 选择推理强度`, `Reasoning effort for ${m.name}`),
                    title: sdk.T("推理强度（选“默认”则跟随老板或模型默认）", "Reasoning effort (default inherits Boss/model default)"),
                    value: m.effort || "",
                    disabled: busy,
                    onChange: (e) => void post("model", { name: m.name, effort: e.target.value }),
                    children: [
                      /* @__PURE__ */ jsxRuntime.jsx("option", { value: "", children: sdk.T("强度: 默认", "Effort: default") }),
                      effortOptions.map((lv) => /* @__PURE__ */ jsxRuntime.jsx("option", { value: lv, children: sdk.T(`强度: ${lv}`, `Effort: ${lv}`) }, lv))
                    ]
                  }
                )
              ] }),
              m.running_threads > 0 ? /* @__PURE__ */ jsxRuntime.jsxs(
                "button",
                {
                  type: "button",
                  className: "gah-sw-row-btn danger",
                  disabled: busy,
                  title: sdk.T(`停止 ${m.name}`, `Stop ${m.name}`),
                  onClick: () => void post("cancel", { member: m.name }),
                  children: [
                    /* @__PURE__ */ jsxRuntime.jsx(StopIcon, {}),
                    /* @__PURE__ */ jsxRuntime.jsx("span", { children: sdk.T("停止", "Stop") })
                  ]
                }
              ) : sess ? /* @__PURE__ */ jsxRuntime.jsxs(
                "button",
                {
                  type: "button",
                  className: "gah-sw-row-btn",
                  disabled: busy,
                  title: sdk.T(`重置 ${m.name} 的会话上下文（保留岗位 SOP 与笔记）`, `Reset ${m.name}'s session context (keeps SOP & notes)`),
                  onClick: () => void (async () => {
                    const ok = await sdk.confirmDialog({
                      title: sdk.T(`重置 ${m.name} 的会话？`, `Reset ${m.name}'s session?`),
                      message: sdk.T("将清空该员工当前会话上下文并开一个干净会话；其岗位 SOP、团队规则和个人笔记都会保留。", "This replaces the employee session with a fresh empty context. Their role SOP, team rules, and personal notes are preserved."),
                      confirm: sdk.T("重置会话", "Reset session")
                    });
                    if (ok) await post("reset", { name: m.name });
                  })(),
                  children: [
                    /* @__PURE__ */ jsxRuntime.jsx(ResetIcon, {}),
                    /* @__PURE__ */ jsxRuntime.jsx("span", { children: sdk.T("重置会话", "Reset") })
                  ]
                }
              ) : null,
              /* @__PURE__ */ jsxRuntime.jsx(
                "button",
                {
                  type: "button",
                  className: "gah-sw-ghost-danger",
                  disabled: busy,
                  "aria-label": sdk.T(`移除 ${m.name}`, `Remove ${m.name}`),
                  title: sdk.T(`移除 ${m.name}`, `Remove ${m.name}`),
                  onClick: () => void post("remove", { name: m.name }),
                  children: /* @__PURE__ */ jsxRuntime.jsx(TrashIcon, {})
                }
              )
            ] })
          ] }),
          showSub ? /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-member-sub", children: [
            showSummary ? /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sw-member-summary", title: m.summary, children: m.summary }) : null,
            sess ? /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sw-member-threads", children: /* @__PURE__ */ jsxRuntime.jsxs(
              "button",
              {
                type: "button",
                className: `gah-sw-slot ${sess.status}`,
                onClick: () => void openSession(sess.session, m.name),
                title: sess.error || sdk.T(`点击进入 ${m.name} 的完整会话`, `Open ${m.name}'s session`),
                children: [
                  /* @__PURE__ */ jsxRuntime.jsx("span", { className: `gah-sw-dot ${sess.status}` }),
                  /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-slot-title", children: sessLabel }),
                  /* @__PURE__ */ jsxRuntime.jsx("small", { children: sess.runs }),
                  /* @__PURE__ */ jsxRuntime.jsx(JumpIcon, {})
                ]
              }
            ) }) : null
          ] }) : null
        ] }, m.name);
      }) })
    ] }) });
  }
  function SchedulesPanel({ view, busy, post }) {
    const reflections = view.reflections || [];
    const schedules = view.schedules || [];
    if (!reflections.length && !schedules.length) {
      return /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sw-pane", children: /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-empty", children: [
        /* @__PURE__ */ jsxRuntime.jsx("b", { children: sdk.T("暂无事件监听与定时巡检", "No event monitors or schedules") }),
        /* @__PURE__ */ jsxRuntime.jsx("span", { children: sdk.T("老板可通过事件监听（零 token 守望外部条件，命中才唤醒）或定时巡检（固定周期复盘）驱动团队自动运转。", "The Boss can register zero-token event monitors (swarm_reflect) or recurring schedules (swarm_schedule) to keep the team self-driving.") })
      ] }) });
    }
    const showSections = reflections.length > 0 && schedules.length > 0;
    return /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sw-pane", children: /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-schedules", children: [
      reflections.length ? /* @__PURE__ */ jsxRuntime.jsxs(jsxRuntime.Fragment, { children: [
        showSections ? /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-sec-head", children: [
          /* @__PURE__ */ jsxRuntime.jsx("span", { children: sdk.T("事件监听 (Reflect)", "Event Monitors (Reflect)") }),
          /* @__PURE__ */ jsxRuntime.jsx("small", { children: reflections.length })
        ] }) : null,
        reflections.map((r) => /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-card", "data-reflect": r.id, children: [
          /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-card-head", children: [
            /* @__PURE__ */ jsxRuntime.jsx("span", { className: `gah-sw-dot ${reflectDotClass(r.status)}` }),
            /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-card-title", children: [
              /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-card-name", children: [
                /* @__PURE__ */ jsxRuntime.jsx("strong", { children: r.title }),
                /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-badge reflect", children: sdk.T("事件监听", "Reflect") }),
                /* @__PURE__ */ jsxRuntime.jsxs("span", { className: "gah-sw-meta-pill", children: [
                  "→ ",
                  actorLabel(r.target || "boss")
                ] }),
                r.thread && r.thread !== "main" ? /* @__PURE__ */ jsxRuntime.jsxs("span", { className: "gah-sw-thread-chip", children: [
                  "#",
                  r.thread
                ] }) : null
              ] }),
              /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-boss-meta", children: [
                /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-runs", children: reflectStatusText(r.status) }),
                /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-runs", children: sdk.T(`每 ${fmtInterval(r.interval || 5)} 检查`, `Check every ${fmtInterval(r.interval || 5)}`) }),
                /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-runs", children: sdk.T(`已触发 ${r.triggers || 0} 次`, `${r.triggers || 0} trigger(s)`) }),
                r.once ? /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-meta-pill", children: sdk.T("单次", "Once") }) : null,
                !r.expires ? /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-meta-pill", children: sdk.T("长期", "Permanent") }) : null,
                /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-qid", children: r.id })
              ] })
            ] }),
            /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sw-card-actions", children: /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", className: "danger", disabled: busy, onClick: () => void post("reflect", { action: "stop", reflect_id: r.id }), children: sdk.T("停止", "Stop") }) })
          ] }),
          r.instruction ? /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sw-schedule-prompt", children: r.instruction }) : null,
          r.error ? /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sw-err", children: r.error }) : null
        ] }, r.id))
      ] }) : null,
      schedules.length ? /* @__PURE__ */ jsxRuntime.jsxs(jsxRuntime.Fragment, { children: [
        showSections ? /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-sec-head", children: [
          /* @__PURE__ */ jsxRuntime.jsx("span", { children: sdk.T("定时巡检 (Schedule)", "Recurring Schedules") }),
          /* @__PURE__ */ jsxRuntime.jsx("small", { children: schedules.length })
        ] }) : null,
        schedules.map((s) => /* @__PURE__ */ jsxRuntime.jsxs("div", { className: `gah-sw-card${s.enabled ? "" : " disabled"}`, children: [
          /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-card-head", children: [
            /* @__PURE__ */ jsxRuntime.jsx("span", { className: `gah-sw-dot ${s.enabled ? "running" : "idle"}` }),
            /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sw-card-title", children: /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-card-name", children: [
              /* @__PURE__ */ jsxRuntime.jsx("strong", { children: s.title }),
              /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-badge info", children: sdk.T(`每 ${fmtInterval(s.interval_seconds)}`, `Every ${fmtInterval(s.interval_seconds)}`) }),
              /* @__PURE__ */ jsxRuntime.jsxs("span", { className: "gah-sw-badge", children: [
                "→ ",
                !s.target || s.target === "boss" ? sdk.T("老板", "Boss") : s.target
              ] }),
              /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-runs", children: sdk.T(`已触发 ${s.runs} 次`, `${s.runs} run(s)`) })
            ] }) }),
            /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-card-actions", children: [
              /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", disabled: busy, onClick: () => void post("schedule", { action: "toggle", id: s.id, enabled: !s.enabled }), children: s.enabled ? sdk.T("停用", "Pause") : sdk.T("启用", "Enable") }),
              /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", className: "danger", disabled: busy, onClick: () => void post("schedule", { action: "remove", id: s.id }), children: sdk.T("删除", "Delete") })
            ] })
          ] }),
          /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sw-schedule-prompt", children: s.prompt })
        ] }, s.id))
      ] }) : null
    ] }) });
  }
  function TeamActivityView({ api }) {
    var _a;
    const { state, data, sid, busy, post, openSession } = useSwarm(api);
    const [tab, setTab] = react.useState("tasks");
    const [creatingTask, setCreatingTask] = react.useState(false);
    const position = react.useMemo(() => react.createRef(), [sid]);
    const view = data == null ? void 0 : data.view;
    if (!sid || !view || !view.enabled && !view.messages.length && !view.members.length) return null;
    const taskCount = (view.threads || []).filter(isBoardThread).length;
    const runningWorkers = view.members.reduce((sum, m) => sum + (m.running_threads || 0), 0);
    const label = runningWorkers > 0 ? sdk.T(`团队动态 (${runningWorkers} 运行中)`, `Team Activity (${runningWorkers})`) : sdk.T("团队动态", "Team Activity");
    return /* @__PURE__ */ jsxRuntime.jsx(sdk.ViewPanel, { api, label, order: 6, className: "gah-sw-view", children: /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-shell", children: [
      /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sw-toolbar", children: /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-toolbar-inner", children: [
        /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-subtabs", role: "tablist", children: [
          /* @__PURE__ */ jsxRuntime.jsxs("button", { type: "button", role: "tab", "aria-selected": tab === "tasks", className: tab === "tasks" ? "active" : "", onClick: () => setTab("tasks"), children: [
            /* @__PURE__ */ jsxRuntime.jsx("span", { children: sdk.T("任务与协作", "Tasks") }),
            /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-tab-count", children: taskCount || view.messages.length })
          ] }),
          /* @__PURE__ */ jsxRuntime.jsxs("button", { type: "button", role: "tab", "aria-selected": tab === "roster", className: tab === "roster" ? "active" : "", onClick: () => setTab("roster"), children: [
            /* @__PURE__ */ jsxRuntime.jsx("span", { children: sdk.T("员工花名册", "Roster") }),
            /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-tab-count", children: view.members.length })
          ] }),
          view.me === "boss" ? /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", role: "tab", "aria-selected": tab === "boss", className: tab === "boss" ? "active" : "", onClick: () => setTab("boss"), children: /* @__PURE__ */ jsxRuntime.jsx("span", { children: sdk.T("老板执行过程", "Boss Log") }) }) : null,
          /* @__PURE__ */ jsxRuntime.jsxs("button", { type: "button", role: "tab", "aria-selected": tab === "schedules", className: tab === "schedules" ? "active" : "", onClick: () => setTab("schedules"), children: [
            /* @__PURE__ */ jsxRuntime.jsx("span", { children: sdk.T("定时与监听", "Monitors & Schedules") }),
            /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-tab-count", children: view.schedules.length + (((_a = view.reflections) == null ? void 0 : _a.length) || 0) })
          ] })
        ] }),
        /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-controls", children: [
          tab === "tasks" ? /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", className: "gah-sw-ctrl-btn gah-sw-new-btn", onClick: () => setCreatingTask((v) => !v), children: /* @__PURE__ */ jsxRuntime.jsx("span", { children: creatingTask ? sdk.T("取消新建", "Cancel") : sdk.T("+ 新建任务", "+ New task") }) }) : null,
          view.me !== "boss" ? /* @__PURE__ */ jsxRuntime.jsxs("button", { type: "button", className: "gah-sw-ctrl-btn", onClick: () => void openSession(view.id, sdk.T("老板会话", "Boss")), children: [
            /* @__PURE__ */ jsxRuntime.jsx(BackIcon, {}),
            /* @__PURE__ */ jsxRuntime.jsx("span", { children: sdk.T("返回老板会话", "Back to Boss") })
          ] }) : null,
          /* @__PURE__ */ jsxRuntime.jsxs(
            "button",
            {
              type: "button",
              className: `gah-sw-ctrl-btn${view.paused ? " is-paused" : ""}`,
              disabled: busy,
              onClick: () => void post("pause", { paused: !view.paused }),
              children: [
                view.paused ? /* @__PURE__ */ jsxRuntime.jsx(PlayIcon, {}) : /* @__PURE__ */ jsxRuntime.jsx(PauseIcon, {}),
                /* @__PURE__ */ jsxRuntime.jsx("span", { children: view.paused ? sdk.T("恢复团队", "Resume team") : sdk.T("暂停团队", "Pause team") })
              ]
            }
          )
        ] })
      ] }) }),
      /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-body", children: [
        tab === "tasks" ? /* @__PURE__ */ jsxRuntime.jsx(
          TasksWorkspace,
          {
            view,
            busy,
            api,
            post,
            openSession,
            creating: creatingTask,
            onCreatingChange: setCreatingTask
          }
        ) : null,
        tab === "roster" ? /* @__PURE__ */ jsxRuntime.jsx(RosterPanel, { view, state, busy, api, post, openSession }) : null,
        tab === "boss" && view.me === "boss" ? /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sw-pane gah-sw-pane-proc", children: /* @__PURE__ */ jsxRuntime.jsx(LiveBossLog, { sid, position }, sid) }) : null,
        tab === "schedules" ? /* @__PURE__ */ jsxRuntime.jsx(SchedulesPanel, { view, busy, post }) : null
      ] })
    ] }) });
  }
  function LiveBossLog({ sid, position }) {
    const messages = sdk.useHostSelector((s) => s.state.messages);
    return /* @__PURE__ */ jsxRuntime.jsx(BossProcessLog, { sid, messages: messages ?? [], position });
  }
  function SwarmPlugin({ api }) {
    react.useEffect(() => api.mount("composer-menu", /* @__PURE__ */ jsxRuntime.jsx(Toggle, { api })), [api]);
    react.useEffect(() => api.mount("header", /* @__PURE__ */ jsxRuntime.jsx(HeaderPanel, { api })), [api]);
    react.useEffect(() => api.mount("composer-top", /* @__PURE__ */ jsxRuntime.jsx(ComposerTop, { api })), [api]);
    return /* @__PURE__ */ jsxRuntime.jsx(TeamActivityView, { api });
  }
  sdk.defineReact("swarm", SwarmPlugin);
})(GAH.jsxRuntime, GAH.React, GAH);
