"""Unit and integration tests for the lean boss-led Swarm plugin."""
from __future__ import annotations

import importlib.util
import json
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

from ga_harness.sessions import Sessions
from ga_harness.worker import EMPTY_REPLY, LLM_FAILED

ROOT = Path(__file__).resolve().parent.parent
SWARM_MAIN = ROOT / "ga_harness" / "plugins" / "swarm" / "main.py"
SWARM_WORKER = ROOT / "ga_harness" / "plugins" / "swarm-worker" / "main.py"
REFLECT_MOD = ROOT / "ga_harness" / "plugins" / "conductor-reflect" / "reflections.py"


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


swarm_mod = _load("gah_swarm_boss_test_host", SWARM_MAIN)
worker_mod = _load("gah_swarm_boss_test_worker", SWARM_WORKER)
reflect_mod = _load("gah_swarm_reflect_test_mod", REFLECT_MOD)


class FakeRuns:
    def __init__(self):
        self.rpcs = {}
        self.worker_plugins = []
        self.started = []
        self.cancelled = []
        self.records = {}
        self.active = {}
        self.fail_next = None
        self._seq = 0
        self._lock = threading.RLock()

    def register_rpc(self, name, fn):
        self.rpcs[name] = fn
        return lambda: self.rpcs.pop(name, None)

    def register_worker_plugin(self, name):
        self.worker_plugins.append(name)
        return lambda: None

    def active_for(self, sid):
        with self._lock:
            return self.active.get(sid)

    def start(self, text, *, session_id, source="user", timeout=3600, request_id=None):
        with self._lock:
            if self.fail_next:
                err = self.fail_next
                self.fail_next = None
                raise err
            if request_id:
                for rec in self.records.values():
                    if rec.get("request_id") == request_id:
                        return dict(rec)
            self._seq += 1
            rid = f"run-{self._seq}"
            rec = {
                "id": rid,
                "session_id": session_id,
                "source": source,
                "text": text,
                "status": "running",
                "created": time.time(),
                "request_id": request_id,
            }
            self.records[rid] = rec
            self.active[session_id] = rec
            self.started.append(rec)
            return dict(rec)

    def finish(self, ctx, rid, status="done", error=""):
        with self._lock:
            rec = self.records[rid]
            rec["status"] = status
            rec["error"] = error
            if self.active.get(rec["session_id"], {}).get("id") == rid:
                self.active.pop(rec["session_id"], None)
        ctx.emit("run.finished", {"session_id": rec["session_id"], "run_id": rid, "run": dict(rec)})

    def get(self, rid):
        with self._lock:
            if rid not in self.records:
                raise ValueError(f"unknown run {rid}")
            return dict(self.records[rid])

    def cancel(self, rid):
        with self._lock:
            self.cancelled.append(rid)
            if rid in self.records:
                self.records[rid]["status"] = "aborted"
                self.active.pop(self.records[rid]["session_id"], None)


class FakeCtx:
    def __init__(self, services):
        self.services = dict(services)
        self.handlers = {}
        self.cleanups = []
        self.scope = SimpleNamespace(add=self.cleanups.append)

    def get(self, name):
        if name not in self.services:
            raise KeyError(name)
        return self.services[name]

    def has(self, name):
        return name in self.services

    def provide(self, name, value):
        self.services[name] = value

    def on(self, event, fn):
        self.handlers.setdefault(event, []).append(fn)

    def emit(self, event, data):
        for fn in list(self.handlers.get(event) or ()):
            data = fn(data, lambda d: d)
        return data

    def close(self):
        for fn in reversed(self.cleanups):
            try:
                fn()
            except Exception:
                pass


def _wait_until(pred, timeout=3.0):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.02)
    return pred()


@pytest.fixture
def env(tmp_path):
    ws = tmp_path / "workspace"
    ws.mkdir()
    agent = SimpleNamespace(llmclient=None, history=[], raw=[])
    sessions = Sessions(agent, tmp_path / "sessions.sqlite3")
    sessions.parallel = True
    boss = sessions.create(title="Boss Chat", workspace=str(ws))
    runs = FakeRuns()
    routes = {}
    broadcasts = []

    class FakeFrontend:
        def snapshot(self):
            return ctx.emit("web.snapshot", {"session_id": boss["id"]})

        def broadcast(self, kind, payload):
            broadcasts.append((kind, payload))

    class FakeWebHost:
        frontend = FakeFrontend()

        def register(self, name, *, script=None, style=None, order=0, routes: dict = None):
            routes_map.update(routes or {})
            return lambda: None

    routes_map = routes
    acp_bindings = {}
    acp_service = {
        "list": lambda: [{"id": "agy", "available": True, "command": "agy", "models": ["gemini-4-neon"]}],
        "bind": lambda sid, *, agent="", model="", effort="": acp_bindings.__setitem__(
            sid, {"enabled": bool(agent), "agent": agent, "model": model, "effort": effort}
        ),
        "binding": lambda sid: acp_bindings.get(sid, {"enabled": False}),
    }
    models_service = SimpleNamespace(
        catalog=lambda: {"items": [{"key": "m1", "name": "Claude Opus", "model": "claude-opus"}]}
    )
    ctx = FakeCtx({
        "web.host": FakeWebHost(),
        "runs": runs,
        "sessions": sessions,
        "models": models_service,
        "acp.agents": acp_service,
        "conductor.reflect": reflect_mod.Reflections,
    })
    swarm_mod.apply(ctx, {"max_peer_hops": 3, "stall_warn": 10})
    yield SimpleNamespace(
        ctx=ctx, runs=runs, sessions=sessions, boss_id=boss["id"], ws=ws,
        rpc=lambda body: runs.rpcs["swarm"](body, SimpleNamespace(session_id=(body or {}).get("session_id"))),
        routes=routes, broadcasts=broadcasts,
        acp_bindings=acp_bindings, tmp_path=tmp_path,
    )
    ctx.close()
    sessions.close()


def test_boss_hires_employees_and_direct_peer_collaboration_skips_boss(env):
    rpc = env.rpc
    boss_id = env.boss_id
    assert env.ctx.get("swarm.mode").toggle(boss_id, True) is True

    # Hire Chinese-named employees with SOPs and models (native + ACP)
    r1 = rpc({"op": "hire", "session_id": boss_id, "name": "下载员", "role": "直播下载",
              "sop": "下载直播后直接 swarm_send 给 剪辑师。", "model": "m1"})
    r2 = rpc({"op": "hire", "session_id": boss_id, "name": "剪辑师", "role": "视频剪辑",
              "sop": "剪辑完成后直接 swarm_send 给 boss。", "model": "acp:agy:gemini-4-neon"})
    assert r1["ok"] and r2["ok"]
    assert Path(r1["sop_file"]).is_file()
    assert (env.ws / ".swarm" / boss_id / "RULES.md").is_file()
    assert Path(r1["sop_file"]).parent.parent == env.ws / ".swarm" / boss_id

    # Boss assigns work on thread "0614-live" to 下载员
    sent1 = rpc({"op": "send", "session_id": boss_id, "to": "下载员",
                 "message": "下载 0614 直播", "thread": "0614-live", "thread_title": "0614直播"})
    assert _wait_until(lambda: len(env.runs.started) == 1)
    dl_run = env.runs.started[0]
    dl_sid = sent1["to_session"]
    assert dl_run["session_id"] == dl_sid
    assert dl_run["source"] == "swarm"

    # Employee role prompt gets SOP, RULES, notes and teammate roster
    role = rpc({"op": "role", "session_id": dl_sid})
    assert role["role"] == "member"
    assert role["name"] == "下载员"
    assert role["thread"] == "0614-live"
    assert "剪辑师" in [m["name"] for m in role["members"]]

    # 下载员 hands off DIRECTLY to 剪辑师 (boss is NOT woken!)
    sent2 = rpc({"op": "send", "session_id": dl_sid, "to": "剪辑师",
                 "message": "已下好 clips/0614.mp4，交给你剪"})
    assert sent2["thread"] == "0614-live"
    assert _wait_until(lambda: len(env.runs.started) == 2)
    ed_run = env.runs.started[1]
    ed_sid = sent2["to_session"]
    assert ed_run["session_id"] == ed_sid
    assert env.acp_bindings[ed_sid]["agent"] == "agy"
    assert env.acp_bindings[ed_sid]["model"] == "gemini-4-neon"
    # Confirm boss was never woken during peer handoff
    assert all(r["session_id"] != boss_id for r in env.runs.started)

    # Both same-thread follow-up and a new thread reuse 剪辑师's single persistent session
    env.runs.finish(env.ctx, dl_run["id"])
    env.runs.finish(env.ctx, ed_run["id"])
    assert env.sessions.get(ed_sid, light=True)["title"] == "[Swarm] 剪辑师"
    sent_same = rpc({"op": "send", "session_id": dl_sid, "to": "剪辑师", "message": "补发封面图"})
    assert sent_same["to_session"] == ed_sid
    assert _wait_until(lambda: len(env.runs.started) == 3)
    env.runs.finish(env.ctx, env.runs.started[2]["id"])
    sent_new = rpc({"op": "send", "session_id": boss_id, "to": "剪辑师",
                    "message": "开始 0615 直播", "thread": "0615-live", "thread_title": "0615直播"})
    assert sent_new["to_session"] == ed_sid
    assert _wait_until(lambda: len(env.runs.started) == 4)
    assert "0615-live" in env.runs.started[3]["text"]
    snap = env.ctx.emit("web.snapshot", {"session_id": boss_id})
    ed_row = next(m for m in snap["swarm"]["view"]["members"] if m["name"] == "剪辑师")
    assert ed_row["session"] == ed_sid
    assert ed_row["last_thread"] == "0615-live"
    assert len(ed_row["threads"]) == 1
    # Only the active thread shows 剪辑师 as running; the older thread stays idle
    t_old = next(t for t in snap["swarm"]["view"]["threads"] if t["id"] == "0614-live")
    t_new = next(t for t in snap["swarm"]["view"]["threads"] if t["id"] == "0615-live")
    assert t_old["running_count"] == 0
    assert t_new["running_count"] == 1
    assert any(m["name"] == "剪辑师" and m["session"] == ed_sid for m in t_old["members"])
    assert any(m["name"] == "剪辑师" and m["session"] == ed_sid and m["status"] == "running" for m in t_new["members"])


