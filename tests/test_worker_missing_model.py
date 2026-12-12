"""Regression tests for Issue #27: deferred missing-model check and safe worker errors."""
from __future__ import annotations

import copy
import importlib.util
import os
import queue
import sys
import threading
import types
from pathlib import Path
from types import SimpleNamespace

import pytest

from ga_harness import model_keys
from ga_harness.kernel.plugin import Plugin
from ga_harness.runs import Runs
from ga_harness.sessions import Sessions
from ga_harness.worker import _missing_model_message, run_worker
from ga_harness.workspaces import Workspaces

ROOT = Path(__file__).resolve().parent.parent
GA_CORE_MAIN = ROOT / "ga_harness" / "plugins" / "ga-core" / "main.py"
ACP_MAIN = ROOT / "ga_harness" / "plugins" / "acp-agents" / "main.py"
CONDUCTOR_MAIN = ROOT / "ga_harness" / "plugins" / "conductor" / "main.py"


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def ga_core_mod():
    return _load_module("gah_test_ga_core_issue27", GA_CORE_MAIN)


@pytest.fixture(scope="module")
def acp_mod():
    return _load_module("gah_test_acp_issue27", ACP_MAIN)


@pytest.fixture(scope="module")
def conductor_mod():
    return _load_module("gah_test_conductor_issue27", CONDUCTOR_MAIN)


class QueueConn:
    """In-memory duplex pipe compatible with Runs._monitor and worker.run_worker."""

    def __init__(self, rx: queue.Queue, tx: queue.Queue):
        self._rx = rx
        self._tx = tx
        self._closed = False

    def send(self, obj):
        if self._closed:
            raise OSError("pipe closed")
        self._tx.put(copy.deepcopy(obj))

    def recv(self):
        item = self._rx.get()
        if item is None:
            raise EOFError("pipe closed")
        return item

    def poll(self, timeout=0.0):
        if not self._rx.empty():
            return True
        if not timeout:
            return False
        # Wait briefly by peeking via blocking get + re-put? Instead use a condition
        # on queue.Queue to avoid reordering.
        with self._rx.not_empty:
            if not self._rx._qsize():
                self._rx.not_empty.wait(timeout)
            return bool(self._rx._qsize())

    def close(self):
        if not self._closed:
            self._closed = True
            self._tx.put(None)


class ThreadProcess:
    def __init__(self, target, args=(), name=None, daemon=True):
        self._thread = threading.Thread(target=target, args=args, name=name, daemon=daemon)
        self.pid = 0

    def start(self):
        self._thread.start()
        self.pid = self._thread.ident or 1

    def is_alive(self):
        return self._thread.is_alive()

    def join(self, timeout=None):
        self._thread.join(timeout=timeout)

    def terminate(self):
        pass


class _ChildTransferHandle:
    """Mimics multiprocessing's parent-side child handle whose close() releases only the parent copy."""

    def __init__(self, conn: QueueConn):
        self.conn = conn

    def close(self):
        pass


class ThreadProcessContext:
    def Pipe(self, duplex=True):
        q1, q2 = queue.Queue(), queue.Queue()
        return QueueConn(q1, q2), _ChildTransferHandle(QueueConn(q2, q1))

    def Process(self, target, args=(), name=None, daemon=True):
        if args and isinstance(args[0], _ChildTransferHandle):
            args = (args[0].conn, *args[1:])
        return ThreadProcess(target=target, args=args, name=name, daemon=daemon)


def make_client(key: str, name: str, model: str | None = None, effort: str | None = "medium"):
    backend = SimpleNamespace(name=name, model=model or name, history=[], reasoning_effort=effort)
    client = SimpleNamespace(backend=backend, last_tools="")
    setattr(client, model_keys.ATTR, key)
    return client


class ManifestAdapter:
    """Minimal manifest wrapper accepted by worker.run_worker's recipe loop."""

    def __init__(self, plugin: Plugin):
        self.name = plugin.name
        self._plugin = plugin

    def to_plugin(self) -> Plugin:
        return self._plugin


