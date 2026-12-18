"""Issue #20/#22: page payloads trim long assistant text and tool args, keep a bounded full tail."""
import importlib
import json
import threading
from types import SimpleNamespace

main = importlib.import_module("ga_harness.plugins.ui-web.main")


def _assistant(text, reply=None, tools=None, **extra):
    turn = {"turn": 1, "reply": reply if reply is not None else text, "tools": tools or []}
    return dict({"role": "assistant", "text": text, "turns": [turn]}, **extra)


def test_long_text_duplicating_last_reply_is_dropped():
    long = "a" * (main.MESSAGE_TEXT_INLINE + 50)
    out = main._slim_message(_assistant(long))
    assert out["text"] == "" and "text_lazy" not in out
    assert out["turns"][0]["reply"] == long


def test_long_text_not_in_turns_becomes_lazy_preview():
    long = "b" * (main.MESSAGE_TEXT_INLINE + 50)
    out = main._slim_message(_assistant(long, reply="short reply"))
    assert out["text_lazy"] is True and out["text_chars"] == len(long)
    assert out["text"] == long[:main.MESSAGE_TEXT_PREVIEW]
    kept = main._slim_message(_assistant(long, reply="short reply"), keep_text=True)
    assert kept["text"] == long and "text_lazy" not in kept


def test_text_kept_when_turns_have_no_content_or_running():
    long = "c" * (main.MESSAGE_TEXT_INLINE + 50)
    bare = {"role": "assistant", "text": long, "turns": [{"turn": 1}]}
    assert main._slim_message(bare)["text"] == long
    part = _assistant(long, reply="x", partial=True)
    assert main._slim_message(part)["text"] == long
    short = _assistant("hi", reply="other")
    assert main._slim_message(short) is short


def test_long_tool_args_become_lazy_preview_but_receipt_tools_stay_whole():
    big = {"path": "a.py", "content": "x" * 5000}
    out = main._slim_tool({"name": "file_write", "args": big})
    assert out["args_lazy"] is True and out["args_chars"] == len(json.dumps(big, ensure_ascii=False))
    assert out["args"]["path"] == "a.py" if "path" in main.TOOL_ARGS_SUMMARY_KEYS else True
    assert len(json.dumps(out["args"])) < 1500
    ask = {"name": "ask_user", "args": {"question": "q" * 5000}}
    assert main._slim_tool(ask) is ask
    small = {"name": "file_read", "args": {"path": "a"}}
    assert main._slim_tool(small) is small


def test_snapshot_pages_old_turns_without_losing_identity_or_totals():
    prefix = "a" * main.OUTLINE_TEXT
    old = _assistant(prefix + " end", tools=[{"seconds": 2, "data": "x" * 50_000}], usage={"output": 99})
    old["turns"][0].update(llm={"seconds": 5, "ttft": 1}, usage={"input": 8, "output": 4, "cache_read": 3})
    history = [{"role": "user", "text": prefix + tail} for tail in (" first", " second")] + [old]
    recent = [_assistant(f"recent {i}") for i in range(12)]
    snapshot = main._snapshot_messages(history + recent)
    assert len(snapshot) == len(history) + len(recent)
    assert all(m["page_stub"] and m["partial"] and "turns" not in m for m in snapshot[:3])
    assert all(m["turns"] and not m.get("partial") for m in snapshot[3:])
    assert snapshot[0]["text"] == snapshot[1]["text"] == prefix
    assert snapshot[0]["text_digest"] != snapshot[1]["text_digest"]
    page = main._slim_messages(history)
    assert [m["text_digest"] for m in snapshot[:3]] == [m["text_digest"] for m in page]
    assert snapshot[2]["stats"] == dict(steps=1, llm=5, tools=2, ttft=1, ttft_n=1,
                                        gen_out=4, gen_sec=4, input=8, output=4, cached=3, usage_seen=True)
    assert main._json_bytes(snapshot[:3]) < main._json_bytes(history) // 10


def test_outline_keeps_tail_within_byte_budget():
    msgs = [{"role": "user", "text": f"u{i}"} for i in range(60)]
    out = main._outline_messages(msgs)
    assert len(out) == 60
    assert all(m.get("partial") for m in out[:60 - main.MESSAGES_FULL_TAIL])
    assert not any(m.get("partial") for m in out[60 - main.MESSAGES_FULL_TAIL:])
    # Byte budget: oversize assistant replies degrade to outlines, newest first kept.
    huge = "z" * 60_000
    msgs = [_assistant(huge, reply="r") for _ in range(6)]
    out = main._outline_messages(msgs, max_bytes=150_000)
    full = [not m.get("partial") for m in out]
    assert full[-2:] == [True, True] and not any(full[:-2])
    one = main._outline_messages([_assistant("y" * 200_000, reply="r")])
    assert one[0]["partial"] and len(one[0]["text"]) < 1000
    running = _assistant("y" * 200_000, reply="r", status="running")
    assert main._outline_messages([running])[0] is running


