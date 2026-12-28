"""acp-agents: clean WorkerUserError surfacing, sanitization, and inactivity timeout behavior."""
from __future__ import annotations

import importlib.util
from pathlib import Path
from queue import Queue
import threading
import time
from types import SimpleNamespace

import pytest

from ga_harness.run_output import apply_event
from ga_harness.worker import WorkerUserError

ROOT = Path(__file__).resolve().parent.parent
ACP_MAIN = ROOT / "ga_harness" / "plugins" / "acp-agents" / "main.py"
CONDUCTOR_MAIN = ROOT / "ga_harness" / "plugins" / "conductor" / "main.py"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def acp():
    return _load("gah_acp_errors_timeout_test", ACP_MAIN)


@pytest.fixture(scope="module")
def conductor():
    return _load("gah_conductor_errors_timeout_test", CONDUCTOR_MAIN)


def _bare_client(acp, *, timeout=10, is_busy=None):
    client = object.__new__(acp.Acp)
    client.timeout = timeout
    client.stopped = lambda: False
    client.on_update = None
    client.permission = "allow"
    client.is_busy = is_busy
    client.session = "sess-1"
    client.mute = False
    client.serial = 0
    client.stderr = ["secret-stderr-line token=sk-live-secret999999 /home/private/key"]
    client.caps = {}
    client.inbox = Queue()
    client.sent = []
    client.send = lambda **fields: client.sent.append(fields)
    client.proc = SimpleNamespace(poll=lambda: None)
    return client


def test_sanitize_user_detail_redacts_secrets_and_urls(acp):
    raw = (
        "upstream 401 Bearer eyJhbGciOiJIUzI1NiJ9.secret "
        "sk-abc1234567890 api_key=mysecret123 "
        "https://alice:topsecret@relay.example.invalid/v1?token=xyz987\nnext"
    )
    safe = acp._sanitize_user_detail(raw)
    for leaked in ("eyJhbGciOiJIUzI1NiJ9", "sk-abc1234567890", "mysecret123", "topsecret", "xyz987"):
        assert leaked not in safe
    assert "401" in safe and "[redacted]" in safe
    assert "\n" not in safe


def test_prompt_timeout_sends_cancel_hides_stderr_and_is_retryable_in_conductor(acp, conductor):
    client = _bare_client(acp, timeout=0.05)
    with pytest.raises(acp.AcpError) as exc_info:
        client.request("session/prompt", {"sessionId": "sess-1", "prompt": []})

    err = exc_info.value
    # Best-effort session/cancel was sent before failing.
    assert any(m.get("method") == "session/cancel" for m in client.sent)
    # Full diagnostic message keeps stderr for worker logs; user_message never leaks stderr.
    assert "secret-stderr-line" in str(err)
    assert "secret-stderr-line" not in (err.user_message or "")
    assert "sk-live-secret999999" not in (err.user_message or "")
    assert "session/prompt timed out after 0.05s without progress" in err.user_message
    assert "ACP plugin settings" in err.user_message

    # Conductor classifies timeout as retryable model_unavailable.
    assert conductor._failure({"status": "error", "error": f"[Antigravity] {err.user_message}"}) == {
        "failure_kind": "model_unavailable",
        "retryable": True,
    }


def test_request_refreshes_deadline_while_busy_and_supports_unlimited_timeout(acp):
    busy = [True]
    client = _bare_client(acp, timeout=0.15, is_busy=lambda: busy[0])

    def finish_later():
        time.sleep(0.28)  # longer than 0.15s timeout, kept alive by is_busy()
        busy[0] = False
        client.inbox.put({"id": 1, "result": {"stopReason": "end_turn"}})

    threading.Thread(target=finish_later, daemon=True).start()
    assert client.request("session/prompt", {"sessionId": "sess-1", "prompt": []}) == {"stopReason": "end_turn"}

    # timeout=0 disables inactivity deadline on session/prompt, while control methods remain bounded.
    unlimited = _bare_client(acp, timeout=0)
    assert unlimited._control_timeout(180) == 180
    threading.Timer(0.12, lambda: unlimited.inbox.put({"id": 1, "result": {"stopReason": "end_turn"}})).start()
    assert unlimited.request("session/prompt", {"sessionId": "sess-1", "prompt": []}) == {"stopReason": "end_turn"}


