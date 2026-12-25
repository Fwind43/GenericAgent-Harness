"""Durable conversations, with optional per-session execution reservations."""
from __future__ import annotations

import copy
from contextlib import contextmanager
import hashlib
import json
import logging
import re
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

from . import model_keys, startup
from .packed import MIN_BYTES, pack, unpack
from .message_summary import (MessageTail, SnapshotTail, accumulate_stats, add_stats,
                              empty_stats, finalize_stats, page_stub, subtract_stats)

log = logging.getLogger(__name__)


def capture(agent):
    handler = getattr(agent, "handler", None)
    working = getattr(handler, "working", {})
    client = getattr(agent, "llmclient", None)
    backend = getattr(client, "backend", None)   # None before any model exists
    return copy.deepcopy({
        "history": getattr(handler, "history_info", agent.history),
        "raw": getattr(backend, "history", []),
        "working": {k: working[k] for k in ("key_info", "passed_sessions") if k in working},
        "model": getattr(backend, "name", ""),
        "model_key": model_keys.key_of(client),
        "effort": getattr(agent, "gah_reasoning_effort", None),
    })


EFFORTS = ("low", "medium", "high", "xhigh", "max")


FALLBACK_EFFORT = "high"
_CLAUDE_EFFORT = re.compile(r"claude-(?:opus-4-[5-9]|sonnet-4-[6-9]|(?:opus|sonnet|fable)-[5-9])(?!\d)")
_GPT_EFFORT = re.compile(r"(?:^|[/:])(?:gpt-[5-9](?!\d)(?!.*chat)|o[134](?!\d)(?!-(?:mini-\d|preview))(?!.*chat))")
_OTHER_EFFORT = re.compile(r"(?:^|[/:])(?:deepseek-v4|gemini-(?:[3-9](?!\d)|helium))")
_EFFORT_IN_NAME = re.compile(r"-(?:none|minimal|low|medium|high|xhigh|max)$")


def _fallback_effort(session):
    """Effort for a model configured without one, or None when sending it could be rejected."""
    model = str(getattr(session, "model", "") or "").lower()
    if getattr(session, "thinking_type", None) == "disabled" or _EFFORT_IN_NAME.search(model):
        return None
    kind = type(session).__name__   # NativeOAISession subclasses NativeClaudeSession
    if "Claude" in kind and "OAI" not in kind:
        known = _CLAUDE_EFFORT.search(model)
    elif _GPT_EFFORT.search(model):
        # Newer GPT models reject effort together with tools on chat completions.
        known = getattr(session, "api_mode", "") == "responses"
    else:
        known = _OTHER_EFFORT.search(model)
    return FALLBACK_EFFORT if known else None


def default_effort(backend):
    """What applies when the conversation picks nothing: the model's config, then the fallback."""
    if backend is None or not hasattr(backend, "reasoning_effort"):
        return None
    configured = getattr(backend, "_gah_effort_default", backend.reasoning_effort)
    return configured or _fallback_effort(backend)


def apply_effort(agent):
    """Per-conversation override; None keeps the model's own config or the fallback."""
    backend = getattr(getattr(agent, "llmclient", None), "backend", None)
    if backend is None or not hasattr(backend, "reasoning_effort"):
        return
    chosen = getattr(agent, "gah_reasoning_effort", None)
    # A failover group writes through to every member, so resolve each one separately.
    members = getattr(backend, "_sessions", None)
    for session in members if isinstance(members, list) and members else [backend]:
        if not hasattr(session, "_gah_effort_default"):
            session._gah_effort_default = session.reasoning_effort
        session.reasoning_effort = chosen or default_effort(session)


def restore(agent, state):
    """GA creates a real handler on the next task; only its working memory survives."""
    state = copy.deepcopy(state)
    for client in getattr(agent, "llmclients", None) or []:
        if hasattr(client, "backend"):
            client.backend.history = []
        if hasattr(client, "last_tools"):
            client.last_tools = ""
    agent.history = state.get("history", [])
    # Per-conversation model, by mykey.py key (name only for older state); an
    # unconfigured model keeps the current client.
    hit = model_keys.find(getattr(agent, "llmclients", None), state.get("model_key"), state.get("model"))
    if hit:
        i, agent.llmclient = hit
        if hasattr(agent, "llm_no"):
            agent.llm_no = i
    effort = state.get("effort")
    agent.gah_reasoning_effort = effort if effort in EFFORTS else None
    backend = getattr(getattr(agent, "llmclient", None), "backend", None)
    if backend is not None:
        backend.history = state.get("raw", [])
    working = state.get("working", {})
    agent.handler = SimpleNamespace(working=working, code_stop_signal=[]) if working else None
    if hasattr(agent, "all_outputs"):
        agent.all_outputs = []


def settle(messages, status, error=None):
    """Close every unfinished message/turn/tool after a run or service interruption.

    Returns whether anything changed.
    """
    changed = False
    for message in messages:
        if message.get("status") == "running":
            message["status"] = status
            changed = True
            if error:
                message["error"] = error
        for turn in message.get("turns", []):
            if turn.get("status") == "running":
                turn["status"] = status
                changed = True
            for tool in turn.get("tools", []):
                if tool.get("status") == "running":
                    tool["status"] = status
                    changed = True
    return changed


def has_running(messages):
    """True when settle() would change something: any message/turn/tool still "running"."""
    for message in messages:
        if not isinstance(message, dict):
            continue
        if message.get("status") == "running":
            return True
        for turn in message.get("turns") or ():
            if not isinstance(turn, dict):
                continue
            if turn.get("status") == "running":
                return True
            if any(isinstance(t, dict) and t.get("status") == "running" for t in turn.get("tools") or ()):
                return True
    return False


