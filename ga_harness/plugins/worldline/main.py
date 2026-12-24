"""Conversation worldlines: edit/resend, regenerate and branch switching."""
import hashlib
import json
import logging
import sqlite3
import threading
import time
from pathlib import Path

from ga_harness import startup
from ga_harness.packed import MIN_BYTES, pack, unpack

log = logging.getLogger(__name__)
HERE = Path(__file__).resolve().parent


def _hash(messages):
    h = hashlib.sha1()
    for m in messages:
        h.update(json.dumps([m.get("role"), m.get("text", "")], ensure_ascii=False).encode("utf-8"))
        h.update(b"\0")
    return h.hexdigest()


def _full(messages):
    """Identity of a whole conversation, used to deduplicate archived variants.

    Unlike ``_hash`` it includes each message's run id and time: two variants may well read
    the same (a regenerate that failed or was aborted twice leaves an empty reply both times),
    and text alone would merge them so the second one was never archived.
    """
    h = hashlib.sha1()
    for m in messages:
        h.update(json.dumps([m.get("role"), m.get("text", ""), m.get("run_id"), m.get("created_at")],
                            ensure_ascii=False).encode("utf-8"))
        h.update(b"\0")
    return h.hexdigest()


def _user_indexes(messages):
    return [i for i, m in enumerate(messages) if m.get("role") == "user"]


