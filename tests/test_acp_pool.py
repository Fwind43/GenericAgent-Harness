"""acp-agents: the agent process outlives a run and serves the session's next message (#42)."""
from __future__ import annotations

import importlib.util
import json
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from ga_harness.sessions import Sessions

PLUGIN = Path(__file__).resolve().parent.parent / "ga_harness" / "plugins" / "acp-agents"

# A real ACP agent process: logs every request with its pid, answers prompts with its pid.
AGENT = r'''
import json, os, sys
log = open(sys.argv[1], "a", encoding="utf-8")
def send(**msg):
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", **msg}) + "\n")
    sys.stdout.flush()
MODELS = [{"value": "small", "name": "Small"}, {"value": "big", "name": "Big"}]
CONFIG = {"configOptions": [{"id": "model", "name": "Model", "category": "model", "type": "select",
                             "currentValue": "small", "options": MODELS}]}
hung = None
for line in sys.stdin:
    msg = json.loads(line)
    method, params, mid = msg.get("method"), msg.get("params") or {}, msg.get("id")
    log.write(json.dumps({"pid": os.getpid(), "method": method, "params": params}) + "\n")
    log.flush()
    if method == "initialize":
        send(id=mid, result={"protocolVersion": 1, "agentCapabilities": {"loadSession": True}})
    elif method == "session/new":
        send(id=mid, result={"sessionId": "s-%d" % os.getpid(), **CONFIG})
    elif method == "session/load":
        send(id=mid, result=CONFIG)
    elif method == "session/cancel":
        if hung is not None:
            send(id=hung, result={"stopReason": "cancelled"})
            hung = None
    elif method == "session/prompt":
        text = json.dumps(params.get("prompt"))
        if "CRASH" in text:
            os._exit(3)
        if "HANG" in text:
            hung = mid
            continue
        send(method="session/update", params={"sessionId": params["sessionId"], "update": {
            "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "pid=%d" % os.getpid()}}})
        send(id=mid, result={"stopReason": "end_turn"})
    elif mid is not None:
        send(id=mid, result={})
'''


@pytest.fixture(scope="module")
def acp():
    spec = importlib.util.spec_from_file_location("gah_acp_agents_pool_test", PLUGIN / "main.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Bridge:
    def __init__(self, host, run_id):
        self.host, self.run_id = host, run_id
        self.cancelled = threading.Event()

    def call(self, service, body=None, timeout=None):
        # Same JSON round trip as the real worker channel.
        body = json.loads(json.dumps(body or {}))
        reply = self.host.rpcs[service](body, SimpleNamespace(session_id=self.host.sid, run_id=self.run_id))
        return json.loads(json.dumps(reply))


class WorkerCtx:
    def __init__(self, bridge, workspace):
        self.services = {"run.host": bridge, "run.context": {"workspace": str(workspace)}}
        self.events = []

    def get(self, key):
        return self.services.get(key)

    def has(self, key):
        return key in self.services

    def emit(self, name, data):
        self.events.append((name, data))


class Host:
    """The web side, mounted for real: direct store, pool and their RPCs."""

    def __init__(self, acp, tmp_path, idle_ttl):
        self.acp, self.tmp_path, self.runs_seen = acp, tmp_path, 0
        self.log = tmp_path / "agent.log"
        self.config = {"ga_memory": False, "ga_tools": False, "idle_ttl": idle_ttl, "timeout": 30}
        agent = SimpleNamespace(history=[], llmclients=[], llmclient=None, handler=None, is_running=False,
                                task_queue=SimpleNamespace(unfinished_tasks=0))
        self.sessions = Sessions(agent, tmp_path / "sessions.sqlite3")
        self.sid = self.sessions.current()["id"]
        self.rpcs = {}
        runs = MagicMock()
        runs.lock = self.sessions.lock
        runs.active_for.return_value = None
        runs.register_rpc.side_effect = lambda name, fn: self.rpcs.__setitem__(name, fn)
        ctx = MagicMock()
        ctx.get.side_effect = lambda name: {
            "runs": runs, "sessions": self.sessions, "web.host": MagicMock()}.get(name)
        acp.mount_web(ctx, self.config)
        service = next(c.args[1] for c in ctx.provide.call_args_list if c.args[0] == "acp.agents")
        self.bind = service["bind"]
        owners = [getattr(c.args[0], "__self__", None) for c in ctx.scope.add.call_args_list]
        self.pool = next((o for o in owners if type(o).__name__ == "AgentPool"), None)

    def start(self, query):
        self.runs_seen += 1
        bridge = Bridge(self, f"run-{self.runs_seen}")
        ctx = WorkerCtx(bridge, self.tmp_path)
        return bridge, ctx, lambda: self.acp.direct_request(
            ctx, self.config, {"source": "user", "query": query}, lambda r: "native")

    def ask(self, query):
        return self.start(query)[2]()

    def calls(self, method=None):
        if not self.log.exists():
            return []
        rows = [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]
        return [r for r in rows if method in (None, r["method"])]

    def pids(self, method="session/prompt"):
        return [r["pid"] for r in self.calls(method)]

    def process(self):
        (entry,) = self.pool.entries.values()
        return entry.proc


@pytest.fixture
def host(acp, tmp_path, monkeypatch):
    script = tmp_path / "agent.py"
    script.write_text(AGENT, encoding="utf-8")
    command = [sys.executable, str(script), str(tmp_path / "agent.log")]
    monkeypatch.setattr(acp, "agents", lambda config: {
        name: {"id": name, "name": name, "command": command} for name in ("one", "two")})
    monkeypatch.setattr(acp, "ga_root", lambda: None)
    made = []

    def make(idle_ttl=60):
        made.append(Host(acp, tmp_path, idle_ttl))
        made[-1].bind(made[-1].sid, agent="one")
        return made[-1]

    yield make
    for item in made:
        if item.pool:
            item.pool.close()
        item.sessions.close()


def until(check, seconds=15):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.05)
    return False


