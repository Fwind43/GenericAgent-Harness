"""acp-agents issue #24: worker plugin tool bridging, disable_tools, and preset prompts."""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import textwrap
import threading
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from ga_harness.kernel import Runtime
from ga_harness.kernel.loader import discover
from ga_harness.run_output import apply_event
from ga_harness.sessions import Sessions

PLUGINS = Path(__file__).resolve().parent.parent / "ga_harness" / "plugins"
ACP_PLUGIN = PLUGINS / "acp-agents"


@pytest.fixture(scope="module")
def acp():
    spec = importlib.util.spec_from_file_location("gah_acp_agents_preset_tools_test", ACP_PLUGIN / "main.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _rpc(proc, mid, method, params=None):
    proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": mid, "method": method, "params": params or {}}) + "\n")
    proc.stdin.flush()
    return json.loads(proc.stdout.readline())


def _spawn_mcp(entry):
    env = {**{e["name"]: e["value"] for e in entry["env"]},
           "SYSTEMROOT": os.environ.get("SYSTEMROOT", "")}
    return subprocess.Popen(
        [sys.executable, *entry["args"]],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        env=env,
    )


def _make_fake_ga_root(root: Path):
    """Minimal GA install directory that ga_mcp.py can load without touching real GA."""
    (root / "assets").mkdir(parents=True, exist_ok=True)
    schema = [
        {"type": "function", "function": {
            "name": "code_run", "description": "Run code.",
            "parameters": {"type": "object", "properties": {"script": {"type": "string"}}},
        }},
        {"type": "function", "function": {
            "name": "file_read", "description": "Read file.",
            "parameters": {"type": "object", "properties": {"path": {"type": "string"}}},
        }},
        {"type": "function", "function": {
            "name": "file_patch", "description": "Patch file.",
            "parameters": {"type": "object", "properties": {
                "path": {"type": "string"}, "old_content": {"type": "string"}, "new_content": {"type": "string"},
            }},
        }},
        {"type": "function", "function": {
            "name": "file_write", "description": "Write file.",
            "parameters": {"type": "object", "properties": {
                "path": {"type": "string"}, "content": {"type": "string"},
            }},
        }},
        {"type": "function", "function": {
            "name": "web_scan", "description": "Scan web page.",
            "parameters": {"type": "object", "properties": {}},
        }},
        {"type": "function", "function": {
            "name": "web_execute_js", "description": "Execute JS.",
            "parameters": {"type": "object", "properties": {"script": {"type": "string"}}},
        }},
    ]
    (root / "assets" / "tools_schema.json").write_text(json.dumps(schema), encoding="utf-8")
    (root / "agent_loop.py").write_text(textwrap.dedent("""
        from dataclasses import dataclass

        @dataclass
        class StepOutcome:
            data: object
            next_prompt: str = None
            should_exit: bool = False

        def json_default(obj):
            return str(obj)
    """), encoding="utf-8")
    (root / "ga.py").write_text(textwrap.dedent("""
        from agent_loop import StepOutcome

        class GenericAgentHandler:
            def __init__(self, parent, llm, cwd):
                self.cwd = cwd
                self.code_stop_signal = []

            def do_code_run(self, args, response):
                return StepOutcome(f"ran:{args.get('script', '')}")

            def do_file_read(self, args, response):
                return StepOutcome(f"read:{args.get('path', '')}")

            def do_file_patch(self, args, response):
                return StepOutcome(f"patched:{args.get('path', '')}")

            def do_file_write(self, args, response):
                return StepOutcome(f"wrote:{args.get('path', '')}")

            def do_web_scan(self, args, response):
                return StepOutcome("scanned")

            def do_web_execute_js(self, args, response):
                return StepOutcome(f"js:{args.get('script', '')}")
    """), encoding="utf-8")
    return root


def _mount_worker_runtime(tmp_path, host, *, ga_tools_config=None, extra_plugins=()):
    """Mount real ga-core + ga-tools + requested worker plugins (e.g. plugin-control)."""
    mod = "fake_ga_worker_" + uuid.uuid4().hex[:8]
    (tmp_path / f"{mod}.py").write_text(textwrap.dedent("""
        import queue
        TOOLS_SCHEMA = None
        def load_tool_schema(suffix=""):
            global TOOLS_SCHEMA
            TOOLS_SCHEMA = [{"type": "function", "function": {"name": n}}
                            for n in ("code_run", "file_read", "file_patch", "file_write", "web_scan", "web_execute_js")]
        load_tool_schema()
        def get_system_prompt():
            return "FULL_GA_L0_SYSTEM_PROMPT_SHOULD_NOT_LEAK"
        class GenericAgentHandler:
            def do_code_run(self, args, response): return "ran"
            def do_file_read(self, args, response): return "read"
            def do_file_patch(self, args, response): return "patched"
            def do_file_write(self, args, response): return "wrote"
            def do_web_scan(self, args, response): return "scanned"
            def do_web_execute_js(self, args, response): return "js"
        class GenericAgent:
            def __init__(self):
                self.llmclients = ["fake"]
                self.task_queue = queue.Queue()
                self.handler = None
            def abort(self): pass
            def run(self):
                while not isinstance(self.task_queue.get(), str): pass
    """), encoding="utf-8")
    if "agent_loop" not in sys.modules:
        (tmp_path / "agent_loop.py").write_text(textwrap.dedent("""
            from dataclasses import dataclass
            @dataclass
            class StepOutcome:
                data: object
                next_prompt: str = None
                should_exit: bool = False
        """), encoding="utf-8")
    rt = Runtime()
    rt.ctx.provide("run.host", host)
    rt.ctx.provide("run.context", {"session_id": "s1", "run_id": "r1", "workspace": str(tmp_path)})
    manifests = discover([PLUGINS])
    recipe = [
        ("ga-core", {"ga_root": str(tmp_path), "module": mod}),
        ("ga-tools", dict(ga_tools_config or {})),
        *((name, {}) for name in extra_plugins),
    ]
    for name, cfg in recipe:
        rt.add(manifests[name].to_plugin(), cfg)
    failed = [n for n, st in rt.status().items() if st["state"] != "active"]
    assert not failed, f"worker plugins failed to activate: {failed}"
    return rt


class _StubHost:
    def __init__(self, rpc_handler=None):
        self.session_id = "s1"
        self.cancelled = threading.Event()
        self.calls = []
        self._handler = rpc_handler

    def call(self, service, body=None, timeout=None):
        self.calls.append((service, body))
        if self._handler is not None:
            return self._handler(service, body)
        return {"ok": True}


# ---------------------------------------------------------------- MCP bridge & disable_tools

def test_ga_mcp_bridges_plugin_control_and_base_ga_tools_end_to_end(acp, tmp_path):
    """Real plugin-control + ga-tools -> WorkerToolsAdapter -> ConductorBridge -> ga_mcp.py."""
    ga_root = _make_fake_ga_root(tmp_path / "fake_ga")

    def host_rpc(service, body):
        assert service == "plugin_control"
        if body.get("action") == "enable" and body.get("name") == "missing":
            raise RuntimeError("unknown plugin 'missing'")
        return {"ok": True, "action": body.get("action"), "plugins": ["demo-plugin"]}

    host = _StubHost(host_rpc)
    rt = _mount_worker_runtime(tmp_path, host, extra_plugins=("plugin-control",))
    try:
        ga_tools = rt.ctx.get("ga.tools")

        # Also register a generator plugin tool and an exception-raising plugin tool.
        def gen_tool(_handler, args, _response):
            yield "step1 "
            return f"done:{args.get('v')}"

        def crash_tool(_handler, _args, _response):
            raise ValueError("boom")

        ga_tools.register(
            {"type": "function", "function": {
                "name": "gen_demo", "description": "Generator demo",
                "parameters": {"type": "object", "properties": {"v": {"type": "string"}}, "required": ["v"]},
            }},
            gen_tool,
        )
        ga_tools.register(
            {"type": "function", "function": {"name": "crash_demo", "description": "Raises"}},
            crash_tool,
        )

        adapter = acp.WorkerToolsAdapter(rt.ctx, ga_tools)
        bridge = acp.ConductorBridge(adapter)
        try:
            entry = acp.ga_tools_server(ga_root, str(tmp_path), bridge)
            proc = _spawn_mcp(entry)
            try:
                init = _rpc(proc, 1, "initialize", {"protocolVersion": "2025-06-18"})
                instructions = init["result"]["instructions"]
                assert "GenericAgent (GA) tools" in instructions
                assert "GAH worker plugin tools" in instructions
                assert "plugin_control" in instructions
                assert "Conductor tools" not in instructions

                tools = _rpc(proc, 2, "tools/list")["result"]["tools"]
                by_name = {t["name"]: t for t in tools}
                for base in ("code_run", "file_read", "file_patch", "file_write", "web_scan", "web_execute_js"):
                    assert base in by_name
                assert "plugin_control" in by_name
                assert by_name["plugin_control"]["inputSchema"]["required"] == ["action"]
                assert "rescan" in by_name["plugin_control"]["inputSchema"]["properties"]["action"]["enum"]
                assert "gen_demo" in by_name and "crash_demo" in by_name

                # Call real plugin_control through MCP -> bridge -> worker -> host RPC.
                res = _rpc(proc, 3, "tools/call", {"name": "plugin_control", "arguments": {"action": "rescan"}})["result"]
                assert res["isError"] is False
                payload = json.loads(res["content"][0]["text"])
                assert payload == {"ok": True, "action": "rescan", "plugins": ["demo-plugin"]}

                # Host RPC error surfaces cleanly as isError=True.
                err = _rpc(proc, 4, "tools/call", {"name": "plugin_control", "arguments": {"action": "enable", "name": "missing"}})["result"]
                assert err["isError"] is True
                assert "[Error] plugin_control" in err["content"][0]["text"]

                # Base GA tool still works alongside bridged worker plugin tools.
                base_res = _rpc(proc, 5, "tools/call", {"name": "file_read", "arguments": {"path": "README.md"}})["result"]
                assert base_res == {"content": [{"type": "text", "text": "read:README.md"}], "isError": False}

                # Generator and exception-raising plugin tools keep the bridge alive.
                gen_res = _rpc(proc, 6, "tools/call", {"name": "gen_demo", "arguments": {"v": "ok"}})["result"]
                assert gen_res == {"content": [{"type": "text", "text": "done:ok"}], "isError": False}
                crash_res = _rpc(proc, 7, "tools/call", {"name": "crash_demo", "arguments": {}})["result"]
                assert crash_res["isError"] is True
                assert "ValueError: boom" in crash_res["content"][0]["text"]
            finally:
                proc.stdin.close()
                proc.wait(timeout=10)
        finally:
            bridge.close()
    finally:
        rt.dispose()

    assert host.calls == [
        ("plugin_control", {"action": "rescan"}),
        ("plugin_control", {"action": "enable", "name": "missing"}),
    ]


def test_ga_mcp_disable_tools_filters_list_and_refuses_call(acp, tmp_path):
    """disable_tools (preset + ga-tools settings) hides tools from tools/list and refuses tools/call."""
    ga_root = _make_fake_ga_root(tmp_path / "fake_ga")
    host = _StubHost(lambda svc, body: {"ok": True})
    rt = _mount_worker_runtime(
        tmp_path,
        host,
        ga_tools_config={"disable": ["web_scan", "plugin_control"], "tool_code_run": False},
        extra_plugins=("plugin-control",),
    )
    try:
        ga_tools = rt.ctx.get("ga.tools")
        ga_tools.register(
            {"type": "function", "function": {"name": "echo_tool", "description": "Echo"}},
            lambda _h, args, _r: f"echo:{args.get('msg', '')}",
        )
        disabled = acp._disabled_tools_of(ga_tools, ["web_execute_js"])
        assert {"web_scan", "web_execute_js", "code_run", "plugin_control"} <= disabled

        adapter = acp.WorkerToolsAdapter(rt.ctx, ga_tools, disabled=disabled)
        assert [s["function"]["name"] for s in adapter.tools()] == ["echo_tool"]
        ok_dis, txt_dis = adapter.call("plugin_control", {"action": "list"})
        assert ok_dis is False and "disabled" in txt_dis

        bridge = acp.ConductorBridge(adapter)
        try:
            entry = acp.ga_tools_server(ga_root, str(tmp_path), bridge, disable_tools=disabled)
            proc = _spawn_mcp(entry)
            try:
                init = _rpc(proc, 1, "initialize", {"protocolVersion": "2025-06-18"})
                instr = init["result"]["instructions"]
                assert "file_read" in instr and "echo_tool" in instr
                assert "web_scan" not in instr and "code_run" not in instr and "plugin_control" not in instr

                names = [t["name"] for t in _rpc(proc, 2, "tools/list")["result"]["tools"]]
                assert names == ["file_read", "file_patch", "file_write", "echo_tool"]

                for idx, blocked in enumerate(("code_run", "web_scan", "web_execute_js", "plugin_control"), start=3):
                    res = _rpc(proc, idx, "tools/call", {"name": blocked, "arguments": {}})["result"]
                    assert res["isError"] is True
                    assert "disabled" in res["content"][0]["text"]

                ok_base = _rpc(proc, 10, "tools/call", {"name": "file_read", "arguments": {"path": "x.py"}})["result"]
                assert ok_base == {"content": [{"type": "text", "text": "read:x.py"}], "isError": False}
                ok_plug = _rpc(proc, 11, "tools/call", {"name": "echo_tool", "arguments": {"msg": "hi"}})["result"]
                assert ok_plug == {"content": [{"type": "text", "text": "echo:hi"}], "isError": False}
            finally:
                proc.stdin.close()
                proc.wait(timeout=10)
        finally:
            bridge.close()

        # Disabling all 6 base GA tools without a bridge omits the MCP server altogether.
        assert acp.ga_tools_server(ga_root, str(tmp_path), None, disable_tools=acp.GA_BASE_TOOLS) is None
    finally:
        rt.dispose()
    assert host.calls == []


def test_worker_tools_bridge_auth_and_lifecycle(acp, tmp_path):
    """Bad tokens and unknown ops are rejected without executing tools; close() stops serving."""
    calls = []
    fake_tools = SimpleNamespace(
        added={"plugin_control": ({"type": "function", "function": {"name": "plugin_control"}},
                                  lambda _h, a, _r: (calls.append(a), "ok")[1])},
        disabled={},
    )
    adapter = acp.WorkerToolsAdapter(None, fake_tools)
    bridge = acp.ConductorBridge(adapter)
    spec = importlib.util.spec_from_file_location("gah_ga_mcp_auth_test", ACP_PLUGIN / "ga_mcp.py")
    mcp = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mcp)
    try:
        bad = mcp.bridge_request(bridge.port, "bad-token", {"op": "call", "name": "plugin_control", "args": {"action": "list"}}, timeout=5)
        assert bad["ok"] is False and calls == []
        bad_list = mcp.bridge_request(bridge.port, "bad-token", {"op": "list"}, timeout=5)
        assert bad_list["ok"] is False and "tools" not in bad_list
        bad_op = mcp.bridge_request(bridge.port, bridge.token, {"op": "noop"}, timeout=5)
        assert bad_op["ok"] is False
        ok = mcp.bridge_request(bridge.port, bridge.token, {"op": "call", "name": "plugin_control", "args": {"action": "list"}}, timeout=5)
        assert ok == {"ok": True, "text": "ok"} and calls == [{"action": "list"}]
    finally:
        bridge.close()


