"""Swarm mode contracts with inert services (no live model, no real runs)."""
import importlib
import importlib.util
import json
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest


class FakeCtx:
    def __init__(self, services):
        self.services = services
        self.hooks = {}
        self.closers = []
        self.provided = {}
        self.scope = SimpleNamespace(add=self.closers.append)

    def get(self, name):
        return self.services[name]

    def has(self, name):
        return name in self.services

    def on(self, name, fn):
        self.hooks[name] = fn

    def provide(self, name, value):
        self.provided[name] = value

    def close(self):
        for fn in reversed(self.closers):
            if callable(fn):
                fn()


class World:
    """Fake runs/sessions/web.host shared across plugin (re)loads."""

    def __init__(self, tmp_path):
        self.tmp_path = tmp_path
        self.started = []  # (session_id, text, source, run_id)
        self.records = {}
        self.requests = {}
        self.cancelled = []
        self.sessions = {"coord": {"id": "coord", "workspace": None}}
        self.remembered = {}
        self.rpc = {}
        self.routes = {}
        self.worker_plugins = []
        self._n = 0

    def services(self):
        def start(text, session_id=None, source=None, timeout=None, request_id=None):
            key = (session_id, source, request_id)
            if request_id is not None and key in self.requests:
                return dict(self.records[self.requests[key]])
            self._n += 1
            rid = f"run{self._n}"
            self.records[rid] = {"id": rid, "session_id": session_id, "source": source, "status": "running"}
            if request_id is not None:
                self.requests[key] = rid
            self.started.append((session_id, text, source, rid))
            return dict(self.records[rid])

        def active_for(sid):
            return next((r for r in self.records.values() if r["session_id"] == sid
                         and r["status"] in ("running", "cancelling")), None)

        def cancel(rid):
            self.records[rid]["status"] = "cancelling"
            self.cancelled.append(rid)

        def create(parent_id=None, title=None, workspace=None):
            self._n += 1
            sid = f"s{self._n}"
            self.sessions[sid] = {"id": sid, "parent_id": parent_id, "title": title, "workspace": workspace}
            return self.sessions[sid]

        def register(name, script=None, style=None, order=0, routes=None):
            self.routes.update(routes or {})
            return lambda: None

        runs = SimpleNamespace(
            start=start, active_for=active_for, get=lambda rid: dict(self.records[rid]),
            cancel=cancel,
            register_rpc=lambda name, fn: self.rpc.__setitem__(name, fn) or (lambda: None),
            register_worker_plugin=lambda name: self.worker_plugins.append(name) or (lambda: None),
        )
        sessions = SimpleNamespace(
            path=str(self.tmp_path / "sessions.db"),
            get=lambda sid, light=False: self.sessions.get(sid),
            create=create,
            remember_for=lambda sid, **values: self.remembered.setdefault(sid, {}).update(values),
        )
        frontend = SimpleNamespace(broadcast=lambda *a, **k: None, snapshot=lambda: {})
        host = SimpleNamespace(frontend=frontend, register=register)
        models = SimpleNamespace()
        return {"web.host": host, "runs": runs, "sessions": sessions, "models": models}

    def route(self, name, body):
        return self.routes[("POST", name)]({"body": body})

    def call(self, body, session_id=None, run_id=None):
        call = SimpleNamespace(session_id=session_id, run_id=run_id)
        return self.rpc["swarm"](dict(body), call)


@pytest.fixture
def swarm_mod():
    return importlib.import_module("ga_harness.plugins.swarm.main")


@pytest.fixture
def world(tmp_path):
    return World(tmp_path)


@pytest.fixture
def load(swarm_mod, world):
    ctxs = []

    def _load(**config):
        config.setdefault("idle_wake", 3600)
        ctx = FakeCtx(world.services())
        swarm_mod.apply(ctx, config)
        ctxs.append(ctx)
        return ctx

    yield _load
    for ctx in ctxs:
        ctx.close()


def wait_for(cond, timeout=3.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.02)
    return cond()


def finish_run(ctx, world, sid, run_id, status="done", error=None):
    record = world.records[run_id]
    record.update(status=status, error=error)
    ctx.hooks["run.finished"]({"session_id": sid, "run_id": run_id, "run": dict(record)})


def started_for(world, sid):
    return [s for s in world.started if s[0] == sid]


def test_registration_and_toggle(load, world):
    ctx = load()
    assert "swarm" in world.rpc
    assert world.worker_plugins == ["swarm-worker", "ga-steer"]  # ga-steer: mentions steered into running turns
    assert {"toggle", "post", "remove", "cancel", "resume", "board"} <= {k[1] for k in world.routes}
    mode = ctx.provided["swarm.mode"]
    assert mode.enabled("coord") is False
    assert world.call({"op": "role"}, session_id="coord") == {"role": "none"}
    status, body = world.route("toggle", {"session_id": "coord", "enabled": True})
    assert status == 200 and body["enabled"] is True
    assert mode.enabled("coord") is True
    assert world.call({"op": "role"}, session_id="coord")["role"] == "coordinator"


def test_mesh_mentions_wake_members_and_coordinator(load, world):
    ctx = load()
    world.route("toggle", {"session_id": "coord", "enabled": True})
    alice = world.call({"op": "add", "name": "alice", "role": "Researcher", "brief": "Dig"},
                       session_id="coord")["member"]
    bob = world.call({"op": "add", "name": "Bob", "role": "Writer", "groups": ["docs"]},
                     session_id="coord")["member"]
    a_sid, b_sid = alice["session"], bob["session"]
    assert world.sessions[a_sid]["parent_id"] == "coord"
    assert bob["name"] == "bob"

    role = world.call({"op": "role"}, session_id=b_sid)
    assert role["role"] == "member" and role["name"] == "bob" and role["groups"] == ["docs"]

    # coordinator mentions alice -> only alice is started, with source "swarm"
    out = world.call({"op": "post", "text": "@alice please research X"}, session_id="coord")
    assert out["woken"] == ["alice"]
    assert wait_for(lambda: started_for(world, a_sid))
    sid, text, source, a_run = started_for(world, a_sid)[0]
    assert source == "swarm" and "research X" in text
    assert not started_for(world, b_sid)

    # mesh: alice talks to bob directly (via the @docs group), not via the coordinator
    out = world.call({"op": "post", "text": "@docs draft from my notes"}, session_id=a_sid)
    assert "bob" in out["woken"]
    assert wait_for(lambda: started_for(world, b_sid))

    # read returns unseen posts and advances the cursor
    first = world.call({"op": "read"}, session_id=b_sid)
    again = world.call({"op": "read"}, session_id=b_sid)
    assert any("draft from my notes" in p["text"] for p in json.loads(json.dumps(first))["posts"])
    assert again["posts"] == []

    # a finished run marks the member idle again
    def status(name):
        return next(m["status"] for m in world.call({"op": "members"}, session_id="coord")["members"]
                    if m["name"] == name)
    assert status("alice") == "running"
    finish_run(ctx, world, a_sid, a_run)
    assert status("alice") == "idle"


def test_validation_and_coordinator_only_ops(load, world):
    load()
    world.route("toggle", {"session_id": "coord", "enabled": True})
    with pytest.raises(ValueError):
        world.call({"op": "add", "name": "all", "role": "x"}, session_id="coord")
    with pytest.raises(ValueError):
        world.call({"op": "add", "name": "9bad", "role": "x"}, session_id="coord")
    m = world.call({"op": "add", "name": "alice", "role": "R"}, session_id="coord")["member"]
    with pytest.raises(ValueError):
        world.call({"op": "add", "name": "alice", "role": "R"}, session_id="coord")
    # the RPC binds session_id to the caller: a member cannot pose as the coordinator
    with pytest.raises(RuntimeError):
        world.call({"op": "add", "name": "eve", "role": "R", "session_id": "coord"},
                   session_id=m["session"])
    with pytest.raises(RuntimeError):
        world.call({"op": "post", "text": "hi"}, session_id="stranger")
    # a member session cannot start its own swarm
    status, _ = world.route("toggle", {"session_id": m["session"], "enabled": True})
    assert status == 409


