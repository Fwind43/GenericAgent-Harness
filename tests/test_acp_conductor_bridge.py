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
    ("Run cmd /c dir", "Run cmd /c dir"),
    ("Read file", "Read file"),
])
def test_tool_titles_normalise_to_conductor_names(acp, title, name):
    assert acp.Turn.tool_name({"title": title}) == name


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
