import json
import time
import queue
from types import SimpleNamespace as NS

import pytest

from ga_harness.sessions import Sessions


def agent():
    client = NS(backend=NS(name="one", history=[]), last_tools="")
    return NS(history=[], handler=None, llmclient=client, llmclients=[client],
              task_queue=queue.Queue(), is_running=False, all_outputs=[])


def test_sessions_isolation_and_cold_restart(tmp_path):
    path = tmp_path / "sessions.sqlite3"
    raw = agent()
    store = Sessions(raw, path)
    first = store.current()["id"]
    raw.history = ["first history"]
    raw.llmclient.backend.history = [{"role": "user", "content": "first"}]
    raw.handler = NS(working={"key_info": "first memory", "passed_sessions": ["past"], "private": 1})
    messages = [{"role": "user", "text": "first"}]
    store.save(messages)
    second = store.change("new")["id"]
    assert first != second and raw.history == [] and raw.handler is None
    raw.history = ["second history"]
    store.save([{"role": "user", "text": "second"}])
    assert store.change("select", first)["messages"] == messages
    assert raw.history == ["first history"]
    assert raw.llmclient.backend.history[0]["content"] == "first"
    assert raw.handler.working == {"key_info": "first memory", "passed_sessions": ["past"]}
    raw.history.append("not persisted")
    restored = agent()
    cold = Sessions(restored, path)
    assert cold.current()["id"] == first
    assert restored.history == ["first history"]
    assert len(cold.listing()) == 2
    cold.change("rename", first, "renamed")
    assert cold.current()["title"] == "renamed"
    cold.change("delete", second)
    assert len(cold.listing()) == 1
    with pytest.raises(ValueError, match="not found"):
        cold.change("select", second)
    assert cold.change("delete", first)["id"] != first
    assert restored.history == []


def test_delete_cascades_only_to_resolved_direct_children(tmp_path):
    store = Sessions(agent(), tmp_path / "sessions.sqlite3")
    keep = store.current()["id"]
    parent = store.change("new")["id"]
    worker = store.create(parent_id=parent, title="worker")["id"]
    branch = store.create(parent_id=parent, title="branch")["id"]
    store.cascades.append(lambda sid: [worker, keep, "missing"] if sid == parent else [])

    store.active.add(worker)
    with pytest.raises(RuntimeError, match="child sessions"):
        store.change("delete", parent)
    assert {parent, worker, branch, keep} <= {s["id"] for s in store.listing()}

    store.active.discard(worker)
    assert store.change("delete", parent)["id"] == keep
    # Unlisted children (e.g. worldline branches) and unrelated chats are left alone.
    assert {s["id"] for s in store.listing()} == {keep, branch}

    def broken(sid):
        raise ValueError("boom")
    store.cascades[:] = [broken]
    store.change("delete", branch)
    assert {s["id"] for s in store.listing()} == {keep}


def test_deleting_current_selects_existing_chat(tmp_path):
    raw = agent()
    store = Sessions(raw, tmp_path / "sessions.sqlite3")
    first = store.current()["id"]
    raw.history = ["first history"]
    store.save([{"role": "user", "text": "first"}])
    second = store.change("new")["id"]
    store.create(parent_id=second, title="worker")
    assert store.change("delete", second)["id"] == first
    assert raw.history == ["first history"]
    assert {s["id"] for s in store.listing() if not s["parent_id"]} == {first}
    assert store.change("delete", first)["id"] not in (first, second)


def test_crashed_run_is_not_replayed(tmp_path):
    path = tmp_path / "sessions.sqlite3"
    store = Sessions(agent(), path)
    store.save([{"role": "assistant", "status": "running", "turns": [
        {"status": "running", "tools": [{"status": "running"}]}]}])
    cold = Sessions(agent(), path)
    message = cold.current()["messages"][0]
    assert message["status"] == message["turns"][0]["status"] == "interrupted"
    assert message["turns"][0]["tools"][0]["status"] == "interrupted"
    assert Sessions(agent(), path).current()["messages"] == cold.current()["messages"]