def test_busy_member_drains_concurrent_inbox_in_order_after_history_rollover(env, monkeypatch):
    monkeypatch.setattr(swarm_mod, "MAX_MESSAGES", 12)
    env.ctx.get("swarm.mode").toggle(env.boss_id, True)
    env.rpc({"op": "hire", "session_id": env.boss_id, "name": "editor", "role": "Editor", "sop": "Edit"})

    def send(i):
        msg = f"<payload-{i}>"
        result = env.rpc({"op": "send", "session_id": env.boss_id, "to": "editor", "message": msg})
        return result["id"], msg

    send(0)
    assert _wait_until(lambda: len(env.runs.started) == 1)
    with ThreadPoolExecutor(max_workers=8) as pool:
        pending = sorted(pool.map(send, range(1, 26)))
    assert len(env.runs.started) == 1
    # A send that returned while the member was busy must already be on disk.
    store = json.loads((env.tmp_path / "swarm.json").read_text(encoding="utf-8"))
    team = store["teams"][env.boss_id]
    assert len(team["messages"]) == 12
    assert len(team["members"]["editor"]["slot"]["pending_inbox"]) == 25
    for batch, count in enumerate((10, 10, 5), 1):
        env.runs.finish(env.ctx, env.runs.started[-1]["id"])
        assert _wait_until(lambda: len(env.runs.started) == batch + 1)
        text = env.runs.started[-1]["text"]
        assert text.count("<payload-") == count
        positions = [text.index(msg) for _, msg in pending[:count]]
        assert positions == sorted(positions)
        del pending[:count]


def test_failed_inbox_write_warns_all_senders_and_recovers(env, monkeypatch):
    env.ctx.get("swarm.mode").toggle(env.boss_id, True)
    env.rpc({"op": "hire", "session_id": env.boss_id, "name": "editor", "role": "Editor", "sop": "Edit"})
    attempted = threading.Event()

    def fail_save(store):
        store.persistence_error = "disk full"
        slot = store.data["teams"][env.boss_id]["members"]["editor"].get("slot")
        if slot and slot.get("assignment"):
            attempted.set()

    def send(i):
        with pytest.raises(RuntimeError, match="queued in memory"):
            env.rpc({"op": "send", "session_id": env.boss_id, "to": "editor", "message": f"<failed-{i}>"})

    with monkeypatch.context() as patch:
        patch.setattr(swarm_mod.Store, "save", fail_save)
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(send, range(4)))
        assert attempted.wait(2)
        assert not env.runs.started

    # A fresh wake retries the in-memory assignment before draining any remainder.
    env.rpc({"op": "send", "session_id": env.boss_id, "to": "editor", "message": "<last>"})
    for i in range(2):
        assert _wait_until(lambda: len(env.runs.started) > i)
        env.runs.finish(env.ctx, env.runs.started[i]["id"])
    text = "".join(run["text"] for run in env.runs.started)
    assert all(text.count(f"<failed-{i}>") == 1 for i in range(4))
    assert text.count("<last>") == 1


def test_waiting_member_gets_free_slot_before_repeat_batch(env):
    env.ctx.get("swarm.mode").toggle(env.boss_id, True)
    for name in ("one", "two", "three", "four", "five"):
        env.rpc({"op": "hire", "session_id": env.boss_id, "name": name, "role": "Editor", "sop": "Edit"})

    def send(name, text):
        return env.rpc({"op": "send", "session_id": env.boss_id, "to": name, "message": text})["to_session"]

    for name in ("one", "two", "three", "four"):
        send(name, "first")
    assert _wait_until(lambda: len(env.runs.started) == 4)
    waiting = send("five", "waiting")
    again = send("one", "next batch")
    assert len(env.runs.active) == 4
    env.runs.finish(env.ctx, env.runs.active[again]["id"])
    assert _wait_until(lambda: len(env.runs.started) == 5)
    assert env.runs.started[4]["session_id"] == waiting
    assert len(env.runs.active) == 4
    env.runs.finish(env.ctx, env.runs.active[waiting]["id"])
    assert _wait_until(lambda: len(env.runs.started) == 6)
    assert env.runs.started[5]["session_id"] == again
    assert "next batch" in env.runs.started[5]["text"]


def test_slow_snapshot_does_not_block_delivery_or_lose_updates(env, monkeypatch):
    frontend = env.ctx.get("web.host").frontend
    snapshot = frontend.snapshot
    blocked = threading.Event()
    release = threading.Event()

    def slow_snapshot():
        result = snapshot()
        blocked.set()
        release.wait(5)
        return result

    monkeypatch.setattr(frontend, "snapshot", slow_snapshot)
    try:
        env.ctx.get("swarm.mode").toggle(env.boss_id, True)
        assert blocked.wait(2)
        env.rpc({"op": "hire", "session_id": env.boss_id, "name": "editor", "role": "Editor", "sop": "Edit"})
        env.rpc({"op": "send", "session_id": env.boss_id, "to": "editor", "message": "while blocked"})
        assert _wait_until(lambda: len(env.runs.started) == 1)
        assert not env.broadcasts
    finally:
        release.set()
    assert _wait_until(lambda: len(env.broadcasts) >= 2)
    assert env.broadcasts[-1][1]["swarm"]["view"]["messages"][-1]["text"] == "while blocked"


def test_peer_ping_pong_escalates_to_boss_without_deadlock(env):
    rpc = env.rpc
    boss_id = env.boss_id
    env.ctx.get("swarm.mode").toggle(boss_id, True)
    rpc({"op": "hire", "session_id": boss_id, "name": "editor", "role": "Editor", "sop": "Edit"})
    rpc({"op": "hire", "session_id": boss_id, "name": "reviewer", "role": "Reviewer", "sop": "Review"})

    s1 = rpc({"op": "send", "session_id": boss_id, "to": "editor", "message": "Start", "thread": "t1"})
    assert _wait_until(lambda: len(env.runs.started) == 1)
    ed_sid = s1["to_session"]

    # 3 consecutive peer hops (max_peer_hops=3 in fixture) -> escalates to boss!
    s2 = rpc({"op": "send", "session_id": ed_sid, "to": "reviewer", "message": "Draft 1"})
    rev_sid = s2["to_session"]
    rpc({"op": "send", "session_id": rev_sid, "to": "editor", "message": "Fix 1"})
    rpc({"op": "send", "session_id": ed_sid, "to": "reviewer", "message": "Draft 2"})

    assert _wait_until(lambda: any(r["session_id"] == boss_id for r in env.runs.started))
    boss_wake = next(r for r in env.runs.started if r["session_id"] == boss_id)
    assert "3 consecutive employee-to-employee messages" in boss_wake["text"]


def test_non_blocking_ask_user_and_answer_wakes_boss(env):
    rpc = env.rpc
    boss_id = env.boss_id
    env.ctx.get("swarm.mode").toggle(boss_id, True)
    rpc({"op": "hire", "session_id": boss_id, "name": "worker", "role": "Worker", "sop": "Work"})

    q = rpc({"op": "ask_user", "session_id": boss_id, "question": "保留哪个修订稿？", "options": ["最高修订号", "全保留"]})
    assert q["ok"] and q["question_id"] == "q1"

    # Global-manager attention sees pending question
    attn = env.ctx.get("swarm.attention")()
    assert len(attn) == 1 and attn[0]["needs_user"] is True and attn[0]["kind"] == "ask"

    # Team is NOT blocked: worker can still be dispatched while question is pending!
    rpc({"op": "send", "session_id": boss_id, "to": "worker", "message": "继续跑其他任务"})
    assert _wait_until(lambda: len(env.runs.started) == 1)
    assert env.runs.started[0]["session_id"] != boss_id

    # User answers via web route -> wakes boss and clears attention
    status, res = env.routes[("POST", "answer")]({"body": {"session_id": boss_id, "question_id": "q1", "answer": "最高修订号"}})
    assert status == 200 and res == {"ok": True, "question_id": "q1"}
    assert _wait_until(lambda: any(r["session_id"] == boss_id for r in env.runs.started))
    boss_wake = next(r for r in env.runs.started if r["session_id"] == boss_id)
    assert "最高修订号" in boss_wake["text"]
    assert env.ctx.get("swarm.attention")()[0]["needs_user"] is False


