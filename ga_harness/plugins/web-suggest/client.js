(function(react, sdk) {
  "use strict";
  GAH.useHostMeta ?? (GAH.useHostMeta = GAH.useHost);
  GAH.useHostSelector ?? (GAH.useHostSelector = (select) => select(GAH.useHost()));
  const NONE = { text: "" };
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
        setAnswer(NONE);
        void api.post("dismiss", { session_id: sid }).catch(() => {
        });
      } else return;
      event.preventDefault();
      event.stopPropagation();
    }), [api, sid, hint, text]);
    return null;
  }
  sdk.defineReact("web-suggest", WebSuggest);
})(GAH.React, GAH);
