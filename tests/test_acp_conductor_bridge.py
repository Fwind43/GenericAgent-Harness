"""acp-agents conductor bridge: ga_mcp.py serves a run's conductor tools over MCP."""
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parent.parent / "ga_harness" / "plugins" / "acp-agents"


@pytest.fixture(scope="module")
def acp():
    spec = importlib.util.spec_from_file_location("gah_acp_agents_bridge_test", PLUGIN / "main.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class FakeConductor:
    def __init__(self):
        self.calls = []

    def tools(self):
        return [{"type": "function", "function": {
            "name": "conductor_dispatch", "description": "Dispatch a task",
            "parameters": {"type": "object", "properties": {"task": {"type": "string"}}}}}]

    def call(self, name, args):
        self.calls.append((name, args))
        return name == "conductor_dispatch", f"dispatched {args.get('task')}"


def rpc(proc, mid, method, params=None):
    proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": mid, "method": method, "params": params or {}}) + "\n")
    proc.stdin.flush()
    return json.loads(proc.stdout.readline())


def test_ga_mcp_forwards_conductor_tools(acp, tmp_path):
    impl = FakeConductor()
    bridge = acp.ConductorBridge(impl)
    try:
        entry = acp.ga_tools_server(None, str(tmp_path), bridge)
        assert "--ga-root" not in entry["args"] and "--bridge" in entry["args"]
        env = {**{e["name"]: e["value"] for e in entry["env"]}, "SYSTEMROOT": __import__("os").environ.get("SYSTEMROOT", "")}
        proc = subprocess.Popen([sys.executable, *entry["args"]], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, text=True, encoding="utf-8", env=env)
        try:
            init = rpc(proc, 1, "initialize", {"protocolVersion": "2025-06-18"})
            assert "Conductor tools" in init["result"]["instructions"]
            tools = rpc(proc, 2, "tools/list")["result"]["tools"]
            assert [t["name"] for t in tools] == ["conductor_dispatch"]
            assert tools[0]["inputSchema"]["properties"]["task"]["type"] == "string"
            done = rpc(proc, 3, "tools/call", {"name": "conductor_dispatch", "arguments": {"task": "x"}})["result"]
            assert done == {"content": [{"type": "text", "text": "dispatched x"}], "isError": False}
            missing = rpc(proc, 4, "tools/call", {"name": "code_run", "arguments": {}})["result"]
            assert missing["isError"]
        finally:
            proc.stdin.close()
            proc.wait(timeout=10)
        assert impl.calls == [("conductor_dispatch", {"task": "x"})]
    finally:
        bridge.close()


def test_bridge_rejects_bad_token(acp):
    impl = FakeConductor()
    bridge = acp.ConductorBridge(impl)
    try:
        spec = importlib.util.spec_from_file_location("gah_ga_mcp_bridge_test", PLUGIN / "ga_mcp.py")
        mcp = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mcp)
        reply = mcp.bridge_request(bridge.port, "wrong", {"op": "call", "name": "conductor_dispatch", "args": {}}, timeout=10)
        assert reply["ok"] is False and impl.calls == []
        assert mcp.bridge_request(bridge.port, bridge.token, {"op": "list"}, timeout=10)["tools"]
    finally:
        bridge.close()


@pytest.mark.parametrize("title, name", [
    ("mcp__ga-tools__conductor_say", "conductor_say"),
    ("ga-tools.conductor_dispatch", "conductor_dispatch"),
    ("conductor_say (ga-tools MCP Server)", "conductor_say"),
    ("Run mcp_ga-tools_conductor_say", "conductor_say"),
    ("mcp_ga-tools_conductor_dispatch", "conductor_dispatch"),
    ("Run mcp__ga-tools__conductor_send", "conductor_send"),
    ("MCP Tool conductor_say", "conductor_say"),
    ("Call MCP Tool conductor_finish", "conductor_finish"),
    ("Call MCP Tool: conductor_dispatch", "conductor_dispatch"),
    ("MCP Tool autopilot_finish", "autopilot_finish"),
    ("MCP Tool autopilot_checkpoint (ga-tools MCP Server)", "autopilot_checkpoint"),
    ("MCP Tool ga-tools.conductor_say", "conductor_say"),
    ("MCP Tool mcp__ga-tools__conductor_say", "conductor_say"),
    ("MCP Tool search_docs", "MCP Tool search_docs"),
    ("Read conductor_say.md", "Read conductor_say.md"),
    ("Run cmd /c dir", "Run cmd /c dir"),
    ("Read file", "Read file"),
])
def test_tool_titles_normalise_to_conductor_names(acp, title, name):
    assert acp.Turn.tool_name({"title": title}) == name