# ---------------------------------------------------------------- Turn unwrapping for plugin_control

@pytest.mark.parametrize("title, expected", [
    ("mcp__ga-tools__plugin_control", "plugin_control"),
    ("mcp_ga-tools_plugin_control", "plugin_control"),
    ("Run mcp__ga-tools__plugin_control", "plugin_control"),
    ("ga-tools.plugin_control", "plugin_control"),
    ("MCP Tool ga-tools.plugin_control", "plugin_control"),
    ("plugin_control (ga-tools MCP Server)", "plugin_control"),
    ("MCP Tool plugin_control (ga-tools MCP Server)", "plugin_control"),
    ("mcp__ga-tools__vision_ask", "vision_ask"),
    ("mcp__ga-tools__swarm_respawn_member", "swarm_respawn_member"),
    ("Run mcp_ga-tools_board_post", "board_post"),
    ("MCP Tool ga-tools.task_claim", "task_claim"),
    ("MCP Tool search_docs", "MCP Tool search_docs"),
])
def test_turn_normalizes_ga_tools_titles(acp, title, expected):
    assert acp.Turn.tool_name({"title": title}) == expected


def test_turn_unwraps_lazy_mcp_plugin_control_into_transcript(acp):
    events = []
    ctx = SimpleNamespace(emit=lambda name, data: events.append((name, data)))
    turn = acp.Turn(ctx, "Antigravity")
    turn.start()
    turn.update({
        "sessionUpdate": "tool_call",
        "toolCallId": "pc-1",
        "title": "MCP Tool plugin_control",
        "status": "in_progress",
        "rawInput": {
            "ServerName": "ga-tools",
            "ToolName": "plugin_control",
            "Arguments": {"action": "rescan"},
        },
    })
    turn.update({
        "sessionUpdate": "tool_call_update",
        "toolCallId": "pc-1",
        "status": "completed",
        "rawOutput": '{"ok": true}',
    })
    turn.update({
        "sessionUpdate": "tool_call",
        "toolCallId": "pc-2",
        "title": "call_mcp_tool",
        "status": "completed",
        "rawInput": {
            "ServerName": "ga-tools",
            "ToolName": "plugin_control",
            "Arguments": {"action": "enable", "name": "my-plugin"},
        },
        "rawOutput": '{"enabled": true}',
    })
    turn.finish("end_turn", None)

    msg = {"role": "assistant", "status": "running"}
    for name, data in events:
        apply_event([msg], name, data)
    tools = [t for t_turn in msg["turns"] for t in t_turn["tools"]]
    assert [(t["name"], t["args"], t["ok"]) for t in tools] == [
        ("plugin_control", {"action": "rescan"}, True),
        ("plugin_control", {"action": "enable", "name": "my-plugin"}, True),
    ]