def test_next_message_reuses_the_process(host):
    h = host()
    first, second = h.ask("hello"), h.ask("again")
    pid, = set(h.pids())
    assert f"pid={pid}" in first and f"pid={pid}" in second
    assert len(h.pids()) == 2
    assert len(h.calls("initialize")) == len(h.calls("session/new")) == 1
    assert not h.calls("session/load")


def test_zero_keeps_one_process_per_message(host):
    h = host(idle_ttl=0)
    assert h.pool is None
    h.ask("hello")
    h.ask("again")
    assert len(set(h.pids())) == 2
    assert len(h.calls("session/load")) == 1


def test_idle_process_is_stopped_and_the_session_resumed(host):
    h = host(idle_ttl=1)
    h.ask("hello")
    proc = h.process()
    assert until(lambda: proc.poll() is not None)
    h.ask("again")
    assert len(set(h.pids())) == 2
    assert h.calls("session/load")[0]["params"]["sessionId"] == f"s-{h.pids()[0]}"


def test_model_change_applies_to_the_running_process(host):
    h = host()
    h.ask("hello")
    h.bind(h.sid, model="big")
    h.ask("again")
    h.ask("and again")
    assert len(set(h.pids())) == 1
    changed = [r for r in h.calls() if r["method"].startswith("session/set")]
    assert len(changed) == 1 and "big" in json.dumps(changed[0]["params"])
    h.bind(h.sid, model="")  # agent default: only a new process forgets the pick
    h.ask("default")
    assert len(set(h.pids())) == 2


def test_switching_agent_stops_the_old_one(host):
    h = host()
    h.ask("hello")
    proc = h.process()
    h.bind(h.sid, agent="two")
    assert until(lambda: proc.poll() is not None)


def test_process_that_died_while_idle_is_replaced(host):
    h = host()
    h.ask("hello")
    proc = h.process()
    proc.kill()
    proc.wait(10)
    assert "pid=" in h.ask("again")
    assert len(set(h.pids())) == 2
    assert len(h.calls("session/load")) == 1


def test_crash_during_a_prompt_is_not_retried(host):
    h = host()
    h.ask("hello")
    try:
        h.ask("CRASH")
    except Exception:
        pass
    assert len(h.pids()) == 2  # the prompt may have had effects: never send it twice
    assert "pid=" in h.ask("again")


def test_cancelled_run_does_not_leave_its_process(host):
    h = host()
    h.ask("hello")
    proc = h.process()
    bridge, _, go = h.start("HANG")

    def quiet():
        try:
            go()
        except Exception:
            pass

    thread = threading.Thread(target=quiet, daemon=True)
    thread.start()
    assert until(lambda: len(h.pids()) == 2)
    bridge.cancelled.set()
    thread.join(20)
    assert not thread.is_alive()
    assert until(lambda: proc.poll() is not None)


def test_shutdown_stops_idle_processes(host):
    h = host()
    h.ask("hello")
    proc = h.process()
    h.pool.close()
    assert until(lambda: proc.poll() is not None)


def test_step_clock_starts_before_the_agent_does(host):
    h = host()
    before = time.time()
    _, ctx, go = h.start("hello")
    go()
    names = [name for name, _ in ctx.events]
    assert names.index("llm.start") < names.index("assistant.delta" if "assistant.delta" in names else "turn.end")
    started = next(data for name, data in ctx.events if name == "llm.start")["started"]
    assert before - 1 <= started <= time.time()
