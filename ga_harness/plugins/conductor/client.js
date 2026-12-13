(function(jsxRuntime, react, sdk) {
  "use strict";
  const statuses = ["pending", "answered", "resolved"];
  const limit = 12;
  const maxAnswer = 4e3;
  const viewId = "conductor-questions";
  const title = (n) => `${sdk.T("问题单", "Questions")} (${n})`;
  const statusName = (status) => ({
    pending: sdk.T("待回复", "Pending"),
    answered: sdk.T("已回复", "Answered"),
    resolved: sdk.T("已解决", "Resolved")
  })[status];
  const keyOf = (q) => JSON.stringify([q.parent, q.id, q.round ?? 1]);
  const roundName = (n) => sdk.T(`第 ${n} 轮`, `Round ${n}`);
  const canReply = (q) => q.status === "pending" && !q.disabled && !!q.parent && !!q.id && (q.round === void 0 || Number.isSafeInteger(q.round) && q.round > 0);
  function useReplies(api) {
    const [drafts, setDrafts] = react.useState({});
    const locked = react.useRef(/* @__PURE__ */ new Set());
    const [change, setChange] = react.useState(0);
    function update(key, reply) {
      setDrafts((old) => ({ ...old, [key]: reply }));
    }
    function refresh() {
      setChange((n) => n + 1);
      void sdk.host.refresh().catch((error) => sdk.host.report(error));
    }
    async function send(q) {
      var _a;
      const key = keyOf(q), text = ((_a = drafts[key]) == null ? void 0 : _a.text) ?? "";
      if (!canReply(q) || !text.trim() || text.length > maxAnswer || locked.current.has(key)) return;
      locked.current.add(key);
      update(key, { text, sending: true });
      try {
        const result = await api.post("question_answer", {
          session_id: q.parent,
          question_id: q.id,
          round: q.round,
          answer: text.trim()
        });
        if (result.ok !== true) throw new Error(result.error || sdk.T("回复未确认，请检查最新轮次", "Reply not confirmed. Check the latest round."));
        update(key, { text: "", sent: true });
      } catch (error) {
        locked.current.delete(key);
        update(key, { text, error: sdk.errorText(error) });
        if (!api.signal.aborted) api.notice(`${sdk.T("回复失败", "Reply failed")} #${q.id} · ${roundName(q.round ?? 1)}: ${sdk.errorText(error)}`);
      }
      refresh();
    }
    return { drafts, update, send, change, refresh };
  }
  function QuestionCenter({ api, summary, parent }) {
    var _a;
    const replies = useReplies(api);
    const { state, switchingSession, changing } = sdk.useHost();
    const { busy, run } = sdk.useOperation(api, !!state.parallel_runs);
    const [target, setTarget] = react.useState();
    const page = sdk.pages.current(sdk.usePages());
    const chat = sdk.useViews().active === sdk.CHAT_VIEW && !page;
    const sid = state.session_id;
    function open(q) {
      const id = q.parent;
      const snapshot = sdk.host.getSnapshot();
      if (!id || snapshot.switchingSession || snapshot.changing) return;
      if (snapshot.state.session_id === id) {
        setTarget(q);
        return;
      }
      void run(async () => {
        var _a2;
        const finish = api.beginSessionSwitch({ id, title: q.session_title || id });
        try {
          const next = await api.host.post("/api/sessions", { action: "select", id });
          if (api.signal.aborted) return;
          if (next.session_id !== id) throw new Error(sdk.T("未能打开原会话", "Could not open the original session"));
          api.setState(next, true);
          if (((_a2 = sdk.pages.current()) == null ? void 0 : _a2.id) === api.name) setTarget(q);
        } finally {
          finish();
        }
      });
    }
    react.useLayoutEffect(() => {
      if (!target) return;
      if (target.parent !== sid) {
        setTarget(void 0);
        return;
      }
      sdk.views.select(sdk.CHAT_VIEW);
      sdk.pages.home();
      if (!canReply(target) || parent !== sid) setTarget(void 0);
    }, [target, sid, parent]);
    const sent = target && ((_a = replies.drafts[keyOf(target)]) == null ? void 0 : _a.sent);
    react.useEffect(() => {
      if (sent) setTarget(void 0);
    }, [sent]);
    const link = { open, busy: !!switchingSession || busy, current: !switchingSession && !changing ? sid : void 0 };
    return /* @__PURE__ */ jsxRuntime.jsxs(jsxRuntime.Fragment, { children: [
      parent && /* @__PURE__ */ jsxRuntime.jsx(SessionQuestions, { api, summary, replies, parent }),
      parent && chat && !switchingSession && (!!summary.by_session[parent] || !!target) && /* @__PURE__ */ jsxRuntime.jsx(sdk.PluginSlot, { api, name: "composer-top", children: /* @__PURE__ */ jsxRuntime.jsx(
        ChatQuestions,
        {
          api,
          summary,
          replies,
          parent,
          target: (target == null ? void 0 : target.parent) === parent ? target : void 0,
          select: setTarget
        },
        parent
      ) }),
      /* @__PURE__ */ jsxRuntime.jsx(sdk.PagePanel, { api, label: title(summary.pending), icon: "conductor-questions", order: 10, children: /* @__PURE__ */ jsxRuntime.jsx(Board, { api, summary, replies, link }) })
    ] });
  }
  function SessionQuestions(props) {
    const { api, parent, summary } = props;
    const pending = summary.by_session[parent] ?? 0;
    const visible = sdk.useViews().active === viewId;
    const covered = !!sdk.pages.current(sdk.usePages());
    const unregister = react.useRef(void 0);
    react.useLayoutEffect(() => {
      unregister.current = sdk.views.register({ id: viewId, order: 4, label: title(pending), composer: false });
    }, [pending]);
    react.useLayoutEffect(() => () => {
      var _a;
      return (_a = unregister.current) == null ? void 0 : _a.call(unregister);
    }, []);
    react.useLayoutEffect(() => sdk.views.select(viewId), [parent]);
    return /* @__PURE__ */ jsxRuntime.jsx(sdk.PluginSlot, { api, name: "view", children: /* @__PURE__ */ jsxRuntime.jsx("section", { className: "gah-view", id: "gah-view-" + viewId, role: "tabpanel", "aria-labelledby": "gah-view-tab-" + viewId, hidden: !visible, children: visible && /* @__PURE__ */ jsxRuntime.jsx(Board, { ...props, covered }, parent) }) });
  }
  function useQuestionList({ api, summary, replies, parent }, covered = false, seek) {
    const [status, setStatus] = react.useState("pending");
    const [offset, setOffset] = react.useState(0);
    const [data, setData] = react.useState();
    const [loading, setLoading] = react.useState(true);
    const [error, setError] = react.useState("");
    const pending = parent ? summary.by_session[parent] ?? 0 : summary.pending;
    react.useEffect(() => {
      if (covered) return;
      let stale = false;
      setLoading(true);
      setError("");
      const scope = parent ? { session_id: parent } : {};
      api.post("questions", { ...scope, status, offset, limit }).then((result) => {
        if (stale) return;
        if (offset && offset >= result.total) {
          setOffset(Math.max(0, Math.ceil(result.total / limit) - 1) * limit);
          setData(void 0);
          return;
        }
        if (seek && !result.items.some((q) => keyOf(q) === seek) && offset + limit < result.total) {
          setOffset(offset + limit);
          setData(void 0);
          return;
        }
        setData(result);
        setLoading(false);
      }).catch((reason) => {
        if (stale) return;
        setError(sdk.errorText(reason));
        setLoading(false);
      });
      return () => {
        stale = true;
      };
    }, [api, parent, covered, status, offset, summary.revision, pending, replies.change, seek]);
    function navigate(next, start) {
      if (next === status && start === offset) return;
      setStatus(next);
      setOffset(start);
      setLoading(true);
      setError("");
      setData(void 0);
    }
    return { status, offset, data, loading, error, pending, navigate };
  }
  function ChatQuestions({ target, select, ...props }) {
    const { parent, replies } = props;
    const seek = target && keyOf(target);
    const { data, loading, error, offset, navigate, pending } = useQuestionList(props, false, seek);
    const items = (data == null ? void 0 : data.items.filter((q) => {
      var _a;
      return q.parent === parent && !((_a = replies.drafts[keyOf(q)]) == null ? void 0 : _a.sent);
    })) ?? [];
    const quoted = seek && items.find((q) => keyOf(q) === seek && canReply(q));
    const cancel = () => select(void 0);
    const label2 = sdk.T("引用问题", "Quote a question");
    if (!target && !error && !loading && !items.length && !offset) return null;
    return /* @__PURE__ */ jsxRuntime.jsxs("section", { className: "gah-questions gq-chat", "aria-label": label2, "aria-busy": loading, children: [
      error && /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gq-error", role: "alert", children: [
        error,
        /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", onClick: replies.refresh, children: sdk.T("重试", "Retry") })
      ] }),
      target ? quoted && !error ? /* @__PURE__ */ jsxRuntime.jsx(QuestionRow, { q: quoted, replies, chat: true, cancel }, seek) : /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gq-meta", children: [
        !error && /* @__PURE__ */ jsxRuntime.jsx("span", { role: "status", children: loading ? sdk.T("正在核对问题…", "Checking question…") : sdk.T("该问题已更新或无法回复，请重新选择。", "This question changed or is unavailable. Select again.") }),
        /* @__PURE__ */ jsxRuntime.jsx("button", { className: "gq-chat-cancel", type: "button", onClick: cancel, children: sdk.T("取消", "Cancel") })
      ] }) : /* @__PURE__ */ jsxRuntime.jsxs(jsxRuntime.Fragment, { children: [
        /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gq-chat-list", children: [
          /* @__PURE__ */ jsxRuntime.jsxs("strong", { children: [
            label2,
            " (",
            (data == null ? void 0 : data.total) ?? pending,
            ")"
          ] }),
          items.map((q) => /* @__PURE__ */ jsxRuntime.jsxs(
            "button",
            {
              type: "button",
              className: "gq-chat-pick",
              disabled: !canReply(q),
              title: q.question,
              onClick: () => select(q),
              children: [
                q.round != null && /* @__PURE__ */ jsxRuntime.jsxs("span", { children: [
                  roundName(q.round),
                  " · "
                ] }),
                q.question
              ]
            },
            keyOf(q)
          ))
        ] }),
        data && /* @__PURE__ */ jsxRuntime.jsx(Pager, { total: data.total, offset, move: (start) => navigate("pending", start) })
      ] })
    ] });
  }
  function Board({ covered, link, ...props }) {
    const { replies } = props;
    const { status, offset, data, loading, error, pending, navigate } = useQuestionList(props, covered);
    const refresh = sdk.T("刷新问题单", "Refresh questions");
    return /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-questions", children: [
      /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gq-bar", children: [
        /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gq-filters", role: "group", "aria-label": sdk.T("问题状态", "Question status"), children: statuses.map((s) => /* @__PURE__ */ jsxRuntime.jsxs("button", { type: "button", "aria-pressed": status === s, onClick: () => navigate(s, 0), children: [
          statusName(s),
          " ",
          /* @__PURE__ */ jsxRuntime.jsx("span", { children: (data == null ? void 0 : data.counts[s]) ?? (s === "pending" ? pending : "·") })
        ] }, s)) }),
        /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", className: "gq-refresh", title: refresh, "aria-label": refresh, disabled: loading, onClick: replies.refresh, children: /* @__PURE__ */ jsxRuntime.jsx(sdk.Icon, { name: "refresh" }) })
      ] }),
      /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gq-scroll", "aria-busy": loading, children: [
        error && /* @__PURE__ */ jsxRuntime.jsxs("div", { role: "alert", className: "gq-error", children: [
          sdk.T("问题加载失败：", "Could not load questions: "),
          error,
          " ",
          /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", onClick: replies.refresh, children: sdk.T("重试", "Retry") })
        ] }),
        loading && !data && /* @__PURE__ */ jsxRuntime.jsx("p", { className: "gq-empty", role: "status", children: sdk.T("正在加载问题…", "Loading questions…") }),
        (data == null ? void 0 : data.total) === 0 && /* @__PURE__ */ jsxRuntime.jsx("p", { className: "gq-empty", role: "status", children: status === "pending" ? sdk.T("暂无待回复问题", "No questions awaiting a reply") : status === "answered" ? sdk.T("暂无已回复问题", "No answered questions") : sdk.T("暂无已解决问题", "No resolved questions") }),
        data == null ? void 0 : data.items.map((q) => /* @__PURE__ */ jsxRuntime.jsx(QuestionRow, { q, replies, link }, keyOf(q))),
        data && /* @__PURE__ */ jsxRuntime.jsx(Pager, { total: data.total, offset, move: (start) => navigate(status, start) })
      ] }, `${status}:${offset}`)
    ] });
  }
  function Pager({ total, offset, move }) {
    return total > limit && /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gq-pages", children: [
      /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", "aria-label": sdk.T("上一页", "Previous page"), disabled: !offset, onClick: () => move(offset - limit), children: /* @__PURE__ */ jsxRuntime.jsx(sdk.Icon, { name: "chevron-left" }) }),
      /* @__PURE__ */ jsxRuntime.jsxs("span", { children: [
        offset / limit + 1,
        " / ",
        Math.ceil(total / limit)
      ] }),
      /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", "aria-label": sdk.T("下一页", "Next page"), disabled: offset + limit >= total, onClick: () => move(offset + limit), children: /* @__PURE__ */ jsxRuntime.jsx(sdk.Icon, { name: "chevron-right" }) })
    ] });
  }
  function Stamp({ seconds }) {
    const date = new Date(seconds * 1e3);
    return /* @__PURE__ */ jsxRuntime.jsx("time", { dateTime: date.toISOString(), title: date.toLocaleString(), children: date.toLocaleString(sdk.T("zh-CN", "en"), { dateStyle: "medium", timeStyle: "short" }) });
  }
  function QuestionRow({ q, replies, link, chat = false, cancel }) {
    var _a, _b;
    const key = keyOf(q), draft = replies.drafts[key];
    const text = (draft == null ? void 0 : draft.text) ?? "";
    const pending = q.status === "pending" && !(draft == null ? void 0 : draft.sent);
    const editable = pending && canReply(q);
    const reply = sdk.T("回复并执行", "Reply and run");
    const controls = editable && /* @__PURE__ */ jsxRuntime.jsxs(jsxRuntime.Fragment, { children: [
      /* @__PURE__ */ jsxRuntime.jsx(
        "textarea",
        {
          rows: 2,
          maxLength: maxAnswer,
          value: text,
          disabled: draft == null ? void 0 : draft.sending,
          "aria-label": `${sdk.T("回复", "Reply")}: ${q.question}`,
          placeholder: sdk.T("输入回复…", "Write a reply…"),
          onChange: (e) => replies.update(key, { text: e.target.value })
        }
      ),
      (draft == null ? void 0 : draft.error) && /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gq-error", role: "alert", children: [
        sdk.T("回复失败：", "Reply failed: "),
        draft.error
      ] }),
      /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gq-actions", children: [
        /* @__PURE__ */ jsxRuntime.jsxs("span", { className: text.length > maxAnswer ? "gq-error" : "", children: [
          text.length,
          " / ",
          maxAnswer
        ] }),
        /* @__PURE__ */ jsxRuntime.jsx(
          "button",
          {
            type: chat ? "button" : "submit",
            disabled: (draft == null ? void 0 : draft.sending) || !text.trim() || text.length > maxAnswer,
            className: chat ? "gq-chat-send" : void 0,
            onClick: chat ? () => void replies.send(q) : void 0,
            children: (draft == null ? void 0 : draft.sending) ? sdk.T("正在提交…", "Sending…") : reply
          }
        )
      ] })
    ] });
    return /* @__PURE__ */ jsxRuntime.jsxs("article", { className: "gq-row", children: [
      /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gq-meta", children: [
        /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gq-status" + (pending ? " pending" : ""), children: statusName((draft == null ? void 0 : draft.sent) && q.status === "pending" ? "answered" : q.status) }),
        /* @__PURE__ */ jsxRuntime.jsxs("span", { className: "gq-source", children: [
          q.project_name && /* @__PURE__ */ jsxRuntime.jsxs(jsxRuntime.Fragment, { children: [
            q.project_name,
            " / "
          ] }),
          q.session_title || q.parent,
          q.session_title && /* @__PURE__ */ jsxRuntime.jsxs("small", { children: [
            " · ",
            q.parent
          ] })
        ] }),
        q.task_id && /* @__PURE__ */ jsxRuntime.jsxs("span", { children: [
          sdk.T("任务", "Task"),
          " ",
          q.task_id
        ] }),
        q.round != null && /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gq-round", children: roundName(q.round) }),
        /* @__PURE__ */ jsxRuntime.jsx(Stamp, { seconds: q.created }),
        link && /* @__PURE__ */ jsxRuntime.jsx(
          "button",
          {
            type: "button",
            className: "gq-go-chat",
            disabled: !q.parent || link.busy && link.current !== q.parent,
            onClick: () => link.open(q),
            children: sdk.T("去对话", "Go to chat")
          }
        ),
        cancel && /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", className: "gq-chat-cancel", onClick: cancel, children: sdk.T("取消", "Cancel") })
      ] }),
      /* @__PURE__ */ jsxRuntime.jsx("h3", { children: q.question }),
      q.context && /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gq-context", children: [
        /* @__PURE__ */ jsxRuntime.jsx("strong", { children: sdk.T("背景", "Context") }),
        " ",
        q.context
      ] }),
      !!((_a = q.history) == null ? void 0 : _a.length) && /* @__PURE__ */ jsxRuntime.jsxs("details", { className: "gq-rounds", children: [
        /* @__PURE__ */ jsxRuntime.jsxs("summary", { children: [
          sdk.T("历史问答", "Previous rounds"),
          " (",
          q.history.length,
          ")"
        ] }),
        q.history.map((item, index) => /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gq-history", children: [
          /* @__PURE__ */ jsxRuntime.jsx("strong", { children: roundName(item.round ?? index + 1) }),
          /* @__PURE__ */ jsxRuntime.jsx("div", { children: item.question }),
          item.context && /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gq-context", children: item.context }),
          item.answer && /* @__PURE__ */ jsxRuntime.jsxs("div", { children: [
            /* @__PURE__ */ jsxRuntime.jsx("strong", { children: sdk.T("回复", "Reply") }),
            item.answer
          ] })
        ] }, item.round ?? index))
      ] }),
      !!((_b = q.options) == null ? void 0 : _b.length) && /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gq-options", children: q.options.map((option, i) => editable ? /* @__PURE__ */ jsxRuntime.jsx(
        "button",
        {
          type: "button",
          "aria-pressed": text === option,
          disabled: draft == null ? void 0 : draft.sending,
          onClick: () => replies.update(key, { text: option }),
          children: option
        },
        i
      ) : /* @__PURE__ */ jsxRuntime.jsx("span", { children: option }, i)) }),
      (q.answer || q.answered_at) && /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gq-history", children: [
        /* @__PURE__ */ jsxRuntime.jsx("strong", { children: sdk.T("回复", "Reply") }),
        q.answered_at && /* @__PURE__ */ jsxRuntime.jsx(Stamp, { seconds: q.answered_at }),
        /* @__PURE__ */ jsxRuntime.jsx("div", { children: q.answer })
      ] }),
      (q.resolution || q.resolved_at) && /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gq-history", children: [
        /* @__PURE__ */ jsxRuntime.jsx("strong", { children: sdk.T("解决结果", "Resolution") }),
        q.resolved_at && /* @__PURE__ */ jsxRuntime.jsx(Stamp, { seconds: q.resolved_at }),
        /* @__PURE__ */ jsxRuntime.jsx("div", { children: q.resolution })
      ] }),
      pending && !editable && /* @__PURE__ */ jsxRuntime.jsx("p", { className: "gq-disabled", children: sdk.T("此问题暂不可回复", "Replies are disabled for this question") }),
      editable && (chat ? /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gq-reply gq-chat-reply", children: controls }) : /* @__PURE__ */ jsxRuntime.jsx("form", { className: "gq-reply", onSubmit: (e) => {
        e.preventDefault();
        void replies.send(q);
      }, children: controls }))
    ] });
  }
  function receiptLabel(state) {
    switch (state) {
      case "pending":
        return sdk.T("待子任务接收", "Awaiting task receipt");
      case "received":
        return sdk.T("子任务已接收", "Received by task");
      case "unused":
        return sdk.T("子任务未接收", "Unused by task");
      case "unconfirmed":
        return sdk.T("运行结束，接收未确认", "Run ended without confirmation");
    }
  }
  const REFLECT_TERMINAL = /* @__PURE__ */ new Set(["done", "stopped", "error", "interrupted"]);
  const REFLECT_STATUS = {
    starting: ["启动中", "Starting"],
    sleeping: ["监听中", "Watching"],
    pending: ["等待唤醒", "Pending"],
    submitting: ["唤醒中", "Submitting"],
    waiting: ["等待回执", "Waiting for result"],
    callback: ["回调中", "Callback"],
    stopped: ["已停止", "Stopped"],
    done: ["已完成", "Done"],
    error: ["出错", "Error"],
    interrupted: ["已中断", "Interrupted"]
  };
  const PROGRESS_STATUS = {
    active: ["推进中", "Active"],
    waiting_children: ["等待子任务", "Waiting for tasks"],
    waiting_external: ["等待外部事件", "Waiting for event"],
    idle_backoff: ["空转退避", "Idle backoff"],
    paused: ["已暂停", "Paused"],
    blocked: ["需要用户处理", "Blocked"],
    done: ["已完成", "Done"]
  };
  const STATUS = {
    running: ["运行中", "Running"],
    done: ["已完成", "Done"],
    error: ["出错", "Error"],
    aborted: ["已取消", "Cancelled"],
    interrupted: ["已中断", "Interrupted"],
    failed: ["失败", "Failed"],
    cancelled: ["已取消", "Cancelled"]
  };
  const REVIEW = {
    pending: ["待验收", "Awaiting review"],
    verified: ["已验收", "Verified"],
    needs_work: ["需返工", "Needs work"]
  };
  const label = (map, key) => key ? map[key] ? sdk.T(map[key][0], map[key][1]) : key : "";
  function formatRemaining(expires) {
    if (expires == null) return ["永久", "Permanent"];
    if (!expires) return null;
    const sec = Math.max(0, Math.round(expires - Date.now() / 1e3));
    if (sec <= 0) return ["已到期", "Expired"];
    if (sec < 60) return [`剩余 ${sec}s`, `${sec}s left`];
    const mins = Math.floor(sec / 60);
    if (mins < 60) return [`剩余 ${mins}m`, `${mins}m left`];
    const hours = Math.floor(mins / 60);
    const remMins = mins % 60;
    if (hours < 48) return [remMins ? `剩余 ${hours}h ${remMins}m` : `剩余 ${hours}h`, remMins ? `${hours}h ${remMins}m left` : `${hours}h left`];
    const days = Math.floor(hours / 24);
    const remHours = hours % 24;
    return [remHours ? `剩余 ${days}d ${remHours}h` : `剩余 ${days}d`, remHours ? `${days}d ${remHours}h left` : `${days}d left`];
  }
  function useConductor(api) {
    const { state } = sdk.useHost();
    const [busy, setBusy] = react.useState(false);
    const data = state.conductor;
    const sid = state.session_id;
    const run = async (path, body) => {
      if (!sid) return;
      setBusy(true);
      try {
        await api.post(path, { session_id: sid, ...body });
      } catch (error) {
        api.notice(String((error == null ? void 0 : error.message) || error));
      } finally {
        setBusy(false);
      }
    };
    const load = async (task) => {
      if (!sid) return null;
      try {
        return (await api.post("task", { session_id: sid, task_id: task.id })).task || null;
      } catch {
        return null;
      }
    };
    return { data, sid, busy, run, load };
  }
  function TaskRow({ task, busy, act, enter, load }) {
    var _a, _b, _c, _d, _e;
    const [open, setOpen] = react.useState(false);
    const [full, setFull] = react.useState(null);
    const stamp = [task.id, task.status, task.review || "", task.runs || 0, ((_a = task.result) == null ? void 0 : _a.length) || 0, ((_b = task.basis) == null ? void 0 : _b.length) || 0, task.result_complete, task.result_source].join("|");
    react.useEffect(() => {
      if (!open || !task.partial) {
        setFull(null);
        return;
      }
      let live = true;
      setFull(null);
      load(task).then((value) => {
        if (live) setFull(value);
      });
      return () => {
        live = false;
      };
    }, [open, task.partial, stamp]);
    const text = { ...task, ...full || {} };
    const terminal = task.status !== "running";
    const canResolve = terminal && !task.resolved && (task.status !== "done" || task.review === "verified");
    return /* @__PURE__ */ jsxRuntime.jsxs("div", { className: `gah-cd-task ${task.status}${task.resolved ? " resolved" : ""}`, "data-task": task.id, children: [
      /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-cd-row", children: [
        /* @__PURE__ */ jsxRuntime.jsxs("button", { type: "button", className: "gah-cd-head", "aria-expanded": open, onClick: () => setOpen(!open), children: [
          /* @__PURE__ */ jsxRuntime.jsx("span", { className: `gah-cd-dot ${task.status}` }),
          /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-cd-title", title: task.objective, children: task.title || task.id }),
          /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-cd-tag", children: label(STATUS, task.status) }),
          task.review && task.status === "done" ? /* @__PURE__ */ jsxRuntime.jsx("span", { className: `gah-cd-tag review ${task.review}`, children: label(REVIEW, task.review) }) : null,
          task.model || task.effort ? /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-cd-tag model", title: sdk.T("子任务模型 / 推理强度", "Task model / reasoning effort"), children: [task.model, task.effort].filter(Boolean).join(" · ") }) : null,
          task.resolved ? /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-cd-tag", children: sdk.T("已结案", "Resolved") }) : null
        ] }),
        /* @__PURE__ */ jsxRuntime.jsx(
          "button",
          {
            type: "button",
            className: "gah-cd-enter",
            disabled: busy,
            onClick: () => enter(task),
            title: sdk.T("进入该子任务的会话", "Open this task's chat"),
            "aria-label": sdk.T("进入会话", "Open chat"),
            children: /* @__PURE__ */ jsxRuntime.jsx("svg", { viewBox: "0 0 16 16", width: "13", height: "13", "aria-hidden": "true", children: /* @__PURE__ */ jsxRuntime.jsx("path", { d: "M6 3h7v7M13 3L4 12", stroke: "currentColor", strokeWidth: "1.6", fill: "none", strokeLinecap: "round", strokeLinejoin: "round" }) })
          }
        )
      ] }),
      open ? /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-cd-body", children: [
        /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-cd-field", children: [
          /* @__PURE__ */ jsxRuntime.jsx("b", { children: sdk.T("目标", "Objective") }),
          /* @__PURE__ */ jsxRuntime.jsx("p", { children: text.objective })
        ] }),
        ((_c = task.instructions) == null ? void 0 : _c.length) ? /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-cd-field", children: [
          /* @__PURE__ */ jsxRuntime.jsx("b", { children: sdk.T("最近的追加要求", "Recent instructions") }),
          task.instructions.map((item) => /* @__PURE__ */ jsxRuntime.jsxs("p", { children: [
            item.preview,
            " ",
            /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-cd-tag", children: receiptLabel(item.state) })
          ] }, item.id))
        ] }) : null,
        task.metrics ? /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-cd-meta", children: [
          sdk.T("本次运行 ", "Last run"),
          task.metrics.seconds == null ? "" : `${task.metrics.seconds.toFixed(1)}s · `,
          task.metrics.turns ?? 0,
          " ",
          sdk.T("轮", "turns"),
          " ",
          "·",
          " ",
          ((_d = task.metrics.usage) == null ? void 0 : _d.input) ?? 0,
          " in / ",
          ((_e = task.metrics.usage) == null ? void 0 : _e.output) ?? 0,
          " out"
        ] }) : null,
        task.failure_kind ? /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-cd-field error", children: /* @__PURE__ */ jsxRuntime.jsxs("p", { children: [
          task.failure_kind,
          task.retryable ? sdk.T("（可重试的基础设施故障）", " (retryable infrastructure failure)") : ""
        ] }) }) : null,
        text.result ? /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-cd-field", children: [
          /* @__PURE__ */ jsxRuntime.jsx("b", { children: sdk.T("结果", "Result") }),
          /* @__PURE__ */ jsxRuntime.jsx("p", { children: text.result })
        ] }) : null,
        terminal && text.result_complete === false ? /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-cd-field error", children: /* @__PURE__ */ jsxRuntime.jsx("p", { children: sdk.T("未收到完整最终交付；请补充报告或独立核对产物后再验收。", "No complete final delivery. Request a report or independently inspect artifacts before verifying.") }) }) : null,
        text.result_truncated || task.partial && !full ? /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-cd-hint", children: sdk.T("当前为摘要；完整内容可在子任务会话中查看。", "Preview only; open the task chat for full details.") }) : null,
        task.stage ? /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-cd-meta", children: sdk.T(`阶段 ${task.stage}`, `Stage ${task.stage}`) }) : null,
        text.error ? /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-cd-field error", children: [
          /* @__PURE__ */ jsxRuntime.jsx("b", { children: sdk.T("错误", "Error") }),
          /* @__PURE__ */ jsxRuntime.jsx("p", { children: text.error })
        ] }) : null,
        text.basis ? /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-cd-field", children: [
          /* @__PURE__ */ jsxRuntime.jsx("b", { children: sdk.T("验收依据", "Review basis") }),
          /* @__PURE__ */ jsxRuntime.jsx("p", { children: text.basis })
        ] }) : null,
        /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-cd-actions", children: [
          /* @__PURE__ */ jsxRuntime.jsx(
            "button",
            {
              type: "button",
              className: "primary",
              disabled: busy,
              onClick: () => enter(task),
              title: sdk.T("进入该子任务的会话", "Open this task's chat"),
              children: sdk.T("进入会话", "Open chat")
            }
          ),
          !terminal ? /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", className: "danger", disabled: busy, onClick: () => act("cancel", task), children: sdk.T("取消", "Cancel") }) : null,
          canResolve ? /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", disabled: busy, onClick: () => act("resolve", task), children: sdk.T("结案", "Resolve") }) : null
        ] })
      ] }) : null
    ] });
  }
  function ReflectRow({ item, busy, stop }) {
    const [open, setOpen] = react.useState(item.status === "error" || item.status === "interrupted");
    const active = !REFLECT_TERMINAL.has(item.status);
    const dotClass = active ? "running" : item.status;
    const cadence = item.once ? sdk.T("单次", "Once") : `${item.interval ?? 5}s`;
    const rem = active ? formatRemaining(item.expires) : null;
    const expText = item.expires ? new Date(item.expires * 1e3).toLocaleString() : "";
    return /* @__PURE__ */ jsxRuntime.jsxs("div", { className: `gah-cd-task${active ? "" : " resolved"}`, children: [
      /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-cd-row", children: [
        /* @__PURE__ */ jsxRuntime.jsxs("button", { type: "button", className: "gah-cd-head", "aria-expanded": open, onClick: () => setOpen(!open), children: [
          /* @__PURE__ */ jsxRuntime.jsx("span", { className: `gah-cd-dot ${dotClass}` }),
          /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-cd-title", children: item.title || item.id }),
          /* @__PURE__ */ jsxRuntime.jsxs("span", { className: "gah-cd-tag model", title: sdk.T("检查周期 / 已触发次数", "Poll interval / trigger count"), children: [
            cadence,
            (item.triggers ?? 0) > 0 ? ` · #${item.triggers}` : ""
          ] }),
          /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-cd-tag", children: label(REFLECT_STATUS, item.status) })
        ] }),
        active ? /* @__PURE__ */ jsxRuntime.jsx(
          "button",
          {
            type: "button",
            className: "gah-cd-enter stop",
            disabled: busy,
            onClick: () => stop(item),
            title: sdk.T("停止监听", "Stop source"),
            "aria-label": sdk.T("停止监听", "Stop source"),
            children: /* @__PURE__ */ jsxRuntime.jsx("svg", { viewBox: "0 0 16 16", width: "13", height: "13", "aria-hidden": "true", children: /* @__PURE__ */ jsxRuntime.jsx("rect", { x: "4", y: "4", width: "8", height: "8", rx: "1.5", fill: "currentColor" }) })
          }
        ) : null
      ] }),
      open ? /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-cd-body", children: [
        /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-cd-meta", children: [
          /* @__PURE__ */ jsxRuntime.jsx("span", { children: item.once ? sdk.T("单次触发", "One-shot") : sdk.T(`每 ${item.interval ?? 5}s 检查`, `Every ${item.interval ?? 5}s`) }),
          /* @__PURE__ */ jsxRuntime.jsx("span", { children: sdk.T(`已触发 ${item.triggers ?? 0} 次`, `Triggered ${item.triggers ?? 0}x`) }),
          rem ? /* @__PURE__ */ jsxRuntime.jsx("span", { title: expText ? `${sdk.T("截止", "Expires")} ${expText}` : void 0, children: sdk.T(rem[0], rem[1]) }) : null,
          /* @__PURE__ */ jsxRuntime.jsx("code", { className: "gah-cd-id", children: item.id })
        ] }),
        item.instruction ? /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-cd-field", children: [
          /* @__PURE__ */ jsxRuntime.jsx("b", { children: sdk.T("触发动作", "Action") }),
          /* @__PURE__ */ jsxRuntime.jsx("p", { children: item.instruction })
        ] }) : null,
        item.error ? /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-cd-field error", children: [
          /* @__PURE__ */ jsxRuntime.jsx("b", { children: sdk.T("异常", "Error") }),
          /* @__PURE__ */ jsxRuntime.jsx("p", { children: item.error })
        ] }) : null,
        active ? /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-cd-actions", children: /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", className: "danger", disabled: busy, onClick: () => stop(item), children: sdk.T("停止监听", "Stop source") }) }) : null
      ] }) : null
    ] });
  }
  function Panel({ api }) {
    var _a, _b, _c;
    const { data, sid, busy, run, load } = useConductor(api);
    const [open, setOpen] = react.useState(null);
    const box = react.useRef(null);
    const pop = react.useRef(null);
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
        if (!((_a2 = box.current) == null ? void 0 : _a2.contains(event.target))) setOpen(null);
      };
      const key = (event) => {
        if (event.key === "Escape") setOpen(null);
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
      setOpen(null);
    }, [sid]);
    const [focus, setFocus] = react.useState(null);
    const [showResolved, setShowResolved] = react.useState(false);
    react.useEffect(() => {
      setShowResolved(false);
    }, [sid]);
    react.useEffect(() => {
      if (focus && (data == null ? void 0 : data.tasks.some((t) => t.id === focus.id && t.resolved))) setShowResolved(true);
    }, [focus]);
    react.useEffect(() => {
      const jump = (event) => {
        var _a2;
        const id = (_a2 = event.detail) == null ? void 0 : _a2.id;
        if (typeof id === "string" && id) {
          setOpen("tasks");
          setFocus({ id });
        }
      };
      window.addEventListener("gah:conductor-task", jump);
      return () => window.removeEventListener("gah:conductor-task", jump);
    }, []);
    react.useEffect(() => {
      var _a2;
      if (!focus || open !== "tasks") return;
      const row2 = [...((_a2 = pop.current) == null ? void 0 : _a2.querySelectorAll("[data-task]")) ?? []].find((el) => el.dataset.task === focus.id);
      if (!row2) return;
      row2.scrollIntoView({ block: "nearest" });
      row2.classList.add("flash");
      const timer = window.setTimeout(() => row2.classList.remove("flash"), 1600);
      return () => {
        window.clearTimeout(timer);
        row2.classList.remove("flash");
      };
    }, [focus, open, showResolved]);
    if (!data || !sid) return null;
    if ((_a = data.children) == null ? void 0 : _a[sid]) {
      return /* @__PURE__ */ jsxRuntime.jsxs("span", { className: "gah-cd-chip child", title: sdk.T("本会话由指挥家派发，结果会自动回报父会话", "Dispatched by a conductor; the result is reported back to the parent session"), children: [
        /* @__PURE__ */ jsxRuntime.jsx(Icon, {}),
        /* @__PURE__ */ jsxRuntime.jsx("span", { children: sdk.T("子任务", "Subtask") })
      ] });
    }
    const on = data.enabled.includes(sid);
    const active = !!((_b = data.active) == null ? void 0 : _b.includes(sid));
    const tasks = data.tasks.filter((t) => {
      var _a2, _b2;
      return ((_b2 = (_a2 = data.children) == null ? void 0 : _a2[t.child]) == null ? void 0 : _b2.parent) === sid;
    }).sort((a, b) => (b.created ?? 0) - (a.created ?? 0));
    const reflections = (data.reflections || []).filter((r) => r.parent === sid && !REFLECT_TERMINAL.has(r.status)).sort((a, b) => (b.created ?? 0) - (a.created ?? 0));
    const watching = reflections.length;
    const reflectOn = !!((_c = data.reflect) == null ? void 0 : _c.includes(sid));
    if (!on && !active && !tasks.length && !reflectOn && !watching) return null;
    const pending = tasks.filter((t) => !t.resolved);
    const resolved = tasks.filter((t) => t.resolved);
    const row = (task) => /* @__PURE__ */ jsxRuntime.jsx(TaskRow, { task, busy, act: (path, t) => run(path, { task_id: t.id }), enter, load }, task.id);
    const running = tasks.filter((t) => t.status === "running").length;
    const done = tasks.filter((t) => t.status !== "running").length;
    const progress = data.progress;
    const stageTotal = tasks.filter((t) => (t.stage ?? 1) === ((progress == null ? void 0 : progress.stage) ?? 1)).length;
    const showAutopilot = active;
    const showReflect = reflectOn || watching > 0;
    const showTasks = on || tasks.length > 0;
    const enter = async (task) => {
      setOpen(null);
      try {
        api.setState(await api.host.post("/api/sessions", { action: "select", id: task.child }), true);
        sdk.pages.home();
      } catch (error) {
        api.notice(String((error == null ? void 0 : error.message) || error));
      }
    };
    return /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-cd-group", ref: box, children: [
      showAutopilot ? /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-cd-anchor", children: [
        /* @__PURE__ */ jsxRuntime.jsxs(
          "button",
          {
            type: "button",
            className: `gah-cd-chip on${open === "autopilot" ? " open" : ""}`,
            "aria-expanded": open === "autopilot",
            "aria-haspopup": "dialog",
            onClick: () => setOpen(open === "autopilot" ? null : "autopilot"),
            title: sdk.T("自主推进状态", "Autopilot status"),
            children: [
              /* @__PURE__ */ jsxRuntime.jsx(AutopilotIcon, {}),
              /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-cd-label", children: sdk.T("自主推进", "Autopilot") }),
              progress ? /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-cd-tag", children: label(PROGRESS_STATUS, progress.status) }) : null,
              /* @__PURE__ */ jsxRuntime.jsx(Caret, {})
            ]
          }
        ),
        open === "autopilot" ? /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-cd", ref: pop, role: "dialog", "aria-label": sdk.T("自主推进", "Autopilot"), children: [
          /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-cd-bar", children: [
            /* @__PURE__ */ jsxRuntime.jsxs("span", { className: "gah-cd-badge", children: [
              /* @__PURE__ */ jsxRuntime.jsx(AutopilotIcon, {}),
              sdk.T("自主推进", "Autopilot")
            ] }),
            /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-cd-hint", children: sdk.T("未完成时自动续跑，直到完成或需你处理", "Continues across turns until done or awaiting your input") }),
            (progress == null ? void 0 : progress.status) === "paused" ? /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", className: "gah-cd-off", disabled: busy, onClick: () => run("active", { active: true }), children: sdk.T("恢复", "Resume") }) : (progress == null ? void 0 : progress.status) === "idle_backoff" ? /* @__PURE__ */ jsxRuntime.jsx("button", { type: "button", className: "gah-cd-off", disabled: busy, onClick: () => run("active", { active: true }), children: sdk.T("立即推进", "Continue now") }) : null
          ] }),
          !showTasks && data.persistence_error ? /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-cd-body gah-cd-field error", role: "alert", children: [
            /* @__PURE__ */ jsxRuntime.jsx("b", { children: sdk.T("状态尚未保存", "State is not saved") }),
            /* @__PURE__ */ jsxRuntime.jsx("p", { children: data.persistence_error })
          ] }) : null,
          progress ? /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-cd-body", children: [
            /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-cd-meta", children: [
              sdk.T("当前状态：", "Status: "),
              label(PROGRESS_STATUS, progress.status),
              progress.status === "idle_backoff" && progress.next_continue_at ? ` · ${sdk.T("下次推进 ", "Next ")}${new Date(progress.next_continue_at * 1e3).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}` : ""
            ] }),
            progress.goal ? /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-cd-field", children: [
              /* @__PURE__ */ jsxRuntime.jsx("b", { children: sdk.T("总目标", "Goal") }),
              /* @__PURE__ */ jsxRuntime.jsx("p", { children: progress.goal })
            ] }) : null,
            progress.next_step ? /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-cd-field", children: [
              /* @__PURE__ */ jsxRuntime.jsx("b", { children: sdk.T("下一步", "Next step") }),
              /* @__PURE__ */ jsxRuntime.jsx("p", { children: progress.next_step })
            ] }) : null,
            progress.reason ? /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-cd-field", children: [
              /* @__PURE__ */ jsxRuntime.jsx("b", { children: sdk.T("状态原因", "Reason") }),
              /* @__PURE__ */ jsxRuntime.jsx("p", { children: progress.reason })
            ] }) : null
          ] }) : /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-cd-empty", children: sdk.T("发送任务后将自动持续推进", "Send a message to start continuous execution") })
        ] }) : null
      ] }) : null,
      showReflect ? /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-cd-anchor", children: [
        /* @__PURE__ */ jsxRuntime.jsxs(
          "button",
          {
            type: "button",
            className: `gah-cd-chip${watching ? " on" : ""}${open === "reflect" ? " open" : ""}`,
            "aria-expanded": open === "reflect",
            "aria-haspopup": "dialog",
            onClick: () => setOpen(open === "reflect" ? null : "reflect"),
            title: sdk.T("反射事件源", "Reflect event sources"),
            children: [
              watching ? /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-cd-dot running" }) : /* @__PURE__ */ jsxRuntime.jsx(ReflectIcon, {}),
              /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-cd-label", children: sdk.T("事件源", "Sources") }),
              watching ? /* @__PURE__ */ jsxRuntime.jsx("span", { children: watching }) : null,
              /* @__PURE__ */ jsxRuntime.jsx(Caret, {})
            ]
          }
        ),
        open === "reflect" ? /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-cd", ref: pop, role: "dialog", "aria-label": sdk.T("反射事件源", "Reflect event sources"), children: [
          /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-cd-bar", children: [
            /* @__PURE__ */ jsxRuntime.jsxs("span", { className: "gah-cd-badge", children: [
              /* @__PURE__ */ jsxRuntime.jsx(ReflectIcon, {}),
              sdk.T("反射事件源", "Event sources")
            ] }),
            /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-cd-hint", children: reflections.length ? sdk.T(`监听中 ${watching} 个`, `${watching} watching`) : sdk.T("循环监听外部条件，触发时唤醒指挥家", "Watches conditions in a loop and wakes the conductor") })
          ] }),
          reflections.length ? /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-cd-list", children: reflections.map((r) => /* @__PURE__ */ jsxRuntime.jsx(ReflectRow, { item: r, busy, stop: (item) => run("reflect", { action: "stop", reflect_id: item.id }) }, r.id)) }) : /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-cd-empty", children: sdk.T("还没有事件源", "No event sources yet") })
        ] }) : null
      ] }) : null,
      showTasks ? /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-cd-anchor", children: [
        /* @__PURE__ */ jsxRuntime.jsxs(
          "button",
          {
            type: "button",
            className: `gah-cd-chip${on ? " on" : ""}${open === "tasks" ? " open" : ""}`,
            "aria-expanded": open === "tasks",
            "aria-haspopup": "dialog",
            onClick: () => setOpen(open === "tasks" ? null : "tasks"),
            title: sdk.T("指挥家子任务", "Conductor subtasks"),
            children: [
              running ? /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-cd-dot running" }) : /* @__PURE__ */ jsxRuntime.jsx(Icon, {}),
              /* @__PURE__ */ jsxRuntime.jsx("span", { children: tasks.length ? sdk.T(`任务 ${done}/${tasks.length}`, `Tasks ${done}/${tasks.length}`) : sdk.T("指挥家", "Conductor") }),
              on && !active && progress ? /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-cd-tag", children: label(PROGRESS_STATUS, progress.status) }) : null,
              /* @__PURE__ */ jsxRuntime.jsx(Caret, {})
            ]
          }
        ),
        open === "tasks" ? /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-cd", ref: pop, role: "dialog", "aria-label": sdk.T("指挥家", "Conductor"), children: [
          /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-cd-bar", children: [
            /* @__PURE__ */ jsxRuntime.jsxs("span", { className: "gah-cd-badge", children: [
              /* @__PURE__ */ jsxRuntime.jsx(Icon, {}),
              sdk.T("指挥家模式", "Conductor mode")
            ] }),
            /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-cd-hint", children: tasks.length ? sdk.T(`任务 ${tasks.length} · 运行中 ${running}/${data.limits.running}`, `${tasks.length} tasks · ${running}/${data.limits.running} running`) : sdk.T("只拆分、分派、验收，不亲自执行", "Splits, dispatches and reviews; does not execute itself") })
          ] }),
          data.persistence_error ? /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-cd-body gah-cd-field error", role: "alert", children: [
            /* @__PURE__ */ jsxRuntime.jsx("b", { children: sdk.T("状态尚未保存", "State is not saved") }),
            /* @__PURE__ */ jsxRuntime.jsx("p", { children: data.persistence_error })
          ] }) : null,
          (data.deliveries || []).filter((d) => (d.attempts || 0) >= 5).map((d) => /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-cd-body gah-cd-field error", role: "alert", children: [
            /* @__PURE__ */ jsxRuntime.jsx("b", { children: sdk.T("通知投递持续失败", "Notification delivery keeps failing") }),
            /* @__PURE__ */ jsxRuntime.jsxs("p", { children: [
              d.error,
              " (",
              d.attempts,
              ")"
            ] }),
            /* @__PURE__ */ jsxRuntime.jsxs("p", { children: [
              sdk.T("下次重试：", "Retry scheduled: "),
              d.retry_at ? new Date(d.retry_at * 1e3).toLocaleString() : "-"
            ] })
          ] }, d.id)),
          progress ? /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-cd-body", children: [
            /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-cd-meta", children: [
              sdk.T(`阶段 ${progress.stage} · 额度 ${stageTotal}/${data.limits.total}`, `Stage ${progress.stage} · quota ${stageTotal}/${data.limits.total}`),
              " ",
              "·",
              " ",
              label(PROGRESS_STATUS, progress.status),
              progress.status === "idle_backoff" && progress.next_continue_at ? ` · ${sdk.T("下次推进 ", "Next ")}${new Date(progress.next_continue_at * 1e3).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}` : ""
            ] }),
            progress.goal ? /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-cd-field", children: [
              /* @__PURE__ */ jsxRuntime.jsx("b", { children: sdk.T("总目标", "Goal") }),
              /* @__PURE__ */ jsxRuntime.jsx("p", { children: progress.goal })
            ] }) : null,
            progress.next_step ? /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-cd-field", children: [
              /* @__PURE__ */ jsxRuntime.jsx("b", { children: sdk.T("下一步", "Next step") }),
              /* @__PURE__ */ jsxRuntime.jsx("p", { children: progress.next_step })
            ] }) : null,
            progress.reason ? /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-cd-field", children: [
              /* @__PURE__ */ jsxRuntime.jsx("b", { children: sdk.T("状态原因", "Reason") }),
              /* @__PURE__ */ jsxRuntime.jsx("p", { children: progress.reason })
            ] }) : null
          ] }) : null,
          tasks.length ? /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-cd-list", children: [
            pending.map(row),
            resolved.length ? /* @__PURE__ */ jsxRuntime.jsxs("button", { type: "button", className: "gah-cd-fold", "aria-expanded": showResolved, onClick: () => setShowResolved(!showResolved), children: [
              /* @__PURE__ */ jsxRuntime.jsx(Caret, {}),
              /* @__PURE__ */ jsxRuntime.jsx("span", { children: sdk.T(`已结案 ${resolved.length} 个`, `${resolved.length} resolved`) })
            ] }) : null,
            showResolved ? resolved.map(row) : null
          ] }) : /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-cd-empty", children: sdk.T("还没有子任务", "No tasks yet") })
        ] }) : null
      ] }) : null
    ] });
  }
  const Caret = () => /* @__PURE__ */ jsxRuntime.jsx("svg", { className: "gah-cd-caret", viewBox: "0 0 10 10", width: "9", height: "9", "aria-hidden": "true", children: /* @__PURE__ */ jsxRuntime.jsx("path", { d: "M2 3.5l3 3 3-3", stroke: "currentColor", strokeWidth: "1.4", fill: "none", strokeLinecap: "round" }) });
  const ReflectIcon = () => /* @__PURE__ */ jsxRuntime.jsxs("svg", { className: "gah-cd-icon", viewBox: "0 0 16 16", width: "14", height: "14", "aria-hidden": "true", children: [
    /* @__PURE__ */ jsxRuntime.jsx("circle", { cx: "8", cy: "8", r: "5.5", stroke: "currentColor", strokeWidth: "1.5", fill: "none" }),
    /* @__PURE__ */ jsxRuntime.jsx("path", { d: "M8 5v3.2l2.2 1.3", stroke: "currentColor", strokeWidth: "1.5", strokeLinecap: "round", strokeLinejoin: "round", fill: "none" })
  ] });
  const AutopilotIcon = () => /* @__PURE__ */ jsxRuntime.jsxs("svg", { className: "gah-cd-icon", viewBox: "0 0 16 16", width: "14", height: "14", "aria-hidden": "true", children: [
    /* @__PURE__ */ jsxRuntime.jsx("path", { d: "M12.8 6.2A5.3 5.3 0 1 0 13 9.8", stroke: "currentColor", strokeWidth: "1.5", strokeLinecap: "round", fill: "none" }),
    /* @__PURE__ */ jsxRuntime.jsx("path", { d: "M10.4 6.4h2.6V3.8", stroke: "currentColor", strokeWidth: "1.5", strokeLinecap: "round", strokeLinejoin: "round", fill: "none" }),
    /* @__PURE__ */ jsxRuntime.jsx("path", { d: "M6.8 6l3 2-3 2V6Z", fill: "currentColor" })
  ] });
  const Icon = () => /* @__PURE__ */ jsxRuntime.jsxs("svg", { className: "gah-cd-icon", viewBox: "0 0 16 16", width: "14", height: "14", "aria-hidden": "true", children: [
    /* @__PURE__ */ jsxRuntime.jsx("path", { d: "M3 3.5h4M3 8h10M3 12.5h6", stroke: "currentColor", strokeWidth: "1.6", strokeLinecap: "round", fill: "none" }),
    /* @__PURE__ */ jsxRuntime.jsx("circle", { cx: "11", cy: "3.5", r: "1.6", fill: "currentColor" }),
    /* @__PURE__ */ jsxRuntime.jsx("circle", { cx: "12", cy: "12.5", r: "1.6", fill: "currentColor" })
  ] });
  const Check = () => /* @__PURE__ */ jsxRuntime.jsx("svg", { className: "gah-menu-check", viewBox: "0 0 16 16", width: "14", height: "14", "aria-hidden": "true", children: /* @__PURE__ */ jsxRuntime.jsx("path", { d: "m3.5 8.5 3 3 6-7", fill: "none", stroke: "currentColor", strokeWidth: "1.6", strokeLinecap: "round", strokeLinejoin: "round" }) });
  function Toggle({ api }) {
    var _a, _b, _c;
    const { data, sid, busy, run } = useConductor(api);
    if (!data || !sid || ((_a = data.children) == null ? void 0 : _a[sid])) return null;
    const on = data.enabled.includes(sid);
    const active = !!((_b = data.active) == null ? void 0 : _b.includes(sid));
    const reflect = !!((_c = data.reflect) == null ? void 0 : _c.includes(sid));
    return /* @__PURE__ */ jsxRuntime.jsxs(jsxRuntime.Fragment, { children: [
      /* @__PURE__ */ jsxRuntime.jsxs(
        "button",
        {
          type: "button",
          role: "menuitemcheckbox",
          className: "gah-menu-item",
          "aria-checked": reflect,
          disabled: busy,
          onClick: () => run("reflect_mode", { enabled: !reflect }),
          title: sdk.T("事件反射：允许本会话注册事件源，在外部事件发生时唤醒 agent；关闭会停止本会话的全部事件源", "Event reflection: lets this session register event sources that wake the agent on external events; turning it off stops all of its sources"),
          children: [
            /* @__PURE__ */ jsxRuntime.jsx(ReflectIcon, {}),
            /* @__PURE__ */ jsxRuntime.jsx("span", { children: sdk.T("事件反射", "Event reflection") }),
            reflect ? /* @__PURE__ */ jsxRuntime.jsx(Check, {}) : null
          ]
        }
      ),
      /* @__PURE__ */ jsxRuntime.jsxs(
        "button",
        {
          type: "button",
          role: "menuitemcheckbox",
          className: "gah-menu-item",
          "aria-checked": active,
          disabled: busy,
          onClick: () => run("active", { active: !active }),
          title: sdk.T("自主推进：当前轮结束后若任务未完成会自动续跑，直到声明完成或需要你处理", "Autopilot: keep working across turns until the task is done or needs your input"),
          children: [
            /* @__PURE__ */ jsxRuntime.jsx(AutopilotIcon, {}),
            /* @__PURE__ */ jsxRuntime.jsx("span", { children: sdk.T("自主推进", "Autopilot") }),
            active ? /* @__PURE__ */ jsxRuntime.jsx(Check, {}) : null
          ]
        }
      ),
      /* @__PURE__ */ jsxRuntime.jsxs(
        "button",
        {
          type: "button",
          role: "menuitemcheckbox",
          className: "gah-menu-item",
          "aria-checked": on,
          disabled: busy,
          onClick: () => run("toggle", { enabled: !on }),
          title: sdk.T("指挥家模式：本会话只拆分并分派子任务，每个子任务在独立会话中执行", "Conductor mode: this session only splits and dispatches tasks; each task runs in its own session"),
          children: [
            /* @__PURE__ */ jsxRuntime.jsx(Icon, {}),
            /* @__PURE__ */ jsxRuntime.jsx("span", { children: sdk.T("指挥家模式", "Conductor mode") }),
            on ? /* @__PURE__ */ jsxRuntime.jsx(Check, {}) : null
          ]
        }
      )
    ] });
  }
  function eventLabel(message) {
    var _a, _b;
    const source = message.source ?? "", text = message.text ?? "";
    const kind = (_b = (_a = message.metadata) == null ? void 0 : _a.conductor) == null ? void 0 : _b.kind;
    if (source === "conductor" && kind === "question_answer") return sdk.T("问题单回复", "Question reply");
    if (source === "conductor-reflect" || text.startsWith("[Conductor event")) return sdk.T("事件通知", "Event");
    if (source.startsWith("conductor") || text.startsWith("[Conductor]")) return sdk.T("子任务唤醒", "Task wake-up");
    return sdk.T("用户消息", "User message");
  }
  function scrollParent(el) {
    for (let node = el == null ? void 0 : el.parentElement; node; node = node.parentElement) {
      if (/(auto|scroll)/.test(getComputedStyle(node).overflowY)) return node;
    }
    return null;
  }
  function ProcessHistory({ messages }) {
    var _a, _b;
    const items = messages.map((message, index) => ({ message, index })).filter(({ message }) => {
      var _a2;
      return message.role === "user" ? !!(message.text || message.partial) : message.role === "assistant" && !!(((_a2 = message.turns) == null ? void 0 : _a2.length) || message.partial);
    });
    const runs = items.filter(({ message }) => message.role === "assistant");
    const partial = items.filter(({ message }) => message.partial).map(({ index }) => index);
    const first = partial.length ? Math.min(...partial) : -1, last = partial.length ? Math.max(...partial) : -1;
    react.useEffect(() => {
      if (first >= 0) sdk.host.loadMessages(first, last + 1);
    }, [first, last]);
    const root = react.useRef(null), stick = react.useRef(true);
    const tail = (_a = runs.at(-1)) == null ? void 0 : _a.message, steps = ((_b = tail == null ? void 0 : tail.turns) == null ? void 0 : _b.length) ?? 0;
    const pin = () => {
      const box = scrollParent(root.current);
      if (box && box.clientHeight && stick.current) box.scrollTop = box.scrollHeight;
    };
    react.useEffect(() => {
      const box = scrollParent(root.current);
      if (!box) return;
      const onScroll = () => {
        if (box.clientHeight) stick.current = box.scrollHeight - box.scrollTop - box.clientHeight < 48;
      };
      let height = box.clientHeight;
      const ro = new ResizeObserver(() => {
        if (box.clientHeight !== height) {
          height = box.clientHeight;
          pin();
        }
      });
      box.addEventListener("scroll", onScroll, { passive: true });
      ro.observe(box);
      pin();
      return () => {
        box.removeEventListener("scroll", onScroll);
        ro.disconnect();
      };
    }, [items.length > 0]);
    react.useEffect(pin, [items.length, steps, tail == null ? void 0 : tail.status]);
    if (!items.length) return /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-proc-empty", children: sdk.T("暂无执行过程", "No execution steps yet") });
    let run = 0;
    return /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-proc", ref: root, children: items.map(({ message, index }) => {
      var _a2;
      if (message.role !== "assistant") {
        const text = message.text ?? "";
        return /* @__PURE__ */ jsxRuntime.jsxs("details", { className: "gah-proc-event", children: [
          /* @__PURE__ */ jsxRuntime.jsxs("summary", { children: [
            /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-proc-event-tag", children: eventLabel(message) }),
            /* @__PURE__ */ jsxRuntime.jsx("span", { className: "gah-proc-event-text", children: text.replace(/\s+/g, " ").trim().slice(0, 240) })
          ] }),
          /* @__PURE__ */ jsxRuntime.jsx("div", { className: "gah-proc-event-body", children: text })
        ] }, index);
      }
      run += 1;
      return /* @__PURE__ */ jsxRuntime.jsxs("section", { className: "gah-proc-run", children: [
        /* @__PURE__ */ jsxRuntime.jsxs("div", { className: "gah-proc-head", children: [
          message.status === "running" ? sdk.T("后台工作中", "Working") : `${sdk.T("第 ", "Run ")}${run}${sdk.T(" 轮", "")}`,
          " · ",
          ((_a2 = message.turns) == null ? void 0 : _a2.length) ?? 0,
          sdk.T(" 步", " steps")
        ] }),
        /* @__PURE__ */ jsxRuntime.jsx(sdk.ProcessLog, { message })
      ] }, index);
    }) });
  }
  function ConductorViews({ api }) {
    var _a, _b;
    const { state } = sdk.useHost();
    const conductor = state.conductor;
    const sid = state.session_id;
    const enabled = sid && ((_a = conductor == null ? void 0 : conductor.enabled) == null ? void 0 : _a.includes(sid));
    return /* @__PURE__ */ jsxRuntime.jsxs(jsxRuntime.Fragment, { children: [
      (conductor == null ? void 0 : conductor.question_summary) && /* @__PURE__ */ jsxRuntime.jsx(
        QuestionCenter,
        {
          api,
          summary: conductor.question_summary,
          parent: enabled && !((_b = conductor.children) == null ? void 0 : _b[sid]) ? sid : void 0
        }
      ),
      enabled && /* @__PURE__ */ jsxRuntime.jsx(sdk.ViewPanel, { api, label: sdk.T("指挥家执行过程", "Conductor execution process"), order: 5, className: "gah-proc-view", children: /* @__PURE__ */ jsxRuntime.jsx(ProcessHistory, { messages: state.messages ?? [] }, sid) })
    ] });
  }
  function ConductorPlugin({ api }) {
    react.useEffect(() => api.mount("composer-menu", /* @__PURE__ */ jsxRuntime.jsx(Toggle, { api })), [api]);
    react.useEffect(() => api.mount("header", /* @__PURE__ */ jsxRuntime.jsx(Panel, { api })), [api]);
    return /* @__PURE__ */ jsxRuntime.jsx(ConductorViews, { api });
  }
  sdk.defineReact("conductor", ConductorPlugin);
})(GAH.jsxRuntime, GAH.React, GAH);