def test_cold_start_decodes_only_transcripts_with_running_work(tmp_path, monkeypatch):
    from ga_harness import sessions as mod

    path = tmp_path / "sessions.sqlite3"
    store = Sessions(agent(), path)
    quiet = store.current()["id"]
    store.save([{"role": "user", "text": 'he said "running" twice'},
                {"role": "assistant", "status": "done", "turns": [{"status": "done", "tools": []}]}])
    decoy = store.change("new")["id"]
    store.save([{"role": "assistant", "status": "done", "note": "running"}])
    crashed = store.change("new")["id"]
    store.save([{"role": "assistant", "status": "running", "turns": [{"status": "running", "tools": []}]}])
    store.change("select", quiet)
    before = {s["id"]: s for s in store.listing()}

    decoded, reports = [], []
    monkeypatch.setattr(mod, "json", NS(loads=lambda raw: decoded.append(raw) or json.loads(raw), dumps=json.dumps))
    ticks = iter(range(0, 1000, 5))
    monkeypatch.setattr(mod.time, "monotonic", lambda: next(ticks))
    monkeypatch.setattr(mod.startup, "progress", lambda *a: reports.append(a))
    with store._db() as db:
        Sessions._recover(db)
    monkeypatch.undo()

    # Only chats written with a running status are flagged live, so the quoted text and the
    # decoy (status "done", "running" only as a value) are never decoded; just the crash is.
    assert len(decoded) == 1
    assert reports == [("sessions", "recover 1/1")]
    cold = Sessions(agent(), path)
    message = cold.get(crashed)["messages"][0]
    assert message["status"] == message["turns"][0]["status"] == "interrupted"
    assert message["error"] == "Service interrupted; not automatically retried"
    assert cold.get(quiet)["messages"][0]["text"] == 'he said "running" twice'
    assert cold.get(decoy)["messages"] == [{"role": "assistant", "status": "done", "note": "running"}]
    after = {s["id"]: s for s in cold.listing()}
    assert after[quiet]["updated"] == before[quiet]["updated"]
    assert after[decoy]["updated"] == before[decoy]["updated"]


def test_busy_and_invalid_operations_preserve_selection(tmp_path):
    raw = agent()
    store = Sessions(raw, tmp_path / "sessions.sqlite3")
    first = store.current()["id"]
    raw.task_queue.put("pending")
    with pytest.raises(RuntimeError):
        store.change("new")
    with pytest.raises(RuntimeError):
        store.save([])
    raw.task_queue.get()
    raw.task_queue.task_done()
    for action, sid, title in [("other", None, None), ("rename", first, " "), ("select", "missing", None)]:
        with pytest.raises(ValueError):
            store.change(action, sid, title)
        assert store.current()["id"] == first
    assert len(store.listing()) == 1


def test_reasoning_effort_is_per_conversation():
    from ga_harness.sessions import apply_effort, capture, restore
    backend = NS(reasoning_effort="medium", history=[], name="m")
    client = NS(backend=backend)
    agent = NS(llmclient=client, llmclients=[client], history=[], handler=None)
    restore(agent, {"effort": "high"})
    apply_effort(agent)
    assert backend.reasoning_effort == "high" and capture(agent)["effort"] == "high"
    restore(agent, {})  # new conversation falls back to the model's own setting
    apply_effort(agent)
    assert agent.gah_reasoning_effort is None and backend.reasoning_effort == "medium"
    restore(agent, {"effort": "bogus"})
    assert agent.gah_reasoning_effort is None


class NativeClaudeSession(NS):
    pass


class NativeOAISession(NativeClaudeSession):
    pass