def test_per_swarm_concurrency_limit(load, world):
    ctx = load(max_concurrent=1)
    world.route("toggle", {"session_id": "coord", "enabled": True})
    a = world.call({"op": "add", "name": "a", "role": "R"}, session_id="coord")["member"]["session"]
    b = world.call({"op": "add", "name": "b", "role": "R"}, session_id="coord")["member"]["session"]
    world.call({"op": "post", "text": "@a @b go"}, session_id="coord")
    assert wait_for(lambda: len(world.started) == 1)
    time.sleep(0.2)
    assert len(world.started) == 1
    first_sid, _, _, first_run = world.started[0]
    other = b if first_sid == a else a
    finish_run(ctx, world, first_sid, first_run)
    assert wait_for(lambda: started_for(world, other))


def test_handoff_holds_mentions_until_user_reply(load, world):
    ctx = load()
    world.route("toggle", {"session_id": "coord", "enabled": True})
    member = world.call({"op": "add", "name": "a", "role": "R"}, session_id="coord")["member"]
    handoff = {"op": "await_user", "summary": "Draft ready for review"}
    with pytest.raises(RuntimeError, match="only the coordinator"):
        world.call(handoff, session_id=member["session"])
    world.call(handoff, session_id="coord")
    world.call(handoff, session_id="coord")
    posts = world.call({"op": "read", "since": 0}, session_id="coord")["posts"]
    assert [p["text"] for p in posts if p["kind"] == "handoff"] == [handoff["summary"]]

    world.call({"op": "post", "text": "@coordinator late report"}, session_id=member["session"])
    for sid, source in [("coord", "swarm"), (member["session"], "user")]:
        ctx.hooks["run.started"]({"session_id": sid, "run": {"source": source}})
    assert ctx.provided["swarm.mode"].enabled("coord")
    assert world.call({"op": "role"}, session_id="coord")["awaiting_user"]
    assert not started_for(world, "coord")

    status, body = world.route("post", {"session_id": "coord", "text": "Please revise"})
    assert status == 200 and body["post"]["mentions"] == ["coordinator"]
    assert not world.call({"op": "role"}, session_id="coord")["awaiting_user"]
    wake, = started_for(world, "coord")
    assert "Please revise" in wake[1] and "late report" in wake[1]


def test_plugin_reload_preserves_live_member_and_handoff(load, world, tmp_path):
    ctx = load()
    world.route("toggle", {"session_id": "coord", "enabled": True})
    a = world.call({"op": "add", "name": "a", "role": "R"}, session_id="coord")["member"]["session"]
    world.call({"op": "post", "text": "@a go"}, session_id="coord")
    assert wait_for(lambda: started_for(world, a))
    world.call({"op": "await_user", "summary": "Ready for review"}, session_id="coord")
    ctx.close()
    assert (tmp_path / "swarm.json").is_file()

    ctx2 = load()
    assert ctx2.provided["swarm.mode"].enabled("coord") is True
    members = world.call({"op": "members"}, session_id="coord")["members"]
    assert [m["status"] for m in members if m["name"] == "a"] == ["running"]
    assert len(started_for(world, a)) == 1
    assert world.call({"op": "role"}, session_id=a)["role"] == "member"
    assert world.call({"op": "role"}, session_id="coord")["awaiting_user"]
    ctx2.hooks["run.started"]({"session_id": "coord", "run": {"source": "user"}})
    assert not world.call({"op": "role"}, session_id="coord")["awaiting_user"]
    assert not started_for(world, "coord")  # the chat turn already carries the reply


def test_user_turn_in_member_session_leaves_silent_board_note(load, world):
    ctx = load()
    world.route("toggle", {"session_id": "coord", "enabled": True})
    a = world.call({"op": "add", "name": "a", "role": "R"}, session_id="coord")["member"]["session"]
    ctx.hooks["run.started"]({"session_id": a, "run": {"source": "user", "task": "  use   tabs\nnot spaces "}})
    ctx.hooks["run.started"]({"session_id": a, "run": {"source": "swarm", "task": "board wake"}})
    ctx.hooks["run.started"]({"session_id": "coord", "run": {"source": "user", "task": "hello"}})
    posts = world.call({"op": "read", "since": 0}, session_id="coord")["posts"]
    direct = [p for p in posts if p["kind"] == "direct"]
    assert [(p["author"], p["text"], p["mentions"]) for p in direct] == [
        ("user", "(private to a) use tabs not spaces", [])]
    assert not started_for(world, a) and not started_for(world, "coord")


def start_member_assignment(world):
    world.route("toggle", {"session_id": "coord", "enabled": True})
    sid = world.call({"op": "add", "name": "a", "role": "Reviewer"}, session_id="coord")["member"]["session"]
    world.call({"op": "post", "text": "@a review the first draft"}, session_id="coord")
    assert wait_for(lambda: started_for(world, sid))
    return sid, started_for(world, sid)[0][3]


def test_only_save_direct_note_and_read_progress_once(load, world, swarm_mod, monkeypatch):
    ctx = load()
    sid, _ = start_member_assignment(world)
    world.call({"op": "read"}, sid)
    writes = []
    save = swarm_mod.Store.save

    def track(store):
        writes.append(store.path)
        save(store)

    monkeypatch.setattr(swarm_mod.Store, "save", track)
    ctx.hooks["run.started"]({"session_id": sid, "run": {"source": "user", "task": "check this"}})
    assert len(writes) == 1
    assert world.call({"op": "read"}, sid)["posts"][0]["kind"] == "direct"
    assert len(writes) == 2
    assert not world.call({"op": "read"}, sid)["posts"]
    assert world.call({"op": "read", "since": 0}, sid)["posts"]
    assert len(writes) == 2


def test_post_keeps_other_authors_unread_across_multiple_posts(load, world):
    load()
    sid, _ = start_member_assignment(world)
    cursor = world.call({"op": "read"}, sid)["cursor"]
    world.call({"op": "post", "text": "context"}, "coord")
    for text in ("progress", "evidence"):
        out = world.call({"op": "post", "text": text}, sid)
        assert (out["unread_before"], out["unread_since"]) == (1, cursor)
    first = world.call({"op": "read", "limit": 1}, sid)
    assert [p["text"] for p in first["posts"]] == ["context"]
    out = world.call({"op": "post", "text": "done"}, sid)
    assert out["unread_before"] == 0 and "unread_since" not in out
    assert world.call({"op": "read"}, sid)["posts"] == []


@pytest.mark.parametrize("any_post", [False, True])
def test_wait_consumes_already_queued_mentions_once(load, world, any_post):
    ctx = load()
    sid, rid = start_member_assignment(world)
    world.call({"op": "read"}, sid)
    texts = ["context", "@a first", "@a second", "other news"]
    for text in texts:
        world.call({"op": "post", "text": text}, "coord")
    out = world.call({"op": "wait", "any": any_post, "timeout": 1}, sid)
    assert not out["timed_out"]
    assert [p["text"] for p in out["posts"]] == (texts if any_post else texts[1:3])
    member, = world.call({"op": "members"}, "coord")["members"]
    assert member["pending"] == 0
    if not any_post:
        world.call({"op": "post", "text": "@a third"}, "coord")
        again = world.call({"op": "wait", "timeout": 1}, sid)
        assert [p["text"] for p in again["posts"]] == ["@a third"]
    unread = world.call({"op": "read"}, sid)["posts"]
    assert [p["text"] for p in unread if not p["mentions"]] == ([] if any_post else texts[::3])
    finish_run(ctx, world, sid, rid)
    assert len(started_for(world, sid)) == 1