def _host(messages):
    return SimpleNamespace(sessions=None, runs=None, messages=messages, lock=threading.RLock(),
                           _transcript=lambda sid: (200, messages))


def test_message_page_full_text_flag_and_cap():
    long = "d" * 1000
    msgs = [_assistant(long, reply="r") for _ in range(30)]
    status, body = main.WebFrontend.message_page(_host(msgs), {"start": ["0"], "end": ["30"]})
    assert status == 200 and len(body["messages"]) == 30 and body["messages"][0]["text_lazy"]
    status, body = main.WebFrontend.message_page(_host(msgs), {"start": ["0"], "end": ["30"], "full_text": ["1"]})
    assert status == 200 and len(body["messages"]) == main.MESSAGES_FULL_TEXT_MAX
    assert body["messages"][0]["text"] == long and body["total"] == 30


def test_tool_data_field_args_and_both():
    args = {"content": "x" * 5000}
    msg = {"role": "assistant", "text": "", "turns": [{"turn": 1, "tools": [{"name": "file_write", "args": args, "data": "ok"}]}]}
    q = {"index": ["0"], "turn": ["1"], "tool": ["0"]}
    host = _host([msg])
    assert main.WebFrontend.tool_data(host, dict(q, field=["args"])) == (200, {"args": args})
    status, body = main.WebFrontend.tool_data(host, dict(q, field=["both"]))
    assert status == 200 and body["args"] == args and body["data"] == "ok"
    assert main.WebFrontend.tool_data(host, dict(q, field=["nope"]))[0] == 400


def test_session_selection_and_events_only_send_the_last_page(tmp_path, monkeypatch):
    from ga_harness.sessions import Sessions
    from tests.test_sessions import agent
    from tests.test_ui_web import _start

    rt, fe, off, _ = _start(tmp_path)
    sessions = fe.sessions = Sessions(agent(), tmp_path / "sessions.sqlite3")
    fe.runs = SimpleNamespace(active_for=lambda sid: None, listing=lambda: [],
                              live_snapshot=lambda sid, **kw: None, busy=False)
    try:
        sid = sessions.current()["id"]
        messages = [_assistant(f"reply {i}") for i in range(1012)]
        sessions.save(messages)
        sessions.change("new")
        # Fail if selection or refresh scans previews or the full transcript.
        with monkeypatch.context() as m:
            def unexpected(*args, **kwargs):
                raise AssertionError("read historical rows on initial load")

            m.setattr(Sessions, "_snapshot", unexpected)
            m.setattr(Sessions, "_load", unexpected)
            code, selected = fe.session_action({"action": "select", "id": sid})
            assert code == 200
            event = main._slim_event({"messages": messages})
            for data in (selected, fe.snapshot(), event):
                assert (data["messages_start"], data["messages_total"]) == (1000, 1012)
                assert [x["text"] for x in data["messages"]] == [x["text"] for x in messages[-12:]]
                assert data["history_stats"]["end"] == 1000
                assert data["history_stats"]["runs"] == 1000
                assert data["history_stats"]["steps"] == 1000
        query = {"session_id": [sid], "start": ["14"], "end": ["26"]}
        status, page = fe.message_page(query)
        assert status == 200 and page["total"] == 1012
        assert [m["turns"] for m in page["messages"]] == [m["turns"] for m in messages[14:26]]
        status, outlines = fe.message_page(dict(query, outlines=["1"]))
        assert status == 200 and len(outlines["messages"]) == 12
        assert all(x["partial"] and "turns" not in x for x in outlines["messages"])
        assert outlines["messages"][0]["text"] == "reply 14"
    finally:
        off()
        rt.dispose()
        sessions.close()