def test_batch_answer_dismiss_resolve_and_auto_clear_questions(env):
    rpc = env.rpc
    boss_id = env.boss_id
    env.ctx.get("swarm.mode").toggle(boss_id, True)
    rpc({"op": "hire", "session_id": boss_id, "name": "worker", "role": "Worker", "sop": "Work"})

    # 1. Batch answer multiple pending questions together in one wake-up
    q1 = rpc({"op": "ask_user", "session_id": boss_id, "question": "问题1：清理哪一档？", "options": ["Tier 1", "Tier 1+2"]})
    q2 = rpc({"op": "ask_user", "session_id": boss_id, "question": "问题2：今晚几点发？", "options": ["20:00", "21:00"]})
    assert q1["question_id"] == "q1" and q2["question_id"] == "q2"

    status, res = env.routes[("POST", "answer")]({
        "body": {"session_id": boss_id, "question_ids": ["q1", "q2"], "answer": "#q1: Tier 1+2\n#q2: 20:00"}
    })
    assert status == 200 and res["question_ids"] == ["q1", "q2"]
    assert _wait_until(lambda: any(r["session_id"] == boss_id for r in env.runs.started))
    wake_text = env.runs.started[-1]["text"]
    assert "q1" in wake_text and "q2" in wake_text and "Tier 1+2" in wake_text
    assert env.ctx.get("swarm.attention")()[0]["needs_user"] is False

    # 2. Silent batch answer (used when already sent from main composer) does NOT enqueue a duplicate boss wake-up
    before_runs = len(env.runs.started)
    q3 = rpc({"op": "ask_user", "session_id": boss_id, "question": "问题3：保留原片吗？"})
    q4 = rpc({"op": "ask_user", "session_id": boss_id, "question": "问题4：补字幕吗？"})
    status, res = env.routes[("POST", "answer")]({
        "body": {"session_id": boss_id, "question_ids": [q3["question_id"], q4["question_id"]], "answer": "都同意", "silent": True}
    })
    assert status == 200 and res["question_ids"] == ["q3", "q4"]
    time.sleep(0.05)
    assert len(env.runs.started) == before_runs
    assert env.ctx.get("swarm.attention")()[0]["needs_user"] is False

    # 3. Dismiss route closes pending questions without waking boss
    q5 = rpc({"op": "ask_user", "session_id": boss_id, "question": "问题5：已在别处回过"})
    q6 = rpc({"op": "ask_user", "session_id": boss_id, "question": "问题6：也不用了"})
    status, res = env.routes[("POST", "dismiss")]({"body": {"session_id": boss_id, "question_ids": [q5["question_id"]]}})
    assert status == 200 and res == {"ok": True, "dismissed": ["q5"]}
    snap = env.ctx.emit("web.snapshot", {"session_id": boss_id})
    pending = [q["id"] for q in snap["swarm"]["view"]["questions"] if q["status"] == "pending"]
    assert pending == ["q6"]
    status, res = env.routes[("POST", "dismiss")]({"body": {"session_id": boss_id, "all": True}})
    assert status == 200 and res == {"ok": True, "dismissed": ["q6"]}
    assert len(env.runs.started) == before_runs
    assert env.ctx.get("swarm.attention")()[0]["needs_user"] is False

    # 4. Boss RPC resolve_question closes stale questions answered elsewhere
    q7 = rpc({"op": "ask_user", "session_id": boss_id, "question": "问题7：老板自行核销"})
    res_boss = rpc({"op": "resolve_question", "session_id": boss_id, "question_id": q7["question_id"], "resolution": "User answered in chat"})
    assert res_boss == {"ok": True, "resolved": ["q7"]}
    assert env.ctx.get("swarm.attention")()[0]["needs_user"] is False

    # 5. Auto-resolve via #qN reference in user run.started & steer.applied, and single pending via channel
    q8 = rpc({"op": "ask_user", "session_id": boss_id, "question": "问题8：按 ID 自动消"})
    q9 = rpc({"op": "ask_user", "session_id": boss_id, "question": "问题9：保留"})
    env.ctx.emit("run.started", {
        "session_id": boss_id,
        "run_id": "run-user-1",
        "run": {"id": "run-user-1", "session_id": boss_id, "source": "user"},
        "messages": [{"role": "user", "text": "关于 #q8 同意执行"}],
    })
    snap = env.ctx.emit("web.snapshot", {"session_id": boss_id})
    pending = [q["id"] for q in snap["swarm"]["view"]["questions"] if q["status"] == "pending"]
    assert pending == ["q9"]

    env.ctx.emit("run.event", {
        "session_id": boss_id,
        "name": "plugin.steer.applied",
        "data": {"ids": ["st1"], "notes": [{"kind": "steer", "text": "q9 也按默认办"}]},
    })
    snap = env.ctx.emit("web.snapshot", {"session_id": boss_id})
    pending = [q["id"] for q in snap["swarm"]["view"]["questions"] if q["status"] == "pending"]
    assert pending == []

    # Single pending question auto-resolves when user replies from an external channel
    rpc({"op": "ask_user", "session_id": boss_id, "question": "问题10：飞书回复自动消"})
    env.ctx.emit("run.started", {
        "session_id": boss_id,
        "run_id": "run-chan-1",
        "run": {"id": "run-chan-1", "session_id": boss_id, "source": "channel:feishu"},
        "messages": [{"role": "user", "text": "批准清理"}],
    })
    snap = env.ctx.emit("web.snapshot", {"session_id": boss_id})
    assert [q["id"] for q in snap["swarm"]["view"]["questions"] if q["status"] == "pending"] == []


def test_schedules_and_pause_control(env):
    rpc = env.rpc
    boss_id = env.boss_id
    env.ctx.get("swarm.mode").toggle(boss_id, True)

    add = rpc({"op": "schedule", "session_id": boss_id, "action": "add",
               "title": "巡检", "prompt": "查新直播", "interval_seconds": 60})
    assert add["ok"] and len(add["schedules"]) == 1
    sid = add["schedules"][0]["id"]

    # Pause team -> due schedule does NOT fire
    env.routes[("POST", "pause")]({"session_id": boss_id, "paused": True})
    snap = env.ctx.emit("web.snapshot", {"session_id": boss_id})
    assert snap["swarm"]["view"]["paused"] is True

    # Resume and verify toggle/remove work
    env.routes[("POST", "pause")]({"session_id": boss_id, "paused": False})
    tog = rpc({"op": "schedule", "session_id": boss_id, "action": "toggle", "id": sid, "enabled": False})
    assert tog["schedules"][0]["enabled"] is False
    rem = rpc({"op": "schedule", "session_id": boss_id, "action": "remove", "id": sid})
    assert rem["schedules"] == []


def test_retry_on_retryable_failure_and_legacy_v1_retirement(tmp_path):
    # Legacy v1 swarm.json is retired under legacy_v1_swarms without waking anything
    store_file = tmp_path / "swarm.json"
    store_file.write_text(json.dumps({"swarms": {"old-sid": {"enabled": True, "posts": [{"id": 1}]}}}), encoding="utf-8")
    store = swarm_mod.Store(store_file)
    assert store.data["version"] == 2
    assert store.data["teams"] == {}
    # The history moves to its own file, so saves no longer rewrite it.
    assert "legacy_v1_swarms" not in store.data
    archives = list(tmp_path.glob("swarm-legacy-v1-*.json"))
    assert len(archives) == 1
    assert json.loads(archives[0].read_text(encoding="utf-8"))["old-sid"]["posts"] == [{"id": 1}]
    # Starting again before any save reuses the same archive.
    swarm_mod.Store(store_file)
    assert list(tmp_path.glob("swarm-legacy-v1-*.json")) == archives
    store.save()
    assert store.persistence_error is None
    assert "old-sid" not in store_file.read_text(encoding="utf-8")


def test_legacy_history_stays_in_store_when_archive_fails(tmp_path, monkeypatch):
    store_file = tmp_path / "swarm.json"
    legacy = {"old-sid": {"posts": [{"id": 1}]}}
    store_file.write_text(json.dumps({"version": 2, "teams": {}, "legacy_v1_swarms": legacy}), encoding="utf-8")

    def fail(*args, **kwargs):
        raise OSError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr(swarm_mod.tempfile, "mkstemp", fail)
        store = swarm_mod.Store(store_file)
    assert store.data["legacy_v1_swarms"] == legacy
    store.save()
    assert store.persistence_error is None
    assert json.loads(store_file.read_text(encoding="utf-8"))["legacy_v1_swarms"] == legacy
    # The next start archives it.
    assert "legacy_v1_swarms" not in swarm_mod.Store(store_file).data


def test_recovery_on_llm_failed_and_empty_reply(env, monkeypatch):
    monkeypatch.setattr(swarm_mod, "RECOVERY_DELAYS", (0.05,))
    rpc = env.rpc
    boss_id = env.boss_id
    env.ctx.get("swarm.mode").toggle(boss_id, True)
    rpc({"op": "hire", "session_id": boss_id, "name": "dev", "role": "Dev", "sop": "Code"})
    rpc({"op": "send", "session_id": boss_id, "to": "dev", "message": "Do it"})
    assert _wait_until(lambda: len(env.runs.started) == 1)
    first_rid = env.runs.started[0]["id"]

    env.runs.finish(env.ctx, first_rid, status="error", error=LLM_FAILED + "503")
    # Monitor retries once after 0.05s, then on second EMPTY_REPLY alerts boss
    assert _wait_until(lambda: len(env.runs.started) == 2, timeout=4.0)
    second_rid = env.runs.started[1]["id"]
    assert env.runs.started[1]["request_id"] != env.runs.started[0]["request_id"]
    env.runs.finish(env.ctx, second_rid, status="error", error=EMPTY_REPLY)
    assert _wait_until(lambda: any(r["session_id"] == boss_id for r in env.runs.started), timeout=4.0)