def test_coordinator_and_worker_slots_are_independent(load, world):
    ctx = load(max_concurrent=1, global_max=1)
    sid, rid = start_member_assignment(world)
    b = world.call({"op": "add", "name": "b", "role": "Writer"}, "coord")["member"]["session"]
    world.call({"op": "post", "text": "@coordinator review"}, sid)
    assert len(started_for(world, "coord")) == 1
    world.call({"op": "post", "text": "@b revise"}, "coord")
    assert not started_for(world, b)
    finish_run(ctx, world, sid, rid)
    assert wait_for(lambda: started_for(world, b))
    data = ctx.hooks["web.snapshot"]({}, lambda d: d)
    assert data["swarm"]["running"] == 2


def test_start_reserves_slot_without_blocking_the_board(load, world, monkeypatch):
    ctx = load(max_concurrent=1)
    world.route("toggle", {"session_id": "coord", "enabled": True})
    for name in ("a", "b"):
        world.call({"op": "add", "name": name, "role": "Reviewer"}, "coord")
    runs = ctx.get("runs")
    start = runs.start
    entered, release = threading.Event(), threading.Event()

    def slow_start(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        return start(*args, **kwargs)

    monkeypatch.setattr(runs, "start", slow_start)
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(world.call, {"op": "post", "text": "@a review"}, "coord")
        try:
            assert entered.wait(2)
            saved = json.loads((world.tmp_path / "swarm.json").read_text(encoding="utf-8"))
            a = saved["swarms"]["coord"]["members"]["a"]
            assert a["status"] == "starting" and a["assignment"]["request_id"]
            second = pool.submit(world.call, {"op": "post", "text": "@a @b more"}, "coord")
            second.result(timeout=2)
            assert not world.started
        finally:
            release.set()
        first.result(timeout=2)
    assert len(world.started) == 1 and world.started[0][0] == a["session"]
    assert world.call({"op": "members"}, "coord")["members"][1]["pending"]


def test_reconcile_does_not_block_finish_or_settle_a_new_run(load, world, monkeypatch):
    ctx = load()
    sid, rid = start_member_assignment(world)
    entered, release = threading.Event(), threading.Event()
    checked_new_run = threading.Event()
    runs = ctx.get("runs")
    get = runs.get

    def slow_get(run_id):
        if run_id != rid:
            checked_new_run.set()
            return get(run_id)
        entered.set()
        assert release.wait(8)
        return {"id": rid, "status": "error", "error": "stale record"}

    monkeypatch.setattr(runs, "get", slow_get)
    with ThreadPoolExecutor(1) as pool:
        try:
            assert entered.wait(5)  # the monitor is in runs.get
            pool.submit(finish_run, ctx, world, sid, rid).result(timeout=2)
            pool.submit(world.call, {"op": "post", "text": "@a next"}, "coord").result(timeout=2)
            assert wait_for(lambda: len(started_for(world, sid)) == 2)
        finally:
            release.set()
    # The next monitor pass must still see the new run after handling the stale result.
    assert checked_new_run.wait(5)
    saved = json.loads((world.tmp_path / "swarm.json").read_text(encoding="utf-8"))
    member = saved["swarms"]["coord"]["members"]["a"]
    assert member["status"] == "running" and member["run_id"] == world.started[-1][3]


def test_add_reserves_member_and_group_names_during_creation(load, world, monkeypatch):
    ctx = load()
    world.route("toggle", {"session_id": "coord", "enabled": True})
    sessions = ctx.get("sessions")
    create = sessions.create
    entered, release = threading.Event(), threading.Event()

    def slow_create(**kwargs):
        entered.set()
        assert release.wait(5)
        return create(**kwargs)

    monkeypatch.setattr(sessions, "create", slow_create)
    add = {"op": "add", "name": "a", "role": "R", "groups": ["team"]}
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(world.call, add, "coord")
        try:
            assert entered.wait(2)
            for name, groups in [("a", []), ("team", []), ("b", ["a"])]:
                clash = dict(add, name=name, groups=groups)
                with pytest.raises(ValueError, match="already exists|clash"):
                    pool.submit(world.call, clash, "coord").result(timeout=2)
        finally:
            release.set()
        assert first.result(timeout=2)["member"]["name"] == "a"
    assert len(world.sessions) == 2


@pytest.mark.parametrize("operation", ["create", "remember_for"])
def test_add_rolls_back_worktree_and_releases_name(load, world, swarm_mod, monkeypatch, operation):
    ctx = load()
    world.route("toggle", {"session_id": "coord", "enabled": True})
    world.sessions["coord"]["workspace"] = str(world.tmp_path)
    tree = ("workdir", "swarm/test", "repo", "base", "root")
    cleanup = []

    def fail(*args, **kwargs):
        raise RuntimeError("session failure")

    add = {"op": "add", "name": "a", "role": "R", "worktree": True, "effort": "high"}
    with monkeypatch.context() as patch:
        patch.setattr(swarm_mod, "_add_worktree", lambda *args: tree)
        patch.setattr(swarm_mod, "_git", lambda *args, **kwargs: cleanup.append(args))
        patch.setattr(ctx.get("sessions"), operation, fail)
        with pytest.raises(RuntimeError, match="session failure"):
            world.call(add, "coord")
    assert cleanup == [("repo", "worktree", "remove", "--force", "root"),
                       ("repo", "branch", "-D", "swarm/test")]
    assert world.call({"op": "members"}, "coord")["members"] == []
    assert world.call(dict(add, worktree=False), "coord")["member"]["name"] == "a"


def test_cancel_failure_is_reported_and_can_be_retried(load, world, monkeypatch):
    ctx = load()
    _, rid = start_member_assignment(world)
    body = {"session_id": "coord", "name": "a"}

    def fail(run_id):
        raise OSError("not reachable")

    with monkeypatch.context() as patch:
        patch.setattr(ctx.get("runs"), "cancel", fail)
        status, result = world.route("cancel", body)
    assert status == 409 and rid in result["error"] and "not reachable" in result["error"]
    assert world.route("cancel", body)[1]["cancelling"]
    assert world.cancelled == [rid]


def test_crashed_member_resumes_before_queued_mention(load, world, swarm_mod, monkeypatch):
    monkeypatch.setattr(swarm_mod, "RECOVERY_DELAYS", (0, 0, 0))
    ctx = load()
    sid, original = start_member_assignment(world)
    world.call({"op": "post", "text": "@a check the appendix next"}, session_id="coord")
    world.call({"op": "read"}, session_id=sid)  # reading advances the board cursor
    finish_run(ctx, world, sid, original, "error", "Worker exited before completion")

    assert wait_for(lambda: len(started_for(world, sid)) == 2)
    _, prompt, _, resumed = started_for(world, sid)[1]
    assert resumed != original and "review the first draft" in prompt and "Resume" in prompt
    assert "appendix" not in prompt
    finish_run(ctx, world, sid, resumed)
    assert wait_for(lambda: len(started_for(world, sid)) == 3)
    followup = started_for(world, sid)[2][1]
    assert "check the appendix next" in followup and "first draft" not in followup
    assert not started_for(world, "coord")


def test_reload_recovers_interruption_missed_by_hook(load, world, swarm_mod, monkeypatch):
    monkeypatch.setattr(swarm_mod, "RECOVERY_DELAYS", (0, 0, 0))
    ctx = load()
    sid, original = start_member_assignment(world)
    ctx.close()
    world.records[original].update(status="interrupted", error="Service interrupted before completion")
    load()
    assert wait_for(lambda: len(started_for(world, sid)) == 2)
    _, prompt, _, resumed = started_for(world, sid)[1]
    assert resumed != original and "review the first draft" in prompt and "Resume" in prompt
    assert set(world.sessions) == {"coord", sid}


def test_stop_during_recovery_survives_reload(load, world, swarm_mod, monkeypatch):
    monkeypatch.setattr(swarm_mod, "RECOVERY_DELAYS", (3600,))
    ctx = load()
    sid, original = start_member_assignment(world)
    finish_run(ctx, world, sid, original, "interrupted")
    member, = world.call({"op": "members"}, session_id="coord")["members"]
    assert member["status"] == "recovering" and member["recovery"]["attempt"] == 1
    status, _ = world.route("cancel", {"session_id": "coord", "name": "a"})
    assert status == 200
    ctx.close()
    load()
    member, = world.call({"op": "members"}, session_id="coord")["members"]
    assert member["status"] == "idle" and "recovery" not in member
    assert len(started_for(world, sid)) == 1


def test_recovery_budget_is_per_assignment(load, world, swarm_mod, monkeypatch):
    retries = len(swarm_mod.RECOVERY_DELAYS)
    monkeypatch.setattr(swarm_mod, "RECOVERY_DELAYS", (0,) * retries)
    ctx = load()
    sid, run_id = start_member_assignment(world)
    for attempt in range(retries):
        finish_run(ctx, world, sid, run_id, "error", "Worker exited before completion")
        assert wait_for(lambda: len(started_for(world, sid)) == attempt + 2)
        run_id = started_for(world, sid)[-1][3]
    finish_run(ctx, world, sid, run_id, "error", "Worker exited before completion")
    member, = world.call({"op": "members"}, session_id="coord")["members"]
    assert member["status"] == "error" and "recovery" not in member
    world.call({"op": "post", "text": "@a review a new draft"}, session_id="coord")
    assert wait_for(lambda: len(started_for(world, sid)) == retries + 2)
    assert "review a new draft" in started_for(world, sid)[-1][1]


def test_snapshot_hook_exposes_swarm(load, world):
    ctx = load()
    world.route("toggle", {"session_id": "coord", "enabled": True})
    world.call({"op": "add", "name": "a", "role": "R"}, session_id="coord")
    data = {}
    out = ctx.hooks["web.snapshot"](data, lambda d: d)
    snap = out if isinstance(out, dict) else data
    assert "swarm" in json.dumps(snap)


@pytest.fixture
def worker_mod():
    path = Path(importlib.import_module("ga_harness.plugins.swarm.main").__file__).resolve().parent.parent / "swarm-worker" / "main.py"
    spec = importlib.util.spec_from_file_location("test_swarm_worker_mod", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _worker(worker_mod, world, sid, monkeypatch, *, hooks=None, services=None):
    monkeypatch.setitem(sys.modules, "agent_loop", SimpleNamespace(
        StepOutcome=lambda msg, next_prompt=None, should_exit=False: SimpleNamespace(
            msg=msg, next_prompt=next_prompt, should_exit=should_exit)))
    tools = {}
    host = SimpleNamespace(session_id=sid,
                           call=lambda name, payload, timeout=None: world.call(payload, session_id=sid))
    ga_tools = SimpleNamespace(
        names=lambda: list(tools) + ["code_run"],
        register=lambda schema, fn: tools.__setitem__(schema["function"]["name"], fn) or (lambda: None))
    ctx = FakeCtx({"run.host": host, "ga.tools": ga_tools})
    worker_mod.apply(ctx, {})
    if services is not None:
        services.update(ctx.provided)
    if hooks is not None:
        hooks.update(ctx.hooks)
    prompt = ctx.hooks["ga.system_prompt"]("BASE", lambda t: t)
    return tools, prompt


def test_worker_tools_by_role(load, world, worker_mod, monkeypatch):
    load()
    tools, prompt = _worker(worker_mod, world, "nobody", monkeypatch)
    assert tools == {} and prompt == "BASE"

    world.route("toggle", {"session_id": "coord", "enabled": True})
    tools, prompt = _worker(worker_mod, world, "coord", monkeypatch)
    assert {"board_post", "board_read", "swarm_add_member", "swarm_await_user"} <= set(tools)
    assert "swarm_finish" not in tools
    out = tools["swarm_add_member"](None, {"name": "alice", "role": "Researcher", "brief": "B1"}, None)
    member = json.loads(out.msg)["member"]

    tools, prompt = _worker(worker_mod, world, member["session"], monkeypatch)
    assert "board_post" in tools
    assert {"swarm_add_member", "swarm_await_user", "swarm_finish"}.isdisjoint(tools)
    assert "alice" in prompt and "B1" in prompt
    out = tools["board_post"](None, {"text": "@coordinator hello"}, None)
    assert json.loads(out.msg)["woken"] == ["coordinator"]
    # errors come back as tool text rather than raising
    out = tools["board_post"](None, {"text": ""}, None)
    assert out.msg.startswith("[Error]")


def test_worker_end_turn_tool_stops_run(load, world, worker_mod, monkeypatch):
    load()
    world.route("toggle", {"session_id": "coord", "enabled": True})
    tools, prompt = _worker(worker_mod, world, "coord", monkeypatch)
    assert "swarm_end_turn" in tools and "swarm_end_turn" in prompt
    assert "code_run" in prompt  # the prompt forbids waiting for the team in code_run
    out = tools["swarm_end_turn"](None, {"note": "waiting for alice"}, None)
    # no next_prompt -> GA's agent loop ends the run (CURRENT_TASK_DONE)
    assert out.next_prompt is None and not out.should_exit
    assert "waiting for alice" in out.msg
    member = json.loads(tools["swarm_add_member"](None, {"name": "alice", "role": "R"}, None).msg)["member"]
    tools, prompt = _worker(worker_mod, world, member["session"], monkeypatch)
    assert "swarm_end_turn" in tools and "swarm_end_turn" in prompt
    nudge = tools["swarm_end_turn"](None, {}, None)
    assert "board_post" in nudge.next_prompt and "swarm_end_turn" in nudge.next_prompt
    assert not nudge.should_exit
    assert tools["swarm_end_turn"](None, {}, None).next_prompt is None


def test_member_sync_guard_resets_each_wake_and_accepts_only_success(load, world, worker_mod, monkeypatch):
    load()
    sid, _ = start_member_assignment(world)
    hooks = {}
    tools, _ = _worker(worker_mod, world, sid, monkeypatch, hooks=hooks)

    def start(text):
        hooks["ga.agent_before"]({"user_input": text}, lambda data: data)

    def end():
        return tools["swarm_end_turn"](None, {}, None).next_prompt

    start("[Swarm] review")
    out = tools["board_post"](None, {"text": "验证通过"}, None)
    assert out.msg == json.dumps(json.loads(out.msg), ensure_ascii=False, separators=(",", ":"))
    assert "验证通过" in out.msg and end() is None
    for _ in range(2):
        start("[Swarm] review again")
        assert tools["board_post"](None, {"text": ""}, None).msg.startswith("[Error]")
        assert "board_post" in end()
        assert end() is None
    start("private user question")
    assert tools["swarm_end_turn"](None, {}, SimpleNamespace(content="Done.")).next_prompt is None


def test_worker_end_turn_answers_user_first(load, world, worker_mod, monkeypatch):
    load()
    world.route("toggle", {"session_id": "coord", "enabled": True})
    monkeypatch.setitem(sys.modules, "agent_loop", SimpleNamespace(
        StepOutcome=lambda msg, next_prompt=None, should_exit=False: SimpleNamespace(
            msg=msg, next_prompt=next_prompt, should_exit=should_exit)))
    tools = {}
    host = SimpleNamespace(session_id="coord",
                           call=lambda name, payload, timeout=None: world.call(payload, session_id="coord"))
    ga_tools = SimpleNamespace(
        names=lambda: list(tools),
        register=lambda schema, fn: tools.__setitem__(schema["function"]["name"], fn) or (lambda: None))
    ctx = FakeCtx({"run.host": host, "ga.tools": ga_tools})
    worker_mod.apply(ctx, {})
    start = lambda text: ctx.hooks["ga.agent_before"]({"user_input": text}, lambda g: g)
    reply = lambda text: SimpleNamespace(content=text)
    end = lambda resp: tools["swarm_end_turn"](None, {}, resp)

    # user asks for progress, model answers only with the tool or only inside hidden
    # tags -> pushed back twice, then the third call always ends
    start("what is the progress?")
    out = end(reply("<summary>checking</summary>"))
    assert out.next_prompt and "Write the reply to the user" in out.next_prompt
    assert "<thinking>" in out.next_prompt
    assert end(reply("<thinking>Alice is done.</thinking>")).next_prompt
    assert end(reply("")).next_prompt is None

    # visible text in the same response is enough
    start("status?")
    assert end(reply("Alice is done; Bob is testing.")).next_prompt is None

    # text from an earlier step of the turn counts as a reply
    start("status?")
    ctx.hooks["ga.llm_after"]({"response": reply("Two of three tasks done.")}, lambda g: g)
    assert end(reply("")).next_prompt is None

    # host wake-ups may end silently
    start("[Swarm] You were mentioned on the board.\n#3 @alice: done")
    assert end(reply("")).next_prompt is None


def test_attention_reports_whether_the_swarm_waits_on_the_user(load, world):
    ctx = load()
    attention = ctx.provided["swarm.attention"]
    assert attention() == []
    world.route("toggle", {"session_id": "coord", "enabled": True})
    world.call({"op": "add", "name": "a", "role": "R"}, session_id="coord")
    assert [(r["session_id"], r["needs_user"], r["kind"], r["open"]) for r in attention()] == [
        ("coord", False, "active", 1)]
    world.call({"op": "await_user", "summary": "Draft ready for review"}, session_id="coord")
    assert [(r["needs_user"], r["kind"]) for r in attention()] == [(True, "ask")]
    world.route("post", {"session_id": "coord", "text": "Please revise"})
    assert [(r["needs_user"], r["kind"]) for r in attention()] == [(False, "active")]


# P1 contracts exercise the same host RPC and worker tools as live sessions.
def p1_team(load, world, **settings):
    settings.setdefault("max_concurrent", 6)
    ctx = load(**settings)
    world.route("toggle", {"session_id": "coord", "enabled": True})
    members = {}
    for name, groups in (("a", ["dev"]), ("b", ["dev"]), ("qa", ["review"]), ("other", [])):
        members[name] = world.call({"op": "add", "name": name, "role": name, "groups": groups},
                                   "coord")["member"]["session"]
    return ctx, members


def p1_view(ctx, sid="coord"):
    return ctx.hooks["web.snapshot"]({"session_id": sid}, lambda data: data)["swarm"]["view"]


def test_task_creation_validation_and_filters(load, world):
    _, members = p1_team(load, world)
    first = world.call({"op": "task_create", "title": "Implement", "assignee": "@dev",
                        "reviewer": "qa", "acceptance": "Tests pass"}, "coord")["task"]
    assert (first["id"], first["status"], first["owner"]) == ("T1", "ready", None)
    dependent = world.call({"op": "task_create", "title": "Document", "depends_on": ["t1", "T1"],
                            "assignee": "other"}, members["a"])["task"]
    assert dependent["status"] == "open" and dependent["depends_on"] == ["T1"]
    for deps, message in ((["T3"], "cycle"), (["T999"], "unknown dependency"), ("T1", "list")):
        with pytest.raises(ValueError, match=message):
            world.call({"op": "task_create", "title": "Bad dependency", "depends_on": deps}, "coord")
    with pytest.raises(ValueError, match="own reviewer"):
        world.call({"op": "task_create", "title": "Bad reviewer", "assignee": "a", "reviewer": "a"}, "coord")
    with pytest.raises(RuntimeError, match="blocked by T1"):
        world.call({"op": "task_claim", "id": "T2"}, members["other"])
    assert [t["id"] for t in world.call({"op": "task_list", "status": "ready", "assignee": "@dev"},
                                       "coord")["tasks"]] == ["T1"]
    third = world.call({"op": "task_create", "title": "After validation"}, "coord")["task"]
    assert third["id"] == "T3"  # invalid requests do not consume task IDs


def test_task_claim_is_atomic_and_enforces_group_and_reviewer(load, world):
    _, members = p1_team(load, world)
    world.call({"op": "task_create", "title": "One owner", "assignee": "dev", "reviewer": "qa"}, "coord")
    for name in ("qa", "other"):
        with pytest.raises(RuntimeError, match="eligible"):
            world.call({"op": "task_claim", "id": "T1"}, members[name])
    barrier = threading.Barrier(2)

    def claim(name):
        barrier.wait(timeout=3)
        try:
            return world.call({"op": "task_claim", "id": "T1"}, members[name])["task"]["owner"]
        except RuntimeError as error:
            return str(error)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(claim, ("a", "b")))
    winners = [r for r in results if r in ("a", "b")]
    assert len(winners) == 1
    assert sum("claimed" in r for r in results) == 1
    tasks = world.call({"op": "task_list", "owner": winners[0]}, "coord")["tasks"]
    assert [(t["id"], t["owner"], t["status"]) for t in tasks] == [("T1", winners[0], "claimed")]


def test_dag_approval_unlocks_single_and_one_group_member(load, world):
    _, members = p1_team(load, world)
    world.call({"op": "task_create", "title": "Prerequisite", "assignee": "other", "reviewer": "qa"}, "coord")
    world.call({"op": "task_create", "title": "Single", "assignee": "a", "depends_on": ["T1"]}, "coord")
    world.call({"op": "task_create", "title": "Group", "assignee": "dev", "depends_on": ["T1"]}, "coord")
    assert not started_for(world, members["a"]) and not started_for(world, members["b"])
    world.call({"op": "task_claim", "id": "T1"}, members["other"])
    world.call({"op": "task_update", "id": "T1", "status": "in_review", "evidence": "pytest passes"},
               members["other"])
    world.call({"op": "task_review", "id": "T1", "decision": "approve"}, members["qa"])
    assert wait_for(lambda: started_for(world, members["a"]) and started_for(world, members["b"]))
    tasks = world.call({"op": "task_list"}, "coord")["tasks"]
    assert [t["status"] for t in tasks] == ["done", "ready", "ready"]
    assert all(t["owner"] is None for t in tasks[1:])
    ready = [p for p in world.call({"op": "read", "since": 0}, "coord")["posts"]
             if "T2" in p["text"] and "T3" in p["text"]]
    assert len(ready) == 1 and set(ready[0]["mentions"]) == {"a", "b"}
    assert "task_claim" in started_for(world, members["b"])[0][1]


def test_group_ready_prefers_one_idle_member_and_keeps_owner_unclaimed(load, world):
    _, members = p1_team(load, world)
    world.call({"op": "post", "text": "@a busy assignment"}, "coord")
    assert wait_for(lambda: started_for(world, members["a"]))
    task = world.call({"op": "task_create", "title": "Group ready", "assignee": "@dev"}, "coord")["task"]
    assert wait_for(lambda: started_for(world, members["b"]))
    assert len(started_for(world, members["a"])) == len(started_for(world, members["b"])) == 1
    assert task["owner"] is None
    posts = world.call({"op": "read", "since": 0}, "coord")["posts"]
    ready = next(p for p in posts if "T1" in p["text"])
    assert ready["mentions"] == ["b"]


def test_independent_review_revisions_escalation_and_evidence(load, world):
    ctx, members = p1_team(load, world)
    world.call({"op": "task_create", "title": "Implement", "assignee": "a", "reviewer": "qa"}, "coord")
    world.call({"op": "task_claim", "id": "T1"}, members["a"])
    for body, message in (({"status": "done"}, "in_review"), ({"status": "in_review"}, "evidence"),
                          ({"reviewer": "a"}, "own reviewer")):
        with pytest.raises((ValueError, RuntimeError), match=message):
            world.call(dict(body, op="task_update", id="T1"), members["a"])
    with pytest.raises(RuntimeError, match="owner or coordinator"):
        world.call({"op": "task_update", "id": "T1", "status": "cancelled"}, members["b"])
    for round_number in range(1, 4):
        world.call({"op": "task_update", "id": "T1", "status": "in_review", "deliverable": "patch.diff"},
                   members["a"])
        with pytest.raises(RuntimeError, match="self-review"):
            world.call({"op": "task_review", "id": "T1", "decision": "approve"}, members["a"])
        with pytest.raises(RuntimeError, match="reviewer or coordinator"):
            world.call({"op": "task_review", "id": "T1", "decision": "approve"}, members["b"])
        with pytest.raises(ValueError):
            world.call({"op": "task_review", "id": "T1", "decision": "request_changes"}, members["qa"])
        result = world.call({"op": "task_review", "id": "T1", "decision": "request_changes",
                             "note": f"Fix round {round_number}"}, members["qa"])["task"]
        assert (result["status"], result["review_rounds"], result["review_note"]) == (
            "claimed", round_number, f"Fix round {round_number}")
        post = world.call({"op": "read", "since": 0}, "coord")["posts"][-1]
        assert "a" in post["mentions"]
        assert ("coordinator" in post["mentions"]) == (round_number == 3)
    assert wait_for(lambda: started_for(world, members["a"]))
    # Finish the current assignment so the queued review feedback produces a new wake.
    first_run = started_for(world, members["a"])[0][3]
    finish_run(ctx, world, members["a"], first_run)
    assert wait_for(lambda: len(started_for(world, members["a"])) == 2)
    assert "Fix round 3" in started_for(world, members["a"])[-1][1]
    world.call({"op": "task_update", "id": "T1", "status": "in_review", "evidence": "All revisions tested"},
               members["a"])
    result = world.call({"op": "task_review", "id": "T1", "decision": "approve"}, members["qa"])["task"]
    assert result["status"] == "done"
    with pytest.raises(RuntimeError, match="already done"):
        world.call({"op": "task_update", "id": "T1", "evidence": "overwrite"}, members["a"])


def test_blocked_task_notifies_coordinator_and_coordinator_can_finish_unreviewed(load, world):
    _, members = p1_team(load, world)
    world.call({"op": "task_create", "title": "Blocked", "assignee": "a"}, "coord")
    world.call({"op": "task_claim", "id": "T1"}, members["a"])
    world.call({"op": "task_update", "id": "T1", "status": "blocked", "note": "Missing API contract"}, members["a"])
    post = world.call({"op": "read", "since": 0}, "coord")["posts"][-1]
    assert post["mentions"] == ["coordinator"] and "Missing API contract" in post["text"]
    world.call({"op": "task_update", "id": "T1", "status": "claimed"}, members["a"])
    assert world.call({"op": "task_update", "id": "T1", "status": "done"}, "coord")["task"]["status"] == "done"


def test_pins_roles_prompt_and_snapshot_context(load, world, worker_mod, monkeypatch):
    ctx, members = p1_team(load, world)
    content = ("Use the public API. " * 30).strip()
    world.call({"op": "pin", "key": "api-contract", "title": "Public API", "content": content}, members["a"])
    assert world.call({"op": "pins"}, "coord")["pins"][0]["content"] == content
    world.call({"op": "task_create", "title": "Ship contract", "assignee": "a", "reviewer": "qa"}, "coord")
    info = world.call({"op": "role"}, members["a"])
    assert info["pins"][0]["content"] == content[:300]
    assert info["task_counts"] == {"ready": 1} and info["my_tasks"][0]["id"] == "T1"
    world.call({"op": "task_claim", "id": "T1"}, members["a"])
    world.call({"op": "task_update", "id": "T1", "status": "in_review", "evidence": "tests pass"}, members["a"])
    assert world.call({"op": "role"}, members["qa"])["my_tasks"][0]["id"] == "T1"
    world.call({"op": "task_create", "title": "Plan release"}, "coord")
    for sid in (members["a"], members["qa"], "coord"):
        hooks = {}
        tools, _ = _worker(worker_mod, world, sid, monkeypatch, hooks=hooks)
        prompt = hooks["ga.system_prompt"]("base", lambda text: text + " downstream")
        assert prompt.startswith("base downstream")
        assert all(text in prompt for text in ("Pinned Decisions", "Public API", "api-contract", "T2", "Plan release"))
        assert ("T1 [in_review] Ship contract" in prompt) == (sid != "coord")
        assert json.loads(tools["board_pins"](None, {}, None).msg)["pins"][0]["content"] == content
    view = p1_view(ctx)
    assert view["tasks"][0]["status"] == "in_review" and view["pins"][0]["content"] == content
    assert view["escalated"] == []
    with pytest.raises(RuntimeError, match="author or coordinator"):
        world.call({"op": "pin", "action": "delete", "key": "api-contract"}, members["b"])
    assert world.route("pin", {"session_id": "coord", "action": "delete", "key": "api-contract"})[0] == 200
    assert world.call({"op": "pins"}, "coord") == {"pins": []}
    with pytest.raises(ValueError):
        world.call({"op": "pin", "key": "../invalid", "content": "bad"}, "coord")


@pytest.mark.parametrize("participants", [("a", "b"), ("a", "b", "qa")])
@pytest.mark.parametrize("intervention", ["coordinator", "user", "resume"])
def test_pingpong_only_cools_participants_and_intervention_resumes(load, world, participants, intervention):
    ctx, members = p1_team(load, world, max_auto_wakes=1000)
    for i in range(10):
        author = participants[i % len(participants)]
        target = participants[(i + 1) % len(participants)]
        result = world.call({"op": "post", "text": f"@{target} still discussing {i}"}, members[author])
    assert result["woken"] == []
    view = p1_view(ctx)
    assert not view.get("paused") and view["escalated"] == [sorted(participants)]
    warnings = [p for p in view["posts"] if p["kind"] == "system" and "repeated exchange" in p["text"]]
    assert len(warnings) == 1 and warnings[0]["mentions"] == ["coordinator"]
    result = world.call({"op": "post", "text": "@other independent work"}, members["a"])
    assert result["woken"] == ["other"]
    assert wait_for(lambda: started_for(world, members["other"]))
    if intervention == "user":
        assert world.route("post", {"session_id": "coord", "text": "Resolve conflict"})[0] == 200
    elif intervention == "resume":
        assert world.route("resume", {"session_id": "coord"})[0] == 200
    else:
        world.call({"op": "post", "text": "Resolve conflict"}, "coord")
    assert p1_view(ctx)["escalated"] == []
    assert world.call({"op": "post", "text": "@b proceed"}, members["a"])["woken"] == ["b"]


def test_stall_watchdog_warns_once_per_run_and_tracks_task_progress(load, world, swarm_mod, monkeypatch):
    ctx, members = p1_team(load, world, stall_warn=600)
    world.call({"op": "task_create", "title": "Long task", "assignee": "a"}, "coord")
    world.call({"op": "task_claim", "id": "T1"}, members["a"])
    assert wait_for(lambda: started_for(world, members["a"]))
    clock = time.time()
    # Keep test-runner timeouts real while advancing only the plugin's clock.
    monkeypatch.setattr(swarm_mod, "time", SimpleNamespace(time=lambda: clock))
    clock += 599
    time.sleep(2.2)
    assert not any("Possible stall" in p["text"] for p in p1_view(ctx)["posts"])
    clock += 2
    assert wait_for(lambda: any("Possible stall" in p["text"] for p in p1_view(ctx)["posts"]))
    member = next(m for m in p1_view(ctx)["members"] if m["name"] == "a")
    assert member["stall"]
    clock += 600
    time.sleep(2.2)
    warnings = [p for p in p1_view(ctx)["posts"] if "Possible stall" in p["text"]]
    assert len(warnings) == 1 and "T1" in warnings[0]["text"] and warnings[0]["mentions"] == ["coordinator"]
    first = started_for(world, members["a"])[0][3]
    finish_run(ctx, world, members["a"], first)
    world.call({"op": "post", "text": "@a continue"}, "coord")
    assert wait_for(lambda: len(started_for(world, members["a"])) == 2)
    world.call({"op": "task_update", "id": "T1", "note": "Making progress"}, members["a"])
    clock += 599
    time.sleep(2.2)
    assert len([p for p in p1_view(ctx)["posts"] if "Possible stall" in p["text"]]) == 1
    clock += 2
    assert wait_for(lambda: len([p for p in p1_view(ctx)["posts"] if "Possible stall" in p["text"]]) == 2)


def test_worktree_inventory_cleanup_preserves_branch_and_refuses_dirty(load, world, swarm_mod, tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git = lambda *args: swarm_mod._git(repo, *args)
    git("init")
    git("config", "user.name", "Swarm Test")
    git("config", "user.email", "swarm-test@example.invalid")
    (repo / "tracked.txt").write_text("initial\n", encoding="utf8")
    git("add", "tracked.txt")
    git("commit", "-m", "initial")
    head = git("rev-parse", "HEAD")
    world.sessions["coord"]["workspace"] = str(repo)
    ctx = load()
    world.route("toggle", {"session_id": "coord", "enabled": True})
    rows = []
    for name in ("clean", "dirty"):
        member = world.call({"op": "add", "name": name, "role": name, "worktree": True}, "coord")["member"]
        rows.append(member)
    inventory = world.call({"op": "worktrees"}, "coord")["worktrees"]
    assert len(inventory) == 2 and all(row["ahead_commits"] == 0 and row["dirty"] is False for row in inventory)
    clean, dirty = rows
    tree = Path(clean["worktree"])
    (tree / "tracked.txt").write_text("deliverable\n", encoding="utf8")
    swarm_mod._git(tree, "commit", "-am", "deliver")
    delivered = swarm_mod._git(tree, "rev-parse", "HEAD")
    (Path(dirty["worktree"]) / "untracked.txt").write_text("keep\n", encoding="utf8")
    inventory = world.call({"op": "worktrees"}, "coord")["worktrees"]
    assert {r["name"]: (r["dirty"], r["ahead_commits"]) for r in inventory} == {
        "clean": (False, 1), "dirty": (True, 0)}
    result = world.call({"op": "remove", "name": "clean", "remove_worktree": True}, "coord")
    assert result["worktree_removed"] and not tree.exists()
    assert git("rev-parse", clean["branch"]) == delivered != head
    assert world.call({"op": "remove", "name": "clean", "remove_worktree": True}, "coord")["worktree_removed"]
    result = world.route("remove", {"session_id": "coord", "name": "dirty", "remove_worktree": True})[1]
    assert not result["worktree_removed"] and result["worktree_error"]
    assert (Path(dirty["worktree"]) / "untracked.txt").read_text("utf8") == "keep\n"
    assert git("rev-parse", dirty["branch"]) == head
    assert all(m["removed"] for m in p1_view(ctx)["members"])
    (Path(dirty["worktree"]) / "untracked.txt").unlink()
    assert world.call({"op": "remove", "name": "dirty", "remove_worktree": True}, "coord")["worktree_removed"]
    inventory = world.call({"op": "worktrees"}, "coord")["worktrees"]
    assert all(r["worktree_removed"] for r in inventory)


def test_legacy_swarm_loads_without_p1_fields_and_persists_new_context(load, world):
    ctx, members = p1_team(load, world)
    ctx.close()
    path = world.tmp_path / "swarm.json"
    data = json.loads(path.read_text("utf8"))
    saved = data["swarms"]["coord"]
    for key in ("tasks", "task_seq", "pins", "escalated_pairs", "progress_seq"):
        saved.pop(key, None)
    path.write_text(json.dumps(data), encoding="utf8")
    ctx = load()
    info = world.call({"op": "role"}, members["a"])
    assert info["role"] == "member" and info["pins"] == info["my_tasks"] == []
    assert world.call({"op": "task_list"}, "coord") == {"tasks": []}
    assert p1_view(ctx)["escalated"] == []
    assert world.call({"op": "task_create", "title": "First P1 task"}, "coord")["task"]["id"] == "T1"
    world.call({"op": "pin", "key": "goal", "content": "Ship safely"}, "coord")
    ctx.close()
    load()
    assert world.call({"op": "pins"}, "coord")["pins"][0]["content"] == "Ship safely"
    assert world.call({"op": "task_list"}, "coord")["tasks"][0]["title"] == "First P1 task"


def test_worker_task_tools_satisfy_member_sync_guard(load, world, worker_mod, monkeypatch):
    _, members = p1_team(load, world)
    expected = {"post", "task_create", "task_claim", "task_update", "task_review", "pin"}
    assert expected <= worker_mod.SYNC_OPS
    hooks = {}
    tools, _ = _worker(worker_mod, world, members["a"], monkeypatch, hooks=hooks)
    assert {"task_create", "task_list", "task_claim", "task_update", "task_review", "board_pin", "board_pins"} <= tools.keys()
    for tool, body in (("task_create", {"title": "Own work", "assignee": "a"}),
                       ("task_claim", {"id": "T1"}),
                       ("task_update", {"id": "T1", "evidence": "progress"}),
                       ("board_pin", {"key": "goal", "content": "Shared goal"})):
        hooks["ga.agent_before"]({"user_input": "[Swarm] Work on task"}, lambda data: data)
        outcome = tools[tool](None, body, None)
        assert not outcome.msg.startswith("[Error]"), outcome.msg
        assert tools["swarm_end_turn"](None, {}, None).next_prompt is None
    hooks["ga.agent_before"]({"user_input": "[Swarm] Read only"}, lambda data: data)
    tools["task_list"](None, {}, None)
    assert tools["swarm_end_turn"](None, {}, None).next_prompt


@pytest.fixture
def mixed_team(load, world):
    ctx = load()
    ctx.get("models").catalog = lambda: {"items": [{"name": "native", "key": "n1"}]}
    ctx.get("sessions").state_of = world.remembered.get
    bindings = {}

    def bind(sid, agent, model="", effort=""):
        if ctx.get("runs").active_for(sid):
            raise LookupError("session running")
        bindings[sid] = dict(enabled=bool(agent), agent=agent, model=model, effort=effort)

    ctx.services["acp.agents"] = {
        "list": lambda: [dict(id="agy", name="Antigravity", available=True, models=["gemini-4-neon"])],
        "bind": bind, "binding": bindings.get,
    }
    world.route("toggle", {"session_id": "coord", "enabled": True})
    return ctx, bindings


def test_p2_acp_catalog_and_optional_plugin(mixed_team, world):
    ctx, _ = mixed_team
    expected = [dict(model="acp:agy", name="Antigravity", available=True, models=["acp:agy:gemini-4-neon"])]
    assert world.route("models", {})[1]["acp_agents"] == expected
    assert world.call({"op": "models"}, "coord")["acp_agents"] == expected
    add = {"op": "add", "name": "dev", "role": "Developer"}
    with pytest.raises(ValueError, match="acp:agy:gemini-4-neon"):
        world.call(dict(add, model="acp:gemini-4-neon"), "coord")
    del ctx.services["acp.agents"]
    assert world.call({"op": "models"}, "coord")["acp_agents"] == []
    assert world.route("models", {})[1]["acp_agents"] == []
    with pytest.raises(ValueError, match="acp-agents"):
        world.call(dict(add, model="acp:agy"), "coord")
    assert world.call(dict(add, model="native"), "coord")["member"]["model"] == "native"


def test_p2_acp_binding_sync_deferred_and_unbind(mixed_team, world):
    ctx, bindings = mixed_team
    m = world.call(dict(op="add", name="dev", role="Builder", model="acp:agy", effort="high"), "coord")["member"]
    sid = m["session"]
    assert bindings[sid] == dict(enabled=True, agent="agy", model="", effort="high")
    assert world.remembered[sid] == dict(model=None, model_key=None, effort=None)
    bindings[sid].update(model="provider/model:tag", effort="low")
    row, = world.call({"op": "members"}, "coord")["members"]
    assert (row["model"], row["model_key"], row["effort"]) == ("acp:agy:provider/model:tag", None, "low")
    world.call(dict(op="post", text="@dev go"), "coord")
    assert wait_for(lambda: started_for(world, sid))
    edit = dict(op="set_model", name="dev", model="acp:agy:gemini-4-neon", effort="medium")
    result = world.call(edit, "coord")
    assert result["deferred"] and result["member"]["pending_settings"]["model"] == edit["model"]
    assert bindings[sid]["effort"] == "low"
    finish_run(ctx, world, sid, started_for(world, sid)[0][3])
    assert wait_for(lambda: bindings[sid]["model"] == "gemini-4-neon")
    assert bindings[sid]["effort"] == "medium"
    for native in ("native", ""):
        assert not world.call(edit, "coord")["deferred"]
        assert bindings[sid]["enabled"]
        result = world.call(dict(edit, model=native), "coord")
        assert not bindings[sid]["enabled"] and not result["deferred"]
        assert world.remembered[sid]["model"] == (native or None)


def test_p2_worker_bridge_and_playbooks(mixed_team, world, worker_mod, monkeypatch):
    ctx, bindings = mixed_team
    world.sessions["coord"]["workspace"] = str(world.tmp_path)

    def bridge(sid):
        services = {}
        _worker(worker_mod, world, sid, monkeypatch, services=services)
        return services["swarm.bridge"]

    plain = bridge("nobody")
    assert plain.role() is None and plain.tools() == [] and plain.prompt() == ""
    coord = bridge("coord")
    assert coord.role() == "coordinator"
    names = {t["function"]["name"] for t in coord.tools()}
    assert {"swarm_templates", "swarm_apply_template", "swarm_respawn_member"} <= names
    assert "swarm_end_turn" not in names and "swarm_end_turn" not in coord.prompt()
    templates = json.loads(coord.call("swarm_templates", {}))["templates"]
    assert {t["id"] for t in templates} >= {"delivery", "research", "debug"}
    assert world.route("templates", {})[1]["templates"] == templates
    delivery = next(t for t in templates if t["id"] == "delivery")
    role = next(m["role"] for m in delivery["members"] if m["name"] == "architect")
    args = dict(template="delivery", models={"dev": "acp:agy", role: "native"})
    result = json.loads(coord.call("swarm_apply_template", args))
    assert set(result["added"]) == {"architect", "dev", "reviewer", "integrator"}
    assert result["warnings"] and not result["skipped"]
    team = {m["name"]: m for m in world.call({"op": "members"}, "coord")["members"]}
    assert not team["dev"]["worktree"] and team["architect"]["model"] == "native"
    sid = team["dev"]["session"]
    assert bindings[sid]["agent"] == "agy"
    repeated = world.route("apply_template", dict(args, session_id="coord"))[1]
    assert repeated["added"] == [] and repeated["skipped"] == result["added"]
    pin, = world.call({"op": "pins"}, "coord")["pins"]
    assert pin["key"] == "playbook-delivery" and delivery["workflow"] in pin["content"]
    member = bridge(sid)
    assert member.role() == "member"
    assert "swarm_end_turn" not in member.prompt()
    assert "swarm_end_turn" not in {t["function"]["name"] for t in member.tools()}
    assert "[Error]" in member.call("swarm_respawn_member", {"name": "dev"})
    assert "[Error]" not in member.call("board_post", {"text": "progress"})
    assert json.loads(member.call("task_create", {"title": "Check result"}))["task"]["title"] == "Check result"
    assert delivery["workflow"] in member.prompt(full=False)
    assert len(member.prompt(full=False)) < len(member.prompt())
    replaced = json.loads(coord.call("swarm_respawn_member", {"name": "dev"}))["member"]
    assert replaced["session"] != sid and bindings[replaced["session"]] == bindings[sid]


def test_p2_respawn_worktree_tasks_and_first_wake(mixed_team, world, tmp_path, swarm_mod, worker_mod, monkeypatch):
    ctx, _ = mixed_team
    repo = tmp_path / "repo"
    repo.mkdir()
    swarm_mod._git(repo, "init")
    swarm_mod._git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                   "commit", "--allow-empty", "-m", "initial")
    world.sessions["coord"]["workspace"] = str(repo)
    old = world.call(dict(op="add", name="dev", role="Builder", groups=["team"], worktree=True,
                          model="native", effort="high"), "coord")["member"]
    sid = old["session"]
    world.call(dict(op="add", name="qa", role="Reviewer"), "coord")
    world.call(dict(op="post", text="obsolete discussion"), "coord")
    world.call(dict(op="task_create", title="Review code", assignee="dev", reviewer="qa"), "coord")
    assert wait_for(lambda: started_for(world, sid))
    body = dict(session_id="coord", name="dev", handoff="Follow decision A", brief="New brief")
    assert world.route("respawn", body)[0] == 409
    finish_run(ctx, world, sid, started_for(world, sid)[-1][3])
    tasks = world.call(dict(op="task_list"), "coord")["tasks"]
    status, data = world.route("respawn", body)
    assert status == 200, data
    row = data["member"]
    new = row["session"]
    assert new != sid and row["previous_sessions"] == [sid]
    assert row["runs"] == 0 and row["status"] == "idle" and not row["pending"]
    assert row["brief"] == "New brief"
    for key in ("name", "role", "groups", "branch", "worktree", "model", "model_key", "effort"):
        assert row[key] == old[key]
    for key in ("workspace", "title", "parent_id"):
        assert world.sessions[new][key] == world.sessions[sid][key]
    assert world.remembered[new] == world.remembered[sid]
    assert world.call(dict(op="task_list"), "coord")["tasks"] == tasks
    assert world.call(dict(op="role"), sid)["role"] == "none"
    saved = json.loads((world.tmp_path / "swarm.json").read_text(encoding="utf8"))["swarms"]["coord"]
    assert saved["members"]["dev"]["cursor"] == saved["seq"]
    services = {}
    _worker(worker_mod, world, new, monkeypatch, services=services)
    assert body["handoff"] in services["swarm.bridge"].prompt()
    world.call(dict(op="post", text="@dev continue"), "coord")
    assert wait_for(lambda: started_for(world, new))
    wake = started_for(world, new)[0][1]
    assert body["handoff"] in wake and "obsolete discussion" not in wake


def test_p2_respawn_rejects_invalid_and_preserves_roster_on_failure(mixed_team, world, monkeypatch):
    ctx, _ = mixed_team
    old = world.call(dict(op="add", name="dev", role="Builder", model="acp:agy:gemini-4-neon"), "coord")["member"]
    body = dict(op="respawn", name="dev", brief="Replacement")
    with pytest.raises(ValueError):
        world.call(dict(body, handoff="x" * 4001), "coord")
    with pytest.raises(ValueError):
        world.call(dict(body, name="coordinator"), "coord")

    def fail(*args, **kwargs):
        raise RuntimeError("simulated failure")

    for source, key in ((ctx.get("sessions"), "create"), (ctx.get("acp.agents"), "bind")):
        with monkeypatch.context() as patch:
            if isinstance(source, dict):
                patch.setitem(source, key, fail)
            else:
                patch.setattr(source, key, fail)
            with pytest.raises(RuntimeError, match="simulated failure"):
                world.call(body, "coord")
        assert world.call(dict(op="role"), old["session"])["role"] == "member"
        row, = world.call(dict(op="members"), "coord")["members"]
        assert row["session"] == old["session"] and not row.get("previous_sessions")
    world.call(dict(op="remove", name="dev"), "coord")
    with pytest.raises(ValueError, match="removed"):
        world.call(body, "coord")
