import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from tests.test_frontend import _mount_with


class WebAgent:
    """Echo agent; task "wait" blocks until abort()."""

    def __init__(self, ctx):
        self.ctx = ctx
        self.calls = []
        self.aborts = 0
        self.release = threading.Event()

    def run(self, task, timeout=None):
        self.calls.append(task)
        self.ctx.emit("agent.chunk", "<b>re:</b>")
        if task == "wait":
            self.release.wait(5)
            return "x"
        if task == "boom":
            raise RuntimeError("kaput")
        if task == "tool":
            e = self.ctx.emit
            e("run.start", {})
            e("turn.start", {"turn": 1})
            e("assistant.text", {"turn": 1, "text": "<summary>calc</summary>go", "reply": "go", "summary": "calc"})
            e("tool.call", {"id": "1.0", "turn": 1, "index": 0, "name": "code_run", "args": {"script": "1+1"}})
            e("tool.result", {"id": "1.0", "turn": 1, "index": 0, "name": "code_run", "ok": True,
                              "data": {"stdout": "2"}, "seconds": 0.5})
            e("usage", {"turn": 1, "input": 100, "cache_read": 80, "cache_write": 0, "output": 7})
            e("turn.end", {"turn": 1})
            e("turn.start", {"turn": 2})
            e("assistant.text", {"turn": 2, "text": "done", "reply": "done", "summary": ""})
            # like real GA: the final (tool-less) turn never fires turn.end
            e("usage.total", {"calls": 1, "input": 100, "cache_read": 80, "cache_write": 0, "output": 7})
            e("run.end", {})
        self.ctx.emit("agent.chunk", task)
        return "x"

    def abort(self):
        self.aborts += 1
        self.release.set()


def _req(url, data=None, headers=None):
    body = None if data is None else json.dumps(data).encode()
    r = urllib.request.Request(url, data=body, headers=headers or {}, method="POST" if data is not None else "GET")
    try:
        with urllib.request.urlopen(r, timeout=5) as resp:
            return resp.status, json.loads(resp.read() or b"null")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"null")


def _wait_idle(base):
    for _ in range(100):
        _, s = _req(base + "api/state")
        if not s["running"]:
            return s
        time.sleep(0.05)
    raise AssertionError("still running")


class _SSE:
    """Event stream reader that drops ``id:`` lines (recorded in ``.ids``) so tests read
    ``event:``/``data:``/blank lines in order."""

    def __init__(self, resp):
        self.resp, self.ids = resp, []

    def readline(self):
        while True:
            line = self.resp.readline()
            if line.startswith(b"id: "):
                self.ids.append(line[4:].strip().decode())
                continue
            return line

    def close(self):
        self.resp.close()


def _open_sse(base, last=None):
    """Open /api/events; return (stream, first event line), skipping the comment/blank prelude."""
    url = base + "api/events" + ("" if last is None else "?last=" + urllib.parse.quote(last))
    sse = _SSE(urllib.request.urlopen(url, timeout=5))
    while True:
        line = sse.readline()
        if not line:
            raise AssertionError("SSE stream closed before the first event")
        if line.strip() and not line.startswith(b":"):
            return sse, line.strip()


def _start(tmp_path):
    rt = _mount_with(tmp_path, WebAgent, "ui-web", {"port": 0, "open_browser": False, "log": lambda m: None})
    fe = rt.ctx.get("frontend")
    offs = fe._subscribe()

    def off():
        for f in offs:
            f()
    base = fe.start()
    return rt, fe, off, base


def test_ui_web_page_run_state_and_errors(tmp_path):
    rt, fe, off, base = _start(tmp_path)
    try:
        assert base.startswith("http://127.0.0.1:")
        with urllib.request.urlopen(base, timeout=5) as r:
            page = r.read().decode("utf-8")
        assert r.headers["Content-Type"].startswith("text/html") and '<div id="root">' in page
        # the React host bundle, not the HTML shell, opens the event stream
        m = re.search(r'<script type="module"[^>]*\bsrc="(/assets/[^"]+\.js)"', page)
        assert m, "host bundle script missing from the page"
        status, _, js = _get(base + m.group(1).lstrip("/"))
        assert status == 200 and "/api/events" in js
        assert _req(base + "api/run", {"task": "  "})[0] == 400
        assert _req(base + "api/run", {"task": "hi"}) == (202, {"ok": True})
        s = _wait_idle(base)
        assert [(m["role"], m["text"], m["status"]) for m in s["messages"]] == [
            ("user", "hi", "done"), ("assistant", "<b>re:</b>hi", "done")]
        assert _req(base + "api/run", {"task": "boom"})[0] == 202
        last = _wait_idle(base)["messages"][-1]
        assert last["status"] == "error" and "kaput" in last["error"]
        # cross-site POST is refused; same-origin passes
        assert _req(base + "api/run", {"task": "x"}, {"Origin": "http://evil.example"})[0] == 403
        assert _req(base + "api/abort", {}, {"Origin": base.rstrip("/")})[0] == 202
        assert _req(base + "nope")[0] == 404
    finally:
        off()
        rt.dispose()


