"""Focused source regressions for isolated execution (no GA credentials needed)."""
import importlib.util
import pathlib
from types import SimpleNamespace

import pytest

import ga_harness
from ga_harness.kernel.context import Context
from ga_harness.runs import Runs
from ga_harness.sessions import Sessions
from ga_harness.workspaces import Workspaces


def make_agent():
    backend = SimpleNamespace(history=[], name="fixture-model")
    client = SimpleNamespace(backend=backend, last_tools="")
    return SimpleNamespace(llmclients=[client], llmclient=client, history=[],
                           handler=None, all_outputs=[], is_running=False)


@pytest.fixture
def stores(tmp_path):
    sessions = Sessions(make_agent(), tmp_path / "sessions.sqlite")
    scope = Workspaces(sessions, tmp_path)
    sessions.parallel = True
    return sessions, scope


def test_explicit_write_does_not_follow_selection(stores):
    sessions, scope = stores
    first = sessions.current()
    second = sessions.create(select=True)
    messages = [{"role": "assistant", "text": "first result"}]
    state = {"history": ["first context"]}
    sessions.save_for(first["id"], messages, state)
    assert sessions.current()["id"] == second["id"]
    assert sessions.current()["messages"] == []
    assert sessions.get(first["id"])["messages"] == messages
    assert sessions.get(first["id"])["state"] == state
    assert scope.context(first["id"])["workspace"] == first["workspace"]


def test_child_inherits_scope_not_history(stores):
    sessions, _ = stores
    parent = sessions.current()
    sessions.save_for(parent["id"], [{"role": "user", "text": "parent"}], {})
    child = sessions.create(parent_id=parent["id"])
    assert child["parent_id"] == parent["id"]
    assert child["workspace"] == parent["workspace"]
    assert child["project_id"] == parent["project_id"]
    assert child["messages"] == [] and child["state"] == {}
    assert sessions.current()["id"] == parent["id"]
    # Isolated conductor tasks may choose their own workspace, but not a project.
    isolated = sessions.create(parent_id=parent["id"], workspace="different")
    assert isolated["workspace"] == "different"
    assert isolated["project_id"] == parent["project_id"]
    assert isolated["messages"] == [] and isolated["state"] == {}
    assert sessions.current()["id"] == parent["id"]
    with pytest.raises(ValueError, match="inherit"):
        sessions.create(parent_id=parent["id"], project_id="different")


class ClosedConnection:
    def close(self):
        pass


class FailedProcess:
    def start(self):
        raise RuntimeError("sensitive configuration must not escape")


class FailedSpawn:
    def Pipe(self, duplex=True):
        return ClosedConnection(), ClosedConnection()

    def Process(self, **kwargs):
        return FailedProcess()


def test_spawn_failure_settles_without_emitting_under_session_lock(stores):
    sessions, scope = stores
    emitted = []

    def emit(name, data):
        # CPython's RLock ownership probe catches the Web lock-inversion regression.
        assert not sessions.lock._is_owned()
        emitted.append((name, data))

    runs = Runs(sessions, scope, lambda *mode: [], emit=emit, process_context=FailedSpawn())
    sid = sessions.current()["id"]
    record = runs.start("task", session_id=sid)
    assert record["status"] == "error"
    assert record["error"] == "Worker could not start"
    assert runs.active_for(sid) is None and sid not in sessions.active
    assert not runs.busy
    assert sessions.get(sid)["messages"][-1]["status"] == "error"
    events = runs.events(record["id"])
    assert [event["kind"] for event in events] == ["run.started", "run.finished"]
    assert [event["seq"] for event in events] == [1, 2]
    assert len(runs.events(record["id"], after=1)) == 1
    assert [name for name, _ in emitted] == ["run.started", "run.finished"]
    # A repeat cancel must leave the durable terminal record and events unchanged.
    runs.cancel(record["id"])
    runs.cancel(record["id"])
    assert runs.get(record["id"]) == record
    assert runs.events(record["id"]) == events
    runs.close()


def reserve(sessions, sid, run_id):
    with sessions._db() as db:
        db.execute("INSERT INTO runs(id,session_id,source,status,workspace,project_id,created) "
                   "VALUES(?,?,'test','running','','',0)", (run_id, sid))
    sessions.active.add(sid)


