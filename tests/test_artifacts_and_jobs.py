"""Tests for #35 (artifact_stat) and #33 (conductor scheduler non-retry)."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS_MAIN = ROOT / "ga_harness" / "plugins" / "ga-artifacts" / "main.py"
CONDUCTOR_MAIN = ROOT / "ga_harness" / "plugins" / "conductor" / "main.py"
REFLECT_MOD = ROOT / "ga_harness" / "plugins" / "conductor-reflect" / "reflections.py"


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


artifacts_mod = _load("gah_ga_artifacts_test_mod", ARTIFACTS_MAIN)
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
