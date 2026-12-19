"""run-queue keeps a message's files while it waits for the running task (issue #15)."""
import importlib.util
import io
import threading
from pathlib import Path

import pytest

from ga_harness import uploads

MAIN = Path(__file__).resolve().parents[1] / "ga_harness" / "plugins" / "run-queue" / "main.py"


def _load():
    spec = importlib.util.spec_from_file_location("gah_run_queue_main_test", MAIN)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _Scope:
    def add(self, _item):
        pass


class _Frontend:
    def __init__(self):
        self.submits = []

    def submit(self, task, **kw):
        self.submits.append((task, kw))
        return 200, {"ok": True}

    def broadcast(self, *_a):
        pass

    def snapshot(self):
        return {}


class _Host:
    def __init__(self):
        self.frontend = _Frontend()
        self.routes = {}

    def register(self, _name, **kw):
        self.routes = kw["routes"]
        return object()


class _Runs:
    def __init__(self):
        self.active = {}
        self.pushed = []

    def active_for(self, sid):
        return self.active.get(sid)

    def register_worker_plugin(self, _name):
        return object()

    def push(self, run_id, kind, payload):
        self.pushed.append((run_id, kind, payload))
        return True


class _Sessions:
    def __init__(self, path):
        self.path = path


class _Ctx:
    def __init__(self, tmp):
        self.host, self.runs = _Host(), _Runs()
        self.values = {"web.host": self.host, "runs": self.runs, "sessions": _Sessions(tmp / "sessions.db")}
        self.hooks = {}
        self.scope = _Scope()

    def get(self, key):
        return self.values.get(key)

    def provide(self, key, value):
        self.values[key] = value

    def on(self, name, fn):
        self.hooks[name] = fn

    def call(self, route, body):
        return self.host.routes[("POST", route)]({"body": body})


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(uploads, "ROOT", tmp_path / "uploads")
    mod = _load()
    ctx = _Ctx(tmp_path)
    mod.apply(ctx, {})
    return mod, ctx, tmp_path


def _upload(name, data=b"\x89PNG\r\n\x1a\nxx", mime="image/png"):
    return uploads.save(io.BytesIO(data), len(data), name, mime)


def _drain(ctx, sid):
    run = ctx.runs.active.pop(sid, None) or {}
    ctx.hooks["run.finished"]({"session_id": sid, "run": {**run, "status": "done"}})
    for t in threading.enumerate():
        if t.name == "run-queue-drain":
            t.join(5)


def test_queued_message_keeps_files_and_sends_them_after_run(env):
    _mod, ctx, _tmp = env
    sid = "s1"
    ctx.runs.active[sid] = {"id": "r1"}
    shot = _upload("shot.png")
    code, reply = ctx.call("add", {"session_id": sid, "text": "看图", "attachments": [shot]})
    assert code == 200 and "item" in reply and not reply.get("steered")
    snap = ctx.hooks["web.snapshot"]({"session_id": sid})
    assert snap["queue"][0]["attachments"] == [{"name": "shot.png", "image": True}]
    assert ctx.host.frontend.submits == []

    _drain(ctx, sid)
    (task, kw), = ctx.host.frontend.submits
    assert task == "看图"
    sent = uploads.resolve(kw["attachments"])  # what the run will resolve again
    assert [a["name"] for a in sent] == ["shot.png"] and Path(sent[0]["path"]).is_file()
    assert ctx.hooks["web.snapshot"]({"session_id": sid})["queue"] == []


def test_files_only_message_can_queue(env):
    _mod, ctx, _tmp = env
    ctx.runs.active["s1"] = {"id": "r1"}
    doc = _upload("a.txt", b"hello", "text/plain")
    code, _ = ctx.call("add", {"session_id": "s1", "text": "", "attachments": [doc]})
    assert code == 200
    item = ctx.hooks["web.snapshot"]({"session_id": "s1"})["queue"][0]
    assert item["text"] == "" and item["attachments"] == [{"name": "a.txt", "image": False}]
    # Text-only messages still need text.
    code, _ = ctx.call("add", {"session_id": "s1", "text": ""})
    assert code == 400