class Store:
    """Branch archive beside the session database.

    checkpoints: agent state captured just before a user message was sent,
    keyed by (session, message index, prefix hash).
    branches: archived full conversations that diverge at a user message.
    """

    def __init__(self, path):
        self.path = Path(path)
        self.lock = threading.RLock()
        with self._db() as db:
            db.executescript("""
CREATE TABLE IF NOT EXISTS checkpoints(session_id TEXT, idx INTEGER, prefix TEXT, state TEXT,
  PRIMARY KEY(session_id, idx, prefix));
CREATE TABLE IF NOT EXISTS branches(id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT,
  idx INTEGER, prefix TEXT, full TEXT, messages TEXT, state TEXT, created REAL,
  UNIQUE(session_id, idx, full));
""")
            # Older databases deduplicated on (session, full) alone, so a conversation already
            # archived at one fork point silently refused to become a variant at a deeper one.
            row = db.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='branches'").fetchone()
            if row and "UNIQUE(session_id, full)" in row[0]:
                db.executescript("""
ALTER TABLE branches RENAME TO branches_old;
CREATE TABLE branches(id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT,
  idx INTEGER, prefix TEXT, full TEXT, messages TEXT, state TEXT, created REAL,
  UNIQUE(session_id, idx, full));
INSERT INTO branches SELECT id,session_id,idx,prefix,full,messages,state,created FROM branches_old;
DROP TABLE branches_old;
""")
            columns = {row[1] for row in db.execute("PRAGMA table_info(branches)")}
            if "origin_message" not in columns:
                db.execute("ALTER TABLE branches ADD COLUMN origin_message TEXT")
            # Branch metadata is used on every snapshot; do not scan archived
            # messages/state (or sort them) just to populate the branch controls.
            db.execute("CREATE INDEX IF NOT EXISTS branch_listing ON branches "
                       "(session_id,created,id,idx,prefix,full)")
        self._compact()

    # PRAGMA user_version tracks compression of rows stored before it existed:
    # 0 = not finished, 1 = finished, freed space not reclaimed yet, 2 = done.
    _PACK_BATCH = 4 << 20      # text bytes compressed per write transaction
    _COMPACT_MIN = 256 << 20   # free bytes worth a one-time VACUUM
    _COMPACT_MAX = 64 << 20    # bytes left to copy, about 4 s; a start must not wait longer
    _PACK_COLUMNS = {"checkpoints": ("state",), "branches": ("messages", "state", "origin_message")}

    def _compact(self):
        """Reclaim the space a finished compression freed: one VACUUM on the next start.

        Only if little data is left, see Sessions._compact: the start waits for it.
        """
        db = self._db()
        try:
            if db.execute("PRAGMA user_version").fetchone()[0] != 1:
                return
            db.execute("PRAGMA user_version=2")   # one attempt only, whatever happens below
            db.commit()
            size, total, free = (db.execute(f"PRAGMA {name}").fetchone()[0]
                                 for name in ("page_size", "page_count", "freelist_count"))
            if (free * size >= self._COMPACT_MIN and free * 4 >= total
                    and (total - free) * size <= self._COMPACT_MAX):
                startup.progress("worldline", "compact")
                db.execute("VACUUM")
        except Exception:   # e.g. disk full: the database stays valid, only larger
            log.warning("worldline database compaction failed", exc_info=True)
        finally:
            db.close()

    def pack_history(self, stop=None, pause=0.05):
        """Compress large rows stored before compression existed; returns rows changed.

        Rows are never edited after insertion, so compressing outside the lock is safe.
        An interrupted pass resumes on the next start.
        """
        with self.lock, self._db() as db:
            if db.execute("PRAGMA user_version").fetchone()[0]:
                return 0
        changed = 0
        for table, columns in self._PACK_COLUMNS.items():
            todo = self._unpacked(table, columns)
            while todo:
                if stop is not None and stop.wait(pause):
                    return changed
                batch, size = [], 0
                while todo and size < self._PACK_BATCH:
                    rowid = todo.pop()
                    with self.lock, self._db() as db:
                        row = db.execute(f"SELECT {','.join(columns)} FROM {table} WHERE rowid=?", (rowid,)).fetchone()
                    if row is None:
                        continue
                    size += sum(len(v) for v in row if isinstance(v, str))
                    batch.append((*(pack(v, 6) for v in row), rowid))
                with self.lock, self._db() as db:
                    db.executemany(f"UPDATE {table} SET {','.join(c + '=?' for c in columns)} WHERE rowid=?", batch)
                changed += len(batch)
        with self.lock, self._db() as db:
            db.execute("PRAGMA user_version=1")
        return changed

    def _unpacked(self, table, columns):
        """Row ids that still hold large plain text."""
        def query(size):   # octet_length (SQLite 3.43+) reads the size from the record header only
            return f"SELECT rowid FROM {table} WHERE " + " OR ".join(
                f"(typeof({c})='text' AND {size}({c})>={MIN_BYTES})" for c in columns)
        # Read-only and possibly long, so it must not hold the store lock.
        with self._db() as db:
            try:
                return [r[0] for r in db.execute(query("octet_length"))]
            except sqlite3.OperationalError:
                return [r[0] for r in db.execute(query("length"))]

    def _db(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        return db

    def checkpoint(self, sid, idx, prefix, state):
        with self.lock, self._db() as db:
            db.execute("INSERT OR IGNORE INTO checkpoints VALUES(?,?,?,?)",
                       (sid, idx, prefix, pack(json.dumps(state, ensure_ascii=False))))

    def state_before(self, sid, idx, prefix):
        with self.lock, self._db() as db:
            row = db.execute("SELECT state FROM checkpoints WHERE session_id=? AND idx=? AND prefix=?",
                             (sid, idx, prefix)).fetchone()
        return None if row is None else json.loads(unpack(row[0]))

    def archive(self, sid, idx, messages, state):
        """Keep a conversation as a variant at user message ``idx`` (idempotent)."""
        with self.lock, self._db() as db:
            db.execute("INSERT OR IGNORE INTO branches(session_id,idx,prefix,full,messages,state,created,origin_message) "
                       "VALUES(?,?,?,?,?,?,?,?)",
                       (sid, idx, _hash(messages[:idx]), _full(messages),
                        pack(json.dumps(messages, ensure_ascii=False)), pack(json.dumps(state, ensure_ascii=False)),
                        time.time(), pack(json.dumps(messages[idx], ensure_ascii=False))))

    def rows(self, sid):
        with self.lock, self._db() as db:
            return [dict(r) for r in db.execute(
                "SELECT id,idx,prefix,full,created FROM branches WHERE session_id=? ORDER BY created,id", (sid,))]

    def origin(self, row):
        """(key, born) of the user message a branch starts with; cached, rows never change."""
        cache = self.__dict__.setdefault("_origins", {})
        if row["id"] not in cache:
            with self.lock, self._db() as db:
                found = db.execute("SELECT origin_message FROM branches WHERE id=?", (row["id"],)).fetchone()
                try:
                    if found is not None and found[0] is not None:
                        message = json.loads(unpack(found[0]))
                    else:
                        found = db.execute("SELECT messages FROM branches WHERE id=?", (row["id"],)).fetchone()
                        message = json.loads(unpack(found[0]))[row["idx"]]
                except (TypeError, ValueError, IndexError, KeyError):
                    message = None
            cache[row["id"]] = _origin(message, row)
        return cache[row["id"]]

    def load(self, sid, branch_id):
        with self.lock, self._db() as db:
            row = db.execute("SELECT * FROM branches WHERE session_id=? AND id=?", (sid, branch_id)).fetchone()
        if row is None:
            raise ValueError("branch not found")
        return json.loads(unpack(row["messages"])), json.loads(unpack(row["state"]))

    def copy_checkpoints(self, src, dst, limit):
        """Let a branched session edit/regenerate its inherited messages."""
        with self.lock, self._db() as db:
            db.execute("INSERT OR IGNORE INTO checkpoints SELECT ?,idx,prefix,state FROM checkpoints "
                       "WHERE session_id=? AND idx<?", (dst, src, limit))


def _store_path(sessions):
    base = getattr(sessions, "path", None) or getattr(sessions, "db_path", None)
    return Path(base).with_name("worldline.db") if base else HERE / "worldline.db"


def _origin(message, row=None):
    """Identity and birth time of one variant: the user message sent at the fork point.

    Every send (edit, regenerate) creates a new user message with its own run id and time,
    while switching to or continuing a variant keeps it, so this orders variants stably.
    """
    message = message if isinstance(message, dict) else {}
    born = message.get("created_at")
    key = message.get("run_id") or (f"t:{born}" if born is not None else None)
    if key is None:
        key = f"row:{row['id']}" if row else "live"
    if not isinstance(born, (int, float)):
        born = row["created"] if row else float("inf")
    return key, born


def variants(store, sid, messages, *, sessions=None):
    """For each user message: every variant at that point, in the order they were first sent.

    ``order`` holds a branch id per variant (``None`` for the live one) and ``current`` is the
    1-based position of the live variant. Older archived snapshots of a variant collapse into
    its latest one, so editing or switching back and forth never reshuffles positions.
    """
    rows = store.rows(sid)
    if not rows:
        return {}
    # The web snapshot can carry clipped previews. Only chats with archives need
    # the original texts used by both legacy branch hashes.
    if sessions is not None and any(m.get("page_stub") for m in messages):
        messages = sessions.get(sid, tail=0)["messages"]
    # Only fork points with an archive can have variants. Do not hash every growing
    # transcript prefix on every snapshot (quadratic work for long conversations).
    by_index = {}
    for row in rows:
        by_index.setdefault(row["idx"], []).append(row)
    # One running digest serves every fork point: the prefix hash at ``idx`` is the state
    # after ``idx`` messages (same bytes as ``_hash(messages[:idx])``), so a conversation
    # with many fork points is hashed once instead of once per fork point.
    out, full, running, done = {}, None, hashlib.sha1(), 0
    for idx in sorted(by_index):
        if not 0 <= idx < len(messages) or messages[idx].get("role") != "user":
            continue
        for m in messages[done:idx]:
            running.update(json.dumps([m.get("role"), m.get("text", "")], ensure_ascii=False).encode("utf-8"))
            running.update(b"\0")
        done = idx
        prefix = running.copy().hexdigest()
        live_key, live_born = _origin(messages[idx])
        slots = {live_key: (live_born, None)}
        for r in by_index[idx]:  # oldest first, so the latest snapshot of a variant wins
            if r["prefix"] != prefix:
                continue
            if full is None:
                full = _full(messages)
            if r["full"] == full:
                continue
            key, born = store.origin(r)
            if key == live_key:
                continue
            prev = slots.get(key)
            slots[key] = (min(born, prev[0]) if prev else born, r["id"])
        if len(slots) < 2:
            continue
        ordered = sorted(slots.items(), key=lambda kv: (kv[1][0], str(kv[0])))
        order = [bid for _, (_, bid) in ordered]
        out[str(idx)] = {"order": order, "branches": [b for b in order if b is not None],
                         "count": len(order), "current": order.index(None) + 1}
    return out


# Per-conversation choices made via sessions.remember(); they belong to the conversation, not to
# a point in its history, so rewinding or switching branches must not bring back older ones.
# ``model_key`` travels with ``model``: lookups prefer the key, so a checkpoint's stale key would
# otherwise override the model picked since and resend/regenerate would run on the old one.
SETTINGS = ("model", "model_key", "effort", "preset")


def _keep_settings(state, live):
    state, live = dict(state or {}), live or {}
    for key in SETTINGS:
        if key in live:
            state[key] = live[key]
        else:
            state.pop(key, None)
    return state


def _pack(store, stop, delay):
    if stop.wait(delay):
        return
    try:
        store.pack_history(stop)
    except Exception:
        log.warning("worldline history compression stopped", exc_info=True)


def apply(ctx, config):
    host, runs, sessions = ctx.get("web.host"), ctx.get("runs"), ctx.get("sessions")
    frontend, store = host.frontend, Store(_store_path(sessions))

    def started(data, nxt=None):
        """Remember the agent state as it was just before this user message."""
        try:
            sid, messages = data.get("session_id"), data.get("messages") or []
            idx = max((i for i in _user_indexes(messages)), default=None)
            if sid and idx is not None:
                store.checkpoint(sid, idx, _hash(messages[:idx]), sessions.state_of(sid))
        except Exception:
            logging.getLogger(__name__).exception("worldline checkpoint failed")
        return nxt(data) if nxt else None

    def snapshot(data, nxt):
        sid = data.get("session_id")
        if sid:
            try:
                data["worldline"] = variants(store, sid, data.get("messages") or [], sessions=sessions)
            except Exception:
                data["worldline"] = {}
        return nxt(data)


    def _refresh(sid, messages):
        """Push the rewritten conversation to the open page."""
        try:
            if sessions.current(light=True)["id"] == sid:
                frontend.messages = messages
        except Exception:
            pass
        data = frontend.snapshot()
        frontend._broadcast("snapshot", data)
        return data

    def _session(body):
        sid = (body or {}).get("session_id")
        if not sid:
            raise ValueError("session_id required")
        if runs.active_for(sid):
            raise RuntimeError("wait for the running task to finish")
        if _conducting(sid):
            raise RuntimeError("worldlines are off in conductor mode: its tasks cannot be rewound with the chat")
        return sid, sessions.get(sid)

    def _conducting(sid):
        # The conductor's task ledger lives outside the conversation, so rewinding or
        # branching the chat would leave dispatched tasks the new history knows nothing about.
        mode = ctx.get("conductor.mode")
        try:
            return bool(mode is not None and mode.enabled(sid))
        except Exception:
            return False


    def _guard(fn):
        # Only the storage mutation runs under the session lock. A route may return a
        # callable to finish outside it: snapshots (web.snapshot runs other plugins'
        # hooks, e.g. conductor/swarm, which take their own lock and then the session
        # lock) and runs.start (run.started subscribers) must not run while we hold it,
        # or the opposite lock order on their background threads deadlocks the host.
        def route(request):
            try:
                with sessions.lock:
                    result = fn(request.get("body") or {})
                return result() if callable(result) else result
            except ValueError as error:
                return 400, {"error": str(error)}
            except RuntimeError as error:
                return 409, {"error": str(error)}
        return route

    def fork(body):
        """Edit-and-resend (``text`` given) or regenerate a user message."""
        sid, current = _session(body)
        messages, idx = current["messages"], int(body.get("index", -1))
        if not (0 <= idx < len(messages)) or messages[idx].get("role") != "user":
            raise ValueError("index must point at a user message")
        state = store.state_before(sid, idx, _hash(messages[:idx]))
        if state is None:
            raise RuntimeError("no checkpoint for this message; it predates the worldline plugin")
        text = body.get("text")
        text = messages[idx].get("text", "") if text is None else str(text)
        # Editing changes only the text; the files sent with the message go along again.
        attachments = messages[idx].get("attachments") or None
        if not text.strip() and not attachments:
            raise ValueError("message is empty")
        store.archive(sid, idx, messages, current["state"])
        before = current["state"]
        with sessions._db() as db:
            sessions._write(db, current, messages[:idx], _keep_settings(state, before))

        def finish():
            _refresh(sid, messages[:idx])
            try:
                run = runs.start(text, session_id=sid, source="worldline", attachments=attachments)
            except Exception:
                # The run never started: put the conversation back instead of leaving it
                # cut off, unless another run took the session over in the meantime.
                with sessions.lock:
                    if not runs.active_for(sid):
                        with sessions._db() as db:
                            sessions._write(db, sessions.get(sid, light=True), messages, before)
                _refresh(sid, messages)
                raise
            return {"ok": True, "run": run}
        return finish


    def switch(body):
        """Swap the live conversation for an archived branch (the live one is archived first)."""
        sid, current = _session(body)
        branch_id = int(body.get("branch_id", 0))
        row = next((r for r in store.rows(sid) if r["id"] == branch_id), None)
        if row is None:
            raise ValueError("branch not found")
        messages, state = store.load(sid, branch_id)
        live, idx = current["messages"], row["idx"]
        if _hash(live[:idx]) != row["prefix"]:
            raise ValueError("branch does not share this conversation's history")
        store.archive(sid, idx, live, current["state"])
        with sessions._db() as db:
            sessions._write(db, current, messages, _keep_settings(state, current["state"]))
        return lambda: _refresh(sid, messages)

    def branch(body):
        """Open a new child session holding the conversation up to the end of this turn."""
        sid, current = _session(body)
        messages, idx = current["messages"], int(body.get("index", -1))
        if not (0 <= idx < len(messages)) or messages[idx].get("role") != "user":
            raise ValueError("index must point at a user message")
        end = next((i for i in _user_indexes(messages) if i > idx), len(messages))
        if end == len(messages):
            state = current["state"]
        else:
            state = store.state_before(sid, end, _hash(messages[:end]))
            if state is None:
                raise RuntimeError("no checkpoint for this message; it predates the worldline plugin")
        kept = messages[:end]
        child = sessions.create(parent_id=sid)
        with sessions._db() as db:
            sessions._write(db, child, kept, _keep_settings(state, current["state"]))
        store.copy_checkpoints(sid, child["id"], end)
        sessions.change("select", child["id"])
        return lambda: _refresh(child["id"], kept)

    def listing(body):
        sid = body.get("session_id")
        if not sid:
            raise ValueError("session_id required")
        return {"variants": variants(store, sid, sessions.get(sid, tail=0)["messages"])}

    ctx.on("run.started", started)
    ctx.on("web.snapshot", snapshot)
    ctx.scope.add(host.register("worldline", script=(HERE / "client.js") if (HERE / "client.js").is_file() else None, style=HERE / "client.css", order=40,
        routes={("POST", "fork"): _guard(fork), ("POST", "switch"): _guard(switch), ("POST", "branch"): _guard(branch),
                ("POST", "list"): _guard(listing)}))

    # Old rows are compressed in the background, well after startup.
    stop = threading.Event()
    worker = threading.Thread(target=_pack, args=(store, stop, 90), name="worldline-pack", daemon=True)
    worker.start()

    def close():
        stop.set()
        worker.join(timeout=10)   # at most one batch to finish
    return close
