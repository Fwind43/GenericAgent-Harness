"""Idle reflect polls must not rewrite the owner's store; real changes must."""
import importlib.util
import json
from pathlib import Path
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "ga_harness" / "plugins" / "conductor-reflect" / "reflections.py"

SCRIPT = """
from pathlib import Path
HERE = Path(__file__).parent
INTERVAL = 1
count = 0

def check():
    global count
    count += 1
    (HERE / "count.txt").write_text(str(count))
    return "event" if (HERE / "fire").exists() else None
"""


def _load():
    spec = importlib.util.spec_from_file_location("gah_reflect_persist_test_mod", SOURCE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _wait(predicate, timeout=20):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.05)
    raise AssertionError("condition not reached")


def test_only_real_changes_are_saved(tmp_path):
    script = tmp_path / "watch.py"
    script.write_text(SCRIPT, encoding="utf-8")
    counter = tmp_path / "count.txt"
    records, lock, saves = {}, threading.RLock(), []

    def publish():
        with lock:
            saves.append(json.loads(json.dumps(records)))

    def checks():
        try:
            return int(counter.read_text() or 0)
        except (OSError, ValueError):
            return 0

    reflections = _load().Reflections(records, tmp_path / "reflect", lock, publish, lambda parent: None)
    try:
        item = reflections.operation({"action": "start", "session_id": "s1", "path": str(script)})
        # The first check may change the interval, which is worth saving.
        _wait(lambda: checks() >= 2)
        before = len(saves)
        seen = checks()
        _wait(lambda: checks() >= seen + 3)
        assert len(saves) == before

        (tmp_path / "fire").write_text("")
        _wait(lambda: len(saves) > before)
        saved = saves[-1][item["id"]]
        assert saved["status"] == "pending"
        assert saved["message"] == "event"
    finally:
        reflections.close()