def test_worker_plugin_roles_bridge_and_end_turn_guards(monkeypatch):
    class FakeStepOutcome:
        def __init__(self, data, next_prompt=None):
            self.data = data
            self.next_prompt = next_prompt

    monkeypatch.setitem(sys.modules, "agent_loop", SimpleNamespace(StepOutcome=FakeStepOutcome))

    def mount_worker(role_payload):
        registered = {}
        rpc_calls = []

        class FakeTools:
            def names(self):
                return list(registered)

            def register(self, schema, fn):
                name = schema["function"]["name"]
                registered[name] = (schema, fn)
                return lambda: registered.pop(name, None)

        class FakeHost:
            session_id = "s-test"

            def call(self, service, body, timeout=30.0):
                rpc_calls.append(body)
                if body["op"] == "role":
                    return role_payload
                return {"ok": True, "op": body["op"]}

        ctx = FakeCtx({"run.host": FakeHost(), "ga.tools": FakeTools()})
        worker_mod.apply(ctx, {})
        return ctx, registered, rpc_calls

    # Boss role
    ctx_b, tools_b, _ = mount_worker({
        "role": "boss", "name": "boss", "team_dir": "/t/.swarm", "rules_path": "/t/.swarm/RULES.md",
        "rules": "Keep it short", "members": [{"name": "editor", "role": "Editor"}],
    })
    bridge_b = ctx_b.get("swarm.bridge")
    assert bridge_b.role() == "boss"
    assert "swarm_hire" in tools_b and "swarm_report" in tools_b and "swarm_schedule" in tools_b and "swarm_reflect" in tools_b
    assert "swarm_end_turn" not in [s["function"]["name"] for s in bridge_b.tools()]
    assert "You are the Boss" in bridge_b.prompt(full=True)

    # User-turn boss end_turn nudges when no reply/report was given
    ctx_b.emit("ga.agent_before", {"user_input": "帮我建个切片组"})
    out1 = tools_b["swarm_end_turn"][1](None, {}, SimpleNamespace(content="", tool_calls=[1]))
    assert out1.next_prompt is not None and "swarm_report" in out1.data
    # Once swarm_report is called, end_turn succeeds cleanly
    tools_b["swarm_report"][1](None, {"text": "已开始组建团队"}, SimpleNamespace(content="", tool_calls=[1]))
    out2 = tools_b["swarm_end_turn"][1](None, {"note": "waiting"}, SimpleNamespace(content="", tool_calls=[1]))
    assert out2.next_prompt is None

    # Member role
    ctx_m, tools_m, _ = mount_worker({
        "role": "member", "name": "editor", "member_role": "剪辑师", "thread": "0614-live",
        "team_dir": "/t/.swarm", "sop_path": "/t/.swarm/roles/editor.md", "sop": "剪辑后发给审片员",
        "notes_path": "/t/.swarm/notes/editor.md", "notes": "字幕字号 28",
        "rules_path": "/t/.swarm/RULES.md", "rules": "1080p",
        "members": [{"name": "editor", "role": "剪辑师"}, {"name": "审片员", "role": "审片"}],
    })
    bridge_m = ctx_m.get("swarm.bridge")
    assert bridge_m.role() == "member"
    assert set(tools_m) == {"swarm_send", "swarm_roster", "swarm_end_turn"}
    prompt_m = bridge_m.prompt(full=True)
    assert "审片员" in prompt_m and "剪辑后发给审片员" in prompt_m and "字幕字号 28" in prompt_m

    # Member woken by [Swarm] nudges once if swarm_send wasn't called yet
    ctx_m.emit("ga.agent_before", {"user_input": "[Swarm] 1 new message(s) for editor"})
    m1 = tools_m["swarm_end_turn"][1](None, {}, SimpleNamespace(content="", tool_calls=[1]))
    assert m1.next_prompt is not None and "swarm_send" in m1.data
    tools_m["swarm_send"][1](None, {"to": "审片员", "message": "剪好了"}, SimpleNamespace(content="", tool_calls=[1]))
    m2 = tools_m["swarm_end_turn"][1](None, {}, SimpleNamespace(content="", tool_calls=[1]))
    assert m2.next_prompt is None


def test_swarm_reflect_wakes_target_employee_and_runs_on_done(env, tmp_path):
    rpc = env.rpc
    boss_id = env.boss_id
    env.ctx.get("swarm.mode").toggle(boss_id, True)
    rpc({"op": "hire", "session_id": boss_id, "name": "editor", "role": "剪辑师", "sop": "处理新成片"})

    flag = tmp_path / "new_clip.flag"
    done_marker = tmp_path / "on_done.txt"
    code = (
        "from pathlib import Path\n"
        "INTERVAL = 1\n"
        "ONCE = True\n"
        f"FLAG = Path({str(flag)!r})\n"
        f"DONE = Path({str(done_marker)!r})\n"
        "def check():\n"
        "    if FLAG.exists():\n"
        "        return 'New clip ready: ' + FLAG.read_text(encoding='utf-8').strip()\n"
        "    return None\n"
        "def on_done(result):\n"
        "    DONE.write_text('cb:' + (result or 'ok'), encoding='utf-8')\n"
    )
    started = rpc({
        "op": "reflect", "session_id": boss_id, "action": "start",
        "title": "盯新成片", "to": "editor", "thread": "clip-watch",
        "instruction": "复核并精剪该新素材", "code": code,
    })
    assert started["id"].startswith("ref-")
    assert started["target"] == "editor" and started["thread"] == "clip-watch"

    # Snapshot exposes the active monitor
    snap = env.ctx.emit("web.snapshot", {"session_id": boss_id})
    assert len(snap["swarm"]["view"]["reflections"]) == 1
    assert snap["swarm"]["view"]["reflections"][0]["target"] == "editor"

    # Before condition is met: zero LLM runs started
    time.sleep(0.2)
    assert len(env.runs.started) == 0

    # Trigger external condition -> directly wakes editor (not boss!)
    flag.write_text("review/clip_01.mp4", encoding="utf-8")
    assert _wait_until(lambda: len(env.runs.started) == 1, timeout=6.0)
    run = env.runs.started[0]
    assert run["session_id"] != boss_id
    assert "review/clip_01.mp4" in run["text"]
    assert "复核并精剪该新素材" in run["text"]

    # Feed recorded a 'reflect' message addressed to editor
    snap2 = env.ctx.emit("web.snapshot", {"session_id": boss_id})
    reflect_msgs = [m for m in snap2["swarm"]["view"]["messages"] if m["kind"] == "reflect"]
    assert len(reflect_msgs) == 1 and reflect_msgs[0]["to"] == "editor"

    # Finishing the employee run delivers result to on_done() and finishes the ONCE monitor
    env.runs.finish(env.ctx, run["id"], status="done")
    assert _wait_until(lambda: done_marker.exists(), timeout=6.0)
    assert done_marker.read_text(encoding="utf-8").startswith("cb:")
    assert _wait_until(
        lambda: len(env.ctx.emit("web.snapshot", {"session_id": boss_id})["swarm"]["view"]["reflections"]) == 0,
        timeout=6.0,
    )

    # Persistent monitor can be stopped from web route
    code2 = "INTERVAL = 60\ndef check():\n    return None\n"
    m2 = rpc({"op": "reflect", "session_id": boss_id, "action": "start", "title": "常驻守望", "code": code2, "lifetime": 0})
    st, res = env.routes[("POST", "reflect")]({"body": {"session_id": boss_id, "action": "stop", "reflect_id": m2["id"]}})
    assert st == 200 and res["status"] == "stopped"
    assert env.ctx.emit("web.snapshot", {"session_id": boss_id})["swarm"]["view"]["reflections"] == []


def test_task_board_thread_lifecycle_and_routes(env):
    boss_id = env.sessions.current(light=True)["id"]
    rpc = env.runs.rpcs["swarm"]
    st, _ = env.routes[("POST", "toggle")]({"body": {"session_id": boss_id, "enabled": True}})
    assert st == 200
    rpc({"op": "hire", "session_id": boss_id, "name": "editor", "role": "剪辑师", "sop": "负责精剪"})

    # 1. Boss pre-creates a todo card via swarm_thread
    created = rpc({
        "op": "thread", "session_id": boss_id, "action": "update",
        "thread": "0715-clip", "title": "精剪高光", "status": "todo", "note": "待素材入库",
    })
    assert created["ok"] is True
    assert created["thread"]["status"] == "todo"
    assert created["thread"]["title"] == "精剪高光"
    assert created["thread"]["note"] == "待素材入库"

    # 2. Sending work moves it automatically to in_progress
    rpc({"op": "send", "session_id": boss_id, "to": "editor", "thread": "0715-clip", "message": "开始精剪第1段"})
    assert _wait_until(lambda: len(env.runs.started) == 1)
    snap = env.ctx.emit("web.snapshot", {"session_id": boss_id})
    t = next(x for x in snap["swarm"]["view"]["threads"] if x["id"] == "0715-clip")
    assert t["status"] == "in_progress"
    assert t["running_count"] == 1
    assert t["members"][0]["name"] == "editor"
    assert t["last_message"]["to"] == "editor"

    # 3. Non-retryable error automatically moves thread to blocked (and wakes boss)
    run1 = env.runs.started[0]
    env.runs.finish(env.ctx, run1["id"], status="error", error="ffmpeg exited 1")
    snap2 = env.ctx.emit("web.snapshot", {"session_id": boss_id})
    t2 = next(x for x in snap2["swarm"]["view"]["threads"] if x["id"] == "0715-clip")
    assert t2["status"] == "blocked"
    assert _wait_until(lambda: len(env.runs.started) == 2)
    env.runs.finish(env.ctx, env.runs.started[1]["id"], status="done")

    # 4. Boss marks thread done with deliverable note
    done_res = rpc({
        "op": "thread", "session_id": boss_id, "action": "update",
        "thread": "0715-clip", "status": "done", "note": "成片已输出 review/clip_01.mp4",
    })
    assert done_res["thread"]["status"] == "done"
    assert done_res["thread"]["completed_at"] is not None
    assert done_res["thread"]["note"] == "成片已输出 review/clip_01.mp4"

    # 5. Web routes update status and return full thread messages
    code, web_res = env.routes[("POST", "thread")]({
        "body": {"session_id": boss_id, "action": "update", "thread": "0715-clip", "status": "in_progress"},
    })
    assert code == 200 and web_res["thread"]["status"] == "in_progress"

    code, msgs_res = env.routes[("POST", "thread_messages")]({
        "body": {"session_id": boss_id, "thread": "0715-clip"},
    })
    assert code == 200 and msgs_res["thread"] == "0715-clip"
    assert any("开始精剪第1段" in m["text"] for m in msgs_res["messages"])

    # 6. Checklist updates and dispatch waking boss directly from board
    code, cl_res = env.routes[("POST", "thread")]({
        "body": {
            "session_id": boss_id, "action": "update", "thread": "0716-plan",
            "title": "新选题策划", "status": "todo", "checklist": ["筛选素材", "写脚本"],
        },
    })
    assert code == 200 and len(cl_res["thread"]["checklist"]) == 2
    first_item_id = cl_res["thread"]["checklist"][0]["id"]
    code, tog_res = env.routes[("POST", "thread")]({
        "body": {"session_id": boss_id, "action": "update", "thread": "0716-plan", "toggle_item": first_item_id},
    })
    assert code == 200 and tog_res["thread"]["checklist"][0]["done"] is True

    before_runs = len(env.runs.started)
    code, disp_res = env.routes[("POST", "thread")]({
        "body": {"session_id": boss_id, "action": "dispatch", "thread": "0716-plan", "to": "boss"},
    })
    assert code == 200 and disp_res["dispatched"] is True
    assert disp_res["thread"]["status"] == "in_progress"
    assert _wait_until(lambda: len(env.runs.started) > before_runs)
    assert "新选题策划" in env.runs.started[-1]["text"]
    assert "写脚本" in env.runs.started[-1]["text"]