class FakeAcpClient:
    serial = 0
    calls = []

    def __init__(self, spec, cwd, on_update=None, **kw):
        self.spec = spec
        self.on_update = on_update
        self.session = None
        self.resumed = False

    def initialize(self):
        pass

    def open(self, cwd, session_id=None, mcp_servers=None):
        if session_id:
            self.session = session_id
            self.resumed = True
            return {}, True
        FakeAcpClient.serial += 1
        self.session = f"{self.spec['id']}-sess-{FakeAcpClient.serial}"
        self.resumed = False
        return {}, False

    def request(self, method, params, timeout=None):
        if method == "session/prompt":
            text = params["prompt"][0]["text"]
            FakeAcpClient.calls.append({
                "agent": self.spec["id"],
                "session": self.session,
                "resumed": self.resumed,
                "text": text,
            })
            if callable(self.on_update):
                self.on_update({
                    "sessionUpdate": "agent_message_chunk",
                    "content": {"type": "text", "text": f"acp-reply:{text}"},
                })
            return {"stopReason": "end_turn"}
        return {}

    def close(self):
        pass


@pytest.fixture
def harness(tmp_path, monkeypatch, ga_core_mod, acp_mod):
    saved_cwd = os.getcwd()
    FakeAcpClient.serial = 0
    FakeAcpClient.calls = []
    monkeypatch.setattr(acp_mod, "Acp", FakeAcpClient)
    monkeypatch.setattr(acp_mod, "ga_root", lambda: None)
    test_agents = {
        "agy": {"id": "agy", "name": "Antigravity", "command": ["agy", "acp"]},
        "claude": {"id": "claude", "name": "Claude Code", "command": ["claude"]},
    }
    monkeypatch.setattr(acp_mod, "agents", lambda config: test_agents)

    native_calls = []
    worker_clients_factory = [lambda: [make_client("oai_config_default", "Default Model", "default-model", "xhigh")]]
    reload_clients_factory = [None]
    native_error = [None]

    fake_mod_name = f"_gah_fake_agentmain_{id(tmp_path)}"

    class FakeGenericAgent:
        def __init__(self):
            self.llmclients = list(worker_clients_factory[0]())
            self.llmclient = self.llmclients[0] if self.llmclients else None
            self.llm_no = 0
            self.history = []
            self.handler = None
            self.all_outputs = []
            self.is_running = False
            self.inc_out = True
            self.task_queue = queue.Queue()

        def load_llm_sessions(self):
            if reload_clients_factory[0] is not None:
                self.llmclients = list(reload_clients_factory[0]())
                self.llmclient = self.llmclients[0] if self.llmclients else None
                self.llm_no = 0

        def put_task(self, query, source="user", images=None):
            if native_error[0] is not None:
                raise native_error[0]
            dq = queue.Queue()
            self.task_queue.put((query, source, dq))
            return dq

        def run(self):
            while True:
                item = self.task_queue.get()
                try:
                    if isinstance(item, str):
                        return
                    query, source, dq = item
                    client = self.llmclient
                    native_calls.append({
                        "query": query,
                        "source": source,
                        "model": getattr(getattr(client, "backend", None), "name", None),
                        "model_key": model_keys.key_of(client),
                        "effort": getattr(getattr(client, "backend", None), "reasoning_effort", None),
                    })
                    self.history.append(f"native:{query}")
                    dq.put({"done": f"native-reply:{query}"})
                finally:
                    self.task_queue.task_done()

        def abort(self):
            pass

    fake_mod = types.ModuleType(fake_mod_name)
    fake_mod.GenericAgent = FakeGenericAgent
    monkeypatch.setitem(sys.modules, fake_mod_name, fake_mod)

    host_agent = SimpleNamespace(
        llmclients=[make_client("oai_config_default", "Default Model", "default-model", "xhigh")],
        history=[],
        handler=None,
        all_outputs=[],
        is_running=False,
        task_queue=queue.Queue(),
    )
    host_agent.llmclient = host_agent.llmclients[0]

    sessions = Sessions(host_agent, tmp_path / "sessions.sqlite3")
    sessions.parallel = True
    workspace = tmp_path / "ws"
    workspace.mkdir()
    workspaces = Workspaces(sessions, workspace)

    ga_core_plugin = Plugin("ga-core", ga_core_mod.apply, provides=["ga.agent", "agent"])
    acp_plugin = Plugin("acp-agents", acp_mod.apply, inject=["run.host", "run.context"])

    def recipe(*_mode):
        return [
            (ManifestAdapter(ga_core_plugin), {"module": fake_mod_name}),
            (ManifestAdapter(acp_plugin), {"ga_memory": False, "ga_tools": False}),
        ]

    runs = Runs(
        sessions,
        workspaces,
        recipe,
        process_context=ThreadProcessContext(),
        worker=run_worker,
        event_retention=0,
    )
    acp_rpc, _route, acp_bind, acp_read = acp_mod.direct_store(runs, sessions, {"ga_memory": False, "ga_tools": False})
    dispose_rpc = runs.register_rpc(acp_mod.DIRECT_RPC, acp_rpc)

    ctx = SimpleNamespace(
        sessions=sessions,
        workspaces=workspaces,
        workspace=workspace,
        runs=runs,
        bind_acp=acp_bind,
        read_acp=acp_read,
        native_calls=native_calls,
        acp_calls=FakeAcpClient.calls,
        set_worker_clients=lambda fn: worker_clients_factory.__setitem__(0, fn),
        set_reload_clients=lambda fn: reload_clients_factory.__setitem__(0, fn),
        set_native_error=lambda err: native_error.__setitem__(0, err),
    )

    try:
        yield ctx
    finally:
        dispose_rpc()
        runs.close()
        sessions.close()
        os.chdir(saved_cwd)