def test_session_select_broadcasts_lightweight_event_not_full_snapshot(tmp_path):
    """Goal 4: POST /api/sessions action=select returns full snapshot over HTTP and sends only metadata over SSE."""
    from ga_harness.sessions import Sessions
    from tests.test_sessions import agent
    from tests.test_ui_web import _open_sse, _read_event, _req, _start, _wait_idle

    rt, fe, off, base = _start(tmp_path)
    fe.sessions = Sessions(agent(), tmp_path / "sessions.sqlite3")
    first = fe.sessions.current()["id"]
    try:
        assert _req(base + "api/run", {"task": "hello"})[0] == 202
        _wait_idle(base)
        code, second = _req(base + "api/sessions", {"action": "new"})
        assert code == 200 and second["session_id"] != first

        sse, first_ev = _open_sse(base)
        assert first_ev == b"event: snapshot"
        sse.readline(); sse.readline()
        try:
            code, selected = _req(base + "api/sessions", {"action": "select", "id": first})
            assert code == 200
            assert selected["session_id"] == first
            assert len(selected["messages"]) == 2
            kind, payload = _read_event(sse)
            assert kind == b"event: session.selected"
            assert payload["session_id"] == first
            assert payload["_snapshot_id"] == selected["_snapshot_id"]
            assert isinstance(payload["sessions"], list) and len(payload["sessions"]) == 2
            assert "messages" not in payload

            # Mark unread/read also broadcast lightweight session metadata without full messages.
            code, _ = _req(base + "api/sessions", {"action": "unread", "id": first})
            assert code == 200
            kind_u, payload_u = _read_event(sse)
            assert kind_u == b"event: session.selected" and "messages" not in payload_u
            assert {s["id"]: s["unread"] for s in payload_u["sessions"]}[first] is True
            code, _ = _req(base + "api/sessions", {"action": "read", "id": first})
            assert code == 200
            kind_r, payload_r = _read_event(sse)
            assert kind_r == b"event: session.selected" and "messages" not in payload_r
            assert {s["id"]: s["unread"] for s in payload_r["sessions"]}[first] is False

            # Non-select actions still broadcast a full snapshot.
            assert _req(base + "api/sessions", {"action": "rename", "id": first, "title": "renamed"})[0] == 200
            kind2, payload2 = _read_event(sse)
            assert kind2 == b"event: snapshot"
            assert payload2["session_id"] == first and "messages" in payload2
        finally:
            sse.close()
    finally:
        off()
        rt.dispose()


def test_history_stats_tracks_updates_truncation_and_backfill(tmp_path):
    from ga_harness.message_summary import MessageTail, accumulate_stats
    from ga_harness.sessions import Sessions
    from tests.test_sessions import agent

    def rich_assistant(i, *, llm=4.0, ttft=1.0, tool_sec=0.5, inp=100, out=20, cached=50):
        return {
            "role": "assistant",
            "text": f"reply {i}",
            "turns": [{
                "turn": 1,
                "reply": f"reply {i}",
                "llm": {"seconds": llm, "ttft": ttft},
                "tools": [{"name": "t", "seconds": tool_sec}],
                "usage": {"input": inp, "output": out, "cache_read": cached},
            }],
        }

    sessions = Sessions(agent(), tmp_path / "sessions.sqlite3")
    try:
        sid = sessions.current()["id"]
        msgs = []
        for i in range(16):
            msgs.append({"role": "user", "text": f"q {i}"})
            msgs.append(rich_assistant(i))
        sessions.save(msgs)

        def check_tail():
            row = sessions.get(sid, tail=MessageTail(12))
            assert (row["messages_start"], row["messages_total"]) == (len(msgs) - 12, len(msgs))
            expected = accumulate_stats(msgs[:len(msgs) - 12], end=len(msgs) - 12)
            assert row["history_stats"] == expected

        check_tail()

        # Incremental append + in-place edit of last message (checkpoint pattern).
        msgs.append({"role": "user", "text": "q 16"})
        msgs.append(rich_assistant(16, llm=2.0, ttft=0.5, inp=200, out=40, cached=100))
        sessions.save(msgs)
        check_tail()

        msgs[-1] = rich_assistant(16, llm=6.0, ttft=0.5, inp=500, out=80, cached=250)
        sessions.save(msgs)
        check_tail()

        # Truncation (rewind / worldline switch).
        msgs = msgs[:20]
        sessions.save(msgs)
        check_tail()

        # Simulate an upgraded pre-existing DB without session_stats: one-time backfill restores it.
        with sessions._db() as db:
            db.execute("DELETE FROM session_stats WHERE session_id=?", (sid,))
        check_tail()
        with sessions._db() as db:
            assert db.execute("SELECT msg_count FROM session_stats WHERE session_id=?", (sid,)).fetchone()[0] == 20
    finally:
        sessions.close()