def test_active_session_requires_owner_and_cannot_be_deleted(stores):
    sessions, scope = stores
    runs = Runs(sessions, scope, lambda *mode: [])
    sid = sessions.current()["id"]
    reserve(sessions, sid, "owner")
    with pytest.raises(RuntimeError):
        sessions.save_for(sid, [], {}, run_id="other")
    with pytest.raises(RuntimeError):
        sessions.change("delete", sid=sid)
    sessions.save_for(sid, [{"role": "assistant", "text": "owned"}], {}, run_id="owner")
    assert sessions.get(sid)["messages"][-1]["text"] == "owned"
    assert runs.active_for(sid)["id"] == "owner"


def test_recovery_settles_unselected_sessions_without_retry(stores):
    sessions, scope = stores
    first = sessions.current()
    second = sessions.create(select=True)
    messages = [{"role": "assistant", "text": "partial", "status": "running",
                 "turns": [{"status": "running", "tools": []}]}]
    sessions.save_for(first["id"], messages, {})
    runs = Runs(sessions, scope, lambda *mode: [])
    reserve(sessions, first["id"], "interrupted-run")
    sessions.active.clear()  # A new host has no in-memory worker reservations.
    recovered = Sessions(make_agent(), sessions.path)
    recovered_scope = Workspaces(recovered, scope.default_workspace)
    recovered_runs = Runs(recovered, recovered_scope, lambda *mode: [])
    assert recovered.current()["id"] == second["id"]
    assert recovered.get(first["id"])["messages"][-1]["status"] == "interrupted"
    assert recovered_runs.get("interrupted-run")["status"] == "interrupted"
    assert not recovered_runs.busy
    assert recovered_runs.events("interrupted-run")[-1]["kind"] == "run.finished"
    assert len(runs.listing()) == 1


def test_run_finish_preserves_session_preset(stores):
    sessions, scope = stores
    sessions.remember(preset="creative")
    runs = Runs(sessions, scope, lambda *mode: [])
    sid = sessions.current()["id"]
    reserve(sessions, sid, "preset-run")
    runs.live["preset-run"] = {
        "messages": [{"role": "user", "text": "hi"},
                     {"role": "assistant", "text": "", "status": "running", "turns": []}],
        "state": dict(sessions.get(sid)["state"]),
        "seq": 0,
        "calls": {},
        "finished": SimpleNamespace(set=lambda: None),
        "process": None,
        "thread": None,
        "cancelled": False,
        "last_checkpoint": 0.0,
    }
    runs._finish("preset-run", "done", text="done",
                 state={"history": ["worker-turn"], "model": "fixture-model", "model_key": None, "effort": None})
    saved = sessions.get(sid)["state"]
    assert saved["history"] == ["worker-turn"]
    assert saved["preset"] == "creative"


def test_error_raised_while_cancelling_is_not_reported(stores):
    sessions, scope = stores
    runs = Runs(sessions, scope, lambda *mode: [])
    sid = sessions.current()["id"]
    reserve(sessions, sid, "stopped-run")
    with sessions._db() as db:
        db.execute("UPDATE runs SET status='cancelling' WHERE id='stopped-run'")
    runs.live["stopped-run"] = {
        "messages": [{"role": "user", "text": "hi"},
                     {"role": "assistant", "text": "", "status": "running", "turns": []}],
        "state": dict(sessions.get(sid)["state"]),
        "seq": 0,
        "calls": {},
        "finished": SimpleNamespace(set=lambda: None),
        "process": None,
        "thread": None,
        "cancelled": True,
        "last_checkpoint": 0.0,
    }
    runs._finish("stopped-run", "error", "Worker failed (RpcError)")
    record, message = runs.get("stopped-run"), sessions.get(sid)["messages"][-1]
    assert record["status"] == message["status"] == "aborted"
    assert not record["error"] and not message.get("error")


