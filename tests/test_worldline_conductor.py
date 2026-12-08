"""Worldline refuses to rewind or branch a conversation that is in conductor mode."""
import importlib.util
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

MAIN = Path(__file__).resolve().parents[1] / "ga_harness" / "plugins" / "worldline" / "main.py"
MESSAGES = [{"role": "user", "text": "hi"}, {"role": "assistant", "text": "hello"}]


def _load():
    spec = importlib.util.spec_from_file_location("gah_worldline_conductor_test", MAIN)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _routes(tmp_path, mode):
    """Apply the plugin against stubs and return its registered routes."""
    registered = {}

    def register(name, **kwargs):
        registered.update(kwargs["routes"])
        return object()

    sessions = SimpleNamespace(
        path=str(tmp_path / "sessions.db"), lock=threading.RLock(),
        get=lambda sid, **_: {"id": sid, "messages": list(MESSAGES), "state": {}},
        state_of=lambda sid: {})
    services = {
        "web.host": SimpleNamespace(frontend=SimpleNamespace(), register=register),
        "runs": SimpleNamespace(active_for=lambda sid: False),
        "sessions": sessions,
        "conductor.mode": mode,
    }
    ctx = SimpleNamespace(get=services.get, on=lambda *a, **k: None,
                          scope=SimpleNamespace(add=lambda item: None))
    _load().apply(ctx, {})
    return registered


def _post(routes, name, **body):
    return routes[("POST", name)]({"body": {"session_id": "s1", **body}})


@pytest.mark.parametrize("name", ["fork", "switch", "branch"])
def test_conductor_session_rejects_history_changes(tmp_path, name):
    mode = SimpleNamespace(enabled=lambda sid: sid == "s1")
    status, payload = _post(_routes(tmp_path, mode), name, index=0, branch_id="b1")
    assert status == 409
    assert "conductor mode" in payload["error"]


def test_conductor_session_can_still_list_variants(tmp_path):
    mode = SimpleNamespace(enabled=lambda sid: True)
    assert _post(_routes(tmp_path, mode), "list") == {"variants": {}}


@pytest.mark.parametrize("mode", [None, SimpleNamespace(enabled=lambda sid: False)])
def test_other_sessions_are_not_blocked(tmp_path, mode):
    """Without conductor mode the request gets past the guard and fails on its own input."""
    status, payload = _post(_routes(tmp_path, mode), "fork", index=1)
    assert status == 400
    assert payload["error"] == "index must point at a user message"
