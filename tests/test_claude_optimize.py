"""End-to-end check of the claude-optimize plugin against a local fake Claude endpoint."""
import importlib.util, json, sys, threading, types
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import pytest

GA = r"E:\Work\GenericAgent"
if not (Path(GA) / "llmcore.py").exists():
    pytest.skip("GA not present", allow_module_level=True)
sys.path.insert(0, GA)
import llmcore, agent_loop  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
P = ROOT / "ga_harness" / "plugins" / "claude-optimize" / "main.py"
spec = importlib.util.spec_from_file_location("claude_optimize", P)
co = importlib.util.module_from_spec(spec); spec.loader.exec_module(co)


class Srv(BaseHTTPRequestHandler):
    seen, script = [], []

    def log_message(self, *a): pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        Srv.seen.append(body["max_tokens"])
        kind = Srv.script.pop(0) if Srv.script else "ok"
        if kind.startswith("400:"):
            out = json.dumps({"error": {"message": kind[4:]}}).encode()
            self.send_response(400)
        else:
            ev = [{"type": "message_start", "message": {"usage": {"input_tokens": 1}}}]
            if kind == "cut_tool":
                ev += [{"type": "content_block_start", "content_block": {"type": "tool_use", "id": "t1", "name": "file_write"}},
                       {"type": "content_block_delta", "delta": {"type": "input_json_delta", "partial_json": '{"path": "a", "content": "xx'}},
                       {"type": "content_block_stop"}]
            else:
                ev += [{"type": "content_block_start", "content_block": {"type": "text"}},
                       {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "hi"}},
                       {"type": "content_block_stop"}]
            ev += [{"type": "message_delta", "delta": {"stop_reason": "end_turn" if kind == "ok" else "max_tokens"}, "usage": {"output_tokens": 1}},
                   {"type": "message_stop"}]
            out = "".join(f"data: {json.dumps(e)}\n\n" for e in ev).encode()
            self.send_response(200)
        self.send_header("Content-Length", str(len(out))); self.end_headers(); self.wfile.write(out)


@pytest.fixture(scope="module")
def url():
    s = HTTPServer(("127.0.0.1", 0), Srv)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{s.server_port}"
    s.shutdown()


@pytest.fixture
def env():
    Srv.seen.clear(); Srv.script.clear()
    mod = types.ModuleType("fake_ga_main")

    class GenericAgentHandler(agent_loop.BaseHandler):
        ran = 0
        def do_file_write(self, args, response):
            self.ran += 1
            yield "x"
            return agent_loop.StepOutcome("ok", next_prompt="\n")
    Agent = type("Agent", (), {"__module__": "fake_ga_main"})
    mod.GenericAgentHandler = GenericAgentHandler
    sys.modules["fake_ga_main"] = mod
    disposers = []
    ctx = types.SimpleNamespace(get=lambda n: Agent(), scope=types.SimpleNamespace(add=disposers.append))
    before = llmcore.NativeClaudeSession.__dict__["raw_ask"]
    co.apply(ctx, {})
    yield GenericAgentHandler
    for d in reversed(disposers): d()
    assert llmcore.NativeClaudeSession.__dict__["raw_ask"] is before
    assert "dispatch" not in GenericAgentHandler.__dict__


def sess(url, model="claude-sonnet-4-5", **k):
    return llmcore.NativeClaudeSession({"apikey": "x", "apibase": url, "model": model, "max_retries": 0, "name": model, **k})


def ask(s):
    out, g = [], s.raw_ask([{"role": "user", "content": [{"type": "text", "text": "q"}]}])
    while True:
        try: out.append(next(g))
        except StopIteration as e: return "".join(out), e.value


@pytest.mark.parametrize("model,cfg,want", [
    ("claude-sonnet-4-5", {}, 32000), ("claude-sonnet-4-5", {"max_tokens": 8192}, 32000),
    ("claude-sonnet-4-5", {"max_tokens": 50000}, 50000), ("claude-3-5-sonnet-20241022", {}, 8192)])
def test_floor(url, env, model, cfg, want):
    s = sess(url, model, **cfg)
    assert ask(s)[0] == "hi" and Srv.seen == [want] and s.max_tokens == cfg.get("max_tokens")


def test_ask_with_session_stats(url, env):
    """Newer GA calls raw_ask(messages, stats); ask() is the path every direct Claude session uses."""
    s = sess(url)
    g = s.ask({"role": "user", "content": [{"type": "text", "text": "q"}]})
    assert "hi" in "".join(c for c in g if isinstance(c, str)) and Srv.seen == [32000]


def test_wrapper_forwards_extra_args():
    got = []
    def orig(self, messages, stats=None):
        got.append(stats)
        yield "hi"
        return [{"type": "text", "text": "hi"}]
    s = types.SimpleNamespace(max_tokens=None, api_base="u", model="claude-sonnet-4-5")
    wrapped, stats = co.make_raw_ask(orig, 32000, True), {}
    assert list(wrapped(s, [], stats)) == ["hi"] and list(wrapped(s, [], stats=stats)) == ["hi"]
    assert list(wrapped(s, [])) == ["hi"]
    assert got[0] is stats and got[1] is stats and got[2] is None


