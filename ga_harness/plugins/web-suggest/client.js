(function(jsxRuntime, react, sdk) {
  "use strict";
  GAH.useHostMeta ?? (GAH.useHostMeta = GAH.useHost);
  GAH.useHostSelector ?? (GAH.useHostSelector = (select) => select(GAH.useHost()));
  const NONE = { text: "" };
  const message = (error) => error instanceof Error ? error.message : String(error);
  function endedText({ reason, round, max }) {
    const why = reason === "limit" ? sdk.T(`已到 ${max} 轮上限`, `reached the ${max}-round limit`) : reason === "aborted" ? sdk.T("回复被停止", "the reply was stopped") : reason === "interrupted" ? sdk.T("回复没有正常完成，可能在等你回答", "the reply did not finish normally; it may be waiting for you") : reason === "autopilot" ? sdk.T("已开启自主推进或指挥家模式", "Autopilot or Conductor mode was turned on") : reason === "empty" ? sdk.T("没有可发送的下一条消息", "there was no next message to send") : reason === "unsupported" ? sdk.T("需要更新 GenericAgent", "GenericAgent needs an update") : sdk.T("模型或发送出错", "the model or sending failed");
    return sdk.T(`Loop 已结束（第 ${round} 轮）：${why}`, `Loop ended (round ${round}): ${why}`);
  }
  function Countdown({ until }) {
    const [now, setNow] = react.useState(Date.now);
    react.useEffect(() => {
      const timer = setInterval(() => setNow(Date.now()), 1e3);
      return () => clearInterval(timer);
    }, []);
    const left = Math.max(0, Math.ceil(until - now / 1e3));
    return /* @__PURE__ */ jsxRuntime.jsx(jsxRuntime.Fragment, { children: left >= 60 ? `${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")}` : sdk.T(`${left} 秒`, `${left}s`) });
  }
  function LoopControl({ api, sid, loop, ended, update }) {
    const [editing, setEditing] = react.useState(false), [goal, setGoal] = react.useState(""), [busy, setBusy] = react.useState(false);
    const [closed, setClosed] = react.useState();
    const set = async (value) => {
      if (busy) return;
      setBusy(true);
      try {
        update(await api.post("loop", { session_id: sid, goal: value }));
        setEditing(false);
        setGoal("");
        if (value !== null) setClosed(void 0);
      } catch (error) {
        const text = message(error);
        api.notice(/Autopilot/.test(text) ? sdk.T("请先关闭本对话的自主推进或指挥家模式", text) : /goal first/.test(text) ? sdk.T("请先填写 Loop 目标", text) : text);
      } finally {
        setBusy(false);
      }
    };
    const over = ended && !(closed && closed.reason === ended.reason && closed.round === ended.round) ? ended : void 0;
    return /* @__PURE__ */ jsxRuntime.jsxs(jsxRuntime.Fragment, { children: [
      /* @__PURE__ */ jsxRuntime.jsx(sdk.PluginSlot, { api, name: "composer-menu", children: /* @__PURE__ */ jsxRuntime.jsxs(
        "button",
        {
          type: "button",
          role: "menuitemcheckbox",
          className: "gah-menu-item",
          "aria-checked": !!loop,
          disabled: busy,
          title: sdk.T(
            "Loop：每次回复后由模型写出下一条消息并自动发送，最多 10 轮，会持续消耗 token",
            "Loop: after each reply the model writes the next message and sends it, for up to 10 rounds. Uses tokens each round."
          ),
          onClick: () => {
            if (loop) void set(null);
            else {
              setClosed(ended);
              setEditing(true);
            }
          },
          children: [
            /* @__PURE__ */ jsxRuntime.jsx("svg", { viewBox: "0 0 16 16", width: "14", height: "14", "aria-hidden": "true", children: /* @__PURE__ */ jsxRuntime.jsx(
              "path",
              {
                d: "M4 5.5h7.5L9.6 3.6M12 10.5H4.5l1.9 1.9M2.5 8.5v-1a2 2 0 0 1 1.5-2M13.5 7.5v1a2 2 0 0 1-1.5 2",
                fill: "none",
                stroke: "currentColor",
                strokeWidth: "1.4",
                strokeLinecap: "round",
                strokeLinejoin: "round"
              }
            ) }),
            /* @__PURE__ */ jsxRuntime.jsx("span", { children: "Loop" }),
            loop ? /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-menu-check", style: { flex: "none" }, children: "✓" }) : null
          ]
        }
      ) }),
      (loop || editing || over) && /* @__PURE__ */ jsxRuntime.jsx(sdk.PluginSlot, { api, name: "composer-top", children: /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-loop-bar", role: "group", "aria-label": "Loop", children: loop ? /* @__PURE__ */ jsxRuntime.jsxs(jsxRuntime.Fragment, { children: [
        /* @__PURE__ */ jsxRuntime.jsxs("b", { children: [
          "Loop ",
          loop.round,
          "/",
          loop.max
        ] }),
        /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-loop-text", title: loop.next || loop.goal, children: loop.until ? /* @__PURE__ */ jsxRuntime.jsxs(jsxRuntime.Fragment, { children: [
          /* @__PURE__ */ jsxRuntime.jsx(Countdown, { until: loop.until }),
          sdk.T(" 后发送：", " until sending: "),
          loop.next
        ] }) : loop.goal }),
        /* @__PURE__ */ jsxRuntime.jsx(
          "button",
          {
            type: "button",
            disabled: busy,
            title: sdk.T("不再自动发送；正在进行的回复不受影响", "Stop sending; a reply in progress continues"),
            onClick: () => void set(null),
            children: sdk.T("停止 Loop", "Stop Loop")
          }
        )
      ] }) : editing ? /* @__PURE__ */ jsxRuntime.jsxs(jsxRuntime.Fragment, { children: [
        /* @__PURE__ */ jsxRuntime.jsx("b", { children: "Loop" }),
        /* @__PURE__ */ jsxRuntime.jsx(
          "input",
          {
            autoFocus: true,
            value: goal,
            disabled: busy,
            "aria-label": sdk.T("Loop 目标", "Loop goal"),
            placeholder: sdk.T("目标（留空则沿用对话中的目标）", "Goal (leave empty to follow the chat)"),
            onChange: (event) => setGoal(event.target.value),
            onKeyDown: (event) => {
              if (event.nativeEvent.isComposing || event.nativeEvent.keyCode === 229) return;
              if (event.key === "Enter") void set(goal.trim());
              else if (event.key === "Escape") setEditing(false);
              else return;
              event.preventDefault();
              event.stopPropagation();
            }
          }
        ),
        /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", disabled: busy, onClick: () => void set(goal.trim()), children: sdk.T("开始", "Start") }),
        /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", disabled: busy, onClick: () => setEditing(false), children: sdk.T("取消", "Cancel") })
      ] }) : over ? /* @__PURE__ */ jsxRuntime.jsxs(jsxRuntime.Fragment, { children: [
        /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-loop-text", role: "status", children: endedText(over) }),
        /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", onClick: () => setClosed(over), children: sdk.T("知道了", "Dismiss") })
      ] }) : null }) })
    ] });
  }
  function WebSuggest({ api }) {
    var _a;
    const { state } = sdk.useHostMeta();
    const sid = state.session_id, running = !!state.running, model = (_a = state.models) == null ? void 0 : _a.current;
    const [answer, setAnswer] = react.useState(NONE);
    react.useEffect(() => {
      setAnswer(NONE);
      if (!sid) return;
      let latest = 0;
      const load = () => {
        const id = ++latest;
        const settle = (value) => {
          if (id === latest) setAnswer(value);
        };
        api.post("current", { session_id: sid }).then(settle, () => settle(NONE));
      };
      const off = api.on("changed", (data) => {
        if (data.session_id === sid) load();
      });
      load();
      return () => {
        latest = -1;
        off();
      };
    }, [api, sid, model]);
    const text = running ? "" : answer.text;
    const outdated = !running && !!answer.unsupported;
    const hint = text ? `${text}  [Tab]` : outdated ? sdk.T("更新 GenericAgent 后才能使用下一句建议", "Update GenericAgent to get next-message suggestions") : "";
    react.useEffect(() => {
      sdk.host.emit("composer-hint", hint);
      return () => {
        sdk.host.emit("composer-hint", "");
      };
    }, [hint]);
    react.useEffect(() => api.onHost("composer-key", (event) => {
      if (!hint || !sid || event.defaultPrevented || event.currentTarget.value) return;
      if (event.nativeEvent.isComposing || event.nativeEvent.keyCode === 229) return;
      if (event.shiftKey || event.ctrlKey || event.altKey || event.metaKey) return;
      if (event.key === "Tab" && text) sdk.host.emit("draft", text);
      else if (event.key === "Escape") {
        setAnswer(({ loop, ended }) => ({ text: "", loop, ended }));
        void api.post("dismiss", { session_id: sid }).catch(() => {
        });
      } else return;
      event.preventDefault();
      event.stopPropagation();
    }), [api, sid, hint, text]);
    return sid ? /* @__PURE__ */ jsxRuntime.jsx(LoopControl, { api, sid, loop: answer.loop, ended: answer.ended, update: setAnswer }, sid) : null;
  }
  sdk.defineReact("web-suggest", WebSuggest);
})(GAH.jsxRuntime, GAH.React, GAH);