def test_ui_web_busy_abort_and_sse(tmp_path):
    rt, fe, off, base = _start(tmp_path)
    try:
        sse, first = _open_sse(base)
        assert first == b"event: snapshot"
        snap = json.loads(sse.readline()[len(b"data: "):])
        port = urllib.parse.urlsplit(base).port
        assert snap.pop("local") == {"url": base, "host": "127.0.0.1", "port": port}
        assert re.fullmatch(r"[0-9a-f]{32}", snap.pop("_snapshot_id"))
        assert snap == {
            "running": False, "messages": [], "plugins_enabled": False, "web_plugins": [],
        }
        sse.readline()
        assert _req(base + "api/run", {"task": "wait"})[0] == 202
        assert _req(base + "api/run", {"task": "again"})[0] == 409
        events = []
        for _ in range(3):  # start, chunk ... then abort -> done
            events.append(sse.readline().strip().decode())
        assert events[0] == "event: start"
        assert _req(base + "api/abort", {}) == (202, {"ok": True, "running": True})
        s = _wait_idle(base)
        assert s["messages"][-1]["status"] == "aborted"
        agent = rt.ctx.get("agent")
        assert agent.aborts == 1 and agent.calls == ["wait"]
        rest = b""
        while b"event: done" not in rest:
            rest += sse.readline()
        assert b'"aborted"' in sse.readline()
        sse.close()
    finally:
        off()
        rt.dispose()
    assert fe.server is None  # scope disposal stopped the server


def test_ui_web_main_returns_on_stop(tmp_path):
    rt = _mount_with(tmp_path, WebAgent, "ui-web", {"port": 0, "open_browser": False, "log": lambda m: None})
    fe = rt.ctx.get("frontend")
    box = {}
    t = threading.Thread(target=lambda: box.setdefault("rc", fe.main(task="hi")))
    t.start()
    try:
        for _ in range(100):
            if fe.url and not fe.running and fe.messages:
                break
            time.sleep(0.05)
        assert fe.messages[-1]["text"] == "<b>re:</b>hi"
        fe.stop()
        t.join(5)
        assert box.get("rc") == 0
    finally:
        rt.dispose()


def test_ui_web_structured_turns_and_tool_cards(tmp_path):
    rt, fe, off, base = _start(tmp_path)
    try:
        # events outside a run are ignored
        rt.ctx.emit("turn.start", {"turn": 9})
        assert _req(base + "api/run", {"task": "tool"})[0] == 202
        last = _wait_idle(base)["messages"][-1]
        assert last["status"] == "done"
        t1, t2 = last["turns"]
        assert (t1["turn"], t1["summary"], t1["reply"], t1["status"]) == (1, "calc", "go", "done")
        (tool,) = t1["tools"]
        assert (tool["id"], tool["name"], tool["args"], tool["status"], tool["ok"], tool["seconds"]) == (
            "1.0", "code_run", {"script": "1+1"}, "done", True, 0.5)
        assert '"stdout": "2"' in tool["data"]
        assert (t2["reply"], t2["tools"], t2["status"]) == ("done", [], "done")
        assert t1["usage"] == {"input": 100, "cache_read": 80, "cache_write": 0, "output": 7}
        assert "usage" not in t2
        assert last["usage"] == {"calls": 1, "input": 100, "cache_read": 80, "cache_write": 0, "output": 7}
        # a plain run carries no turns, so the page falls back to text
        assert _req(base + "api/run", {"task": "hi"})[0] == 202
        assert "turns" not in _wait_idle(base)["messages"][-1]
    finally:
        off()
        rt.dispose()


