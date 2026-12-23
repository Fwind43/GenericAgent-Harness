var GAHPlugin_web_sessions = (function(exports, jsxRuntime, react, sdk) {
  "use strict";
  GAH.useHostMeta ?? (GAH.useHostMeta = GAH.useHost);
  GAH.useHostSelector ?? (GAH.useHostSelector = (select) => select(GAH.useHost()));
  const NEW = "新会话";
  const SECTION_COUNTS = [5, 10, 15, 20, 50, 100];
  const SECTION_KEYS = ["projects", "recent"];
  const PROJECT_SORTS = ["custom", "recent", "name", "count"];
  const sortName = (k) => k === "custom" ? sdk.T("自定义", "Custom") : k === "recent" ? sdk.T("最新会话时间", "Latest chat") : k === "name" ? sdk.T("名称", "Name") : sdk.T("会话数量", "Chat count");
  const LAYOUT_KEY = "gah.sessions.layout", DEFAULT_COUNT = { projects: 5, recent: 10 };
  const sectionName = (key) => key === "projects" ? sdk.T("项目", "Projects") : sdk.T("最近", "Recent");
  function normalizeLayout(value) {
    const raw = value && typeof value === "object" && !Array.isArray(value) ? value : {};
    const valid = Array.isArray(raw.order) ? [...new Set(raw.order.filter((k) => SECTION_KEYS.includes(k)))] : [];
    const order = [...valid, ...SECTION_KEYS.filter((k) => !valid.includes(k))];
    const sections = Object.fromEntries(SECTION_KEYS.map((k) => {
      const old = raw.sections && typeof raw.sections === "object" ? raw.sections[k] ?? {} : {};
      return [k, {
        show: typeof old.show === "boolean" ? old.show : true,
        open: typeof old.open === "boolean" ? old.open : true,
        count: SECTION_COUNTS.includes(Number(old.count)) ? Number(old.count) : DEFAULT_COUNT[k]
      }];
    }));
    const projectSort = PROJECT_SORTS.includes(raw.projectSort) ? raw.projectSort : "custom";
    const projectOrder = Array.isArray(raw.projectOrder) ? [...new Set(raw.projectOrder.filter((x) => typeof x === "string"))] : [];
    return { order, sections, projectSort, projectOrder };
  }
  const loadLayout = () => {
    try {
      return normalizeLayout(JSON.parse(sdk.saved(LAYOUT_KEY) ?? "{}"));
    } catch {
      return normalizeLayout();
    }
  };
  const label = (s) => !s.title || s.title === NEW ? sdk.T(NEW, "New chat") : s.title;
  const ago = (ts) => {
    if (!ts) return "";
    const secs = Math.max(0, Date.now() / 1e3 - ts);
    if (secs < 60) return sdk.T("刚刚", "now");
    if (secs < 3600) return Math.floor(secs / 60) + sdk.T("分", "m");
    if (secs < 86400) return Math.floor(secs / 3600) + sdk.T("小时", "h");
    if (secs < 86400 * 7) return Math.floor(secs / 86400) + sdk.T("天", "d");
    const d = new Date(ts * 1e3);
    return `${d.getMonth() + 1}/${d.getDate()}`;
  };
  const stamp = (ts) => ts ? new Date(ts * 1e3).toLocaleString() : "";
  const loadToggles = () => {
    try {
      const value = JSON.parse(sdk.saved("gah.sessions.groups") ?? "{}");
      return value && typeof value === "object" && !Array.isArray(value) ? value : {};
    } catch {
      return {};
    }
  };
  function nest(items) {
    const ids = new Set(items.map((s) => s.id)), kids = /* @__PURE__ */ new Map(), seen = /* @__PURE__ */ new Set();
    for (const s of items) if (s.parent_id && s.parent_id !== s.id && ids.has(s.parent_id)) kids.set(s.parent_id, [...kids.get(s.parent_id) ?? [], s]);
    const out = [];
    const walk = (s, depth, up) => {
      if (seen.has(s.id)) return;
      seen.add(s.id);
      const mine = (kids.get(s.id) ?? []).filter((k) => !seen.has(k.id));
      out.push({ session: s, depth, kids: mine.length, up });
      for (const k of mine) walk(k, Math.min(depth + 1, 3), [...up, s.id]);
    };
    for (const s of items) if (!s.parent_id || !ids.has(s.parent_id)) walk(s, 0, []);
    for (const s of items) walk(s, 0, []);
    return out;
  }
  const pinFirst = (items) => [...items].sort((a, b) => (b.pinned || 0) - (a.pinned || 0));
  function Sessions({ api }) {
    const { state } = sdk.useHostMeta(), { busy, run } = sdk.useOperation(api, !!state.parallel_runs);
    const drafts = sdk.useDraftSessions();
    const [toggled, setToggled] = react.useState(loadToggles), [more, setMore] = react.useState({});
    const [projectMore, setProjectMore] = react.useState(0), projectsRef = react.useRef(null);
    const [query, setQuery] = react.useState(""), [moving, setMoving] = react.useState("");
    const [layout, setLayout] = react.useState(loadLayout), [menu, setMenu] = react.useState("");
    const [reordering, setReordering] = react.useState(false);
    const [drag, setDrag] = react.useState(null);
    const menuRef = react.useRef(null);
    react.useEffect(() => {
      if (!menu) return;
      const close = (event) => {
        var _a;
        if (!((_a = menuRef.current) == null ? void 0 : _a.contains(event.target))) setMenu("");
      };
      const esc = (event) => {
        if (event.key === "Escape") setMenu("");
      };
      document.addEventListener("pointerdown", close, true);
      document.addEventListener("keydown", esc);
      return () => {
        document.removeEventListener("pointerdown", close, true);
        document.removeEventListener("keydown", esc);
      };
    }, [menu]);
    const edited = react.useRef(false);
    const persist = (key, value) => {
      edited.current = true;
      void api.post("", { key, value }).catch(() => void 0);
    };
    react.useEffect(() => {
      void api.get("").then((res) => {
        if (edited.current) return;
        const prefs = (res == null ? void 0 : res.prefs) ?? {};
        if (prefs["sidebar.layout"] !== void 0) {
          const next = normalizeLayout(prefs["sidebar.layout"]);
          setLayout(next);
          sdk.save(LAYOUT_KEY, JSON.stringify(next));
        } else if (sdk.saved(LAYOUT_KEY)) void api.post("", { key: "sidebar.layout", value: loadLayout() }).catch(() => void 0);
        const groups = prefs["sidebar.groups"];
        if (groups && typeof groups === "object" && !Array.isArray(groups)) {
          setToggled(groups);
          sdk.save("gah.sessions.groups", JSON.stringify(groups));
        } else if (sdk.saved("gah.sessions.groups")) void api.post("", { key: "sidebar.groups", value: loadToggles() }).catch(() => void 0);
      }).catch(() => void 0);
    }, []);
    const updateLayout = (edit) => setLayout((old) => {
      const next = normalizeLayout(edit(old));
      if (JSON.stringify(next) !== JSON.stringify(old)) {
        sdk.save(LAYOUT_KEY, JSON.stringify(next));
        persist("sidebar.layout", next);
      }
      return next;
    });
    const setSection = (key, patch) => updateLayout((old) => ({ ...old, sections: { ...old.sections, [key]: { ...old.sections[key], ...patch } } }));
    const moveSection = (key, delta) => updateLayout((old) => {
      const order = [...old.order], from = order.indexOf(key), to = from + delta;
      if (to < 0 || to >= order.length) return old;
      [order[from], order[to]] = [order[to], order[from]];
      return { ...old, order };
    });
    const scope = state.scope, rawProjects = (scope == null ? void 0 : scope.projects) ?? [];
    const defaultOrder = [...rawProjects].sort((a, b) => (b.updated ?? 0) - (a.updated ?? 0) || a.id.localeCompare(b.id)).map((p) => p.id);
    const customRank = /* @__PURE__ */ new Map(), seenIds = new Set(rawProjects.map((p) => p.id));
    [...layout.projectOrder.filter((id) => seenIds.has(id)), ...defaultOrder.filter((id) => !layout.projectOrder.includes(id))].forEach((id, i) => customRank.set(id, i));
    const latest = /* @__PURE__ */ new Map(), counts = /* @__PURE__ */ new Map();
    for (const s of state.sessions ?? []) if (s.project_id) {
      latest.set(s.project_id, Math.max(latest.get(s.project_id) ?? 0, s.updated ?? 0));
      counts.set(s.project_id, (counts.get(s.project_id) ?? 0) + 1);
    }
    const projects = [...rawProjects].sort((a, b) => {
      if (!!a.pinned !== !!b.pinned) return a.pinned ? -1 : 1;
      const by = layout.projectSort === "recent" ? (latest.get(b.id) ?? 0) - (latest.get(a.id) ?? 0) : layout.projectSort === "count" ? (counts.get(b.id) ?? 0) - (counts.get(a.id) ?? 0) : layout.projectSort === "name" ? a.name.localeCompare(b.name, void 0, { numeric: true, sensitivity: "base" }) : 0;
      return by || (customRank.get(a.id) ?? 0) - (customRank.get(b.id) ?? 0);
    });
    const moveProject = (id, delta) => updateLayout((old) => {
      const ids = projects.map((p) => p.id), from = ids.indexOf(id), to = from + delta;
      if (from < 0 || to < 0 || to >= ids.length || !!projects[from].pinned !== !!projects[to].pinned) return old;
      [ids[from], ids[to]] = [ids[to], ids[from]];
      return { ...old, projectOrder: ids };
    });
    const dropProject = (id, target2, after) => updateLayout((old) => {
      var _a, _b;
      if (id === target2 || !!((_a = projects.find((p) => p.id === id)) == null ? void 0 : _a.pinned) !== !!((_b = projects.find((p) => p.id === target2)) == null ? void 0 : _b.pinned)) return old;
      const ids = projects.map((p) => p.id).filter((x) => x !== id), at = ids.indexOf(target2);
      if (at < 0) return old;
      ids.splice(at + (after ? 1 : 0), 0, id);
      return { ...old, projectOrder: ids };
    });
    const dragSlot = (x, y) => {
      var _a, _b, _c;
      const el = (_a = document.elementFromPoint(x, y)) == null ? void 0 : _a.closest(".gah-group.project"), key = el == null ? void 0 : el.dataset.key;
      if (!el || !(key == null ? void 0 : key.startsWith("p:"))) return null;
      if (drag && !!((_b = projects.find((p) => p.id === drag.id)) == null ? void 0 : _b.pinned) !== !!((_c = projects.find((p) => p.id === key.slice(2))) == null ? void 0 : _c.pinned)) return null;
      const box = el.getBoundingClientRect();
      return { target: key.slice(2), after: y > box.top + box.height / 2 };
    };
    const current = (scope == null ? void 0 : scope.project_id) ? `p:${scope.project_id}` : "recent", previous = react.useRef(current);
    const quiet = react.useRef("");
    react.useEffect(() => {
      if (previous.current === current) return;
      previous.current = current;
      const keep = quiet.current === current;
      quiet.current = "";
      if (!keep) setToggled((old) => {
        const next = { ...old };
        delete next[current];
        return next;
      });
    }, [current]);
    const selection = react.useRef(null);
    const [target, setTarget] = react.useState(""), wanted = react.useRef("");
    const wantedTarget = react.useRef(null);
    const endSwitch = react.useRef(void 0);
    react.useEffect(() => () => {
      var _a, _b;
      (_a = selection.current) == null ? void 0 : _a.abort();
      wanted.current = "";
      wantedTarget.current = null;
      (_b = endSwitch.current) == null ? void 0 : _b.call(endSwitch);
      endSwitch.current = void 0;
    }, []);
    const openChat = async (session, recent) => {
      var _a, _b, _c;
      if (api.signal.aborted) return;
      const key = recent && session.project_id ? `p:${session.project_id}` : "";
      quiet.current = key && key !== current ? key : "";
      if (quiet.current) setToggled((old) => old[key] === void 0 ? { ...old, [key]: false } : old);
      if (wanted.current === session.id) return;
      const inFlight = !!wanted.current;
      wanted.current = session.id;
      wantedTarget.current = { session, recent };
      setTarget(session.id);
      const finish = api.beginSessionSwitch(session);
      (_a = endSwitch.current) == null ? void 0 : _a.call(endSwitch);
      endSwitch.current = finish;
      sdk.pages.home();
      if (inFlight) {
        if (state.parallel_runs) (_b = selection.current) == null ? void 0 : _b.abort();
        return;
      }
      try {
        for (let id = ""; wanted.current && !api.signal.aborted && id !== wanted.current; ) {
          id = wanted.current;
          const picked = wantedTarget.current;
          let selectError = "";
          const ok = await run(async () => {
            const controller = selection.current = new AbortController();
            const next = await api.host.post("/api/sessions", { action: "select", id }, controller.signal);
            if (controller.signal.aborted || api.signal.aborted || id !== wanted.current) return;
            api.setState(next, true);
            sdk.pages.home();
          }, (message) => {
            selectError = message;
          });
          if (!ok && id === wanted.current) {
            if (!api.signal.aborted && picked) {
              const title = label(picked.session);
              const reason = selectError || sdk.T("当前有其他操作正在进行，请重试", "Another operation is in progress; please retry");
              api.notice(
                sdk.T(`切换会话“${title}”失败：${reason}`, `Failed to open "${title}": ${reason}`),
                { label: sdk.T("重试切换", "Retry"), onClick: () => void openChat(picked.session, picked.recent) }
              );
            }
            break;
          }
        }
      } finally {
        selection.current = null;
        wanted.current = "";
        wantedTarget.current = null;
        if (!api.signal.aborted) setTarget("");
        (_c = endSwitch.current) == null ? void 0 : _c.call(endSwitch);
        endSwitch.current = void 0;
      }
    };
    const change = (path, body, reset) => run(async () => {
      const next = await api.host.post(path, body);
      api.setState(next, reset);
      if (reset) sdk.pages.home();
    });
    const act = (action, extra = {}) => change("/api/sessions", { action, id: state.session_id, ...extra }, ["new", "select", "delete", "clear"].includes(action));
    const scoped = (body, reset = true) => {
      quiet.current = "";
      return change("/api/p/web-workspaces/", body, reset);
    };
    const dialog = (action, id) => window.dispatchEvent(new CustomEvent("gah:workspace-dialog", { detail: { action, id } }));
    const toggle = (key, open) => setToggled((old) => {
      const next = { ...old, [key]: !open };
      sdk.save("gah.sessions.groups", JSON.stringify(next));
      persist("sidebar.groups", next);
      return next;
    });
    const activity = /* @__PURE__ */ new Map();
    for (const item of state.runs ?? []) if (item.status === "running" || item.status === "cancelling") activity.set(item.session_id, item.status);
    if (state.running && state.session_id && !activity.has(state.session_id)) activity.set(state.session_id, "running");
    const projectStatus = /* @__PURE__ */ new Map();
    for (const s of state.sessions ?? []) {
      const st = s.project_id ? activity.get(s.id) : void 0;
      if (s.project_id && st && projectStatus.get(s.project_id) !== "running") projectStatus.set(s.project_id, st);
    }
    const q = query.trim().toLowerCase();
    const conductorState = state.conductor;
    const conductorOn = new Set((conductorState == null ? void 0 : conductorState.enabled) ?? []);
    const known = new Set(projects.map((p) => p.id)), byProject = /* @__PURE__ */ new Map(), recentAll = [];
    const projectName = new Map(projects.map((p) => [p.id, p.name]));
    const projectHit = new Set(q ? projects.filter((p) => p.name.toLowerCase().includes(q) || (p.workspace ?? "").toLowerCase().includes(q)).map((p) => p.id) : []);
    for (const s of state.sessions ?? []) {
      const hit = !q || label(s).toLowerCase().includes(q) || (s.workspace ?? "").toLowerCase().includes(q);
      if (hit) recentAll.push(s);
      if ((hit || projectHit.has(s.project_id ?? "")) && s.project_id && known.has(s.project_id)) byProject.set(s.project_id, [...byProject.get(s.project_id) ?? [], s]);
    }
    const byId = new Map((state.sessions ?? []).map((s) => [s.id, s])), lineage = /* @__PURE__ */ new Set();
    for (let s = byId.get(state.session_id ?? ""); (s == null ? void 0 : s.parent_id) && !lineage.has(s.parent_id); s = byId.get(s.parent_id)) lineage.add(s.parent_id);
    const kidsOpen = (id) => !!q || (toggled[`c:${id}`] ?? lineage.has(id));
    const subActivity = /* @__PURE__ */ new Map();
    for (const [id, st] of activity) {
      const seen = /* @__PURE__ */ new Set([id]);
      for (let s = byId.get(id); (s == null ? void 0 : s.parent_id) && !seen.has(s.parent_id); s = byId.get(s.parent_id)) {
        seen.add(s.parent_id);
        const cur = subActivity.get(s.parent_id) ?? { n: 0, status: st };
        cur.n += 1;
        if (st === "running") cur.status = "running";
        subActivity.set(s.parent_id, cur);
      }
    }
    const exportChat = async (id) => {
      try {
        const data = await api.host.get("/api/session-export?session_id=" + encodeURIComponent(id));
        const ts = (/* @__PURE__ */ new Date()).toISOString().replace(/[:.]/g, "-").slice(0, 19);
        const url = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], { type: "application/json" }));
        const a = document.createElement("a");
        a.href = url;
        a.download = `gah-session-${id.slice(0, 12)}-${ts}.json`;
        document.body.appendChild(a);
        a.click();
        a.remove();
        setTimeout(() => URL.revokeObjectURL(url), 1e4);
      } catch (e) {
        api.notice(sdk.T("导出失败：", "Export failed: ") + ((e == null ? void 0 : e.message) || String(e)));
      }
    };
    const pick = (fn) => () => {
      setMenu("");
      fn();
    };
    const row = (session, depth, home, recent = false, kids = 0) => {
      var _a;
      const kidsShown = kids > 0 && kidsOpen(session.id);
      const menuKey = `s:${session.id}:${recent ? "r" : "p"}:${home ?? ""}`, menuOpen = menu === menuKey;
      const project = session.project_id ? projectName.get(session.project_id) : void 0;
      const status = activity.get(session.id), sub = status ? void 0 : subActivity.get(session.id), tag = recent ? project ?? "" : "";
      const subLabel = sub && (sub.status === "cancelling" ? sdk.T(`子任务正在停止 (${sub.n})`, `Sub-chats stopping (${sub.n})`) : sdk.T(`子任务运行中 (${sub.n})`, `Sub-chats running (${sub.n})`));
      const unread = !status && !!session.unread && !session.parent_id && session.id !== state.session_id;
      const draft = session.id !== state.session_id && drafts.has(session.id);
      return /* @__PURE__ */ jsxRuntime.jsxs("div", { className: `gah-sess-row${session.id === (target || state.session_id) ? " current" : ""}${status ? " running" : ""}${sub ? " sub-running" : ""}${unread ? " unread" : ""}${depth ? " child" : ""}${kids ? " parent" : ""}${menuOpen ? " menu-open" : ""}`, style: depth ? { "--gah-depth": depth } : void 0, role: "listitem", children: [
        /* @__PURE__ */ jsxRuntime.jsxs("button", { type: "button", className: "gah-sess-open", disabled: busy && !target, "aria-busy": session.id === target || void 0, "data-gah-close": "", onClick: () => void openChat(session, recent), title: [label(session), project && `${sdk.T("项目", "Project")}: ${project}`, session.workspace && `${sdk.T("工作区", "Workspace")}: ${session.workspace}`, stamp(session.updated)].filter(Boolean).join("\n"), children: [
          session.pinned ? /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sess-pin", "aria-label": sdk.T("已置顶", "Pinned"), children: /* @__PURE__ */ jsxRuntime.jsx(sdk.Icon, { name: "pin" }) }) : null,
          conductorOn.has(session.id) ? /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sess-conductor", title: sdk.T("指挥家会话", "Conductor chat"), "aria-label": sdk.T("指挥家会话", "Conductor chat"), children: /* @__PURE__ */ jsxRuntime.jsxs("svg", { viewBox: "0 0 16 16", width: "12", height: "12", "aria-hidden": "true", children: [
            /* @__PURE__ */ jsxRuntime.jsx("path", { d: "M3 3.5h4M3 8h10M3 12.5h6", stroke: "currentColor", strokeWidth: "1.6", strokeLinecap: "round", fill: "none" }),
            /* @__PURE__ */ jsxRuntime.jsx("circle", { cx: "11", cy: "3.5", r: "1.6", fill: "currentColor" }),
            /* @__PURE__ */ jsxRuntime.jsx("circle", { cx: "12", cy: "12.5", r: "1.6", fill: "currentColor" })
          ] }) }) : null,
          /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sess-title", children: depth ? label(session).replace(/^\u25b8\s*/, "") : label(session) }),
          /* @__PURE__ */ jsxRuntime.jsxs("span", { className: "gah-sess-meta", children: [
            tag && /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sess-tag", children: tag }),
            draft && /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sess-draft", title: sdk.T("有未发送的草稿", "Unsent draft"), children: sdk.T("草稿", "Draft") }),
            unread && /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sess-unread", role: "status", title: sdk.T("未读", "Unread"), "aria-label": sdk.T("未读", "Unread") }),
            !status && !sub && session.updated ? /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sess-age", children: ago(session.updated) }) : null,
            status && /* @__PURE__ */ jsxRuntime.jsx("span", { className: `gah-sess-status ${status}`, role: "status", title: status === "cancelling" ? sdk.T("正在停止", "Stopping") : sdk.T("运行中", "Running"), "aria-label": status === "cancelling" ? sdk.T("正在停止", "Stopping") : sdk.T("运行中", "Running") }),
            sub && /* @__PURE__ */ jsxRuntime.jsx("span", { className: `gah-sess-status sub ${sub.status}`, role: "status", title: subLabel, "aria-label": subLabel })
          ] })
        ] }),
        kids > 0 && /* @__PURE__ */ jsxRuntime.jsxs(
          "button",
          {
            type: "button",
            className: `gah-sess-kids${kidsShown ? " open" : ""}${sub ? ` busy ${sub.status}` : ""}`,
            "aria-expanded": kidsShown,
            disabled: !!q,
            title: kidsShown ? sdk.T("收起子会话", "Collapse sub-chats") : sdk.T("展开子会话", "Expand sub-chats"),
            "aria-label": kidsShown ? sdk.T("收起子会话", "Collapse sub-chats") : sdk.T("展开子会话", "Expand sub-chats"),
            onClick: () => toggle(`c:${session.id}`, kidsShown),
            children: [
              /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sess-kids-n", children: kids }),
              /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sess-caret", "aria-hidden": "true" })
            ]
          }
        ),
        /* @__PURE__ */ jsxRuntime.jsxs("span", { className: "gah-sess-acts", ref: menuOpen ? menuRef : void 0, children: [
          /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", className: `gah-sess-act gah-sess-more-btn${menuOpen ? " on" : ""}`, "aria-haspopup": "menu", "aria-expanded": menuOpen, "aria-label": sdk.T("更多操作", "More actions"), title: sdk.T("更多操作", "More actions"), onClick: () => setMenu((m) => m === menuKey ? "" : menuKey), children: /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sess-dots", "aria-hidden": "true", children: "⋯" }) }),
          menuOpen && /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sess-menu gah-sess-row-menu", role: "menu", "aria-label": sdk.T("更多操作", "More actions"), children: [
            /* @__PURE__ */ jsxRuntime.jsxs("button", { type: "button", role: "menuitem", className: "gah-sess-menu-item", disabled: busy, onClick: pick(() => void act(session.pinned ? "unpin" : "pin", { id: session.id })), children: [
              /* @__PURE__ */ jsxRuntime.jsx(sdk.Icon, { name: "pin" }),
              session.pinned ? sdk.T("取消置顶", "Unpin") : sdk.T("置顶", "Pin")
            ] }),
            /* @__PURE__ */ jsxRuntime.jsxs("button", { type: "button", role: "menuitem", className: "gah-sess-menu-item", disabled: busy, onClick: pick(async () => {
              const title = await sdk.promptDialog({ title: sdk.T("重命名会话", "Rename chat"), placeholder: sdk.T("会话名称", "Chat name"), value: session.title, confirm: sdk.T("保存", "Save") });
              if (title == null ? void 0 : title.trim()) void act("rename", { id: session.id, title: title.trim() });
            }), children: [
              /* @__PURE__ */ jsxRuntime.jsx(sdk.Icon, { name: "pencil" }),
              sdk.T("重命名", "Rename")
            ] }),
            ((_a = state.web_plugins) == null ? void 0 : _a.some((plugin) => plugin.name === "session-title")) ? /* @__PURE__ */ jsxRuntime.jsxs("button", { type: "button", role: "menuitem", className: "gah-sess-menu-item", disabled: busy || !!status, onClick: pick(() => run(async () => {
              await api.host.post("/api/p/session-title/generate", { session_id: session.id });
            })), children: [
              /* @__PURE__ */ jsxRuntime.jsx(sdk.Icon, { name: "pencil" }),
              sdk.T("AI 生成标题", "AI title")
            ] }) : null,
            /* @__PURE__ */ jsxRuntime.jsxs("button", { type: "button", role: "menuitem", className: "gah-sess-menu-item", disabled: busy || !!status, onClick: pick(() => setMoving(session.id)), children: [
              /* @__PURE__ */ jsxRuntime.jsx(sdk.Icon, { name: "folder" }),
              sdk.T("移动到项目", "Move to project")
            ] }),
            /* @__PURE__ */ jsxRuntime.jsxs("button", { type: "button", role: "menuitem", className: "gah-sess-menu-item", onClick: pick(() => void exportChat(session.id)), children: [
              /* @__PURE__ */ jsxRuntime.jsx(sdk.Icon, { name: "download" }),
              sdk.T("导出调试日志", "Export debug log")
            ] }),
            /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sess-menu-sep" }),
            /* @__PURE__ */ jsxRuntime.jsxs("button", { type: "button", role: "menuitem", className: "gah-sess-menu-item danger", disabled: busy, onClick: pick(async () => {
              if (await sdk.confirmDialog({ title: sdk.T("删除会话", "Remove chat"), danger: true, confirm: sdk.T("删除", "Remove"), message: sdk.T("从列表删除此会话？历史记录保留在本地数据库。", "Remove this chat from the list? History stays in the local database.") })) void act("delete", { id: session.id });
            }), children: [
              /* @__PURE__ */ jsxRuntime.jsx(sdk.Icon, { name: "trash" }),
              sdk.T("删除", "Remove")
            ] })
          ] })
        ] }),
        moving === session.id && /* @__PURE__ */ jsxRuntime.jsxs(
          "select",
          {
            className: "gah-sess-move",
            autoFocus: true,
            "aria-label": sdk.T("移动到项目", "Move to project"),
            value: session.project_id && known.has(session.project_id) ? session.project_id : "",
            onKeyDown: (event) => {
              if (event.key === "Escape") setMoving("");
            },
            onBlur: () => setMoving(""),
            onChange: (event) => {
              const target2 = event.target.value;
              setMoving("");
              void scoped({ action: "move", session_id: session.id, project_id: target2 }, false);
            },
            children: [
              /* @__PURE__ */ jsxRuntime.jsx("option", { value: "", children: sdk.T("无项目", "No project") }),
              projects.map((p) => /* @__PURE__ */ jsxRuntime.jsx("option", { value: p.id, children: p.name }, p.id))
            ]
          }
        )
      ] }, session.id);
    };
    const list = (key, items, home, limit, recent = false) => {
      const rows = nest(pinFirst(items)).filter((r) => r.up.every(kidsOpen)), extra = more[key] ?? 0, step = Math.max(limit, 10);
      const shown = q ? rows : rows.filter((r, i) => i < limit + extra || r.session.id === state.session_id || !!r.session.pinned);
      const hidden = rows.length - shown.length;
      const collapse = (event) => {
        const group = event.currentTarget.closest(".gah-group");
        setMore((old) => ({ ...old, [key]: 0 }));
        requestAnimationFrame(() => group == null ? void 0 : group.scrollIntoView({ block: "nearest" }));
      };
      return /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sess-items", role: "list", children: [
        rows.length ? shown.map((r) => row(r.session, r.depth, home, recent, r.kids)) : /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sess-empty", children: q ? sdk.T("无匹配会话", "No matching chats") : sdk.T("暂无会话", "No chats yet") }),
        !q && (hidden > 0 || extra > 0) && /* @__PURE__ */ jsxRuntime.jsxs("div", { className: `gah-sess-more-bar${recent ? "" : " inline"}`, children: [
          hidden > 0 && /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", className: "gah-sess-more", onClick: () => setMore((old) => ({ ...old, [key]: extra + step })), children: sdk.T(`显示更多会话（还有 ${hidden} 个）`, `Show more chats (${hidden} more)`) }),
          extra > 0 && /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", className: "gah-sess-more", onClick: collapse, children: sdk.T("收起会话", "Show fewer chats") })
        ] })
      ] });
    };
    const sorting = reordering && layout.projectSort === "custom" && !q;
    const projectCap = layout.sections.projects.count, allProjects = !!q || sorting, projectStep = Math.max(projectCap, 10);
    const matchedProjects = projects.filter((p) => !q || projectHit.has(p.id) || (byProject.get(p.id) ?? []).length);
    const pinnedCount = matchedProjects.filter((p) => p.pinned).length;
    const cappedProjects = allProjects ? matchedProjects : matchedProjects.filter((p, i) => p.pinned || i - pinnedCount < projectCap + projectMore || `p:${p.id}` === current);
    const hiddenProjects = matchedProjects.length - cappedProjects.length;
    const collapseProjects = () => {
      setProjectMore(0);
      requestAnimationFrame(() => {
        var _a;
        return (_a = projectsRef.current) == null ? void 0 : _a.scrollIntoView({ block: "nearest" });
      });
    };
    const projectGroups = cappedProjects.map((p) => {
      var _a, _b, _c, _d;
      const key = `p:${p.id}`, items = byProject.get(p.id) ?? [];
      const peers = projects.filter((item) => !!item.pinned === !!p.pinned);
      const isCurrent = key === current, open = q ? true : toggled[key] ?? isCurrent;
      const projectMenu = `g:${p.id}`, projectMenuOpen = menu === projectMenu;
      const openDir = () => window.dispatchEvent(new CustomEvent("gah:sidebar-open-project", { detail: { project_id: p.id } }));
      const togglePin = () => void scoped({ action: p.pinned ? "unpin" : "pin", id: p.id }, false);
      const editProject = () => dialog("update", p.id);
      const removeProject = async () => {
        if (await sdk.confirmDialog({ title: sdk.T("删除项目", "Delete project"), danger: true, confirm: sdk.T("删除", "Delete"), message: sdk.T("删除项目“", 'Delete project "') + p.name + sdk.T("”？其中的会话会移到“最近”，项目记忆文件保留在磁盘上。", '"? Its chats move to Recent; the project memory files stay on disk.') })) void scoped({ action: "delete", id: p.id }, isCurrent);
      };
      const dropCls = drag && drag.id !== p.id && drag.target === p.id ? drag.after ? " drop-after" : " drop-before" : "";
      return /* @__PURE__ */ jsxRuntime.jsxs("section", { className: `gah-group project${p.pinned ? " pinned" : ""}${isCurrent ? " current" : ""}${(drag == null ? void 0 : drag.id) === p.id ? " dragging" : ""}${dropCls}`, "data-key": key, children: [
        /* @__PURE__ */ jsxRuntime.jsxs("div", { className: `gah-group-head${sorting ? " sortable" : ""}`, ...sorting ? {
          onPointerDown: (e) => {
            if (e.button !== 0 || e.target.closest(".gah-group-move")) return;
            e.preventDefault();
            e.currentTarget.setPointerCapture(e.pointerId);
            setDrag({ id: p.id, target: p.id, after: false });
          },
          onPointerMove: (e) => {
            if (!drag) return;
            const slot = dragSlot(e.clientX, e.clientY);
            if (slot && (slot.target !== drag.target || slot.after !== drag.after)) setDrag({ ...drag, ...slot });
          },
          onPointerUp: () => {
            if (drag) dropProject(drag.id, drag.target, drag.after);
            setDrag(null);
          },
          onPointerCancel: () => setDrag(null)
        } : {}, children: [
          /* @__PURE__ */ jsxRuntime.jsxs("button", { type: "button", className: "gah-group-toggle", title: sorting ? sdk.T("拖动以排序", "Drag to reorder") : p.workspace, "aria-expanded": open, onClick: () => {
            if (!sorting) toggle(key, open);
          }, children: [
            sorting && /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-group-grip", "aria-hidden": "true", children: "⠇" }),
            /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-ico gah-ico-closed", "data-i": "folder", "aria-hidden": "true" }),
            /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-ico gah-ico-open", "data-i": "folder-open", "aria-hidden": "true" }),
            /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-group-name", children: p.name }),
            projectStatus.has(p.id) && /* @__PURE__ */ jsxRuntime.jsx("span", { className: `gah-sess-status ${projectStatus.get(p.id)}`, role: "status", title: projectStatus.get(p.id) === "cancelling" ? sdk.T("有会话正在停止", "A chat is stopping") : sdk.T("有会话运行中", "A chat is running"), "aria-label": projectStatus.get(p.id) === "cancelling" ? sdk.T("有会话正在停止", "A chat is stopping") : sdk.T("有会话运行中", "A chat is running") }),
            !!p.pinned && /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-group-pinned", role: "img", "aria-label": sdk.T("已置顶", "Pinned"), children: /* @__PURE__ */ jsxRuntime.jsx(sdk.Icon, { name: "pin" }) }),
            /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-group-count", children: (byProject.get(p.id) ?? []).length })
          ] }),
          sorting ? /* @__PURE__ */ jsxRuntime.jsxs(jsxRuntime.Fragment, { children: [
            /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", className: "gah-group-add gah-group-move", disabled: ((_a = peers[0]) == null ? void 0 : _a.id) === p.id, "aria-label": `${sdk.T("上移", "Move up")}: ${p.name}`, title: sdk.T("上移", "Move up"), onClick: () => moveProject(p.id, -1), children: "▲" }),
            /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", className: "gah-group-add gah-group-move", disabled: ((_b = peers[peers.length - 1]) == null ? void 0 : _b.id) === p.id, "aria-label": `${sdk.T("下移", "Move down")}: ${p.name}`, title: sdk.T("下移", "Move down"), onClick: () => moveProject(p.id, 1), children: "▼" })
          ] }) : /* @__PURE__ */ jsxRuntime.jsxs(jsxRuntime.Fragment, { children: [
            ((_c = state.web_plugins) == null ? void 0 : _c.some((plugin) => plugin.name === "web-sidebar")) ? /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", className: "gah-group-add gah-group-wide", title: sdk.T("打开项目目录", "Open project directory"), "aria-label": `${sdk.T("打开项目目录", "Open project directory")}: ${p.name}`, onClick: openDir, children: /* @__PURE__ */ jsxRuntime.jsx(sdk.Icon, { name: "folder-open" }) }) : null,
            /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", className: `gah-group-add gah-group-wide gah-project-pin${p.pinned ? " on" : ""}`, disabled: busy, "aria-pressed": !!p.pinned, "aria-label": `${p.pinned ? sdk.T("取消项目置顶", "Unpin project") : sdk.T("置顶项目", "Pin project")}: ${p.name}`, title: p.pinned ? sdk.T("取消置顶", "Unpin") : sdk.T("置顶", "Pin"), onClick: togglePin, children: /* @__PURE__ */ jsxRuntime.jsx(sdk.Icon, { name: "pin" }) }),
            /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", className: "gah-group-add", disabled: busy, "data-gah-close": "", "aria-label": `${sdk.T("新建对话", "New chat")}: ${p.name}`, onClick: () => void (isCurrent ? act("new", { project_id: p.id }) : scoped({ action: "enter", id: p.id })), children: /* @__PURE__ */ jsxRuntime.jsx(sdk.Icon, { name: "plus" }) }),
            /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", className: "gah-group-add gah-group-wide", disabled: busy, "aria-label": `${sdk.T("项目设置", "Project settings")}: ${p.name}`, onClick: editProject, children: /* @__PURE__ */ jsxRuntime.jsx(sdk.Icon, { name: "pencil" }) }),
            /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", className: "gah-group-add gah-group-wide", disabled: busy, "aria-label": `${sdk.T("删除项目", "Delete project")}: ${p.name}`, onClick: removeProject, children: /* @__PURE__ */ jsxRuntime.jsx(sdk.Icon, { name: "trash" }) }),
            /* @__PURE__ */ jsxRuntime.jsxs("span", { className: "gah-group-menu", ref: projectMenuOpen ? menuRef : void 0, children: [
              /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", className: `gah-group-add gah-sess-more-btn${projectMenuOpen ? " on" : ""}`, "aria-haspopup": "menu", "aria-expanded": projectMenuOpen, "aria-label": `${sdk.T("更多操作", "More actions")}: ${p.name}`, onClick: () => setMenu((m) => m === projectMenu ? "" : projectMenu), children: /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sess-dots", "aria-hidden": "true", children: "⋯" }) }),
              projectMenuOpen && /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sess-menu gah-sess-row-menu", role: "menu", "aria-label": sdk.T("更多操作", "More actions"), children: [
                ((_d = state.web_plugins) == null ? void 0 : _d.some((plugin) => plugin.name === "web-sidebar")) && /* @__PURE__ */ jsxRuntime.jsxs("button", { type: "button", role: "menuitem", className: "gah-sess-menu-item", "data-gah-close": "", onClick: pick(openDir), children: [
                  /* @__PURE__ */ jsxRuntime.jsx(sdk.Icon, { name: "folder-open" }),
                  sdk.T("打开项目目录", "Open project directory")
                ] }),
                /* @__PURE__ */ jsxRuntime.jsxs("button", { type: "button", role: "menuitem", className: "gah-sess-menu-item", disabled: busy, onClick: pick(togglePin), children: [
                  /* @__PURE__ */ jsxRuntime.jsx(sdk.Icon, { name: "pin" }),
                  p.pinned ? sdk.T("取消置顶", "Unpin") : sdk.T("置顶", "Pin")
                ] }),
                /* @__PURE__ */ jsxRuntime.jsxs("button", { type: "button", role: "menuitem", className: "gah-sess-menu-item", disabled: busy, onClick: pick(editProject), children: [
                  /* @__PURE__ */ jsxRuntime.jsx(sdk.Icon, { name: "pencil" }),
                  sdk.T("项目设置", "Project settings")
                ] }),
                /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sess-menu-sep" }),
                /* @__PURE__ */ jsxRuntime.jsxs("button", { type: "button", role: "menuitem", className: "gah-sess-menu-item danger", disabled: busy, onClick: pick(() => void removeProject()), children: [
                  /* @__PURE__ */ jsxRuntime.jsx(sdk.Icon, { name: "trash" }),
                  sdk.T("删除项目", "Delete project")
                ] })
              ] })
            ] })
          ] })
        ] }),
        open && list(key, items, p.workspace || (scope == null ? void 0 : scope.default_workspace), projectCap)
      ] }, key);
    });
    const sectionMenu = (key, open) => {
      const pref = layout.sections[key], name = sectionName(key), index = layout.order.indexOf(key);
      const pick2 = (fn) => () => {
        fn();
        setMenu("");
      };
      const hidden = layout.order.filter((k) => k !== key && !layout.sections[k].show);
      return /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sess-menu", role: "menu", "aria-label": `${name}: ${sdk.T("编辑分区", "Edit section")}`, children: [
        /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sess-menu-title", children: sdk.T("显示个数", "Display count") }),
        /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sess-menu-counts", children: SECTION_COUNTS.map((n) => /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", role: "menuitemradio", "aria-checked": pref.count === n, className: `gah-sess-menu-count${pref.count === n ? " on" : ""}`, onClick: pick2(() => setSection(key, { count: n })), children: n }, n)) }),
        key === "projects" && /* @__PURE__ */ jsxRuntime.jsxs(jsxRuntime.Fragment, { children: [
          /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sess-menu-sep" }),
          /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sess-menu-title", children: sdk.T("项目排序", "Sort projects") }),
          PROJECT_SORTS.map((k) => /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", role: "menuitemradio", "aria-checked": layout.projectSort === k, className: `gah-sess-menu-item${layout.projectSort === k ? " on" : ""}`, onClick: pick2(() => {
            if (k !== "custom") setReordering(false);
            updateLayout((old) => ({ ...old, projectSort: k, projectOrder: k === "custom" && !old.projectOrder.length ? projects.map((p) => p.id) : old.projectOrder }));
          }), children: (layout.projectSort === k ? "✓ " : "　") + sortName(k) }, k)),
          /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", role: "menuitem", className: "gah-sess-menu-item", disabled: !!q || projects.length < 2, onClick: pick2(() => {
            if (sorting) {
              setReordering(false);
              return;
            }
            updateLayout((old) => ({ ...old, projectSort: "custom", projectOrder: projects.map((p) => p.id) }));
            setReordering(true);
            if (!open) setSection("projects", { open: true });
          }), children: sorting ? sdk.T("完成排序", "Done reordering") : sdk.T("调整项目顺序…", "Reorder projects…") })
        ] }),
        /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sess-menu-sep" }),
        /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", role: "menuitem", className: "gah-sess-menu-item", disabled: !!q, onClick: pick2(() => setSection(key, { open: !open })), children: open ? sdk.T("收起分区", "Collapse section") : sdk.T("展开分区", "Expand section") }),
        /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", role: "menuitem", className: "gah-sess-menu-item", disabled: index <= 0, onClick: pick2(() => moveSection(key, -1)), children: sdk.T("上移", "Move up") }),
        /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", role: "menuitem", className: "gah-sess-menu-item", disabled: index >= layout.order.length - 1, onClick: pick2(() => moveSection(key, 1)), children: sdk.T("下移", "Move down") }),
        /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", role: "menuitem", className: "gah-sess-menu-item", onClick: pick2(() => setSection(key, { show: false })), children: sdk.T("隐藏此分区", "Hide this section") }),
        hidden.map((k) => /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", role: "menuitem", className: "gah-sess-menu-item", onClick: pick2(() => setSection(k, { show: true })), children: sdk.T("显示“", 'Show "') + sectionName(k) + sdk.T("”", '"') }, k)),
        /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sess-menu-sep" }),
        /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", role: "menuitem", className: "gah-sess-menu-item", disabled: busy || !(state.sessions ?? []).some((s) => s.unread), onClick: pick2(() => void act("read_all")), children: sdk.T("全部标为已读", "Mark all as read") }),
        /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", role: "menuitem", className: "gah-sess-menu-item", onClick: pick2(() => updateLayout(() => normalizeLayout())), children: sdk.T("恢复默认", "Restore defaults") })
      ] });
    };
    const sectionHead = (key, open, action) => /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sess-label", ref: menu === key ? menuRef : void 0, children: [
      /* @__PURE__ */ jsxRuntime.jsxs("button", { type: "button", className: "gah-sess-label-toggle", "aria-expanded": open, disabled: !!q, title: open ? sdk.T("收起分区", "Collapse section") : sdk.T("展开分区", "Expand section"), onClick: () => setSection(key, { open: !open }), children: [
        /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sess-chevron", "aria-hidden": "true" }),
        /* @__PURE__ */ jsxRuntime.jsx("span", { children: sectionName(key) })
      ] }),
      /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", className: `gah-sess-head-btn gah-sess-edit${menu === key ? " on" : ""}`, "aria-haspopup": "menu", "aria-expanded": menu === key, "aria-label": `${sectionName(key)}: ${sdk.T("编辑分区", "Edit section")}`, title: sdk.T("编辑分区", "Edit section"), onClick: () => setMenu((m) => m === key ? "" : key), children: /* @__PURE__ */ jsxRuntime.jsx(sdk.Icon, { name: "pencil" }) }),
      action,
      menu === key && sectionMenu(key, open)
    ] });
    const sections = {
      projects: () => {
        const open = !!q || layout.sections.projects.open;
        return /* @__PURE__ */ jsxRuntime.jsxs("div", { ref: projectsRef, className: "gah-sess-section", "data-section": "projects", children: [
          sectionHead("projects", open, sorting ? /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", className: "gah-sess-head-btn gah-sess-done", "aria-label": sdk.T("完成排序", "Done reordering"), title: sdk.T("完成排序", "Done reordering"), onClick: () => setReordering(false), children: sdk.T("完成", "Done") }) : /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", className: "gah-sess-head-btn", disabled: busy, "aria-label": sdk.T("新建项目", "New project"), onClick: () => dialog("create"), children: /* @__PURE__ */ jsxRuntime.jsx(sdk.Icon, { name: "folder-plus" }) })),
          open && (projects.length ? /* @__PURE__ */ jsxRuntime.jsxs(jsxRuntime.Fragment, { children: [
            projectGroups,
            !allProjects && (hiddenProjects > 0 || projectMore > 0) && /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sess-more-bar", children: [
              hiddenProjects > 0 && /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", className: "gah-sess-more", onClick: () => setProjectMore((n) => n + projectStep), children: sdk.T(`显示更多项目（还有 ${hiddenProjects} 个）`, `Show more projects (${hiddenProjects} more)`) }),
              projectMore > 0 && /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", className: "gah-sess-more", onClick: collapseProjects, children: sdk.T("收起项目", "Show fewer projects") })
            ] })
          ] }) : /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sess-empty", children: sdk.T("还没有项目", "No projects yet") }))
        ] }, "projects");
      },
      recent: () => {
        const open = !!q || layout.sections.recent.open;
        return /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sess-section", "data-section": "recent", children: [
          sectionHead("recent", open, /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", className: "gah-sess-head-btn", disabled: busy, "data-gah-close": "", "aria-label": sdk.T("新建对话", "New chat"), onClick: () => void (current === "recent" ? act("new") : scoped({ action: "enter" })), children: /* @__PURE__ */ jsxRuntime.jsx(sdk.Icon, { name: "plus" }) })),
          open && /* @__PURE__ */ jsxRuntime.jsx("section", { className: `gah-group recent${current === "recent" ? " current" : ""}`, "data-key": "recent", children: list("recent", recentAll, (scope == null ? void 0 : scope.project_id) ? void 0 : scope == null ? void 0 : scope.workspace, layout.sections.recent.count, true) })
        ] }, "recent");
      }
    };
    const shownSections = layout.order.filter((key) => layout.sections[key].show);
    return /* @__PURE__ */ jsxRuntime.jsx(sdk.PluginSlot, { api, name: "sidebar", children: /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sessions", hidden: !state.sessions, children: [
      /* @__PURE__ */ jsxRuntime.jsxs("button", { type: "button", className: "side-item gah-sess-new", disabled: busy, title: sdk.T("新建未绑定项目的对话", "New chat without a project"), "data-gah-close": "", onClick: () => void act("new"), children: [
        /* @__PURE__ */ jsxRuntime.jsx(sdk.Icon, { name: "pen" }),
        sdk.T("新会话", "New chat")
      ] }),
      /* @__PURE__ */ jsxRuntime.jsx(sdk.PageNav, {}),
      /* @__PURE__ */ jsxRuntime.jsx("input", { type: "search", className: "gah-sess-search", value: query, placeholder: sdk.T("搜索会话或项目", "Search chats or projects"), "aria-label": sdk.T("搜索会话或项目", "Search chats or projects"), onChange: (event) => setQuery(event.target.value), onKeyDown: (event) => {
        if (event.key === "Escape") setQuery("");
      } }),
      /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sess-list", "aria-label": sdk.T("会话列表", "Chats"), children: scope ? /* @__PURE__ */ jsxRuntime.jsxs(jsxRuntime.Fragment, { children: [
        shownSections.map((key) => sections[key]()),
        !shownSections.length && /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sess-empty", children: [
          sdk.T("所有分区已隐藏", "All sections are hidden"),
          " ",
          /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", className: "gah-sess-more", onClick: () => updateLayout((old) => ({ ...old, sections: Object.fromEntries(SECTION_KEYS.map((k) => [k, { ...old.sections[k], show: true }])) })), children: sdk.T("全部显示", "Show all") })
        ] })
      ] }) : /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sess-items flat", role: "list", children: pinFirst((state.sessions ?? []).filter((s) => !q || label(s).toLowerCase().includes(q))).map((s) => row(s, 0)) }) })
    ] }) });
  }
  sdk.defineReact("web-sessions", Sessions);
  exports.PROJECT_SORTS = PROJECT_SORTS;
  exports.SECTION_COUNTS = SECTION_COUNTS;
  exports.Sessions = Sessions;
  exports.normalizeLayout = normalizeLayout;
  Object.defineProperty(exports, Symbol.toStringTag, { value: "Module" });
  return exports;
})({}, GAH.jsxRuntime, GAH.React, GAH);