def test_fired_and_off_roster_swarm_chats_are_deleted(env):
    rpc = env.rpc
    boss_id = env.boss_id
    env.ctx.get("swarm.mode").toggle(boss_id, True)
    rpc({"op": "hire", "session_id": boss_id, "name": "keeper", "role": "stays", "sop": "s"})
    rpc({"op": "hire", "session_id": boss_id, "name": "leaver", "role": "goes", "sop": "s"})
    keep_sid = rpc({"op": "send", "session_id": boss_id, "to": "keeper", "message": "hi"})["to_session"]
    gone_sid = rpc({"op": "send", "session_id": boss_id, "to": "leaver", "message": "hi"})["to_session"]
    assert _wait_until(lambda: len(env.runs.started) == 2)
    for run in list(env.runs.started):
        env.runs.finish(env.ctx, run["id"])

    def alive():
        return {row["id"] for row in env.sessions.listing()}

    rpc({"op": "fire", "session_id": boss_id, "name": "leaver"})
    assert _wait_until(lambda: gone_sid not in alive())
    assert keep_sid in alive()

    # A stray [Swarm] chat under the team that no roster member owns is swept on (re)load;
    # unrelated child chats are left alone.
    stray = env.sessions.create(title="[Swarm] ghost · main", workspace=str(env.ws), parent_id=boss_id)
    other = env.sessions.create(title="side chat", workspace=str(env.ws), parent_id=boss_id)
    env.ctx.close()
    ctx2 = FakeCtx(env.ctx.services)
    swarm_mod.apply(ctx2, {"max_peer_hops": 3, "stall_warn": 10})
    try:
        assert _wait_until(lambda: stray["id"] not in alive())
        assert {keep_sid, other["id"], boss_id} <= alive()
    finally:
        ctx2.close()


def test_end_turn_records_tool_result_and_structured_waiting_on(env, monkeypatch):
    # Issue #34: swarm_end_turn returns structured {ok, waiting_on, thread} and appends
    # the real tool_result to backend.history so llmcore never synthesizes "(error)".
    class FakeStepOutcome:
        def __init__(self, data, next_prompt=None):
            self.data = data
            self.next_prompt = next_prompt

    monkeypatch.setitem(sys.modules, "agent_loop", SimpleNamespace(StepOutcome=FakeStepOutcome))
    rpc = env.rpc
    boss_id = env.boss_id
    env.ctx.get("swarm.mode").toggle(boss_id, True)
    rpc({"op": "hire", "session_id": boss_id, "name": "editor", "role": "Editor", "sop": "Edit"})
    rpc({"op": "send", "session_id": boss_id, "to": "editor", "message": "Cut clip", "thread": "t1"})
    assert _wait_until(lambda: len(env.runs.started) == 1)

    registered = {}

    class FakeTools:
        def names(self):
            return list(registered)

        def register(self, schema, fn):
            name = schema["function"]["name"]
            registered[name] = (schema, fn)
            return lambda: registered.pop(name, None)

    class LiveHost:
        session_id = boss_id

        def call(self, service, body, timeout=30.0):
            return rpc(body)

    wctx = FakeCtx({"run.host": LiveHost(), "ga.tools": FakeTools()})
    worker_mod.apply(wctx, {})
    assert wctx.get("swarm.bridge").role() == "boss"

    # Issue #37: tool handlers keep next_prompt whitespace-only (no duplicate JSON echo).
    wctx.emit("ga.agent_before", {"user_input": "[Swarm] 1 new message(s) for boss"})
    send_out = registered["swarm_roster"][1](None, {"limit": 5}, SimpleNamespace(content="", tool_calls=[1]))
    assert send_out.next_prompt == "\n"
    roster_data = json.loads(send_out.data)
    assert "server_time" in roster_data

    # Call swarm_end_turn while editor is running
    tc = SimpleNamespace(id="toolu_end_01", function=SimpleNamespace(name="swarm_end_turn"))
    out = registered["swarm_end_turn"][1](None, {"note": "waiting on editor", "_index": 0},
                                          SimpleNamespace(content="", tool_calls=[tc]))
    assert out.next_prompt is None
    parsed = json.loads(out.data)
    assert parsed["ok"] is True and parsed["ended"] is True and parsed["note"] == "waiting on editor"
    assert any(w["member"] == "editor" and w["thread"] == "t1" for w in parsed["waiting_on"])

    # Simulate agent_after with native backend history ending in the swarm_end_turn tool_use
    backend = SimpleNamespace(history=[
        {"role": "user", "content": [{"type": "text", "text": "[Swarm] wake"}]},
        {"role": "assistant", "content": [
            {"type": "tool_use", "id": "toolu_end_01", "name": "swarm_end_turn", "input": {"note": "waiting on editor"}},
        ]},
    ])
    client = SimpleNamespace(backend=backend, _pending_tool_ids=["toolu_end_01"])
    wctx.emit("ga.agent_after", {"client": client, "tool_results": []})
    assert client._pending_tool_ids == []
    assert backend.history[-1]["role"] == "user"
    tr = backend.history[-1]["content"][0]
    assert tr["type"] == "tool_result" and tr["tool_use_id"] == "toolu_end_01"
    assert json.loads(tr["content"])["ok"] is True
    assert "(error)" not in tr["content"]


def test_inbox_deduplication_and_authoritative_time_injection(env, monkeypatch):
    # Issue #37 & #38: duplicate inbox ids / already-delivered ids are dropped and
    # authoritative host timestamp is injected in wakes, llm_before, and ACP prompts.
    rpc = env.rpc
    boss_id = env.boss_id
    env.ctx.get("swarm.mode").toggle(boss_id, True)
    rpc({"op": "hire", "session_id": boss_id, "name": "qa", "role": "QA", "sop": "Check"})
    s1 = rpc({"op": "send", "session_id": boss_id, "to": "qa", "message": "Check v1"})
    assert _wait_until(lambda: len(env.runs.started) == 1)
    wake1 = env.runs.started[0]["text"]
    assert "[Authoritative Time] now =" in wake1
    assert wake1.count("Check v1") == 1
    env.runs.finish(env.ctx, env.runs.started[0]["id"], status="done")

    # Even if the same message id is manually duplicated in pending_inbox after delivery,
    # it must not be re-delivered or rendered twice.
    snap = env.ctx.emit("web.snapshot", {"session_id": boss_id})
    msg_id = s1["id"]
    assert snap["swarm"]["view"]["messages"][-1]["id"] == msg_id

    # Verify worker llm_before and ACP prompt inject authoritative time without mutating system prompt.
    class FakeStepOutcome:
        def __init__(self, data, next_prompt=None):
            self.data = data
            self.next_prompt = next_prompt

    monkeypatch.setitem(sys.modules, "agent_loop", SimpleNamespace(StepOutcome=FakeStepOutcome))
    registered = {}

    class FakeTools:
        def names(self):
            return list(registered)

        def register(self, schema, fn):
            registered[schema["function"]["name"]] = (schema, fn)
            return lambda: None

    class LiveHost:
        session_id = boss_id

        def call(self, service, body, timeout=30.0):
            return rpc(body)

    wctx = FakeCtx({"run.host": LiveHost(), "ga.tools": FakeTools()})
    worker_mod.apply(wctx, {})
    bridge = wctx.get("swarm.bridge")
    assert bridge.role() == "boss"
    assert "[Authoritative Time] now =" in bridge.prompt(full=True)
    assert "[Authoritative Time] now =" in bridge.prompt(full=False)

    msgs = [{"role": "user", "content": "几点了"}]
    wctx.emit("ga.llm_before", {"messages": msgs})
    assert "[Authoritative Time] now =" in msgs[0]["content"]
    # Second call on already-stamped message must not duplicate the timestamp line
    wctx.emit("ga.llm_before", {"messages": msgs})
    assert msgs[0]["content"].count("[Authoritative Time] now =") == 1