def _handler_module():
    import importlib.util
    from pathlib import Path
    spec = importlib.util.spec_from_file_location(
        "uiweb_handler", Path(__file__).resolve().parents[1] / "ga_harness" / "plugins" / "ui-web" / "handler.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def test_ui_web_sse_batches_only_ready_events_and_preserves_shutdown():
    q = _handler_module().ClientQueue()
    q.put("live")
    assert q.get_batch(timeout=0) == "live"
    events = [f"id: {i}\n\n" for i in range(130)]
    big = "x" * 32769
    for event in [*events, big, "tail", None]:
        q.put(event)
    assert q.get_batch(timeout=0) == "".join(events[:128])
    assert q.get_batch(timeout=0) == "".join(events[128:])
    assert q.pending_bytes == len(big) + len("tail")
    assert q.get_batch(timeout=0) == big
    assert q.get_batch(timeout=0) == "tail"
    assert q.get_batch(timeout=0) is None
    assert q.empty() and q.pending_bytes == 0


def test_ui_web_clips_large_tool_data():
    m = _handler_module()
    out = m._clip("x" * (m.MAX_TOOL_DATA + 5))
    assert out.startswith("x" * m.MAX_TOOL_DATA) and out.endswith("(5 more chars)")
    assert m._clip(None) == "" and m._clip("ok") == "ok"


def test_ui_web_tool_results_use_handler_clip_not_outline_clip():
    # ec96c43 defined an outline ``_clip`` in main.py that shadowed the handler's, so tool
    # results were cut to 200 chars and objects were no longer rendered as JSON text.
    import importlib
    main = importlib.import_module("ga_harness.plugins.ui-web.main")
    handler = importlib.import_module("ga_harness.plugins.ui-web.handler")
    assert main._clip is handler._clip
    assert main._clip({"stdout": "2"}) == '{\n  "stdout": "2"\n}'
    assert main._clip("y" * 1000) == "y" * 1000


def test_ui_web_state_carries_previews_and_tool_data_serves_the_rest(tmp_path):
    rt, fe, off, base = _start(tmp_path)
    try:
        assert _req(base + "api/run", {"task": "tool"})[0] == 202
        _wait_idle(base)
        big = "y" * 5000
        with fe.lock:
            index = len(fe.messages) - 1
            turn = fe.messages[index]["turns"][0]
            turn["prompt"] = {"kind": "full", "chars": 3, "text": "abc"}
            turn["tools"][0]["data"] = big
            turn["tools"].append({"id": "1.1", "name": "ask_user", "args": {}, "data": big, "status": "done", "ok": True})
        sent = _req(base + "api/state")[1]["messages"][index]["turns"][0]
        # the prompt text and long results stay on the server; the page gets markers
        assert sent["prompt"] == {"kind": "full", "chars": 3, "has_text": True}
        tool, ask = sent["tools"]
        assert tool["data_lazy"] is True and tool["data_chars"] == 5000
        assert 0 < len(tool["data"]) < 400 and big.startswith(tool["data"])
        # ask_user payloads are parsed by the page, so they are sent whole
        assert ask["data"] == big and "data_lazy" not in ask
        # short results are sent as they are
        short = _req(base + "api/state")[1]["messages"][index]["turns"][1]
        assert short["tools"] == []
        # the stored transcript is untouched
        with fe.lock:
            kept = fe.messages[index]["turns"][0]
            assert kept["prompt"]["text"] == "abc" and kept["tools"][0]["data"] == big
            assert "data_lazy" not in kept["tools"][0]
        url = base + "api/tool-data?index=%d&turn=1&tool=" % index
        assert _req(url + "0") == (200, {"data": big})
        assert _req(url + "9")[0] == 404
        assert _req(base + "api/tool-data?index=%d&turn=7&tool=0" % index)[0] == 404
        assert _req(base + "api/tool-data?index=99&turn=1&tool=0")[0] == 404
        assert _req(base + "api/tool-data?index=x&turn=1&tool=0")[0] == 400
    finally:
        off()
        rt.dispose()


def _get(url):
    with urllib.request.urlopen(url, timeout=5) as r:
        return r.status, r.headers["Content-Type"], r.read().decode("utf-8")


def test_ui_web_output_assets(tmp_path):
    rt, fe, off, base = _start(tmp_path)
    try:
        page = _get(base)[2]
        for name, kind in [("output.css", "text/css"), ("output.js", "text/javascript"),
                           ("marked.umd.js", "text/javascript"), ("purify.min.js", "text/javascript")]:
            assert "/ui-web-assets/" + name in page
            status, content_type, body = _get(base + "ui-web-assets/" + name)
            assert status == 200 and content_type.startswith(kind) and body
        for name in ("main.py", "index.html", "../main.py", "%2e%2e/main.py", "nested/output.js"):
            assert _req(base + "ui-web-assets/" + name)[0] == 404
    finally:
        off()
        rt.dispose()


def test_ui_web_start_does_not_look_up_the_host_name(tmp_path, monkeypatch):
    # The first lookup takes half a second on Windows, and nothing uses the name.
    looked_up = []
    monkeypatch.setattr("socket.getfqdn", lambda *args: looked_up.append(args) or "host")
    rt, fe, off, base = _start(tmp_path)
    try:
        with urllib.request.urlopen(base + "api/ping", timeout=5) as r:
            assert r.status == 200 and not looked_up
    finally:
        off()
        rt.dispose()


def test_ui_web_ping_is_empty_uncached_and_requires_login(tmp_path):
    rt, fe, off, base = _start(tmp_path)
    try:
        with urllib.request.urlopen(base + "api/ping", timeout=5) as r:
            assert r.status == 200 and r.read() == b""
            assert r.headers["Cache-Control"] == "no-store"
        fe.set_token("a" * 32)
        assert _req(base + "api/ping")[0] == 401
    finally:
        off()
        rt.dispose()


def test_ui_web_immutable_only_for_matching_asset_version(tmp_path):
    rt, fe, off, base = _start(tmp_path)

    def fetch(url, immutable):
        with urllib.request.urlopen(base + url.lstrip("/"), timeout=5) as r:
            policy = r.headers["Cache-Control"]
            assert "private" in policy and ("immutable" in policy) == immutable
            return r.read()

    try:
        page = _get(base)[2]
        assets = re.findall(r'"(/ui-web-assets/[^"?]+\?v=[^"&]+)"', page)
        assert len(assets) == 5
        for url in assets:
            assert fetch(url, True) == fetch(url.split("?")[0], False)

        script = tmp_path / "client.js"
        script.write_bytes(b"// before")
        unregister = fe.web.register("demo", script=script)
        old = fe.web.manifest()[0]
        assert fetch(old["script"], True) == b"// before"
        unregister()
        fe.web.register("demo", script=script)
        current = fe.web.manifest()[0]
        assert current["rev"] != old["rev"] and current["script"] == old["script"]
        # Rebuild without re-registering. A stale URL must not pin the new bytes for a year.
        script.write_bytes(b"// after")
        new = fe.web.manifest()[0]["script"]
        assert new != old["script"]
        assert fetch(old["script"], False) == fetch(new, True) == b"// after"
    finally:
        off()
        rt.dispose()


def test_ui_web_host_assets_routes_and_isolation(tmp_path):
    import pytest
    rt, fe, off, base = _start(tmp_path)
    try:
        d = tmp_path / "wp"
        d.mkdir()
        (d / "client.js").write_text("GAH.define('demo', {});")
        (d / "client.css").write_text(".demo{}")
        (d / "head.js").write_text("/*head*/")

        def boom(req):
            raise RuntimeError("bad plugin")
        routes = {("GET", "ping"): lambda req: {"pong": req["query"].get("q")},
                  ("POST", "/echo/"): lambda req: (201, req["body"]),
                  ("GET", "boom"): boom}
        un = fe.web.register("demo", script=d / "client.js", style=d / "client.css", head=d / "head.js",
                             routes=routes, order=5)
        fe.web.register("late", style=d / "client.css")
        m = fe.web.manifest()
        assert [x["name"] for x in m] == ["demo", "late"]
        assert m[0]["script"].startswith("/web/demo/client.js?v=") and "script" not in m[1]
        assert _req(base + "api/state")[1]["web_plugins"] == m
        # page head carries style + head script; assets are served with proper types
        page = _get(base)[2]
        assert 'href="/web/demo/client.css?v=' in page and 'src="/web/demo/head.js?v=' in page
        assert "<!--gah:head-->" not in page
        st, ct, body = _get(base + "web/demo/client.js")
        assert st == 200 and ct.startswith("text/javascript") and "GAH.define" in body
        assert _get(base + "web/demo/client.css")[1].startswith("text/css")
        assert _req(base + "web/late/client.js")[0] == 404      # not registered for this plugin
        assert _req(base + "web/demo/../x")[0] == 404
        # routes: GET query, POST body + status, plugin error isolated as 500
        assert _req(base + "api/p/demo/ping?q=1") == (200, {"pong": "1"})
        assert _req(base + "api/p/demo/echo", {"a": 1}) == (201, {"a": 1})
        code, err = _req(base + "api/p/demo/boom")
        assert code == 500 and "bad plugin" in err["error"]
        assert _req(base + "api/p/demo/nope")[0] == 404
        assert _req(base + "api/p/demo/echo", {"a": 1}, {"Origin": "http://evil.example"})[0] == 403
        assert _req(base + "api/state")[0] == 200            # page still alive after plugin failure
        # validation
        with pytest.raises(ValueError):
            fe.web.register("demo")
        with pytest.raises(ValueError):
            fe.web.register("Bad Name")
        with pytest.raises(FileNotFoundError):
            fe.web.register("ghost", script=d / "missing.js")
        # unregister removes assets and routes; idempotent
        un()
        un()
        assert [x["name"] for x in fe.web.manifest()] == ["late"]
        assert _req(base + "web/demo/client.js")[0] == 404 and _req(base + "api/p/demo/ping")[0] == 404
    finally:
        off()
        rt.dispose()


def test_ui_web_host_changes_reach_sse(tmp_path):
    rt, fe, off, base = _start(tmp_path)
    try:
        sse, first = _open_sse(base)
        assert first == b"event: snapshot"
        for _ in range(2):  # snapshot data + blank separator
            sse.readline()
        f = tmp_path / "a.css"
        f.write_text("")
        un = fe.web.register("demo", style=f)
        assert sse.readline().strip() == b"event: web.plugins"
        assert [x["name"] for x in json.loads(sse.readline()[len(b"data: "):])] == ["demo"]
        sse.readline()
        fe.web.emit("demo", "tick", {"n": 1})
        assert sse.readline().strip() == b"event: plugin"
        assert json.loads(sse.readline()[len(b"data: "):]) == {"plugin": "demo", "kind": "tick", "data": {"n": 1}}
        sse.readline()
        un()
        assert sse.readline().strip() == b"event: web.plugins"
        assert json.loads(sse.readline()[len(b"data: "):]) == []
        sse.close()
    finally:
        off()
        rt.dispose()


def _read_event(sse):
    kind = sse.readline().strip()
    data = json.loads(sse.readline()[len(b"data: "):])
    assert sse.readline().strip() == b""
    return kind, data


def test_ui_web_sse_resumes_from_last_id(tmp_path):
    rt, fe, off, base = _start(tmp_path)
    try:
        sse, first = _open_sse(base)
        assert first == b"event: snapshot"
        sse.readline(); sse.readline()
        base_id = sse.ids[-1]
        fe.web.emit("demo", "tick", {"n": 1})
        assert _read_event(sse) == (b"event: plugin", {"plugin": "demo", "kind": "tick", "data": {"n": 1}})
        seen = sse.ids[-1]
        sse.close()
        # missed while disconnected
        fe.web.emit("demo", "tick", {"n": 2})
        fe.web.emit("demo", "tick", {"n": 3})

        # resume: only the gap after the last applied id, in order, no snapshot
        sse, first = _open_sse(base, last=seen)
        assert first == b"event: resume"
        sse.readline(); sse.readline()
        assert [_read_event(sse)[1]["data"]["n"] for _ in range(2)] == [2, 3]
        fe.web.emit("demo", "tick", {"n": 4})
        assert _read_event(sse)[1]["data"]["n"] == 4
        sse.close()

        # resuming from the snapshot's own id replays everything after it
        sse, first = _open_sse(base, last=base_id)
        assert first == b"event: resume"
        sse.readline(); sse.readline()
        assert [_read_event(sse)[1]["data"]["n"] for _ in range(4)] == [1, 2, 3, 4]
        sse.close()

        # unknown epoch, future seq or garbage: full snapshot tagged with the current id
        epoch, _, cur = sse.ids[-1].partition("-")
        for bad in ("deadbeef-1", f"{epoch}-{int(cur) + 5}", "junk"):
            sse, first = _open_sse(base, last=bad)
            assert first == b"event: snapshot", bad
            sse.readline()
            assert sse.ids == [f"{epoch}-{cur}"]
            sse.close()
    finally:
        off()
        rt.dispose()


def test_ui_web_sse_backlog_is_bounded(tmp_path, monkeypatch):
    rt, fe, off, base = _start(tmp_path)
    try:
        mod = __import__(type(fe).__module__, fromlist=["x"])
        monkeypatch.setattr(mod, "BACKLOG_EVENTS", 3)
        sse, _ = _open_sse(base)
        sse.readline()
        old = sse.ids[-1]
        sse.close()
        for n in range(5):
            fe.web.emit("demo", "tick", {"n": n})
        assert len(fe._backlog) == 3
        # the gap after `old` was evicted: snapshot instead of a partial replay
        sse, first = _open_sse(base, last=old)
        assert first == b"event: snapshot"
        sse.close()
        # the oldest retained boundary still resumes
        sse, first = _open_sse(base, last=f"{fe._epoch}-{fe._backlog[0][0] - 1}")
        assert first == b"event: resume"
        sse.readline(); sse.readline()
        assert [_read_event(sse)[1]["data"]["n"] for _ in range(3)] == [2, 3, 4]
        sse.close()
    finally:
        off()
        rt.dispose()


def test_web_theme_plugin_registers_and_is_dormant_elsewhere(tmp_path):
    from ga_harness.kernel.loader import discover
    from tests.test_frontend import PLUGINS
    from ga_harness.plugin_manager import frontend_capabilities
    rt, fe, off, base = _start(tmp_path)
    try:
        assert "web.host" in frontend_capabilities(discover([PLUGINS]))
        m = {x["name"]: x for x in fe.web.manifest()}
        assert "web-theme" not in m       # not in this tree
    finally:
        off()
        rt.dispose()

def test_ui_web_bundled_web_plugins_mount_and_host_css_scope(tmp_path):
    import sys
    from tests.test_frontend import PLUGINS, Runtime, _e, discover, mount
    d = tmp_path / "fake-agent"
    d.mkdir()
    (d / "plugin.toml").write_text('name = "fake-agent"\nentry = "main:apply"\nprovides = ["agent"]\n')
    (d / "main.py").write_text("import sys\ndef apply(ctx, config):\n"
                               "    ctx.provide('agent', sys.modules['tests_frontend_fake'](ctx))\n")
    sys.modules["tests_frontend_fake"] = WebAgent
    rt = Runtime()
    ui = {"name": "ui-web", "config": {"port": 0, "open_browser": False, "log": lambda m: None}, "disabled": False}
    names = ["web-sessions", "web-models", "web-plugins"]
    mount(rt, [_e("fake-agent"), ui] + [_e(n) for n in names], discover([PLUGINS, tmp_path]))
    fe = rt.ctx.get("frontend")
    base = fe.start()
    try:
        m = fe.web.manifest()
        assert [x["name"] for x in m] == names
        page = _get(base)[2]
        for x in m:
            st, ct, body = _get(base + x["script"].lstrip("/"))
            # React plugin bundles are IIFEs that register through the host SDK global
            assert st == 200 and ct.startswith("text/javascript") and ('defineReact("%s",' % x["name"]) in body
            if "style" in x:
                assert 'href="%s"' % x["style"] in page and _get(base + x["style"].lstrip("/"))[0] == 200
        # host chat-form pill styles must not leak into plugin dialogs' forms; the React host links
        # its CSS as stylesheets without data-gah-plugin (that attribute marks plugin assets)
        hrefs = [re.search(r'\bhref="([^"]+)"', tag).group(1) for tag in re.findall(r"<link\b[^>]*>", page)
                 if 'rel="stylesheet"' in tag and "data-gah-plugin" not in tag]
        assert hrefs, "host stylesheets missing from the page"
        css = "".join(_get(base + h.lstrip("/"))[2] for h in hrefs)
        assert css.strip()
        assert not re.search(r"(?m)(^|[{},])\s*form\s*[{:,]", css)  # bare `form` selector, incl. in @media
    finally:
        rt.dispose()


def test_ui_web_set_token_persists_to_token_file(tmp_path, monkeypatch):
    f = tmp_path / "d" / "backend-token"
    monkeypatch.setenv("GAH_WEB_TOKEN", "a" * 32)
    monkeypatch.setenv("GAH_WEB_TOKEN_FILE", str(f))
    rt, fe, off, base = _start(tmp_path)
    try:
        assert fe.token == "a" * 32 and not f.exists()  # the embedder owns the start token
        fe.set_token("b" * 32)
        assert fe.token == "b" * 32 and f.read_text(encoding="utf-8") == "b" * 32
        try:
            fe.set_token("bad token")
        except ValueError:
            pass
        assert f.read_text(encoding="utf-8") == "b" * 32  # invalid tokens are never written
    finally:
        off()
        rt.dispose()


def test_ui_web_sse_stalled_client_queue_is_bounded(tmp_path, monkeypatch):
    """A client that stops reading must not buffer events forever: it is dropped at the limit."""
    import sys
    rt, fe, off, base = _start(tmp_path)
    try:
        mod = __import__(type(fe).__module__, fromlist=["x"])
        ClientQueue = next(vars(m)["ClientQueue"] for m in list(sys.modules.values())
                           if "ClientQueue" in getattr(m, "__dict__", {}) and "_Handler" in vars(m))

        def drain(q):
            out = []
            while not q.empty():
                out.append(q.get_nowait())
            return out

        # event-count limit
        monkeypatch.setattr(mod, "CLIENT_QUEUE_EVENTS", 3)
        stalled, healthy = ClientQueue(), ClientQueue()
        fe.subscribe(stalled)
        fe.subscribe(healthy)
        got = []
        for n in range(6):
            fe.web.emit("demo", "tick", {"n": n})
            got += drain(healthy)  # a reader that keeps up is never affected
        assert len(got) == 6 and None not in got
        assert healthy in fe.clients and stalled not in fe.clients
        assert drain(stalled) == [None]  # queue freed, stream told to close
        assert stalled.pending_bytes == 0

        # byte limit
        monkeypatch.setattr(mod, "CLIENT_QUEUE_EVENTS", 10 ** 6)
        monkeypatch.setattr(mod, "CLIENT_QUEUE_BYTES", 200)
        big = ClientQueue()
        fe.subscribe(big)
        fe.web.emit("demo", "tick", {"blob": "x" * 300})
        assert big in fe.clients and big.pending_bytes >= 300
        fe.web.emit("demo", "tick", {"n": 1})
        assert big not in fe.clients
        assert drain(big) == [None] and big.pending_bytes == 0
    finally:
        off()
        rt.dispose()


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _raw(url, data=None, headers=None):
    """Single HTTP request without following redirects; returns (status, headers, body_bytes)."""
    opener = urllib.request.build_opener(_NoRedirect())
    body = None if data is None else json.dumps(data).encode()
    req = urllib.request.Request(url, data=body, headers=headers or {},
                                 method="POST" if data is not None else "GET")
    try:
        with opener.open(req, timeout=5) as resp:
            return resp.status, resp.headers, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read()


def _ensure_dist(fe, tmp_path, monkeypatch):
    import sys
    handler_mod = sys.modules[fe.server.RequestHandlerClass.__base__.__module__]
    if not (handler_mod.DIST / "index.html").is_file():
        dist = tmp_path / "dist"
        dist.mkdir(exist_ok=True)
        (dist / "index.html").write_text('<!doctype html><html><head></head><body><div id="root"></div></body></html>',
                                         encoding="utf-8")
        monkeypatch.setattr(handler_mod, "DIST", dist)


def test_ui_web_token_cookie_uses_samesite_lax_and_preserves_security(tmp_path, monkeypatch):
    rt, fe, off, base = _start(tmp_path)
    _ensure_dist(fe, tmp_path, monkeypatch)
    token = "t" * 32
    fe.set_token(token)
    try:
        for entry in (f"{base}?gah_token={token}", f"{base}index.html?gah_token={token}"):
            status, headers, body = _raw(entry)
            assert status == 303 and body == b""
            assert headers["Location"] == "/"
            assert headers["Cache-Control"] == "no-store"
            cookie = headers["Set-Cookie"]
            assert cookie.startswith(f"{fe.cookie_name}={token};")
            assert "Path=/" in cookie
            assert "HttpOnly" in cookie
            assert "SameSite=Lax" in cookie
            assert "SameSite=Strict" not in cookie
            assert "; Secure" not in cookie

        # HTTPS reverse proxy adds Secure while keeping HttpOnly and SameSite=Lax.
        status, headers, _ = _raw(f"{base}?gah_token={token}", headers={"X-Forwarded-Proto": "https"})
        assert status == 303
        assert "; Secure" in headers["Set-Cookie"]
        assert "SameSite=Lax" in headers["Set-Cookie"]

        cookie_pair = headers["Set-Cookie"].split(";", 1)[0]
        # Presenting the cookie loads the page and slides expiry with SameSite=Lax.
        status, headers, body = _raw(base, headers={"Cookie": cookie_pair})
        assert status == 200 and headers["Content-Type"].startswith("text/html")
        assert b'<div id="root">' in body
        renewed = headers["Set-Cookie"]
        assert "HttpOnly" in renewed and "SameSite=Lax" in renewed and "SameSite=Strict" not in renewed

        # Cookie authorizes same-origin API reads/writes, while cross-origin POST stays 403.
        assert _req(base + "api/state", headers={"Cookie": cookie_pair})[0] == 200
        assert _req(base + "api/run", {"task": "hi"},
                    headers={"Cookie": cookie_pair, "Origin": base.rstrip("/")})[0] == 202
        _wait_idle_auth = None
        for _ in range(100):
            _, st = _req(base + "api/state", headers={"Cookie": cookie_pair})
            if not st["running"]:
                _wait_idle_auth = st
                break
            time.sleep(0.05)
        assert _wait_idle_auth is not None
        assert _req(base + "api/run", {"task": "evil"},
                    headers={"Cookie": cookie_pair, "Origin": "http://evil.example"})[0] == 403
    finally:
        off()
        rt.dispose()


def test_ui_web_unauthorized_returns_html_for_pages_and_json_for_api(tmp_path):
    rt, fe, off, base = _start(tmp_path)
    fe.set_token("s" * 32)
    try:
        # Page requests (browser Accept or bare GET / and /index.html) return explanatory 401 HTML.
        for path, hdrs in [
            ("", {"Accept": "text/html,application/xhtml+xml,*/*;q=0.8"}),
            ("", {}),
            ("index.html", {}),
            ("web/demo/panel.html", {"Accept": "text/html"}),
        ]:
            status, headers, body = _raw(base + path, headers=hdrs)
            text = body.decode("utf-8")
            assert status == 401, (path, hdrs)
            assert headers["Content-Type"].startswith("text/html")
            assert headers["Cache-Control"] == "no-store"
            assert headers["X-Content-Type-Options"] == "nosniff"
            assert headers.get("Set-Cookie") is None
            assert '<form method="get" action="/">' in text and 'name="gah_token"' in text
            assert '{"error": "unauthorized"}' not in text

        # Invalid token shows an error hint without reflecting user input or setting a cookie.
        bad = "wrong-token-value-123456"
        status, headers, body = _raw(f"{base}?gah_token={bad}", headers={"Accept": "text/html"})
        text = body.decode("utf-8")
        assert status == 401 and headers["Content-Type"].startswith("text/html")
        assert headers.get("Set-Cookie") is None
        assert 'class="err"' in text and bad not in text

        # API routes always return 401 JSON, even when Accept: text/html is sent.
        for path in ("api/state", "api/ping", "api/events", "api/p/demo/ping"):
            status, headers, body = _raw(base + path, headers={"Accept": "text/html"})
            assert status == 401
            assert headers["Content-Type"].startswith("application/json")
            assert json.loads(body) == {"error": "unauthorized"}

        # Explicit JSON Accept on / and all POSTs also return 401 JSON.
        status, headers, body = _raw(base, headers={"Accept": "application/json"})
        assert status == 401 and headers["Content-Type"].startswith("application/json")
        assert json.loads(body) == {"error": "unauthorized"}

        for path in ("api/run", ""):
            status, headers, body = _raw(base + path, data={"task": "x"}, headers={"Accept": "text/html"})
            assert status == 401 and headers["Content-Type"].startswith("application/json")
            assert json.loads(body) == {"error": "unauthorized"}
    finally:
        off()
        rt.dispose()


def test_ui_web_entry_tokens_are_revoked_on_their_own(tmp_path, monkeypatch):
    """A remote entry (LAN, tailnet) has its own token: resetting it leaves the main one alone."""
    monkeypatch.setenv("GAH_WEB_TOKEN", "a" * 32)
    rt, fe, off, base = _start(tmp_path)
    host = rt.ctx.get("web.host")

    def ping(token=None, cookie=None):
        headers = {"X-GAH-Token": token} if token else {}
        if cookie:
            headers["Cookie"] = cookie
        return _req(base + "api/ping", headers=headers)[0]

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):
            return None

    def enter(url):
        try:
            urllib.request.build_opener(NoRedirect).open(url, timeout=5)
        except urllib.error.HTTPError as e:
            return e.code, (e.headers.get("Set-Cookie") or "").split(";")[0]
        return 200, ""
    try:
        host.set_access_token("tailscale", "t" * 32)
        assert ping("a" * 32) == 200 and ping("t" * 32) == 200 and ping("x" * 32) == 401
        # the entry link carries the entry token, never the main one, and signs in with it
        link = host.entry_url("http://100.64.0.2:8766", "tailscale")
        assert "t" * 32 in link and "a" * 32 not in link
        assert "a" * 32 in host.entry_url() and "a" * 32 in host.entry_url(None, "unknown")
        status, cookie = enter(base + "?gah_token=" + "t" * 32)
        assert status == 303 and cookie.endswith("=" + "t" * 32) and ping(cookie=cookie) == 200
        _, main_cookie = enter(base + "?gah_token=" + "a" * 32)
        assert main_cookie.endswith("=" + "a" * 32) and main_cookie.split("=")[0] != cookie.split("=")[0]
        # reset: remote visitors are out, the local window and workers are not
        host.set_access_token("tailscale", "u" * 32)
        assert ping("t" * 32) == 401 and ping(cookie=cookie) == 401
        assert ping("u" * 32) == 200 and ping("a" * 32) == 200 and ping(cookie=main_cookie) == 200
        assert fe.token == "a" * 32
        host.set_access_token("tailscale", "")
        assert ping("u" * 32) == 401 and ping("a" * 32) == 200
        for bad in ("short", "a" * 32):  # malformed, or indistinguishable from the main token
            try:
                host.set_access_token("lan", bad)
            except ValueError:
                continue
            raise AssertionError(bad)
    finally:
        off()
        rt.dispose()