def _run_and_wait(harness, sid, task, source="user"):
    record = harness.runs.start(task, session_id=sid, source=source)
    return harness.runs.wait(record["id"], timeout=10)


def test_missing_native_model_allows_bound_acp_and_preserves_state(harness):
    """Issue #27: stale native model in session state must not block ACP-bound runs or overwrite state."""
    sid = harness.sessions.current()["id"]
    stale_state = {
        "model": "retired-gpt",
        "model_key": "oai_config_retired",
        "history": ["older-native-turn"],
        "raw": [{"role": "user", "content": "older-raw"}],
        "working": {"key_info": "kept-memory"},
        "effort": "high",
        "preset": "standard",
    }
    harness.sessions.save_for(sid, [], stale_state)
    harness.bind_acp(sid, agent="agy", model="gemini-4-neon", effort="high")

    done = _run_and_wait(harness, sid, "hello acp")

    assert done["status"] == "done"
    assert done["error"] is None
    assert harness.native_calls == []
    assert len(harness.acp_calls) == 1
    assert harness.acp_calls[0]["agent"] == "agy"
    assert harness.acp_calls[0]["text"] == "hello acp"

    saved = harness.sessions.get(sid)
    msg = saved["messages"][-1]
    assert msg["status"] == "done"
    assert msg["model"] == "acp:agy:gemini-4-neon"
    assert msg["reasoning_effort"] == "high"
    # Stale native model identity must NOT be silently overwritten by default-model.
    assert saved["state"]["model"] == "retired-gpt"
    assert saved["state"]["model_key"] == "oai_config_retired"
    assert saved["state"]["history"] == ["older-native-turn"]
    assert saved["state"]["working"] == {"key_info": "kept-memory"}
    assert saved["state"]["effort"] == "high"
    assert saved["state"]["preset"] == "standard"


def test_missing_native_model_allows_at_mention_and_preserves_state(harness):
    """Issue #27: one-off @agent mention works even when session's saved native model is gone."""
    sid = harness.sessions.current()["id"]
    harness.sessions.save_for(sid, [], {"model": "retired-gpt", "model_key": "oai_config_retired"})

    done = _run_and_wait(harness, sid, "@claude:sonnet-4 inspect this")

    assert done["status"] == "done"
    assert harness.native_calls == []
    assert len(harness.acp_calls) == 1
    assert harness.acp_calls[0]["agent"] == "claude"
    assert harness.acp_calls[0]["text"] == "inspect this"

    saved = harness.sessions.get(sid)
    assert saved["messages"][-1]["model"] == "acp:claude:sonnet-4"
    assert saved["state"]["model"] == "retired-gpt"
    assert saved["state"]["model_key"] == "oai_config_retired"