def test_mcp_wrapper_tool_name_and_args_unwrap(acp):
    """Issue #23: agy lazy-MCP rawInput wraps ServerName/ToolName/Arguments."""
    say = {
        "title": "MCP Tool conductor_say",
        "rawInput": {
            "ServerName": "ga-tools",
            "ToolName": "conductor_say",
            "Arguments": {"text": "收到，我来接手做主管。"},
        },
    }
    assert acp.Turn.tool_name(say) == "conductor_say"
    assert acp.Turn.tool_args(say) == {"text": "收到，我来接手做主管。"}

    # Generic title still resolves from rawInput ToolName for ga-tools and conductor/autopilot tools.
    generic_finish = {
        "title": "call_mcp_tool",
        "rawInput": {"ServerName": "ga-tools", "ToolName": "conductor_finish", "Arguments": {"summary": "ok"}},
    }
    assert acp.Turn.tool_name(generic_finish) == "conductor_finish"
    assert acp.Turn.tool_args(generic_finish) == {"summary": "ok"}

    ga_file_read = {
        "title": "MCP Tool file_read",
        "rawInput": {"ServerName": "ga-tools", "ToolName": "file_read", "Arguments": {"path": "a.py"}},
    }
    assert acp.Turn.tool_name(ga_file_read) == "file_read"
    assert acp.Turn.tool_args(ga_file_read) == {"path": "a.py"}

    other_server_auto = {
        "title": "call_mcp_tool",
        "rawInput": {"ServerName": "custom-mcp", "ToolName": "autopilot_checkpoint", "Arguments": {"next_step": "x"}},
    }
    assert acp.Turn.tool_name(other_server_auto) == "autopilot_checkpoint"
    assert acp.Turn.tool_args(other_server_auto) == {"next_step": "x"}

    # Non-ga-tools, non-conductor MCP tools keep their display title while unwrapping Arguments cleanly.
    third_party = {
        "title": "MCP Tool search_docs",
        "rawInput": {"ServerName": "docs-mcp", "ToolName": "search_docs", "Arguments": {"query": "acp"}},
    }
    assert acp.Turn.tool_name(third_party) == "MCP Tool search_docs"
    assert acp.Turn.tool_args(third_party) == {"query": "acp"}

    # Zero-arg wrapper and JSON-encoded Arguments / rawInput.
    zero_arg = {"title": "MCP Tool conductor_models", "rawInput": {"ServerName": "ga-tools", "ToolName": "conductor_models"}}
    assert acp.Turn.tool_name(zero_arg) == "conductor_models"
    assert acp.Turn.tool_args(zero_arg) == {}

    json_args = {
        "title": "MCP Tool conductor_say",
        "rawInput": json.dumps({"serverName": "ga-tools", "toolName": "conductor_say", "arguments": '{"text": "hi"}'}),
    }
    assert acp.Turn.tool_name(json_args) == "conductor_say"
    assert acp.Turn.tool_args(json_args) == {"text": "hi"}

    # Plain rawInput (legacy/eager format) and unrelated dicts stay untouched.
    plain = {"title": "Run mcp_ga-tools_conductor_say", "rawInput": {"text": "legacy"}}
    assert acp.Turn.tool_name(plain) == "conductor_say"
    assert acp.Turn.tool_args(plain) == {"text": "legacy"}

    unrelated = {"title": "Custom Tool", "rawInput": {"ToolName": "x", "ServerName": "ga-tools", "extra": 1}}
    assert acp.Turn.tool_name(unrelated) == "Custom Tool"
    assert acp.Turn.tool_args(unrelated) == {"ToolName": "x", "ServerName": "ga-tools", "extra": 1}


class _EventCtx:
    def __init__(self):
        self.events = []

    def emit(self, name, data):
        self.events.append((name, data))


