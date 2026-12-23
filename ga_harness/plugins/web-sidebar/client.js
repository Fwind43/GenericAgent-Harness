(function(jsxRuntime, react, sdk) {
  "use strict";
  GAH.useHostMeta ?? (GAH.useHostMeta = GAH.useHost);
  GAH.useHostSelector ?? (GAH.useHostSelector = (select) => select(GAH.useHost()));
  const K_OPEN = "gah.web-sidebar.open", K_WIDTH = "gah.web-sidebar.width", K_WRAP = "gah.web-sidebar.wrap", K_SPLIT = "gah.web-sidebar.split";
  const K_SORT = "gah.web-sidebar.sort", K_HIDDEN = "gah.web-sidebar.hidden";
  const MIN_W = 260, MAX_W = 960;
  const LINE_NUM_LIMIT = 4e3;
  const load = (key) => {
    try {
      return localStorage.getItem(key);
    } catch {
      return null;
    }
  };
  const store = (key, value) => {
    try {
      localStorage.setItem(key, value);
    } catch {
    }
  };
  const clampW = (w) => Math.round(Math.max(MIN_W, Math.min(MAX_W, Math.max(MIN_W, window.innerWidth - 320), w)));
  const clampSplit = (pct) => Math.round(Math.max(15, Math.min(70, pct)));
  const qs = (args) => Object.entries(args).filter(([, v]) => v).map(([k, v]) => `${k}=${encodeURIComponent(v)}`).join("&");
  const baseName = (path) => path.replace(/\/$/, "").split("/").pop() || path;
  const dirName = (path) => {
    const p = path.replace(/\/$/, "");
    const i = p.lastIndexOf("/");
    return i < 0 ? "" : p.slice(0, i);
  };
  const fmtSize = (n) => n >= 1 << 20 ? (n / (1 << 20)).toFixed(1) + " MB" : n >= 1024 ? (n / 1024).toFixed(1) + " KB" : n + " B";
  const fmtAge = (mtime) => {
    if (!mtime) return "";
    const diff = Math.max(0, Math.floor(Date.now() / 1e3 - mtime));
    if (diff < 60) return sdk.T("刚刚", "now");
    if (diff < 3600) return Math.floor(diff / 60) + "m";
    if (diff < 86400) return Math.floor(diff / 3600) + "h";
    if (diff < 86400 * 30) return Math.floor(diff / 86400) + "d";
    const d = new Date(mtime * 1e3);
    return `${d.getMonth() + 1}/${d.getDate()}`;
  };
  const ancestors = (path) => {
    const parts = path.replace(/\/+$/, "").split("/").filter(Boolean);
    const out = [];
    for (let i = 0; i < parts.length - 1; i++) out.push(parts.slice(0, i + 1).join("/"));
    return out;
  };
  const IMG_EXT = /\.(png|jpe?g|gif|webp|bmp|ico|svg|avif)$/i;
  const MEDIA_EXT = /\.(mp4|webm|mov|m4v|ogv|mkv|mp3|wav|ogg|oga|m4a|aac|flac|opus)$/i;
  const CODE_EXT = /\.(js|mjs|cjs|ts|tsx|jsx|py|go|rs|java|kt|c|h|cc|cpp|hpp|cs|rb|php|sh|bat|cmd|ps1|css|scss|vue|svelte|json|jsonc|toml|ya?ml|xml|sql|swift|lua|ini|cfg|env)$/i;
  const OFFICE_EXT = /\.(docx?|dot[xm]|xlsx?|xlt[xm]|pptx?|ppsx|potx|odt|ods|odp|rtf)$/i;
  function fileKindOf(name) {
    if (IMG_EXT.test(name)) return "image";
    if (isMarkdown(name)) return "md";
    if (isHtml(name)) return "html";
    if (/\.pdf$/i.test(name)) return "pdf";
    if (OFFICE_EXT.test(name)) return "office";
    if (MEDIA_EXT.test(name)) return "media";
    if (CODE_EXT.test(name)) return "code";
    return "file";
  }
  function FileGlyph({ name }) {
    const kind = fileKindOf(name);
    return /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sb-ficon k-" + kind, "aria-hidden": "true", children: kind === "image" ? /* @__PURE__ */ jsxRuntime.jsxs("svg", { viewBox: "0 0 16 16", fill: "none", children: [
      /* @__PURE__ */ jsxRuntime.jsx("rect", { x: "2", y: "2.5", width: "12", height: "11", rx: "2", stroke: "currentColor", strokeWidth: "1.3" }),
      /* @__PURE__ */ jsxRuntime.jsx("circle", { cx: "6", cy: "6.2", r: "1.2", fill: "currentColor" }),
      /* @__PURE__ */ jsxRuntime.jsx("path", { d: "m3 12 3.2-3.2 2.4 2.2 1.7-1.6L13 12", stroke: "currentColor", strokeWidth: "1.2", strokeLinejoin: "round" })
    ] }) : kind === "code" || kind === "html" ? /* @__PURE__ */ jsxRuntime.jsx("svg", { viewBox: "0 0 16 16", fill: "none", children: /* @__PURE__ */ jsxRuntime.jsx("path", { d: "M5.5 4.5 2 8l3.5 3.5M10.5 4.5 14 8l-3.5 3.5", stroke: "currentColor", strokeWidth: "1.35", strokeLinecap: "round", strokeLinejoin: "round" }) }) : kind === "media" ? /* @__PURE__ */ jsxRuntime.jsxs("svg", { viewBox: "0 0 16 16", fill: "none", children: [
      /* @__PURE__ */ jsxRuntime.jsx("rect", { x: "2", y: "3", width: "12", height: "10", rx: "2", stroke: "currentColor", strokeWidth: "1.3" }),
      /* @__PURE__ */ jsxRuntime.jsx("path", { d: "M6.5 5.8v4.4L10.3 8z", fill: "currentColor" })
    ] }) : kind === "md" || kind === "pdf" || kind === "office" ? /* @__PURE__ */ jsxRuntime.jsxs("svg", { viewBox: "0 0 16 16", fill: "none", children: [
      /* @__PURE__ */ jsxRuntime.jsx("path", { d: "M4 1.8h5.5L13 5.3v8.9a.6.6 0 0 1-.6.6H4a.6.6 0 0 1-.6-.6V2.4a.6.6 0 0 1 .6-.6Z", stroke: "currentColor", strokeWidth: "1.3" }),
      /* @__PURE__ */ jsxRuntime.jsx("path", { d: "M5.8 8.2h4.4M5.8 10.8h4.4", stroke: "currentColor", strokeWidth: "1.2", strokeLinecap: "round" })
    ] }) : /* @__PURE__ */ jsxRuntime.jsxs("svg", { viewBox: "0 0 16 16", fill: "none", children: [
      /* @__PURE__ */ jsxRuntime.jsx("path", { d: "M4 1.8h5.5L13 5.3v8.9a.6.6 0 0 1-.6.6H4a.6.6 0 0 1-.6-.6V2.4a.6.6 0 0 1 .6-.6Z", stroke: "currentColor", strokeWidth: "1.3" }),
      /* @__PURE__ */ jsxRuntime.jsx("path", { d: "M9.3 1.8V5.5H13", stroke: "currentColor", strokeWidth: "1.2" })
    ] }) });
  }
  const STATUS = { M: "m", T: "m", A: "a", C: "a", R: "r", D: "d", U: "c", "?": "u" };
  const statusClass = (code) => code ? " st-" + (STATUS[code] || "m") : "";
  const statusTitle = (code) => ({
    m: sdk.T("已修改", "Modified"),
    a: sdk.T("已添加", "Added"),
    r: sdk.T("已重命名", "Renamed"),
    d: sdk.T("已删除", "Deleted"),
    c: sdk.T("冲突", "Conflict"),
    u: sdk.T("未跟踪", "Untracked")
  })[STATUS[code] || "m"] || "";
  const dirOfAbs = (abs) => {
    const clean = abs.replace(/[\\/]+$/, "");
    const idx = Math.max(clean.lastIndexOf("/"), clean.lastIndexOf("\\"));
    if (idx < 0) return "";
    if (idx === 0) return "/";
    if (idx === 2 && /^[A-Za-z]:/.test(clean)) return clean.slice(0, 3);
    return clean.slice(0, idx);
  };
  const hostOutput = () => window.GAHOutput;
  const hostFiles = () => window.GAHFiles;
  const desktopApi = () => window.gahDesktop;
  const absPath = (root, rel) => {
    if (!root) return "";
    const sep = root.includes("\\") ? "\\" : "/", sub = rel.replace(/\/+$/, "");
    return sub ? root.replace(/[\\/]+$/, "") + sep + sub.split("/").join(sep) : root;
  };
  const fileMenu = (event, root, rel) => {
    var _a;
    const menu = (_a = desktopApi()) == null ? void 0 : _a.fileMenu, abs = absPath(root, rel);
    if (!menu || !abs) return;
    event.preventDefault();
    menu(abs).catch(() => {
    });
  };
  async function copyTextSafe(text) {
    var _a, _b;
    const fn = (_a = hostOutput()) == null ? void 0 : _a.copyText;
    if (fn) {
      await fn(text);
      return;
    }
    if ((_b = navigator.clipboard) == null ? void 0 : _b.writeText) {
      await navigator.clipboard.writeText(text);
      return;
    }
    throw new Error("Clipboard unavailable");
  }
  const isMarkdown = (path) => /\.(md|markdown|mdx)$/i.test(path);
  const isHtml = (path) => /\.html?$/i.test(path);
  function Badge({ code }) {
    return code ? /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sb-badge" + statusClass(code), title: statusTitle(code), children: code === "?" ? "U" : code }) : null;
  }
  function Files({ api, root, tick, active, revealDir, onOpen, onPopout, onMutated }) {
    const [dirs, setDirs] = react.useState({});
    const [expanded, setExpanded] = react.useState(() => /* @__PURE__ */ new Set());
    const [selectedDir, setSelectedDir] = react.useState("");
    const [error, setError] = react.useState("");
    const [query, setQuery] = react.useState("");
    const [found, setFound] = react.useState(null);
    const [sort, setSort] = react.useState(() => {
      const saved = load(K_SORT);
      return saved === "mtime" || saved === "size" ? saved : "name";
    });
    const [showHidden, setShowHidden] = react.useState(() => load(K_HIDDEN) !== "0");
    const [creating, setCreating] = react.useState(null);
    const [renaming, setRenaming] = react.useState(null);
    const [busy, setBusy] = react.useState(false);
    const [copiedKey, setCopiedKey] = react.useState("");
    const copyTimer = react.useRef(null);
    const live = react.useRef(root), opened = react.useRef(expanded);
    opened.current = expanded;
    react.useEffect(() => {
      live.current = root;
      return () => {
        live.current = null;
      };
    }, [root]);
    react.useEffect(() => () => {
      if (copyTimer.current !== null) window.clearTimeout(copyTimer.current);
    }, []);
    react.useEffect(() => {
      store(K_SORT, sort);
    }, [sort]);
    react.useEffect(() => {
      store(K_HIDDEN, showHidden ? "1" : "0");
    }, [showHidden]);
    const fetchDir = react.useCallback((path) => api.get("tree?" + qs({ ...root, path })).then((tree2) => {
      if (live.current === root) setDirs((prev) => ({ ...prev, [path]: tree2 }));
    }), [api, root]);
    react.useEffect(() => {
      setError("");
      fetchDir("").catch((e) => {
        if (live.current === root) {
          setDirs({});
          setError(sdk.errorText(e));
        }
      });
      opened.current.forEach((path) => {
        fetchDir(path).catch(() => {
          if (live.current === root) setExpanded((prev) => {
            const next = new Set(prev);
            next.delete(path);
            return next;
          });
        });
      });
    }, [fetchDir, root, tick]);
    const revealAncestors = react.useCallback((targetPath, includeSelf = false) => {
      const clean = targetPath.replace(/\/+$/, "");
      if (!clean) return;
      const needed = includeSelf ? [...ancestors(clean), clean] : ancestors(clean);
      if (!needed.length) return;
      setExpanded((prev) => {
        const next = new Set(prev);
        for (const dir of needed) next.add(dir);
        return next;
      });
      needed.forEach((dir) => {
        fetchDir(dir).catch(() => {
        });
      });
    }, [fetchDir]);
    react.useEffect(() => {
      if (active) revealAncestors(active, false);
    }, [active, revealAncestors]);
    react.useEffect(() => {
      if (!(revealDir == null ? void 0 : revealDir.path)) return;
      const clean = revealDir.path.replace(/\/+$/, "");
      setQuery("");
      setFound(null);
      setSelectedDir(clean);
      revealAncestors(clean, true);
    }, [revealDir, revealAncestors]);
    react.useEffect(() => {
      const text = query.trim();
      if (!text) {
        setFound(null);
        return;
      }
      let stale = false;
      const timer = window.setTimeout(() => {
        api.get("search?" + qs({ ...root, q: text })).then((result) => {
          if (!stale) setFound(result);
        }).catch((e) => {
          if (!stale) {
            setFound({ files: [], entries: [], truncated: false });
            setError(sdk.errorText(e));
          }
        });
      }, 220);
      return () => {
        stale = true;
        window.clearTimeout(timer);
      };
    }, [api, root, query, tick]);
    const flashCopy = (key) => {
      setCopiedKey(key);
      if (copyTimer.current !== null) window.clearTimeout(copyTimer.current);
      copyTimer.current = window.setTimeout(() => setCopiedKey(""), 1500);
    };
    const copyAbs = (key, abs) => {
      if (!abs) return;
      void copyTextSafe(abs).then(() => flashCopy(key)).catch(() => {
      });
    };
    const toggle = (path) => {
      setSelectedDir(path);
      const next = new Set(expanded);
      if (next.has(path)) next.delete(path);
      else {
        next.add(path);
        fetchDir(path).catch((e) => setError(sdk.errorText(e)));
      }
      setExpanded(next);
    };
    const collapseAll = () => {
      setExpanded(/* @__PURE__ */ new Set());
      setSelectedDir("");
    };
    const cycleSort = () => setSort((prev) => prev === "name" ? "mtime" : prev === "mtime" ? "size" : "name");
    const startCreate = (parent, kind) => {
      setError("");
      setRenaming(null);
      setQuery("");
      setFound(null);
      if (parent) revealAncestors(parent, true);
      setCreating({ parent, kind, name: "" });
    };
    const commitCreate = async () => {
      if (!creating || busy) return;
      const name = creating.name.trim().replace(/^\/+|\/+$/g, "");
      if (!name) {
        setCreating(null);
        return;
      }
      const target = creating.parent ? `${creating.parent}/${name}` : name;
      setBusy(true);
      setError("");
      try {
        await api.post("create", { ...root, path: target, type: creating.kind });
        const parent = creating.parent, kind = creating.kind;
        setCreating(null);
        await fetchDir(parent);
        if (parent) fetchDir("").catch(() => {
        });
        onMutated({ kind: "create", path: target, type: kind });
        if (kind === "file") onOpen(target);
        else revealAncestors(target, true);
      } catch (e) {
        setError(sdk.errorText(e));
      } finally {
        setBusy(false);
      }
    };
    const startRename = (path, type) => {
      setError("");
      setCreating(null);
      setRenaming({ path, type, name: baseName(path) });
    };
    const commitRename = async () => {
      if (!renaming || busy) return;
      const nextName = renaming.name.trim();
      const oldName = baseName(renaming.path);
      if (!nextName || nextName === oldName || nextName.includes("/") || nextName.includes("\\")) {
        setRenaming(null);
        return;
      }
      const parent = dirName(renaming.path);
      const target = parent ? `${parent}/${nextName}` : nextName;
      setBusy(true);
      setError("");
      try {
        await api.post("rename", { ...root, path: renaming.path, target });
        const from = renaming.path, wasDir = renaming.type === "dir";
        setRenaming(null);
        if (wasDir) {
          setExpanded((prev) => {
            const next = /* @__PURE__ */ new Set();
            prev.forEach((p) => {
              if (p === from) next.add(target);
              else if (p.startsWith(from + "/")) next.add(target + p.slice(from.length));
              else next.add(p);
            });
            return next;
          });
          if (selectedDir === from) setSelectedDir(target);
        }
        await fetchDir(parent);
        if (parent) fetchDir("").catch(() => {
        });
        onMutated({ kind: "rename", from, to: target });
      } catch (e) {
        setError(sdk.errorText(e));
      } finally {
        setBusy(false);
      }
    };
    const removeEntry = async (path, type) => {
      if (busy) return;
      const msg = type === "dir" ? sdk.T(`确定删除文件夹「${path}」及其全部内容？此操作不可撤销。`, `Delete folder "${path}" and all its contents? This cannot be undone.`) : sdk.T(`确定删除文件「${path}」？此操作不可撤销。`, `Delete file "${path}"? This cannot be undone.`);
      if (!window.confirm(msg)) return;
      setBusy(true);
      setError("");
      try {
        await api.post("delete", { ...root, path });
        const parent = dirName(path);
        if (type === "dir") {
          setExpanded((prev) => {
            const next = /* @__PURE__ */ new Set();
            prev.forEach((p) => {
              if (p !== path && !p.startsWith(path + "/")) next.add(p);
            });
            return next;
          });
          if (selectedDir === path || selectedDir.startsWith(path + "/")) setSelectedDir(parent);
        }
        await fetchDir(parent);
        if (parent) fetchDir("").catch(() => {
        });
        onMutated({ kind: "delete", path });
      } catch (e) {
        setError(sdk.errorText(e));
      } finally {
        setBusy(false);
      }
    };
    const sortEntries = (list) => {
      const visible = showHidden ? list : list.filter((e) => !e.name.startsWith("."));
      return visible.slice().sort((a, b) => {
        if (a.type !== b.type) return a.type === "dir" ? -1 : 1;
        if (sort === "mtime") return (b.mtime || 0) - (a.mtime || 0) || a.name.localeCompare(b.name);
        if (sort === "size") return (b.size || 0) - (a.size || 0) || a.name.localeCompare(b.name);
        return a.name.toLowerCase().localeCompare(b.name.toLowerCase());
      });
    };
    const renderCreateRow = (parent, depth) => {
      if (!creating || creating.parent !== parent) return null;
      return /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sb-inline", style: { paddingLeft: 8 + depth * 14 }, children: [
        /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sb-twist" }),
        creating.kind === "dir" ? /* @__PURE__ */ jsxRuntime.jsx(sdk.Icon, { name: "folder-plus" }) : /* @__PURE__ */ jsxRuntime.jsx(FileGlyph, { name: creating.name || "file.txt" }),
        /* @__PURE__ */ jsxRuntime.jsx(
          "input",
          {
            type: "text",
            className: "gah-sb-input",
            autoFocus: true,
            disabled: busy,
            value: creating.name,
            placeholder: creating.kind === "dir" ? sdk.T("新文件夹名…", "New folder name…") : sdk.T("新文件名…", "New file name…"),
            "aria-label": creating.kind === "dir" ? sdk.T("新建文件夹", "New folder") : sdk.T("新建文件", "New file"),
            onChange: (e) => setCreating({ ...creating, name: e.target.value }),
            onKeyDown: (e) => {
              if (e.key === "Enter") {
                e.preventDefault();
                void commitCreate();
              } else if (e.key === "Escape") {
                e.preventDefault();
                setCreating(null);
              }
            },
            onBlur: () => {
              if (!busy) setCreating(null);
            }
          }
        )
      ] }, "__create__");
    };
    const rows = (path, depth) => {
      const tree2 = dirs[path];
      if (!tree2) return [/* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sb-note", style: { paddingLeft: 12 + depth * 14 }, children: sdk.T("加载中…", "Loading…") }, path + "/…")];
      const out = [];
      const createNode = renderCreateRow(path, depth);
      if (createNode) out.push(createNode);
      const items = sortEntries(tree2.entries);
      for (const entry of items) {
        const full = path ? `${path}/${entry.name}` : entry.name;
        const isDir = entry.type === "dir", isOpen = isDir && expanded.has(full);
        const isRenaming = (renaming == null ? void 0 : renaming.path) === full;
        const abs = absPath(tree2.root, full);
        const subMeta = !isDir ? sort === "mtime" ? fmtAge(entry.mtime) : sort === "size" ? fmtSize(entry.size) : "" : sort === "mtime" ? fmtAge(entry.mtime) : "";
        if (isRenaming) {
          out.push(/* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sb-inline", style: { paddingLeft: 8 + depth * 14 }, children: [
            /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sb-twist", children: isDir ? "›" : "" }),
            isDir ? /* @__PURE__ */ jsxRuntime.jsx(sdk.Icon, { name: isOpen ? "folder-open" : "folder" }) : /* @__PURE__ */ jsxRuntime.jsx(FileGlyph, { name: renaming.name || entry.name }),
            /* @__PURE__ */ jsxRuntime.jsx(
              "input",
              {
                type: "text",
                className: "gah-sb-input",
                autoFocus: true,
                disabled: busy,
                value: renaming.name,
                "aria-label": sdk.T("重命名", "Rename"),
                ref: (el) => {
                  if (!el || el.dataset.sel) return;
                  el.dataset.sel = "1";
                  const dot = !isDir ? el.value.lastIndexOf(".") : -1;
                  el.setSelectionRange(0, dot > 0 ? dot : el.value.length);
                },
                onChange: (e) => setRenaming({ ...renaming, name: e.target.value }),
                onKeyDown: (e) => {
                  if (e.key === "Enter") {
                    e.preventDefault();
                    void commitRename();
                  } else if (e.key === "Escape") {
                    e.preventDefault();
                    setRenaming(null);
                  }
                },
                onBlur: () => {
                  if (!busy) setRenaming(null);
                }
              }
            )
          ] }, full));
        } else {
          out.push(/* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sb-item" + (!isDir && full === active ? " on" : isDir && full === selectedDir ? " sel" : ""), children: [
            /* @__PURE__ */ jsxRuntime.jsxs(
              "button",
              {
                type: "button",
                title: full,
                className: "gah-sb-row" + statusClass(entry.status) + (!isDir && full === active ? " on" : ""),
                style: { paddingLeft: 8 + depth * 14 },
                "aria-expanded": isDir ? isOpen : void 0,
                onClick: () => isDir ? toggle(full) : (setSelectedDir(dirName(full)), onOpen(full)),
                onDoubleClick: () => {
                  if (!isDir) onPopout(abs, full);
                },
                onContextMenu: (event) => fileMenu(event, tree2.root, full),
                children: [
                  /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sb-twist" + (isOpen ? " open" : ""), children: isDir ? "›" : "" }),
                  isDir ? /* @__PURE__ */ jsxRuntime.jsx(sdk.Icon, { name: isOpen ? "folder-open" : "folder" }) : /* @__PURE__ */ jsxRuntime.jsx(FileGlyph, { name: entry.name }),
                  /* @__PURE__ */ jsxRuntime.jsx("span", { className: "name", children: entry.name }),
                  subMeta ? /* @__PURE__ */ jsxRuntime.jsx("span", { className: "sub", children: subMeta }) : null,
                  /* @__PURE__ */ jsxRuntime.jsx(Badge, { code: entry.status })
                ]
              }
            ),
            /* @__PURE__ */ jsxRuntime.jsxs("span", { className: "gah-sb-acts", children: [
              isDir ? /* @__PURE__ */ jsxRuntime.jsxs(jsxRuntime.Fragment, { children: [
                /* @__PURE__ */ jsxRuntime.jsx(
                  "button",
                  {
                    type: "button",
                    className: "gah-sb-act",
                    "aria-label": sdk.T("新建文件", "New file"),
                    title: sdk.T("在此目录新建文件", "New file here"),
                    onClick: (e) => {
                      e.stopPropagation();
                      startCreate(full, "file");
                    },
                    children: /* @__PURE__ */ jsxRuntime.jsx(sdk.Icon, { name: "plus" })
                  }
                ),
                /* @__PURE__ */ jsxRuntime.jsx(
                  "button",
                  {
                    type: "button",
                    className: "gah-sb-act",
                    "aria-label": sdk.T("新建文件夹", "New folder"),
                    title: sdk.T("在此目录新建文件夹", "New folder here"),
                    onClick: (e) => {
                      e.stopPropagation();
                      startCreate(full, "dir");
                    },
                    children: /* @__PURE__ */ jsxRuntime.jsx(sdk.Icon, { name: "folder-plus" })
                  }
                )
              ] }) : /* @__PURE__ */ jsxRuntime.jsx(
                "button",
                {
                  type: "button",
                  className: "gah-sb-act" + (copiedKey === full ? " on" : ""),
                  "aria-label": sdk.T("复制路径", "Copy path"),
                  title: copiedKey === full ? sdk.T("已复制路径", "Path copied") : sdk.T("复制路径", "Copy path"),
                  onClick: (e) => {
                    e.stopPropagation();
                    copyAbs(full, abs);
                  },
                  children: /* @__PURE__ */ jsxRuntime.jsx(sdk.Icon, { name: copiedKey === full ? "check" : "copy" })
                }
              ),
              /* @__PURE__ */ jsxRuntime.jsx(
                "button",
                {
                  type: "button",
                  className: "gah-sb-act",
                  "aria-label": sdk.T("重命名", "Rename"),
                  title: sdk.T("重命名", "Rename"),
                  onClick: (e) => {
                    e.stopPropagation();
                    startRename(full, entry.type);
                  },
                  children: /* @__PURE__ */ jsxRuntime.jsx(sdk.Icon, { name: "pencil" })
                }
              ),
              /* @__PURE__ */ jsxRuntime.jsx(
                "button",
                {
                  type: "button",
                  className: "gah-sb-act danger",
                  "aria-label": sdk.T("删除", "Delete"),
                  title: sdk.T("删除", "Delete"),
                  onClick: (e) => {
                    e.stopPropagation();
                    void removeEntry(full, entry.type);
                  },
                  children: /* @__PURE__ */ jsxRuntime.jsx(sdk.Icon, { name: "trash" })
                }
              )
            ] })
          ] }, full));
        }
        if (isOpen) out.push(...rows(full, depth + 1));
      }
      if (tree2.truncated) out.push(/* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sb-note", style: { paddingLeft: 12 + depth * 14 }, children: sdk.T("目录过大，仅显示前 2000 项", "Large directory: first 2000 entries shown") }, path + "/+"));
      if (!items.length && !createNode) out.push(/* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sb-note", style: { paddingLeft: 12 + depth * 14 }, children: sdk.T("空目录", "Empty") }, path + "/0"));
      return out;
    };
    const tree = dirs[""];
    const hits = found ? found.entries || found.files.map((p) => ({ path: p, type: "file" })) : [];
    const sortLabel = sort === "mtime" ? sdk.T("时间", "Time") : sort === "size" ? sdk.T("大小", "Size") : sdk.T("名称", "Name");
    const sortTip = sort === "mtime" ? sdk.T("排序：最近修改（点击切换）", "Sort: newest modified (click to cycle)") : sort === "size" ? sdk.T("排序：文件大小（点击切换）", "Sort: largest first (click to cycle)") : sdk.T("排序：名称（点击切换）", "Sort: name A-Z (click to cycle)");
    const targetDir = selectedDir && dirs[selectedDir] ? selectedDir : "";
    return /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sb-pane", children: [
      /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sb-search", children: [
        /* @__PURE__ */ jsxRuntime.jsx(
          "input",
          {
            type: "search",
            value: query,
            placeholder: sdk.T("搜索文件或目录…", "Search files or folders…"),
            "aria-label": sdk.T("搜索文件", "Search files"),
            onChange: (event) => setQuery(event.target.value),
            onKeyDown: (event) => {
              if (event.key === "Escape" && query) {
                event.stopPropagation();
                setQuery("");
                setFound(null);
              }
            }
          }
        ),
        found ? /* @__PURE__ */ jsxRuntime.jsxs("span", { className: "gah-sb-hits", children: [
          hits.length,
          found.truncated ? "+" : ""
        ] }) : null,
        query ? /* @__PURE__ */ jsxRuntime.jsx(
          "button",
          {
            type: "button",
            className: "gah-sb-clear",
            "aria-label": sdk.T("清空搜索", "Clear search"),
            onClick: () => {
              setQuery("");
              setFound(null);
            },
            children: "×"
          }
        ) : null
      ] }),
      /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sb-tools", children: [
        tree ? /* @__PURE__ */ jsxRuntime.jsx(
          "button",
          {
            type: "button",
            className: "gah-sb-root-btn" + (copiedKey === "__root__" ? " copied" : ""),
            title: copiedKey === "__root__" ? sdk.T("已复制目录路径", "Root path copied") : tree.root + " · " + sdk.T("点击复制路径", "Click to copy path"),
            onClick: () => copyAbs("__root__", tree.root),
            onContextMenu: (event) => fileMenu(event, tree.root, ""),
            children: tree.root
          }
        ) : /* @__PURE__ */ jsxRuntime.jsx("span", { className: "spacer" }),
        /* @__PURE__ */ jsxRuntime.jsx(
          "button",
          {
            type: "button",
            className: "gah-sb-tbtn gah-sb-new-file",
            "aria-label": sdk.T("新建文件", "New file"),
            title: targetDir ? sdk.T(`在 ${targetDir} 新建文件`, `New file in ${targetDir}`) : sdk.T("新建文件", "New file"),
            onClick: () => startCreate(targetDir, "file"),
            children: /* @__PURE__ */ jsxRuntime.jsx(sdk.Icon, { name: "plus" })
          }
        ),
        /* @__PURE__ */ jsxRuntime.jsx(
          "button",
          {
            type: "button",
            className: "gah-sb-tbtn gah-sb-new-dir",
            "aria-label": sdk.T("新建文件夹", "New folder"),
            title: targetDir ? sdk.T(`在 ${targetDir} 新建文件夹`, `New folder in ${targetDir}`) : sdk.T("新建文件夹", "New folder"),
            onClick: () => startCreate(targetDir, "dir"),
            children: /* @__PURE__ */ jsxRuntime.jsx(sdk.Icon, { name: "folder-plus" })
          }
        ),
        /* @__PURE__ */ jsxRuntime.jsx(
          "button",
          {
            type: "button",
            className: "gah-sb-tbtn text gah-sb-sort" + (sort !== "name" ? " on" : ""),
            title: sortTip,
            onClick: cycleSort,
            children: sortLabel
          }
        ),
        /* @__PURE__ */ jsxRuntime.jsx(
          "button",
          {
            type: "button",
            className: "gah-sb-tbtn text gah-sb-hidden" + (showHidden ? " on" : ""),
            "aria-pressed": showHidden,
            title: showHidden ? sdk.T("已显示隐藏文件 (.*)", "Showing hidden files (.*)") : sdk.T("已隐藏 . 开头文件", "Hidden dotfiles filtered"),
            onClick: () => setShowHidden((v) => !v),
            children: ".*"
          }
        ),
        /* @__PURE__ */ jsxRuntime.jsx(
          "button",
          {
            type: "button",
            className: "gah-sb-tbtn text gah-sb-collapse",
            disabled: expanded.size === 0,
            "aria-label": sdk.T("全部收起", "Collapse all folders"),
            title: sdk.T("全部收起", "Collapse all folders"),
            onClick: collapseAll,
            children: "⊟"
          }
        )
      ] }),
      error ? /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sb-error", children: error }) : null,
      /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sb-list", children: found ? /* @__PURE__ */ jsxRuntime.jsxs(jsxRuntime.Fragment, { children: [
        hits.map((hit) => {
          const isDir = hit.type === "dir";
          return /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sb-item" + (!isDir && hit.path === active ? " on" : ""), children: [
            /* @__PURE__ */ jsxRuntime.jsxs(
              "button",
              {
                type: "button",
                title: hit.path,
                className: "gah-sb-row hit" + (!isDir && hit.path === active ? " on" : ""),
                onClick: () => {
                  if (isDir) {
                    setQuery("");
                    setFound(null);
                    setSelectedDir(hit.path);
                    revealAncestors(hit.path, true);
                  } else {
                    onOpen(hit.path);
                    revealAncestors(hit.path, false);
                  }
                },
                onDoubleClick: () => {
                  if (!isDir && tree) onPopout(absPath(tree.root, hit.path), hit.path);
                },
                onContextMenu: (event) => fileMenu(event, tree == null ? void 0 : tree.root, hit.path),
                children: [
                  isDir ? /* @__PURE__ */ jsxRuntime.jsx(sdk.Icon, { name: "folder" }) : /* @__PURE__ */ jsxRuntime.jsx(FileGlyph, { name: baseName(hit.path) }),
                  /* @__PURE__ */ jsxRuntime.jsx("span", { className: "name", children: baseName(hit.path) }),
                  /* @__PURE__ */ jsxRuntime.jsx("span", { className: "dir", children: dirName(hit.path) })
                ]
              }
            ),
            tree ? /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sb-acts", children: /* @__PURE__ */ jsxRuntime.jsx(
              "button",
              {
                type: "button",
                className: "gah-sb-act" + (copiedKey === hit.path ? " on" : ""),
                "aria-label": sdk.T("复制路径", "Copy path"),
                title: sdk.T("复制路径", "Copy path"),
                onClick: (e) => {
                  e.stopPropagation();
                  copyAbs(hit.path, absPath(tree.root, hit.path));
                },
                children: /* @__PURE__ */ jsxRuntime.jsx(sdk.Icon, { name: copiedKey === hit.path ? "check" : "copy" })
              }
            ) }) : null
          ] }, hit.path);
        }),
        !hits.length ? /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sb-note", children: sdk.T("没有匹配的文件", "No matching files") }) : null,
        found.truncated ? /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sb-note", children: sdk.T("结果已截断，请缩小范围", "Results truncated; refine the search") }) : null
      ] }) : error && !tree ? null : rows("", 0) })
    ] });
  }
  function Changes({ api, root, tick, active, onOpen, onOpenFile, onOpenDir }) {
    const [data, setData] = react.useState(null);
    const [error, setError] = react.useState("");
    react.useEffect(() => {
      let stale = false;
      setError("");
      api.get("git?" + qs(root)).then((result) => {
        if (!stale) setData(result);
      }).catch((e) => {
        if (!stale) {
          setData(null);
          setError(sdk.errorText(e));
        }
      });
      return () => {
        stale = true;
      };
    }, [api, root, tick]);
    return /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sb-pane", children: [
      (data == null ? void 0 : data.git) ? /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sb-root", children: [
        /* @__PURE__ */ jsxRuntime.jsx("b", { children: data.branch || "HEAD" }),
        " · ",
        sdk.T(`${data.files.length} 处变更`, `${data.files.length} changed`)
      ] }) : null,
      error ? /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sb-error", children: error }) : null,
      /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sb-list", children: [
        data && !data.git ? /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sb-note", children: sdk.T("当前工作区不是 Git 仓库", "This workspace is not a Git repository") }) : null,
        (data == null ? void 0 : data.git) && !data.files.length ? /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sb-note", children: sdk.T("工作区干净，没有变更", "Working tree clean") }) : null,
        data == null ? void 0 : data.files.map((file) => {
          const isDir = file.path.endsWith("/");
          return /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sb-item" + (file.path === active ? " on" : ""), children: [
            /* @__PURE__ */ jsxRuntime.jsxs(
              "button",
              {
                type: "button",
                title: file.path,
                className: "gah-sb-row hit" + statusClass(file.status) + (file.path === active ? " on" : ""),
                onClick: () => isDir ? onOpenDir(file.path.replace(/\/+$/, "")) : onOpen(file.path),
                onContextMenu: (event) => fileMenu(event, data == null ? void 0 : data.root, file.path),
                children: [
                  isDir ? /* @__PURE__ */ jsxRuntime.jsx(sdk.Icon, { name: "folder" }) : /* @__PURE__ */ jsxRuntime.jsx(FileGlyph, { name: baseName(file.path) }),
                  /* @__PURE__ */ jsxRuntime.jsx("span", { className: "name", children: baseName(file.path) + (isDir ? "/" : "") }),
                  /* @__PURE__ */ jsxRuntime.jsx("span", { className: "dir", children: dirName(file.path) }),
                  /* @__PURE__ */ jsxRuntime.jsx(Badge, { code: file.status })
                ]
              }
            ),
            !isDir && file.status !== "D" ? /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-sb-acts", children: /* @__PURE__ */ jsxRuntime.jsx(
              "button",
              {
                type: "button",
                className: "gah-sb-act",
                "aria-label": sdk.T("查看文件", "View file"),
                title: sdk.T("查看 / 编辑文件", "View / edit file"),
                onClick: (e) => {
                  e.stopPropagation();
                  onOpenFile(file.path);
                },
                children: /* @__PURE__ */ jsxRuntime.jsx(sdk.Icon, { name: "pen" })
              }
            ) }) : null
          ] }, file.path);
        })
      ] })
    ] });
  }
  function Markdown({ text, baseDir }) {
    const ref = react.useRef(null);
    react.useEffect(() => {
      const node = ref.current;
      if (!node) return;
      const output = hostOutput();
      if (output == null ? void 0 : output.setMarkdown) output.setMarkdown(node, text, false, baseDir ? { baseDir } : void 0);
      else node.textContent = text;
    }, [text, baseDir]);
    return /* @__PURE__ */ jsxRuntime.jsx("div", { ref, className: "gah-sb-md md" });
  }
  const OOXML = /\.(docx|docm|dotx|dotm|xlsx|xlsm|xltx|xltm|pptx|pptm|ppsx|potx)$/i;
  const PAGE_SANDBOX = "allow-scripts allow-forms allow-modals allow-popups allow-downloads";
  function HtmlPreview({ api, root, data, reloadKey, onSiteUrl }) {
    const [url, setUrl] = react.useState(null);
    const [failed, setFailed] = react.useState(false);
    react.useEffect(() => {
      let stale = false;
      setUrl(null);
      setFailed(false);
      onSiteUrl == null ? void 0 : onSiteUrl("");
      api.get("site?" + qs({ ...root, path: data.path })).then((result) => {
        if (!stale) {
          setUrl(result.url);
          onSiteUrl == null ? void 0 : onSiteUrl(result.url);
        }
      }).catch(() => {
        if (!stale) {
          setFailed(true);
          onSiteUrl == null ? void 0 : onSiteUrl("");
        }
      });
      return () => {
        stale = true;
      };
    }, [api, root, data.path, data.mtime, onSiteUrl]);
    if (failed) return /* @__PURE__ */ jsxRuntime.jsx("iframe", { className: "gah-sb-frame", sandbox: PAGE_SANDBOX, srcDoc: data.text, title: baseName(data.path) }, reloadKey);
    if (!url) return /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sb-note", children: sdk.T("加载中…", "Loading…") });
    const src = reloadKey ? url + (url.includes("?") ? "&" : "?") + "_r=" + reloadKey : url;
    return /* @__PURE__ */ jsxRuntime.jsx("iframe", { className: "gah-sb-frame", sandbox: PAGE_SANDBOX, src, title: baseName(data.path) }, data.mtime + ":" + reloadKey);
  }
  function OfficeView({ api, root, data, pdf }) {
    const [out, setOut] = react.useState(null);
    const [error, setError] = react.useState("");
    const native = OOXML.test(data.path);
    const wantPdf = pdf || !native;
    react.useEffect(() => {
      let stale = false;
      setOut(null);
      setError("");
      if (wantPdf && !data.convert) return;
      api.get("office?" + qs({ ...root, path: data.path, mode: wantPdf ? "pdf" : "html" })).then((result) => {
        if (!stale) setOut(result);
      }).catch((e) => {
        if (!stale) setError(sdk.errorText(e));
      });
      return () => {
        stale = true;
      };
    }, [api, root, data.path, data.mtime, data.convert, wantPdf]);
    if (wantPdf && !data.convert) return /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sb-note", children: sdk.T("预览此格式需要安装 LibreOffice", "Previewing this format requires LibreOffice") });
    if (error) return /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sb-error", children: error });
    if (!out) return /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sb-note", children: wantPdf ? sdk.T("正在转换为 PDF…", "Converting to PDF…") : sdk.T("加载中…", "Loading…") });
    return out.kind === "pdf" ? /* @__PURE__ */ jsxRuntime.jsx("iframe", { className: "gah-sb-frame", src: api.fileURL(out.abs), title: baseName(data.path) }, out.abs) : /* @__PURE__ */ jsxRuntime.jsx("iframe", { className: "gah-sb-frame", sandbox: "", srcDoc: out.html, title: baseName(data.path) });
  }
  function CodeView({ text, wrap }) {
    const lines = react.useMemo(() => {
      const normalized = text.endsWith("\n") ? text.slice(0, -1) : text;
      return normalized ? normalized.split("\n") : [""];
    }, [text]);
    if (lines.length > LINE_NUM_LIMIT) {
      return /* @__PURE__ */ jsxRuntime.jsx("pre", { className: "gah-sb-code" + (wrap ? " gah-sb-wrap" : ""), children: text });
    }
    return /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sb-code-scroll" + (wrap ? " gah-sb-wrap" : ""), children: /* @__PURE__ */ jsxRuntime.jsx("table", { className: "gah-sb-code-tbl", children: /* @__PURE__ */ jsxRuntime.jsx("tbody", { children: lines.map((line, i) => /* @__PURE__ */ jsxRuntime.jsxs("tr", { children: [
      /* @__PURE__ */ jsxRuntime.jsx("td", { className: "ln", "data-n": i + 1 }),
      /* @__PURE__ */ jsxRuntime.jsx("td", { className: "tx", children: line || "\n" })
    ] }, i)) }) }) });
  }
  function FileView({ api, root, path, tick, leaveGuard, expanded, onToggleExpand, onClose }) {
    var _a;
    const [data, setData] = react.useState(null);
    const [error, setError] = react.useState("");
    const [draft, setDraft] = react.useState(null);
    const [saving, setSaving] = react.useState(false);
    const [raw, setRaw] = react.useState(false);
    const [asPdf, setAsPdf] = react.useState(false);
    const [wrap, setWrap] = react.useState(() => load(K_WRAP) !== "0");
    const [imgDims, setImgDims] = react.useState(null);
    const [copied, setCopied] = react.useState("");
    const [htmlSiteUrl, setHtmlSiteUrl] = react.useState("");
    const [htmlReload, setHtmlReload] = react.useState(0);
    const imgRef = react.useRef(null);
    const copyTimer = react.useRef(null);
    const editing = react.useRef(false);
    editing.current = draft !== null;
    const dirty = draft !== null && data !== null && draft !== data.text;
    const canLeave = react.useCallback(() => !saving && (!dirty || window.confirm(sdk.T("放弃未保存的修改？", "Discard unsaved changes?"))), [dirty, saving]);
    react.useEffect(() => {
      leaveGuard.current = canLeave;
      return () => {
        if (leaveGuard.current === canLeave) leaveGuard.current = null;
      };
    }, [leaveGuard, canLeave]);
    react.useEffect(() => () => {
      if (copyTimer.current !== null) window.clearTimeout(copyTimer.current);
    }, []);
    react.useEffect(() => {
      store(K_WRAP, wrap ? "1" : "0");
    }, [wrap]);
    react.useEffect(() => {
      setData(null);
      setDraft(null);
      setRaw(false);
      setAsPdf(false);
      setImgDims(null);
      setCopied("");
      setHtmlSiteUrl("");
      setHtmlReload(0);
    }, [root, path]);
    react.useEffect(() => {
      if (editing.current) return;
      let stale = false;
      setError("");
      api.get("file?" + qs({ ...root, path })).then((result) => {
        if (!stale && !editing.current) setData(result);
      }).catch((e) => {
        if (!stale) setError(sdk.errorText(e));
      });
      return () => {
        stale = true;
      };
    }, [api, root, path, tick]);
    const flashCopied = (kind) => {
      setCopied(kind);
      if (copyTimer.current !== null) window.clearTimeout(copyTimer.current);
      copyTimer.current = window.setTimeout(() => setCopied(""), 1800);
    };
    const copyFileContent = async () => {
      if (!data || data.kind !== "text") return;
      try {
        await copyTextSafe(data.text);
        flashCopied("content");
      } catch {
      }
    };
    const copyImageFile = async () => {
      var _a2;
      const fn = (_a2 = hostOutput()) == null ? void 0 : _a2.copyImage;
      if (!fn || !data || data.kind !== "image") return;
      try {
        await fn(imgRef.current && imgRef.current.complete && imgRef.current.naturalWidth ? imgRef.current : api.fileURL(data.abs));
        flashCopied("image");
      } catch {
      }
    };
    const copyFilePath = async () => {
      if (!(data == null ? void 0 : data.abs)) return;
      try {
        await copyTextSafe(data.abs);
        flashCopied("path");
      } catch {
      }
    };
    const openLightbox = () => {
      var _a2, _b;
      if (!data || data.kind !== "image") return;
      (_b = (_a2 = hostFiles()) == null ? void 0 : _a2.preview) == null ? void 0 : _b.call(_a2, api.fileURL(data.abs), baseName(path), data.abs, "image");
    };
    const openDocPopout = () => {
      var _a2, _b;
      if (!data || !(isHtml(path) || isMarkdown(path))) return;
      (_b = (_a2 = hostFiles()) == null ? void 0 : _a2.previewDoc) == null ? void 0 : _b.call(_a2, data.abs, { source: raw });
    };
    const openDesktopMenu = () => {
      var _a2;
      const menu = (_a2 = desktopApi()) == null ? void 0 : _a2.fileMenu;
      if (!menu || !(data == null ? void 0 : data.abs)) return;
      menu(data.abs).catch(() => {
      });
    };
    const save = () => {
      if (!data || draft === null || saving) return;
      setSaving(true);
      setError("");
      api.post("file", { ...root, path, text: draft, mtime: data.mtime, eol: data.eol, bom: data.bom }).then((result) => {
        setData({ ...data, text: draft, mtime: result.mtime, size: result.size });
        setDraft(null);
      }).catch((e) => setError(sdk.errorText(e))).finally(() => setSaving(false));
    };
    const leave = (then) => {
      if (canLeave()) then();
    };
    const markdown = isMarkdown(path) && !raw;
    const html = isHtml(path) && !raw;
    const media = data ? api.fileURL(data.abs) : "";
    const downloadHref = data ? api.fileURL(data.abs, { download: true }) : "";
    const editable = (data == null ? void 0 : data.kind) === "text" && !data.truncated;
    const hasDesktopMenu = Boolean((_a = desktopApi()) == null ? void 0 : _a.fileMenu);
    const lineCount = react.useMemo(() => {
      if (!data || data.kind !== "text") return 0;
      const body = data.text.endsWith("\n") ? data.text.slice(0, -1) : data.text;
      return body ? body.split("\n").length : 0;
    }, [data]);
    const metaText = data ? data.kind === "image" && imgDims ? `${imgDims.w}×${imgDims.h} · ${fmtSize(data.size)}` : data.kind === "text" && lineCount ? `${sdk.T(`${lineCount} 行`, `${lineCount} lines`)} · ${fmtSize(data.size)}` : fmtSize(data.size) : "";
    return /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sb-view", children: [
      /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sb-vhead", children: [
        /* @__PURE__ */ jsxRuntime.jsxs(
          "button",
          {
            type: "button",
            className: "gah-sb-vname" + (copied === "path" ? " copied" : ""),
            title: copied === "path" ? sdk.T("已复制路径", "Path copied") : ((data == null ? void 0 : data.abs) || path) + " · " + sdk.T("点击复制路径", "Click to copy path"),
            onClick: () => {
              void copyFilePath();
            },
            children: [
              baseName(path),
              dirty ? " ●" : ""
            ]
          }
        ),
        metaText ? /* @__PURE__ */ jsxRuntime.jsx("span", { className: "meta", children: metaText }) : null,
        /* @__PURE__ */ jsxRuntime.jsx("span", { className: "spacer" }),
        (data == null ? void 0 : data.kind) === "text" && (draft !== null || !(markdown || html)) ? /* @__PURE__ */ jsxRuntime.jsx(
          "button",
          {
            type: "button",
            className: "gah-sb-btn" + (wrap ? " on" : ""),
            "aria-pressed": wrap,
            title: sdk.T("自动换行", "Word wrap"),
            onClick: () => setWrap((value) => !value),
            children: sdk.T("自动换行", "Word wrap")
          }
        ) : null,
        draft === null && (data == null ? void 0 : data.kind) === "text" && (isMarkdown(path) || isHtml(path)) ? /* @__PURE__ */ jsxRuntime.jsxs(jsxRuntime.Fragment, { children: [
          /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", className: "gah-sb-btn", onClick: () => setRaw(!raw), children: raw ? sdk.T("预览", "Preview") : sdk.T("源码", "Source") }),
          /* @__PURE__ */ jsxRuntime.jsx(
            "button",
            {
              type: "button",
              className: "gah-sb-btn gah-sb-popout",
              title: sdk.T("在大窗口弹窗中阅读 / 预览", "Open in spacious modal viewer"),
              onClick: openDocPopout,
              children: sdk.T("大窗预览", "Pop out")
            }
          )
        ] }) : null,
        draft === null && (data == null ? void 0 : data.kind) === "text" && html ? /* @__PURE__ */ jsxRuntime.jsxs(jsxRuntime.Fragment, { children: [
          /* @__PURE__ */ jsxRuntime.jsx(
            "button",
            {
              type: "button",
              className: "gah-icon-btn gah-sb-html-reload",
              "aria-label": sdk.T("刷新预览", "Reload preview"),
              title: sdk.T("刷新预览", "Reload preview"),
              onClick: () => setHtmlReload((n) => n + 1),
              children: /* @__PURE__ */ jsxRuntime.jsx(sdk.Icon, { name: "refresh" })
            }
          ),
          htmlSiteUrl ? /* @__PURE__ */ jsxRuntime.jsx(
            "a",
            {
              className: "gah-icon-btn gah-sb-html-open",
              href: htmlSiteUrl,
              target: "_blank",
              rel: "noopener noreferrer",
              "aria-label": sdk.T("在新窗口打开渲染页", "Open rendered page in new window"),
              title: sdk.T("在新窗口打开渲染页", "Open rendered page in new window"),
              children: /* @__PURE__ */ jsxRuntime.jsx(sdk.Icon, { name: "external" })
            }
          ) : null
        ] }) : null,
        (data == null ? void 0 : data.kind) === "office" && data.convert && OOXML.test(path) ? /* @__PURE__ */ jsxRuntime.jsx(
          "button",
          {
            type: "button",
            className: "gah-sb-btn" + (asPdf ? " on" : ""),
            "aria-pressed": asPdf,
            title: sdk.T("用 LibreOffice 转换，版式更准确", "Convert with LibreOffice for accurate layout"),
            onClick: () => setAsPdf((value) => !value),
            children: "PDF"
          }
        ) : null,
        draft === null && (data == null ? void 0 : data.kind) === "text" ? /* @__PURE__ */ jsxRuntime.jsx(
          "button",
          {
            type: "button",
            className: "gah-icon-btn" + (copied === "content" ? " on" : ""),
            "aria-label": sdk.T("复制内容", "Copy content"),
            title: copied === "content" ? sdk.T("已复制", "Copied") : sdk.T("复制内容", "Copy content"),
            onClick: () => {
              void copyFileContent();
            },
            children: /* @__PURE__ */ jsxRuntime.jsx(sdk.Icon, { name: copied === "content" ? "check" : "copy" })
          }
        ) : null,
        (data == null ? void 0 : data.kind) === "image" ? /* @__PURE__ */ jsxRuntime.jsxs(jsxRuntime.Fragment, { children: [
          /* @__PURE__ */ jsxRuntime.jsx(
            "button",
            {
              type: "button",
              className: "gah-icon-btn gah-sb-copy-img" + (copied === "image" ? " on" : ""),
              "aria-label": sdk.T("复制图片", "Copy image"),
              title: copied === "image" ? sdk.T("已复制图片", "Image copied") : sdk.T("复制图片", "Copy image"),
              onClick: () => {
                void copyImageFile();
              },
              children: /* @__PURE__ */ jsxRuntime.jsx(sdk.Icon, { name: copied === "image" ? "check" : "copy" })
            }
          ),
          /* @__PURE__ */ jsxRuntime.jsx(
            "button",
            {
              type: "button",
              className: "gah-icon-btn gah-sb-zoom-img",
              "aria-label": sdk.T("大图预览", "Preview full size"),
              title: sdk.T("大图预览", "Preview full size"),
              onClick: openLightbox,
              children: /* @__PURE__ */ jsxRuntime.jsx(sdk.Icon, { name: "external" })
            }
          )
        ] }) : null,
        data && draft === null ? /* @__PURE__ */ jsxRuntime.jsx(
          "a",
          {
            className: "gah-icon-btn gah-sb-download",
            href: downloadHref,
            download: baseName(path),
            "aria-label": sdk.T("下载", "Download"),
            title: sdk.T("下载", "Download"),
            children: /* @__PURE__ */ jsxRuntime.jsx(sdk.Icon, { name: "download" })
          }
        ) : null,
        data && draft === null && hasDesktopMenu ? /* @__PURE__ */ jsxRuntime.jsx(
          "button",
          {
            type: "button",
            className: "gah-icon-btn gah-sb-fmenu",
            "aria-label": sdk.T("文件操作", "File actions"),
            title: sdk.T("在文件夹中显示 / 打开 / 复制路径", "Show in folder / Open / Copy path"),
            onClick: openDesktopMenu,
            children: /* @__PURE__ */ jsxRuntime.jsx(sdk.Icon, { name: "folder-open" })
          }
        ) : null,
        draft === null && editable ? /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", className: "gah-sb-btn", onClick: () => setDraft(data.text), children: sdk.T("编辑", "Edit") }) : null,
        draft !== null ? /* @__PURE__ */ jsxRuntime.jsxs(jsxRuntime.Fragment, { children: [
          /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", className: "gah-sb-btn", disabled: saving, onClick: () => leave(() => setDraft(null)), children: sdk.T("取消", "Cancel") }),
          /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", className: "gah-sb-btn primary", disabled: saving || !dirty, onClick: save, children: saving ? sdk.T("保存中…", "Saving…") : sdk.T("保存", "Save") })
        ] }) : null,
        /* @__PURE__ */ jsxRuntime.jsx(
          "button",
          {
            type: "button",
            className: "gah-icon-btn gah-sb-expand" + (expanded ? " on" : ""),
            "aria-pressed": expanded,
            "aria-label": expanded ? sdk.T("恢复分栏", "Restore split view") : sdk.T("全高查看", "Expand viewer"),
            title: expanded ? sdk.T("恢复分栏", "Restore split view") : sdk.T("全高查看", "Expand viewer"),
            onClick: onToggleExpand,
            children: /* @__PURE__ */ jsxRuntime.jsx(sdk.Icon, { name: expanded ? "minimize" : "maximize" })
          }
        ),
        /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", className: "gah-icon-btn", "aria-label": sdk.T("关闭文件", "Close file"), title: sdk.T("关闭文件", "Close file"), onClick: () => leave(onClose), children: /* @__PURE__ */ jsxRuntime.jsx(sdk.Icon, { name: "x" }) })
      ] }),
      error ? /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sb-error", children: error }) : null,
      !data ? error ? null : /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sb-note", children: sdk.T("加载中…", "Loading…") }) : data.kind === "image" ? /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sb-image", children: /* @__PURE__ */ jsxRuntime.jsx(
        "img",
        {
          ref: imgRef,
          src: media,
          alt: baseName(path),
          title: sdk.T("点击大图预览，右键可复制图片", "Click for full-size preview; right-click to copy image"),
          onClick: openLightbox,
          onLoad: (event) => {
            const el = event.currentTarget;
            if (el.naturalWidth) setImgDims({ w: el.naturalWidth, h: el.naturalHeight });
          }
        },
        data.mtime
      ) }) : data.kind === "video" ? /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sb-media", children: /* @__PURE__ */ jsxRuntime.jsx("video", { src: media, controls: true, preload: "metadata" }, data.mtime) }) : data.kind === "audio" ? /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sb-media", children: /* @__PURE__ */ jsxRuntime.jsx("audio", { src: media, controls: true, preload: "metadata" }, data.mtime) }) : data.kind === "pdf" ? /* @__PURE__ */ jsxRuntime.jsx("iframe", { className: "gah-sb-frame", src: media, title: baseName(path) }, data.mtime) : data.kind === "office" ? /* @__PURE__ */ jsxRuntime.jsx(OfficeView, { api, root, data, pdf: asPdf }) : data.kind === "binary" ? /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sb-note", children: sdk.T("二进制或非 UTF-8 文件，无法预览", "Binary or non-UTF-8 file; no preview") }) : draft !== null ? /* @__PURE__ */ jsxRuntime.jsx(
        "textarea",
        {
          className: "gah-sb-edit" + (wrap ? " gah-sb-wrap" : ""),
          wrap: wrap ? "soft" : "off",
          value: draft,
          spellCheck: false,
          autoFocus: true,
          disabled: saving,
          "aria-label": sdk.T("编辑文件", "Edit file"),
          onChange: (event) => setDraft(event.target.value),
          onKeyDown: (event) => {
            if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "s") {
              event.preventDefault();
              save();
            }
            if (event.key === "Tab" && !event.shiftKey) {
              event.preventDefault();
              const area = event.currentTarget, at = area.selectionStart;
              area.setRangeText("  ", at, area.selectionEnd, "end");
              setDraft(area.value);
            }
          }
        }
      ) : /* @__PURE__ */ jsxRuntime.jsxs(jsxRuntime.Fragment, { children: [
        data.truncated ? /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sb-note", children: sdk.T("文件超过 1 MB，仅显示开头且不可编辑", "File exceeds 1 MB: showing the beginning, read-only") }) : null,
        markdown ? /* @__PURE__ */ jsxRuntime.jsx(Markdown, { text: data.text, baseDir: dirOfAbs(data.abs) }) : html ? /* @__PURE__ */ jsxRuntime.jsx(HtmlPreview, { api, root, data, reloadKey: htmlReload, onSiteUrl: setHtmlSiteUrl }) : /* @__PURE__ */ jsxRuntime.jsx(CodeView, { text: data.text, wrap })
      ] })
    ] });
  }
  function DiffView({ api, root, path, tick, expanded, onToggleExpand, onOpenFile, onClose }) {
    const [data, setData] = react.useState(null);
    const [error, setError] = react.useState("");
    const [copied, setCopied] = react.useState(false);
    react.useEffect(() => {
      let stale = false;
      setError("");
      setCopied(false);
      api.get("diff?" + qs({ ...root, path })).then((result) => {
        if (!stale) setData(result);
      }).catch((e) => {
        if (!stale) {
          setData(null);
          setError(sdk.errorText(e));
        }
      });
      return () => {
        stale = true;
      };
    }, [api, root, path, tick]);
    const kind = (line) => line.startsWith("@@") ? " hunk" : /^(diff |index |--- |\+\+\+ |new file|deleted file|similarity|rename )/.test(line) ? " meta" : line.startsWith("+") ? " add" : line.startsWith("-") ? " del" : "";
    return /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sb-view", children: [
      /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sb-vhead", children: [
        /* @__PURE__ */ jsxRuntime.jsx("span", { className: "name", title: path, children: baseName(path) }),
        /* @__PURE__ */ jsxRuntime.jsx("span", { className: "meta", children: "diff" }),
        /* @__PURE__ */ jsxRuntime.jsx("span", { className: "spacer" }),
        /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", className: "gah-sb-btn gah-sb-diff-open", onClick: () => onOpenFile(path), children: sdk.T("查看文件", "View file") }),
        (data == null ? void 0 : data.diff) ? /* @__PURE__ */ jsxRuntime.jsx(
          "button",
          {
            type: "button",
            className: "gah-icon-btn" + (copied ? " on" : ""),
            "aria-label": sdk.T("复制差异", "Copy diff"),
            title: copied ? sdk.T("已复制", "Copied") : sdk.T("复制差异", "Copy diff"),
            onClick: () => {
              void copyTextSafe(data.diff).then(() => {
                setCopied(true);
                window.setTimeout(() => setCopied(false), 1600);
              }).catch(() => {
              });
            },
            children: /* @__PURE__ */ jsxRuntime.jsx(sdk.Icon, { name: copied ? "check" : "copy" })
          }
        ) : null,
        /* @__PURE__ */ jsxRuntime.jsx(
          "button",
          {
            type: "button",
            className: "gah-icon-btn gah-sb-expand" + (expanded ? " on" : ""),
            "aria-pressed": expanded,
            "aria-label": expanded ? sdk.T("恢复分栏", "Restore split view") : sdk.T("全高查看", "Expand viewer"),
            title: expanded ? sdk.T("恢复分栏", "Restore split view") : sdk.T("全高查看", "Expand viewer"),
            onClick: onToggleExpand,
            children: /* @__PURE__ */ jsxRuntime.jsx(sdk.Icon, { name: expanded ? "minimize" : "maximize" })
          }
        ),
        /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", className: "gah-icon-btn", "aria-label": sdk.T("关闭", "Close"), title: sdk.T("关闭", "Close"), onClick: onClose, children: /* @__PURE__ */ jsxRuntime.jsx(sdk.Icon, { name: "x" }) })
      ] }),
      error ? /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sb-error", children: error }) : null,
      !data ? error ? null : /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sb-note", children: sdk.T("加载中…", "Loading…") }) : !data.diff ? /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sb-note", children: sdk.T("没有文本差异", "No textual changes") }) : /* @__PURE__ */ jsxRuntime.jsxs("pre", { className: "gah-sb-diff", children: [
        data.diff.replace(/\n$/, "").split("\n").map((line, i) => /* @__PURE__ */ jsxRuntime.jsxs("span", { className: "l" + kind(line), children: [
          line || " ",
          "\n"
        ] }, i)),
        data.truncated ? /* @__PURE__ */ jsxRuntime.jsx("span", { className: "l meta", children: sdk.T("… diff 过长，已截断", "… diff truncated") }) : null
      ] })
    ] });
  }
  function Sidebar({ api }) {
    const { state } = sdk.useHostMeta();
    const sid = state.session_id || "";
    const scope = state.scope;
    const running = !!state.running;
    const [open, setOpen] = react.useState(() => load(K_OPEN) === "1");
    const [tab, setTab] = react.useState("files");
    const [width, setWidth] = react.useState(() => clampW(Number(load(K_WIDTH)) || 400));
    const [split, setSplit] = react.useState(() => clampSplit(Number(load(K_SPLIT)) || 34));
    const [expanded, setExpanded] = react.useState(false);
    const [view, setView] = react.useState(null);
    const [revealDir, setRevealDir] = react.useState(null);
    const [selection, setSelection] = react.useState(null);
    const [tick, setTick] = react.useState(0);
    const bodyRef = react.useRef(null);
    const wasRunning = react.useRef(running);
    const leaveGuard = react.useRef(null);
    const root = react.useMemo(() => (selection == null ? void 0 : selection.sid) === sid ? selection : { sid, root: "auto", project_id: "" }, [selection, sid]);
    const project = root.project_id ? scope == null ? void 0 : scope.projects.find((p) => p.id === root.project_id) : scope == null ? void 0 : scope.project;
    const projectId = root.project_id || (project == null ? void 0 : project.id) || "";
    const rootKey = JSON.stringify([root, scope == null ? void 0 : scope.workspace, scope == null ? void 0 : scope.default_workspace, project == null ? void 0 : project.id, project == null ? void 0 : project.name, project == null ? void 0 : project.workspace]);
    const activeView = (view == null ? void 0 : view.rootKey) === rootKey ? view : null;
    const canLeave = react.useCallback(() => {
      var _a;
      return ((_a = leaveGuard.current) == null ? void 0 : _a.call(leaveGuard)) ?? true;
    }, []);
    const selectRoot = react.useCallback((mode, projectId2 = "") => {
      if (!canLeave()) return;
      setSelection({ sid, root: mode, project_id: mode === "project" ? projectId2 : "" });
      setView(null);
      setTab("files");
      setOpen(true);
    }, [sid, canLeave]);
    const selectTab = (next) => {
      if (next === tab || !canLeave()) return;
      setView(null);
      setTab(next);
    };
    const openView = (kind, path) => {
      if ((activeView == null ? void 0 : activeView.kind) === kind && activeView.path === path) return;
      if (canLeave()) setView({ kind, path, rootKey });
    };
    const toggleOpen = () => {
      if (open && !canLeave()) return;
      if (open) setView(null);
      setOpen(!open);
    };
    const nav = react.useRef({ root, rootKey, canLeave, activeView });
    nav.current = { root, rootKey, canLeave, activeView };
    const openLocalInSidebar = react.useCallback(async (rawPath) => {
      var _a;
      const start = nav.current;
      if (!start.root.sid || !rawPath) return false;
      let abs = "", base = "";
      try {
        const [info, tree] = await Promise.all([
          api.host.get(api.fileURL(rawPath, { info: true })),
          api.get("tree?" + qs({ ...start.root, path: "" }))
        ]);
        abs = info.path;
        base = tree.root;
      } catch {
        return false;
      }
      const now = nav.current;
      if (now.rootKey !== start.rootKey) return false;
      const norm = (p) => p.replace(/\\/g, "/").replace(/\/+$/, "");
      const fold = (p) => /^[A-Za-z]:/.test(p) ? p.toLowerCase() : p;
      abs = norm(abs);
      base = norm(base);
      if (!abs || !base || !fold(abs).startsWith(fold(base) + "/")) return false;
      const rel = abs.slice(base.length + 1);
      const same = ((_a = now.activeView) == null ? void 0 : _a.kind) === "file" && now.activeView.path === rel;
      if (!same && !now.canLeave()) return true;
      if (!same) setView({ kind: "file", path: rel, rootKey: now.rootKey });
      setTab("files");
      setOpen(true);
      return true;
    }, [api]);
    react.useEffect(() => api.openFile(async (ref, event) => {
      if (event && (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey || event.button === 1)) return false;
      if (ref.kind !== "code" && ref.kind !== "doc") return false;
      if (isHtml(ref.path) || isMarkdown(ref.path)) return false;
      return openLocalInSidebar(ref.path);
    }), [api, openLocalInSidebar]);
    react.useEffect(() => {
      const onOpenFile = (event) => {
        const detail = event.detail;
        if (typeof (detail == null ? void 0 : detail.path) === "string" && detail.path) {
          void openLocalInSidebar(detail.path).then((ok) => {
            var _a;
            return (_a = detail.done) == null ? void 0 : _a.call(detail, ok);
          });
        }
      };
      window.addEventListener("gah:sidebar-open-file", onOpenFile);
      return () => window.removeEventListener("gah:sidebar-open-file", onOpenFile);
    }, [openLocalInSidebar]);
    react.useEffect(() => {
      store(K_OPEN, open ? "1" : "0");
    }, [open]);
    react.useEffect(() => {
      setSelection(null);
    }, [sid]);
    react.useEffect(() => {
      setView(null);
    }, [rootKey]);
    react.useEffect(() => {
      const openProject = (event) => {
        var _a;
        const pid = (_a = event.detail) == null ? void 0 : _a.project_id;
        if (typeof pid === "string" && pid) selectRoot("project", pid);
      };
      window.addEventListener("gah:sidebar-open-project", openProject);
      return () => window.removeEventListener("gah:sidebar-open-project", openProject);
    }, [selectRoot]);
    react.useEffect(() => {
      if (wasRunning.current && !running) setTick((t) => t + 1);
      wasRunning.current = running;
    }, [running]);
    react.useEffect(() => {
      if (!open) return;
      const fit = () => setWidth((w) => clampW(w));
      window.addEventListener("resize", fit);
      return () => window.removeEventListener("resize", fit);
    }, [open]);
    const drag = (event) => {
      event.preventDefault();
      const handle = event.currentTarget;
      handle.setPointerCapture(event.pointerId);
      let last = width;
      const move = (e) => {
        last = clampW(window.innerWidth - e.clientX);
        setWidth(last);
      };
      const up = () => {
        handle.removeEventListener("pointermove", move);
        handle.removeEventListener("pointerup", up);
        handle.removeEventListener("pointercancel", up);
        store(K_WIDTH, String(last));
      };
      handle.addEventListener("pointermove", move);
      handle.addEventListener("pointerup", up);
      handle.addEventListener("pointercancel", up);
    };
    const dragSplit = (event) => {
      var _a;
      event.preventDefault();
      const handle = event.currentTarget, box = (_a = bodyRef.current) == null ? void 0 : _a.getBoundingClientRect();
      if (!box || box.height <= 0) return;
      handle.setPointerCapture(event.pointerId);
      let last = split;
      const move = (e) => {
        last = clampSplit((e.clientY - box.top) / box.height * 100);
        setSplit(last);
      };
      const up = () => {
        handle.removeEventListener("pointermove", move);
        handle.removeEventListener("pointerup", up);
        handle.removeEventListener("pointercancel", up);
        store(K_SPLIT, String(last));
      };
      handle.addEventListener("pointermove", move);
      handle.addEventListener("pointerup", up);
      handle.addEventListener("pointercancel", up);
    };
    const closeView = () => {
      setView(null);
      setExpanded(false);
    };
    const popoutFile = (abs, rel) => {
      var _a, _b, _c, _d;
      if (!abs) return;
      if (isHtml(rel) || isMarkdown(rel)) (_b = (_a = hostFiles()) == null ? void 0 : _a.previewDoc) == null ? void 0 : _b.call(_a, abs);
      else if (IMG_EXT.test(rel)) (_d = (_c = hostFiles()) == null ? void 0 : _c.preview) == null ? void 0 : _d.call(_c, api.fileURL(abs), baseName(rel), abs, "image");
    };
    const handleMutated = (change) => {
      if (change.kind === "rename") {
        setView((prev) => {
          if (!prev) return prev;
          if (prev.path === change.from) return { ...prev, path: change.to };
          if (prev.path.startsWith(change.from + "/")) return { ...prev, path: change.to + prev.path.slice(change.from.length) };
          return prev;
        });
      } else if (change.kind === "delete") {
        setView((prev) => prev && (prev.path === change.path || prev.path.startsWith(change.path + "/")) ? null : prev);
      }
    };
    const openDirInFiles = (dirPath) => {
      if (!canLeave()) return;
      setTab("files");
      setRevealDir({ path: dirPath, seq: Date.now() });
    };
    const openFileFromChanges = (filePath) => {
      if (!canLeave()) return;
      setTab("files");
      setView({ kind: "file", path: filePath, rootKey });
    };
    const label = sdk.T("工作台", "Workbench");
    return /* @__PURE__ */ jsxRuntime.jsxs(jsxRuntime.Fragment, { children: [
      /* @__PURE__ */ jsxRuntime.jsx(sdk.PluginSlot, { api, name: "header", children: /* @__PURE__ */ jsxRuntime.jsx(
        "button",
        {
          type: "button",
          className: "gah-icon-btn gah-sb-toggle" + (open ? " on" : ""),
          "aria-pressed": open,
          "aria-label": label,
          title: sdk.T("文件与 Git 工作台", "Files & Git workbench"),
          onClick: toggleOpen,
          children: /* @__PURE__ */ jsxRuntime.jsx(sdk.Icon, { name: open ? "folder-open" : "folder" })
        }
      ) }),
      open ? /* @__PURE__ */ jsxRuntime.jsx(sdk.PluginSlot, { api, name: "right", children: /* @__PURE__ */ jsxRuntime.jsxs("aside", { className: "gah-sb", style: { width }, "aria-label": label, children: [
        /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sb-resize", role: "separator", "aria-orientation": "vertical", onPointerDown: drag }),
        /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sb-head", children: [
          /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sb-tabs", role: "tablist", children: [
            /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", role: "tab", "aria-selected": tab === "files", className: tab === "files" ? "on" : "", onClick: () => selectTab("files"), children: sdk.T("文件", "Files") }),
            /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", role: "tab", "aria-selected": tab === "git", className: tab === "git" ? "on" : "", onClick: () => selectTab("git"), children: sdk.T("变更", "Changes") })
          ] }),
          /* @__PURE__ */ jsxRuntime.jsx("span", { className: "spacer" }),
          /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", className: "gah-icon-btn", "aria-label": sdk.T("刷新", "Refresh"), title: sdk.T("刷新", "Refresh"), onClick: () => setTick((t) => t + 1), children: /* @__PURE__ */ jsxRuntime.jsx(sdk.Icon, { name: "refresh" }) }),
          /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", className: "gah-icon-btn", "aria-label": sdk.T("关闭工作台", "Close workbench"), title: sdk.T("关闭工作台", "Close workbench"), onClick: toggleOpen, children: /* @__PURE__ */ jsxRuntime.jsx(sdk.Icon, { name: "x" }) })
        ] }),
        projectId ? /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-sb-roots", role: "group", "aria-label": sdk.T("浏览目录", "Browsing directory"), children: [
          /* @__PURE__ */ jsxRuntime.jsx(
            "button",
            {
              type: "button",
              "aria-pressed": root.root === "auto",
              onClick: () => selectRoot("auto"),
              title: sdk.T("未设置工作目录时使用项目目录", "Use the project directory when no workspace is set"),
              children: sdk.T("自动", "Auto")
            }
          ),
          /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", "aria-pressed": root.root === "workspace", onClick: () => selectRoot("workspace"), children: sdk.T("工作目录", "Workspace") }),
          /* @__PURE__ */ jsxRuntime.jsx(
            "button",
            {
              type: "button",
              "aria-pressed": root.root === "project",
              disabled: !projectId,
              title: project == null ? void 0 : project.name,
              onClick: () => selectRoot("project", projectId),
              children: sdk.T("项目目录", "Project directory")
            }
          )
        ] }) : null,
        /* @__PURE__ */ jsxRuntime.jsxs(
          "div",
          {
            ref: bodyRef,
            className: "gah-sb-body" + (activeView ? " viewing" : "") + (activeView && expanded ? " full" : ""),
            style: activeView && !expanded ? { ["--sb-split"]: `${split}%` } : void 0,
            children: [
              tab === "files" ? /* @__PURE__ */ jsxRuntime.jsx(
                Files,
                {
                  api,
                  root,
                  tick,
                  active: (activeView == null ? void 0 : activeView.kind) === "file" ? activeView.path : "",
                  revealDir,
                  onOpen: (path) => openView("file", path),
                  onPopout: popoutFile,
                  onMutated: handleMutated
                },
                rootKey
              ) : /* @__PURE__ */ jsxRuntime.jsx(
                Changes,
                {
                  api,
                  root,
                  tick,
                  active: (activeView == null ? void 0 : activeView.kind) === "diff" ? activeView.path : "",
                  onOpen: (path) => openView("diff", path),
                  onOpenFile: openFileFromChanges,
                  onOpenDir: openDirInFiles
                },
                rootKey
              ),
              activeView && !expanded ? /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-sb-split", role: "separator", "aria-orientation": "horizontal", onPointerDown: dragSplit }) : null,
              (activeView == null ? void 0 : activeView.kind) === "file" ? /* @__PURE__ */ jsxRuntime.jsx(
                FileView,
                {
                  api,
                  root,
                  path: activeView.path,
                  tick,
                  leaveGuard,
                  expanded,
                  onToggleExpand: () => setExpanded((v) => !v),
                  onClose: closeView
                },
                rootKey + "\n" + activeView.path
              ) : null,
              (activeView == null ? void 0 : activeView.kind) === "diff" ? /* @__PURE__ */ jsxRuntime.jsx(
                DiffView,
                {
                  api,
                  root,
                  path: activeView.path,
                  tick,
                  expanded,
                  onToggleExpand: () => setExpanded((v) => !v),
                  onOpenFile: openFileFromChanges,
                  onClose: closeView
                },
                rootKey + "\n" + activeView.path
              ) : null
            ]
          }
        )
      ] }) }) : null
    ] });
  }
  sdk.defineReact("web-sidebar", Sidebar);
})(GAH.jsxRuntime, GAH.React, GAH);