def _tool_update(kind, status):
    return {"method": "session/update", "params": {"sessionId": "sess-1", "update": {
        "sessionUpdate": kind, "toolCallId": "bg-1", "status": status}}}


def test_silent_background_tool_call_keeps_the_prompt_alive(acp):
    client = _bare_client(acp, timeout=0.15)
    client.inbox.put(_tool_update("tool_call", "in_progress"))
    client.inbox.put({"method": "session/update", "params": {"sessionId": "sess-1", "update": {
        "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "waiting"}}}})
    threading.Timer(0.4, lambda: client.inbox.put({"id": 1, "result": {"stopReason": "end_turn"}})).start()
    assert client.request("session/prompt", {}) == {"stopReason": "end_turn"}
    assert not any(m.get("method") == "session/cancel" for m in client.sent)


@pytest.mark.parametrize("status", ["completed", "failed"])
def test_finished_tool_call_restores_the_inactivity_timeout(acp, status):
    client = _bare_client(acp, timeout=0.05)
    client.inbox.put(_tool_update("tool_call", "in_progress"))
    client.inbox.put(_tool_update("tool_call_update", status))
    with pytest.raises(acp.AcpError, match="without progress"):
        client.request("session/prompt", {})


def test_unfinished_tool_call_silence_is_bounded(acp, monkeypatch):
    monkeypatch.setattr(acp, "TOOL_SILENCE_LIMIT", 0.2)
    client = _bare_client(acp, timeout=0.05)
    client.inbox.put(_tool_update("tool_call", "in_progress"))
    started = time.monotonic()
    with pytest.raises(acp.AcpError, match="without progress"):
        client.request("session/prompt", {})
    assert time.monotonic() - started >= 0.2


SUBAGENT_TOOL_ID = "95fb8d21-0000-4000-8000-000000000001:call_1"


def _named_tool_update(kind, status, tid, title=None):
    update = {"sessionUpdate": kind, "toolCallId": tid, "status": status}
    if title is not None:
        update["title"] = title
    return {"method": "session/update", "params": {"sessionId": "sess-1", "update": update}}


@pytest.mark.parametrize("tid,title", [
    ("call_1", "Run invoke_subagent"),
    ("call_1", "invoke_subagent"),
    (SUBAGENT_TOOL_ID, "Run read_file"),
])
def test_silent_subagent_keeps_the_prompt_alive(acp, tid, title):
    client = _bare_client(acp, timeout=0.15)
    client.inbox.put(_named_tool_update("tool_call", "in_progress", tid, title))
    client.inbox.put(_named_tool_update("tool_call_update", "completed", tid))
    threading.Timer(0.6, lambda: client.inbox.put({"id": 1, "result": {"stopReason": "end_turn"}})).start()
    assert client.request("session/prompt", {}) == {"stopReason": "end_turn"}
    assert not any(m.get("method") == "session/cancel" for m in client.sent)


@pytest.mark.parametrize("title,status", [
    ("Run invoke_subagent", "failed"),
    ("grep invoke_subagent main.py", "completed"),
])
def test_calls_without_a_live_subagent_keep_the_inactivity_timeout(acp, title, status):
    client = _bare_client(acp, timeout=0.05)
    client.inbox.put(_named_tool_update("tool_call", "in_progress", "call_1", title))
    client.inbox.put(_named_tool_update("tool_call_update", status, "call_1"))
    with pytest.raises(acp.AcpError, match="without progress"):
        client.request("session/prompt", {})


def test_subagent_silence_is_bounded(acp, monkeypatch):
    monkeypatch.setattr(acp, "TOOL_SILENCE_LIMIT", 0.4)
    client = _bare_client(acp, timeout=0.05)
    client.inbox.put(_named_tool_update("tool_call", "completed", "call_1", "Run invoke_subagent"))
    started = time.monotonic()
    with pytest.raises(acp.AcpError, match="without progress"):
        client.request("session/prompt", {})
    assert time.monotonic() - started >= 0.4


def test_direct_request_surfaces_worker_user_error_without_polluting_reply(acp, monkeypatch, tmp_path):
    events = []

    class Bridge:
        cancelled = threading.Event()

        def call(self, service, body=None, timeout=None):
            if "handoff" in (body or {}):
                return {}
            return {"enabled": True, "agent": "agy", "model": "gemini-4-neon", "effort": ""}

    class Ctx:
        def get(self, key):
            return {"run.host": Bridge(), "run.context": {"workspace": str(tmp_path)}}.get(key)

        def emit(self, name, data):
            events.append((name, data))

    class FailingAcp:
        def __init__(self, spec, cwd, timeout=1800, stopped=None, on_update=None, permission="allow", is_busy=None):
            self.on_update = on_update
            self.session = "agy-sess-1"
            self.timeout = timeout

        def initialize(self):
            pass

        def open(self, cwd, session_id=None, mcp_servers=None):
            return {}, False

        def request(self, method, params, timeout=None):
            if method == "session/prompt":
                self.on_update({"sessionUpdate": "agent_message_chunk",
                                "content": {"type": "text", "text": "Downloading OmniVoice..."}})
                self.on_update({"sessionUpdate": "tool_call", "toolCallId": "t1",
                                "title": "download", "status": "in_progress"})
                raise acp.AcpError(
                    "session/prompt timed out after 600s without progress\nsecret-stderr sk-leak123456",
                    user_message="session/prompt timed out after 600s without progress; send a message to continue, or raise timeout in ACP plugin settings",
                )
            return {}

        def close(self):
            pass

    monkeypatch.setattr(acp, "Acp", FailingAcp)

    with pytest.raises(WorkerUserError) as exc_info:
        acp.direct_request(Ctx(), {"timeout": 600}, {"query": "go", "source": "user"}, lambda r: "unused")

    err = exc_info.value
    assert err.user_message.startswith("[Antigravity · gemini-4-neon] session/prompt timed out after 600s without progress")
    assert "sk-leak123456" not in err.user_message

    # Partial reply stays clean (no duplicated error text appended into prose), open tool fails, no empty trailing turn.
    messages = [{"role": "assistant", "status": "running"}]
    for name, data in events:
        apply_event(messages, name, data)
    msg = messages[0]
    assert len(msg["turns"]) == 1
    assert msg["turns"][0]["reply"] == "Downloading OmniVoice..."
    assert "timed out" not in msg["turns"][0]["reply"]
    assert msg["turns"][0]["tools"][0]["ok"] is False


def test_turn_finish_still_notes_non_error_stop_reason(acp):
    events = []
    ctx = SimpleNamespace(emit=lambda name, data: events.append((name, data)))
    turn = acp.Turn(ctx, "Antigravity · gemini-4-neon", agent="agy")
    turn.start()
    turn.update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "partial"}})
    reply = turn.finish("max_tokens", None, None)
    assert reply == "partial\n\n[Antigravity · gemini-4-neon] 已达到输出上限"


def _direct_ctx(call):
    class Bridge:
        cancelled = threading.Event()

    bridge = Bridge()
    bridge.call = call

    class Ctx:
        def get(self, key):
            return {"run.host": bridge}.get(key)

        def emit(self, name, data):
            pass

    return Ctx()


def test_direct_request_falls_back_to_ga_when_host_rpc_times_out(acp):
    from ga_harness.worker import RpcError

    seen = []

    def call(service, body=None, timeout=None):
        seen.append(timeout)
        raise RpcError(f"host did not answer {service!r} within {timeout}s")

    reply = acp.direct_request(_direct_ctx(call), {}, {"query": "hi", "source": "user"}, lambda r: "ga-native")
    assert reply == "ga-native"
    assert seen == [acp.DIRECT_RPC_TIMEOUT] and acp.DIRECT_RPC_TIMEOUT >= 30


def test_direct_request_timeout_on_mention_is_user_error_and_cancel_still_raises(acp):
    from ga_harness.worker import RpcError

    def slow(service, body=None, timeout=None):
        raise RpcError(f"host did not answer {service!r} within {timeout}s")

    with pytest.raises(WorkerUserError):
        acp.direct_request(_direct_ctx(slow), {}, {"query": "@claude hi", "source": "user"}, lambda r: "ga")

    def cancelled(service, body=None, timeout=None):
        raise RpcError("run was cancelled")

    with pytest.raises(RpcError, match="cancelled"):
        acp.direct_request(_direct_ctx(cancelled), {}, {"query": "hi", "source": "user"}, lambda r: "ga")
