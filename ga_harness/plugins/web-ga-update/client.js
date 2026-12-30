var GAHPlugin_web_ga_update = (function(exports, jsxRuntime, react, sdk) {
  "use strict";
  GAH.useHostMeta ?? (GAH.useHostMeta = GAH.useHost);
  GAH.useHostSelector ?? (GAH.useHostSelector = (select) => select(GAH.useHost()));
  const reason = (b) => ({
    busy: sdk.T(
      "有任务正在运行，尚未更新。更新不会停止任务，但它之后可能读到新版文件。",
      "A task is running, so nothing was updated yet. Updating will not stop it, but it may then read files from the new version."
    ),
    changed: sdk.T("更新期间这些文件被改动，未更新任何文件，请重试：", "These files changed during the update, so nothing was updated. Try again:"),
    no_git: sdk.T("找不到 git，请先安装。", "git was not found. Install it first."),
    conflict: sdk.T("这些本地文件与上游冲突，未做任何改动：", "These local files conflict with upstream; nothing was changed:"),
    syntax: sdk.T("合并后这些文件有语法错误：", "These files would have syntax errors after merging:"),
    diverged: sdk.T("本地有上游没有的提交，无法快进更新。", "This copy has commits that upstream lacks, so it cannot fast-forward."),
    merging: sdk.T("GenericAgent 目录里有未完成的合并或变基，请先处理。", "Finish the merge or rebase in progress in the GenericAgent folder first."),
    no_base: sdk.T("无法确定当前版本，不能安全更新。", "The current version is unknown, so it cannot be updated safely.")
  })[b.code] || b.detail || b.code;
  function Files({ names }) {
    return names.length ? /* @__PURE__ */ jsxRuntime.jsx("ul", { className: "gu-files", children: names.map((n) => /* @__PURE__ */ jsxRuntime.jsx("li", { children: /* @__PURE__ */ jsxRuntime.jsx("code", { children: n }) }, n)) }) : null;
  }
  function GaUpdatePanel({ api }) {
    const { changing } = sdk.useHostMeta();
    const { working, run } = sdk.useOperation(api, true);
    const [data, setData] = react.useState(null);
    const [error, setError] = react.useState("");
    const [draft, setDraft] = react.useState(null);
    const busy = working || changing;
    const unsaved = draft !== null && !((data == null ? void 0 : data.source) === "custom" && draft === data.mirror);
    const load = () => run(async () => {
      setError("");
      setDraft(null);
      setData(await api.get(""));
    }, setError, true);
    const act = (action, source, mirror, force) => run(async () => {
      setError("");
      setData(await api.post("", { action, source, mirror, force }));
      setDraft(null);
    }, setError, true);
    const check = data == null ? void 0 : data.check, result = data == null ? void 0 : data.result, blocked = data == null ? void 0 : data.blocked;
    const state = !check ? sdk.T("尚未检查更新", "Not checked yet") : check.behind ? sdk.T(`有 ${check.behind} 个新提交`, `${check.behind} new commits`) : sdk.T("已是最新", "Up to date");
    return /* @__PURE__ */ jsxRuntime.jsxs(sdk.SettingsPanel, { api, label: sdk.T("GenericAgent 更新", "GenericAgent update"), icon: "download", order: 61, className: "gu-dialog", onOpen: load, children: [
      /* @__PURE__ */ jsxRuntime.jsx("div", { className: "dialog-head gu-head", children: /* @__PURE__ */ jsxRuntime.jsxs("div", { children: [
        /* @__PURE__ */ jsxRuntime.jsx("h2", { children: sdk.T("GenericAgent 更新", "GenericAgent update") }),
        /* @__PURE__ */ jsxRuntime.jsx("p", { children: sdk.T(
          "未提交的本地修改会合并保留并备份；有冲突时不改动任何文件。",
          "Uncommitted local edits are merged and backed up. A conflict changes nothing."
        ) })
      ] }) }),
      /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gu-body", children: [
        /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gu-row", children: [
          /* @__PURE__ */ jsxRuntime.jsx("b", { children: state }),
          /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gu-spacer" }),
          /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", className: "btn", disabled: busy || unsaved, onClick: () => void act("check"), children: sdk.T("检查更新", "Check") }),
          !!(check == null ? void 0 : check.behind) && /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", className: "btn primary", disabled: busy || unsaved, onClick: () => void act("update"), children: sdk.T("更新", "Update") })
        ] }),
        data && /* @__PURE__ */ jsxRuntime.jsxs("dl", { className: "gu-meta", children: [
          /* @__PURE__ */ jsxRuntime.jsx("dt", { children: sdk.T("目录", "Folder") }),
          /* @__PURE__ */ jsxRuntime.jsx("dd", { children: data.root }),
          /* @__PURE__ */ jsxRuntime.jsx("dt", { children: sdk.T("当前版本", "Current") }),
          /* @__PURE__ */ jsxRuntime.jsx("dd", { children: data.current.slice(0, 8) || sdk.T("未知", "Unknown") })
        ] }),
        data && /* @__PURE__ */ jsxRuntime.jsxs("label", { className: "gu-source", children: [
          /* @__PURE__ */ jsxRuntime.jsx("span", { children: sdk.T("下载源", "Download from") }),
          /* @__PURE__ */ jsxRuntime.jsxs("select", { value: draft !== null ? "custom" : data.source, disabled: busy, onChange: (e) => {
            if (e.target.value === "custom") return setDraft(data.mirror);
            setDraft(null);
            void act("set_source", e.target.value);
          }, children: [
            /* @__PURE__ */ jsxRuntime.jsx("option", { value: "github", children: sdk.T("GitHub（官方）", "GitHub (official)") }),
            /* @__PURE__ */ jsxRuntime.jsx("option", { value: "gh-proxy", children: sdk.T("gh-proxy.com（国内加速）", "gh-proxy.com (faster in China)") }),
            /* @__PURE__ */ jsxRuntime.jsx("option", { value: "custom", children: sdk.T("自定义", "Custom") })
          ] }),
          (draft !== null || data.source !== "github") && /* @__PURE__ */ jsxRuntime.jsx("small", { children: sdk.T("第三方代理，更新内容会经过它，请确认信任后使用。", "A third-party proxy: updates pass through it, so use it only if you trust it.") })
        ] }),
        data && (draft !== null || data.source === "custom") && /* @__PURE__ */ jsxRuntime.jsxs("form", { className: "gu-mirror", onSubmit: (e) => {
          e.preventDefault();
          void act("set_source", "custom", draft ?? data.mirror);
        }, children: [
          /* @__PURE__ */ jsxRuntime.jsx(
            "input",
            {
              type: "text",
              value: draft ?? data.mirror,
              disabled: busy,
              spellCheck: false,
              placeholder: "https://mirror.example.com/",
              "aria-label": sdk.T("镜像地址", "Mirror address"),
              onChange: (e) => setDraft(e.target.value)
            }
          ),
          /* @__PURE__ */ jsxRuntime.jsx("button", { type: "submit", className: "btn", disabled: busy || !unsaved || !(draft == null ? void 0 : draft.trim()), children: sdk.T("保存", "Save") }),
          /* @__PURE__ */ jsxRuntime.jsx("small", { children: sdk.T(
            "GitHub 地址会拼在镜像地址后面；包含 {url} 时替换为原始 GitHub 地址。",
            "The GitHub URL is appended to the mirror; if it contains {url}, that placeholder is replaced instead."
          ) })
        ] }),
        data && !data.git && /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gu-row gu-git", children: [
          /* @__PURE__ */ jsxRuntime.jsx("span", { children: data.git_installable ? sdk.T(
            "未检测到 Git。可安装便携版（下载约 50 MB），只供 GA Harness 使用，不改系统设置。",
            "Git was not found. You can install a portable copy (about 50 MB) for GA Harness only; system settings stay unchanged."
          ) : sdk.T("未检测到 Git，请用系统的包管理器安装。", "Git was not found. Install it with your system package manager.") }),
          data.git_installable && /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", className: "btn", disabled: busy, onClick: () => void act("install_git"), children: sdk.T("安装 Git", "Install Git") })
        ] }),
        error && /* @__PURE__ */ jsxRuntime.jsx("p", { className: "gu-error", children: error }),
        blocked && /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gu-error", children: [
          /* @__PURE__ */ jsxRuntime.jsx("p", { children: reason(blocked) }),
          /* @__PURE__ */ jsxRuntime.jsx(Files, { names: blocked.files }),
          blocked.code === "busy" && /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", className: "btn", disabled: busy || unsaved, onClick: () => void act("update", void 0, void 0, true), children: sdk.T("仍然更新", "Update anyway") })
        ] }),
        (data == null ? void 0 : data.restart_required) && /* @__PURE__ */ jsxRuntime.jsx("p", { className: "gu-note", children: sdk.T("更新已写入，重启 GA Harness 后生效。如有任务在运行，请等它结束再重启。", "Update installed. Restart GA Harness to use it, after any running task finishes.") }),
        result && /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gu-result", children: [
          /* @__PURE__ */ jsxRuntime.jsx("p", { children: sdk.T(`更新了 ${result.files} 个文件。`, `${result.files} files changed upstream.`) }),
          result.kept.length > 0 && /* @__PURE__ */ jsxRuntime.jsxs(jsxRuntime.Fragment, { children: [
            /* @__PURE__ */ jsxRuntime.jsx("p", { children: sdk.T("保留了本地修改：", "Local edits kept:") }),
            /* @__PURE__ */ jsxRuntime.jsx(Files, { names: result.kept })
          ] }),
          result.backup && /* @__PURE__ */ jsxRuntime.jsxs("p", { children: [
            sdk.T("备份：", "Backup: "),
            /* @__PURE__ */ jsxRuntime.jsx("code", { children: result.backup })
          ] }),
          result.deps_changed.length > 0 && /* @__PURE__ */ jsxRuntime.jsxs(jsxRuntime.Fragment, { children: [
            /* @__PURE__ */ jsxRuntime.jsx("p", { children: sdk.T("依赖文件有变化，可能需要重新安装依赖：", "Dependency files changed; you may need to reinstall dependencies:") }),
            /* @__PURE__ */ jsxRuntime.jsx(Files, { names: result.deps_changed })
          ] })
        ] }),
        !!(check == null ? void 0 : check.commits.length) && /* @__PURE__ */ jsxRuntime.jsx("ul", { className: "gu-commits", children: check.commits.map((c) => /* @__PURE__ */ jsxRuntime.jsxs("li", { children: [
          /* @__PURE__ */ jsxRuntime.jsx("code", { children: c.sha.slice(0, 8) }),
          /* @__PURE__ */ jsxRuntime.jsx("span", { children: c.title }),
          /* @__PURE__ */ jsxRuntime.jsx("time", { children: c.date.slice(0, 10) })
        ] }, c.sha)) })
      ] })
    ] });
  }
  sdk.defineReact("web-ga-update", GaUpdatePanel);
  exports.GaUpdatePanel = GaUpdatePanel;
  Object.defineProperty(exports, Symbol.toStringTag, { value: "Module" });
  return exports;
})({}, GAH.jsxRuntime, GAH.React, GAH);