def test_unknown_attachment_is_rejected(env):
    _mod, ctx, _tmp = env
    ctx.runs.active["s1"] = {"id": "r1"}
    code, reply = ctx.call("add", {"session_id": "s1", "text": "x",
                                   "attachments": [{"url": "/api/upload/20260101/" + "0" * 32 + "_x.png"}]})
    assert code == 400 and "attachment" in reply["error"]


def test_message_with_files_can_be_steered_and_carries_payload(env):
    _mod, ctx, _tmp = env
    ctx.runs.active["s1"] = {"id": "r1"}
    shot = _upload("p.png")
    code, reply = ctx.call("add", {"session_id": "s1", "text": "x", "attachments": [shot]})
    item_id = reply["item"]["id"]
    code, reply = ctx.call("steer", {"session_id": "s1", "id": item_id})
    assert code == 200 and len(ctx.runs.pushed) == 1
    run_id, topic, payload = ctx.runs.pushed[0]
    assert run_id == "r1" and topic == "steer" and payload["text"] == "x"
    assert "p.png" in payload["prompt"] and len(payload["images"]) == 1
    assert payload["attachments"][0]["url"] == shot["url"]
    # Auto-steer (manager/swarm/conductor) steers messages with images/files immediately too.
    ctx.values["global_manager.is_manager"] = lambda sid: True
    qshot = _upload("q.png")
    code, reply = ctx.call("add", {"session_id": "s1", "text": "y", "attachments": [qshot]})
    assert code == 200 and reply.get("steered") is True and len(ctx.runs.pushed) == 2
    assert "q.png" in ctx.runs.pushed[1][2]["prompt"] and len(ctx.runs.pushed[1][2]["images"]) == 1
    code, reply = ctx.call("add", {"session_id": "s1", "text": "plain"})
    assert reply.get("steered") and len(ctx.runs.pushed) == 3


def test_files_survive_restart_and_old_db_migrates(env):
    mod, ctx, tmp = env
    ctx.runs.active["s1"] = {"id": "r1"}
    ctx.call("add", {"session_id": "s1", "text": "later", "attachments": [_upload("r.png")]})
    again = _Ctx(tmp)
    mod.apply(again, {})
    item = again.hooks["web.snapshot"]({"session_id": "s1"})["queue"][0]
    assert item["text"] == "later" and item["attachments"][0]["name"] == "r.png"

    import sqlite3
    old = tmp / "old" / "run-queue.db"
    old.parent.mkdir()
    with sqlite3.connect(old) as db:
        db.execute("CREATE TABLE queue(id TEXT PRIMARY KEY, session_id TEXT NOT NULL, "
                   "pos INTEGER NOT NULL, text TEXT NOT NULL, created REAL NOT NULL)")
        db.execute("INSERT INTO queue VALUES('a', 's', 0, 'hi', 1.0)")
    store = mod.Store(old)
    assert store.load() == {"s": [{"id": "a", "text": "hi", "state": "queued", "created": 1.0}]}


def test_send_after_stop_carries_files(env):
    _mod, ctx, _tmp = env
    ctx.runs.active["s1"] = {"id": "r1"}
    _code, reply = ctx.call("add", {"session_id": "s1", "text": "go", "attachments": [_upload("s.png")]})
    ctx.runs.active.pop("s1")
    ctx.hooks["run.finished"]({"session_id": "s1", "run": {"status": "aborted"}})
    for t in threading.enumerate():
        if t.name == "run-queue-drain":
            t.join(5)
    assert ctx.host.frontend.submits == []
    code, _ = ctx.call("send", {"session_id": "s1", "id": reply["item"]["id"]})
    assert code == 200
    (task, kw), = ctx.host.frontend.submits
    assert task == "go" and kw["attachments"][0]["name"] == "s.png"