def test_ui_web_file_etag_revalidation_and_range(tmp_path):
    import os
    from urllib.parse import quote
    rt, fe, off, base = _start(tmp_path)
    pic = tmp_path / "pic.png"
    first = b"\x89PNG\r\n\x1a\nfirst-image-bytes"
    pic.write_bytes(first)
    url = base + "api/file?path=" + quote(str(pic), safe="")
    try:
        # ?info=1 metadata remains uncached JSON.
        status, headers, body = _raw(url + "&info=1")
        assert status == 200 and headers["Cache-Control"] == "no-store" and not headers.get("ETag")
        assert json.loads(body)["size"] == len(first)

        # First fetch returns 200 with ETag and private, no-cache.
        status, headers, body = _raw(url)
        assert status == 200 and body == first
        assert headers["Cache-Control"] == "private, no-cache"
        etag = headers["ETag"]
        assert etag and etag.startswith('"') and etag.endswith('"')

        # Revalidation with matching ETag (exact, proxy-weakened, or list) returns bodiless 304.
        for inm in (etag, f"W/{etag}", f'"stale", {etag}'):
            status, headers, body = _raw(url, headers={"If-None-Match": inm})
            assert status == 304 and body == b""
            assert headers["ETag"] == etag
            assert headers["Cache-Control"] == "private, no-cache"

        # Range with matching If-Range returns 206 with ETag and Cache-Control.
        status, headers, body = _raw(url, headers={"Range": "bytes=0-7", "If-Range": etag})
        assert status == 206 and body == first[:8]
        assert headers["ETag"] == etag
        assert headers["Cache-Control"] == "private, no-cache"

        # Overwrite with same size but newer mtime -> ETag changes, 200 serves fresh bytes.
        second = b"\x89PNG\r\n\x1a\nOTHER-image-bytes"
        assert len(second) == len(first)
        pic.write_bytes(second)
        st = pic.stat()
        os.utime(pic, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))

        status, headers, body = _raw(url, headers={"If-None-Match": etag})
        assert status == 200 and body == second
        new_etag = headers["ETag"]
        assert new_etag != etag
        assert headers["Cache-Control"] == "private, no-cache"

        # Stale If-Range falls back to full 200 instead of mixing ranges across versions.
        status, headers, body = _raw(url, headers={"Range": "bytes=0-7", "If-Range": etag})
        assert status == 200 and body == second and headers["ETag"] == new_etag

        # Auth still runs before ETag checks: revoked/missing token gets 401, never 304.
        fe.set_token("k" * 32)
        status, _, _ = _raw(url, headers={"If-None-Match": new_etag})
        assert status == 401
        status, headers, body = _raw(url, headers={"X-GAH-Token": "k" * 32, "If-None-Match": new_etag})
        assert status == 304 and body == b"" and headers["ETag"] == new_etag
    finally:
        off()
        rt.dispose()


