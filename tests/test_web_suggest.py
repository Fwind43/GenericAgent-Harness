"""web-suggest host side: real child processes run a stand-in predict.py, never a model."""
import importlib.util
import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

MAIN = Path(__file__).resolve().parents[1] / "ga_harness" / "plugins" / "web-suggest" / "main.py"

# The snapshot's "system" picks the behaviour; the payload is saved for assertions.
CHILD = '''
import json, sys, time
payload = json.loads(sys.stdin.buffer.read().decode("utf-8"))
open("payload.json", "w", encoding="utf-8").write(json.dumps(payload))
mode = payload["system"]
if mode == "hang":
    time.sleep(60)
print("provider noise")
if mode != "silent":
    out = {"error": "RuntimeError"} if mode == "error" else {"text": " \\u7ee7\\u7eed "}
    print("GAH_SUGGEST " + json.dumps(out))
'''


class FakeSessions:
    def __init__(self):
        self.states = {"s1": {"model_key": "a", "model": "m1"}}

    def state_of(self, sid):
        if sid not in self.states:
            raise ValueError("session not found")
        return dict(self.states[sid])


@pytest.fixture
def env(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("web_suggest_main", MAIN)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    here, root = tmp_path / "plugin", tmp_path / "ga"
    here.mkdir()
    root.mkdir()
    (here / "predict.py").write_text(CHILD, encoding="utf-8")
    monkeypatch.setattr(mod, "HERE", here)
    changed = threading.Semaphore(0)
    sessions = FakeSessions()
    config = {"auto": True}
    store = mod.Suggestions(sessions, SimpleNamespace(_seed_selection=lambda state: state),
                            lambda sid: changed.release(), lambda: config["auto"])
    yield SimpleNamespace(mod=mod, store=store, sessions=sessions, config=config, changed=changed, root=root)
    store.close()


def finish(env, mode="ok", *, source="user", status="done", rid="r1", finished="r1", **extra):
    body = {"ga_root": str(env.root), "system": mode, "tools": [{"name": "t"}], **extra}
    env.store.receive(body, SimpleNamespace(session_id="s1", run_id=rid))
    env.store.finished({"session_id": "s1", "run_id": finished, "run": {"source": source, "status": status}})


def wait_until(check, timeout=15):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.02)
    return False


def running(env):
    """The live child, once it has read its payload."""
    job = env.store.jobs.get("s1")
    return job if job and job.process and (env.root / "payload.json").exists() else None


def test_suggestion_uses_the_run_snapshot(env):
    finish(env)
    assert env.changed.acquire(timeout=15)
    assert env.store.current("s1") == {"text": "\u7ee7\u7eed"}
    payload = json.loads((env.root / "payload.json").read_text(encoding="utf-8"))
    assert payload["system"] == "ok" and payload["tools"] == [{"name": "t"}]
    assert payload["session_id"] == "s1" and payload["state"]["model"] == "m1"
    assert not env.store.jobs


@pytest.mark.parametrize("case", [
    {"source": "scheduler"}, {"status": "error"}, {"status": "cancelled"}, {"finished": "r2"}])
def test_other_runs_are_ignored(env, case):
    finish(env, **case)
    assert not env.store.jobs and not env.store.snapshots


def test_run_without_a_snapshot_or_with_the_setting_off_is_ignored(env):
    env.store.finished({"session_id": "s1", "run_id": "r1", "run": {"source": "user", "status": "done"}})
    assert not env.store.jobs
    env.config["auto"] = False
    finish(env)
    assert not env.store.jobs


def test_turning_the_setting_off_hides_a_ready_suggestion(env):
    finish(env)
    assert env.changed.acquire(timeout=15)
    env.config["auto"] = False
    assert env.store.current("s1") == {"text": ""}


def test_quick_follow_up_never_starts_a_child(env):
    finish(env)
    job = env.store.jobs["s1"]
    env.store.started({"session_id": "s1"})
    assert job.cancelled.is_set()
    time.sleep(1.5)
    assert job.process is None and not (env.root / "payload.json").exists()


@pytest.mark.parametrize("stop", ["started", "close"])
def test_new_message_or_unload_kills_the_child(env, stop):
    finish(env, "hang")
    assert wait_until(lambda: running(env))
    job = env.store.jobs["s1"]
    env.store.started({"session_id": "s1"}) if stop == "started" else env.store.close()
    assert wait_until(lambda: job.process.poll() is not None, 5)
    assert env.store.current("s1") == {"text": ""}
    assert not env.changed.acquire(timeout=0.3)


def test_new_message_clears_a_ready_suggestion(env):
    finish(env)
    assert env.changed.acquire(timeout=15)
    env.store.started({"session_id": "s1"})
    assert env.changed.acquire(timeout=1)
    assert env.store.current("s1") == {"text": ""}


@pytest.mark.parametrize("change", ["model", "deleted"])
def test_model_change_or_deleted_chat_drops_the_suggestion(env, change):
    finish(env)
    assert env.changed.acquire(timeout=15)
    if change == "model":
        env.sessions.states["s1"]["model"] = "m2"
    else:
        env.sessions.states.clear()
    assert env.store.current("s1") == {"text": ""}
    assert "s1" not in env.store.results


def test_timeout_kills_the_child(env, monkeypatch):
    monkeypatch.setattr(env.mod, "TIMEOUT", 1)
    job = env.mod.Job()
    assert job.run({"ga_root": str(env.root), "system": "hang"}) == {"error": "timeout"}
    assert job.process.poll() is not None


@pytest.mark.parametrize("mode", ["error", "silent"])
def test_failed_prediction_shows_nothing(env, mode):
    finish(env, mode)
    assert env.changed.acquire(timeout=15)
    assert env.store.current("s1") == {"text": ""}


def test_old_ga_reports_unsupported_without_a_child(env):
    finish(env, unsupported=True)
    assert env.changed.acquire(timeout=15)
    assert env.store.current("s1") == {"text": "", "unsupported": True}
    assert not (env.root / "payload.json").exists()