# ---------------------------------------------------------------- Preset prompt + Conductor isolation harness

class _FakeRuns:
    def __init__(self, sessions):
        self.lock = sessions.lock

    def active_for(self, sid):
        return None


class _DirectRpcBridge:
    def __init__(self, rpc_fn, sid, run_id):
        self.rpc_fn = rpc_fn
        self.sid = sid
        self.run_id = run_id
        self.cancelled = threading.Event()
        self.calls = []

    def call(self, service, body=None, timeout=None):
        self.calls.append((service, body))
        return self.rpc_fn(body or {}, SimpleNamespace(session_id=self.sid, run_id=self.run_id))


class _FakeTurn:
    def __init__(self, ctx, label):
        pass

    def start(self):
        pass

    def update(self, *args):
        pass

    def finish(self, stop_reason, usage, error):
        return "acp-ok"


class _FakeCtx:
    def __init__(self, services):
        self.services = dict(services)
        self.events = []

    def get(self, key, default=None):
        return self.services.get(key, default)

    def has(self, key):
        return key in self.services

    def emit(self, name, data):
        self.events.append((name, data))


class _ProbeAcp:
    """Stub ACP client that records prompts, mcpServers, and optionally probes the live ga_mcp.py."""

    serial = 0
    prompts = []
    mcp_entries = []
    live_probe = None
    fail_resume_ids = set()
    fail_prompt = False

    def __init__(self, spec, cwd, **kw):
        self.spec = spec
        self.session = None

    def initialize(self):
        pass

    def open(self, cwd, session_id=None, mcp_servers=None):
        servers = list(mcp_servers or [])
        _ProbeAcp.mcp_entries.append(servers)
        if _ProbeAcp.live_probe is not None and servers:
            _ProbeAcp.live_probe(servers[0])
        if session_id and session_id not in _ProbeAcp.fail_resume_ids:
            self.session = session_id
            return {}, True
        _ProbeAcp.serial += 1
        self.session = f"{self.spec['id']}-sess-{_ProbeAcp.serial}"
        return {}, False

    def request(self, method, params, timeout=None):
        if method == "session/prompt":
            _ProbeAcp.prompts.append((self.spec["id"], self.session, params["prompt"][0]["text"]))
            if _ProbeAcp.fail_prompt:
                raise ValueError("simulated prompt failure")
            return {"stopReason": "end_turn"}
        return {}

    def close(self):
        pass