def test_missing_native_model_fails_clearly_on_native_and_preserves_state_across_retries(harness):
    """Switching back to native GA (or never binding ACP) fails cleanly without silent fallback."""
    sid = harness.sessions.current()["id"]
    harness.sessions.save_for(sid, [], {"model": "retired-gpt", "model_key": "oai_config_retired"})

    # First run via ACP succeeds and records an ACP turn in transcript.
    harness.bind_acp(sid, agent="agy", model="gemini-4-neon")
    first = _run_and_wait(harness, sid, "remember code=alpha")
    assert first["status"] == "done"

    # Switch back to native GAH without selecting a valid native model.
    harness.bind_acp(sid, agent="")
    failed_1 = _run_and_wait(harness, sid, "continue natively")
    assert failed_1["status"] == "error"
    assert "Worker failed" not in (failed_1["error"] or "")
    assert "retired-gpt" in (failed_1["error"] or "")
    assert "no longer configured" in (failed_1["error"] or "").lower()
    assert harness.native_calls == []

    saved_1 = harness.sessions.get(sid)
    err_msg = saved_1["messages"][-1]
    assert err_msg["status"] == "error"
    assert err_msg["error"] == failed_1["error"]
    # Initial assistant.metadata must NOT falsely stamp the unrelated default model/effort.
    assert err_msg.get("model") == ""
    assert err_msg.get("reasoning_effort") is None
    # State must remain untouched so a second attempt never silently falls back to default-model.
    assert saved_1["state"]["model"] == "retired-gpt"
    assert saved_1["state"]["model_key"] == "oai_config_retired"

    # Retrying without changing model MUST still fail identically.
    failed_2 = _run_and_wait(harness, sid, "retry natively")
    assert failed_2["status"] == "error"
    assert failed_2["error"] == failed_1["error"]
    assert harness.native_calls == []

    # After user picks a valid native model, native run succeeds AND still gets the ACP handoff.
    harness.sessions.remember_for(sid, model="Default Model", model_key="oai_config_default")
    ok = _run_and_wait(harness, sid, "now proceed")
    assert ok["status"] == "done"
    assert len(harness.native_calls) == 1
    assert harness.native_calls[0]["model_key"] == "oai_config_default"
    assert "remember code=alpha" in harness.native_calls[0]["query"]


def test_zero_native_models_allows_acp_and_surfaces_no_model_on_native(harness, ga_core_mod):
    """When zero native models exist, ACP still works and native GA surfaces NO_MODEL clearly."""
    harness.set_worker_clients(lambda: [])
    sid = harness.sessions.current()["id"]
    harness.sessions.save_for(sid, [], {
        "model": "retired-gpt",
        "model_key": "oai_config_retired",
        "raw": [{"role": "user", "content": "preserve-me"}],
    })

    # ACP bound succeeds and preserves state including raw history.
    harness.bind_acp(sid, agent="agy", model="gemini-4-neon")
    acp_done = _run_and_wait(harness, sid, "work via acp")
    assert acp_done["status"] == "done"
    saved_after_acp = harness.sessions.get(sid)["state"]
    assert saved_after_acp["model"] == "retired-gpt"
    assert saved_after_acp["model_key"] == "oai_config_retired"
    assert saved_after_acp["raw"] == [{"role": "user", "content": "preserve-me"}]

    # Unbound native run surfaces NO_MODEL (not Worker failed (RuntimeError)).
    harness.bind_acp(sid, agent="")
    native_fail = _run_and_wait(harness, sid, "work natively")
    assert native_fail["status"] == "error"
    assert native_fail["error"] == ga_core_mod.NO_MODEL
    assert harness.native_calls == []
    saved_after_fail = harness.sessions.get(sid)["state"]
    assert saved_after_fail["model"] == "retired-gpt"
    assert saved_after_fail["model_key"] == "oai_config_retired"


def test_empty_clients_reload_rechecks_missing_model_consistently(harness):
    """If llmclients starts empty and load_llm_sessions() populates models, re-check saved model."""
    harness.set_worker_clients(lambda: [])
    sid = harness.sessions.current()["id"]
    harness.sessions.save_for(sid, [], {
        "model": "Target Model",
        "model_key": "oai_config_target",
        "effort": "low",
    })

    # Reload loads only a different model -> must still refuse rather than silently falling back.
    harness.set_reload_clients(lambda: [make_client("oai_config_other", "Other Model", "other-model", "high")])
    fail = _run_and_wait(harness, sid, "first try")
    assert fail["status"] == "error"
    assert "Target Model" in (fail["error"] or "")
    assert "no longer configured" in (fail["error"] or "").lower()
    assert harness.native_calls == []

    # Reload now loads the matching model -> binds it, updates metadata, and runs natively.
    harness.set_reload_clients(lambda: [
        make_client("oai_config_other", "Other Model", "other-model", "high"),
        make_client("oai_config_target", "Target Model", "target-model", "high"),
    ])
    ok = _run_and_wait(harness, sid, "second try")
    assert ok["status"] == "done"
    assert len(harness.native_calls) == 1
    assert harness.native_calls[0]["model_key"] == "oai_config_target"
    assert harness.native_calls[0]["effort"] == "low"
    msg = harness.sessions.get(sid)["messages"][-1]
    assert msg["model"] == "target-model"
    assert msg["reasoning_effort"] == "low"


