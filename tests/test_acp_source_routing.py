"""acp-agents: all run sources honor the session's ACP binding while @agent stays user-only (#25)."""
from __future__ import annotations

import importlib.util
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from ga_harness.sessions import Sessions

PLUGIN = Path(__file__).resolve().parent.parent / "ga_harness" / "plugins" / "acp-agents"

ALL_SOURCES = (
    "user",
    "conductor",
    "conductor-reflect",
    "autopilot",
    "channel:feishu",
    "channel:wecom",
    "scheduler",
    "swarm",
    "worldline",
    "global-manager",
    "custom-plugin",
)

NON_USER_SOURCES = tuple(s for s in ALL_SOURCES if s != "user")


@pytest.fixture(scope="module")
def acp():
    spec = importlib.util.spec_from_file_location("gah_acp_agents_source_routing_test", PLUGIN / "main.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class FakeRuns:
    def __init__(self, sessions):
        self.lock = sessions.lock

    def active_for(self, sid):
        return None


class DirectRpcBridge:
    def __init__(self, rpc_fn, sid, run_id):
        self.rpc_fn = rpc_fn
        self.sid = sid
        self.run_id = run_id
        self.cancelled = threading.Event()
        self.calls = []

    def call(self, service, body=None, timeout=None):
        self.calls.append((service, body))
        call = SimpleNamespace(session_id=self.sid, run_id=self.run_id)
        return self.rpc_fn(body or {}, call)


class FakeTurn:
    def __init__(self, ctx, label):
        self.label = label

    def start(self):
        pass

    def update(self, *args):
        pass

    def finish(self, stop_reason, usage, error):
        return f"acp-ok:{self.label}"


class FakeCtx:
    def __init__(self, bridge, workspace):
        self.services = {"run.host": bridge, "run.context": {"workspace": str(workspace)}}
        self.events = []

    def get(self, key):
        return self.services.get(key)

    def has(self, key):
        return key in self.services

    def emit(self, name, data):
        self.events.append((name, data))


class FakeAcp:
    serial = 0
    calls = []

    def __init__(self, spec, cwd, **kw):
        self.spec = spec
        self.session = None
        self.resumed = False

    def initialize(self):
        pass

    def open(self, cwd, session_id=None, mcp_servers=None):
        if session_id:
            self.session = session_id
            self.resumed = True
            return {}, True
        FakeAcp.serial += 1
        self.session = f"{self.spec['id']}-sess-{FakeAcp.serial}"
        self.resumed = False
        return {}, False

    def request(self, method, params, timeout=None):
        if method == "session/prompt":
            FakeAcp.calls.append({
                "agent": self.spec["id"],
                "session": self.session,
                "resumed": self.resumed,
                "text": params["prompt"][0]["text"],
            })
            return {"stopReason": "end_turn"}
        return {}

    def close(self):
        pass


def _make_agent():
    return SimpleNamespace(
        history=[],
        llmclients=[],
        llmclient=None,
        handler=None,
        task_queue=SimpleNamespace(unfinished_tasks=0),
        is_running=False,
    )


@pytest.fixture
def env(acp, tmp_path, monkeypatch):
    FakeAcp.serial = 0
    FakeAcp.calls = []
    monkeypatch.setattr(acp, "Acp", FakeAcp)
    monkeypatch.setattr(acp, "Turn", FakeTurn)
    monkeypatch.setattr(acp, "ga_root", lambda: None)
    test_agents = {
        "agy": {"id": "agy", "name": "Antigravity", "command": ["agy", "acp"]},
        "claude": {"id": "claude", "name": "Claude Code", "command": ["claude"]},
        "codex": {"id": "codex", "name": "Codex", "command": ["codex"]},
    }
    monkeypatch.setattr(acp, "agents", lambda config: test_agents)

    sessions = Sessions(_make_agent(), tmp_path / "sessions.sqlite3")
    sid = sessions.current()["id"]
    runs = FakeRuns(sessions)
    config = {"ga_memory": False, "ga_tools": False}
    rpc, _route, bind, read = acp.direct_store(runs, sessions, config)

    class Harness:
        def __init__(self):
            self.sid = sid
            self.sessions = sessions
            self.bind = bind
            self.read = read
            self.nxt_requests = []
            self.seq = 0

        def dispatch(self, request):
            self.seq += 1
            rid = f"run-{self.seq}"
            bridge = DirectRpcBridge(rpc, sid, rid)
            ctx = FakeCtx(bridge, tmp_path)

            def nxt(req):
                self.nxt_requests.append(dict(req))
                return "native-ga-reply"

            reply = acp.direct_request(ctx, config, request, nxt)
            meta = [data for name, data in ctx.events if name == "assistant.metadata"]
            return reply, meta, bridge.calls

    yield Harness()
    sessions.close()


@pytest.mark.parametrize("source", ALL_SOURCES)
def test_bound_session_routes_all_sources_to_acp(env, source):
    """Any run source waking an ACP-bound session must route to the bound ACP agent, not nxt."""
    env.bind(env.sid, agent="agy", model="gemini-4-neon", effort="high")

    reply, meta, _calls = env.dispatch({"source": source, "query": f"wake from {source}"})

    assert reply == "acp-ok:Antigravity · gemini-4-neon"
    assert env.nxt_requests == []
    assert len(FakeAcp.calls) == 1
    assert FakeAcp.calls[0]["agent"] == "agy"
    assert FakeAcp.calls[0]["text"] == f"wake from {source}"
    assert meta and meta[0]["model"] == "acp:agy:gemini-4-neon"
    assert meta[0]["reasoning_effort"] == "high"


def test_bound_session_resumes_same_acp_session_across_sources(env):
    """User turn -> conductor-reflect wake -> scheduler wake all share the bound ACP session."""
    env.bind(env.sid, agent="agy", model="gemini-4-neon")

    env.dispatch({"source": "user", "query": "watch issue #25"})
    first_acp_session = env.read(env.sid)["acp_session"]
    assert first_acp_session == "agy-sess-1"

    env.dispatch({"source": "conductor-reflect", "query": "[Conductor event] issue #25 updated"})
    env.dispatch({"source": "scheduler", "query": "[Scheduled] daily check"})
    env.dispatch({"source": "channel:feishu", "query": "status?"})

    assert env.nxt_requests == []
    assert [c["session"] for c in FakeAcp.calls] == [first_acp_session] * 4
    assert [c["resumed"] for c in FakeAcp.calls] == [False, True, True, True]


@pytest.mark.parametrize("source", ALL_SOURCES)
def test_unbound_session_passes_through_to_nxt_for_all_sources(env, source):
    """Unbound sessions still fall through to nxt(request) for every run source."""
    req = {"source": source, "query": f"plain message from {source}"}

    reply, meta, _calls = env.dispatch(req)

    assert reply == "native-ga-reply"
    assert meta == []
    assert FakeAcp.calls == []
    assert env.nxt_requests == [req]


def test_unbound_session_gets_acp_handoff_on_reflect_wakeup(env):
    """Switching ACP -> GA and waking via conductor-reflect still hands off missed ACP turns once."""
    env.bind(env.sid, agent="claude")
    env.dispatch({"source": "user", "query": "remember secret=orion"})
    env.sessions.save_for(
        env.sid,
        [
            {"role": "user", "text": "remember secret=orion", "run_id": "run-1"},
            {"role": "assistant", "text": "", "model": "acp:claude", "status": "done", "run_id": "run-1",
             "turns": [{"turn": 1, "reply": "noted secret=orion", "thinking": "", "summary": "", "status": "done", "tools": []}]},
        ],
        env.sessions.state_of(env.sid),
    )

    env.bind(env.sid, agent="")
    reply, _meta, _calls = env.dispatch({"source": "conductor-reflect", "query": "[Conductor event] ping"})

    assert reply == "native-ga-reply"
    assert len(env.nxt_requests) == 1
    assert "remember secret=orion" in env.nxt_requests[0]["query"]
    assert env.nxt_requests[0]["query"].endswith("[Conductor event] ping")

    # Watermark was acknowledged; subsequent reflection wake-up must not repeat handoff.
    env.dispatch({"source": "conductor-reflect", "query": "[Conductor event] ping-2"})
    assert env.nxt_requests[1]["query"] == "[Conductor event] ping-2"


@pytest.mark.parametrize("source", (*NON_USER_SOURCES, None, ""))
def test_mention_does_not_trigger_for_non_user_sources_on_unbound_session(env, source):
    """Wake-ups/channels containing leading @agent text must not switch an unbound session to ACP."""
    query = "@claude:sonnet-4 investigate alert"
    reply, meta, calls = env.dispatch({"source": source, "query": query})

    assert reply == "native-ga-reply"
    assert meta == []
    assert FakeAcp.calls == []
    assert env.nxt_requests == [{"source": source, "query": query}]
    assert all("mention" not in (body or {}) for _, body in calls)


@pytest.mark.parametrize("source", NON_USER_SOURCES)
def test_mention_does_not_override_bound_agent_for_non_user_sources(env, source):
    """Wake-ups/channels with leading @other-agent must stay on the bound ACP agent with verbatim text."""
    env.bind(env.sid, agent="agy", model="gemini-4-neon")
    query = "@claude please review issue #25"

    reply, meta, calls = env.dispatch({"source": source, "query": query})

    assert reply == "acp-ok:Antigravity · gemini-4-neon"
    assert env.nxt_requests == []
    assert len(FakeAcp.calls) == 1
    assert FakeAcp.calls[0]["agent"] == "agy"
    assert FakeAcp.calls[0]["text"] == query
    assert meta and meta[0]["model"] == "acp:agy:gemini-4-neon"
    assert all("mention" not in (body or {}) for _, body in calls)


@pytest.mark.parametrize("request_dict", [
    {"source": "user", "query": "@claude:sonnet-4 review this"},
    {"query": "@claude:sonnet-4 review this"},  # omitted source defaults to "user"
])
def test_mention_still_works_for_user_source(env, request_dict):
    """Interactive user messages (or omitted source) keep supporting @agent[:model] one-off routing."""
    env.bind(env.sid, agent="agy", model="gemini-4-neon")

    reply, meta, _calls = env.dispatch(request_dict)

    assert reply == "acp-ok:Claude Code · sonnet-4"
    assert env.nxt_requests == []
    assert len(FakeAcp.calls) == 1
    assert FakeAcp.calls[0]["agent"] == "claude"
    assert FakeAcp.calls[0]["text"] == "review this"
    assert meta and meta[0]["model"] == "acp:claude:sonnet-4"