class Sessions:
    """SQLite conversations. Selection is UI state, never a running task's identity.

    CLI/TUI retain the single-agent busy guard. A run service can enable parallel
    selection and reserve individual sessions instead. Deleted rows are tombstones.
    No API credentials belong in conversation or run records.
    """
    def __init__(self, agent, path):
        self.agent = agent
        self.path = Path(path).expanduser().resolve()
        self.lock = threading.RLock()
        self._ready = False
        self.reserved = False
        self.parallel = False
        self.active = set()
        # Optional scope resolver for root chats: (base, project_id) -> (workspace, project_id).
        # Without it a root chat copies the current chat's scope.
        self.root_scope = None
        # Resolvers sid -> ids of child sessions deleted together with it (e.g. a
        # conductor's dispatched workers). Only direct, live children are honoured.
        self.cascades = []
        # Per-request "chat on screen" (parallel mode only). Each web client names the chat it
        # shows; current() then answers for that client instead of the host-wide selection.
        self._viewer = threading.local()
        # Idle connections reused across threads (opening one costs ~2ms on Windows, and the web
        # UI serves each request on a fresh thread, so a per-thread cache would rarely hit).
        # _gen invalidates every handle handed out before close().
        self._pool = []
        self._pool_lock = threading.Lock()
        self._gen = 0

    def view(self, sid=None):
        """Bind this thread to the chat its client shows; None restores the host-wide selection."""
        ok = self.parallel and isinstance(sid, str) and 0 < len(sid) <= 64
        self._viewer.sid = sid if ok else None

    def _current_id(self, db):
        """Id of this thread's chat: its client's own when still alive, else the host-wide one."""
        sid = getattr(self._viewer, "sid", None)
        if sid and db.execute("SELECT 1 FROM sessions INDEXED BY session_lookup "
                              "WHERE id=? AND deleted=0", (sid,)).fetchone():
            return sid
        row = db.execute("SELECT value FROM meta WHERE key='current'").fetchone()
        return row[0] if row else None

    _POOL_MAX = 8   # idle handles kept; extra ones from concurrent bursts are closed

    def _connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # Handles move between threads via the pool, never used by two at once (and the
        # bundled SQLite is serialized-threadsafe), so the same-thread check is lifted.
        db = sqlite3.connect(self.path, timeout=15, check_same_thread=False)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=15000")
        return db

    @contextmanager
    def _db(self):
        """A transaction on a pooled connection: commit on success, rollback on error.

        Each call holds its handle exclusively, so a nested call gets a different one and its
        transaction stays independent of the outer one exactly as with per-call connections.
        """
        entry = None
        with self._pool_lock:
            while self._pool:
                cand = self._pool.pop()
                if cand[1] == self._gen and cand[2] == self.path:
                    entry = cand
                    break
                self._discard(cand[0])
            gen = self._gen
        if entry is None:
            entry = (self._connect(), gen, self.path)
        db = entry[0]
        try:
            if db.in_transaction:
                db.rollback()
            with db:
                yield db
        finally:
            try:
                db.set_trace_callback(None)
                reusable = not db.in_transaction   # never pool a handle with an open transaction
            except Exception:
                reusable = False
            with self._pool_lock:
                if (reusable and entry[1] == self._gen and entry[2] == self.path
                        and len(self._pool) < self._POOL_MAX):
                    self._pool.append(entry)
                    db = None
            if db is not None:
                self._discard(db)

    @staticmethod
    def _discard(db):
        try:
            db.close()
        except Exception:
            pass

    def close(self):
        """Close idle pooled connections; handles in use are closed when released."""
        with self._pool_lock:
            items, self._pool = self._pool, []
            self._gen += 1
        for db, _, _ in items:
            self._discard(db)

    def _idle(self):
        q = getattr(self.agent, "task_queue", None)
        if self.reserved or getattr(self.agent, "is_running", False) or getattr(q, "unfinished_tasks", 0):
            raise RuntimeError("agent is still running")

    def _new(self, db, workspace="", project_id="", parent_id="", title="\u65b0\u4f1a\u8bdd"):
        sid = uuid.uuid4().hex
        now = time.time()
        db.execute("INSERT INTO sessions (id,title,updated,messages,state,deleted,workspace,project_id,parent_id,read_at) VALUES (?,?,?,?,?,0,?,?,?,?)",
                   (sid, title, now, "", "{}", workspace, project_id, parent_id, now))
        return sid

    def _select(self, db, sid, view=True, *, repair_default=False):
        # Page navigation is request-local. Only unbound callers (CLI / legacy
        # clients) and deletion of the fallback itself can move the default.
        bound = getattr(self._viewer, "sid", None)
        if not bound or repair_default:
            db.execute("INSERT OR REPLACE INTO meta VALUES ('current', ?)", (sid,))
        if view and bound:
            self._viewer.sid = sid
        # Don't rewrite a potentially large state blob just to advance an already-current
        # read marker. Background writes explicitly reset it, including on equal timestamps.
        db.execute("UPDATE sessions SET read_at=MAX(updated,?) WHERE id=? AND read_at<updated",
                   (time.time(), sid))

    def _init(self):
        if self._ready:
            return
        self._idle()
        with self._db() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=NORMAL")
            # Transcripts live one row per message: a checkpoint of a long chat rewrites only the
            # messages that changed instead of the whole JSON array. sessions.messages='' marks a
            # migrated chat; a non-empty value is a legacy transcript, migrated on its next write.
            db.execute("CREATE TABLE IF NOT EXISTS session_messages (session_id TEXT NOT NULL, idx INTEGER NOT NULL,"
                       " digest BLOB NOT NULL, body TEXT NOT NULL, head TEXT, PRIMARY KEY (session_id, idx))")
            msg_columns = {r[1] for r in db.execute("PRAGMA table_info(session_messages)")}
            if "head" not in msg_columns:
                db.execute("ALTER TABLE session_messages ADD COLUMN head TEXT")
            db.execute("CREATE INDEX IF NOT EXISTS session_message_digest ON session_messages (session_id, idx, digest)")
            # Keep history previews on separate pages from large tool results and full texts.
            db.execute("CREATE TABLE IF NOT EXISTS session_previews (session_id TEXT NOT NULL, idx INTEGER NOT NULL,"
                       " digest BLOB NOT NULL, preview TEXT NOT NULL, PRIMARY KEY (session_id, idx)) WITHOUT ROWID")
            # Cached session-wide stats totals so tail-only opens avoid scanning history.
            db.execute("CREATE TABLE IF NOT EXISTS session_stats (session_id TEXT PRIMARY KEY,"
                       " msg_count INTEGER NOT NULL, last_digest BLOB NOT NULL, stats TEXT NOT NULL) WITHOUT ROWID")
            db.execute("CREATE TABLE IF NOT EXISTS sessions (id TEXT PRIMARY KEY, title TEXT NOT NULL, updated REAL NOT NULL, messages TEXT NOT NULL, state TEXT NOT NULL, deleted INTEGER NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            # Bump when message_summary.message_stats semantics change so old cached totals recompute once.
            stats_ver = db.execute("SELECT value FROM meta WHERE key='stats_version'").fetchone()
            if not stats_ver or stats_ver[0] != "2":
                db.execute("DELETE FROM session_stats")
                db.execute("DELETE FROM session_previews WHERE preview LIKE '%\"model\":\"acp:%'")
                db.execute("INSERT OR REPLACE INTO meta VALUES('stats_version', '2')")
            columns = {r[1] for r in db.execute("PRAGMA table_info(sessions)")}
            for column in ("workspace", "project_id", "parent_id"):
                if column not in columns:
                    db.execute(f"ALTER TABLE sessions ADD COLUMN {column} TEXT NOT NULL DEFAULT ''")
            if "pinned" not in columns:   # pin time; 0 = not pinned
                db.execute("ALTER TABLE sessions ADD COLUMN pinned REAL NOT NULL DEFAULT 0")
            if "read_at" not in columns:  # last time the user saw the chat; existing chats start read
                db.execute("ALTER TABLE sessions ADD COLUMN read_at REAL NOT NULL DEFAULT 0")
                db.execute("UPDATE sessions SET read_at=updated")
            if "live" not in columns:
                # 1 = the chat may hold a "running" status, so startup recovery reads only these
                # rows instead of scanning every transcript (GBs of history) on each launch.
                db.execute("ALTER TABLE sessions ADD COLUMN live INTEGER NOT NULL DEFAULT 0")
                self._index_live(db)
            db.execute("CREATE INDEX IF NOT EXISTS session_parent ON sessions(parent_id)")
            # live sits after the wide transcript column, so even a scan for live=1 would walk
            # every legacy transcript's overflow pages; this tiny partial index holds only flagged rows.
            db.execute("CREATE INDEX IF NOT EXISTS session_live ON sessions(id) WHERE live=1 AND deleted=0")
            # Cover the sidebar projection and its ordering without reading transcript/state
            # overflow pages from the wide sessions table. Also migrates existing databases.
            db.execute("CREATE INDEX IF NOT EXISTS session_listing ON sessions "
                       "(deleted,pinned DESC,updated DESC,id,title,workspace,project_id,parent_id,read_at)")
            # A primary-key lookup still visits the wide table row. Keep light per-chat
            # reads off transcript/state overflow pages, including on existing databases.
            db.execute("CREATE INDEX IF NOT EXISTS session_lookup ON sessions "
                       "(id,deleted,title,updated,workspace,project_id,parent_id,pinned,read_at)")
            row = db.execute("SELECT value FROM meta WHERE key='current'").fetchone()
            sid = row[0] if row else None
            if not db.execute("SELECT 1 FROM sessions WHERE id=? AND deleted=0", (sid,)).fetchone():
                self._select(db, self._new(db))
            # Recover all conversations, not only the one selected when the host died.
            self._recover(db)
        self._compact()
        self._ready = True
        restore(self.agent, self.state_of(self.current(light=True)["id"]))

    # Encodings of a "running" status: json.dumps' default separators, plus compact JSON.
    _RUNNING_TOKENS = ('"status": "running"', '"status":"running"')

    @classmethod
    def _index_live(cls, db):
        """One-time backfill of sessions.live for a database created before the column.

        SQLite matches the status tokens without Python decoding anything; a false hit (the
        token inside some text) only costs one decode at the next recovery, which clears it.
        Such a database also predates compressed bodies, so every body is still searchable text.
        """
        startup.progress("sessions", "index")

        def match(col):
            return "(" + " OR ".join(f"instr({col}, '{t}')>0" for t in cls._RUNNING_TOKENS) + ")"
        db.execute(f"UPDATE sessions SET live=1 WHERE deleted=0 AND ({match('messages')} OR id IN "
                   f"(SELECT session_id FROM session_messages WHERE {match('body')}))")

    def migrate_legacy(self, stop=None, pause=0.05):
        """Move legacy single-column transcripts into session_messages, one chat per transaction.

        A legacy row keeps its whole transcript ahead of every later column, so even reading its
        state or workspace walks the overflow chain. Meant for a background thread after startup:
        the store lock is held for one chat at a time and the content is unchanged (``updated``
        stays put). When everything moved, the next start compacts the freed space once.
        Returns the number of chats migrated.
        """
        if not self._ready:
            return 0
        with self._db() as db:   # one read-only scan, outside the store lock
            try:   # octet_length (SQLite 3.43+) reads the size from the record header only
                ids = [r[0] for r in db.execute("SELECT id FROM sessions WHERE deleted=0 AND octet_length(messages)>0")]
            except sqlite3.OperationalError:
                ids = [r[0] for r in db.execute("SELECT id FROM sessions WHERE deleted=0 AND messages<>''")]
        moved = failed = 0
        for sid in ids:
            if stop is not None and stop.wait(pause):
                return moved
            try:
                with self.lock, self._db() as db:
                    row = db.execute("SELECT messages FROM sessions WHERE id=? AND deleted=0", (sid,)).fetchone()
                    if row is None or not row[0]:
                        continue   # deleted or rewritten since the scan
                    messages = json.loads(row[0])
                    if not isinstance(messages, list):
                        raise ValueError("transcript is not a list")
                    self._store_messages(db, sid, self._bodies(messages), messages=messages)
                moved += 1
            except Exception:
                failed += 1   # left as-is; still readable, retried on the next start
                log.warning("legacy transcript migration skipped chat %s", sid, exc_info=True)
        if moved and not failed:
            with self._db() as db:
                db.execute("INSERT OR REPLACE INTO meta VALUES ('compact', '1')")
        return moved

    _PACK_BATCH = 4 << 20   # text bytes compressed per write transaction

    def pack_history(self, stop=None, pause=0.05):
        """Compress large message rows stored before compression existed; returns rows changed.

        Runs once per database, in the background. Compression happens outside the store lock,
        and a row is swapped only while its digest is unchanged, so a chat being written keeps
        its newer content. An interrupted pass resumes on the next start.
        """
        if not self._ready:
            return 0
        with self._db() as db:
            if db.execute("SELECT 1 FROM meta WHERE key='packed'").fetchone():
                return 0
            ids = [r[0] for r in db.execute("SELECT id FROM sessions")]
        changed = failed = 0
        for sid in ids:
            try:
                with self._db() as db:
                    todo = self._unpacked(db, sid)
                while todo:
                    if stop is not None and stop.wait(pause):
                        return changed
                    batch, size = [], 0
                    with self._db() as db:
                        while todo and size < self._PACK_BATCH:
                            idx, digest = todo.pop()
                            row = db.execute("SELECT body, head FROM session_messages "
                                             "WHERE session_id=? AND idx=? AND digest=?", (sid, idx, digest)).fetchone()
                            if row is None:
                                continue   # rewritten since the scan, so already stored packed
                            size += sum(len(v) for v in row if isinstance(v, str))
                            batch.append((pack(row[0], 6), pack(row[1], 6), sid, idx, digest))
                    with self.lock, self._db() as db:
                        db.executemany("UPDATE session_messages SET body=?, head=? "
                                       "WHERE session_id=? AND idx=? AND digest=?", batch)
                    changed += len(batch)
            except Exception:
                failed += 1   # left as-is; plain rows stay readable, retried on the next start
                log.warning("history compression skipped chat %s", sid, exc_info=True)
        with self.lock, self._db() as db:
            db.execute("INSERT OR REPLACE INTO meta VALUES ('compact', '1')")
            if not failed:
                db.execute("INSERT OR REPLACE INTO meta VALUES ('packed', '1')")
        return changed

    @staticmethod
    def _unpacked(db, sid):
        """(idx, digest) of one chat's rows that still hold large plain text."""
        def query(size):   # octet_length (SQLite 3.43+) reads the size from the record header only
            return ("SELECT idx, digest FROM session_messages WHERE session_id=? AND ("
                    f"(typeof(body)='text' AND {size}(body)>=?) OR (typeof(head)='text' AND {size}(head)>=?))")
        args = (sid, MIN_BYTES, MIN_BYTES)
        try:
            return [tuple(r) for r in db.execute(query("octet_length"), args)]
        except sqlite3.OperationalError:
            return [tuple(r) for r in db.execute(query("length"), args)]

    _COMPACT_MIN = 256 << 20   # free bytes worth a one-time VACUUM
    _COMPACT_MAX = 64 << 20    # bytes left to copy, about 4 s; a start must not wait longer

    def _compact(self):
        """Reclaim the space a finished migration or compression freed: one VACUUM on the next start.

        The start waits for it, and it takes longer the more data is left: 222 s with 1.4 GB, while the
        desktop app gives up after 120 s without progress. So only small databases shrink; in larger ones
        the free pages are used for new data.
        """
        with self._db() as db:
            if not db.execute("SELECT 1 FROM meta WHERE key='compact'").fetchone():
                return
            db.execute("DELETE FROM meta WHERE key='compact'")
            size = db.execute("PRAGMA page_size").fetchone()[0]
            free = db.execute("PRAGMA freelist_count").fetchone()[0] * size
            total = db.execute("PRAGMA page_count").fetchone()[0] * size
        if free < self._COMPACT_MIN or free * 4 < total or total - free > self._COMPACT_MAX:
            return
        startup.progress("sessions", "compact")
        db = self._connect()
        try:
            db.execute("VACUUM")
        except Exception:   # e.g. disk full: the database stays valid, only larger
            log.warning("session database compaction failed", exc_info=True)
        finally:
            db.close()

    @classmethod
    def _recover(cls, db):
        """Mark work left "running" by a dead host as interrupted.

        Only chats flagged ``live`` (written with a running status) are read, so a cold start
        over GBs of history no longer scans or decodes it all (issue #2). Every visited chat is
        cleared afterwards, including false hits and undecodable rows, so none is revisited.
        Long recoveries report startup progress so a supervising shell does not take them for
        a hang.
        """
        rows = db.execute("SELECT id FROM sessions WHERE live=1 AND deleted=0").fetchall()
        total, last = len(rows), time.monotonic()
        for i, (sid,) in enumerate(rows, 1):
            try:
                messages = cls._load(db, sid)
            except ValueError:
                messages = None
            if messages is not None and settle(messages, "interrupted", "Service interrupted; not automatically retried"):
                cls._store_messages(db, sid, cls._bodies(messages), messages=messages)
            db.execute("UPDATE sessions SET live=0 WHERE id=?", (sid,))
            if time.monotonic() - last >= 2:
                last = time.monotonic()
                startup.progress("sessions", f"recover {i}/{total}")

    OUTLINE_TEXT = 200

    @classmethod
    def _clip(cls, text):
        return text[:cls.OUTLINE_TEXT] if isinstance(text, str) and len(text) > cls.OUTLINE_TEXT else text

    @classmethod
    def _head_turn(cls, turn):
        if not isinstance(turn, dict):
            return turn
        out = {k: v for k, v in turn.items() if k not in ("thinking", "prompt", "tools")}
        for key in ("summary", "reply"):
            if key in out:
                out[key] = cls._clip(out[key])
        tools = turn.get("tools")
        if isinstance(tools, list):
            out["tools"] = [
                {k: v for k, v in t.items() if k not in ("data", "args", "data_lazy", "data_chars")}
                if isinstance(t, dict) else t for t in tools
            ]
        return out

    @classmethod
    def _head_json(cls, message):
        """Compact JSON for an older message row, or None when body itself is already light.

        Keeps top-level fields (including full ``text`` so worldline hashes stay exact) while
        stripping heavy turn payloads and marking ``partial=True``.
        """
        if not isinstance(message, dict) or not isinstance(message.get("turns"), list) or not message["turns"]:
            return None
        out = dict(message, partial=True)
        out["turns"] = [cls._head_turn(t) for t in message["turns"]]
        return json.dumps(out, ensure_ascii=False, allow_nan=False)

    @staticmethod
    def _reject_partial(messages):
        if any(isinstance(m, dict) and m.get("partial") for m in messages):
            raise ValueError("cannot persist partial message outlines")

    @classmethod
    def _bodies(cls, messages):
        cls._reject_partial(messages)
        return [json.dumps(m, ensure_ascii=False, allow_nan=False) for m in messages]

    @staticmethod
    def _digest(body):
        return hashlib.blake2b(body.encode("utf-8", "surrogatepass"), digest_size=8).digest()

    @staticmethod
    def _joined(db, sid, legacy=None, *, tail=None):
        """One chat's transcript as JSON text: the legacy column while set, else its message rows.

        When ``tail`` is an integer, only the newest ``tail`` rows read full ``body``; earlier rows
        prefer the compact ``head`` column (falling back to ``body`` when NULL).
        """
        if legacy is None:
            row = db.execute("SELECT messages FROM sessions WHERE id=?", (sid,)).fetchone()
            legacy = row[0] if row is not None else ""
        if legacy:
            return legacy
        if tail is None:
            rows = db.execute("SELECT body FROM session_messages WHERE session_id=? ORDER BY idx", (sid,))
        else:
            keep = max(0, int(tail))
            if keep == 0:
                rows = db.execute(
                    "SELECT COALESCE(head, body) FROM session_messages WHERE session_id=? ORDER BY idx",
                    (sid,),
                )
            else:
                count = db.execute("SELECT COUNT(*) FROM session_messages WHERE session_id=?", (sid,)).fetchone()[0]
                cut = count - keep
                if cut <= 0:
                    rows = db.execute("SELECT body FROM session_messages WHERE session_id=? ORDER BY idx", (sid,))
                else:
                    rows = db.execute(
                        "SELECT CASE WHEN idx < ? THEN COALESCE(head, body) ELSE body END "
                        "FROM session_messages WHERE session_id=? ORDER BY idx",
                        (cut, sid),
                    )
        return "[" + ",".join(unpack(r[0]) for r in rows) + "]"

    @staticmethod
    def _preview(message):
        return json.dumps(page_stub(message), ensure_ascii=False, allow_nan=False, separators=(",", ":"))

    _UPSERT_PREVIEW = "INSERT OR REPLACE INTO session_previews (session_id,idx,digest,preview) VALUES (?,?,?,?)"
    _UPSERT_STATS = "INSERT OR REPLACE INTO session_stats (session_id,msg_count,last_digest,stats) VALUES (?,?,?,?)"

    @classmethod
    def _compute_stats(cls, db, sid):
        """Backfill/recompute aggregate stats for all stored messages of ``sid`` from previews."""
        total = empty_stats()
        missing = []
        for idx, digest, preview in db.execute(
            "SELECT m.idx,m.digest,p.preview FROM session_messages AS m INDEXED BY session_message_digest "
            "LEFT JOIN session_previews AS p ON p.session_id=m.session_id AND p.idx=m.idx AND p.digest=m.digest "
            "WHERE m.session_id=? ORDER BY m.idx", (sid,)
        ):
            if preview is None:
                missing.append((idx, digest))
            else:
                add_stats(total, json.loads(preview))
        for offset in range(0, len(missing), 400):
            batch = missing[offset:offset + 400]
            digests_by_idx = dict(batch)
            placeholders = ",".join("?" for _ in batch)
            repairs = []
            for idx, raw in db.execute(
                "SELECT idx,COALESCE(head,body) FROM session_messages "
                f"WHERE session_id=? AND idx IN ({placeholders})", (sid, *digests_by_idx)
            ):
                stub = page_stub(json.loads(unpack(raw)))
                add_stats(total, stub)
                repairs.append((sid, idx, digests_by_idx[idx],
                                json.dumps(stub, ensure_ascii=False, allow_nan=False, separators=(",", ":"))))
            db.executemany(cls._UPSERT_PREVIEW, repairs)
        return finalize_stats(total, keep_internal=True)

    @classmethod
    def _snapshot(cls, db, sid, keep, *, start=0, end=None):
        # This index covers the history scan. Check digests too: older applications
        # sharing a database can rewrite a branch without updating its previews.
        last = db.execute("SELECT MAX(idx) FROM session_messages WHERE session_id=?", (sid,)).fetchone()[0]
        if last is None:
            return []
        cut = max(0, last + 1 - max(0, keep)) if end is None else min(end, last + 1)
        parts, missing = [], []
        for idx, digest, preview in db.execute(
            "SELECT m.idx,m.digest,p.preview FROM session_messages AS m INDEXED BY session_message_digest "
            "LEFT JOIN session_previews AS p ON p.session_id=m.session_id AND p.idx=m.idx AND p.digest=m.digest "
            "WHERE m.session_id=? AND m.idx>=? AND m.idx<? ORDER BY m.idx", (sid, start, cut)
        ):
            if preview is None:
                missing.append((idx, digest, len(parts)))
            parts.append(preview)
        # Read only missing heads in batches, staying below SQLite's parameter limit.
        # Warm snapshots keep their covering scan without reading historical bodies.
        for start in range(0, len(missing), 400):
            batch = missing[start:start + 400]
            positions = {idx: (digest, pos) for idx, digest, pos in batch}
            placeholders = ",".join("?" for _ in batch)
            repairs = []
            for idx, raw in db.execute(
                "SELECT idx,COALESCE(head,body) FROM session_messages "
                f"WHERE session_id=? AND idx IN ({placeholders})", (sid, *positions)
            ):
                digest, pos = positions[idx]
                preview = cls._preview(json.loads(unpack(raw)))
                parts[pos] = preview
                repairs.append((sid, idx, digest, preview))
            db.executemany(cls._UPSERT_PREVIEW, repairs)
        if end is None:
            parts.extend(unpack(row[0]) for row in db.execute(
                "SELECT body FROM session_messages WHERE session_id=? AND idx>=? ORDER BY idx", (sid, cut)
            ))
        return json.loads("[" + ",".join(parts) + "]")

    @classmethod
    def _load(cls, db, sid, legacy=None, *, tail=None):
        if isinstance(tail, SnapshotTail) and legacy == "":
            return cls._snapshot(db, sid, tail.size)
        return json.loads(cls._joined(db, sid, legacy, tail=tail))

    @classmethod
    def _store_messages(cls, db, sid, bodies, digests=None, heads=None, messages=None):
        """Store a transcript as one row per message, writing only rows whose content changed.

        Unchanged messages cost an 8-byte digest read (covered by session_message_digest), so a
        checkpoint of a long chat whose tail grows no longer rewrites the whole history.
        """
        if messages is not None:
            cls._reject_partial(messages)
        old = dict(db.execute("SELECT idx, digest FROM session_messages WHERE session_id=?", (sid,)).fetchall())
        rows = []
        last_digest = b""
        for i, body in enumerate(bodies):
            digest = digests[i] if digests is not None else cls._digest(body)
            last_digest = digest
            if old.get(i) != digest:
                if heads is not None:
                    head = heads[i]
                elif messages is not None:
                    head = cls._head_json(messages[i])
                else:
                    head = None
                rows.append((sid, i, digest, body, head))
        truncated = bool(old) and max(old) >= len(bodies)
        new_previews = [
            (i, digest, page_stub(messages[i] if messages is not None else json.loads(head or body)))
            for _, i, digest, body, head in rows
        ]
        # Update cached session totals before overwriting/deleting old previews.
        # For small transcripts or bulk rewrites with ``messages`` already in memory,
        # accumulate directly without reading or decoding old DB rows.
        total_stats = None
        if bodies and (rows or truncated):
            if messages is not None and (not old or len(bodies) <= 32 or len(rows) * 2 >= len(bodies)):
                total_stats = accumulate_stats(messages, keep_internal=True)
            elif not old:
                total_stats = accumulate_stats((stub for _, _, stub in new_previews), keep_internal=True)
            else:
                cached = db.execute(
                    "SELECT msg_count, last_digest, stats FROM session_stats WHERE session_id=?", (sid,)
                ).fetchone()
                if cached is not None and cached[0] == len(old) and cached[1] == old.get(len(old) - 1, b""):
                    removed = [i for _, i, *_ in rows if i in old]
                    if truncated:
                        removed.extend(i for i in old if i >= len(bodies))
                    old_previews = {}
                    for offset in range(0, len(removed), 400):
                        batch = removed[offset:offset + 400]
                        placeholders = ",".join("?" for _ in batch)
                        for idx, digest, raw_preview in db.execute(
                            f"SELECT idx,digest,preview FROM session_previews WHERE session_id=? AND idx IN ({placeholders})",
                            (sid, *batch),
                        ):
                            if digest == old.get(idx):
                                old_previews[idx] = raw_preview
                    if len(old_previews) == len(removed):
                        total_stats = json.loads(cached[2])
                        for raw_preview in old_previews.values():
                            add_stats(total_stats, json.loads(raw_preview), sign=-1)
                        for _, _, stub in new_previews:
                            add_stats(total_stats, stub)
                        total_stats = finalize_stats(total_stats, keep_internal=True)
        if rows:
            stored = [(s, i, digest, pack(body), pack(head)) for s, i, digest, body, head in rows]
            db.executemany(
                "INSERT OR REPLACE INTO session_messages (session_id,idx,digest,body,head) VALUES (?,?,?,?,?)",
                stored,
            )
            db.executemany(cls._UPSERT_PREVIEW, (
                (sid, i, digest, json.dumps(stub, ensure_ascii=False, allow_nan=False, separators=(",", ":")))
                for i, digest, stub in new_previews
            ))
        if truncated:
            db.execute("DELETE FROM session_messages WHERE session_id=? AND idx>=?", (sid, len(bodies)))
            db.execute("DELETE FROM session_previews WHERE session_id=? AND idx>=?", (sid, len(bodies)))
        if not bodies:
            db.execute("DELETE FROM session_stats WHERE session_id=?", (sid,))
        elif rows or truncated:
            if total_stats is None:
                total_stats = (accumulate_stats(messages, keep_internal=True)
                               if messages is not None else cls._compute_stats(db, sid))
            db.execute(cls._UPSERT_STATS, (
                sid, len(bodies), last_digest,
                json.dumps(total_stats, ensure_ascii=False, allow_nan=False, separators=(",", ":")),
            ))
        db.execute("UPDATE sessions SET messages='' WHERE id=? AND messages<>''", (sid,))
        if messages is not None:
            live = int(has_running(messages))
        else:   # bodies only: the token test may over-flag, which recovery later clears
            live = int(any(t in b for b in bodies for t in cls._RUNNING_TOKENS))
        db.execute("UPDATE sessions SET live=? WHERE id=? AND live<>?", (live, sid, live))

    @staticmethod
    def _blank(db, sid, legacy):
        """True when a chat has no transcript yet, in either storage form, without decoding it."""
        if legacy:
            return legacy.strip() == "[]"
        return db.execute("SELECT 1 FROM session_messages WHERE session_id=? LIMIT 1", (sid,)).fetchone() is None

    @classmethod
    def _decode(cls, row, db=None, *, tail=None):
        """Row -> dict; a migrated transcript is read from session_messages through ``db``."""
        if row is None:
            raise ValueError("session not found")
        result = dict(row)
        if "messages" in result:
            legacy = result["messages"]
            if not legacy and db is None:
                raise RuntimeError("decoding a migrated transcript needs the open connection")
            if isinstance(tail, MessageTail):
                if legacy:
                    items = json.loads(legacy)
                    total = len(items)
                    start = max(0, total - max(0, tail.size))
                    result.update(messages_start=start, messages_total=total, messages=items[start:])
                    if start > 0:
                        result["history_stats"] = accumulate_stats(items[:start], end=start)
                else:
                    sid = result["id"]
                    total = cls._message_count(db, sid)
                    start = max(0, total - max(0, tail.size))
                    tail_rows = db.execute(
                        "SELECT digest, body FROM session_messages WHERE session_id=? AND idx>=? AND idx<? ORDER BY idx",
                        (sid, start, total)).fetchall()
                    tail_msgs = json.loads("[" + ",".join(unpack(r[1]) for r in tail_rows) + "]")
                    result.update(messages_start=start, messages_total=total, messages=tail_msgs)
                    if start > 0:
                        if tail_rows:
                            last_digest = tail_rows[-1][0]
                        else:
                            last_row = db.execute(
                                "SELECT digest FROM session_messages WHERE session_id=? AND idx=?", (sid, total - 1)
                            ).fetchone()
                            last_digest = last_row[0] if last_row else b""
                        cached = db.execute(
                            "SELECT msg_count, last_digest, stats FROM session_stats WHERE session_id=?", (sid,)
                        ).fetchone()
                        if cached is not None and cached[0] == total and cached[1] == last_digest:
                            total_stats = json.loads(cached[2])
                        else:
                            total_stats = cls._compute_stats(db, sid)
                            db.execute(cls._UPSERT_STATS, (
                                sid, total, last_digest,
                                json.dumps(total_stats, ensure_ascii=False, allow_nan=False, separators=(",", ":")),
                            ))
                        result["history_stats"] = subtract_stats(total_stats, tail_msgs, end=start)
            else:
                result["messages"] = json.loads(legacy) if legacy else cls._load(db, result["id"], legacy, tail=tail)
        if "state" in result:
            result["state"] = json.loads(result["state"])
        return result

    # Scalar columns only: skips parsing the (possibly huge) transcript and agent state.
    LIGHT = "id,title,updated,workspace,project_id,parent_id,pinned,read_at,deleted"

    def current(self, light=False, *, tail=None):
        with self.lock:
            self._init()
            cols = self.LIGHT if light else "*"
            table = "sessions INDEXED BY session_lookup" if light else "sessions"
            with self._db() as db:
                return self._decode(db.execute(f"SELECT {cols} FROM {table} WHERE id=? AND deleted=0",
                                               (self._current_id(db),)).fetchone(), db, tail=tail)

    # Small per-user UI preferences (e.g. sidebar layout) kept next to the chats so every
    # client of this host -- local or remote -- sees the same state. Values are JSON.
    PREF_KEYS = ("sidebar.layout", "sidebar.groups")

    def prefs(self):
        with self.lock, self._db() as db:
            db.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            rows = db.execute("SELECT key,value FROM meta WHERE key LIKE 'pref:%'").fetchall()
        out = {}
        for key, value in rows:
            try:
                out[key[5:]] = json.loads(value)
            except ValueError:
                pass
        return out

    def set_pref(self, key, value):
        if key not in self.PREF_KEYS:
            raise ValueError(f"unknown preference: {key}")
        text = json.dumps(value, ensure_ascii=False, allow_nan=False)
        if len(text) > 65536:
            raise ValueError("preference too large")
        with self.lock, self._db() as db:
            db.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            db.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", ("pref:" + key, text))

    def get(self, sid, light=False, *, tail=None):
        with self.lock:
            self._init()
            cols = self.LIGHT if light else "*"
            table = "sessions INDEXED BY session_lookup" if light else "sessions"
            with self._db() as db:
                return self._decode(db.execute(f"SELECT {cols} FROM {table} WHERE id=? AND deleted=0", (sid,)).fetchone(), db, tail=tail)

    @staticmethod
    def _message_count(db, sid):
        # Indices form a dense zero-based prefix. MAX seeks to its end; COUNT scans it.
        last = db.execute("SELECT MAX(idx) FROM session_messages WHERE session_id=?", (sid,)).fetchone()[0]
        return 0 if last is None else last + 1

    @staticmethod
    def _range(db, sid, start, end):
        rows = db.execute(
            "SELECT body FROM session_messages WHERE session_id=? AND idx>=? AND idx<? ORDER BY idx",
            (sid, start, end))
        return json.loads("[" + ",".join(unpack(row[0]) for row in rows) + "]")

    def message_range(self, sid, start, end, *, outlines=False):
        """Return (total_count, messages[start:end]); only touch previews on explicit request."""
        start = max(0, int(start))
        end = max(start, int(end))
        with self.lock:
            self._init()
            with self._db() as db:
                row = db.execute("SELECT messages FROM sessions WHERE id=? AND deleted=0", (sid,)).fetchone()
                if row is None:
                    raise ValueError("session not found")
                if row["messages"]:
                    items = json.loads(row["messages"])
                    page = items[start:end]
                    return len(items), [page_stub(m) for m in page] if outlines else page
                total = self._message_count(db, sid)
                if outlines:
                    return total, self._snapshot(db, sid, 0, start=start, end=end)
                return total, self._range(db, sid, start, end)

    def message_at(self, sid, index):
        """Return one full message by 0-based index, or None if out of range."""
        index = int(index)
        with self.lock:
            self._init()
            with self._db() as db:
                row = db.execute("SELECT messages FROM sessions WHERE id=? AND deleted=0", (sid,)).fetchone()
                if row is None:
                    raise ValueError("session not found")
                legacy = row["messages"]
                if legacy:
                    text = legacy
                    single = False
                else:
                    if index < 0:
                        return None
                    mrow = db.execute(
                        "SELECT body FROM session_messages WHERE session_id=? AND idx=?",
                        (sid, index),
                    ).fetchone()
                    if mrow is None:
                        return None
                    text = unpack(mrow[0])
                    single = True
        if single:
            return json.loads(text)
        all_msgs = json.loads(text)
        return all_msgs[index] if 0 <= index < len(all_msgs) else None

    def state_of(self, sid):
        """Agent state of one chat, without reading or parsing its transcript."""
        with self.lock:
            self._init()
            with self._db() as db:
                row = db.execute("SELECT state FROM sessions WHERE id=? AND deleted=0", (sid,)).fetchone()
        if row is None:
            raise ValueError("session not found")
        return json.loads(row["state"])

    def listing(self):
        with self.lock:
            self._init()
            with self._db() as db:
                rows = db.execute("SELECT id,title,updated,workspace,project_id,parent_id,pinned,read_at FROM sessions WHERE deleted=0 ORDER BY pinned DESC,updated DESC,id").fetchall()
            # Unread = new transcript content since the user last saw it (opened, or watched it being written).
            # Sub-chats (worker runs under a parent) are always treated as read.
            return [dict(row, running=row["id"] in self.active,
                         unread=not row["parent_id"] and row["updated"] > row["read_at"]) for row in rows]

    def transcripts(self):
        """Read-only (id, title, updated, messages) for every live chat, e.g. for usage reports."""
        with self.lock:
            self._init()
            with self._db() as db:
                rows = [(row["id"], row["title"], row["updated"], self._joined(db, row["id"], row["messages"]))
                        for row in db.execute("SELECT id,title,updated,messages FROM sessions WHERE deleted=0").fetchall()]
        result = []
        for sid, title, updated, text in rows:
            try:
                messages = json.loads(text)
            except ValueError:
                messages = []
            result.append({"id": sid, "title": title, "updated": updated, "messages": messages})
        return result

    def transcript(self, sid):
        """Read-only (id, title, updated, messages) of one live chat, or None.

        Reports over many chats should walk listing() and call this per chat: the store lock
        is held only for one row, and the JSON is decoded outside it.
        """
        with self.lock:
            self._init()
            with self._db() as db:
                row = db.execute("SELECT id,title,updated,messages FROM sessions WHERE id=? AND deleted=0", (sid,)).fetchone()
                text = self._joined(db, sid, row["messages"]) if row is not None else ""
        if row is None:
            return None
        try:
            messages = json.loads(text)
        except ValueError:
            messages = []
        return {"id": row["id"], "title": row["title"], "updated": row["updated"], "messages": messages}

    def _write(self, db, current, messages, state, *, encoded=None):
        # ``encoded`` is an optional pre-serialized (message_bodies, state_json[, digests[, heads]])
        # tuple: run checkpoints pass it so a long transcript is not re-encoded on every flush. A
        # legacy (messages_json, state_json) pair is still accepted; its messages are re-encoded per row.
        self._reject_partial(messages)
        title = current["title"]
        if title == "\u65b0\u4f1a\u8bdd":
            first = next((m.get("text", "") for m in messages if m.get("role") == "user"), "")
            title = " ".join(first.split())[:60] or title
        # A write to the chat on screen is seen as it happens; any other chat becomes unread.
        now = time.time()
        # A None title (run checkpoints) keeps the stored one, so callers need not re-read the row.
        if encoded and not isinstance(encoded[0], str):
            bodies, state_json = encoded[0], encoded[1]
            digests = encoded[2] if len(encoded) > 2 else None
            heads = encoded[3] if len(encoded) > 3 else None
        else:
            bodies, digests, heads = self._bodies(messages), None, None
            state_json = encoded[1] if encoded else json.dumps(state, ensure_ascii=False, allow_nan=False)
        # If a background write shares a tick with the last read (or the clock moved
        # back), use the same unread marker as the explicit 'unread' action.
        if self.parallel:
            # In parallel mode meta['current'] is only the default for unbound clients; a
            # request bound to this chat (e.g. starting a user run) reads as it writes, while
            # background worker writes leave the chat unread until a focused viewer reads it.
            viewed = getattr(self._viewer, "sid", None) == current["id"]
            db.execute("UPDATE sessions SET title=COALESCE(?,title),updated=?,state=?,"
                       "read_at=CASE WHEN ? THEN ? WHEN read_at>=? THEN 0 ELSE read_at END WHERE id=?",
                       (title, now, state_json, 1 if viewed else 0, now, now, current["id"]))
        else:
            db.execute("UPDATE sessions SET title=COALESCE(?,title),updated=?,state=?,"
                       "read_at=CASE WHEN id=(SELECT value FROM meta WHERE key='current') THEN ? "
                       "WHEN read_at>=? THEN 0 ELSE read_at END WHERE id=?",
                       (title, now, state_json, now, now, current["id"]))
        self._store_messages(db, current["id"], bodies, digests, heads=heads, messages=messages)

    def save(self, messages):
        """Legacy single-agent API. Background workers must use save_for()."""
        with self.lock:
            self._idle()
            self._reject_partial(messages)
            current = self.current(light=True)
            if current["id"] in self.active:
                raise RuntimeError("session is running")
            state = {**(self.state_of(current["id"]) or {}), **capture(self.agent)}
            with self._db() as db:
                self._write(db, current, messages, state)

    def remember(self, **values):
        """Persist per-conversation settings (model/effort) without touching the transcript."""
        with self.lock:
            current = self.current(light=True)
            if current["id"] in self.active:
                raise RuntimeError("session is running")
            state = dict(self.state_of(current["id"]) or {})
            state.update(values)
            with self._db() as db:
                db.execute("UPDATE sessions SET state=? WHERE id=?",
                           (json.dumps(state, ensure_ascii=False, allow_nan=False), current["id"]))

    def remember_for(self, sid, **values):
        """remember() for an explicitly identified session (e.g. a channel chat)."""
        with self.lock:
            session = self.get(sid, light=True)
            if session["id"] in self.active:
                raise RuntimeError("session is running")
            state = dict(self.state_of(sid) or {})
            state.update(values)
            with self._db() as db:
                db.execute("UPDATE sessions SET state=? WHERE id=?",
                           (json.dumps(state, ensure_ascii=False, allow_nan=False), session["id"]))

    def save_for(self, sid, messages, state, *, run_id=None):
        """Save an explicitly identified session; never follow UI selection.

        An active session requires its owning run ID, checked against the durable
        record in the same transaction as the write.
        """
        with self.lock:
            # _write needs only the id and stored title: skip decoding the transcript and state.
            current = self.get(sid, light=True)
            with self._db() as db:
                if sid in self.active:
                    owner = db.execute("SELECT id FROM runs WHERE session_id=? AND status IN ('running','cancelling')", (sid,)).fetchone()
                    if owner is None or owner[0] != run_id:
                        raise RuntimeError("session is owned by another run")
                self._write(db, current, messages, state)

    def insert(self, sid, *, title, messages, state, updated, workspace="", project_id="", pinned=0):
        """Add a finished, unselected chat (e.g. imported history) under a caller-chosen ID.

        Returns False when a live chat already uses the ID; a deleted tombstone is replaced.
        """
        if not isinstance(sid, str) or not sid:
            raise ValueError("session id required")
        with self.lock:
            self._init()
            with self._db() as db:
                row = db.execute("SELECT deleted FROM sessions WHERE id=?", (sid,)).fetchone()
                if row is not None and not row["deleted"]:
                    return False
                db.execute("INSERT OR REPLACE INTO sessions (id,title,updated,messages,state,deleted,workspace,project_id,parent_id,pinned,read_at)"
                           " VALUES (?,?,?,'',?,0,?,?,'',?,?)",
                           (sid, title or "\u65b0\u4f1a\u8bdd", float(updated),
                            json.dumps(state, ensure_ascii=False, allow_nan=False),
                            workspace or "", project_id or "", float(pinned or 0), float(updated)))
                self._store_messages(db, sid, self._bodies(messages), messages=messages)
            return True

    def exists(self, sid):
        with self.lock:
            self._init()
            with self._db() as db:
                return db.execute("SELECT 1 FROM sessions WHERE id=? AND deleted=0", (sid,)).fetchone() is not None

    def create(self, *, parent_id=None, workspace=None, project_id=None, title=None, select=False):
        """Create a fresh child (or root); a child inherits scope, never history."""
        with self.lock:
            if not self.parallel:
                self._idle()
            base = self.get(parent_id, light=True) if parent_id else self.current(light=True)
            if title is not None and (not isinstance(title, str) or not title.strip() or len(title.strip()) > 120):
                raise ValueError("title must contain 1-120 characters")
            # A child stays in its parent's project; it may run in its own working
            # directory (e.g. a conductor task in a git worktree), validated by the caller.
            if parent_id and project_id is not None and project_id != base["project_id"]:
                raise ValueError("a child must inherit its parent's project")
            # A root chat never inherits the current chat's project: callers that
            # want one (the project group's "+", channels) pass project_id explicitly.
            if not parent_id and project_id is None:
                project_id = ""
            if not parent_id and workspace is None and self.root_scope:
                workspace, project_id = self.root_scope(base, project_id)
            with self._db() as db:
                sid = self._new(db, base["workspace"] if workspace is None else workspace,
                                base["project_id"] if project_id is None else project_id,
                                parent_id or "", title.strip() if title else "\u65b0\u4f1a\u8bdd")
                if select:
                    self._select(db, sid)
            selected = self.get(sid)
            if select and not getattr(self._viewer, "sid", None):
                restore(self.agent, selected["state"])
            return selected

    def _cascade(self, sid):
        found = []
        for resolve in list(self.cascades):
            try:
                found.extend(child for child in resolve(sid) or () if isinstance(child, str) and child != sid)
            except Exception:
                # A broken plugin must not make chats undeletable.
                logging.getLogger(__name__).warning("sessions: cascade resolver failed", exc_info=True)
        return found

    def change(self, action, sid=None, title=None, *, workspace=None, project_id=None, parent_id=None, tail=None):
        # Resolved before taking the lock: a resolver may take a plugin lock under which
        # that plugin creates sessions.
        extra = self._cascade(sid) if action == "delete" else []
        with self.lock:
            if not self.parallel:
                self._idle()
            if action == "new":
                return self.create(parent_id=parent_id, workspace=workspace, project_id=project_id, title=title, select=True)
            current = self.current(light=True)
            if action == "read_all":
                with self._db() as db:
                    db.execute("UPDATE sessions SET read_at=MAX(read_at,updated) WHERE deleted=0")
                return current
            if action not in ("select", "rename", "delete", "pin", "unpin", "read", "unread"):
                raise ValueError("unknown session action")
            self.get(sid, light=True)
            fallback = (current["workspace"], current["project_id"])
            if action == "delete" and self.root_scope:
                fallback = self.root_scope(current, None)
            if action == "delete" and sid in self.active:
                raise RuntimeError("cancel the session's run before deleting it")
            if extra:
                with self._db() as db:
                    live = {row[0] for row in db.execute(
                        "SELECT id FROM sessions WHERE deleted=0 AND parent_id=?", (sid,))}
                extra = [child for child in dict.fromkeys(extra) if child in live]
                if any(child in self.active for child in extra):
                    # All or nothing: never leave a half-deleted conductor behind.
                    raise RuntimeError("cancel the runs of this session's child sessions before deleting it")
            with self._db() as db:
                if action == "rename":
                    if not isinstance(title, str) or not title.strip() or len(title.strip()) > 120:
                        raise ValueError("title must contain 1-120 characters")
                    db.execute("UPDATE sessions SET title=? WHERE id=?", (title.strip(), sid))
                elif action in ("pin", "unpin"):
                    # Pinning never changes selection or the transcript's updated time.
                    db.execute("UPDATE sessions SET pinned=? WHERE id=?", (time.time() if action == "pin" else 0, sid))
                elif action == "read":
                    # Never changes selection; ensure read_at catches up to updated even within one clock tick.
                    db.execute("UPDATE sessions SET read_at=MAX(read_at,updated,?) WHERE id=?",
                               (time.time(), sid))
                elif action == "unread":
                    # Never changes selection; "unread" holds until the chat is opened or written while open.
                    db.execute("UPDATE sessions SET read_at=0 WHERE id=?", (sid,))
                elif action == "delete":
                    db.executemany("UPDATE sessions SET deleted=1 WHERE id=?", [(gone,) for gone in (sid, *extra)])
                    # Another client may delete the host-wide selection without showing it;
                    # that must still be repointed, but without moving this client's own view.
                    shown = current["id"] in (sid, *extra)
                    host = db.execute("SELECT value FROM meta WHERE key='current'").fetchone()
                    repair = not host or host[0] in (sid, *extra)
                    if shown or repair:
                        # Fall back to the next existing top-level chat (same project first, in sidebar
                        # order); only create a fresh one when nothing is left.
                        row = db.execute(
                            "SELECT id FROM sessions WHERE deleted=0 AND parent_id='' "
                            "ORDER BY project_id=? DESC,pinned DESC,updated DESC,id LIMIT 1",
                            (current["project_id"],)).fetchone()
                        self._select(db, row[0] if row else self._new(db, *fallback),
                                     view=shown, repair_default=repair)
                else:
                    self._select(db, sid)
            selected = self.current(tail=tail)
            if selected["id"] != current["id"] and not getattr(self._viewer, "sid", None):
                restore(self.agent, selected["state"])
            return selected