def test_request_id_is_durable_scoped_and_preserves_message_metadata(stores):
    sessions, scope = stores
    sid = sessions.current()["id"]
    metadata = {"conductor": {"kind": "tasks", "tasks": [{"id": "t1"}]}}
    runs = Runs(sessions, scope, lambda *mode: [], process_context=FailedSpawn())
    first = runs.start("delivery", session_id=sid, source="conductor",
                       request_id="delivery-1", metadata=metadata)
    saved_messages = sessions.get(sid)["messages"]
    saved_events = runs.events(first["id"])
    metadata["conductor"]["kind"] = "changed"
    assert saved_messages[-2]["metadata"]["conductor"]["kind"] == "tasks"
    runs.close()

    # Recreate the service: deduplication must come from the run database, not RAM.
    recovered = Runs(sessions, scope, lambda *mode: [], process_context=FailedSpawn())
    try:
        duplicate = recovered.start("delivery", session_id=sid, source="conductor",
                                    request_id="delivery-1")
        assert duplicate["id"] == first["id"]
        assert sessions.get(sid)["messages"] == saved_messages
        assert recovered.events(first["id"]) == saved_events
        other_source = recovered.start("delivery", session_id=sid, source="other",
                                       request_id="delivery-1")
        child = sessions.create(parent_id=sid)
        other_session = recovered.start("delivery", session_id=child["id"], source="conductor",
                                        request_id="delivery-1")
        assert len({first["id"], other_source["id"], other_session["id"]}) == 3
    finally:
        recovered.close()


def test_failed_stream_checkpoint_keeps_the_run_alive(stores, monkeypatch):
    import sqlite3
    import time

    sessions, scope = stores
    runs = Runs(sessions, scope, lambda *mode: [])
    sid = sessions.current()["id"]
    reserve(sessions, sid, "stream-run")
    live = runs.live["stream-run"] = {
        "messages": [{"role": "user", "text": "hi"},
                     {"role": "assistant", "text": "", "status": "running", "turns": []}],
        "state": dict(sessions.get(sid)["state"]),
        "session_id": sid,
        "seq": 0,
        "dirty": False,
        "flushed": time.monotonic() - 60,
        "calls": {},
        "finished": SimpleNamespace(set=lambda: None),
        "process": None,
        "thread": None,
        "cancelled": False,
    }
    checkpoint = runs._checkpoint
    attempts = []

    def locked(db, live):
        attempts.append(1)
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(runs, "_checkpoint", locked)
    try:
        # A periodic stream checkpoint that cannot be written must not end the run.
        runs._event("stream-run", {"name": "assistant.delta", "data": {"text": "partial"}})
        assert attempts == [1]
        assert "stream-run" in runs.live and live["dirty"] is True
        assert sessions.get(sid)["messages"] != live["messages"]
        # The next fragment waits for a full interval instead of retrying at once.
        runs._event("stream-run", {"name": "assistant.delta", "data": {"text": " more"}})
        assert attempts == [1]

        # Once the store works again the whole transcript is saved.
        monkeypatch.setattr(runs, "_checkpoint", checkpoint)
        live["flushed"] = time.monotonic() - 60
        runs._event("stream-run", {"name": "assistant.delta", "data": {"text": " answer"}})
        assert live["dirty"] is False
        assert sessions.get(sid)["messages"] == live["messages"]
    finally:
        runs.close()

def test_plugin_metadata_reaches_host_and_overrides_display_model():
    from ga_harness.run_output import apply_event
    from ga_harness.worker import EVENTS
    assert "assistant.metadata" in EVENTS
    messages = [{"role": "assistant", "status": "running"}]
    apply_event(messages, "assistant.metadata", {"model": "claude-x", "reasoning_effort": "high"})
    apply_event(messages, "assistant.metadata", {"model": " agy:gemini-4-neon ", "secret": "k"})
    assert messages[-1]["model"] == "agy:gemini-4-neon"
    assert messages[-1]["reasoning_effort"] == "high"
    assert "secret" not in messages[-1]
    apply_event(messages, "assistant.metadata", {"reasoning_effort": None})
    assert messages[-1]["reasoning_effort"] is None


def test_fold_notes_keeps_attachment_only_steer_notes():
    messages = [{"role": "assistant", "status": "running", "turns": [{"turn": 2}]}]
    att = {"name": "shot.webp", "mime": "image/webp", "size": 1024, "image": True, "url": "/api/upload/20261219/shot.webp"}
    assert Runs._fold_notes(messages, {
        "notes": [
            {"kind": "steer", "text": "", "turn": 1, "data": {"steer_id": "img-only", "attachments": [att]}},
            {"kind": "steer", "text": "   ", "data": {"steer_id": "empty-no-att"}},
            {"kind": "steer", "text": "好好看看这个", "turn": 2, "data": {"steer_id": "text-and-img", "attachments": [att]}},
        ],
    }) is True
    notes = messages[-1]["notes"]
    assert len(notes) == 2
    assert notes[0]["kind"] == "steer" and notes[0]["text"] == "" and notes[0]["turn"] == 1
    assert notes[0]["data"]["steer_id"] == "img-only"
    assert notes[0]["data"]["attachments"] == [att]
    assert notes[1]["text"] == "好好看看这个" and notes[1]["turn"] == 2
    assert notes[1]["data"]["steer_id"] == "text-and-img"
    assert notes[1]["data"]["attachments"] == [att]