def test_unclassified_exception_never_leaks_sensitive_text(harness):
    """Arbitrary internal exceptions must stay folded to Worker failed (<Class>) with no secret leak."""
    sid = harness.sessions.current()["id"]
    harness.sessions.save_for(sid, [], {"model": "Default Model", "model_key": "oai_config_default"})
    harness.set_native_error(RuntimeError("upstream auth failed: sk-secret-99999 /etc/private.key"))

    failed = _run_and_wait(harness, sid, "trigger error")

    assert failed["status"] == "error"
    assert failed["error"] == "Worker failed (RuntimeError)"
    assert "sk-secret-99999" not in (failed["error"] or "")
    assert "/etc/private.key" not in (failed["error"] or "")
    msg = harness.sessions.get(sid)["messages"][-1]
    assert msg["error"] == "Worker failed (RuntimeError)"


def test_missing_workspace_surfaces_safe_error_without_path_leak(tmp_path):
    """Missing workspace in worker reports a clear message without leaking the server filesystem path."""
    missing_dir = tmp_path / "secret-client-folder-42"
    sent = []

    class RecordingConn:
        def send(self, packet):
            sent.append(packet)

        def recv(self):
            raise EOFError

        def close(self):
            pass

    payload = {
        "session_id": "s-missing-ws",
        "run_id": "r-missing-ws",
        "state": {"model": "retired-gpt", "model_key": "oai_config_retired"},
        "scope": {"workspace": str(missing_dir), "project_id": ""},
        "task": "hello",
        "source": "user",
        "images": [],
        "timeout": None,
    }
    run_worker(RecordingConn(), [], payload)

    assert len(sent) == 1
    assert sent[0]["kind"] == "error"
    assert sent[0]["error"] == "Workspace is no longer available."
    assert sent[0]["state"] is None
    assert "secret-client-folder-42" not in sent[0]["error"]


def test_valid_native_model_and_acp_routing_metadata_no_regression(harness):
    """Valid saved native model keeps normal native execution, ACP override, and assistant.metadata."""
    sid = harness.sessions.current()["id"]
    harness.sessions.save_for(sid, [], {
        "model": "Default Model",
        "model_key": "oai_config_default",
        "effort": "medium",
    })

    native_ok = _run_and_wait(harness, sid, "native hello")
    assert native_ok["status"] == "done"
    assert len(harness.native_calls) == 1
    assert harness.native_calls[0]["model_key"] == "oai_config_default"
    assert harness.native_calls[0]["effort"] == "medium"
    native_msg = harness.sessions.get(sid)["messages"][-1]
    assert native_msg["model"] == "default-model"
    assert native_msg["reasoning_effort"] == "medium"

    harness.bind_acp(sid, agent="agy", model="gemini-4-neon", effort="")
    acp_ok = _run_and_wait(harness, sid, "acp hello")
    assert acp_ok["status"] == "done"
    acp_msg = harness.sessions.get(sid)["messages"][-1]
    assert acp_msg["model"] == "acp:agy:gemini-4-neon"
    assert acp_msg["reasoning_effort"] is None
    saved_state = harness.sessions.get(sid)["state"]
    assert saved_state["model"] == "Default Model"
    assert saved_state["model_key"] == "oai_config_default"


def test_missing_model_message_sanitizes_unsafe_labels():
    assert "retired-gpt" in _missing_model_message("retired-gpt", "oai_old")
    # URLs and key=value strings must not be reflected into user error copy.
    url_msg = _missing_model_message("https://user:secret@example.invalid/v1", None)
    assert "secret" not in url_msg and "example.invalid" not in url_msg
    kv_msg = _missing_model_message("apikey=sk-1234", None)
    assert "sk-1234" not in kv_msg
    # Overlong labels are capped.
    long_msg = _missing_model_message("m" * 200, None)
    assert "m" * 65 not in long_msg and "..." in long_msg


def test_conductor_failure_classifies_config_errors_as_non_retryable(conductor_mod, ga_core_mod):
    for err in (
        _missing_model_message("retired-gpt", "oai_old"),
        _missing_model_message("model-429-timeout-503", "oai_old"),
        ga_core_mod.NO_MODEL,
        "Workspace is no longer available.",
    ):
        assert conductor_mod._failure({"status": "error", "error": err}) == {
            "failure_kind": "execution_error",
            "retryable": False,
        }