def _make_agent():
    return SimpleNamespace(
        history=[], llmclients=[], llmclient=None, handler=None,
        task_queue=SimpleNamespace(unfinished_tasks=0), is_running=False,
    )


@pytest.fixture
def acp_env(acp, tmp_path, monkeypatch):
    _ProbeAcp.serial = 0
    _ProbeAcp.prompts = []
    _ProbeAcp.mcp_entries = []
    _ProbeAcp.live_probe = None
    _ProbeAcp.fail_resume_ids = set()
    _ProbeAcp.fail_prompt = False

    data_home = tmp_path / "portable-gah"
    data_home.mkdir()
    monkeypatch.setenv("GAH_HOME", str(data_home))
    monkeypatch.setattr(acp, "Acp", _ProbeAcp)
    monkeypatch.setattr(acp, "Turn", _FakeTurn)
    monkeypatch.setattr(acp, "agents", lambda config: {
        "agy": {"id": "agy", "name": "Antigravity", "command": ["agy", "acp"]},
        "claude": {"id": "claude", "name": "Claude Code", "command": ["claude"]},
    })

    fake_ga = _make_fake_ga_root(tmp_path / "ga_root")
    (fake_ga / "memory").mkdir()
    (fake_ga / "memory" / "global_mem_insight.txt").write_text("L1 insight line", encoding="utf-8")
    monkeypatch.setattr(acp, "ga_root", lambda: fake_ga)

    sessions = Sessions(_make_agent(), tmp_path / "sessions.sqlite3")
    sid = sessions.current()["id"]
    runs = _FakeRuns(sessions)
    config = {"ga_memory": False, "ga_tools": True}
    rpc, route, bind, read = acp.direct_store(runs, sessions, config)

    class Harness:
        def __init__(self):
            self.acp = acp
            self.data_home = data_home
            self.ga_root = fake_ga
            self.sessions = sessions
            self.runs = runs
            self.sid = sid
            self.config = config
            self.rpc = rpc
            self.bind = bind
            self.read = read
            self.seq = 0

        def restart_store(self):
            self.rpc, _, self.bind, self.read = self.acp.direct_store(self.runs, self.sessions, self.config)

        def send(self, query, *, ga_tools=None, conductor=None, swarm=None, config_override=None):
            self.seq += 1
            rid = f"run-{self.seq}"
            bridge = _DirectRpcBridge(self.rpc, self.sid, rid)
            services = {"run.host": bridge, "run.context": {"workspace": str(tmp_path)}}
            if ga_tools is not None:
                services["ga.tools"] = ga_tools
            if conductor is not None:
                services["conductor.bridge"] = conductor
            if swarm is not None:
                services["swarm.bridge"] = swarm
            ctx = _FakeCtx(services)
            cfg = {**self.config, **(config_override or {})}
            return self.acp.direct_request(ctx, cfg, {"source": "user", "query": query}, lambda req: "ga-native")

    yield Harness()
    sessions.close()