def test_turn_agy_lazy_mcp_conductor_say_reaches_transcript_and_channels(acp, tmp_path):
    """End-to-end event contract: Turn -> run_output (ChatMessage shape) & channels Hub."""
    import time
    from ga_harness.channels import Adapter, Bindings, Hub
    from ga_harness.run_output import apply_event

    spoken = "收到，我来接手做主管。"
    ctx = _EventCtx()
    turn = acp.Turn(ctx, "Antigravity")
    turn.start()
    turn.update({
        "sessionUpdate": "tool_call",
        "toolCallId": "call-1",
        "title": "MCP Tool conductor_say",
        "status": "in_progress",
        "rawInput": {
            "ServerName": "ga-tools",
            "ToolName": "conductor_say",
            "Arguments": {"text": spoken},
        },
    })
    turn.update({
        "sessionUpdate": "tool_call_update",
        "toolCallId": "call-1",
        "status": "completed",
        "rawOutput": "Sent.",
    })
    turn.update({
        "sessionUpdate": "agent_message_chunk",
        "content": {"type": "text", "text": spoken},
    })
    turn.finish("end_turn", None)

    # 1) Transcript accumulated by run_output matches ChatMessage.tsx (SAY_TOOL + sayText).
    message = {"role": "assistant", "status": "running"}
    for name, data in ctx.events:
        apply_event([message], name, data)
    tools = [t for t_turn in message["turns"] for t in t_turn["tools"]]
    assert len(tools) == 1
    assert tools[0]["name"] == "conductor_say"
    assert tools[0]["args"] == {"text": spoken}
    assert tools[0]["status"] == "done" and tools[0]["ok"] is True

    # 2) Channels Hub pushes conductor_say mid-run, suppresses progress card, and dedups closing reply.
    class _FakeAdapter(Adapter):
        name = "fake"

        def __init__(self):
            self.sent = []
            self.progress_events = []

        def send(self, chat_id, text):
            self.sent.append((chat_id, text))

        def progress(self, chat_id, run_id, name, data):
            self.progress_events.append((run_id, name, data))

    class _FakeRuns:
        def get(self, rid):
            return {"id": rid, "session_id": "s1", "source": "channel:fake"}

    class _FakeSessions:
        def get(self, sid):
            return {"id": sid}

    adapter = _FakeAdapter()
    hub = Hub(_FakeRuns(), _FakeSessions(), Bindings(tmp_path / "ch.db"))
    try:
        hub.register(adapter)
        hub.bindings.set("fake", "chat-1", "s1")
        for name, data in ctx.events:
            hub.on_run_event({"run_id": "r1", "session_id": "s1", "name": name, "data": data})
        hub.on_run_finished({
            "run": {"id": "r1", "source": "channel:fake", "status": "done"},
            "session_id": "s1",
            "message": message,
        })
        deadline = time.monotonic() + 3.0
        while len(adapter.sent) < 1 and time.monotonic() < deadline:
            time.sleep(0.02)
        time.sleep(0.05)  # allow any unintended duplicate to drain
        assert adapter.sent == [("chat-1", spoken)]
        assert not any(ev_name in ("tool.call", "tool.result") for _, ev_name, _ in adapter.progress_events)
    finally:
        hub.close()


def test_turn_agy_lazy_mcp_meta_tools_recognized_by_conductor(acp):
    """conductor_finish / autopilot_finish / autopilot_checkpoint normalize so conductor recognizes them."""
    from ga_harness.run_output import apply_event

    spec = importlib.util.spec_from_file_location(
        "gah_conductor_flags_test",
        PLUGIN.parent / "conductor" / "main.py",
    )
    conductor_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(conductor_mod)

    ctx = _EventCtx()
    turn = acp.Turn(ctx, "Antigravity")
    turn.start()
    for i, tool_name in enumerate(("conductor_finish", "autopilot_checkpoint", "autopilot_finish"), 1):
        turn.update({
            "sessionUpdate": "tool_call",
            "toolCallId": f"m-{i}",
            "title": f"MCP Tool {tool_name}",
            "status": "completed",
            "rawInput": {"ServerName": "ga-tools", "ToolName": tool_name, "Arguments": {"reason": "done"}},
            "rawOutput": "ok",
        })
    turn.finish("end_turn", None)

    message = {"role": "assistant", "status": "running"}
    for name, data in ctx.events:
        apply_event([message], name, data)
    names = [t["name"] for t_turn in message["turns"] for t in t_turn["tools"]]
    assert names == ["conductor_finish", "autopilot_checkpoint", "autopilot_finish"]
    asked_user, tool_progress = conductor_mod._message_tool_flags(message)
    assert asked_user is False and tool_progress is False