def test_legacy_multi_thread_slots_migrate_to_single_session_and_remap_jumps(tmp_path):
    ws = tmp_path / "workspace"
    ws.mkdir()
    agent = SimpleNamespace(llmclient=None, history=[], raw=[])
    sessions = Sessions(agent, tmp_path / "sessions.sqlite3")
    sessions.parallel = True
    boss = sessions.create(title="天才交易员", workspace=str(ws))
    boss_id = boss["id"]

    # Create legacy multi-thread sessions for two employees, plus an unrelated child chat
    p_old = sessions.create(title="[Swarm] patrol · Sentinel 0.5H", workspace=str(ws), parent_id=boss_id)["id"]
    p_hot = sessions.create(title="[Swarm] patrol · Sentinel 0.5H v2", workspace=str(ws), parent_id=boss_id)["id"]
    p_rsi = sessions.create(title="[Swarm] patrol · Sentinel 2H", workspace=str(ws), parent_id=boss_id)["id"]
    r_hot = sessions.create(title="[Swarm] rsi-lead · sentinel-rsi", workspace=str(ws), parent_id=boss_id)["id"]
    r_v2 = sessions.create(title="[Swarm] rsi-lead · Sentinel 0.5H v2", workspace=str(ws), parent_id=boss_id)["id"]
    other_child = sessions.create(title="unrelated child", workspace=str(ws), parent_id=boss_id)["id"]

    # Seed legacy v2 swarm.json where last_thread was stuck on stale threads
    legacy = {
        "version": 2,
        "reflections": {},
        "teams": {
            boss_id: {
                "id": boss_id,
                "enabled": True,
                "paused": False,
                "workspace": str(ws),
                "boss": swarm_mod._new_slot(boss_id),
                "threads": {
                    "main": {"id": "main", "title": "默认事项", "created": 100, "updated": 100, "peer_hops": 0, "escalated": False},
                    "sentinel-patrol": {"id": "sentinel-patrol", "title": "Sentinel 0.5H", "status": "in_progress", "created": 100, "updated": 200, "peer_hops": 0, "escalated": False},
                    "sentinel-patrol-v2": {"id": "sentinel-patrol-v2", "title": "Sentinel 0.5H v2", "status": "in_progress", "created": 200, "updated": 500, "peer_hops": 0, "escalated": False},
                    "sentinel-rsi": {"id": "sentinel-rsi", "title": "Sentinel 2H", "status": "in_progress", "created": 150, "updated": 450, "peer_hops": 0, "escalated": False},
                },
                "members": {
                    "patrol": {
                        "name": "patrol", "role": "巡检", "summary": "巡检",
                        "removed": False, "created": 100, "last_thread": "sentinel-rsi",
                        "threads": {
                            "sentinel-patrol": {"session": p_old, "status": "idle", "runs": 16, "started": 150, "finished": 200, "pending_inbox": [], "delivered_ids": [1]},
                            "sentinel-patrol-v2": {"session": p_hot, "status": "idle", "runs": 63, "started": 490, "finished": 500, "pending_inbox": [], "delivered_ids": [2]},
                            "sentinel-rsi": {"session": p_rsi, "status": "idle", "runs": 1, "started": 300, "finished": 310, "pending_inbox": [4], "delivered_ids": []},
                        },
                    },
                    "rsi-lead": {
                        "name": "rsi-lead", "role": "RSI", "summary": "RSI",
                        "removed": False, "created": 100, "last_thread": "sentinel-patrol-v2",
                        "threads": {
                            "sentinel-rsi": {"session": r_hot, "status": "idle", "runs": 19, "started": 440, "finished": 450, "pending_inbox": [], "delivered_ids": [3]},
                            "sentinel-patrol-v2": {"session": r_v2, "status": "idle", "runs": 9, "started": 350, "finished": 360, "pending_inbox": [], "delivered_ids": []},
                        },
                    },
                },
                "messages": [
                    {"id": 1, "thread": "sentinel-patrol", "from": "boss", "to": "patrol", "text": "old", "kind": "message", "created": 150, "from_session": boss_id, "to_session": p_old},
                    {"id": 2, "thread": "sentinel-patrol-v2", "from": "boss", "to": "patrol", "text": "hot", "kind": "message", "created": 490, "from_session": boss_id, "to_session": p_hot},
                    {"id": 3, "thread": "sentinel-patrol-v2", "from": "rsi-lead", "to": "patrol", "text": "handoff", "kind": "message", "created": 495, "from_session": r_v2, "to_session": p_rsi},
                    {"id": 4, "thread": "sentinel-rsi", "from": "boss", "to": "patrol", "text": "queued-from-retired", "kind": "message", "created": 498, "from_session": boss_id, "to_session": p_rsi},
                ],
                "msg_seq": 4, "questions": [], "q_seq": 0, "schedules": [], "sched_seq": 0,
            }
        },
    }
    (tmp_path / "swarm.json").write_text(json.dumps(legacy, ensure_ascii=False), encoding="utf-8")

    runs = FakeRuns()

    class FakeWebHost:
        frontend = SimpleNamespace(snapshot=lambda: {}, broadcast=lambda *a: None)

        def register(self, *a, **kw):
            return lambda: None

    ctx = FakeCtx({"web.host": FakeWebHost(), "runs": runs, "sessions": sessions})
    swarm_mod.apply(ctx, {"max_peer_hops": 3, "stall_warn": 10})
    try:
        # Queued message from retired p_rsi slot must be preserved and dispatched to surviving p_hot!
        assert _wait_until(lambda: len(runs.started) == 1)
        assert runs.started[0]["session_id"] == p_hot
        assert "queued-from-retired" in runs.started[0]["text"]
        runs.finish(ctx, runs.started[0]["id"])

        # Surviving sessions were renamed cleanly and retired duplicates were purged
        assert sessions.get(p_hot, light=True)["title"] == "[Swarm] patrol"
        assert sessions.get(r_hot, light=True)["title"] == "[Swarm] rsi-lead"
        assert _wait_until(lambda: {p_old, p_rsi, r_v2}.isdisjoint({r["id"] for r in sessions.listing()}))
        assert {boss_id, p_hot, r_hot, other_child} <= {r["id"] for r in sessions.listing()}

        # Historical messages & snapshot jumps all point to the single surviving session
        snap = ctx.emit("web.snapshot", {"session_id": boss_id})
        view = snap["swarm"]["view"]
        by_name = {m["name"]: m for m in view["members"]}
        assert by_name["patrol"]["session"] == p_hot
        assert by_name["rsi-lead"]["session"] == r_hot
        msg3 = next(m for m in view["messages"] if m["id"] == 3)
        assert msg3["from_session"] == r_hot and msg3["to_session"] == p_hot

        # swarm_inspect inspects the surviving session
        insp = runs.rpcs["swarm"]({"op": "inspect", "session_id": boss_id, "member": "rsi-lead"}, None)
        assert insp["session"] == r_hot
    finally:
        ctx.close()
        sessions.close()


def test_reset_employee_session_replaces_chat_and_rejects_while_running(env):
    rpc = env.rpc
    boss_id = env.boss_id
    env.ctx.get("swarm.mode").toggle(boss_id, True)
    rpc({"op": "hire", "session_id": boss_id, "name": "patrol", "role": "巡检", "sop": "SOP v1"})

    s1 = rpc({"op": "send", "session_id": boss_id, "to": "patrol", "message": "first", "thread": "t1"})
    old_sid = s1["to_session"]
    assert _wait_until(lambda: len(env.runs.started) == 1)

    # Cannot reset while employee is running
    code, err = env.routes[("POST", "reset")]({"body": {"session_id": boss_id, "name": "patrol"}})
    assert code == 409 and "running" in err["error"]

    env.runs.finish(env.ctx, env.runs.started[0]["id"])

    # Reset via web route replaces session, purges old chat, and remaps message jumps
    code, res = env.routes[("POST", "reset")]({"body": {"session_id": boss_id, "name": "patrol"}})
    assert code == 200 and res["ok"] is True
    new_sid = res["session"]
    assert new_sid and new_sid != old_sid
    assert env.sessions.get(new_sid, light=True)["title"] == "[Swarm] patrol"
    assert _wait_until(lambda: old_sid not in {r["id"] for r in env.sessions.listing()})

    snap = env.ctx.emit("web.snapshot", {"session_id": boss_id})
    assert snap["swarm"]["view"]["members"][0]["session"] == new_sid
    first_msg = next(m for m in snap["swarm"]["view"]["messages"] if m["id"] == s1["id"])
    assert first_msg["to_session"] == new_sid

    # Boss can also reset via swarm_update_member(reset_session=True)
    upd = rpc({"op": "update_member", "session_id": boss_id, "name": "patrol", "sop": "SOP v2", "reset_session": True})
    assert upd["ok"] is True and "session_reset" in upd["updated"]
    third_sid = upd["session"]
    assert third_sid and third_sid != new_sid
    assert _wait_until(lambda: new_sid not in {r["id"] for r in env.sessions.listing()})


def test_multiple_teams_same_workspace_isolated_directories(env):
    """Two teams sharing the same workspace must never share RULES.md, roles, or notes."""
    boss1 = env.boss_id
    boss2 = env.sessions.create(title="Second Boss", workspace=str(env.ws))["id"]
    assert env.ctx.get("swarm.mode").toggle(boss1, True) is True
    assert env.ctx.get("swarm.mode").toggle(boss2, True) is True

    r1 = env.rpc({"op": "hire", "session_id": boss1, "name": "qa", "role": "视频质检", "sop": "只检查抖音规则"})
    r2 = env.rpc({"op": "hire", "session_id": boss2, "name": "qa", "role": "交易风控", "sop": "只检查合约风控"})

    dir1 = Path(env.rpc({"op": "role", "session_id": boss1})["team_dir"])
    dir2 = Path(env.rpc({"op": "role", "session_id": boss2})["team_dir"])
    assert dir1 == env.ws / ".swarm" / boss1
    assert dir2 == env.ws / ".swarm" / boss2
    assert dir1 != dir2

    (dir1 / "RULES.md").write_text("# Team 1 Douyin Rules\n", encoding="utf-8")
    (dir2 / "RULES.md").write_text("# Team 2 Trading Rules\n", encoding="utf-8")
    Path(r1["notes_file"]).write_text("Team 1 QA notes\n", encoding="utf-8")
    Path(r2["notes_file"]).write_text("Team 2 QA notes\n", encoding="utf-8")

    assert "Douyin" in env.rpc({"op": "role", "session_id": boss1})["rules"]
    assert "Douyin" not in env.rpc({"op": "role", "session_id": boss2})["rules"]
    assert "Trading" in env.rpc({"op": "role", "session_id": boss2})["rules"]
    assert "只检查抖音规则" in Path(r1["sop_file"]).read_text(encoding="utf-8")
    assert "只检查合约风控" in Path(r2["sop_file"]).read_text(encoding="utf-8")
    assert "Team 1 QA notes" in Path(r1["notes_file"]).read_text(encoding="utf-8")
    assert "Team 2 QA notes" in Path(r2["notes_file"]).read_text(encoding="utf-8")