def test_ui_web_upload_and_site_etag_revalidation(tmp_path, monkeypatch):
    from ga_harness import uploads
    monkeypatch.setattr(uploads, "ROOT", tmp_path / "uploads")
    rt, fe, off, base = _start(tmp_path)
    try:
        # /api/upload/<day>/<id>_<name> revalidates via ETag + private, no-cache.
        payload = b"\x89PNG\r\n\x1a\nupload-v1"
        req = urllib.request.Request(
            base + "api/upload",
            data=payload,
            headers={"X-File-Name": "shot.png", "Content-Type": "image/png"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5) as r:
            uploaded = json.loads(r.read())["file"]
        up_url = base + uploaded["url"].lstrip("/")
        status, headers, body = _raw(up_url)
        assert status == 200 and body == payload
        assert headers["Cache-Control"] == "private, no-cache"
        up_etag = headers["ETag"]
        assert up_etag

        status, headers, body = _raw(up_url, headers={"If-None-Match": up_etag})
        assert status == 304 and body == b"" and headers["ETag"] == up_etag
        assert headers["Cache-Control"] == "private, no-cache"

        # /api/site/<cap>/<rel> revalidates and preserves CORS headers on 304.
        site_dir = tmp_path / "site"
        site_dir.mkdir()
        index = site_dir / "index.html"
        index.write_text("<h1>v1</h1>", encoding="utf-8")
        site_url = base + fe.web.site(site_dir).lstrip("/") + "index.html"
        status, headers, body = _raw(site_url)
        assert status == 200 and body == b"<h1>v1</h1>"
        assert headers["Cache-Control"] == "private, no-cache"
        site_etag = headers["ETag"]
        assert site_etag

        status, headers, body = _raw(site_url, headers={"If-None-Match": site_etag})
        assert status == 304 and body == b"" and headers["ETag"] == site_etag
        assert headers["Cache-Control"] == "private, no-cache"
        assert headers["Access-Control-Allow-Origin"] == "*"

        index.write_text("<h1>v2-updated</h1>", encoding="utf-8")
        status, headers, body = _raw(site_url, headers={"If-None-Match": site_etag})
        assert status == 200 and body == b"<h1>v2-updated</h1>" and headers["ETag"] != site_etag
    finally:
        off()
        rt.dispose()


def test_ui_web_sse_filters_run_events_by_view_and_no_deltas(tmp_path):
    rt, fe, off, base = _start(tmp_path)
    try:
        sid_a, sid_b = "sid-a", "sid-b"

        def _open_custom(qs):
            sse = _SSE(urllib.request.urlopen(base + "api/events?" + qs, timeout=5))
            while True:
                line = sse.readline()
                if not line:
                    raise AssertionError("SSE closed before first event")
                if line.strip() and not line.startswith(b":"):
                    return sse, line.strip()

        # Tab1 views sid_a; island connects with no_deltas=1
        sse_tab, first_tab = _open_custom(f"gah_view={sid_a}&cid=tab-1")
        assert first_tab == b"event: snapshot"
        sse_tab.readline(); sse_tab.readline()
        tab_snap_id = sse_tab.ids[-1]

        sse_island, first_island = _open_custom("no_deltas=1")
        assert first_island == b"event: snapshot"
        sse_island.readline(); sse_island.readline()

        # Emit run.event on sid_b (unviewed by tab-1):
        # 1) delta -> neither tab-1 nor island should receive it (and sid_b marked unbuffered)
        fe._on_run_event({
            "session_id": sid_b, "run_id": "r-b", "seq": 1,
            "name": "assistant.delta", "data": {"turn": 0, "part": "reply", "text": "hidden"},
        })
        # 2) tool.call on sid_b -> island receives it, tab-1 does not
        fe._on_run_event({
            "session_id": sid_b, "run_id": "r-b", "seq": 2,
            "name": "tool.call", "data": {"turn": 0, "call_id": "c1", "name": "code_run", "args": {}},
        })
        # 3) delta on sid_a -> tab-1 receives it, island skips it
        fe._on_run_event({
            "session_id": sid_a, "run_id": "r-a", "seq": 1,
            "name": "assistant.delta", "data": {"turn": 0, "part": "reply", "text": "visible"},
        })
        # 4) tool.call on sid_a -> both receive it
        fe._on_run_event({
            "session_id": sid_a, "run_id": "r-a", "seq": 2,
            "name": "tool.call", "data": {"turn": 0, "call_id": "c2", "name": "code_run", "args": {}},
        })

        # Tab-1 should see only sid_a's delta + tool.call (sid_b skipped)
        k1, d1 = _read_event(sse_tab)
        k2, d2 = _read_event(sse_tab)
        assert (k1, d1["session_id"], d1["name"]) == (b"event: run.event", sid_a, "assistant.delta")
        assert (k2, d2["session_id"], d2["name"]) == (b"event: run.event", sid_a, "tool.call")

        # Island should see only tool.call for sid_b then sid_a (both deltas skipped)
        ik1, id1 = _read_event(sse_island)
        ik2, id2 = _read_event(sse_island)
        assert (ik1, id1["session_id"], id1["name"]) == (b"event: run.event", sid_b, "tool.call")
        assert (ik2, id2["session_id"], id2["name"]) == (b"event: run.event", sid_a, "tool.call")

        # Switch tab-1's viewed session to sid_b via HTTP header X-GAH-Client + X-GAH-Session
        req = urllib.request.Request(
            base + "api/state",
            headers={"X-GAH-Session": sid_b, "X-GAH-Client": "tab-1"},
        )
        with urllib.request.urlopen(req, timeout=5) as r:
            assert r.status == 200

        # Emit on sid_a (now unviewed by tab-1) then sid_b (now viewed by tab-1)
        fe._on_run_event({
            "session_id": sid_a, "run_id": "r-a", "seq": 3,
            "name": "assistant.delta", "data": {"turn": 0, "part": "reply", "text": "skip-a"},
        })
        fe._on_run_event({
            "session_id": sid_b, "run_id": "r-b", "seq": 3,
            "name": "assistant.delta", "data": {"turn": 0, "part": "reply", "text": "now-b"},
        })
        k3, d3 = _read_event(sse_tab)
        assert (k3, d3["session_id"], d3["data"]["text"]) == (b"event: run.event", sid_b, "now-b")

        sse_tab.close()
        sse_island.close()

        # Reconnect to sid_b with old last id must fall back to full snapshot because
        # sid_b had unbuffered events while nobody watched it.
        sse_re, first_re = _open_custom(f"last={urllib.parse.quote(tab_snap_id)}&gah_view={sid_b}&cid=tab-1")
        assert first_re == b"event: snapshot"
        sse_re.close()
    finally:
        off()
        rt.dispose()
