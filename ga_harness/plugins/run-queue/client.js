(function(jsxRuntime, react, sdk) {
  "use strict";
  GAH.useHostMeta ?? (GAH.useHostMeta = GAH.useHost);
  GAH.useHostSelector ?? (GAH.useHostSelector = (select) => select(GAH.useHost()));
  function QueueList({ api }) {
    var _a, _b, _c, _d;
    const [outgoing, setOutgoing] = react.useState([]);
    const tails = react.useRef(/* @__PURE__ */ new Map());
    const sequence = react.useRef(0);
    const dismiss = (id) => setOutgoing((items2) => items2.filter((item) => item.id !== id));
    react.useEffect(() => api.intercept(async (text, { attachments }) => {
      const state2 = api.state();
      if (!state2.running || !state2.session_id) return false;
      const run = state2.queue_live_enabled && state2.run_id;
      if (run && !attachments.length) {
        const session_id = state2.session_id;
        const id = `local-${++sequence.current}`;
        setOutgoing((items2) => [...items2, { id, session_id, text, state: "sending" }]);
        const previous = tails.current.get(run) || Promise.resolve();
        const next = previous.then(async () => {
          try {
            await api.post("live", { session_id, run_id: run, text });
            dismiss(id);
          } catch {
            setOutgoing((items2) => items2.map((item) => item.id === id ? { ...item, state: "failed" } : item));
          } finally {
            if (tails.current.get(run) === next) tails.current.delete(run);
          }
        });
        tails.current.set(run, next);
        return true;
      }
      await api.post("add", { session_id: state2.session_id, text, attachments: attachments.length ? attachments : void 0 });
      return true;
    }, { attachments: true }), [api]);
    const { state } = sdk.useHostMeta();
    const [pending, setPending] = react.useState("");
    const sid = state.session_id;
    const conductor = !!sid && !!((_b = (_a = state.conductor) == null ? void 0 : _a.enabled) == null ? void 0 : _b.includes(sid));
    const swarm = !!sid && !!((_d = (_c = state.swarm) == null ? void 0 : _c.enabled) == null ? void 0 : _d.includes(sid));
    const queueState = state;
    const liveChat = conductor || swarm || queueState.queue_manager_chat;
    const items = [
      ...(queueState.queue || []).filter((item) => !liveChat || item.state !== "steering"),
      ...outgoing.filter((item) => item.session_id === sid)
    ];
    const queued = items.filter((item) => item.state === "queued").length;
    if (!sid || !items.length) return null;
    const act = async (path, body) => {
      setPending(String(body.id || ""));
      try {
        await api.post(path, { session_id: sid, ...body });
      } catch (error) {
        api.notice(String((error == null ? void 0 : error.message) || error));
      } finally {
        setPending("");
      }
    };
    const edit = async (item) => {
      const value = await sdk.promptDialog({ title: sdk.T("编辑排队消息", "Edit queued message"), value: item.text, multiline: true, confirm: sdk.T("保存", "Save") });
      if (value != null && value.trim() && value !== item.text) await act("edit", { id: item.id, text: value });
    };
    return /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-queue", "aria-label": sdk.T("消息队列", "Message queue"), children: [
      queued > 0 && /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-queue-head", children: [
        sdk.T("排队中", "Queued"),
        " · ",
        queued,
        /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-queue-hint", children: state.running ? sdk.T("当前任务结束后依次发送", "Sent in order after the current task") : sdk.T("任务已停止，可手动发送", "Task stopped; send manually") })
      ] }),
      items.map((item) => {
        const steering = item.state === "steering";
        const busy = pending === item.id;
        const sending = item.state === "sending";
        const failed = item.state === "failed" || item.state === "unused";
        const files = "attachments" in item ? item.attachments || [] : [];
        return /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-queue-item" + (steering ? " steering" : ""), children: [
          /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-queue-body", children: [
            item.text && /* @__PURE__ */ jsxRuntime.jsx("div", { className: failed ? "gah-queue-failed" : "gah-queue-text", title: item.text, children: item.text }),
            !!files.length && /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-queue-files", title: files.map((file) => file.name).join("\n"), children: files.map((file, index) => /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-queue-file", children: (file.image ? "🖼 " : "📎 ") + file.name }, index)) })
          ] }),
          /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-queue-actions", children: [
            sending ? /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-queue-tag", children: sdk.T("发送中…", "Sending…") }) : failed ? /* @__PURE__ */ jsxRuntime.jsx("span", { role: "alert", className: "gah-queue-tag", children: item.state === "unused" ? sdk.T("任务未接收，可复制重发", "Not consumed; copy to resend") : sdk.T("发送未确认，可复制原文", "Delivery unconfirmed; copy text") }) : steering ? /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-queue-tag", children: sdk.T("引导中…", "Steering…") }) : /* @__PURE__ */ jsxRuntime.jsxs(jsxRuntime.Fragment, { children: [
              state.running ? /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", disabled: busy, title: sdk.T("在当前任务的下一轮注入，不打断运行", "Inject at the next turn without interrupting"), onClick: () => act("steer", { id: item.id }), children: sdk.T("引导", "Steer") }) : /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", disabled: busy, onClick: () => act("send", { id: item.id }), children: sdk.T("发送", "Send") }),
              /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", disabled: busy, onClick: () => item.state === "queued" && edit(item), children: sdk.T("编辑", "Edit") })
            ] }),
            !sending && !steering && /* @__PURE__ */ jsxRuntime.jsx(
              "button",
              {
                type: "button",
                className: "danger",
                disabled: busy,
                onClick: () => item.state === "failed" ? dismiss(item.id) : act("remove", { id: item.id }),
                children: failed ? sdk.T("关闭", "Dismiss") : sdk.T("取消", "Cancel")
              }
            )
          ] })
        ] }, item.id);
      })
    ] });
  }
  function RunQueue({ api }) {
    react.useEffect(() => api.mount("composer-top", /* @__PURE__ */ jsxRuntime.jsx(QueueList, { api })), [api]);
    return null;
  }
  sdk.defineReact("run-queue", RunQueue);
})(GAH.jsxRuntime, GAH.React, GAH);
