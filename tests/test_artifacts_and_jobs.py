"""Tests for #35 (artifact_stat), #36 (background jobs + code_run promotion), and #33 (conductor scheduler non-retry)."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from ga_harness.jobs import JobManager

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS_MAIN = ROOT / "ga_harness" / "plugins" / "ga-artifacts" / "main.py"
JOBS_PLUGIN_MAIN = ROOT / "ga_harness" / "plugins" / "ga-jobs" / "main.py"
CONDUCTOR_MAIN = ROOT / "ga_harness" / "plugins" / "conductor" / "main.py"
REFLECT_MOD = ROOT / "ga_harness" / "plugins" / "conductor-reflect" / "reflections.py"


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


artifacts_mod = _load("gah_ga_artifacts_test_mod", ARTIFACTS_MAIN)
jobs_plugin_mod = _load("gah_ga_jobs_test_mod", JOBS_PLUGIN_MAIN)
conductor_mod = _load("gah_conductor_sched_test_mod", CONDUCTOR_MAIN)
reflect_mod = _load("gah_reflect_sched_test_mod", REFLECT_MOD)


class FakeStepOutcome:
    def __init__(self, data, next_prompt=None, should_exit=False):
        self.data = data
        self.next_prompt = next_prompt
        self.should_exit = should_exit


class FakeCtx:
    def __init__(self, services):
        self.services = dict(services)
        self.handlers = {}
        self.cleanups = []
        self.scope = SimpleNamespace(add=self.cleanups.append)

    def get(self, name):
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
            fn()


def _wait_until(pred, timeout=10.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if pred():
            return True
        time.sleep(0.05)
    return pred()


def test_artifact_stat_hashes_batch_overwrite_and_tool_after(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "agent_loop", SimpleNamespace(StepOutcome=FakeStepOutcome))
    f1 = tmp_path / "clip.mp4"
    payload1 = b"video-bytes-v1-0123456789"
    f1.write_bytes(payload1)

    registered = {}

    class FakeTools:
        def register(self, schema, fn):
            name = schema["function"]["name"]
            registered[name] = (schema, fn)
            return lambda: registered.pop(name, None)

    ctx = FakeCtx({"ga.tools": FakeTools()})
    artifacts_mod.apply(ctx, {})
    fn = registered["artifact_stat"][1]
    handler = SimpleNamespace(cwd=str(tmp_path))

    # Single file stat matches md5[:16] and blake2b-8
    out1 = fn(handler, {"path": "clip.mp4"}, None)
    assert out1.next_prompt == "\n"
    d1 = json.loads(out1.data)
    assert d1["ok"] is True
    assert d1["size"] == len(payload1)
    assert d1["hash_algo"] == "md5[:16]"
    assert d1["md5_16"] == hashlib.md5(payload1).hexdigest()[:16]
    assert d1["hash"] == d1["md5_16"]
    assert d1["b2_8"] == hashlib.blake2b(payload1, digest_size=8).hexdigest()
    assert d1["changed"] is False and "mtime_iso" in d1

    # Overwrite file -> changed=True with previous identity
    payload2 = b"video-bytes-v2-completely-different"
    f1.write_bytes(payload2)
    os.utime(f1, (d1["mtime"] + 5, d1["mtime"] + 5))
    out2 = fn(handler, {"path": "clip.mp4"}, None)
    d2 = json.loads(out2.data)
    assert d2["ok"] is True and d2["changed"] is True
    assert d2["previous"]["md5_16"] == d1["md5_16"]
    assert d2["previous"]["size"] == len(payload1)
    assert d2["md5_16"] == hashlib.md5(payload2).hexdigest()[:16]

    # Batch stat including a missing path
    out3 = fn(handler, {"paths": ["clip.mp4", "missing.mp4"]}, None)
    d3 = json.loads(out3.data)
    assert d3["ok"] is False and len(d3["items"]) == 2
    assert d3["items"][0]["ok"] is True and d3["items"][0]["changed"] is False
    assert d3["items"][1]["ok"] is False and d3["items"][1]["exists"] is False

    # file_write tool_after attaches size and mtime_iso
    f2 = tmp_path / "notes.txt"
    f2.write_text("hello", encoding="utf-8")
    ret = FakeStepOutcome({"status": "success", "writed_bytes": 5}, next_prompt="\n")
    ctx.emit("ga.tool_after", {"tool_name": "file_write", "args": {"path": "notes.txt"}, "ret": ret, "self": handler})
    assert ret.data["size"] == 5 and "mtime_iso" in ret.data
    ctx.close()


def test_job_manager_lifecycle_and_stop(tmp_path):
    mgr = JobManager(tmp_path / "jobs")
    try:
        # 1. Start a fast python job that prints lines and exits 0
        started = mgr.start(
            "import time\nfor i in range(3):\n    print(f'line-{i}')\n",
            cwd=str(tmp_path),
            shell_type="python",
            name="quick-job",
            session_id="s1",
        )
        assert started["ok"] is True and started["pid"] > 0 and Path(started["log_path"]).parent == tmp_path / "jobs"
        jid = started["job_id"]
        assert _wait_until(lambda: not mgr.status(jid)["running"])
        st = mgr.status(jid, tail_lines=10)
        assert st["status"] == "done" and st["exit_code"] == 0
        assert "line-0" in st["tail"] and "line-2" in st["tail"]
        assert st["log_size"] > 0 and st["elapsed"] >= 0

        # 2. List jobs and reload registry from disk
        listed = mgr.list_jobs()
        assert any(j["job_id"] == jid and j["name"] == "quick-job" for j in listed["jobs"])
        mgr2 = JobManager(tmp_path / "jobs")
        st2 = mgr2.status(jid)
        assert st2["status"] == "done" and st2["exit_code"] == 0

        # 3. Start a long-running job and stop it cleanly
        long_job = mgr.start(
            "import time\nprint('started')\ntime.sleep(60)\n",
            cwd=str(tmp_path),
            shell_type="python",
            name="sleeper",
        )
        long_id = long_job["job_id"]
        assert _wait_until(lambda: "started" in mgr.status(long_id)["tail"])
        assert mgr.status(long_id)["running"] is True
        stopped = mgr.stop(long_id, force_after=1.0)
        assert stopped["ok"] is True and stopped["stopped"] is True and stopped["running"] is False
        assert mgr.status(long_id)["status"] == "stopped"
    finally:
        mgr.close(stop_running=True)


def test_ga_jobs_plugin_and_code_run_auto_promotion(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "agent_loop", SimpleNamespace(StepOutcome=FakeStepOutcome))
    mgr = JobManager(tmp_path / "jobs")
    orig_calls = []

    class FakeHandler:
        def __init__(self, cwd):
            self.cwd = cwd

        def do_code_run(self, args, response):
            orig_calls.append(args)
            return FakeStepOutcome("ran-sync", next_prompt="\n")

    registered = {}
    disabled = set()

    class FakeTools:
        cls = FakeHandler

        def disabled_names(self):
            return set(disabled)

        def register(self, schema, fn):
            name = schema["function"]["name"]
            registered[name] = (schema, fn)
            return lambda: registered.pop(name, None)

    class FakeHost:
        session_id = "s-jobs"

        def call(self, service, body, timeout=60.0):
            assert service == "jobs"
            return mgr.rpc(body)

    ctx = FakeCtx({"ga.tools": FakeTools(), "ga.agent": SimpleNamespace(), "run.host": FakeHost()})
    jobs_plugin_mod.apply(ctx, {})
    try:
        assert {"job_start", "job_status", "job_stop"} <= set(registered)
        handler = FakeHandler(str(tmp_path))

        # timeout <= 600 goes straight to original do_code_run
        sync_out = handler.do_code_run({"script": "print(1)", "timeout": 60}, None)
        assert sync_out.data == "ran-sync" and len(orig_calls) == 1

        # timeout > 600 is promoted automatically to a background job
        promo = handler.do_code_run({"script": "print('promoted-ok')", "timeout": 900}, None)
        assert promo.next_prompt == "\n"
        pdata = json.loads(promo.data)
        assert pdata["ok"] is True and pdata["promoted_from"] == "code_run"
        jid = pdata["job_id"]
        assert _wait_until(lambda: not json.loads(registered["job_status"][1](handler, {"job_id": jid}, None).data)["running"])
        sdata = json.loads(registered["job_status"][1](handler, {"job_id": jid}, None).data)
        assert sdata["exit_code"] == 0 and "promoted-ok" in sdata["tail"]

        # When code_run is disabled in ga-tools, wrapper must defer to original refuser
        disabled.add("code_run")
        refused = handler.do_code_run({"script": "print(1)", "timeout": 900}, None)
        assert refused.data == "ran-sync" and len(orig_calls) == 2
    finally:
        ctx.close()
        mgr.close(stop_running=True)
        assert FakeHandler.do_code_run.__name__ == "do_code_run"


def test_conductor_does_not_autopilot_retry_failed_scheduler_run(tmp_path):
    # Issue #33 question 3: a scheduler-triggered session whose run fails (e.g. 503)
    # must not enter Conductor's indefinite 30-minute Autopilot retry loop.
    from ga_harness.sessions import Sessions

    agent = SimpleNamespace(llmclient=None, history=[], raw=[])
    sessions = Sessions(agent, tmp_path / "sessions.sqlite3")
    chat = sessions.create(title="[定时] weekly", workspace=str(tmp_path))
    sid = chat["id"]

    class FakeRuns:
        def register_rpc(self, name, fn):
            return lambda: None

        def register_worker_plugin(self, name):
            return lambda: None

        def active_for(self, _sid):
            return None

        def get(self, _rid):
            return {"status": "error"}

    class FakeHost:
        frontend = SimpleNamespace(snapshot=lambda: {}, broadcast=lambda *a: None)

        def register(self, *a, **k):
            return lambda: None

    ctx = FakeCtx({
        "web.host": FakeHost(),
        "runs": FakeRuns(),
        "sessions": sessions,
        "conductor.reflect": reflect_mod.Reflections,
    })
    conductor_mod.apply(ctx, {})
    try:
        mode = ctx.get("conductor.mode")
        mode.set_active(sid, True)
        # Emit a failed scheduler run with a retryable 503 error
        rec = {"id": "run-503", "session_id": sid, "source": "scheduler",
               "status": "error", "error": "Model call failed: HTTP 503"}
        ctx.emit("run.finished", {"session_id": sid, "run_id": "run-503", "run": rec})
        snap = ctx.emit("web.snapshot", {"session_id": sid})
        prog = ((snap.get("conductor") or {}).get("view") or {}).get("progress") or (snap.get("conductor") or {}).get("progress") or {}
        assert prog.get("status") == "blocked"
        assert prog.get("next_continue_at") is None
    finally:
        ctx.close()
        sessions.close()
