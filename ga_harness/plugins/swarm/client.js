(function(jsxRuntime, react, reactDom, sdk) {
  "use strict";
  const EFFORTS = ["low", "medium", "high"];
  const TASK_STATES = ["open", "ready", "claimed", "in_review", "blocked", "done", "cancelled"];
  const COORD = "coordinator";
  const errText = (error) => String((error == null ? void 0 : error.message) || error);
  function useSwarm(api) {
    const { state } = sdk.useHost();
    const [busy, setBusy] = react.useState(false);
    const data = state.swarm;
    const sid = state.session_id;
    const run = async (path, body = {}) => {
      if (!sid) return false;
      setBusy(true);
      try {
        await api.post(path, { session_id: sid, ...body });
        return true;
      } catch (error) {
        api.notice(errText(error));
        return false;
      } finally {
        setBusy(false);
      }
    };
    return { data, sid, busy, run };
  }
  const Icon = () => /* @__PURE__ */ jsxRuntime.jsxs("svg", { className: "gah-sw-icon", viewBox: "0 0 16 16", width: "14", height: "14", "aria-hidden": "true", fill: "none", stroke: "currentColor", strokeWidth: "1.4", children: [
    /* @__PURE__ */ jsxRuntime.jsx("circle", { cx: "8", cy: "3.2", r: "1.7" }),
    /* @__PURE__ */ jsxRuntime.jsx("circle", { cx: "3.2", cy: "12", r: "1.7" }),
    /* @__PURE__ */ jsxRuntime.jsx("circle", { cx: "12.8", cy: "12", r: "1.7" }),
    /* @__PURE__ */ jsxRuntime.jsx("path", { d: "M7 4.7 4.2 10.4M9 4.7l2.8 5.7M4.9 12h6.2", strokeLinecap: "round" })
  ] });
  const Check = () => /* @__PURE__ */ jsxRuntime.jsx("svg", { className: "gah-menu-check", viewBox: "0 0 16 16", width: "14", height: "14", "aria-hidden": "true", children: /* @__PURE__ */ jsxRuntime.jsx("path", { d: "m3.5 8.5 3 3 6-7", fill: "none", stroke: "currentColor", strokeWidth: "1.6", strokeLinecap: "round", strokeLinejoin: "round" }) });
  const Empty = ({ title, hint, compact }) => /* @__PURE__ */ jsxRuntime.jsxs("div", { className: compact ? "gah-sw-empty compact" : "gah-sw-empty", children: [
    compact ? null : /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-empty-ico", "aria-hidden": "true", children: /* @__PURE__ */ jsxRuntime.jsx(Icon, {}) }),
    /* @__PURE__ */ jsxRuntime.jsx("b", { children: title }),
    hint ? /* @__PURE__ */ jsxRuntime.jsx("span", { children: hint }) : null
  ] });
  const STATUS = {
    running: ["运行中", "Running"],
    starting: ["启动中", "Starting"],
    queued: ["排队中", "Queued"],
    idle: ["空闲", "Idle"],
    recovering: ["等待恢复", "Waiting to resume"],
    waiting: ["等待中", "Waiting"],
    error: ["出错", "Error"],
    removed: ["已移除", "Removed"]
  };
  const statusLabel = (s) => {
    const v = STATUS[s || "idle"];
    return v ? sdk.T(v[0], v[1]) : s || "";
  };
  const fmtSecs = (s) => s == null ? "" : s < 60 ? `${Math.round(s)}s` : s < 3600 ? `${Math.floor(s / 60)}m${Math.round(s % 60)}s` : `${Math.floor(s / 3600)}h${Math.floor(s % 3600 / 60)}m`;
  const fmtTime = (t) => {
    const d = new Date(t * 1e3);
    return `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
  };
  function Toggle({ api }) {
    var _a;
    const { data, sid, busy, run } = useSwarm(api);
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
        onClick: () => run("toggle", { enabled: !on }),
        title: sdk.T("蜂群模式：本会话作为协调者组建角色团队，成员在共享留言板上互相 @ 协作", "Swarm mode: this session coordinates a team of roles that collaborate by @-mentioning each other on a shared board"),
        children: [
          /* @__PURE__ */ jsxRuntime.jsx(Icon, {}),
          /* @__PURE__ */ jsxRuntime.jsx("span", { children: sdk.T("蜂群模式", "Swarm mode") }),
          on ? /* @__PURE__ */ jsxRuntime.jsx(Check, {}) : null
        ]
      }
    );
  }
  function Graph({ view }) {
    var _a;
    const names = [COORD, ...view.members.filter((m) => !m.removed).map((m) => m.name)];
    for (const e of view.edges) for (const n of [e.from, e.to]) if (!names.includes(n)) names.push(n);
    const size = 300, c = size / 2, r = names.length > 1 ? size / 2 - 42 : 0;
    const pos = {};
    names.forEach((n, i) => {
      const a = -Math.PI / 2 + 2 * Math.PI * i / names.length;
      pos[n] = [c + r * Math.cos(a), c + r * Math.sin(a)];
    });
    const max = Math.max(1, ...view.edges.map((e) => e.count));
    const status = { [COORD]: (_a = view.coordinator) == null ? void 0 : _a.status };
    view.members.forEach((m) => {
      status[m.name] = m.removed ? "removed" : m.status;
    });
    if (!view.edges.length) return /* @__PURE__ */ jsxRuntime.jsx(Empty, { title: sdk.T("还没有 @ 互动", "No @-mentions yet"), hint: sdk.T("成员之间每次 @ 对方，都会在这里画一条带方向的连线", "Each time one participant @-mentions another, a directed edge appears here.") });
    return /* @__PURE__ */ jsxRuntime.jsxs("svg", { className: "gah-sw-graph", viewBox: `0 0 ${size} ${size}`, role: "img", "aria-label": sdk.T("@ 关系图", "Mention graph"), children: [
      /* @__PURE__ */ jsxRuntime.jsx("defs", { children: /* @__PURE__ */ jsxRuntime.jsx("marker", { id: "gah-sw-arrow", viewBox: "0 0 8 8", refX: "7", refY: "4", markerWidth: "6", markerHeight: "6", orient: "auto", children: /* @__PURE__ */ jsxRuntime.jsx("path", { d: "M0 0 8 4 0 8z", fill: "currentColor" }) }) }),
      view.edges.filter((e) => pos[e.from] && pos[e.to] && e.from !== e.to).map((e) => {
        const [x1, y1] = pos[e.from], [x2, y2] = pos[e.to];
        const dx = x2 - x1, dy = y2 - y1, len = Math.hypot(dx, dy) || 1, ux = dx / len, uy = dy / len;
        const ox = -uy * 4, oy = ux * 4, pad = 20;
        return /* @__PURE__ */ jsxRuntime.jsx("g", { className: "gah-sw-edge", children: /* @__PURE__ */ jsxRuntime.jsx(
          "line",
          {
            x1: x1 + ux * pad + ox,
            y1: y1 + uy * pad + oy,
            x2: x2 - ux * pad + ox,
            y2: y2 - uy * pad + oy,
            strokeWidth: 1 + 3 * e.count / max,
            markerEnd: "url(#gah-sw-arrow)",
            children: /* @__PURE__ */ jsxRuntime.jsx("title", { children: `@${e.from} → @${e.to} ×${e.count}` })
          }
        ) }, `${e.from}>${e.to}`);
      }),
      names.map((n) => /* @__PURE__ */ jsxRuntime.jsxs("g", { className: `gah-sw-node ${status[n] || "idle"}`, transform: `translate(${pos[n][0]},${pos[n][1]})`, children: [
        /* @__PURE__ */ jsxRuntime.jsx("circle", { r: "16" }),
        /* @__PURE__ */ jsxRuntime.jsx("text", { y: "4", textAnchor: "middle", children: n === COORD ? "★" : n === "user" ? "U" : n.slice(0, 2) }),
        /* @__PURE__ */ jsxRuntime.jsxs("text", { className: "gah-sw-label", y: "30", textAnchor: "middle", children: [
          "@",
          n
        ] })
      ] }, n))
    ] });
  }
  const mentionParts = (text) => text.split(/(^|[^\p{L}\p{N}_@])(@[a-zA-Z][a-zA-Z0-9_-]{0,31})/u);
  function markMentions(root) {
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, {
      acceptNode: (n) => {
        var _a;
        return ((_a = n.parentElement) == null ? void 0 : _a.closest("code,pre,a,.gah-sw-at")) ? NodeFilter.FILTER_REJECT : (n.nodeValue || "").includes("@") ? NodeFilter.FILTER_ACCEPT : NodeFilter.FILTER_SKIP;
      }
    });
    const nodes = [];
    while (walker.nextNode()) nodes.push(walker.currentNode);
    for (const node of nodes) {
      const frag = document.createDocumentFragment();
      for (const [i, part] of mentionParts(node.data).entries()) {
        if (!part) continue;
        if (i % 3 === 2) {
          const span = document.createElement("span");
          span.className = "gah-sw-at";
          span.textContent = part;
          frag.appendChild(span);
        } else frag.appendChild(document.createTextNode(part));
      }
      node.replaceWith(frag);
    }
  }
  function PostText({ text, clamp }) {
    const ref = react.useRef(null);
    react.useLayoutEffect(() => {
      const node = ref.current;
      const out = window.GAHOutput;
      if (!node) return;
      if (out) {
        out.setMarkdown(node, text);
        markMentions(node);
      } else node.textContent = text;
    }, [text]);
    return /* @__PURE__ */ jsxRuntime.jsx("div", { ref, className: `gah-sw-text md${clamp ? " clamp" : ""}` });
  }
  const hueOf = (name) => {
    let h = 0;
    for (const c of name) h = (h * 31 + c.charCodeAt(0)) % 360;
    return name === "user" ? "var(--accent)" : `hsl(${h} 55% 52%)`;
  };
  function PostRow({ post, floor, onReply }) {
    const [open, setOpen] = react.useState(false);
    const long = post.text.length > 280 || post.text.split("\n").length > 6;
    const md = post.kind !== "system";
    return /* @__PURE__ */ jsxRuntime.jsxs("div", { className: `gah-sw-post ${post.kind}${post.author === "user" ? " user" : ""}${floor ? " floor" : ""}${floor === 1 ? " op" : ""}`, children: [
      floor ? /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-avatar", style: { background: hueOf(post.author) }, "aria-hidden": "true", children: (post.author[0] || "?").toUpperCase() }) : null,
      /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-post-main", children: [
        /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-meta", children: [
          /* @__PURE__ */ jsxRuntime.jsxs("b", { children: [
            "@",
            post.author
          ] }),
          floor ? /* @__PURE__ */ jsxRuntime.jsx("span", { className: `gah-sw-floor${floor === 1 ? " op" : ""}`, children: floor === 1 ? sdk.T("楼主", "OP") : sdk.T(`${floor}楼`, `#${floor}`) }) : null,
          /* @__PURE__ */ jsxRuntime.jsxs("span", { className: "gah-sw-id", children: [
            "#",
            post.id
          ] }),
          post.kind === "direct" ? /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-direct", title: sdk.T("你在成员会话里的私聊指示，自动记录到留言板，不会唤醒任何人", "Your private instruction in a member session, recorded here without waking anyone"), children: sdk.T("私聊", "Private") }) : null,
          post.reply_to ? /* @__PURE__ */ jsxRuntime.jsxs("span", { children: [
            "↪",
            " #",
            post.reply_to
          ] }) : null,
          post.via ? /* @__PURE__ */ jsxRuntime.jsx("span", { title: sdk.T("来自非蜂群调度的运行", "Posted from a run not scheduled by the swarm"), children: post.via }) : null,
          /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-time", title: new Date(post.created * 1e3).toLocaleString(), children: fmtTime(post.created) }),
          onReply ? /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", className: "gah-sw-reply", onClick: onReply, children: sdk.T("回复", "Reply") }) : null
        ] }),
        md ? /* @__PURE__ */ jsxRuntime.jsx(PostText, { text: post.text, clamp: long && !open }) : /* @__PURE__ */ jsxRuntime.jsx("div", { className: `gah-sw-text${long && !open ? " clamp" : ""}`, children: mentionParts(post.text).map((p, i) => i % 3 === 2 ? /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-at", children: p }, i) : p) }),
        long ? /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", className: "gah-sw-more", onClick: () => setOpen(!open), children: open ? sdk.T("收起", "Less") : sdk.T("展开", "More") }) : null
      ] })
    ] });
  }
  function mentionOptions(view) {
    const people = [view.coordinator, ...view.members].filter((m) => m && !m.removed);
    return [
      ...people.map((m) => ({ tag: m.name, hint: m.name === COORD ? sdk.T("协调者", "Coordinator") : m.role || "", kind: "member" })),
      ...Object.entries(view.groups || {}).map(([g, names]) => ({ tag: g, hint: names.map((n) => `@${n}`).join(" "), kind: "group" })),
      { tag: "all", hint: sdk.T("所有成员", "Everyone"), kind: "all" }
    ];
  }
  const EMPTY_BOARD = /* @__PURE__ */ jsxRuntime.jsx(Empty, { title: sdk.T("留言板还是空的", "The board is empty"), hint: sdk.T("在主对话里把任务交给协调者，它会招募成员并在这里分工。\n也可以直接发帖，用 @名字 唤醒某个成员。", "Hand the task to the coordinator in the main chat; it recruits members and splits the work here.\nYou can also post directly; @name wakes a member.") });
  const BOARD_PAGE_SIZE = 200;
  function usePosts(api, view) {
    const [older, setOlder] = react.useState([]);
    const [loading, setLoading] = react.useState(false);
    const { state } = sdk.useHost();
    const [exhausted, setExhausted] = react.useState(false);
    const posts = react.useMemo(() => {
      if (!older.length) return view.posts;
      const ids = new Set(view.posts.map((p) => p.id));
      return [...older.filter((p) => !ids.has(p.id)), ...view.posts];
    }, [older, view.posts]);
    const more = async () => {
      if (!posts.length || loading || exhausted) return;
      setLoading(true);
      try {
        const res = await api.post("board", { session_id: state.session_id, before: posts[0].id });
        const page = res.posts || [];
        if (page.length < BOARD_PAGE_SIZE) setExhausted(true);
        if (page.length) setOlder((o) => [...page, ...o]);
      } catch (error) {
        api.notice(errText(error));
      } finally {
        setLoading(false);
      }
    };
    return { posts, more, loading, hasMore: !exhausted && !!posts.length && posts[0].id > 1 };
  }
  function Compose({ view, busy, send, placeholder, multiline, chip }) {
    const [text, setText] = react.useState("");
    const [at, setAt] = react.useState(null);
    const [pick, setPick] = react.useState(0);
    const input = react.useRef(null);
    const submit = async (event) => {
      event == null ? void 0 : event.preventDefault();
      const value = text.trim();
      if (!value || busy) return;
      if (await send(value)) setText("");
    };
    const options = at ? mentionOptions(view).filter((o) => o.tag.toLowerCase().startsWith(at.q.toLowerCase())).slice(0, 8) : [];
    const menu = at && options.length ? options : null;
    const track = (value, caret) => {
      const hit = /(?:^|[^\w@])@([A-Za-z0-9_-]{0,32})$/.exec(value.slice(0, caret ?? value.length));
      setAt(hit ? { start: (caret ?? value.length) - hit[1].length - 1, q: hit[1] } : null);
      setPick(0);
    };
    const choose = (o) => {
      if (!at) return;
      const rest = text.slice(at.start + 1 + at.q.length).replace(/^ /, "");
      const next = `${text.slice(0, at.start)}@${o.tag} ${rest}`;
      const caret = at.start + o.tag.length + 2;
      setText(next);
      setAt(null);
      requestAnimationFrame(() => {
        const el = input.current;
        if (el) {
          el.focus();
          el.setSelectionRange(caret, caret);
        }
      });
    };
    const keys = (event) => {
      if (event.nativeEvent.isComposing) return;
      if (!menu) {
        if (multiline && event.key === "Enter" && (event.ctrlKey || event.metaKey)) {
          event.preventDefault();
          void submit();
        }
        return;
      }
      const n = menu.length;
      if (event.key === "ArrowDown" || event.key === "ArrowUp") setPick((i) => (i + (event.key === "ArrowDown" ? 1 : n - 1)) % n);
      else if (event.key === "Enter" || event.key === "Tab") choose(menu[Math.min(pick, n - 1)]);
      else if (event.key === "Escape") setAt(null);
      else return;
      event.preventDefault();
      event.stopPropagation();
    };
    const props = {
      ref: input,
      value: text,
      disabled: busy,
      maxLength: 8e3,
      autoComplete: "off",
      onKeyDown: keys,
      onBlur: () => setAt(null),
      onChange: (e) => {
        setText(e.target.value);
        track(e.target.value, e.target.selectionStart);
      },
      onClick: (e) => track(e.currentTarget.value, e.currentTarget.selectionStart),
      role: "combobox",
      "aria-expanded": !!menu,
      "aria-controls": "gah-sw-mention",
      "aria-autocomplete": "list",
      "aria-activedescendant": menu ? `gah-sw-mention-${Math.min(pick, menu.length - 1)}` : void 0,
      placeholder,
      title: sdk.T("@名字 / @组 / @all 都会唤醒对应成员", "@name, @group or @all wakes the matching members")
    };
    return /* @__PURE__ */ jsxRuntime.jsxs("form", { className: `gah-sw-compose${multiline ? " multi" : ""}`, onSubmit: submit, children: [
      menu ? /* @__PURE__ */ jsxRuntime.jsx("ul", { className: "gah-sw-mention", role: "listbox", id: "gah-sw-mention", children: menu.map((o, i) => /* @__PURE__ */ jsxRuntime.jsxs(
        "li",
        {
          id: `gah-sw-mention-${i}`,
          role: "option",
          "aria-selected": i === pick,
          className: i === pick ? "on" : void 0,
          onMouseDown: (e) => {
            e.preventDefault();
            choose(o);
          },
          onMouseEnter: () => setPick(i),
          children: [
            /* @__PURE__ */ jsxRuntime.jsxs("b", { children: [
              "@",
              o.tag
            ] }),
            /* @__PURE__ */ jsxRuntime.jsx("span", { children: o.hint })
          ]
        },
        `${o.kind}:${o.tag}`
      )) }) : null,
      chip || null,
      multiline ? /* @__PURE__ */ jsxRuntime.jsx("textarea", { ...props, rows: 6 }) : /* @__PURE__ */ jsxRuntime.jsx("input", { ...props }),
      /* @__PURE__ */ jsxRuntime.jsx("button", { type: "submit", disabled: busy || !text.trim(), children: multiline ? sdk.T("发布", "Publish") : sdk.T("发送", "Post") })
    ] });
  }
  function useFollowLatest(topic, last) {
    const ref = react.useRef(null);
    const follow = react.useRef(true);
    const onScroll = () => {
      const el = ref.current;
      if (el) follow.current = el.scrollHeight - el.scrollTop - el.clientHeight <= 80;
    };
    react.useLayoutEffect(() => {
      follow.current = true;
    }, [topic]);
    react.useLayoutEffect(() => {
      const el = ref.current;
      if (el && follow.current) el.scrollTop = el.scrollHeight;
    }, [topic, last]);
    return { ref, onScroll };
  }
  function Board({ api, view, run, busy }) {
    var _a;
    const { posts, more, loading, hasMore } = usePosts(api, view);
    const last = (_a = view.posts[view.posts.length - 1]) == null ? void 0 : _a.id;
    const list = useFollowLatest(view.id, last);
    return /* @__PURE__ */ jsxRuntime.jsxs(jsxRuntime.Fragment, { children: [
      /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-board", ...list, children: [
        hasMore ? /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", className: "gah-sw-more", disabled: loading, onClick: more, children: sdk.T("加载更早的帖子", "Load earlier posts") }) : null,
        posts.length ? posts.map((p) => /* @__PURE__ */ jsxRuntime.jsx(PostRow, { post: p }, p.id)) : EMPTY_BOARD
      ] }),
      view.enabled ? /* @__PURE__ */ jsxRuntime.jsx(
        Compose,
        {
          view,
          busy,
          send: (text) => run("post", { text }),
          placeholder: sdk.T("发帖，@名字 唤醒成员", "Post, @name wakes a member")
        }
      ) : null
    ] });
  }
  function threadsOf(posts) {
    const byId = new Map(posts.map((p) => [p.id, p]));
    const rootOf = (p) => {
      let cur = p;
      const seen = /* @__PURE__ */ new Set();
      while (cur.reply_to && byId.has(cur.reply_to) && !seen.has(cur.id)) {
        seen.add(cur.id);
        cur = byId.get(cur.reply_to);
      }
      return cur.id;
    };
    const map = /* @__PURE__ */ new Map();
    for (const p of posts) {
      if (p.kind === "system") continue;
      const r = rootOf(p);
      const root = byId.get(r);
      if (root.kind === "system") continue;
      const t = map.get(r) || { root, posts: [], last: 0 };
      t.posts.push(p);
      t.last = Math.max(t.last, p.created);
      map.set(r, t);
    }
    return [...map.values()].sort((a, b) => b.last - a.last);
  }
  const titleOf = (text) => {
    const line = text.split("\n").map((l) => l.replace(/^[#>*\-\s]+/, "").replace(/[*_`]/g, "").trim()).find(Boolean) || "";
    return line.length > 80 ? `${line.slice(0, 80)}…` : line;
  };
  function Forum({ api, view, run, busy }) {
    var _a;
    const { posts, more, loading, hasMore } = usePosts(api, view);
    const threads = threadsOf(posts);
    const [sel, setSel] = react.useState(null);
    const [reply, setReply] = react.useState(null);
    const [waitNew, setWaitNew] = react.useState(null);
    const current = typeof sel === "number" ? threads.find((t) => t.root.id === sel) : void 0;
    const shown = sel === "new" ? null : current || (sel === null ? threads[0] : void 0);
    react.useEffect(() => {
      setSel(null);
      setReply(null);
    }, [view.id]);
    react.useEffect(() => {
      setReply(null);
    }, [shown == null ? void 0 : shown.root.id]);
    react.useEffect(() => {
      if (waitNew === null) return;
      const t = threads.find((x) => x.root.author === "user" && x.root.id > waitNew);
      if (t) {
        setSel(t.root.id);
        setWaitNew(null);
      }
    }, [waitNew, threads]);
    const lastFloor = (_a = shown == null ? void 0 : shown.posts[shown.posts.length - 1]) == null ? void 0 : _a.id;
    const floors = useFollowLatest(shown == null ? void 0 : shown.root.id, lastFloor);
    const maxId = posts.length ? posts[posts.length - 1].id : 0;
    const publish = async (text) => {
      const ok = await run("post", { text });
      if (ok) setWaitNew(maxId);
      return ok;
    };
    const target = shown ? reply && shown.posts.some((p) => p.id === reply) ? reply : shown.root.id : null;
    const targetPost = shown == null ? void 0 : shown.posts.find((p) => p.id === target);
    return /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-forum", children: [
      /* @__PURE__ */ jsxRuntime.jsxs("nav", { className: "gah-sw-topics", children: [
        view.enabled ? /* @__PURE__ */ jsxRuntime.jsxs("button", { type: "button", className: `gah-sw-newtopic${sel === "new" ? " on" : ""}`, onClick: () => setSel("new"), children: [
          "+ ",
          sdk.T("新建帖子", "New topic")
        ] }) : null,
        threads.map((t) => /* @__PURE__ */ jsxRuntime.jsxs("button", { type: "button", className: `gah-sw-topic${(shown == null ? void 0 : shown.root.id) === t.root.id ? " on" : ""}${t.root.author === "user" ? " user" : ""}`, onClick: () => setSel(t.root.id), children: [
          /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-topic-title", children: titleOf(t.root.text) || `#${t.root.id}` }),
          /* @__PURE__ */ jsxRuntime.jsxs("span", { className: "gah-sw-topic-meta", children: [
            /* @__PURE__ */ jsxRuntime.jsxs("span", { children: [
              "@",
              t.root.author
            ] }),
            /* @__PURE__ */ jsxRuntime.jsx("span", { children: sdk.T(`${t.posts.length - 1} 回复`, `${t.posts.length - 1} replies`) }),
            /* @__PURE__ */ jsxRuntime.jsx("span", { children: fmtTime(t.last) })
          ] })
        ] }, t.root.id)),
        hasMore ? /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", className: "gah-sw-more", disabled: loading, onClick: more, children: sdk.T("加载更早的帖子", "Load earlier posts") }) : null,
        !threads.length && !hasMore ? /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sw-topics-empty", children: sdk.T("还没有帖子", "No topics yet") }) : null
      ] }),
      /* @__PURE__ */ jsxRuntime.jsx("section", { className: "gah-sw-thread", children: sel === "new" || !shown && view.enabled ? /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-newform", children: [
        /* @__PURE__ */ jsxRuntime.jsx("b", { children: sdk.T("新建帖子", "New topic") }),
        /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-hint", children: sdk.T("第一行是标题，下面写任务细节。用 @名字 / @组 / @all 指派成员；不 @ 任何人时只是发帖，不会唤醒谁（协调者在等你回复时除外）。Ctrl+Enter 发布。", "The first line is the title; details go below. Use @name / @group / @all to assign members; without a mention nobody is woken (unless the coordinator is awaiting your reply). Ctrl+Enter publishes.") }),
        /* @__PURE__ */ jsxRuntime.jsx(Compose, { view, busy, send: publish, multiline: true, placeholder: sdk.T("标题\n\n任务描述… @名字 指派", "Title\n\nTask details… @name to assign") })
      ] }) : shown ? /* @__PURE__ */ jsxRuntime.jsxs(jsxRuntime.Fragment, { children: [
        /* @__PURE__ */ jsxRuntime.jsxs("header", { className: "gah-sw-thread-head", children: [
          /* @__PURE__ */ jsxRuntime.jsx("h3", { className: "gah-sw-thread-title", children: titleOf(shown.root.text) || `#${shown.root.id}` }),
          /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-thread-meta", children: [
            /* @__PURE__ */ jsxRuntime.jsxs("span", { children: [
              "@",
              shown.root.author
            ] }),
            /* @__PURE__ */ jsxRuntime.jsx("span", { children: sdk.T(`${shown.posts.length - 1} 回复`, `${shown.posts.length - 1} replies`) }),
            /* @__PURE__ */ jsxRuntime.jsx("span", { children: sdk.T(`${new Set(shown.posts.map((p) => p.author)).size} 人参与`, `${new Set(shown.posts.map((p) => p.author)).size} participants`) }),
            /* @__PURE__ */ jsxRuntime.jsxs("span", { children: [
              sdk.T("最后活动 ", "Last active "),
              fmtTime(shown.last)
            ] })
          ] })
        ] }),
        /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sw-floors", ...floors, children: shown.posts.map((p, i) => /* @__PURE__ */ jsxRuntime.jsx(PostRow, { post: p, floor: i + 1, onReply: view.enabled ? () => setReply(p.id) : void 0 }, p.id)) }),
        view.enabled ? /* @__PURE__ */ jsxRuntime.jsx(
          Compose,
          {
            view,
            busy,
            send: (text) => run("post", { text, reply_to: target }),
            chip: targetPost && targetPost.id !== shown.root.id ? /* @__PURE__ */ jsxRuntime.jsxs("span", { className: "gah-sw-replychip", children: [
              "↪",
              " #",
              targetPost.id,
              " @",
              targetPost.author,
              /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", onClick: () => setReply(null), "aria-label": sdk.T("取消", "Cancel"), children: "×" })
            ] }) : null,
            placeholder: sdk.T(`回复 #${target} @${(targetPost == null ? void 0 : targetPost.author) || ""}（会唤醒该楼作者）`, `Reply to #${target} @${(targetPost == null ? void 0 : targetPost.author) || ""} (wakes its author)`)
          }
        ) : null
      ] }) : /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sw-room-empty", children: EMPTY_BOARD }) })
    ] });
  }
  function ModelEdit({ m, busy, models, save }) {
    const cur = m.pending_settings || m;
    const [model, setModel] = react.useState(cur.model_key || cur.model || "");
    const [effort, setEffort] = react.useState(cur.effort || "");
    const efforts = effort && !EFFORTS.includes(effort) ? [...EFFORTS, effort] : EFFORTS;
    const rows = (models == null ? void 0 : models.models) || [];
    const agents = ((models == null ? void 0 : models.acp_agents) || []).filter((a) => a.available);
    const known = !model || rows.some((r) => (r.key || r.name) === model) || agents.some((a) => a.model === model || a.models.includes(model));
    const dirty = model !== (cur.model_key || cur.model || "") || effort !== (cur.effort || "");
    return /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-model", children: [
      /* @__PURE__ */ jsxRuntime.jsxs("label", { children: [
        /* @__PURE__ */ jsxRuntime.jsx("span", { children: sdk.T("模型", "Model") }),
        /* @__PURE__ */ jsxRuntime.jsxs("select", { value: model, disabled: busy || models === null, onChange: (e) => setModel(e.target.value), children: [
          /* @__PURE__ */ jsxRuntime.jsx("option", { value: "", children: sdk.T("默认模型", "Default model") }),
          !known ? /* @__PURE__ */ jsxRuntime.jsx("option", { value: model, children: model }) : null,
          rows.length ? /* @__PURE__ */ jsxRuntime.jsx("optgroup", { label: sdk.T("配置模型", "Configured models"), children: rows.map((r) => /* @__PURE__ */ jsxRuntime.jsx("option", { value: r.key || r.name, children: r.name }, r.key || r.name)) }) : null,
          agents.map((a) => /* @__PURE__ */ jsxRuntime.jsxs("optgroup", { label: sdk.T(`ACP 代理 · ${a.name}`, `ACP Agent · ${a.name}`), children: [
            /* @__PURE__ */ jsxRuntime.jsx("option", { value: a.model, children: sdk.T(`默认 · ${a.model}`, `Default · ${a.model}`) }),
            a.models.map((id) => /* @__PURE__ */ jsxRuntime.jsx("option", { value: id, children: id }, id))
          ] }, a.model))
        ] })
      ] }),
      /* @__PURE__ */ jsxRuntime.jsxs("label", { children: [
        /* @__PURE__ */ jsxRuntime.jsx("span", { children: sdk.T("推理", "Effort") }),
        /* @__PURE__ */ jsxRuntime.jsxs("select", { value: effort, disabled: busy, onChange: (e) => setEffort(e.target.value), children: [
          /* @__PURE__ */ jsxRuntime.jsx("option", { value: "", children: sdk.T("默认", "Default") }),
          efforts.map((v) => /* @__PURE__ */ jsxRuntime.jsx("option", { value: v, children: v }, v))
        ] })
      ] }),
      /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", className: "gah-sw-on", disabled: busy || !dirty, onClick: () => void save(m, model, effort), children: sdk.T("应用", "Apply") }),
      m.pending_settings ? /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sw-model-note", children: sdk.T("当前运行结束后生效", "Takes effect after the current run") }) : null,
      models !== null && !rows.length && !agents.length ? /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sw-model-note", children: sdk.T("没有可选的模型目录", "No model catalog available") }) : null
    ] });
  }
  function Playbooks({ api, view, run, busy }) {
    const [items, setItems] = react.useState([]);
    const [open, setOpen] = react.useState(() => !view.members.some((m) => !m.removed));
    react.useEffect(() => {
      let active = true;
      api.post("templates", {}).then((res) => {
        if (active) setItems(res.templates);
      }).catch((error) => {
        if (active) api.notice(errText(error));
      });
      return () => {
        active = false;
      };
    }, [api]);
    return /* @__PURE__ */ jsxRuntime.jsxs("details", { className: "gah-sw-playbooks", open, onToggle: (e) => setOpen(e.currentTarget.open), children: [
      /* @__PURE__ */ jsxRuntime.jsx("summary", { children: sdk.T("套用团队模板", "Team playbooks") }),
      items.map((item) => /* @__PURE__ */ jsxRuntime.jsxs(
        "button",
        {
          type: "button",
          disabled: !view.enabled || busy,
          onClick: () => void run("apply_template", { session_id: view.id, template: item.id }),
          children: [
            /* @__PURE__ */ jsxRuntime.jsx("strong", { children: sdk.T(item.name_zh, item.name) }),
            /* @__PURE__ */ jsxRuntime.jsx("span", { children: item.members.map((m) => `@${m.name}`).join(" · ") }),
            /* @__PURE__ */ jsxRuntime.jsx("span", { children: sdk.T(item.description_zh, item.description) })
          ]
        },
        item.id
      ))
    ] });
  }
  const OpenSessionIcon = () => /* @__PURE__ */ jsxRuntime.jsx("svg", { viewBox: "0 0 16 16", width: "13", height: "13", "aria-hidden": "true", fill: "none", stroke: "currentColor", strokeWidth: "1.5", strokeLinecap: "round", strokeLinejoin: "round", children: /* @__PURE__ */ jsxRuntime.jsx("path", { d: "M5 11 11 5M6.5 5H11v4.5" }) });
  const StopRunIcon = () => /* @__PURE__ */ jsxRuntime.jsx("svg", { viewBox: "0 0 16 16", width: "13", height: "13", "aria-hidden": "true", children: /* @__PURE__ */ jsxRuntime.jsx("rect", { x: "4", y: "4", width: "8", height: "8", rx: "1.5", fill: "currentColor" }) });
  const RemoveMemberIcon = () => /* @__PURE__ */ jsxRuntime.jsx("svg", { viewBox: "0 0 16 16", width: "13", height: "13", "aria-hidden": "true", fill: "none", stroke: "currentColor", strokeWidth: "1.4", strokeLinecap: "round", strokeLinejoin: "round", children: /* @__PURE__ */ jsxRuntime.jsx("path", { d: "M3.5 4.5h9M6.2 4.5V3.3a.8.8 0 0 1 .8-.8h2a.8.8 0 0 1 .8.8v1.2M5 4.5l.6 7.7a1 1 0 0 0 1 .8h2.8a1 1 0 0 0 1-.8L11 4.5" }) });
  function MemberRow({ m, me, busy, act, enter, models, loadModels, save }) {
    var _a;
    const [open, setOpen] = react.useState(false);
    const st = m.removed ? "removed" : m.status || "idle";
    const openLabel = sdk.T(`打开 @${m.name} 会话（私聊不会发到留言板）`, `Open @${m.name} session (private chat stays off the board)`);
    const stopLabel = st === "recovering" ? sdk.T(`取消 @${m.name} 恢复`, `Cancel recovery for @${m.name}`) : sdk.T(`停止 @${m.name} 当前运行`, `Stop current run for @${m.name}`);
    const removeLabel = sdk.T(`将 @${m.name} 移出蜂群`, `Remove @${m.name} from swarm`);
    const groupsText = ((_a = m.groups) == null ? void 0 : _a.length) ? m.groups.map((g) => `@${g}`).join(" ") : "";
    const rolePart = [m.role, m.branch && `⎇ ${m.branch}`].filter(Boolean).join(" · ");
    const modelPart = [m.model || sdk.T("默认模型", "Default model"), m.effort].filter(Boolean).join(" · ");
    const detail = [rolePart, modelPart].filter(Boolean).join(" · ");
    const stText = `${statusLabel(st)}${m.recovery ? ` ${m.recovery.attempt}/${m.recovery.limit}` : ""}${st === "running" && m.elapsed != null ? ` ${fmtSecs(m.elapsed)}` : ""}${m.pending ? ` +${m.pending}` : ""}`;
    const stTitle = m.error ? `${stText} · ${m.error}` : m.stall ? `${stText} · ${sdk.T("运行中长时间无进展", "Running without recent progress")}` : stText;
    const canOpen = Boolean(m.session && m.name !== me);
    const canStop = st === "running" || st === "recovering";
    const canRemove = !m.removed && m.name !== COORD;
    return /* @__PURE__ */ jsxRuntime.jsxs("div", { className: `gah-sw-member${m.removed ? " removed" : ""}${m.name === me ? " me" : ""}${open ? " open" : ""}`, children: [
      /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-row", children: [
        /* @__PURE__ */ jsxRuntime.jsxs("button", { type: "button", className: "gah-sw-name", onClick: () => {
          if (!open) loadModels();
          setOpen(!open);
        }, "aria-expanded": open, children: [
          /* @__PURE__ */ jsxRuntime.jsxs("span", { className: "gah-sw-main-top", children: [
            /* @__PURE__ */ jsxRuntime.jsx("span", { className: `gah-sw-dot ${st}`, "aria-hidden": "true" }),
            /* @__PURE__ */ jsxRuntime.jsxs("b", { className: "gah-sw-handle", title: `@${m.name}`, children: [
              "@",
              m.name
            ] }),
            m.name === me ? /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-me", title: sdk.T("当前会话", "Current session"), children: sdk.T("当前", "Current") }) : null,
            groupsText ? /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-groups", title: groupsText, children: groupsText }) : null
          ] }),
          /* @__PURE__ */ jsxRuntime.jsxs("span", { className: `gah-sw-st ${st}`, title: stTitle, children: [
            m.stall ? /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-stall", title: sdk.T("运行中长时间无进展", "Running without recent progress"), children: sdk.T("卡顿", "Stalled") }) : null,
            /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-st-text", children: stText })
          ] }),
          /* @__PURE__ */ jsxRuntime.jsxs("span", { className: "gah-sw-detail", title: detail, children: [
            rolePart ? /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-role", title: rolePart, children: rolePart }) : null,
            rolePart && modelPart ? /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-sep", "aria-hidden": "true", children: "·" }) : null,
            modelPart ? /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-model-tag", title: modelPart, children: modelPart }) : null
          ] })
        ] }),
        /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-acts", children: [
          canOpen ? /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", className: "gah-sw-act gah-sw-act-open", title: openLabel, "aria-label": openLabel, onClick: () => enter(m), children: /* @__PURE__ */ jsxRuntime.jsx(OpenSessionIcon, {}) }) : null,
          canStop ? /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", className: "gah-sw-act gah-sw-act-stop", disabled: busy, title: stopLabel, "aria-label": stopLabel, onClick: () => act("cancel", m), children: /* @__PURE__ */ jsxRuntime.jsx(StopRunIcon, {}) }) : null,
          canRemove ? /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", className: "gah-sw-act gah-sw-act-danger", disabled: busy, title: removeLabel, "aria-label": removeLabel, onClick: () => act("remove", m), children: /* @__PURE__ */ jsxRuntime.jsx(RemoveMemberIcon, {}) }) : null
        ] })
      ] }),
      open ? /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-brief", children: [
        m.brief ? /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sw-brief-text", children: m.brief }) : null,
        /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-facts", children: [
          /* @__PURE__ */ jsxRuntime.jsxs("span", { className: "gah-sw-facts-meta", children: [
            sdk.T("运行", "Runs"),
            " ",
            m.runs || 0,
            m.worktree ? /* @__PURE__ */ jsxRuntime.jsxs(jsxRuntime.Fragment, { children: [
              " ",
              "·",
              " ",
              /* @__PURE__ */ jsxRuntime.jsx("code", { title: m.worktree, children: m.worktree })
            ] }) : null
          ] }),
          canRemove ? /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", className: "gah-sw-off gah-sw-respawn", disabled: busy || st === "running" || st === "starting", onClick: () => act("respawn", m), children: sdk.T("重置会话（换血）", "Respawn") }) : null
        ] }),
        m.error ? /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sw-err", children: m.error }) : null,
        !m.removed ? /* @__PURE__ */ jsxRuntime.jsx(ModelEdit, { m, busy, models, save }, `${m.model_key || m.model || ""}|${m.effort || ""}|${JSON.stringify(m.pending_settings || null)}`) : null
      ] }) : null
    ] });
  }
  function Pins({ view, run, busy }) {
    const pins = view.pins ?? [];
    const empty = { key: "", title: "", content: "" };
    const [draft, setDraft] = react.useState(null);
    const save = async (e) => {
      e.preventDefault();
      if (draft && !busy && await run("pin", { action: "set", ...draft })) setDraft(null);
    };
    return /* @__PURE__ */ jsxRuntime.jsxs("details", { className: "gah-sw-pins", children: [
      /* @__PURE__ */ jsxRuntime.jsxs("summary", { children: [
        sdk.T("置顶事实", "Pinned facts"),
        " ",
        /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-tab-n", children: pins.length })
      ] }),
      /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sw-pin-list", children: pins.map((p) => /* @__PURE__ */ jsxRuntime.jsxs("article", { className: "gah-sw-pin", children: [
        /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-pin-head", children: [
          /* @__PURE__ */ jsxRuntime.jsx("b", { children: p.title }),
          /* @__PURE__ */ jsxRuntime.jsxs("small", { children: [
            p.key,
            " \\u00b7 @",
            p.author
          ] }),
          /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", className: "gah-sw-off", disabled: busy, onClick: () => setDraft({ key: p.key, title: p.title, content: p.content }), children: sdk.T("编辑", "Edit") }),
          /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", className: "gah-sw-off", disabled: busy, onClick: () => {
            if (window.confirm(sdk.T(`取消置顶 ${p.title}？`, `Unpin ${p.title}?`))) void run("pin", { action: "delete", key: p.key });
          }, children: sdk.T("取消置顶", "Unpin") })
        ] }),
        /* @__PURE__ */ jsxRuntime.jsx("p", { children: p.content })
      ] }, p.key)) }),
      draft ? /* @__PURE__ */ jsxRuntime.jsxs("form", { className: "gah-sw-pin-form", onSubmit: save, children: [
        /* @__PURE__ */ jsxRuntime.jsxs("label", { children: [
          sdk.T("短标识", "Key"),
          /* @__PURE__ */ jsxRuntime.jsx("input", { value: draft.key, required: true, pattern: "[a-zA-Z][a-zA-Z0-9_\\-]{0,31}", maxLength: 32, placeholder: "api-contract", onChange: (e) => setDraft({ ...draft, key: e.target.value }) })
        ] }),
        /* @__PURE__ */ jsxRuntime.jsxs("label", { children: [
          sdk.T("标题", "Title"),
          /* @__PURE__ */ jsxRuntime.jsx("input", { value: draft.title, maxLength: 200, onChange: (e) => setDraft({ ...draft, title: e.target.value }) })
        ] }),
        /* @__PURE__ */ jsxRuntime.jsxs("label", { children: [
          sdk.T("内容", "Content"),
          /* @__PURE__ */ jsxRuntime.jsx("textarea", { value: draft.content, required: true, maxLength: 2e3, rows: 3, onChange: (e) => setDraft({ ...draft, content: e.target.value }) })
        ] }),
        /* @__PURE__ */ jsxRuntime.jsxs("div", { children: [
          /* @__PURE__ */ jsxRuntime.jsx("button", { className: "gah-sw-on", disabled: busy, children: sdk.T("保存", "Save") }),
          " ",
          /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", className: "gah-sw-off", onClick: () => setDraft(null), children: sdk.T("取消", "Cancel") })
        ] })
      ] }) : /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", className: "gah-sw-off", disabled: busy, onClick: () => setDraft(empty), children: sdk.T("新增置顶", "Add pin") })
    ] });
  }
  function Cooldowns({ view, run, busy }) {
    var _a;
    if (!((_a = view.escalated) == null ? void 0 : _a.length)) return null;
    return /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-note gah-sw-cooldowns", children: [
      /* @__PURE__ */ jsxRuntime.jsxs("span", { children: [
        sdk.T("局部唤醒冷却：", "Wake-ups on hold: "),
        view.escalated.map((group) => group.map((n) => `@${n}`).join(" / ")).join(" · ")
      ] }),
      /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", className: "gah-sw-off", disabled: busy || view.awaiting_user || !view.enabled, onClick: () => run("resume"), children: sdk.T("解除冷却", "Clear cooldowns") })
    ] });
  }
  function Tasks({ view }) {
    const [filter, setFilter] = react.useState("all");
    const labels = {
      open: sdk.T("等待依赖", "Waiting on dependencies"),
      ready: sdk.T("待认领", "Ready"),
      claimed: sdk.T("进行中", "Claimed"),
      in_review: sdk.T("验收中", "In review"),
      blocked: sdk.T("受阻", "Blocked"),
      done: sdk.T("已完成", "Done"),
      cancelled: sdk.T("已取消", "Cancelled")
    };
    const tasks = view.tasks ?? [];
    const taskById = new Map(tasks.map((task) => [task.id, task]));
    const groups = TASK_STATES.filter((status) => filter === "all" || filter === status).map((status) => ({ status, items: tasks.filter((task) => task.status === status) })).filter((group) => group.items.length);
    return /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-tasks", children: [
      /* @__PURE__ */ jsxRuntime.jsxs("label", { className: "gah-sw-task-filter", children: [
        sdk.T("状态", "Status"),
        /* @__PURE__ */ jsxRuntime.jsxs("select", { value: filter, onChange: (e) => setFilter(e.target.value), children: [
          /* @__PURE__ */ jsxRuntime.jsxs("option", { value: "all", children: [
            sdk.T("全部", "All"),
            " (",
            tasks.length,
            ")"
          ] }),
          TASK_STATES.map((status) => /* @__PURE__ */ jsxRuntime.jsx("option", { value: status, children: labels[status] }, status))
        ] })
      ] }),
      /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-task-list", children: [
        !groups.length ? /* @__PURE__ */ jsxRuntime.jsx(Empty, { compact: true, title: sdk.T("没有匹配的任务", "No matching tasks") }) : null,
        groups.map(({ status, items }) => /* @__PURE__ */ jsxRuntime.jsxs("section", { children: [
          /* @__PURE__ */ jsxRuntime.jsxs("h3", { children: [
            labels[status],
            " ",
            /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-tab-n", children: items.length })
          ] }),
          items.map((task) => {
            const details = [
              [sdk.T("说明", "Description"), task.description],
              [sdk.T("验收标准", "Acceptance"), task.acceptance],
              [sdk.T("产出物", "Deliverable"), task.deliverable],
              [sdk.T("验证证据", "Evidence"), task.evidence],
              [sdk.T("进展备注", "Progress note"), task.note],
              [sdk.T("验收意见", "Review note"), task.review_note]
            ].filter(([, value]) => value);
            return /* @__PURE__ */ jsxRuntime.jsxs("article", { className: "gah-sw-task", children: [
              /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-task-head", children: [
                /* @__PURE__ */ jsxRuntime.jsx("code", { children: task.id }),
                /* @__PURE__ */ jsxRuntime.jsx("b", { children: task.title }),
                /* @__PURE__ */ jsxRuntime.jsx("span", { className: `gah-sw-task-badge ${status}`, children: labels[status] })
              ] }),
              /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-task-meta", children: [
                /* @__PURE__ */ jsxRuntime.jsxs("span", { children: [
                  sdk.T("负责人", "Owner"),
                  ": ",
                  task.owner ? `@${task.owner}` : "–"
                ] }),
                /* @__PURE__ */ jsxRuntime.jsxs("span", { children: [
                  sdk.T("验收人", "Reviewer"),
                  ": ",
                  task.reviewer ? `@${task.reviewer}` : "–"
                ] }),
                task.assignee ? /* @__PURE__ */ jsxRuntime.jsxs("span", { children: [
                  sdk.T("指派", "Assigned"),
                  ": @",
                  task.assignee
                ] }) : null,
                /* @__PURE__ */ jsxRuntime.jsxs("span", { children: [
                  sdk.T("打回", "Changes requested"),
                  ": ",
                  task.review_rounds
                ] })
              ] }),
              task.depends_on.length ? /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-task-meta", children: [
                /* @__PURE__ */ jsxRuntime.jsxs("span", { children: [
                  sdk.T("依赖", "Depends on"),
                  ":"
                ] }),
                task.depends_on.map((id) => {
                  var _a, _b;
                  return /* @__PURE__ */ jsxRuntime.jsxs("code", { className: "gah-sw-task-badge", title: (_a = taskById.get(id)) == null ? void 0 : _a.title, children: [
                    id,
                    ((_b = taskById.get(id)) == null ? void 0 : _b.status) === "done" ? " ✓" : ""
                  ] }, id);
                })
              ] }) : null,
              details.length ? /* @__PURE__ */ jsxRuntime.jsxs("details", { children: [
                /* @__PURE__ */ jsxRuntime.jsx("summary", { children: sdk.T("任务详情", "Task details") }),
                /* @__PURE__ */ jsxRuntime.jsx("dl", { children: details.map(([label, value]) => /* @__PURE__ */ jsxRuntime.jsxs("div", { children: [
                  /* @__PURE__ */ jsxRuntime.jsx("dt", { children: label }),
                  /* @__PURE__ */ jsxRuntime.jsx("dd", { children: value })
                ] }, label)) })
              ] }) : null
            ] }, task.id);
          })
        ] }, status))
      ] })
    ] });
  }
  function Panel({ api }) {
    var _a, _b, _c, _d;
    const { data, sid, busy, run } = useSwarm(api);
    const [open, setOpen] = react.useState(false);
    const [tab, setTab] = react.useState("board");
    const box = react.useRef(null);
    const pop = react.useRef(null);
    const kebab = react.useRef(null);
    const [menu, setMenu] = react.useState(false);
    const [models, setModels] = react.useState(null);
    const modelsLoading = react.useRef(false);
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
        var _a2;
        if (!((_a2 = box.current) == null ? void 0 : _a2.contains(event.target))) setOpen(false);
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
    react.useEffect(() => {
      if (!open) setMenu(false);
    }, [open]);
    react.useEffect(() => {
      if (!menu) return;
      const down = (event) => {
        var _a2;
        if (!((_a2 = kebab.current) == null ? void 0 : _a2.contains(event.target))) setMenu(false);
      };
      const key = (event) => {
        if (event.key === "Escape") {
          event.stopPropagation();
          setMenu(false);
        }
      };
      document.addEventListener("mousedown", down);
      document.addEventListener("keydown", key, true);
      return () => {
        document.removeEventListener("mousedown", down);
        document.removeEventListener("keydown", key, true);
      };
    }, [menu]);
    const swid = ((_a = data == null ? void 0 : data.view) == null ? void 0 : _a.id) || "";
    const tail = ((_b = data == null ? void 0 : data.view) == null ? void 0 : _b.posts) || [];
    const lastId = tail.length ? tail[tail.length - 1].id : 0;
    const [seen, setSeen] = react.useState(null);
    react.useEffect(() => {
      if (!swid) {
        setSeen(null);
        return;
      }
      let stored = null;
      try {
        stored = localStorage.getItem(`gah-sw-seen:${swid}`);
      } catch {
      }
      setSeen(stored === null ? null : Number(stored) || 0);
    }, [swid]);
    react.useEffect(() => {
      if (!swid || seen !== null && !(open && tab === "board" && lastId > seen)) return;
      setSeen(lastId);
      try {
        localStorage.setItem(`gah-sw-seen:${swid}`, String(lastId));
      } catch {
      }
    }, [swid, seen, open, tab, lastId]);
    const loadModels = () => {
      if (modelsLoading.current) return;
      modelsLoading.current = true;
      api.post("models", { session_id: sid }).then(setModels).catch((error) => {
        api.notice(errText(error));
        setModels(null);
      }).finally(() => {
        modelsLoading.current = false;
      });
    };
    const save = (m, model, effort) => run("model", { name: m.name, model, effort });
    const { state: host } = sdk.useHost();
    const modelSig = `${sid}|${JSON.stringify((((_c = host == null ? void 0 : host.models) == null ? void 0 : _c.items) || []).map((r) => [r.key, r.name, r.model]))}`;
    const seenSig = react.useRef(modelSig);
    react.useEffect(() => {
      if (seenSig.current === modelSig) return;
      seenSig.current = modelSig;
      if (models !== null) loadModels();
    }, [modelSig]);
    const view = data == null ? void 0 : data.view;
    if (!data || !sid || !view) return null;
    const isCoord = view.me === COORD;
    const live = view.members.filter((m) => !m.removed);
    const running = live.filter((m) => m.status === "running").length + (((_d = view.coordinator) == null ? void 0 : _d.status) === "running" ? 1 : 0);
    const act = async (path, m) => {
      if (path === "respawn") {
        const handoff = window.prompt(sdk.T(
          `为 @${m.name} 新建会话，保留旧会话和任务。交接摘要（可选，最多 4000 字）`,
          `Start a fresh session for @${m.name}, keeping the old session and tasks. Optional handoff (up to 4000 characters)`
        ));
        if (handoff !== null) await run(path, { session_id: view.id, name: m.name, handoff });
        return;
      }
      if (path === "remove" && !window.confirm(sdk.T(`确定把 @${m.name} 移出蜂群？`, `Remove @${m.name} from the swarm?`))) return;
      const removeWorktree = path === "remove" && !!m.worktree && !m.worktree_removed && window.confirm(
        sdk.T("同时回收干净的工作树并保留分支？选择取消会保留工作树。", "Also remove the clean worktree and keep its branch? Cancel to keep the worktree.")
      );
      await run(path, { name: m.name, ...path === "remove" ? { remove_worktree: removeWorktree } : {} });
    };
    const enter = async (m) => {
      if (!m.session) return;
      setOpen(false);
      try {
        api.setState(await api.host.post("/api/sessions", { action: "select", id: m.session }), true);
        sdk.pages.home();
      } catch (error) {
        api.notice(errText(error));
      }
    };
    const fresh = seen === null ? [] : view.posts.filter((p) => p.id > seen && p.author !== "user");
    const latest = fresh[fresh.length - 1];
    const gist = latest ? `@${latest.author}: ${latest.text.replace(/\s+/g, " ").trim()}` : "";
    const label = isCoord ? sdk.T("蜂群", "Swarm") : `@${view.me}`;
    const state = !view.enabled ? sdk.T("已关闭", "Off") : view.awaiting_user ? sdk.T("等待你的回复", "Awaiting your reply") : view.paused ? sdk.T("已暂停", "Paused") : "";
    return /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-anchor", ref: box, children: [
      /* @__PURE__ */ jsxRuntime.jsxs(
        "button",
        {
          type: "button",
          className: `gah-sw-chip${view.enabled ? " on" : ""}${open ? " open" : ""}`,
          "aria-expanded": open,
          onClick: () => setOpen(!open),
          title: isCoord ? sdk.T("蜂群模式：本会话是协调者", "Swarm mode: this session is the coordinator") : sdk.T("本会话是蜂群成员；在这里私聊不会发到留言板", "This session is a swarm member; chatting here stays off the board"),
          children: [
            /* @__PURE__ */ jsxRuntime.jsx(Icon, {}),
            /* @__PURE__ */ jsxRuntime.jsx("span", { children: label }),
            /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-count", children: running ? `${running}/${live.length + 1}` : live.length + 1 }),
            state ? /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-state", children: state }) : null,
            fresh.length && !open ? /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-latest", title: gist, children: /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-gist", children: gist }) }) : null,
            /* @__PURE__ */ jsxRuntime.jsx("svg", { className: "gah-sw-caret", viewBox: "0 0 16 16", width: "10", height: "10", "aria-hidden": "true", children: /* @__PURE__ */ jsxRuntime.jsx("path", { d: "m4 6 4 4 4-4", fill: "none", stroke: "currentColor", strokeWidth: "1.6" }) })
          ]
        }
      ),
      open ? /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw", ref: pop, role: "dialog", "aria-label": sdk.T("蜂群", "Swarm"), children: [
        /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-bar", children: [
          /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sw-tabs", role: "tablist", children: ["board", "tasks", "members", "graph"].map((k) => {
            var _a2;
            return /* @__PURE__ */ jsxRuntime.jsxs("button", { type: "button", role: "tab", "aria-selected": tab === k, className: tab === k ? "on" : "", onClick: () => setTab(k), children: [
              k === "board" ? sdk.T("留言板", "Board") : k === "tasks" ? sdk.T("任务", "Tasks") : k === "members" ? sdk.T("成员", "Members") : sdk.T("关系", "Graph"),
              /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-tab-n", children: k === "board" ? view.total_posts : k === "tasks" ? ((_a2 = view.tasks) == null ? void 0 : _a2.length) ?? 0 : k === "members" ? live.length + 1 : view.edges.length })
            ] }, k);
          }) }),
          view.enabled && view.paused && !view.awaiting_user ? /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", className: "gah-sw-on", disabled: busy, onClick: () => run("resume"), title: String(view.paused), children: sdk.T("继续", "Resume") }) : null,
          isCoord && !view.enabled ? /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", className: "gah-sw-on", disabled: busy, onClick: () => run("toggle", { enabled: true }), children: sdk.T("重新开启蜂群", "Turn swarm on") }) : null,
          /* @__PURE__ */ jsxRuntime.jsx(
            "button",
            {
              type: "button",
              className: "gah-sw-kebab-btn gah-sw-popout",
              title: sdk.T("在新窗口打开群聊", "Open group chat in a new window"),
              "aria-label": sdk.T("弹出群聊窗口", "Pop out group chat"),
              onClick: () => {
                setOpen(false);
                popout(view.id, sid);
              },
              children: /* @__PURE__ */ jsxRuntime.jsx("svg", { viewBox: "0 0 16 16", width: "14", height: "14", "aria-hidden": "true", children: /* @__PURE__ */ jsxRuntime.jsx("path", { d: "M9 2.5h4.5V7M13.5 2.5 8 8M11.5 9.5v3a1 1 0 0 1-1 1h-7a1 1 0 0 1-1-1v-7a1 1 0 0 1 1-1h3", fill: "none", stroke: "currentColor", strokeWidth: "1.4", strokeLinecap: "round", strokeLinejoin: "round" }) })
            }
          ),
          isCoord && view.enabled ? /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-kebab", ref: kebab, children: [
            /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", className: `gah-sw-kebab-btn${menu ? " open" : ""}`, "aria-haspopup": "menu", "aria-expanded": menu, "aria-label": sdk.T("更多", "More"), title: sdk.T("更多", "More"), onClick: () => setMenu(!menu), children: /* @__PURE__ */ jsxRuntime.jsxs("svg", { viewBox: "0 0 16 16", width: "14", height: "14", "aria-hidden": "true", children: [
              /* @__PURE__ */ jsxRuntime.jsx("circle", { cx: "3.5", cy: "8", r: "1.3", fill: "currentColor" }),
              /* @__PURE__ */ jsxRuntime.jsx("circle", { cx: "8", cy: "8", r: "1.3", fill: "currentColor" }),
              /* @__PURE__ */ jsxRuntime.jsx("circle", { cx: "12.5", cy: "8", r: "1.3", fill: "currentColor" })
            ] }) }),
            menu ? /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sw-menu", role: "menu", children: /* @__PURE__ */ jsxRuntime.jsxs("button", { type: "button", role: "menuitem", className: "gah-sw-danger", disabled: busy, onClick: () => {
              setMenu(false);
              void run("toggle", { enabled: false });
            }, children: [
              /* @__PURE__ */ jsxRuntime.jsx("b", { children: sdk.T("关闭蜂群", "Turn off swarm") }),
              /* @__PURE__ */ jsxRuntime.jsx("span", { children: sdk.T("停止自动唤醒成员，留言和会话都保留\n可以随时重新开启", "Stops auto-waking members; posts and sessions are kept.\nYou can turn it back on anytime.") })
            ] }) }) : null
          ] }) : null
        ] }),
        view.enabled && view.paused && !view.awaiting_user ? /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-note", children: [
          sdk.T("已暂停自动唤醒：", "Auto-wake paused: "),
          String(view.paused)
        ] }) : null,
        view.enabled && view.awaiting_user ? /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sw-note", children: sdk.T("自动唤醒已暂停。在协调者对话中回复，或在看板发帖即可继续。", "Automatic wake-ups are on hold. Reply in the coordinator chat or post on the board to continue.") }) : null,
        data.persistence_error ? /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sw-note err", children: data.persistence_error }) : null,
        /* @__PURE__ */ jsxRuntime.jsx(Cooldowns, { view, run, busy }),
        tab === "board" || tab === "tasks" ? /* @__PURE__ */ jsxRuntime.jsx(Pins, { view, run, busy }, `pins:${view.id}`) : null,
        tab === "tasks" ? /* @__PURE__ */ jsxRuntime.jsx(Tasks, { view }, `tasks:${view.id}`) : null,
        tab === "board" ? /* @__PURE__ */ jsxRuntime.jsx(Board, { api, view, run, busy }, view.id) : null,
        tab === "members" ? /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-members-panel", children: [
          /* @__PURE__ */ jsxRuntime.jsx(Playbooks, { api, view, run, busy }, view.id),
          /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-list", children: [
            /* @__PURE__ */ jsxRuntime.jsx(MemberRow, { m: { ...view.coordinator, name: COORD, role: sdk.T("协调者", "Coordinator") }, me: view.me, busy, act, enter, models, loadModels, save }),
            live.map((m) => /* @__PURE__ */ jsxRuntime.jsx(MemberRow, { m, me: view.me, busy: busy || !view.enabled, act, enter, models, loadModels, save }, m.session || m.name)),
            !live.length ? /* @__PURE__ */ jsxRuntime.jsx(Empty, { compact: true, title: sdk.T("还没有招募其他成员", "No other members yet"), hint: sdk.T("协调者会按任务需要招募角色，每个成员都有独立会话", "The coordinator recruits roles as needed; each member gets its own session.") }) : null
          ] }),
          data.limits ? /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-list-foot", children: [
            /* @__PURE__ */ jsxRuntime.jsx("span", { children: sdk.T("全局运行", "Running globally") }),
            /* @__PURE__ */ jsxRuntime.jsxs("b", { children: [
              data.running ?? 0,
              data.limits.global_max ? ` / ${data.limits.global_max}` : ""
            ] })
          ] }) : null
        ] }) : null,
        tab === "graph" ? /* @__PURE__ */ jsxRuntime.jsx(Graph, { view }) : null
      ] }) : null
    ] });
  }
  function Slash({ api }) {
    const { data, sid, run } = useSwarm(api);
    const latest = react.useRef({ data, sid, run });
    react.useLayoutEffect(() => {
      latest.current = { data, sid, run };
    }, [data, sid, run]);
    react.useEffect(() => api.intercept((text) => {
      const { data: data2, sid: sid2, run: run2 } = latest.current;
      const match = /^\/swarm(?:\s+([\s\S]*))?$/i.exec(text.trim());
      if (!match || !sid2 || !data2) return false;
      const arg = (match[1] || "").trim();
      const low = arg.toLowerCase();
      const view = data2.view;
      if (!arg || low === "on") void run2("toggle", { enabled: true });
      else if (low === "off" || low === sdk.T("关闭", "off")) void run2("toggle", { enabled: false });
      else if (low === "resume") void run2("resume");
      else if (!view) throw new Error(sdk.T("当前会话不在蜂群中，先用 /swarm 开启", "This session is not in a swarm; start one with /swarm"));
      else void run2("post", { text: arg });
      return true;
    }), [api]);
    return null;
  }
  const ROOM = (() => {
    try {
      const q = new URLSearchParams(window.location.search);
      return q.get("gah_swarm") ? { id: q.get("gah_swarm") || "", sid: q.get("s") || "" } : null;
    } catch {
      return null;
    }
  })();
  function popout(id, sid) {
    const url = `${window.location.pathname}?gah_swarm=${encodeURIComponent(id)}&s=${encodeURIComponent(sid)}`;
    const w = window.open(url, `gah-swarm-${id}`, "popup=yes,width=980,height=780");
    if (w) w.focus();
  }
  function Room({ api }) {
    const { data, sid, busy, run } = useSwarm(api);
    const switching = react.useRef(false);
    react.useEffect(() => {
      if (!(ROOM == null ? void 0 : ROOM.sid) || !sid || sid === ROOM.sid || switching.current) return;
      switching.current = true;
      api.host.post("/api/sessions", { action: "select", id: ROOM.sid }).then((st) => api.setState(st, true)).catch((error) => api.notice(errText(error)));
    }, [api, sid]);
    const view = data == null ? void 0 : data.view;
    const [mode, setMode] = react.useState(() => {
      try {
        const saved = localStorage.getItem("gah-sw-room-mode");
        return saved === "chat" || saved === "tasks" ? saved : "forum";
      } catch {
        return "forum";
      }
    });
    const pickMode = (m) => {
      setMode(m);
      try {
        localStorage.setItem("gah-sw-room-mode", m);
      } catch {
      }
    };
    react.useEffect(() => {
      document.title = `${sdk.T("蜂群群聊", "Swarm chat")}${view ? ` · ${view.members.filter((m) => !m.removed).length + 1}` : ""}`;
    }, [view]);
    let body;
    if (!data || !sid) body = /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sw-room-empty", children: sdk.T("加载中…", "Loading…") });
    else if (!view) body = /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sw-room-empty", children: sdk.T("当前会话不在蜂群中", "This session is not in a swarm") });
    else {
      const people = [{ ...view.coordinator, name: COORD, role: sdk.T("协调者", "Coordinator") }, ...view.members.filter((m) => !m.removed)];
      const state = !view.enabled ? sdk.T("已关闭", "Off") : view.awaiting_user ? sdk.T("等待你的回复", "Awaiting your reply") : view.paused ? sdk.T("已暂停", "Paused") : "";
      body = /* @__PURE__ */ jsxRuntime.jsxs(jsxRuntime.Fragment, { children: [
        /* @__PURE__ */ jsxRuntime.jsxs("header", { className: "gah-sw-room-head", children: [
          /* @__PURE__ */ jsxRuntime.jsx(Icon, {}),
          /* @__PURE__ */ jsxRuntime.jsx("b", { children: sdk.T("蜂群群聊", "Swarm chat") }),
          /* @__PURE__ */ jsxRuntime.jsxs("span", { className: "gah-sw-room-sub", children: [
            view.me === COORD ? "" : `@${view.me} · `,
            sdk.T(`${people.length} 位成员`, `${people.length} members`)
          ] }),
          state ? /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-state", children: state }) : null,
          /* @__PURE__ */ jsxRuntime.jsxs("span", { className: "gah-sw-modes", role: "tablist", children: [
            /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", role: "tab", "aria-selected": mode === "forum", className: mode === "forum" ? "on" : void 0, onClick: () => pickMode("forum"), children: sdk.T("论坛", "Forum") }),
            /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", role: "tab", "aria-selected": mode === "chat", className: mode === "chat" ? "on" : void 0, onClick: () => pickMode("chat"), children: sdk.T("群聊", "Chat") }),
            /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", role: "tab", "aria-selected": mode === "tasks", className: mode === "tasks" ? "on" : void 0, onClick: () => pickMode("tasks"), children: sdk.T("任务", "Tasks") })
          ] }),
          view.enabled && view.paused && !view.awaiting_user ? /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", className: "gah-sw-on", disabled: busy, onClick: () => run("resume"), children: sdk.T("继续", "Resume") }) : null
        ] }),
        /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-room-body", children: [
          /* @__PURE__ */ jsxRuntime.jsx("aside", { className: "gah-sw-room-roster", children: people.map((m) => /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sw-room-person", title: m.error || m.role || "", children: [
            /* @__PURE__ */ jsxRuntime.jsx("span", { className: `gah-sw-dot ${m.status || "idle"}` }),
            /* @__PURE__ */ jsxRuntime.jsxs("span", { className: "gah-sw-room-name", children: [
              "@",
              m.name,
              m.name === view.me ? /* @__PURE__ */ jsxRuntime.jsx("i", { children: sdk.T("（我）", " (me)") }) : null
            ] }),
            /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-room-role", children: m.role || "" }),
            /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-room-st", children: m.stall ? /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sw-stall", children: sdk.T("卡顿", "Stalled") }) : statusLabel(m.status) })
          ] }, m.name)) }),
          /* @__PURE__ */ jsxRuntime.jsxs("main", { className: `gah-sw-room-main ${mode}`, children: [
            data.persistence_error ? /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sw-note err", children: data.persistence_error }) : null,
            /* @__PURE__ */ jsxRuntime.jsx(Cooldowns, { view, run, busy }),
            /* @__PURE__ */ jsxRuntime.jsx(Pins, { view, run, busy }, `pins:${view.id}`),
            mode === "tasks" ? /* @__PURE__ */ jsxRuntime.jsx(Tasks, { view }, `tasks:${view.id}`) : mode === "forum" ? /* @__PURE__ */ jsxRuntime.jsx(Forum, { api, view, run, busy }, view.id) : /* @__PURE__ */ jsxRuntime.jsx(Board, { api, view, run, busy }, view.id)
          ] })
        ] })
      ] });
    }
    return reactDom.createPortal(/* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sw-room", children: body }), document.body);
  }
  function SwarmPlugin({ api }) {
    react.useEffect(() => api.mount("composer-menu", /* @__PURE__ */ jsxRuntime.jsx(Toggle, { api })), [api]);
    react.useEffect(() => ROOM ? void 0 : api.mount("header", /* @__PURE__ */ jsxRuntime.jsx(Panel, { api })), [api]);
    react.useEffect(() => {
      if (!ROOM) return;
      document.documentElement.classList.add("gah-sw-room-mode");
      return () => document.documentElement.classList.remove("gah-sw-room-mode");
    }, []);
    return ROOM ? /* @__PURE__ */ jsxRuntime.jsxs(jsxRuntime.Fragment, { children: [
      /* @__PURE__ */ jsxRuntime.jsx(Slash, { api }),
      /* @__PURE__ */ jsxRuntime.jsx(Room, { api })
    ] }) : /* @__PURE__ */ jsxRuntime.jsx(Slash, { api });
  }
  sdk.defineReact("swarm", SwarmPlugin);
})(GAH.jsxRuntime, GAH.React, GAH.ReactDOM, GAH);