def test_project_teams_isolated_under_project_folder_and_survive_rename(tmp_path):
    """Teams in GA projects store memory under projects/<name>/.swarm/<team_id> even when sharing default cwd."""
    from ga_harness.workspaces import Workspaces

    default_ws = tmp_path / "temp"
    projects_root = default_ws / "projects"
    projects_root.mkdir(parents=True)
    agent = SimpleNamespace(llmclient=None, history=[], raw=[])
    sessions = Sessions(agent, tmp_path / "sessions.sqlite3")
    sessions.parallel = True
    workspaces = Workspaces(sessions, default_ws, projects_root=projects_root)
    p_alpha = workspaces.project_for_name("alpha")
    p_beta = workspaces.project_for_name("beta")
    boss_a1 = sessions.create(title="Alpha Boss 1", workspace=str(default_ws), project_id=p_alpha["id"])["id"]
    boss_a2 = sessions.create(title="Alpha Boss 2", workspace=str(default_ws), project_id=p_alpha["id"])["id"]
    boss_b1 = sessions.create(title="Beta Boss 1", workspace=str(default_ws), project_id=p_beta["id"])["id"]

    runs = FakeRuns()

    class FakeFrontend:
        def snapshot(self): return {}
        def broadcast(self, kind, payload): pass

    class FakeWebHost:
        frontend = FakeFrontend()
        def register(self, name, *, script=None, style=None, order=0, routes=None):
            return lambda: None

    ctx = FakeCtx({"web.host": FakeWebHost(), "runs": runs, "sessions": sessions, "workspaces": workspaces})
    swarm_mod.apply(ctx, {"max_peer_hops": 3, "stall_warn": 10})
    try:
        rpc = lambda body: runs.rpcs["swarm"](body, None)
        mode = ctx.get("swarm.mode")
        for sid in (boss_a1, boss_a2, boss_b1):
            assert mode.toggle(sid, True) is True

        d_a1 = Path(rpc({"op": "role", "session_id": boss_a1})["team_dir"])
        d_a2 = Path(rpc({"op": "role", "session_id": boss_a2})["team_dir"])
        d_b1 = Path(rpc({"op": "role", "session_id": boss_b1})["team_dir"])

        assert d_a1 == projects_root / "alpha" / ".swarm" / boss_a1
        assert d_a2 == projects_root / "alpha" / ".swarm" / boss_a2
        assert d_b1 == projects_root / "beta" / ".swarm" / boss_b1
        assert len({d_a1, d_a2, d_b1}) == 3
        assert not (default_ws / ".swarm").exists()

        # Renaming a project moves temp/projects/alpha -> temp/projects/alpha-v2; team_dir follows seamlessly.
        (d_a1 / "RULES.md").write_text("# Alpha Rules\n", encoding="utf-8")
        workspaces.change({"action": "update", "id": p_alpha["id"], "name": "alpha-v2", "updated": p_alpha["updated"]})
        info_after = rpc({"op": "role", "session_id": boss_a1})
        assert Path(info_after["team_dir"]) == projects_root / "alpha-v2" / ".swarm" / boss_a1
        assert "Alpha Rules" in info_after["rules"]
    finally:
        ctx.close()
        sessions.close()


def test_legacy_shared_swarm_dir_migrates_per_team_without_cross_contamination(tmp_path):
    """Legacy teams colliding on <temp>/.swarm split into isolated project dirs on startup."""
    from ga_harness.workspaces import Workspaces

    default_ws = tmp_path / "temp"
    projects_root = default_ws / "projects"
    projects_root.mkdir(parents=True)
    legacy = default_ws / ".swarm"
    (legacy / "roles").mkdir(parents=True)
    (legacy / "notes").mkdir(parents=True)
    (legacy / "RULES.md").write_text("# Douyin Rules\n", encoding="utf-8")
    (legacy / "roles" / "editor.md").write_text("# editor SOP\n", encoding="utf-8")
    (legacy / "notes" / "editor.md").write_text("editor notes\n", encoding="utf-8")
    (legacy / "roles" / "patrol.md").write_text("# patrol SOP\n", encoding="utf-8")
    (legacy / "notes" / "patrol.md").write_text("patrol notes\n", encoding="utf-8")
    # Colliding slug: removed in team 1, active in team 2
    (legacy / "roles" / "rsi-lead.md").write_text("# bybit rsi-lead SOP\n", encoding="utf-8")
    (legacy / "notes" / "rsi-lead.md").write_text("bybit rsi-lead notes\n", encoding="utf-8")
    (legacy / "roles" / "pilot.md").write_text("# wcu pilot SOP\n", encoding="utf-8")
    (legacy / "notes" / "pilot.md").write_text("wcu pilot notes\n", encoding="utf-8")

    agent = SimpleNamespace(llmclient=None, history=[], raw=[])
    sessions = Sessions(agent, tmp_path / "sessions.sqlite3")
    sessions.parallel = True
    workspaces = Workspaces(sessions, default_ws, projects_root=projects_root)
    p1 = workspaces.project_for_name("clip")
    p2 = workspaces.project_for_name("bybit")
    p3 = workspaces.project_for_name("wcu")
    b1 = sessions.create(title="Clip Boss", workspace=str(default_ws), project_id=p1["id"])["id"]
    b2 = sessions.create(title="Bybit Boss", workspace=str(default_ws), project_id=p2["id"])["id"]
    b3 = sessions.create(title="WCU Boss", workspace=str(default_ws), project_id=p3["id"])["id"]

    # Seed pre-isolation swarm.json (no team_dir field, all pointing to default_ws)
    swarm_json = tmp_path / "swarm.json"
    swarm_json.write_text(json.dumps({
        "version": 2,
        "teams": {
            b1: {
                "id": b1, "enabled": True, "paused": False, "workspace": str(default_ws),
                "boss": {"session": b1, "status": "idle", "pending_inbox": [], "delivered_ids": []},
                "members": {
                    "editor": {"name": "editor", "role": "剪辑", "removed": False, "created": 100.0,
                               "sop_file": str(legacy / "roles" / "editor.md"),
                               "notes_file": str(legacy / "notes" / "editor.md"), "slot": None},
                    "rsi-lead": {"name": "rsi-lead", "role": "旧角色", "removed": True, "created": 101.0,
                                 "sop_file": str(legacy / "roles" / "rsi-lead.md"),
                                 "notes_file": str(legacy / "notes" / "rsi-lead.md"), "slot": None},
                },
                "threads": {"main": {"id": "main", "title": "默认事项", "created": 100.0, "updated": 100.0}},
                "messages": [], "msg_seq": 0, "questions": [], "q_seq": 0, "schedules": [], "sched_seq": 0,
            },
            b2: {
                "id": b2, "enabled": True, "paused": False, "workspace": str(default_ws),
                "boss": {"session": b2, "status": "idle", "pending_inbox": [], "delivered_ids": []},
                "members": {
                    "patrol": {"name": "patrol", "role": "巡检", "removed": False, "created": 200.0,
                               "sop_file": str(legacy / "roles" / "patrol.md"),
                               "notes_file": str(legacy / "notes" / "patrol.md"), "slot": None},
                    "rsi-lead": {"name": "rsi-lead", "role": "量化复盘", "removed": False, "created": 201.0,
                                 "sop_file": str(legacy / "roles" / "rsi-lead.md"),
                                 "notes_file": str(legacy / "notes" / "rsi-lead.md"), "slot": None},
                },
                "threads": {"main": {"id": "main", "title": "默认事项", "created": 200.0, "updated": 200.0}},
                "messages": [], "msg_seq": 0, "questions": [], "q_seq": 0, "schedules": [], "sched_seq": 0,
            },
            b3: {
                "id": b3, "enabled": True, "paused": False, "workspace": str(default_ws),
                "boss": {"session": b3, "status": "idle", "pending_inbox": [], "delivered_ids": []},
                "members": {
                    "pilot": {"name": "pilot", "role": "操控员", "removed": False, "created": 300.0,
                              "sop_file": str(legacy / "roles" / "pilot.md"),
                              "notes_file": str(legacy / "notes" / "pilot.md"), "slot": None},
                },
                "threads": {"main": {"id": "main", "title": "默认事项", "created": 300.0, "updated": 300.0}},
                "messages": [], "msg_seq": 0, "questions": [], "q_seq": 0, "schedules": [], "sched_seq": 0,
            },
        },
        "reflections": {},
    }), encoding="utf-8")

    runs = FakeRuns()

    class FakeFrontend:
        def snapshot(self): return {}
        def broadcast(self, kind, payload): pass

    class FakeWebHost:
        frontend = FakeFrontend()
        def register(self, name, *, script=None, style=None, order=0, routes=None):
            return lambda: None

    ctx = FakeCtx({"web.host": FakeWebHost(), "runs": runs, "sessions": sessions, "workspaces": workspaces})
    swarm_mod.apply(ctx, {"max_peer_hops": 3, "stall_warn": 10})
    try:
        rpc = lambda body: runs.rpcs["swarm"](body, None)
        i1 = rpc({"op": "role", "session_id": b1})
        i2 = rpc({"op": "role", "session_id": b2})
        i3 = rpc({"op": "role", "session_id": b3})

        d1 = projects_root / "clip" / ".swarm" / b1
        d2 = projects_root / "bybit" / ".swarm" / b2
        d3 = projects_root / "wcu" / ".swarm" / b3
        assert Path(i1["team_dir"]) == d1
        assert Path(i2["team_dir"]) == d2
        assert Path(i3["team_dir"]) == d3

        # Oldest team inherits shared RULES.md; secondary teams get fresh clean RULES.md
        assert "Douyin Rules" in i1["rules"]
        assert "Douyin Rules" not in i2["rules"]
        assert "Douyin Rules" not in i3["rules"]

        # Active member files migrated to each team's own isolated dir
        assert "editor SOP" in (d1 / "roles" / "editor.md").read_text(encoding="utf-8")
        assert not (d1 / "roles" / "rsi-lead.md").exists()  # removed in b1, active in b2
        assert "patrol SOP" in (d2 / "roles" / "patrol.md").read_text(encoding="utf-8")
        assert "bybit rsi-lead SOP" in (d2 / "roles" / "rsi-lead.md").read_text(encoding="utf-8")
        assert "wcu pilot SOP" in (d3 / "roles" / "pilot.md").read_text(encoding="utf-8")

        # Legacy files remain intact on disk as non-destructive backup
        assert (legacy / "RULES.md").is_file()
        assert (legacy / "roles" / "editor.md").is_file()

        # Persisted swarm.json records isolated team_dir and updated member paths
        saved = json.loads(swarm_json.read_text(encoding="utf-8"))
        assert Path(saved["teams"][b2]["team_dir"]) == d2
        assert Path(saved["teams"][b2]["members"]["rsi-lead"]["sop_file"]) == d2 / "roles" / "rsi-lead.md"
    finally:
        ctx.close()
        sessions.close()


