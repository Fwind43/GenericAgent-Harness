"""Large chat rows are compressed on disk, and rows written before that stay readable."""
import importlib.util
import json
import sqlite3
import threading
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from ga_harness import sessions as sessions_module
from ga_harness.packed import MIN_BYTES, pack, unpack
from ga_harness.sessions import Sessions

WORLDLINE = Path(__file__).resolve().parents[1] / "ga_harness" / "plugins" / "worldline" / "main.py"
BIG = "压缩 data " * MIN_BYTES


def agent():
    client = NS(backend=NS(name="one", history=[]), last_tools="")
    return NS(history=[], handler=None, llmclient=client, llmclients=[client])


def chat(n=6):
    return [{"role": "user" if i % 2 == 0 else "assistant", "text": f"{i} {BIG if i % 3 else 'short'}"}
            for i in range(n)]


def rows(store, sid):
    with store._db() as db:
        return [tuple(r) for r in db.execute(
            "SELECT idx,digest,body,head FROM session_messages WHERE session_id=? ORDER BY idx", (sid,))]


def make_old(store, sid):
    """Rewrite a chat the way versions without compression stored it."""
    with store._db() as db:
        for idx, _, body, head in [tuple(r) for r in db.execute(
                "SELECT idx,digest,body,head FROM session_messages WHERE session_id=?", (sid,)).fetchall()]:
            db.execute("UPDATE session_messages SET body=?, head=? WHERE session_id=? AND idx=?",
                       (unpack(body), unpack(head), sid, idx))


def meta(store):
    with store._db() as db:
        return {r[0] for r in db.execute("SELECT key FROM meta")}


class StopAfter:
    """Stop event that fires on the n-th wait."""
    def __init__(self, n):
        self.left = n

    def wait(self, _):
        self.left -= 1
        return self.left < 0


@pytest.fixture
def store(tmp_path):
    return Sessions(agent(), tmp_path / "sessions.db")


def test_pack_roundtrip_and_small_values_stay_text():
    assert pack("small") == "small" and pack(None) is None and unpack(None) is None
    data = pack(BIG)
    assert isinstance(data, bytes) and len(data) < len(BIG.encode("utf-8")) // 10
    assert unpack(data) == BIG and pack(data) is data


def test_live_writes_compress_and_every_reader_decodes(store):
    messages = chat()
    sid = store.current()["id"]
    store.save(messages)
    stored = rows(store, sid)
    assert {type(r[2]) for r in stored} == {bytes, str}
    assert all(r[1] == Sessions._digest(unpack(r[2])) for r in stored)
    assert store.get(sid)["messages"] == messages
    assert store.get(sid, tail=2)["messages"][-2:] == messages[-2:]
    assert store.message_at(sid, 1) == messages[1]
    # Same content again: digests match, so nothing is rewritten.
    store.save(messages)
    assert rows(store, sid) == stored


def test_old_rows_read_the_same_before_and_after_packing(store):
    messages = chat()
    sid = store.current()["id"]
    store.save(messages)
    make_old(store, sid)
    before = rows(store, sid)
    assert all(isinstance(r[2], str) for r in before)
    assert store.get(sid)["messages"] == messages
    tail = store.get(sid, tail=2)["messages"]

    assert store.pack_history(pause=0) == 4
    after = rows(store, sid)
    assert [(i, d, unpack(b), unpack(h)) for i, d, b, h in after] == before
    assert sum(isinstance(r[2], bytes) for r in after) == 4
    assert store.get(sid)["messages"] == messages
    assert store.get(sid, tail=2)["messages"] == tail
    assert {"packed", "compact"} <= meta(store)
    assert store.pack_history(pause=0) == 0


def test_interrupted_packing_resumes(store, monkeypatch):
    monkeypatch.setattr(Sessions, "_PACK_BATCH", 1)
    messages = chat()
    sid = store.current()["id"]
    store.save(messages)
    make_old(store, sid)
    assert store.pack_history(StopAfter(2)) == 2
    assert "packed" not in meta(store)
    assert store.get(sid)["messages"] == messages
    assert store.pack_history(pause=0) == 2
    assert store.get(sid)["messages"] == messages


def test_packing_keeps_a_message_rewritten_meanwhile(store, monkeypatch):
    messages = chat()
    sid = store.current()["id"]
    store.save(messages)
    make_old(store, sid)
    newer = [dict(m, text=m["text"] + " edited") for m in messages]
    pending = [True]

    def racing(text, level=1):
        if level == 6 and pending:
            pending.clear()
            store.save(newer)
        return pack(text, level)

    monkeypatch.setattr(sessions_module, "pack", racing)
    store.pack_history(pause=0)
    assert not pending
    assert store.get(sid)["messages"] == newer