def test_turn_defers_incomplete_tool_call_until_update_completes(acp):
    """Skeleton/pending tool_call waits for tool_call_update and emits tool.call once without duplicates."""
    from ga_harness.run_output import apply_event

    ctx = _EventCtx()
    turn = acp.Turn(ctx, "Antigravity")
    turn.start()

    # Case 1: empty skeleton tool_call -> populated in tool_call_update -> completed with empty overwrite attempt.
    turn.update({"sessionUpdate": "tool_call", "toolCallId": "t1", "status": "in_progress"})
    assert [e for e in ctx.events if e[0] == "tool.call"] == []
    turn.update({
        "sessionUpdate": "tool_call_update",
        "toolCallId": "t1",
        "title": "MCP Tool conductor_say",
        "status": "in_progress",
        "rawInput": {"ServerName": "ga-tools", "ToolName": "conductor_say", "Arguments": {"text": "delayed hello"}},
    })
    calls = [d for n, d in ctx.events if n == "tool.call"]
    assert len(calls) == 1
    assert calls[0]["name"] == "conductor_say" and calls[0]["args"] == {"text": "delayed hello"}
    # A completion update with empty title/rawInput must not clobber already-known name/input.
    turn.update({
        "sessionUpdate": "tool_call_update",
        "toolCallId": "t1",
        "title": "",
        "rawInput": {},
        "status": "completed",
        "rawOutput": "ok",
    })
    results = [d for n, d in ctx.events if n == "tool.result"]
    assert len(results) == 1 and results[0]["name"] == "conductor_say"

    # Case 2: conductor_say arrives with title only, then rawInput arrives on completed update.
    turn.update({"sessionUpdate": "tool_call", "toolCallId": "t2", "title": "MCP Tool conductor_say", "status": "in_progress"})
    assert len([e for e in ctx.events if e[0] == "tool.call"]) == 1
    turn.update({
        "sessionUpdate": "tool_call_update",
        "toolCallId": "t2",
        "rawInput": {"ServerName": "ga-tools", "ToolName": "conductor_say", "Arguments": {"text": "on complete"}},
        "status": "completed",
    })

    # Case 3: generic call_mcp_tool title without rawInput waits for wrapper rawInput.
    turn.update({"sessionUpdate": "tool_call", "toolCallId": "t3", "title": "call_mcp_tool", "status": "in_progress"})
    assert len([e for e in ctx.events if e[0] == "tool.call"]) == 2
    turn.update({
        "sessionUpdate": "tool_call_update",
        "toolCallId": "t3",
        "rawInput": {"ServerName": "ga-tools", "ToolName": "conductor_dispatch", "Arguments": {"task": "work"}},
        "status": "completed",
    })

    # Case 4: pending zero-arg tool that never gets rawInput still flushes on finish().
    turn.update({"sessionUpdate": "tool_call", "toolCallId": "t4", "title": "MCP Tool conductor_models", "status": "pending"})
    assert len([e for e in ctx.events if e[0] == "tool.call"]) == 3
    turn.finish("end_turn", None)

    # Exactly 4 tool.call + 4 tool.result events, and run_output records 4 distinct tools (no duplicates).
    message = {"role": "assistant", "status": "running"}
    for name, data in ctx.events:
        apply_event([message], name, data)
    tools = [t for t_turn in message["turns"] for t in t_turn["tools"]]
    assert [(t["id"], t["name"], t["args"]) for t in tools] == [
        ("acp:t1", "conductor_say", {"text": "delayed hello"}),
        ("acp:t2", "conductor_say", {"text": "on complete"}),
        ("acp:t3", "conductor_dispatch", {"task": "work"}),
        ("acp:t4", "conductor_models", {}),
    ]
    assert [t["ok"] for t in tools] == [True, True, True, False]


def test_agent_list_carries_cached_models(acp, tmp_path, monkeypatch):
    """Issue #18: the conductor names acp:<agent>:<model> from the picker's options cache."""
    cache = tmp_path / "options.json"
    monkeypatch.setattr(acp, "options_file", lambda: cache)
    assert all(row["models"] == [] for row in acp.agent_list({}))  # no cache yet: no probing
    cache.write_text(json.dumps({"agy": {"at": 0, "data": {"model": {"options": [
        {"value": "gemini-4-neon", "name": "Gemini"}, {"value": "claude-sonnet-5-5-low"}]}}}}), "utf-8")
    rows = {row["id"]: row for row in acp.agent_list({})}
    assert rows["agy"]["models"] == ["gemini-4-neon", "claude-sonnet-5-5-low"]
    assert rows["claude"]["models"] == []
    cache.write_text("not json", "utf-8")
    assert acp.cached_models("agy") == []


