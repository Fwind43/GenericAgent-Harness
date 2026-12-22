"""Model endpoints use synthetic keys and an isolated loopback server."""
import json
from types import SimpleNamespace

from ga_harness.sessions import Sessions

from tests.test_models import make_models
from tests.test_ui_web import _start, _req, _wait_idle


def test_model_http_roundtrip_busy_and_errors(tmp_path):
    rt, fe, off, base = _start(tmp_path)
    fe.models = make_models(tmp_path)
    try:
        status, state = _req(base + "api/state")
        assert status == 200 and state["models"]["current"] == 0
        status, cfg = _req(base + "api/models/config")
        assert status == 200 and cfg["writable"]
        assert "test-secret" not in json.dumps(cfg)
        body = {"action": "save", "key": "native_claude_config_two",
                "revision": cfg["revision"], "values": {
                    "name": "Two", "model": "test-two", "apikey": "http-synthetic-key",
                    "apibase": "https://example.invalid/v1"}}
        assert _req(base + "api/models/config", body, {"Origin": "https://foreign.invalid"})[0] == 403
        status, saved = _req(base + "api/models/config", body)
        assert status == 200 and len(saved["state"]["models"]["items"]) == 2
        assert "http-synthetic-key" not in json.dumps(saved)
        assert _req(base + "api/models/config", body)[0] == 409
        assert _req(base + "api/models/select", {"id": 1})[1]["models"]["current"] == 1
        assert _req(base + "api/models/select", {"id": True})[0] == 400
        original = fe.models.source.file.read_bytes()
        assert _req(base + "api/run", {"task": "wait"})[0] == 202
        # 0f21f5f: a pick made during a run is queued for the next message, not rejected.
        status, queued = _req(base + "api/models/select", {"id": 0})
        assert status == 200 and queued["queued"] == {"model": 0}
        assert queued["models"]["current"] == 1
        assert _req(base + "api/models/select", {"id": 99})[0] == 400
        body["revision"] = saved["config"]["revision"]
        body["values"]["model"] = "test-revised"
        live = fe.models.agent.llmclient
        status, pending = _req(base + "api/models/config", body)
        assert status == 200 and pending["state"]["running"]
        assert pending["config"]["revision"] != body["revision"]
        assert fe.models.source.file.read_bytes() != original
        assert fe.models.agent.llmclient is live and live.backend.model == "test-two"
        assert _req(base + "api/models/config", body)[0] == 409  # stale despite being busy
        body["revision"] = pending["config"]["revision"]
        assert _req(base + "api/abort", {})[0] == 202
        idle = _wait_idle(base)
        assert not idle["running"]
        assert fe.models.agent.llmclients[1].backend.model == "test-revised"
        assert _req(base + "api/state")[1]["models"]["current"] == 0
        assert "queued" not in _req(base + "api/state")[1]
        assert _req(base + "api/models/select", {"id": 0})[0] == 200
        body.update(action="delete")
        status, deleted = _req(base + "api/models/config", body)
        assert status == 200 and len(deleted["config"]["entries"]) == 1
    finally:
        off()
        rt.dispose()


def test_parallel_page_settings_and_queued_model_survive_reorder(tmp_path):
    rt, fe, off, base = _start(tmp_path)
    try:
        fe.models = make_models(tmp_path)
        fe.models.change({"action": "save", "key": "native_oai_config_two",
                          "revision": fe.models.config()["revision"], "values": {
                              "name": "Two", "model": "test-two", "apikey": "synthetic-key",
                              "apibase": "https://example.invalid/v1"}})
        agent = fe.models.agent
        agent.history = []
        host, other = agent.llmclients
        host._gah_key, other._gah_key = "native_oai_config_one", "native_oai_config_two"
        fe.ctx.provide("ga.agent", agent)
        store = fe.sessions = Sessions(agent, tmp_path / "sessions.sqlite3")
        store.parallel = True
        fe.runs = SimpleNamespace(active_for=lambda sid: None, listing=lambda: [])
        first = store.current()["id"]
        agent.gah_reasoning_effort = "low"
        store.remember(effort="low")
        second = store.create(title="Second")["id"]
        page = {"X-GAH-Session": second}
        assert _req(base + "api/models/select", {"id": 1}, page)[1]["models"]["current"] == 1
        assert _req(base + "api/effort", {"effort": "high"}, page)[1]["effort"]["current"] == "high"
        state = _req(base + "api/state")[1]
        assert state["session_id"] == first and state["models"]["current"] == 0
        assert state["effort"]["current"] == "low"
        assert agent.llmclient is host and agent.gah_reasoning_effort == "low"

        store.active.add(second)
        assert _req(base + "api/models/select", {"id": 0}, page)[1]["queued"] == {"model": 0}
        assert "queued" not in _req(base + "api/models/select", {"id": 1}, page)[1]
        assert _req(base + "api/models/select", {"id": 0}, page)[0] == 200
        assert _req(base + "api/effort", {"effort": "low"}, page)[0] == 200
        agent.llmclients.reverse()
        assert _req(base + "api/state", headers=page)[1]["queued"] == {"model": 1, "effort": "low"}
        assert "queued" not in _req(base + "api/state")[1]
        # A follow-up run already took the session: the picks wait for its end.
        fe._apply_queued(second)
        assert _req(base + "api/state", headers=page)[1]["queued"] == {"model": 1, "effort": "low"}
        store.active.remove(second)
        fe._apply_queued(second)
        assert store.state_of(second)["model_key"] == host._gah_key
        assert store.state_of(second)["effort"] == "low"
        assert "queued" not in _req(base + "api/state", headers=page)[1]
    finally:
        off()
        rt.dispose()