def test_scan_works_without_octet_length(store):
    sid = store.current()["id"]
    store.save(chat())
    make_old(store, sid)

    class OldSqlite:
        def __init__(self, db):
            self.db = db

        def execute(self, sql, *args):
            if "octet_length" in sql:
                raise sqlite3.OperationalError("no such function: octet_length")
            return self.db.execute(sql, *args)

    with store._db() as db:
        assert sorted(Sessions._unpacked(OldSqlite(db), sid)) == sorted(Sessions._unpacked(db, sid))


@pytest.mark.parametrize("limit, shrinks", [(1 << 40, True), (0, False)])
def test_next_start_reclaims_the_space_unless_much_data_is_left(store, monkeypatch, limit, shrinks):
    messages = chat(30)
    sid = store.current()["id"]
    store.save(messages)
    make_old(store, sid)
    store.pack_history(pause=0)

    def pages():
        with store._db() as db:
            return db.execute("PRAGMA page_count").fetchone()[0]

    before = pages()
    monkeypatch.setattr(Sessions, "_COMPACT_MIN", 1)
    monkeypatch.setattr(Sessions, "_COMPACT_MAX", limit)
    again = Sessions(agent(), store.path)
    assert again.get(sid)["messages"] == messages
    assert (pages() < before // 2) is shrinks
    assert "compact" not in meta(again)


# --- worldline archive -------------------------------------------------------------------

def _worldline():
    spec = importlib.util.spec_from_file_location("gah_worldline_packed_test", WORLDLINE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _old_archive(module, path, messages, state):
    """A worldline database as written before compression."""
    store = module.Store(path)
    text = lambda v: json.dumps(v, ensure_ascii=False)
    with store._db() as db:
        for i in range(4):
            db.execute("INSERT INTO checkpoints VALUES(?,?,?,?)", ("s", i, "p", text(state)))
        db.execute("INSERT INTO branches(session_id,idx,prefix,full,messages,state,created,origin_message) "
                   "VALUES(?,?,?,?,?,?,?,?)", ("s", 2, "p", "f", text(messages), text(state), 1.0, text(messages[2])))
    return store


def _types(store):
    with store._db() as db:
        return {r[0] for r in db.execute("SELECT typeof(state) FROM checkpoints UNION SELECT typeof(messages) FROM branches")}


def test_worldline_writes_compressed_and_reads_back(tmp_path):
    store = _worldline().Store(tmp_path / "worldline.db")
    messages, state = chat(), {"history": [BIG]}
    store.checkpoint("s", 2, "p", state)
    store.archive("s", 2, messages, state)
    assert _types(store) == {"blob"}
    store.copy_checkpoints("s", "child", 3)
    assert store.state_before("s", 2, "p") == store.state_before("child", 2, "p") == state
    row = store.rows("s")[0]
    assert store.load("s", row["id"]) == (messages, state)


@pytest.mark.parametrize("limit, shrinks", [(1 << 40, True), (0, False)])
def test_worldline_packs_old_rows_resumes_and_reclaims(tmp_path, monkeypatch, limit, shrinks):
    module = _worldline()
    messages, state = chat(), {"history": [BIG]}
    path = tmp_path / "worldline.db"
    store = _old_archive(module, path, messages, state)
    row = store.rows("s")[0]
    assert store.load("s", row["id"]) == (messages, state) and store.state_before("s", 1, "p") == state

    monkeypatch.setattr(module.Store, "_PACK_BATCH", 1)
    assert store.pack_history(StopAfter(2)) == 2
    assert _types(store) == {"blob", "text"}
    assert all(store.state_before("s", i, "p") == state for i in range(4))
    assert store.pack_history(pause=0) == 3
    assert store.pack_history(pause=0) == 0
    assert _types(store) == {"blob"}

    size = path.stat().st_size
    monkeypatch.setattr(module.Store, "_COMPACT_MIN", 1)
    monkeypatch.setattr(module.Store, "_COMPACT_MAX", limit)
    again = module.Store(path)
    assert (path.stat().st_size < size // 2) is shrinks
    assert again.load("s", row["id"]) == (messages, state)
    assert all(again.state_before("s", i, "p") == state for i in range(4))


def test_worldline_unload_stops_the_background_pass(tmp_path):
    module = _worldline()
    services = {
        "web.host": NS(frontend=NS(), register=lambda name, **kw: (lambda: None)),
        "runs": NS(active_for=lambda sid: False),
        "sessions": NS(path=str(tmp_path / "sessions.db"), lock=threading.RLock()),
    }
    ctx = NS(get=services.get, on=lambda *a, **k: None, scope=NS(add=lambda item: None))
    before = set(threading.enumerate())
    close = module.apply(ctx, {})
    mine = [t for t in threading.enumerate() if t not in before and t.name == "worldline-pack"]
    assert len(mine) == 1
    close()
    assert not mine[0].is_alive()