@pytest.mark.parametrize("role", ["member", "coordinator"])
def test_swarm_direct_request_bridges_role_and_worker_tools(acp_env, role):
    calls, results = [], {}

    def schema(name):
        return {"type": "function", "function": {"name": name, "description": name}}

    def invoke(name, args):
        calls.append((name, args))
        return "swarm:" + name

    names = ["board_post", "task_claim"]
    if role == "coordinator":
        names.append("swarm_add_member")
    swarm = SimpleNamespace(role=lambda: role, tools=lambda: [schema(n) for n in names], call=invoke,
                            prompt=lambda full: f"{role} {'full' if full else 'refresh'}")
    worker = SimpleNamespace(added={n: (schema(n), lambda *_: "worker-ok")
                                    for n in ("board_post", "swarm_end_turn", "vision_ask")}, disabled={})

    def probe(entry):
        proc = _spawn_mcp(entry)
        try:
            _rpc(proc, 1, "initialize", {"protocolVersion": "2025-06-18"})
            results["names"] = [t["name"] for t in _rpc(proc, 2, "tools/list")["result"]["tools"]]
            for mid, (name, args) in enumerate((("board_post", {"text": "done"}), ("task_claim", {"id": "T1"}),
                                                ("vision_ask", {}), ("swarm_end_turn", {})), 3):
                results[name] = _rpc(proc, mid, "tools/call", {"name": name, "arguments": args})["result"]
        finally:
            proc.kill()
            proc.wait(timeout=5)

    acp_env.bind(acp_env.sid, agent="agy")
    _ProbeAcp.live_probe = probe
    acp_env.send("first", ga_tools=worker, swarm=swarm)
    _ProbeAcp.live_probe = None
    assert set(names) <= set(results["names"])
    assert results["names"].count("board_post") == 1 and "swarm_end_turn" not in results["names"]
    assert results["swarm_end_turn"]["isError"]
    assert calls == [("board_post", {"text": "done"}), ("task_claim", {"id": "T1"})]
    for name in ("board_post", "task_claim", "vision_ask"):
        assert not results[name]["isError"]
        assert results[name]["content"][0]["text"] == ("worker-ok" if name == "vision_ask" else "swarm:" + name)
    first = _ProbeAcp.prompts[-1][2]
    assert f"{role} full" in first and "ga-tools" in first and first.endswith("first")
    acp_env.send("again", ga_tools=worker, swarm=swarm)
    resumed = _ProbeAcp.prompts[-1][2]
    assert f"{role} refresh" in resumed and f"{role} full" not in resumed and resumed.endswith("again")