@pytest.mark.parametrize("kind, model, extra, expected", [
    (NativeClaudeSession, "claude-opus-4-8", {}, "high"),
    (NativeClaudeSession, "anthropic/claude-sonnet-5", {}, "high"),
    (NativeClaudeSession, "claude-opus-4-8", {"thinking_type": "disabled"}, None),
    (NativeClaudeSession, "claude-sonnet-4-20250514", {}, None),
    (NativeClaudeSession, "claude-haiku-4-5", {}, None),
    (NativeOAISession, "gpt-6.2-sol", {"api_mode": "responses"}, "high"),
    (NativeOAISession, "gpt-6.2-sol", {"api_mode": "chat_completions"}, None),
    (NativeOAISession, "gpt-5-chat-latest", {"api_mode": "responses"}, None),
    (NativeOAISession, "gpt-4.1", {"api_mode": "responses"}, None),
    (NativeOAISession, "deepseek-v4-pro", {"api_mode": "chat_completions"}, "high"),
    (NativeOAISession, "gemini-3-pro", {"api_mode": "chat_completions"}, "high"),
    (NativeOAISession, "gemini-3-pro-low", {"api_mode": "chat_completions"}, None),
    (NativeOAISession, "some-local-model", {"api_mode": "chat_completions"}, None),
])
def test_empty_effort_falls_back_only_for_known_models(kind, model, extra, expected):
    from ga_harness.sessions import apply_effort, default_effort
    backend = kind(reasoning_effort=None, model=model, **extra)
    agent = NS(llmclient=NS(backend=backend), gah_reasoning_effort=None)
    apply_effort(agent)
    assert backend.reasoning_effort == expected and default_effort(backend) == expected
    agent.gah_reasoning_effort = "low"
    apply_effort(agent)
    assert backend.reasoning_effort == "low"
    agent.gah_reasoning_effort = None  # clearing the pick restores the fallback, not "low"
    apply_effort(agent)
    assert backend.reasoning_effort == expected


def test_empty_effort_resolves_each_failover_member():
    from ga_harness.sessions import apply_effort
    known = NativeClaudeSession(reasoning_effort=None, model="claude-opus-4-8")
    unknown = NativeOAISession(reasoning_effort=None, model="some-local-model", api_mode="chat_completions")
    configured = NativeOAISession(reasoning_effort="medium", model="gpt-6.2-sol", api_mode="responses")
    group = NS(_sessions=[known, unknown, configured], reasoning_effort=None)
    agent = NS(llmclient=NS(backend=group), gah_reasoning_effort=None)
    apply_effort(agent)
    assert [s.reasoning_effort for s in group._sessions] == ["high", None, "medium"]
    agent.gah_reasoning_effort = "xhigh"
    apply_effort(agent)
    assert [s.reasoning_effort for s in group._sessions] == ["xhigh"] * 3
    agent.gah_reasoning_effort = None
    apply_effort(agent)
    assert [s.reasoning_effort for s in group._sessions] == ["high", None, "medium"]


def test_sessions_unread_tracking(tmp_path, monkeypatch):
    import sqlite3
    # Creation, selection and background writes can share a wall-clock tick.
    monkeypatch.setattr(time, "time", lambda: 1_700_000_000.0)
    path = tmp_path / "sessions.sqlite3"
    store = Sessions(agent(), path)
    first = store.current()["id"]
    second = store.create()["id"]
    unread = lambda: {r["id"]: r["unread"] for r in store.listing()}
    assert unread() == {first: False, second: False}
    # Background write to a chat that is not on screen -> unread; write to the open chat -> read.
    store.remember(preset="creative")
    store.save_for(second, [{"role": "assistant", "text": "done"}], {})
    store.save([{"role": "user", "text": "hi"}])
    assert store.current()["state"]["preset"] == "creative"
    assert unread() == {first: False, second: True}
    store.change("rename", second, "renamed")
    assert unread()[second] is True
    store.change("select", second)
    assert unread()[second] is False
    store.change("unread", first)
    assert unread()[first] is True and store.current()["id"] == second
    store.change("read", first)
    assert unread()[first] is False
    store.save_for(first, [{"role": "assistant", "text": "x"}], {})
    assert store.change("read_all")["id"] == second and not any(unread().values())
    # Pre-existing databases migrate with every chat read.
    with sqlite3.connect(path) as db:
        # The old schema had neither read_at nor an index that references it.
        db.execute("DROP INDEX session_listing")
        db.execute("DROP INDEX session_lookup")
        db.execute("ALTER TABLE sessions DROP COLUMN read_at")
    assert not any(r["unread"] for r in Sessions(agent(), path).listing())
    with sqlite3.connect(path) as db:
        assert {"session_listing", "session_lookup"} <= {r[1] for r in db.execute("PRAGMA index_list(sessions)")}


