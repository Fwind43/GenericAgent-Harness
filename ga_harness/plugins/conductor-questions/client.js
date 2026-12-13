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
        if (api.signal.aborted) return;
        if (result.ok !== true) throw new Error(result.error || sdk.T("回复未确认，请检查最新轮次", "Reply not confirmed. Check the latest round."));
        update(key, { text: "", sent: true });
      } catch (error) {
        if (api.signal.aborted) return;
        locked.current.delete(key);
        update(key, { text, error: sdk.errorText(error) });
        api.notice(`${sdk.T("回复失败", "Reply failed")} #${q.id} · ${roundName(q.round ?? 1)}: ${sdk.errorText(error)}`);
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
      const key = Symbol.for("gah.conductor-questions.defaultParent");
      const page2 = document;
      if (parent && page2[key] !== parent) sdk.views.select(viewId);
      page2[key] = parent;
    }, [parent]);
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
    const label = sdk.T("引用问题", "Quote a question");
    if (!target && !error && !loading && !items.length && !offset) return null;
    return /* @__PURE__ */ jsxRuntime.jsxs("section", { className: "gah-questions gq-chat", "aria-label": label, "aria-busy": loading, children: [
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
            label,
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
  function QuestionsPlugin({ api }) {
    var _a, _b;
    const { state } = sdk.useHost();
    const { conductor, "conductor-questions": questions } = state;
    const summary = questions == null ? void 0 : questions.question_summary;
    if (!summary) return null;
    const sid = state.session_id;
    const parent = sid && ((_a = conductor == null ? void 0 : conductor.enabled) == null ? void 0 : _a.includes(sid)) && !((_b = conductor.children) == null ? void 0 : _b[sid]) ? sid : void 0;
    return /* @__PURE__ */ jsxRuntime.jsx(QuestionCenter, { api, summary, parent });
  }
  QuestionsPlugin.setup = () => sdk.registerMessageNotice((message) => {
    var _a, _b;
    if (message.role !== "user" || message.source !== "conductor" || ((_b = (_a = message.metadata) == null ? void 0 : _a.conductor) == null ? void 0 : _b.kind) !== "question_answer") return;
    return { label: sdk.T("问题单回复", "Question reply"), description: sdk.T("用户回复了问题单", "The user replied to the question") };
  });
  sdk.defineReact(viewId, QuestionsPlugin);
})(GAH.jsxRuntime, GAH.React, GAH);