def test_swarm_coordinator_gets_acp_model_hint(acp_env):
    hooks = {}
    ctx = _FakeCtx({"ga.tools": SimpleNamespace(names=lambda: ["swarm_add_member"])})
    ctx.on = hooks.__setitem__
    acp_env.acp.apply(ctx, acp_env.config)
    prompt = hooks["ga.system_prompt"]("base", lambda text: text)
    assert "acp:<agent>:<model>" in prompt and "agy (Antigravity)" in prompt
    assert "swarm_set_member_model" in prompt and "conductor_dispatch" not in prompt


def test_conductor_mode_isolation_blocks_plugin_control_and_write_tools(acp_env):
    """Conductor parent mode must never leak plugin_control or non-readonly GA tools."""
    class _ParentConductor:
        def __init__(self, role_name="parent"):
            self._role = role_name

        def role(self):
            return self._role

        def tools(self):
            if self._role != "parent":
                return []
            return [
                {"type": "function", "function": {"name": "conductor_dispatch", "description": "Dispatch"}},
                {"type": "function", "function": {"name": "conductor_say", "description": "Say"}},
            ]

        def prompt(self, full=True):
            return "### Conductor mode\nDelegate only." if self._role == "parent" else ""

        def call(self, name, args):
            return name in ("conductor_dispatch", "conductor_say"), f"conductor:{name}"

    plugin_calls = []
    fake_ga_tools = SimpleNamespace(
        added={
            "plugin_control": ({"type": "function", "function": {"name": "plugin_control", "description": "Manage plugins"}},
                               lambda _h, a, _r: (plugin_calls.append(a), "plugin-ok")[1]),
            "vision_ask": ({"type": "function", "function": {"name": "vision_ask", "description": "See image"}},
                           lambda _h, a, _r: "vision-ok"),
        },
        disabled={},
    )

    probed = {}

    def probe_live(entry):
        proc = _spawn_mcp(entry)
        try:
            probed["init"] = _rpc(proc, 1, "initialize", {"protocolVersion": "2025-06-18"})["result"]
            probed["tools"] = [t["name"] for t in _rpc(proc, 2, "tools/list")["result"]["tools"]]
            probed["call_plugin"] = _rpc(proc, 3, "tools/call", {"name": "plugin_control", "arguments": {"action": "list"}})["result"]
            probed["call_code_run"] = _rpc(proc, 4, "tools/call", {"name": "code_run", "arguments": {"script": "1+1"}})["result"]
            probed["call_file_read"] = _rpc(proc, 5, "tools/call", {"name": "file_read", "arguments": {"path": "a.txt"}})["result"]
            probed["call_dispatch"] = _rpc(proc, 6, "tools/call", {"name": "conductor_dispatch", "arguments": {}})["result"]
        finally:
            proc.stdin.close()
            proc.wait(timeout=10)

    acp_env.sessions.remember(preset="creative")
    acp_env.bind(acp_env.sid, agent="agy")
    _ProbeAcp.live_probe = probe_live
    acp_env.send("协调任务", ga_tools=fake_ga_tools, conductor=_ParentConductor("parent"))

    # Conductor parent sees ONLY read-only GA tools (file_read, web_scan) + conductor tools.
    assert set(probed["tools"]) == {"file_read", "web_scan", "conductor_dispatch", "conductor_say"}
    assert "plugin_control" not in probed["tools"] and "vision_ask" not in probed["tools"]
    assert "code_run" not in probed["tools"] and "file_write" not in probed["tools"]
    assert probed["call_plugin"]["isError"] is True
    assert probed["call_code_run"]["isError"] is True and "disabled" in probed["call_code_run"]["content"][0]["text"]
    assert probed["call_file_read"]["isError"] is False
    assert probed["call_dispatch"] == {"content": [{"type": "text", "text": "conductor:conductor_dispatch"}], "isError": False}
    assert plugin_calls == []
    # Prompt must not falsely tell conductor parent that plugin_control is available on ga-tools.
    sent_prompt = _ProbeAcp.prompts[-1][2]
    assert "### Conductor mode" in sent_prompt
    assert "[Mode tools:" not in sent_prompt

    # When role is 'none' (non-conductor session), plugin_control IS exposed and callable!
    probed_none = {}

    def probe_none(entry):
        proc = _spawn_mcp(entry)
        try:
            probed_none["tools"] = [t["name"] for t in _rpc(proc, 1, "tools/list")["result"]["tools"]]
            probed_none["call_plugin"] = _rpc(proc, 2, "tools/call", {"name": "plugin_control", "arguments": {"action": "rescan"}})["result"]
        finally:
            proc.stdin.close()
            proc.wait(timeout=10)

    acp_env.bind(acp_env.sid, agent="claude")
    _ProbeAcp.live_probe = probe_none
    acp_env.send("写个插件并重载", ga_tools=fake_ga_tools, conductor=_ParentConductor("none"))
    assert "plugin_control" in probed_none["tools"] and "vision_ask" in probed_none["tools"]
    assert "conductor_dispatch" not in probed_none["tools"]
    assert probed_none["call_plugin"] == {"content": [{"type": "text", "text": "plugin-ok"}], "isError": False}
    assert plugin_calls == [{"action": "rescan"}]