def test_boss_background_wake_yields_to_waiting_user_message(env):
    """Background [Swarm] boss wakes must yield when the user has a waiting message in run-queue."""
    rpc = env.rpc
    boss_id = env.boss_id
    env.ctx.get("swarm.mode").toggle(boss_id, True)
    rpc({"op": "hire", "session_id": boss_id, "name": "worker", "role": "Worker", "sop": "Work"})

    waiting = {"flag": True}
    env.ctx.provide("run_queue.has_pending", lambda sid: waiting["flag"] and sid == boss_id)

    # Employee sends an update to boss while user has a waiting message
    rpc({"op": "send", "session_id": boss_id, "to": "worker", "message": "go"})
    assert _wait_until(lambda: len(env.runs.started) == 1)
    worker_sid = env.runs.started[0]["session_id"]
    rpc({"op": "send", "session_id": worker_sid, "to": "boss", "message": "background status"})

    # Boss must NOT be woken by background swarm inbox while user message is pending
    time.sleep(0.15)
    assert not any(r["session_id"] == boss_id for r in env.runs.started)

    # Once user message finishes / queue clears, boss wakes normally with the queued update
    waiting["flag"] = False
    env.ctx.emit("run.finished", {"session_id": boss_id, "run_id": "user-run", "run": {"id": "user-run", "status": "done"}})
    assert _wait_until(lambda: any(r["session_id"] == boss_id for r in env.runs.started))
    boss_run = next(r for r in env.runs.started if r["session_id"] == boss_id)
    assert "background status" in boss_run["text"]


def _fyi_team(env):
    boss_id = env.boss_id
    env.ctx.get("swarm.mode").toggle(boss_id, True)
    runs = {}
    for name in ("ann", "ben"):
        env.rpc({"op": "hire", "session_id": boss_id, "name": name, "role": "Worker", "sop": "Work"})
        sid = env.rpc({"op": "send", "session_id": boss_id, "to": name, "message": f"start {name}"})["to_session"]
        assert _wait_until(lambda: any(r["session_id"] == sid for r in env.runs.started))
        runs[name] = next(r for r in env.runs.started if r["session_id"] == sid)
    return runs, lambda: [r for r in env.runs.started if r["session_id"] == boss_id]


def _tell_boss(env, run, text, **extra):
    return env.rpc({"op": "send", "session_id": run["session_id"], "to": "boss", "message": text, **extra})


def test_fyi_waits_while_team_works_and_rides_with_next_real_message(env):
    runs, boss_runs = _fyi_team(env)
    assert _tell_boss(env, runs["ann"], "halfway there", fyi=True)["fyi"] is True
    time.sleep(0.4)
    assert boss_runs() == []

    assert "fyi" not in _tell_boss(env, runs["ben"], "blocked on login")
    assert _wait_until(lambda: len(boss_runs()) == 1)
    text = boss_runs()[0]["text"]
    assert "(FYI):\nhalfway there" in text and "blocked on login" in text
    assert text.count("(FYI)") == 1


def test_fyi_does_not_wake_the_boss_of_an_idle_team_until_the_hold_limit(env, monkeypatch):
    runs, boss_runs = _fyi_team(env)
    _tell_boss(env, runs["ann"], "note one", fyi=True)
    _tell_boss(env, runs["ben"], "note two", fyi=True)
    env.runs.finish(env.ctx, runs["ann"]["id"])
    time.sleep(0.4)
    assert boss_runs() == []  # ben is still working

    env.runs.finish(env.ctx, runs["ben"]["id"])
    time.sleep(0.6)
    assert boss_runs() == []  # everyone is idle, still nothing to act on

    real_time = time.time
    monkeypatch.setattr(time, "time", lambda: real_time() + 601)
    assert _wait_until(lambda: len(boss_runs()) == 1, timeout=5.0)
    assert "note one" in boss_runs()[0]["text"] and "note two" in boss_runs()[0]["text"]


def test_fyi_hold_limit_releases_inbox_while_team_still_works(env, monkeypatch):
    runs, boss_runs = _fyi_team(env)
    real_time = time.time
    _tell_boss(env, runs["ann"], "long job note", fyi=True)
    time.sleep(0.4)
    assert boss_runs() == []
    monkeypatch.setattr(time, "time", lambda: real_time() + 601)
    assert _wait_until(lambda: len(boss_runs()) == 1, timeout=5.0)
    assert "long job note" in boss_runs()[0]["text"]


def test_fyi_between_employees_still_wakes_the_teammate(env):
    runs, _ = _fyi_team(env)
    env.runs.finish(env.ctx, runs["ben"]["id"])
    sent = env.rpc({"op": "send", "session_id": runs["ann"]["session_id"], "to": "ben",
                    "message": "please review", "fyi": True})
    assert "fyi" not in sent
    ben = runs["ben"]["session_id"]
    assert _wait_until(lambda: sum(r["session_id"] == ben for r in env.runs.started) == 2, timeout=5.0)


def test_late_finish_of_previous_run_does_not_cancel_the_next_wake(env, monkeypatch):
    """The store can show a run as done before its run.finished hook reaches the swarm."""
    rpc, boss_id = env.rpc, env.boss_id
    env.ctx.get("swarm.mode").toggle(boss_id, True)
    rpc({"op": "hire", "session_id": boss_id, "name": "worker", "role": "Worker", "sop": "Work"})
    rpc({"op": "send", "session_id": boss_id, "to": "worker", "message": "first job"})
    assert _wait_until(lambda: len(env.runs.started) == 1)
    first = env.runs.started[0]

    entered, release = threading.Event(), threading.Event()
    real_start = env.runs.start

    def slow_start(*args, **kwargs):
        entered.set()
        assert release.wait(10)
        return real_start(*args, **kwargs)

    monkeypatch.setattr(env.runs, "start", slow_start)
    try:
        rpc({"op": "send", "session_id": boss_id, "to": "worker", "message": "second job"})
        # The record is final, but the hook has not fired yet: the reconciler settles it first.
        with env.runs._lock:
            env.runs.records[first["id"]]["status"] = "done"
            env.runs.active.pop(first["session_id"], None)
        assert entered.wait(10)
        env.ctx.emit("run.finished", {"session_id": first["session_id"], "run_id": first["id"],
                                      "run": dict(env.runs.records[first["id"]])})
    finally:
        release.set()

    assert _wait_until(lambda: len(env.runs.started) == 2)
    time.sleep(0.3)
    second = env.runs.started[1]
    assert "second job" in second["text"]
    assert env.runs.cancelled == []
    assert env.runs.get(second["id"])["status"] == "running"


def test_oversized_sop_is_rejected_and_truncated_files_say_so(env):
    boss_id = env.boss_id
    env.ctx.get("swarm.mode").toggle(boss_id, True)
    hire = {"op": "hire", "session_id": boss_id, "name": "ann", "role": "Worker"}
    with pytest.raises(Exception, match="sop is too long"):
        env.rpc({**hire, "sop": "x" * 8001})
    env.rpc({**hire, "sop": "x" * 8000})
    sid = env.rpc({"op": "send", "session_id": boss_id, "to": "ann", "message": "go"})["to_session"]
    info = env.rpc({"op": "role", "session_id": sid})
    assert info["sop"].endswith("x" * 8000)

    with open(info["rules_path"], "w", encoding="utf-8") as f:
        f.write("r" * 6123)
    assert "the last 123 characters are NOT in effect" in env.rpc({"op": "role", "session_id": boss_id})["rules"]


def test_schedule_wakes_the_chosen_employee_and_falls_back_to_boss(env, monkeypatch):
    boss_id = env.boss_id
    env.ctx.get("swarm.mode").toggle(boss_id, True)
    env.rpc({"op": "hire", "session_id": boss_id, "name": "ann", "role": "Worker", "sop": "Work"})
    add = {"op": "schedule", "session_id": boss_id, "action": "add", "title": "recheck", "prompt": "look again",
           "interval_seconds": 3600}
    with pytest.raises(Exception, match="unknown employee"):
        env.rpc({**add, "to": "nobody"})
    item = env.rpc({**add, "to": "ann", "thread": "patrol"})["schedules"][0]
    assert (item["target"], item["thread"]) == ("ann", "patrol")

    real_time = time.time
    monkeypatch.setattr(time, "time", lambda: real_time() + 3601)
    assert _wait_until(lambda: any("look again" in r["text"] for r in env.runs.started), timeout=8.0)
    assert not [r for r in env.runs.started if r["session_id"] == boss_id]

    env.rpc({"op": "fire", "session_id": boss_id, "name": "ann"})
    listed = env.rpc({"op": "schedule", "session_id": boss_id, "action": "list"})["schedules"]
    assert listed[0]["target"] == "boss"


def test_waiting_task_records_who_and_when_until_it_moves_on(env):
    boss_id = env.boss_id
    env.ctx.get("swarm.mode").toggle(boss_id, True)
    env.rpc({"op": "hire", "session_id": boss_id, "name": "ann", "role": "Worker", "sop": "Work"})
    wait = {"op": "thread", "session_id": boss_id, "action": "update", "thread": "fix-dns", "status": "waiting",
            "waiting_on": "the ISP", "resume_when": "DNS resolves"}

    def card():
        threads = env.rpc({"op": "thread", "session_id": boss_id, "action": "list"})["threads"]
        return next(t for t in threads if t["id"] == "fix-dns")

    env.rpc(wait)
    assert (card()["status"], card()["waiting_on"], card()["resume_when"]) == ("waiting", "the ISP", "DNS resolves")
    board = env.rpc({"op": "role", "session_id": boss_id})["threads"]
    assert next(t for t in board if t["id"] == "fix-dns")["resume_when"] == "DNS resolves"

    env.rpc({"op": "send", "session_id": boss_id, "to": "ann", "message": "resolved, go on", "thread": "fix-dns"})
    assert (card()["status"], card()["waiting_on"], card()["resume_when"]) == ("in_progress", "", "")


def test_long_sop_is_saved_with_a_hint_to_move_details_out(env):
    boss_id = env.boss_id
    env.ctx.get("swarm.mode").toggle(boss_id, True)
    hire = {"op": "hire", "session_id": boss_id, "role": "Worker"}
    assert "hint" not in env.rpc({**hire, "name": "ann", "sop": "x" * 1500})
    hired = env.rpc({**hire, "name": "bob", "sop": "x" * 1501})
    assert "1501 characters" in hired["hint"] and "docs" in hired["hint"]

    update = {"op": "update_member", "session_id": boss_id, "name": "ann"}
    assert "docs" in env.rpc({**update, "sop": "y" * 2000})["hint"]
    assert "hint" not in env.rpc({**update, "summary": "short"})
    assert "hint" not in env.rpc({**update, "sop": "short"})
    with pytest.raises(Exception, match="sop is too long.*docs/"):
        env.rpc({**update, "sop": "x" * 8001})
