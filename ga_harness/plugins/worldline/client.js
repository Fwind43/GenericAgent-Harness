(function(react, sdk) {
  "use strict";
  var _a;
  GAH.useHostMeta ?? (GAH.useHostMeta = GAH.useHost);
  GAH.useHostSelector ?? (GAH.useHostSelector = (select) => select(GAH.useHost()));
  const MARK = "gah-wl";
  function button(label, title, onClick, disabled = false) {
    const b = document.createElement("button");
    b.type = "button";
    b.className = "gah-wl-btn";
    b.textContent = label;
    b.title = title;
    b.disabled = disabled;
    b.addEventListener("click", (event) => {
      event.stopPropagation();
      onClick();
    });
    return b;
  }
  const pending = /* @__PURE__ */ new Set();
  async function act(api, path, body) {
    const sid = body.session_id;
    if (typeof sid !== "string" || pending.has(sid)) return false;
    pending.add(sid);
    repaint();
    try {
      await api.post(path, body);
      return true;
    } catch (error) {
      sdk.host.report(error);
      return false;
    } finally {
      pending.delete(sid);
      repaint();
    }
  }
  let editing = null;
  let repaint = () => {
  };
  function closeEditor() {
    editing = null;
    repaint();
  }
  const autoSize = typeof CSS !== "undefined" && ((_a = CSS.supports) == null ? void 0 : _a.call(CSS, "field-sizing", "content"));
  function fitArea(area) {
    if (autoSize) return;
    const kept = [];
    for (let el = area.parentElement; el; el = el.parentElement) if (el.scrollTop) kept.push([el, el.scrollTop]);
    area.style.height = "auto";
    area.style.height = `${area.scrollHeight + 2}px`;
    for (const [el, top] of kept) el.scrollTop = top;
  }
  function editor(api, current, busy) {
    const box = document.createElement("div");
    box.className = "gah-wl-edit";
    const area = document.createElement("textarea");
    area.className = "gah-wl-edit-input";
    area.value = current.draft;
    area.rows = 3;
    area.spellcheck = false;
    area.setAttribute("aria-label", sdk.T("编辑消息", "Edit message"));
    if (autoSize) box.classList.add("gah-wl-auto");
    const foot = document.createElement("div");
    foot.className = "gah-wl-edit-foot";
    const hint = document.createElement("span");
    hint.className = "gah-wl-edit-hint";
    const actions = document.createElement("div");
    actions.className = "gah-wl-edit-actions";
    const cancel = Object.assign(document.createElement("button"), { type: "button", className: "gah-wl-edit-cancel", textContent: sdk.T("取消", "Cancel") });
    const send = Object.assign(document.createElement("button"), { type: "button", className: "gah-wl-edit-send", textContent: sdk.T("发送", "Send") });
    const sync = (running) => {
      send.disabled = running || current.sending || !area.value.trim();
      const label = current.sending ? sdk.T("发送中…", "Sending…") : sdk.T("发送", "Send");
      if (send.textContent !== label) send.textContent = label;
      const tip = current.sending ? sdk.T("正在创建新世界线…", "Starting a new worldline…") : running ? sdk.T("当前回复结束后才能发送", "You can send once the current reply finishes") : sdk.T("Enter 发送 · Shift+Enter 换行 · Esc 取消", "Enter to send · Shift+Enter for a new line · Esc to cancel");
      if (hint.textContent !== tip) hint.textContent = tip;
      box.classList.toggle("gah-wl-busy", running && !current.sending);
    };
    const remember = () => {
      current.draft = area.value;
      current.start = area.selectionStart;
      current.end = area.selectionEnd;
    };
    const submit = async () => {
      if (send.disabled) return;
      current.sending = true;
      area.readOnly = true;
      sync(busy);
      const ok = await act(api, "fork", { session_id: current.sid, index: current.index, text: area.value });
      current.sending = false;
      area.readOnly = false;
      if (ok && editing === current) closeEditor();
      else {
        sync(busy);
        area.focus();
      }
    };
    area.addEventListener("input", () => {
      remember();
      fitArea(area);
      sync(busy);
    });
    area.addEventListener("select", remember);
    area.addEventListener("keyup", remember);
    area.addEventListener("mouseup", remember);
    area.addEventListener("focus", () => {
      current.focused = true;
    });
    area.addEventListener("blur", () => {
      remember();
      current.focused = false;
    });
    area.addEventListener("keydown", (event) => {
      if (event.isComposing || event.keyCode === 229) return;
      if (event.key === "Escape") {
        event.preventDefault();
        event.stopPropagation();
        closeEditor();
      } else if (event.key === "Enter" && !event.shiftKey && !event.altKey) {
        event.preventDefault();
        void submit();
      }
    });
    box.addEventListener("click", (event) => event.stopPropagation());
    cancel.addEventListener("click", () => closeEditor());
    send.addEventListener("click", () => void submit());
    actions.append(cancel, send);
    foot.append(hint, actions);
    box.append(area, foot);
    box.gahSync = (running) => {
      busy = running;
      sync(running);
    };
    sync(busy);
    requestAnimationFrame(() => {
      fitArea(area);
      if (current.opened && !current.focused) return;
      const first = !current.opened;
      current.opened = true;
      area.focus({ preventScroll: true });
      area.setSelectionRange(current.start, current.end);
      if (first) {
        area.scrollTop = area.scrollHeight;
        box.scrollIntoView({ block: "nearest", behavior: "smooth" });
      }
    });
    return box;
  }
  function bar(api, sid, index, text, info, busy) {
    const box = document.createElement("div");
    box.className = "gah-wl-bar";
    box.append(button("✎", sdk.T("编辑并重发", "Edit and resend"), () => {
      editing = { sid, index, draft: text, sending: false, start: text.length, end: text.length, focused: false, opened: false };
      repaint();
    }, busy));
    box.append(button("↻", sdk.T("重新生成", "Regenerate"), () => act(api, "fork", { session_id: sid, index }), busy));
    if (info && info.count > 1) {
      const order = info.order ?? [...info.branches, null];
      const prev = order[info.current - 2], next = order[info.current];
      const go = (id) => () => {
        if (typeof id === "number") void act(api, "switch", { session_id: sid, branch_id: id });
      };
      const nav = document.createElement("span");
      nav.className = "gah-wl-nav";
      nav.append(
        button("‹", sdk.T("上一条世界线", "Previous worldline"), go(prev), busy || typeof prev !== "number"),
        Object.assign(document.createElement("span"), { className: "gah-wl-count", textContent: `${info.current}/${info.count}` }),
        button("›", sdk.T("下一条世界线", "Next worldline"), go(next), busy || typeof next !== "number")
      );
      box.append(nav);
    }
    return box;
  }
  const BRANCH_SVG = '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="6" cy="5" r="2"/><circle cx="6" cy="19" r="2"/><circle cx="18" cy="7" r="2"/><path d="M6 7v10M18 9c0 5-12 3-12 8"/></svg>';
  function branchButton(api, sid, index, busy) {
    const label = sdk.T("在新对话中分支", "Branch in new chat");
    const b = button("", label, () => act(api, "branch", { session_id: sid, index }), busy);
    b.className = "output-copy gah-wl-branch";
    b.setAttribute("aria-label", label);
    b.innerHTML = BRANCH_SVG;
    return b;
  }
  function textOf(message) {
    const m = message;
    const content = typeof (m == null ? void 0 : m.text) === "string" ? m.text : m == null ? void 0 : m.content;
    return typeof content === "string" ? content : "";
  }
  const sameRows = (a, b) => a === b || a.length === b.length && a.every((m, i) => {
    var _a2;
    return m === b[i] || (m == null ? void 0 : m.role) === ((_a2 = b[i]) == null ? void 0 : _a2.role) && ((m == null ? void 0 : m.role) !== "user" || textOf(m) === textOf(b[i]));
  });
  function Worldline({ api }) {
    var _a2, _b;
    const { state } = sdk.useHostMeta();
    const messages = sdk.useHostSelector((s) => s.state.messages, sameRows);
    const variants = state.worldline || {};
    const conducting = !!state.session_id && !!((_b = (_a2 = state.conductor) == null ? void 0 : _a2.enabled) == null ? void 0 : _b.includes(state.session_id));
    const wlKey = [
      state.session_id || "",
      conducting ? "c" : "",
      state.running ? "1" : "0",
      messages.length,
      messages.map((m, i) => (m == null ? void 0 : m.role) === "user" ? `${i}:u:${textOf(m)}` : `${i}:${(m == null ? void 0 : m.role) || ""}`).join(""),
      JSON.stringify(variants)
    ].join("");
    react.useEffect(() => {
      const thread = document.getElementById("thread");
      const sid = state.session_id;
      if (!thread || !sid) return;
      const paint = () => {
        observer.disconnect();
        const busy = state.running || pending.has(sid);
        const nodes = thread.querySelectorAll(":scope > .msg, :scope > .gah-history-row > .msg");
        const offset = Math.max(0, messages.length - nodes.length);
        let lastUser = -1, previous = -1;
        nodes.forEach((node, position) => {
          var _a3, _b2, _c, _d, _e;
          const index = Number(((_a3 = node.parentElement) == null ? void 0 : _a3.dataset.messageIndex) ?? offset + position);
          for (let i = index - 1; i > previous; i--) {
            if (((_b2 = messages[i]) == null ? void 0 : _b2.role) === "user") {
              lastUser = i;
              break;
            }
          }
          previous = index;
          (_c = node.querySelector(":scope > .gah-wl-bar")) == null ? void 0 : _c.remove();
          (_d = node.querySelector(".gah-wl-branch")) == null ? void 0 : _d.remove();
          const message = messages[index];
          const mine = !!editing && editing.sid === sid && editing.index === index && (message == null ? void 0 : message.role) === "user";
          const open = node.querySelector(":scope > .gah-wl-edit");
          if (conducting) {
            open == null ? void 0 : open.remove();
            node.classList.remove("gah-wl-editing", MARK);
            return;
          }
          if (!mine && open) open.remove();
          node.classList.toggle("gah-wl-editing", mine);
          if (mine && editing) {
            if (open) (_e = open.gahSync) == null ? void 0 : _e.call(open, busy);
            else node.append(editor(api, editing, busy));
          }
          if ((message == null ? void 0 : message.role) === "assistant" && lastUser >= 0 && !state.running) {
            const actions = node.querySelector(".message-actions");
            if (actions) actions.append(branchButton(api, sid, lastUser, busy));
            return;
          }
          if ((message == null ? void 0 : message.role) !== "user") return;
          lastUser = index;
          if (!node.classList.contains("user")) return;
          node.classList.add(MARK);
          node.append(bar(api, sid, index, textOf(message), variants[String(index)], busy));
        });
        observer.observe(thread, { childList: true, subtree: !state.running });
      };
      const observer = new MutationObserver(paint);
      repaint = paint;
      paint();
      return () => {
        observer.disconnect();
        if (repaint === paint) repaint = () => {
        };
      };
    }, [api, wlKey]);
    return null;
  }
  sdk.defineReact("worldline", Worldline);
})(GAH.React, GAH);
