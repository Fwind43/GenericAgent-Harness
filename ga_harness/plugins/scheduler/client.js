(function(jsxRuntime, react, sdk) {
  "use strict";
  GAH.useHostMeta ?? (GAH.useHostMeta = GAH.useHost);
  GAH.useHostSelector ?? (GAH.useHostSelector = (select) => select(GAH.useHost()));
  const modelId = (m) => m.key || m.name || "";
  function defaultModelLabel(models) {
    const key = models == null ? void 0 : models.default_model;
    if (key) {
      const m = models == null ? void 0 : models.items.find((x) => modelId(x) === key);
      return sdk.T("默认（插件设置：", "Default (plugin setting: ") + (m ? m.name : key + sdk.T("，不可用", ", unavailable")) + sdk.T("）", ")");
    }
    return (models == null ? void 0 : models.current_name) ? sdk.T("默认（当前：", "Default (current: ") + models.current_name + sdk.T("）", ")") : sdk.T("默认（当前模型）", "Default (current model)");
  }
  const POLL_MS = 1500;
  const repeats = () => [
    ["daily", sdk.T("每天", "Every day")],
    ["weekday", sdk.T("工作日（周一至周五）", "Weekdays (Mon-Fri)")],
    ["weekly", sdk.T("每周", "Every week")],
    ["monthly", sdk.T("每月", "Every month")],
    ["once", sdk.T("仅一次", "Once")]
  ];
  const units = () => [["m", sdk.T("分钟", "minutes")], ["h", sdk.T("小时", "hours")], ["d", sdk.T("天", "days")]];
  const WEEKDAYS = () => [
    [0, sdk.T("周一", "Mon")],
    [1, sdk.T("周二", "Tue")],
    [2, sdk.T("周三", "Wed")],
    [3, sdk.T("周四", "Thu")],
    [4, sdk.T("周五", "Fri")],
    [5, sdk.T("周六", "Sat")],
    [6, sdk.T("周日", "Sun")]
  ];
  const EVERY = /^every_(\d+)([mhd])$/;
  const padTime = (v) => {
    const m = /^(\d{1,2}):(\d{2})$/.exec(v.trim());
    return m ? m[1].padStart(2, "0") + ":" + m[2] : v;
  };
  function weekdaysLabel(days) {
    if (!Array.isArray(days) || !days.length) return "";
    const map = new Map(WEEKDAYS());
    return days.filter((d) => map.has(d)).sort((a, b) => a - b).map((d) => map.get(d)).join("、");
  }
  function repeatLabel(r, weekdays) {
    const fixed = repeats().find(([v]) => v === r);
    const base2 = fixed ? fixed[1] : (() => {
      const m = EVERY.exec(r || "");
      return m ? sdk.T("每隔 ", "Every ") + m[1] + " " + units().find(([u]) => u === m[2])[1] : r || "-";
    })();
    const wd = weekdaysLabel(weekdays);
    return wd ? `${base2} (${wd})` : base2;
  }
  const q = (v) => encodeURIComponent(v);
  const base = (p) => p ? p.split(/[\\/]/).pop() : "";
  function when(value) {
    if (value === null || value === void 0 || value === "") return "-";
    const n = typeof value === "number" ? value : Number(value);
    const date = Number.isFinite(n) ? new Date(n < 1e12 ? n * 1e3 : n) : new Date(String(value));
    return Number.isNaN(date.getTime()) ? String(value) : date.toLocaleString();
  }
  const DONE = /* @__PURE__ */ new Set(["done", "completed", "finished", "success", "succeeded"]);
  function statusOf(run, running, error) {
    if (running) return { cls: "running", text: sdk.T("运行中", "Running") };
    if (error) return { cls: "error", text: sdk.T("启动失败", "Failed to start") };
    const s = run == null ? void 0 : run.status;
    if (!s) return { cls: "idle", text: "-" };
    if (DONE.has(s)) return { cls: "ok", text: sdk.T("完成", "Done") };
    if (/error|fail/.test(s)) return { cls: "error", text: sdk.T("出错", "Error") };
    if (/cancel|abort|interrupt/.test(s)) return { cls: "warn", text: sdk.T("已中止", "Stopped") };
    if (s === "running" || s === "cancelling") return { cls: "running", text: sdk.T("运行中", "Running") };
    return { cls: "idle", text: s };
  }
  function Badge({ run, running, error }) {
    const s = statusOf(run, running, error);
    return /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sched-badge " + s.cls, title: error || (run == null ? void 0 : run.error) || (run == null ? void 0 : run.status) || "", children: s.text });
  }
  function useOpenChat(api, setError) {
    return async (id) => {
      if (!id) return;
      try {
        const next = await api.host.post("/api/sessions", { action: "select", id });
        api.setState(next, true);
        sdk.pages.home();
      } catch (e) {
        setError(sdk.errorText(e));
      }
    };
  }
  function LiveOutput({ api, id, sessionId }) {
    var _a;
    const [data, setData] = react.useState(null);
    const [error, setError] = react.useState("");
    react.useEffect(() => {
      let alive = true, timer = 0;
      const tick = () => {
        const sid = sessionId ? `&session_id=${q(sessionId)}` : "";
        api.get(`output?id=${q(id)}${sid}`).then((d) => {
          if (!alive) return;
          setData(d);
          setError("");
          if (d.running) timer = window.setTimeout(tick, POLL_MS);
        }, (e) => {
          if (alive) setError(sdk.errorText(e));
        });
      };
      tick();
      return () => {
        alive = false;
        clearTimeout(timer);
      };
    }, [api, id, sessionId]);
    if (error) return /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sched-empty", children: error });
    if (!data) return /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sched-empty", children: sdk.T("加载中…", "Loading…") });
    return /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sched-output", children: [
      /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sched-output-head", children: data.running ? /* @__PURE__ */ jsxRuntime.jsxs(jsxRuntime.Fragment, { children: [
        /* @__PURE__ */ jsxRuntime.jsx("i", { className: "gah-sched-dot" }),
        sdk.T("正在输出（每 1.5 秒刷新）", "Streaming (refreshes every 1.5s)")
      ] }) : sdk.T("最近一次回复", "Latest reply") }),
      data.message ? /* @__PURE__ */ jsxRuntime.jsx(sdk.ProcessLog, { message: data.message }) : /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sched-empty", children: sdk.T("还没有输出。", "No output yet.") }),
      ((_a = data.message) == null ? void 0 : _a.text) && /* @__PURE__ */ jsxRuntime.jsx("pre", { className: "gah-sched-text", children: data.message.text })
    ] });
  }
  function ReportView({ api, path }) {
    const [data, setData] = react.useState(null);
    const [error, setError] = react.useState("");
    react.useEffect(() => {
      setData(null);
      setError("");
      api.get(`report?path=${q(path)}`).then(setData, (e) => setError(sdk.errorText(e)));
    }, [api, path]);
    if (error) return /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sched-empty", children: error });
    if (!data) return /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sched-empty", children: sdk.T("加载中…", "Loading…") });
    return /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sched-report", children: [
      /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sched-muted", children: [
        data.path,
        data.truncated ? sdk.T("（已截断）", " (truncated)") : ""
      ] }),
      /* @__PURE__ */ jsxRuntime.jsx("pre", { className: "gah-sched-text", children: data.text })
    ] });
  }
  function History({ api, row, onOpen }) {
    var _a, _b;
    const [items, setItems] = react.useState(null);
    const [error, setError] = react.useState("");
    const [view, setView] = react.useState(null);
    react.useEffect(() => {
      api.get(`history?id=${q(row.id)}`).then((d) => {
        setItems(d.history);
        setError("");
      }, (e) => setError(sdk.errorText(e)));
    }, [api, row.id, (_a = row.state) == null ? void 0 : _a.last_trigger, (_b = row.run) == null ? void 0 : _b.status, row.running]);
    if (error) return /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sched-empty", children: error });
    if (!items) return /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sched-empty", children: sdk.T("加载中…", "Loading…") });
    if (!items.length) return /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sched-empty", children: sdk.T("插件还没有触发过这个任务。", "The plugin has not run this task yet.") });
    return /* @__PURE__ */ jsxRuntime.jsxs(jsxRuntime.Fragment, { children: [
      /* @__PURE__ */ jsxRuntime.jsxs("table", { className: "gah-sched-table", children: [
        /* @__PURE__ */ jsxRuntime.jsx("thead", { children: /* @__PURE__ */ jsxRuntime.jsxs("tr", { children: [
          /* @__PURE__ */ jsxRuntime.jsx("th", { children: sdk.T("触发时间", "Triggered") }),
          /* @__PURE__ */ jsxRuntime.jsx("th", { children: sdk.T("方式", "How") }),
          /* @__PURE__ */ jsxRuntime.jsx("th", { children: sdk.T("状态", "Status") }),
          /* @__PURE__ */ jsxRuntime.jsx("th", { children: sdk.T("结束", "Finished") }),
          /* @__PURE__ */ jsxRuntime.jsx("th", {})
        ] }) }),
        /* @__PURE__ */ jsxRuntime.jsx("tbody", { children: items.map((e, i) => {
          var _a2, _b2;
          const live = i === 0 && row.running;
          const end = ((_a2 = e.run) == null ? void 0 : _a2.finished) || (((_b2 = e.run) == null ? void 0 : _b2.status) && !live && e.run.status !== "running" ? e.run.updated : void 0);
          return /* @__PURE__ */ jsxRuntime.jsxs("tr", { className: (view == null ? void 0 : view.at) === e.at ? "picked" : "", children: [
            /* @__PURE__ */ jsxRuntime.jsx("td", { children: when(e.at) }),
            /* @__PURE__ */ jsxRuntime.jsx("td", { children: e.manual ? sdk.T("手动", "Manual") : sdk.T("定时", "Scheduled") }),
            /* @__PURE__ */ jsxRuntime.jsxs("td", { children: [
              /* @__PURE__ */ jsxRuntime.jsx(Badge, { run: e.run, running: live, error: e.error }),
              e.error && /* @__PURE__ */ jsxRuntime.jsxs("span", { className: "gah-sched-muted", children: [
                " ",
                e.error
              ] })
            ] }),
            /* @__PURE__ */ jsxRuntime.jsx("td", { children: when(end) }),
            /* @__PURE__ */ jsxRuntime.jsxs("td", { className: "gah-sched-actions", children: [
              e.session_id && /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", onClick: () => setView({ kind: "output", at: e.at, entry: e }), children: sdk.T("输出", "Output") }),
              e.report_exists && e.report && /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", onClick: () => setView({ kind: "report", at: e.at, entry: e }), children: sdk.T("报告", "Report") }),
              e.session_id && /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", onClick: () => onOpen(e.session_id), children: sdk.T("打开会话", "Open chat") })
            ] })
          ] }, `${e.at}-${i}`);
        }) })
      ] }),
      view && /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sched-viewer", children: [
        /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sched-viewer-bar", children: [
          /* @__PURE__ */ jsxRuntime.jsx("b", { children: view.kind === "output" ? `${sdk.T("运行输出", "Run output")} · ${when(view.at)}` : base(view.entry.report) }),
          /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", onClick: () => setView(null), children: sdk.T("关闭", "Close") })
        ] }),
        view.kind === "output" ? /* @__PURE__ */ jsxRuntime.jsx(LiveOutput, { api, id: row.id, sessionId: view.entry.session_id }, view.at) : /* @__PURE__ */ jsxRuntime.jsx(ReportView, { api, path: view.entry.report || "" })
      ] })
    ] });
  }
  function RepeatField({ value, onChange }) {
    const every = EVERY.exec(value);
    const known = repeats().some(([v]) => v === value);
    const mode = known ? value : every ? "every" : "custom";
    const pick = (m) => onChange(m === "every" ? every ? value : "every_2h" : m === "custom" ? value : m);
    return /* @__PURE__ */ jsxRuntime.jsxs("label", { children: [
      /* @__PURE__ */ jsxRuntime.jsx("span", { children: sdk.T("重复", "Repeat") }),
      /* @__PURE__ */ jsxRuntime.jsxs("select", { value: mode, onChange: (e) => pick(e.target.value), children: [
        repeats().map(([v, l]) => /* @__PURE__ */ jsxRuntime.jsx("option", { value: v, children: l }, v)),
        /* @__PURE__ */ jsxRuntime.jsx("option", { value: "every", children: sdk.T("每隔…", "Every…") }),
        mode === "custom" && /* @__PURE__ */ jsxRuntime.jsx("option", { value: "custom", children: value || sdk.T("（空）", "(empty)") })
      ] }),
      every && /* @__PURE__ */ jsxRuntime.jsxs("span", { className: "gah-sched-every", children: [
        /* @__PURE__ */ jsxRuntime.jsx(
          "input",
          {
            type: "number",
            min: 1,
            step: 1,
            required: true,
            value: every[1],
            "aria-label": sdk.T("间隔", "Interval"),
            onChange: (e) => onChange("every_" + Math.max(1, Math.floor(Number(e.target.value) || 1)) + every[2])
          }
        ),
        /* @__PURE__ */ jsxRuntime.jsx("select", { value: every[2], "aria-label": sdk.T("单位", "Unit"), onChange: (e) => onChange("every_" + every[1] + e.target.value), children: units().map(([u, l]) => /* @__PURE__ */ jsxRuntime.jsx("option", { value: u, children: l }, u)) })
      ] })
    ] });
  }
  function toDraft(row) {
    const t = (row == null ? void 0 : row.task) || {};
    const weekdays = Array.isArray(t.weekdays) ? [...new Set(t.weekdays.filter((d) => Number.isInteger(d) && d >= 0 && d <= 6))].sort((a, b) => a - b) : [];
    return {
      id: (row == null ? void 0 : row.id) || "",
      schedule: padTime(t.schedule || "08:00"),
      repeat: t.repeat || "daily",
      weekdays,
      enabled: row ? t.enabled === true : false,
      prompt: t.prompt || "",
      max_delay_hours: t.max_delay_hours == null ? "" : String(t.max_delay_hours),
      session: t.session || "",
      autopilot: t.autopilot === true ? "on" : t.autopilot === false ? "off" : "",
      title: t.title || "",
      model: t.model_key || t.model || "",
      effort: t.effort || ""
    };
  }
  function Editor({ api, row, onDone, onCancel }) {
    var _a;
    const [d, setD] = react.useState(() => toDraft(row));
    const [error, setError] = react.useState("");
    const [busy, setBusy] = react.useState(false);
    const [models, setModels] = react.useState(null);
    react.useEffect(() => {
      api.get("models").then(setModels, () => setModels({ items: [], efforts: [] }));
    }, [api]);
    const set = (k, v) => setD((prev) => ({ ...prev, [k]: v }));
    const submit = async (ev) => {
      ev.preventDefault();
      const task = { ...(row == null ? void 0 : row.task) || {}, schedule: d.schedule.trim(), repeat: d.repeat.trim(), enabled: d.enabled, prompt: d.prompt };
      delete task.max_delay_hours;
      delete task.session;
      delete task.autopilot;
      delete task.title;
      delete task.model;
      delete task.model_key;
      delete task.effort;
      delete task.weekdays;
      if (d.repeat === "weekly" && d.weekdays.length) task.weekdays = [...d.weekdays].sort((a, b) => a - b);
      if (d.max_delay_hours.trim()) task.max_delay_hours = Number(d.max_delay_hours);
      if (d.session) task.session = d.session;
      if (d.autopilot) task.autopilot = d.autopilot === "on";
      if (d.title.trim()) task.title = d.title.trim();
      if (d.model) {
        const item = models == null ? void 0 : models.items.find((m) => modelId(m) === d.model);
        if (item) {
          task.model = item.name;
          if (item.key) task.model_key = item.key;
        } else {
          const t = (row == null ? void 0 : row.task) || {};
          if (t.model) task.model = t.model;
          if (t.model_key) task.model_key = t.model_key;
          if (!t.model && !t.model_key) task.model = d.model;
        }
      }
      if (d.effort) task.effort = d.effort;
      setBusy(true);
      setError("");
      try {
        const r = await api.post("save", { id: d.id.trim(), original: row == null ? void 0 : row.id, task });
        onDone(r.id || d.id.trim());
      } catch (e) {
        setError(sdk.errorText(e));
      } finally {
        setBusy(false);
      }
    };
    return /* @__PURE__ */ jsxRuntime.jsxs("form", { className: "gah-sched-form", onSubmit: submit, children: [
      /* @__PURE__ */ jsxRuntime.jsx("h3", { children: row ? sdk.T("编辑任务", "Edit task") : sdk.T("新建任务", "New task") }),
      /* @__PURE__ */ jsxRuntime.jsxs("label", { children: [
        /* @__PURE__ */ jsxRuntime.jsx("span", { children: sdk.T("任务 ID（文件名）", "Task ID (file name)") }),
        /* @__PURE__ */ jsxRuntime.jsx("input", { value: d.id, required: true, maxLength: 80, onChange: (e) => set("id", e.target.value) })
      ] }),
      /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sched-grid", children: [
        /* @__PURE__ */ jsxRuntime.jsxs("label", { children: [
          /* @__PURE__ */ jsxRuntime.jsx("span", { children: sdk.T("时间", "Time") }),
          /* @__PURE__ */ jsxRuntime.jsx("input", { type: "time", value: d.schedule, required: true, onChange: (e) => set("schedule", e.target.value) })
        ] }),
        /* @__PURE__ */ jsxRuntime.jsx(RepeatField, { value: d.repeat, onChange: (v) => set("repeat", v) }),
        d.repeat === "weekly" && /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sched-weekdays-field", children: [
          /* @__PURE__ */ jsxRuntime.jsx("span", { children: sdk.T("星期几（可多选，留空则按 7 天周期）", "Days of week (optional; empty = every 7 days)") }),
          /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sched-weekdays", children: WEEKDAYS().map(([num, label]) => {
            const on = d.weekdays.includes(num);
            return /* @__PURE__ */ jsxRuntime.jsx(
              "button",
              {
                type: "button",
                className: on ? "active" : "",
                "aria-pressed": on,
                onClick: () => set("weekdays", on ? d.weekdays.filter((x) => x !== num) : [...d.weekdays, num].sort((a, b) => a - b)),
                children: label
              },
              num
            );
          }) })
        ] }),
        /* @__PURE__ */ jsxRuntime.jsxs("label", { children: [
          /* @__PURE__ */ jsxRuntime.jsx("span", { children: sdk.T("最大延迟（小时，可空）", "Max delay (hours, optional)") }),
          /* @__PURE__ */ jsxRuntime.jsx("input", { type: "number", min: 0, step: "any", value: d.max_delay_hours, onChange: (e) => set("max_delay_hours", e.target.value) })
        ] }),
        /* @__PURE__ */ jsxRuntime.jsxs("label", { children: [
          /* @__PURE__ */ jsxRuntime.jsx("span", { children: sdk.T("会话", "Chat") }),
          /* @__PURE__ */ jsxRuntime.jsxs("select", { value: d.session, onChange: (e) => set("session", e.target.value), children: [
            /* @__PURE__ */ jsxRuntime.jsx("option", { value: "", children: sdk.T("默认（插件设置）", "Default (plugin setting)") }),
            /* @__PURE__ */ jsxRuntime.jsx("option", { value: "new", children: sdk.T("每次新建", "New each run") }),
            /* @__PURE__ */ jsxRuntime.jsx("option", { value: "reuse", children: sdk.T("复用同一个", "Reuse one chat") })
          ] })
        ] }),
        /* @__PURE__ */ jsxRuntime.jsxs("label", { children: [
          /* @__PURE__ */ jsxRuntime.jsx("span", { children: sdk.T("自主推进", "Autopilot") }),
          /* @__PURE__ */ jsxRuntime.jsxs("select", { value: d.autopilot, onChange: (e) => set("autopilot", e.target.value), children: [
            /* @__PURE__ */ jsxRuntime.jsx("option", { value: "", children: sdk.T("默认（插件设置）", "Default (plugin setting)") }),
            /* @__PURE__ */ jsxRuntime.jsx("option", { value: "on", children: sdk.T("开启", "On") }),
            /* @__PURE__ */ jsxRuntime.jsx("option", { value: "off", children: sdk.T("关闭", "Off") })
          ] })
        ] }),
        /* @__PURE__ */ jsxRuntime.jsxs("label", { children: [
          /* @__PURE__ */ jsxRuntime.jsx("span", { children: sdk.T("模型", "Model") }),
          /* @__PURE__ */ jsxRuntime.jsxs("select", { value: d.model, onChange: (e) => set("model", e.target.value), children: [
            /* @__PURE__ */ jsxRuntime.jsx("option", { value: "", children: defaultModelLabel(models) }),
            models == null ? void 0 : models.items.map((m) => /* @__PURE__ */ jsxRuntime.jsxs("option", { value: modelId(m), children: [
              m.name,
              m.provider ? " · " + m.provider : ""
            ] }, modelId(m))),
            d.model && models && !models.items.some((m) => modelId(m) === d.model) && /* @__PURE__ */ jsxRuntime.jsx("option", { value: d.model, children: (((_a = row == null ? void 0 : row.task) == null ? void 0 : _a.model) || d.model) + sdk.T("（不可用）", " (unavailable)") })
          ] })
        ] }),
        /* @__PURE__ */ jsxRuntime.jsxs("label", { children: [
          /* @__PURE__ */ jsxRuntime.jsx("span", { children: sdk.T("推理强度", "Reasoning effort") }),
          /* @__PURE__ */ jsxRuntime.jsxs("select", { value: d.effort, onChange: (e) => set("effort", e.target.value), children: [
            /* @__PURE__ */ jsxRuntime.jsx("option", { value: "", children: (models == null ? void 0 : models.default_effort) ? sdk.T("默认（插件设置：", "Default (plugin setting: ") + models.default_effort + sdk.T("）", ")") : sdk.T("默认（模型设置）", "Default (model setting)") }),
            ((models == null ? void 0 : models.efforts.length) ? models.efforts : ["low", "medium", "high", "xhigh", "max"]).map((v) => /* @__PURE__ */ jsxRuntime.jsx("option", { value: v, children: v }, v)),
            d.effort && (models == null ? void 0 : models.efforts.length) && !models.efforts.includes(d.effort) ? /* @__PURE__ */ jsxRuntime.jsx("option", { value: d.effort, children: d.effort }) : null
          ] })
        ] })
      ] }),
      /* @__PURE__ */ jsxRuntime.jsxs("label", { children: [
        /* @__PURE__ */ jsxRuntime.jsx("span", { children: sdk.T("会话标题（可空）", "Chat title (optional)") }),
        /* @__PURE__ */ jsxRuntime.jsx("input", { value: d.title, maxLength: 120, onChange: (e) => set("title", e.target.value) })
      ] }),
      /* @__PURE__ */ jsxRuntime.jsxs("label", { children: [
        /* @__PURE__ */ jsxRuntime.jsx("span", { children: sdk.T("提示词", "Prompt") }),
        /* @__PURE__ */ jsxRuntime.jsx("textarea", { value: d.prompt, required: true, rows: 8, onChange: (e) => set("prompt", e.target.value) })
      ] }),
      /* @__PURE__ */ jsxRuntime.jsxs("label", { className: "gah-sched-check", children: [
        /* @__PURE__ */ jsxRuntime.jsx("input", { type: "checkbox", checked: d.enabled, onChange: (e) => set("enabled", e.target.checked) }),
        sdk.T("启用", "Enabled")
      ] }),
      /* @__PURE__ */ jsxRuntime.jsx("p", { className: "gah-sched-muted", children: sdk.T(
        "每天从设定时间开始、在最大延迟（默认 6 小时）内触发；「每隔」也从设定时间起算，间隔未满不重复触发。保存时旧文件会备份到 sche_tasks/.backup。",
        'Runs from the set time within the max delay (6 hours by default); "Every N" also starts at the set time and waits out the interval. Saving backs up the old file to sche_tasks/.backup.'
      ) }),
      error && /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sched-error", children: error }),
      /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sched-actions", children: [
        /* @__PURE__ */ jsxRuntime.jsx("button", { type: "submit", className: "primary", disabled: busy, children: busy ? sdk.T("保存中…", "Saving…") : sdk.T("保存", "Save") }),
        /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", onClick: onCancel, children: sdk.T("取消", "Cancel") })
      ] })
    ] });
  }
  function DefaultsBar({ api, setError }) {
    const [models, setModels] = react.useState(null);
    const [saving, setSaving] = react.useState(false);
    const load = react.useCallback(() => api.get("models").then(setModels, (e) => setError(sdk.errorText(e))), [api, setError]);
    react.useEffect(() => {
      load();
    }, [load]);
    if (!models) return null;
    const model = models.default_model || "";
    const effort = models.default_effort || "";
    const keyed = models.items.filter((m) => m.key);
    const save = async (next) => {
      setSaving(true);
      setError("");
      try {
        await api.post("defaults", next);
        await load();
      } catch (e) {
        setError(sdk.errorText(e));
      } finally {
        setSaving(false);
      }
    };
    return /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sched-defaults", children: [
      /* @__PURE__ */ jsxRuntime.jsxs("label", { children: [
        sdk.T("默认模型", "Default model"),
        /* @__PURE__ */ jsxRuntime.jsxs("select", { value: model, disabled: saving, onChange: (e) => save({ model: e.target.value, effort }), children: [
          /* @__PURE__ */ jsxRuntime.jsx("option", { value: "", children: models.current_name ? sdk.T("跟随当前模型（", "Follow current model (") + models.current_name + sdk.T("）", ")") : sdk.T("跟随当前模型", "Follow current model") }),
          keyed.map((m) => /* @__PURE__ */ jsxRuntime.jsxs("option", { value: m.key, children: [
            m.name,
            m.provider ? " · " + m.provider : ""
          ] }, m.key)),
          model && !keyed.some((m) => m.key === model) ? /* @__PURE__ */ jsxRuntime.jsx("option", { value: model, children: model + sdk.T("（不可用）", " (unavailable)") }) : null
        ] })
      ] }),
      /* @__PURE__ */ jsxRuntime.jsxs("label", { children: [
        sdk.T("默认推理强度", "Default effort"),
        /* @__PURE__ */ jsxRuntime.jsxs("select", { value: effort, disabled: saving, onChange: (e) => save({ model, effort: e.target.value }), children: [
          /* @__PURE__ */ jsxRuntime.jsx("option", { value: "", children: sdk.T("跟随模型设置", "Model setting") }),
          (models.efforts.length ? models.efforts : ["low", "medium", "high", "xhigh", "max"]).map((v) => /* @__PURE__ */ jsxRuntime.jsx("option", { value: v, children: v }, v))
        ] })
      ] }),
      /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sched-muted", children: sdk.T("任务未单独选择模型/强度时使用", "Used by tasks that do not pick a model / effort") })
    ] });
  }
  function Manager({ api }) {
    var _a, _b;
    const [data, setData] = react.useState(null);
    const [error, setError] = react.useState("");
    const [picked, setPicked] = react.useState("");
    const [tab, setTab] = react.useState("output");
    const [editing, setEditing] = react.useState(null);
    const [busy, setBusy] = react.useState("");
    const openChat = useOpenChat(api, setError);
    const load = react.useCallback(() => api.get("").then((d) => {
      setData(d);
      setError("");
    }, (e) => setError(sdk.errorText(e))), [api]);
    const anyRunning = !!(data == null ? void 0 : data.tasks.some((t) => t.running));
    react.useEffect(() => {
      load();
      const timer = window.setInterval(load, anyRunning ? POLL_MS : 1e4);
      return () => clearInterval(timer);
    }, [load, anyRunning]);
    const row = data == null ? void 0 : data.tasks.find((t) => t.id === picked);
    const act = async (label, fn) => {
      setBusy(label);
      setError("");
      try {
        await fn();
        await load();
      } catch (e) {
        setError(sdk.errorText(e));
      } finally {
        setBusy("");
      }
    };
    const runNow = (r) => act("run", async () => {
      await api.post("run", { id: r.id });
      setPicked(r.id);
      setTab("output");
    });
    const toggle = (r) => {
      if (r.task) act("toggle", () => api.post("save", { id: r.id, original: r.id, task: { ...r.task, enabled: !r.enabled } }));
    };
    const remove = async (r) => {
      const ok = await sdk.confirmDialog({
        title: sdk.T("删除任务", "Delete task"),
        danger: true,
        message: sdk.T(`把 ${r.id}.json 移到 sche_tasks/.trash？`, `Move ${r.id}.json to sche_tasks/.trash?`)
      });
      if (ok) act("delete", async () => {
        await api.post("delete", { id: r.id });
        if (picked === r.id) setPicked("");
      });
    };
    if (editing) return /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sched", children: /* @__PURE__ */ jsxRuntime.jsx(
      Editor,
      {
        api,
        row: editing === "new" ? void 0 : editing,
        onCancel: () => setEditing(null),
        onDone: (id) => {
          setEditing(null);
          setPicked(id);
          load();
        }
      }
    ) });
    return /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sched", children: [
      /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sched-bar", children: [
        /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sched-muted", children: data && !data.missing_root && /* @__PURE__ */ jsxRuntime.jsxs(jsxRuntime.Fragment, { children: [
          sdk.T("任务目录：", "Tasks folder: "),
          /* @__PURE__ */ jsxRuntime.jsx("code", { children: data.tasks_dir }),
          !data.enabled && /* @__PURE__ */ jsxRuntime.jsx("b", { className: "gah-sched-warn", children: sdk.T("（插件设置里已关闭调度）", " (scheduling is off in plugin settings)") })
        ] }) }),
        /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sched-actions", children: [
          /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", className: "primary", disabled: !data || !!data.missing_root, onClick: () => setEditing("new"), children: sdk.T("新建任务", "New task") }),
          /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", onClick: load, children: sdk.T("刷新", "Refresh") })
        ] })
      ] }),
      /* @__PURE__ */ jsxRuntime.jsx(DefaultsBar, { api, setError }),
      error && /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sched-error", children: error }),
      !data && !error && /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sched-empty", children: sdk.T("加载中…", "Loading…") }),
      (data == null ? void 0 : data.missing_root) && /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sched-empty", children: sdk.T(
        "尚未设置 GenericAgent 目录，定时任务暂不可用。请在设置中指定 GenericAgent 目录（或在插件设置里填写任务目录），设置后会自动生效。",
        "No GenericAgent folder is set, so scheduled tasks are unavailable. Set the GenericAgent folder in Settings (or the Tasks folder in plugin settings); it takes effect automatically."
      ) }),
      data && !data.missing_root && !data.tasks.length && /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sched-empty", children: sdk.T("还没有任务。", "No tasks yet.") }),
      data && data.tasks.length > 0 && /* @__PURE__ */ jsxRuntime.jsxs("table", { className: "gah-sched-table gah-sched-tasks", children: [
        /* @__PURE__ */ jsxRuntime.jsx("thead", { children: /* @__PURE__ */ jsxRuntime.jsxs("tr", { children: [
          /* @__PURE__ */ jsxRuntime.jsx("th", { children: sdk.T("任务", "Task") }),
          /* @__PURE__ */ jsxRuntime.jsx("th", { children: sdk.T("计划", "Schedule") }),
          /* @__PURE__ */ jsxRuntime.jsx("th", { children: sdk.T("启用", "On") }),
          /* @__PURE__ */ jsxRuntime.jsx("th", { children: sdk.T("上次运行", "Last run") }),
          /* @__PURE__ */ jsxRuntime.jsx("th", { children: sdk.T("状态", "Status") }),
          /* @__PURE__ */ jsxRuntime.jsx("th", { children: sdk.T("说明", "Note") }),
          /* @__PURE__ */ jsxRuntime.jsx("th", {})
        ] }) }),
        /* @__PURE__ */ jsxRuntime.jsx("tbody", { children: data.tasks.map((r) => {
          var _a2, _b2, _c;
          return /* @__PURE__ */ jsxRuntime.jsxs("tr", { className: r.id === picked ? "picked" : "", onClick: () => setPicked(r.id), children: [
            /* @__PURE__ */ jsxRuntime.jsxs("td", { children: [
              /* @__PURE__ */ jsxRuntime.jsx("b", { children: r.id }),
              ((_a2 = r.task) == null ? void 0 : _a2.title) ? /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sched-muted", children: r.task.title }) : null
            ] }),
            /* @__PURE__ */ jsxRuntime.jsx("td", { children: r.task ? /* @__PURE__ */ jsxRuntime.jsxs(jsxRuntime.Fragment, { children: [
              r.schedule || "00:00",
              " · ",
              repeatLabel(r.repeat, r.task.weekdays)
            ] }) : /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sched-warn", children: r.error }) }),
            /* @__PURE__ */ jsxRuntime.jsx("td", { onClick: (e) => e.stopPropagation(), children: /* @__PURE__ */ jsxRuntime.jsx("input", { type: "checkbox", checked: r.enabled, disabled: !r.task || !!busy, onChange: () => toggle(r) }) }),
            /* @__PURE__ */ jsxRuntime.jsxs("td", { children: [
              ((_b2 = r.state) == null ? void 0 : _b2.last_trigger) ? when(r.state.last_trigger) : r.last_run || "-",
              r.runs ? /* @__PURE__ */ jsxRuntime.jsxs("span", { className: "gah-sched-muted", children: [
                " ×",
                r.runs
              ] }) : null
            ] }),
            /* @__PURE__ */ jsxRuntime.jsx("td", { children: /* @__PURE__ */ jsxRuntime.jsx(Badge, { run: r.run, running: r.running, error: (_c = r.state) == null ? void 0 : _c.error }) }),
            /* @__PURE__ */ jsxRuntime.jsx("td", { className: "gah-sched-muted", children: r.task && r.error ? r.error : r.due ? sdk.T("已到期，等待调度", "Due, waiting for tick") : r.reason || "-" }),
            /* @__PURE__ */ jsxRuntime.jsxs("td", { className: "gah-sched-actions", onClick: (e) => e.stopPropagation(), children: [
              /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", disabled: !r.task || r.running || !!busy, onClick: () => runNow(r), children: sdk.T("立即运行", "Run now") }),
              /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", disabled: !r.task, onClick: () => setEditing(r), children: sdk.T("编辑", "Edit") }),
              /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", className: "danger", disabled: r.running || !!busy, onClick: () => remove(r), children: sdk.T("删除", "Delete") })
            ] })
          ] }, r.id);
        }) })
      ] }),
      row && /* @__PURE__ */ jsxRuntime.jsxs("section", { className: "gah-sched-detail", children: [
        /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sched-tabs", role: "tablist", children: [
          /* @__PURE__ */ jsxRuntime.jsx("b", { children: row.id }),
          /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", role: "tab", "aria-selected": tab === "output", className: tab === "output" ? "active" : "", onClick: () => setTab("output"), children: sdk.T("当前输出", "Current output") }),
          /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", role: "tab", "aria-selected": tab === "history", className: tab === "history" ? "active" : "", onClick: () => setTab("history"), children: sdk.T("执行记录", "Run history") }),
          ((_a = row.state) == null ? void 0 : _a.session_id) && /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", onClick: () => {
            var _a2;
            return openChat((_a2 = row.state) == null ? void 0 : _a2.session_id);
          }, children: sdk.T("打开会话", "Open chat") })
        ] }),
        tab === "output" ? ((_b = row.state) == null ? void 0 : _b.session_id) ? /* @__PURE__ */ jsxRuntime.jsx(LiveOutput, { api, id: row.id }, `${row.state.session_id}-${row.state.last_trigger}-${row.running}`) : /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sched-empty", children: sdk.T("插件还没有触发过这个任务。", "The plugin has not run this task yet.") }) : /* @__PURE__ */ jsxRuntime.jsx(History, { api, row, onOpen: openChat })
      ] })
    ] });
  }
  function SchedulerPage({ api }) {
    return /* @__PURE__ */ jsxRuntime.jsx(sdk.PagePanel, { api, label: sdk.T("定时任务", "Scheduled tasks"), icon: "schedule", order: 20, children: /* @__PURE__ */ jsxRuntime.jsx(Manager, { api }) });
  }
  sdk.defineReact("scheduler", SchedulerPage);
})(GAH.jsxRuntime, GAH.React, GAH);
