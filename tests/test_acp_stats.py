"""acp-agents stats: normalized input/cache accounting, per-turn LLM timing, and legacy display."""
import importlib.util
from pathlib import Path

import pytest

from ga_harness.message_summary import message_stats
from ga_harness.run_output import apply_event

PLUGIN = Path(__file__).resolve().parent.parent / "ga_harness" / "plugins" / "acp-agents"


@pytest.fixture(scope="module")
def acp():
    spec = importlib.util.spec_from_file_location("gah_acp_agents_stats_test", PLUGIN / "main.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _Recorder:
    def __init__(self):
        self.events = []

    def emit(self, name, data):
        self.events.append((name, data))


def test_normalize_usage_by_agent_and_totals(acp):
    # Antigravity (agy): inputTokens excludes cachedReadTokens, even when inputTokens > cachedReadTokens.
    assert acp.normalize_usage(
        {"inputTokens": 179978, "cachedReadTokens": 2502631, "cachedWriteTokens": 0, "outputTokens": 25890},
        agent="agy",
    ) == {"input": 2682609, "output": 25890, "cache_read": 2502631, "cache_write": 0}
    assert acp.normalize_usage(
        {"inputTokens": 408013, "cachedReadTokens": 402663, "outputTokens": 2075},
        agent="agy",
    ) == {"input": 810676, "output": 2075, "cache_read": 402663, "cache_write": 0}
    assert acp.normalize_usage(
        {"inputTokens": 389966, "cachedReadTokens": 0, "outputTokens": 289},
        agent="agy",
    ) == {"input": 389966, "output": 289, "cache_read": 0, "cache_write": 0}

    # Claude Code (claude): Anthropic inputTokens excludes both cache read and cache write.
    assert acp.normalize_usage(
        {"inputTokens": 1200, "cachedReadTokens": 40000, "cachedWriteTokens": 5000, "outputTokens": 800, "totalTokens": 47000},
        agent="claude",
    ) == {"input": 46200, "output": 800, "cache_read": 40000, "cache_write": 5000}

    # Codex (OpenAI): inputTokens already includes cachedReadTokens (totalTokens = input + output).
    assert acp.normalize_usage(
        {"inputTokens": 50000, "cachedReadTokens": 40000, "outputTokens": 1000, "thoughtTokens": 300, "totalTokens": 51000},
        agent="codex",
    ) == {"input": 50000, "output": 1000, "cache_read": 40000, "cache_write": 0}

    # Unknown agent: detect exclusive input via totalTokens or raw_in < cache.
    assert acp.normalize_usage(
        {"inputTokens": 20000, "cachedReadTokens": 10000, "cachedWriteTokens": 5000, "outputTokens": 1000, "totalTokens": 36000},
        agent="custom",
    ) == {"input": 35000, "output": 1000, "cache_read": 10000, "cache_write": 5000}
    assert acp.normalize_usage(
        {"inputTokens": 5000, "cachedReadTokens": 40000, "outputTokens": 500},
        agent="custom",
    ) == {"input": 45000, "output": 500, "cache_read": 40000, "cache_write": 0}

    assert acp.normalize_usage({}, agent="agy") is None
    assert acp.normalize_usage(None, agent="agy") is None


def test_turn_splits_llm_timing_from_tools_and_emits_usage_total(acp, monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(acp.time, "monotonic", lambda: clock[0])

    ctx = _Recorder()
    turn = acp.Turn(ctx, "Antigravity · gemini-4-neon", agent="agy")
    turn.start()

    # Turn 1: 7.5s TTFT, 12.0s total LLM time before calling two parallel tools.
    clock[0] = 107.5
    turn.update({"sessionUpdate": "agent_thought_chunk", "content": {"type": "text", "text": "thinking"}})
    clock[0] = 112.0
    turn.update({"sessionUpdate": "tool_call", "toolCallId": "a", "title": "cmd_a", "status": "in_progress"})
    clock[0] = 112.5
    turn.update({"sessionUpdate": "tool_call", "toolCallId": "b", "title": "cmd_b", "status": "in_progress"})
    # Parallel tools finish at 116.0 (4.0s) and 120.0 (7.5s). Tool wall time = 8.0s.
    clock[0] = 116.0
    turn.update({"sessionUpdate": "tool_call_update", "toolCallId": "a", "status": "completed", "content": "ok"})
    clock[0] = 120.0
    turn.update({"sessionUpdate": "tool_call_update", "toolCallId": "b", "status": "completed", "content": "ok"})

    # Turn 2: LLM starts at 120.0, first chunk at 124.0 (4.0s TTFT), finishes at 130.0 (10.0s LLM).
    clock[0] = 124.0
    turn.update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "final answer"}})
    clock[0] = 130.0
    turn.finish(
        "end_turn",
        {"inputTokens": 180000, "cachedReadTokens": 2500000, "cachedWriteTokens": 0, "outputTokens": 26000},
    )

    messages = [{"role": "assistant", "status": "running", "model": "acp:agy:gemini-4-neon"}]
    for name, data in ctx.events:
        apply_event(messages, name, data)
    msg = messages[0]

    assert len(msg["turns"]) == 2
    assert msg["turns"][0]["llm"] == {"seconds": 12.0, "ttft": 7.5}
    assert msg["turns"][1]["llm"] == {"seconds": 10.0, "ttft": 4.0}
    # No per-turn usage; run-level normalized usage lives on message["usage"] via usage.total.
    assert all("usage" not in t for t in msg["turns"])
    assert msg["usage"] == {"calls": 2, "input": 2680000, "output": 26000, "cache_read": 2500000, "cache_write": 0}

    stats = message_stats(msg)
    assert stats["llm"] == pytest.approx(22.0)  # 12.0 + 10.0 (never includes tool time)
    assert stats["tools"] == pytest.approx(11.5)  # 4.0 + 7.5
    assert stats["input"] == 2680000
    assert stats["cached"] == 2500000
    assert stats["output"] == 26000
    assert stats["gen_out"] == 0 and stats["gen_sec"] == 0


