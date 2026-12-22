"""acp-agents: a reply's header shows the ACP effort, never the host's leftover one (#19)."""
import importlib.util
import threading
from pathlib import Path

import pytest

from ga_harness.run_output import apply_event

PLUGIN = Path(__file__).resolve().parent.parent / "ga_harness" / "plugins" / "acp-agents"


@pytest.fixture(scope="module")
def acp():
    spec = importlib.util.spec_from_file_location("gah_acp_agents_effort_test", PLUGIN / "main.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


OPTIONS = {"configOptions": [
    {"id": "model", "category": "model", "currentValue": "gemini-4-neon",
     "options": [{"value": "gemini-4-neon", "name": "Gemini 4 Neon"}]},
    {"id": "thought", "category": "thought_level", "currentValue": "medium", "name": "Thinking",
     "options": [{"value": "medium", "name": "Medium"}, {"value": "high", "name": "High"}]}]}


class FakeAcp:
    instances = []

    def __init__(self, spec, cwd, **kw):
        self.session, self.requests = None, []
        FakeAcp.instances.append(self)

    def initialize(self):
        pass

    def open(self, cwd, session, servers):
        self.session = session or "acp-1"
        return OPTIONS, bool(session)

    def request(self, method, params, timeout=None):
        self.requests.append((method, params))
        return {"stopReason": "end_turn"} if method == "session/prompt" else {}

    def close(self):
        pass


class FakeTurn:
    def __init__(self, ctx, label):
        pass

    def start(self):
        pass

    def update(self, *a):
        pass

    def finish(self, stop_reason, usage, error):
        return "done"


class FakeBridge:
    def __init__(self, binding):
        self.binding, self.asks = binding, []
        self.cancelled = threading.Event()

    def call(self, rpc, body, timeout=None):
        self.asks.append(body)
        if "mention" in body:
            return {"agent": body["mention"], "enabled": True, "mention": True,
                    "acp_session": None, "model": "", "effort": ""}
        return dict(self.binding)


class FakeCtx:
    def __init__(self, bridge, tmp_path):
        self.services = {"run.host": bridge, "run.context": {"workspace": str(tmp_path)}}
        self.events = []

    def get(self, key):
        return self.services.get(key)

    def emit(self, name, data):
        self.events.append((name, data))


@pytest.fixture
def run(acp, monkeypatch, tmp_path):
    monkeypatch.setattr(acp, "Acp", FakeAcp)
    monkeypatch.setattr(acp, "Turn", FakeTurn)
    monkeypatch.setattr(acp, "ga_root", lambda: None)
    monkeypatch.setattr(acp, "agents", lambda config: {"agy": {"name": "Antigravity"}})

    def go(binding, query="hello"):
        ctx = FakeCtx(FakeBridge(binding), tmp_path)
        # The worker's host metadata comes first, with the native picker's effort.
        message = {"role": "assistant", "status": "running"}
        apply_event([message], "assistant.metadata", {"model": "claude-x", "reasoning_effort": "xhigh"})
        reply = acp.direct_request(ctx, {"ga_memory": False}, {"source": "user", "query": query},
                                   lambda request: "host")
        metadata = [data for name, data in ctx.events if name == "assistant.metadata"]
        for data in metadata:
            apply_event([message], "assistant.metadata", data)
        return reply, metadata, message
    return go


def test_bound_effort_replaces_host_effort(run):
    reply, metadata, message = run({"agent": "agy", "enabled": True, "acp_session": None,
                                    "model": "gemini-4-neon", "effort": "high"})
    assert reply == "done"
    assert all("reasoning_effort" in data for data in metadata)
    assert message["model"] == "acp:agy:gemini-4-neon"
    assert message["reasoning_effort"] == "High"  # the ACP option's display name


def test_unknown_effort_value_is_shown_as_is(run):
    _, _, message = run({"agent": "agy", "enabled": True, "acp_session": None,
                         "model": "", "effort": "turbo"})
    assert message["reasoning_effort"] == "turbo"


def test_agent_default_effort_replaces_host_effort(run):
    _, metadata, message = run({"agent": "agy", "enabled": True, "acp_session": None,
                                "model": "", "effort": ""})
    assert metadata and metadata[0].get("reasoning_effort", "missing") is None
    assert message["model"] == "acp:agy"
    assert message["reasoning_effort"] == "Medium"  # the level the agent reports


def test_mention_replaces_host_effort(run):
    _, _, message = run({"agent": "", "enabled": False}, query="@agy:gemini-4-neon do it")
    assert message["model"] == "acp:agy:gemini-4-neon"
    assert message["reasoning_effort"] == "Medium"


def test_metadata_none_clears_and_missing_key_keeps():
    messages = [{"role": "assistant", "status": "running"}]
    apply_event(messages, "assistant.metadata", {"model": "claude-x", "reasoning_effort": "xhigh"})
    apply_event(messages, "assistant.metadata", {"model": "acp:agy"})
    assert messages[-1]["reasoning_effort"] == "xhigh"  # absent key: left untouched
    apply_event(messages, "assistant.metadata", {"reasoning_effort": None})
    assert messages[-1]["reasoning_effort"] is None
    assert messages[-1]["model"] == "acp:agy"