def test_page_navigation_keeps_default_and_host_history_isolated(tmp_path):
    raw = agent()
    store = Sessions(raw, tmp_path / "sessions.db")
    default = store.current()["id"]
    raw.history = ["host history"]
    store.parallel = True
    store.view(default)
    first = store.change("new")["id"]
    second = store.change("new")["id"]
    assert store.change("select", first)["id"] == first
    assert raw.history == ["host history"]
    store.view()
    assert store.current()["id"] == default

    # Deleting the page's selection must not move the default even if another
    # conversation is the best fallback for this page.
    store.view(first)
    store.change("pin", second)
    assert store.change("delete", first)["id"] == second
    store.view()
    assert store.current()["id"] == default
    store.view(second)
    assert store.change("delete", default)["id"] == second
    store.view()
    assert store.current()["id"] == second
    assert raw.history == ["host history"]


def test_parallel_unread_tracking_and_read_action(tmp_path, monkeypatch):
    monkeypatch.setattr(time, "time", lambda: 1_700_000_000.0)
    store = Sessions(agent(), tmp_path / "sessions.db")
    store.parallel = True
    default = store.current()["id"]
    store.view(default)
    other = store.change("new")["id"]
    unread = lambda: {r["id"]: r["unread"] for r in store.listing()}
    assert unread() == {default: False, other: False}

    # A request bound to the chat (e.g. user starting a run) keeps it read.
    store.view(other)
    store.save_for(other, [{"role": "user", "text": "start"}], {})
    assert unread() == {default: False, other: False}

    # Background worker writes (unbound thread) mark either chat unread regardless of meta['current'].
    store.view(None)
    store.save_for(other, [{"role": "user", "text": "start"}, {"role": "assistant", "text": "done"}], {})
    store.save_for(default, [{"role": "assistant", "text": "bg"}], {})
    assert unread() == {default: True, other: True}

    # Explicit 'read' catches up within the same wall-clock tick without moving default or selection.
    store.view(other)
    store.change("read", other)
    assert unread() == {default: True, other: False}
    store.view(None)
    assert store.current()["id"] == default


def test_light_reads_use_covering_index(tmp_path, monkeypatch):
    store = Sessions(agent(), tmp_path / "sessions.db")
    sid = store.current()["id"]
    store.parallel = True
    store.view(sid)
    plans = []
    connect = store._db

    from contextlib import contextmanager

    @contextmanager
    def traced_db():
        with connect() as db:
            def trace(sql):
                if sql.startswith("SELECT") and "FROM sessions" in sql:
                    plans.extend(r[3] for r in db.execute("EXPLAIN QUERY PLAN " + sql))

            db.set_trace_callback(trace)
            yield db

    monkeypatch.setattr(store, "_db", traced_db)
    for row in (store.current(light=True), store.get(sid, light=True)):
        assert row["id"] == sid
        assert "messages" not in row and "state" not in row
    assert len(plans) == 3  # viewer validation, current projection, explicit lookup
    assert all("COVERING INDEX session_lookup" in plan for plan in plans)
    assert "messages" in store.get(sid)  # full reads keep the transcript