@pytest.mark.parametrize("mode", ["swarm.mode", "ga-live.mode"])
def test_long_running_chat_auto_steers_plain_messages(env, mode):
    from types import SimpleNamespace

    _mod, ctx, _tmp = env
    ctx.runs.active["s1"] = {"id": "r1"}
    ctx.runs.active["s2"] = {"id": "r2"}
    ctx.values[mode] = SimpleNamespace(enabled=lambda sid: sid == "s1")

    # Plain messages go straight to the running chat.
    code, reply = ctx.call("add", {"session_id": "s1", "text": "知道了吗"})
    assert code == 200 and reply.get("steered") is True
    assert len(ctx.runs.pushed) == 1 and ctx.runs.pushed[0][0] == "r1"
    snap = ctx.hooks["web.snapshot"]({"session_id": "s1"})
    assert snap["queue"][0]["state"] == "steering"

    # Swarm auto-steers image+text messages immediately with prompt/images; GA Live keeps attachments queued.
    code, reply = ctx.call("add", {"session_id": "s1", "text": "看图", "attachments": [_upload("x.png")]})
    assert code == 200
    if mode == "swarm.mode":
        assert reply.get("steered") is True and len(ctx.runs.pushed) == 2
        assert "x.png" in ctx.runs.pushed[1][2]["prompt"] and len(ctx.runs.pushed[1][2]["images"]) == 1
    else:
        assert not reply.get("steered") and len(ctx.runs.pushed) == 1

    # Ordinary sessions still queue plain messages.
    code, reply = ctx.call("add", {"session_id": "s2", "text": "普通排队"})
    assert code == 200 and not reply.get("steered")
    assert ctx.hooks["web.snapshot"]({"session_id": "s2"})["queue"][0]["state"] == "queued"


def test_live_text_requires_same_active_run_and_never_falls_back(env):
    from types import SimpleNamespace

    _, ctx, _ = env
    ctx.runs.active["s"] = {"id": "r"}
    msg = {"session_id": "s", "run_id": "r", "text": "只在当前任务执行"}
    snapshot = ctx.hooks["web.snapshot"]
    assert snapshot({"session_id": "s"})["queue_live_enabled"] is False
    assert ctx.call("live", msg)[0] == 409
    ctx.values["ga-live.mode"] = SimpleNamespace(enabled=lambda sid: sid == "s")
    assert snapshot({"session_id": "s"})["queue_live_enabled"] is True
    assert ctx.call("live", {**msg, "attachments": [_upload("test.png")]})[0] == 400
    ctx.runs.active["s"] = {"id": "new"}
    assert ctx.call("live", msg)[0] == 409
    assert not ctx.runs.pushed
    ctx.runs.push = lambda *args: False
    assert ctx.call("live", {**msg, "run_id": "new"})[0] == 409
    _drain(ctx, "s")
    assert ctx.call("live", msg)[0] == 409
    assert not snapshot({"session_id": "s"})["queue"] and not ctx.host.frontend.submits


def test_live_receipts_never_drain_or_persist_as_new_tasks(env):
    from types import SimpleNamespace

    mod, ctx, tmp = env
    ctx.values["ga-live.mode"] = SimpleNamespace(enabled=lambda sid: True)
    ctx.runs.active["s"] = {"id": "r"}
    ids = []
    for text in ("一", "二", "三"):
        code, reply = ctx.call("live", {"session_id": "s", "run_id": "r", "text": text})
        assert code == 200 and reply["steered"]
        ids.append(reply["item"]["id"])
    assert ctx.runs.pushed == [("r", "steer", {"id": uid, "text": text}) for uid, text in zip(ids, "一二三")]
    assert ctx.values["run_queue.peek"]("s") is None
    reloaded = _Ctx(tmp)
    mod.apply(reloaded, {})
    assert not reloaded.hooks["web.snapshot"]({"session_id": "s"})["queue"]
    for event, uid in zip(("applied", "unused"), ids):
        ctx.hooks["run.event"]({"name": "plugin.steer." + event, "session_id": "s", "data": {"ids": [uid]}})
    snapshot = ctx.hooks["web.snapshot"]
    assert [i["state"] for i in snapshot({"session_id": "s"})["queue"]] == ["unused", "steering"]
    assert ctx.call("remove", {"session_id": "s", "id": ids[1]})[0] == 200
    _drain(ctx, "s")
    assert snapshot({"session_id": "s"})["queue"] == [{"id": ids[2], "state": "unused", "text": "三"}]
    assert not ctx.host.frontend.submits