def test_runs_monitor_coalesces_consecutive_same_part_deltas(stores):
    import threading
    import time
    sessions, scope = stores
    received = []
    runs = Runs(
        sessions, scope, recipe=lambda: None,
        emit=lambda name, data: received.append((data["name"], data["data"])) if name == "run.event" else None,
        event_retention=0,
    )

    class _FakeConn:
        def __init__(self, packets):
            self._packets = list(packets)

        def poll(self, _timeout=0):
            return bool(self._packets)

        def recv(self):
            return self._packets.pop(0)

        def close(self):
            pass

    class _FakeProc:
        def is_alive(self):
            return False

        def join(self, timeout=None):
            pass

    sid = sessions.current()["id"]
    rid = "coalesce-run"
    now = time.time()
    with sessions._db() as db:
        db.execute(
            "INSERT INTO runs(id, session_id, source, status, workspace, project_id, created, seq) "
            "VALUES(?, ?, 'test', 'running', '', '', ?, 0)",
            (rid, sid, now),
        )
    live = {
        "session_id": sid, "seq": 0, "dirty": False, "state": {}, "calls": {},
        "messages": [{"role": "user", "text": "hi"}, {"role": "assistant", "run_id": rid, "status": "running", "turns": []}],
        "flushed": time.monotonic(), "timeout": 0, "started": time.monotonic(), "cancel_at": None,
        "finished": threading.Event(), "send_lock": threading.Lock(),
        "process": _FakeProc(),
        "connection": _FakeConn([
            {"kind": "event", "name": "assistant.delta", "data": {"turn": 0, "part": "thinking", "text": "a"}},
            {"kind": "event", "name": "assistant.delta", "data": {"turn": 0, "part": "thinking", "text": "b"}},
            {"kind": "event", "name": "assistant.delta", "data": {"turn": 0, "part": "reply", "text": "hel"}},
            {"kind": "event", "name": "assistant.delta", "data": {"turn": 0, "part": "reply", "text": "lo"}},
            {"kind": "event", "name": "assistant.delta", "data": {"turn": 0, "part": "reply", "text": "!"}},
            {"kind": "event", "name": "tool.call", "data": {"turn": 0, "call_id": "c1", "name": "code_run", "args": {}}},
            {"kind": "done", "text": "hello!", "state": None},
        ]),
    }
    runs.live[rid] = live
    try:
        runs._monitor(rid, live)
        assert received == [
            ("assistant.delta", {"turn": 0, "part": "thinking", "text": "ab"}),
            ("assistant.delta", {"turn": 0, "part": "reply", "text": "hello!"}),
            ("tool.call", {"turn": 0, "call_id": "c1", "name": "code_run", "args": {}}),
        ]
    finally:
        runs.close()


def run_store(stores, config):
    """The plugin on a host that has nothing else: its context, and what takes it down again."""
    path = pathlib.Path(ga_harness.__file__).parent / "plugins" / "run-store" / "main.py"
    spec = importlib.util.spec_from_file_location("gah_test_run_store", path)
    plugin = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(plugin)
    ctx = Context()
    ctx.provide("sessions", stores[0])
    ctx.provide("workspaces", stores[1])
    return ctx, plugin.apply(ctx, config)


def test_the_first_spare_process_waits_for_the_frontend(stores):
    ctx, dispose = run_store(stores, {})
    try:
        spare = ctx.get("runs").spare
        assert spare.timer is None and spare.waiting is None
        ctx.emit("frontend.ready", {"url": "http://127.0.0.1:1"})
        assert spare.timer is not None
    finally:
        dispose()
    assert spare.closed


def test_run_store_can_do_without_a_spare_process(stores):
    ctx, dispose = run_store(stores, {"spare_worker": False})
    try:
        assert ctx.get("runs").spare is None
        assert not ctx.events.listeners("frontend.ready")
    finally:
        dispose()