def test_creative_preset_injects_sop_data_dir_and_tool_note_once(acp_env):
    """Creative mode injects expanded prompt + plugin_dev_sop.md + {data_dir} once on new session."""
    fake_ga_tools = SimpleNamespace(
        added={"plugin_control": ({"type": "function", "function": {"name": "plugin_control"}}, lambda _h, a, _r: "ok")},
        disabled={},
    )
    acp_env.sessions.remember(preset="creative")
    acp_env.bind(acp_env.sid, agent="agy")

    acp_env.send("帮我写一个新插件", ga_tools=fake_ga_tools)
    p1 = _ProbeAcp.prompts[-1][2]
    resolved_home = str(acp_env.data_home.resolve())
    assert "[GAH MODE: Creative (creative)]" in p1
    assert "You are in Creative mode" in p1
    assert "# [GA-Harness Plugin & Mode Development SOP]" in p1
    assert "{data_dir}" not in p1
    assert f"{resolved_home}/plugins/" in p1 and f"{resolved_home}/presets/" in p1
    assert "`plugin_control`" in p1 and "`ga-tools` MCP server" in p1
    assert "FULL_GA_L0_SYSTEM_PROMPT_SHOULD_NOT_LEAK" not in p1
    assert p1.endswith("帮我写一个新插件")
    # MCP server entry carried --bridge so plugin_control is served even if ga_tools=False.
    assert "--bridge" in _ProbeAcp.mcp_entries[-1][0]["args"]

    # Turn 2 resumes the same ACP session still in Creative mode -> no repeated SOP.
    acp_env.send("给它加个图标", ga_tools=fake_ga_tools)
    assert _ProbeAcp.prompts[-1][2] == "给它加个图标"

    # Even with ga_tools=False (user disabled base GA tools), plugin_control is still bridged!
    acp_env.bind(acp_env.sid, agent="claude")
    acp_env.send("用 claude 写插件", ga_tools=fake_ga_tools, config_override={"ga_tools": False})
    mcp_entry = _ProbeAcp.mcp_entries[-1][0]
    assert "--ga-root" not in mcp_entry["args"] and "--bridge" in mcp_entry["args"]


def test_standard_preset_has_no_extra_mode_prompt(acp_env):
    """Standard mode (preset=None or 'standard') injects zero mode boilerplate."""
    acp_env.bind(acp_env.sid, agent="agy")
    acp_env.send("你好")
    assert _ProbeAcp.prompts[-1][2] == "你好"
    acp_env.send("继续")
    assert _ProbeAcp.prompts[-1][2] == "继续"


def test_custom_preset_prompt_file_and_disable_tools_with_memory(acp_env):
    """Custom preset expands prompt_file + {data_dir} and propagates disable_tools to MCP & memory."""
    pdir = acp_env.data_home / "presets"
    pdir.mkdir(parents=True, exist_ok=True)
    (pdir / "audit_rules.md").write_text("Audit rules stored under {data_dir}/audits.", encoding="utf-8")
    (pdir / "auditor.toml").write_text(textwrap.dedent("""
        name = "Security Auditor"
        plugins = ["*"]
        prompt = "Operate in read-only audit mode."
        prompt_file = "audit_rules.md"
        disable_tools = ["code_run", "web_scan"]
    """), encoding="utf-8")

    acp_env.sessions.remember(preset="auditor")
    acp_env.bind(acp_env.sid, agent="agy")
    acp_env.send("审计一下配置", config_override={"ga_memory": True})

    prompt = _ProbeAcp.prompts[-1][2]
    resolved_home = str(acp_env.data_home.resolve())
    assert "[GA MEMORY]" in prompt
    assert "[GAH MODE: Security Auditor (auditor)]" in prompt
    assert "Operate in read-only audit mode." in prompt
    assert f"Audit rules stored under {resolved_home}/audits." in prompt
    assert "{data_dir}" not in prompt
    # Memory context only lists enabled base tools, not disabled code_run / web_scan.
    mem_section = prompt.split("[/GA MEMORY]")[0]
    assert "file_read" in mem_section and "web_execute_js" in mem_section
    assert "code_run" not in mem_section and "web_scan" not in mem_section
    # MCP args carry --disable-tool for both disabled tools.
    mcp_args = _ProbeAcp.mcp_entries[-1][0]["args"]
    disabled_flags = [mcp_args[i + 1] for i, a in enumerate(mcp_args) if a == "--disable-tool"]
    assert set(disabled_flags) == {"code_run", "web_scan"}