def test_snapshot_reads_previews_and_repairs_missing_or_stale_rows(tmp_path):
    from ga_harness.message_summary import SnapshotTail, page_stub

    store = Sessions(agent(), tmp_path / "sessions.db")
    sid = store.current()["id"]
    messages = [{"role": "user", "text": "abc" * 400},
                {"role": "assistant", "text": "answer" * 500, "status": "done",
                 "turns": [{"llm": {"seconds": 2}, "usage": {"output": 20},
                            "tools": [{"seconds": 1, "data": "tool result" * 5000}]}]},
                {"role": "user", "text": "latest"}]
    store.save(messages)
    tail = SnapshotTail(1)
    expected = [page_stub(m) for m in messages[:-1]] + messages[-1:]
    assert store.current(tail=tail)["messages"] == expected
    assert store.get(sid, tail=1)["messages"][1]["text"] == messages[1]["text"]
    with store._db() as db:
        # Simulate both a pre-preview database and an older writer reusing an index.
        db.execute("DELETE FROM session_previews WHERE session_id=? AND idx=1", (sid,))
        db.execute("UPDATE session_previews SET digest=X'00', preview='{}' WHERE session_id=? AND idx=0", (sid,))
    assert store.get(sid, tail=tail)["messages"] == expected
    with store._db() as db:
        queries = []
        db.set_trace_callback(queries.append)
        try:
            assert store._snapshot(db, sid, 1) == expected
        finally:
            db.set_trace_callback(None)
        assert not any("COALESCE(head" in q or "INSERT" in q for q in queries)
        scan = next(q for q in queries if "JOIN session_previews" in q)
        assert any("COVERING INDEX session_message_digest" in r[3] for r in db.execute("EXPLAIN QUERY PLAN " + scan))
    with pytest.raises(ValueError, match="partial"):
        store.save(expected)
    assert store.current()["messages"] == messages
    branch = [{"role": "user", "text": "abc" * 400 + "!"}, messages[-1]]
    store.save(branch)
    assert store.current(tail=tail)["messages"] == [page_stub(branch[0]), branch[1]]
    with store._db() as db:
        assert db.execute("SELECT count(*) FROM session_previews WHERE session_id=?", (sid,)).fetchone()[0] == 2


def test_snapshot_batches_preview_backfill(tmp_path):
    from ga_harness.message_summary import page_stub

    store = Sessions(agent(), tmp_path / "sessions.db")
    sid = store.current()["id"]
    messages = [{"role": "user", "text": f"message {i}"} for i in range(1200)]
    store.save(messages)
    expected = [page_stub(m) for m in messages[:-12]] + messages[-12:]
    with store._db() as db:
        db.execute("DELETE FROM session_previews WHERE session_id=?", (sid,))
        queries = []
        db.set_trace_callback(queries.append)
        try:
            assert store._snapshot(db, sid, 12) == expected
            # The cold path reads three batches, plus the count, preview scan and tail.
            assert sum(q.startswith("SELECT") for q in queries) == 6
            assert db.execute("SELECT count(*) FROM session_previews WHERE session_id=?", (sid,)).fetchone()[0] == 1188

            # Two distant holes only fetch their heads, even in a warm history.
            db.execute("DELETE FROM session_previews WHERE session_id=? AND idx IN (1,1180)", (sid,))
            queries.clear()
            assert store._snapshot(db, sid, 12) == expected
            assert sum(q.startswith("INSERT") for q in queries) == 2
            heads = [q for q in queries if "COALESCE(head,body)" in q]
            assert len(heads) == 1 and "idx IN (1,1180)" in heads[0]

            queries.clear()
            assert store._snapshot(db, sid, 12) == expected
            assert sum(q.startswith("SELECT") for q in queries) == 3
            assert not any("COALESCE(head,body)" in q or q.startswith("INSERT") for q in queries)
        finally:
            db.set_trace_callback(None)