def test_turn_forced_tool_close_does_not_fabricate_zero_ttft(acp, monkeypatch):
    clock = [50.0]
    monkeypatch.setattr(acp.time, "monotonic", lambda: clock[0])

    ctx = _Recorder()
    turn = acp.Turn(ctx, "Antigravity", agent="agy")
    turn.start()
    clock[0] = 55.0
    turn.update({"sessionUpdate": "tool_call", "toolCallId": "t1", "title": "run", "status": "in_progress"})
    # Tool never emits completed before next turn's text arrives at 65.0.
    clock[0] = 65.0
    turn.update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "done"}})
    clock[0] = 70.0
    turn.finish("end_turn", None)

    messages = [{"role": "assistant", "status": "running", "model": "acp:agy"}]
    for name, data in ctx.events:
        apply_event(messages, name, data)
    turns = messages[0]["turns"]
    assert turns[0]["llm"] == {"seconds": 5.0, "ttft": 5.0}
    assert turns[1]["llm"] == {"seconds": 5.0, "ttft": None}


def test_message_stats_repairs_legacy_acp_agy_message():
    # Exact persisted shape from pre-fix acp:agy runs.
    legacy = {
        "role": "assistant",
        "status": "done",
        "model": "acp:agy:gemini-4-neon",
        "turns": [
            {"turn": 1, "reply": "", "tools": [{"name": "cmd", "seconds": 100.0}]},
            {"turn": 2, "reply": "", "tools": [{"name": "cmd", "seconds": 133.7}]},
            {
                "turn": 3,
                "reply": "all done",
                "tools": [],
                "llm": {"seconds": 562.734, "ttft": 7.516},
                "usage": {"calls": None, "input": 179978, "output": 25890, "cache_read": 2502631, "cache_write": 0},
            },
        ],
    }
    stats = message_stats(legacy)
    assert stats["tools"] == pytest.approx(233.7)
    assert stats["llm"] == pytest.approx(562.734 - 233.7)
    assert stats["llm"] + stats["tools"] == pytest.approx(562.734)
    assert stats["ttft"] == pytest.approx(7.516)
    assert stats["ttft_n"] == 1
    assert stats["input"] == 179978 + 2502631
    assert stats["cached"] == 2502631
    assert stats["output"] == 25890
    assert stats["gen_out"] == 0 and stats["gen_sec"] == 0
    assert stats["usage_seen"] is True


def test_sessions_invalidates_stale_acp_stats_cache_on_upgrade(tmp_path):
    import json
    import sqlite3

    from ga_harness.message_summary import MessageTail
    from ga_harness.sessions import Sessions
    from tests.test_sessions import agent

    db_path = tmp_path / "sessions.sqlite3"
    s1 = Sessions(agent(), db_path)
    sid = s1.current()["id"]
    msgs = []
    for i in range(8):
        msgs.append({"role": "user", "status": "done", "text": f"q{i}"})
        msgs.append({
            "role": "assistant", "status": "done", "model": "acp:agy:gemini-4-neon", "text": f"a{i}",
            "turns": [{"turn": 1, "reply": f"a{i}", "tools": [],
                       "llm": {"seconds": 10.0, "ttft": 2.0},
                       "usage": {"calls": None, "input": 1000, "output": 100, "cache_read": 9000, "cache_write": 0}}],
        })
    s1.save(msgs)
    s1.close()

    # Simulate a pre-upgrade DB that had cached broken un-normalized stats (>100% cache hit) and no stats_version.
    with sqlite3.connect(db_path) as db:
        db.execute("DELETE FROM meta WHERE key='stats_version'")
        db.execute(
            "UPDATE session_stats SET stats=? WHERE session_id=?",
            (json.dumps({"runs": 8, "steps": 8, "llm": 80, "tools": 0, "ttft": 16, "ttft_n": 8,
                         "gen_out": 800, "gen_sec": 64, "input": 8000, "output": 800, "cached": 72000,
                         "usage_n": 8, "usage_seen": True}), sid),
        )
        db.execute("UPDATE session_previews SET preview=replace(preview, '\"input\":10000', '\"input\":1000')")

    s2 = Sessions(agent(), db_path)
    try:
        row = s2.get(sid, tail=MessageTail(4))
        hs = row["history_stats"]
        assert hs["cached"] <= hs["input"]
        assert hs["input"] == 60000  # 6 historical assistant turns * (1000 + 9000)
        assert hs["cached"] == 54000
        assert hs["gen_out"] == 0 and hs["gen_sec"] == 0
    finally:
        s2.close()