def test_acp_mid_run_steer_and_warm_followup(acp, monkeypatch, tmp_path):
    """ACP direct_request consumes mid-run steers at bridged tool boundaries and via warm follow-up prompts."""
    import threading

    # 1. Verify ConductorBridge appends on_tool_result steer text onto bridged tool output.
    class FakeImpl:
        def tools(self):
            return []
        def call(self, name, args):
            return True, f"tool:{name}"

    injected = ["\n\n[User message arrived mid-turn]\n先回答我\n[/User message]"]
    srv = acp.ConductorBridge(FakeImpl(), on_tool_result=lambda: injected.pop(0) if injected else "")
    try:
        import socket
        with socket.create_connection(("127.0.0.1", srv.port), timeout=5) as s:
            req = json.dumps({"op": "call", "name": "swarm_roster", "args": {}, "token": srv.token}) + "\n"
            s.sendall(req.encode("utf-8"))
            resp = json.loads(s.recv(65536).decode("utf-8"))
        assert resp["ok"] is True
        assert resp["text"].startswith("tool:swarm_roster")
        assert "先回答我" in resp["text"]
    finally:
        srv.close()

    # 2. Verify direct_request handles a steer arriving during session/prompt on the warm ACP connection.
    emitted = []
    prompts = []
    listeners = {}

    class FakeBridge:
        cancelled = threading.Event()
        def call(self, service, body=None, timeout=10):
            if "handoff" in (body or {}):
                return {}
            return {"enabled": True, "agent": "agy", "model": "gemini-4-neon", "effort": "high"}
        def on_push(self, topic, fn):
            listeners.setdefault(topic, []).append(fn)
            return lambda: listeners[topic].remove(fn) if fn in listeners[topic] else None
        def emit(self, name, data=None):
            emitted.append((name, data))

    class FakeCtx:
        def __init__(self):
            self.bridge = FakeBridge()
            self.events = []
        def get(self, key):
            if key == "run.host":
                return self.bridge
            if key == "run.context":
                return {"workspace": str(tmp_path)}
            return None
        def emit(self, name, data=None):
            self.events.append((name, data))

    class FakeAcp:
        def __init__(self, spec, cwd, timeout=0, stopped=None, on_update=None, permission="allow", is_busy=None):
            self.session = "acp-s1"
            self.on_update = on_update
        def initialize(self):
            return {}
        def open(self, cwd, prev, mcp_servers):
            return {"configOptions": []}, False
        def request(self, method, params):
            if method == "session/prompt":
                prompts.append(params["prompt"][0]["text"])
                if len(prompts) == 1:
                    # Simulate a user image+text steer arriving while the first prompt is running.
                    for fn in list(listeners.get("steer", ())):
                        fn({
                            "id": "st-warm",
                            "text": "顺便看下这张图",
                            "prompt": "顺便看下这张图\n\n[Attachments: ...]\n- shot.png (image/png, 42 bytes): /tmp/shot.png",
                            "attachments": [{"name": "shot.png", "image": True, "url": "/api/upload/20261219/shot.png"}],
                        })
                    self.on_update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "第一轮完成"}})
                    return {"stopReason": "end_turn", "usage": {"inputTokens": 100, "outputTokens": 20}}
                self.on_update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "进度正常"}})
                return {"stopReason": "end_turn", "usage": {"inputTokens": 50, "outputTokens": 15}}
            return {}
        def close(self):
            pass

    monkeypatch.setattr(acp, "Acp", FakeAcp)
    monkeypatch.setattr(acp, "ga_root", lambda: None)
    ctx = FakeCtx()
    reply = acp.direct_request(ctx, {"ga_memory": False, "ga_tools": False}, {"query": "初始任务", "source": "user"}, lambda r: "")
    assert len(prompts) == 2
    assert "顺便看下这张图" in prompts[1] and "/tmp/shot.png" in prompts[1]
    assert reply == "进度正常"
    turn_texts = [d.get("text") for n, d in ctx.events if n == "assistant.text"]
    assert "第一轮完成" in turn_texts and "进度正常" in turn_texts
    applied = [d for n, d in emitted if n == "steer.applied"]
    assert applied and applied[0]["ids"] == ["st-warm"]
    assert applied[0]["notes"][0]["data"]["attachments"][0]["name"] == "shot.png"
    usage_events = [d for n, d in ctx.events if n == "usage.total"]
    assert usage_events and usage_events[-1]["input"] == 150 and usage_events[-1]["output"] == 35