def test_resumed_acp_session_preset_switching_and_mentions(acp_env):
    """Mid-session preset switches (standard <-> creative <-> custom, prompt edits, retries, @mentions)."""
    fake_ga_tools = SimpleNamespace(
        added={"plugin_control": ({"type": "function", "function": {"name": "plugin_control"}}, lambda _h, a, _r: "ok")},
        disabled={},
    )
    acp_env.bind(acp_env.sid, agent="agy")

    # 1. Start in Standard mode -> no mode block.
    acp_env.send("第一轮标准模式")
    assert _ProbeAcp.prompts[-1][2] == "第一轮标准模式"
    sess_id = acp_env.read(acp_env.sid)["acp_session"]

    # 2. Switch Standard -> Creative on the SAME resumed ACP session -> injects switch + SOP!
    acp_env.sessions.remember(preset="creative")
    acp_env.send("切到创造模式写插件", ga_tools=fake_ga_tools)
    assert acp_env.read(acp_env.sid)["acp_session"] == sess_id
    p_switch = _ProbeAcp.prompts[-1][2]
    assert "[GAH MODE SWITCH: standard -> Creative (creative)]" in p_switch
    assert "# [GA-Harness Plugin & Mode Development SOP]" in p_switch
    assert "`plugin_control`" in p_switch
    assert p_switch.endswith("切到创造模式写插件")

    # 3. Restart store (SQLite persistence check) -> Turn 3 still Creative -> no duplicate injection.
    acp_env.restart_store()
    acp_env.send("继续改插件", ga_tools=fake_ga_tools)
    assert _ProbeAcp.prompts[-1][2] == "继续改插件"

    # 4. Switch Creative -> Standard -> injects concise reset notice once.
    acp_env.sessions.remember(preset=None)
    acp_env.send("回到普通对话")
    p_reset = _ProbeAcp.prompts[-1][2]
    assert "[GAH MODE SWITCH: creative -> Standard (standard)]" in p_reset
    assert "no longer apply" in p_reset
    assert "Plugin & Mode Development SOP" not in p_reset
    assert p_reset.endswith("回到普通对话")

    # 5. Next turn in Standard -> clean again.
    acp_env.send("再聊一句")
    assert _ProbeAcp.prompts[-1][2] == "再聊一句"

    # 6. Custom preset switch with failed prompt does NOT consume preset_ack -> retry still injects.
    pdir = acp_env.data_home / "presets"
    pdir.mkdir(parents=True, exist_ok=True)
    custom_file = pdir / "writer.toml"
    custom_file.write_text('name = "Writer"\nprompt = "Draft v1."\n', encoding="utf-8")
    acp_env.sessions.remember(preset="writer")
    _ProbeAcp.fail_prompt = True
    with pytest.raises(RuntimeError, match="simulated prompt failure"):
        acp_env.send("写一段")
    assert "Draft v1." in _ProbeAcp.prompts[-1][2]

    _ProbeAcp.fail_prompt = False
    acp_env.send("重试写一段")
    assert "[GAH MODE SWITCH: standard -> Writer (writer)]" in _ProbeAcp.prompts[-1][2]
    assert "Draft v1." in _ProbeAcp.prompts[-1][2]

    # 7. Editing the custom preset's prompt on disk triggers a one-time MODE UPDATED injection.
    custom_file.write_text('name = "Writer"\nprompt = "Draft v2."\n', encoding="utf-8")
    acp_env.send("按新版规范写")
    p_updated = _ProbeAcp.prompts[-1][2]
    assert "[GAH MODE UPDATED: Writer (writer)]" in p_updated
    assert "Draft v2." in p_updated

    # 8. @mention turn in Creative mode also receives Creative prompt + plugin_control bridge.
    acp_env.sessions.remember(preset="creative")
    acp_env.send("@claude 帮我检查插件", ga_tools=fake_ga_tools)
    p_mention = _ProbeAcp.prompts[-1][2]
    assert _ProbeAcp.prompts[-1][0] == "claude"
    assert "[GAH MODE: Creative (creative)]" in p_mention
    assert "# [GA-Harness Plugin & Mode Development SOP]" in p_mention
    assert p_mention.endswith("帮我检查插件")