def test_escalate_then_back(url, env):
    s = sess(url); Srv.script[:] = ["cut", "ok", "ok"]
    for _ in range(3): ask(s)
    assert Srv.seen == [32000, 64000, 32000]


def test_reject_learns_limit(url, env):
    s = sess(url); Srv.script[:] = ["400:max_tokens: 32000 > 16384, which is the maximum allowed"]
    assert ask(s)[0] == "hi"; ask(s)
    assert Srv.seen == [32000, 16384, 16384]


def test_reject_context_not_learned(url, env):
    s = sess(url); Srv.script[:] = ["400:input length and max_tokens exceed context limit: 180000 + 32000 > 200000"]
    assert ask(s)[0] == "hi"; ask(s)
    assert Srv.seen == [32000, 8192, 32000]


def test_other_400_passes_through(url, env):
    s = sess(url); Srv.script[:] = ["400:bad model"]
    assert "!!!Error" in ask(s)[0] and Srv.seen == [32000]


def test_mixin(url, env):
    a, b = (types.SimpleNamespace(backend=sess(url)) for _ in range(2))
    m = llmcore.MixinSession([a, b], {"llm_nos": [0, 1]})
    assert ask(m)[0] == "hi" and Srv.seen == [32000]


def test_cut_tool_not_executed(url, env):
    s = sess(url); Srv.script[:] = ["cut_tool"]
    _, blocks = ask(s)
    text = "".join(b["text"] for b in blocks if b["type"] == "text")
    args = next(b["input"] for b in blocks if b["type"] == "tool_use")
    assert set(args) == {"_raw"}
    h = env(); h.parent = types.SimpleNamespace(llmclient=types.SimpleNamespace(backend=s))
    r = types.SimpleNamespace(content=text)
    outs = [agent_loop.exhaust(h.dispatch("file_write", dict(args), r)) for _ in range(3)]
    assert h.ran == 0 and "NOT executed" in outs[0].data
    assert [o.should_exit for o in outs] == [False, False, True]
    h._empty_ct = 2
    assert agent_loop.exhaust(h.dispatch("file_write", {"path": "a"}, r)).data == "ok"
    assert h.ran == 1 and h._empty_ct == 0


@pytest.mark.parametrize("m,cap", [
    ("claude-3-haiku-20240307", 4096), ("claude-3-7-sonnet-20250219", 64000), ("claude-opus-4-20250514", 32000),
    ("claude-opus-4-1-20250805", 32000), ("claude-opus-4.1", 32000), ("claude-opus-4-5-20251101", 64000),
    ("claude-opus-4.6", 64000), ("claude-sonnet-4-20250514", 64000), ("claude-haiku-4-5", 64000)])
def test_caps(m, cap):
    assert co.model_cap(m) == cap


def test_builtin_enabled_by_default():
    import tomllib
    from ga_harness.kernel.loader import discover
    from ga_harness.worker import host_only
    m = discover([ROOT / "ga_harness" / "plugins"])["claude-optimize"]
    assert m.category == "extension" and not host_only(m)
    profile = tomllib.loads((ROOT / "ga_harness/profiles/ga-compat.toml").read_text(encoding="utf-8"))
    entries = [p for p in profile["plugins"] if p["name"] == "claude-optimize"]
    assert len(entries) == 1 and not entries[0].get("disabled")


def test_worker_recipe_follows_mode(tmp_path, monkeypatch):
    from ga_harness.kernel import Plugin, Runtime
    from ga_harness.kernel.loader import build_tree, discover, mount
    from ga_harness.plugin_manager import PluginPreferences
    from ga_harness.worker import HOST_PLUGINS, recipe_for
    monkeypatch.setenv("GAH_HOME", str(tmp_path))
    dirs = [ROOT / "ga_harness" / "plugins"]
    ms = discover(dirs)
    tree = [e for e in build_tree("ga-compat", [ROOT / "ga_harness" / "profiles"], [])
            if e["name"] in ("ga-hooks", "ga-core", "claude-optimize")]
    prefs = PluginPreferences(tmp_path / "plugins.json", "test", ms, tree)
    prefs.plugin_dirs = dirs
    rt = Runtime()
    try:
        for name in ("ga-hooks", "ga-core"):
            def provide(ctx, config, caps=ms[name].provides):
                for cap in caps:
                    ctx.provide(cap, object())
            rt.add(Plugin(name, provide))
        rt.ctx.provide("plugin.catalog", {"preferences": prefs, "tree": tree})
        mount(rt, [e for e in tree if e["name"] == "claude-optimize"], ms)
        assert rt.handles["claude-optimize"].state == "active"
        for mode, expected in (((HOST_PLUGINS,), True), ((), False)):
            names = [m.name for m, _ in recipe_for(rt.ctx, mode=mode)]
            assert ("claude-optimize" in names) is expected
            if expected:
                assert names.index("claude-optimize") > names.index("ga-core")
    finally:
        rt.remove("claude-optimize")
