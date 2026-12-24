"""Durable, frontend-neutral runs; every execution owns an isolated process.

The host alone owns SQLite. Worker configuration is passed in memory, never saved
in run records. One host must own a session database at a time.
"""
from __future__ import annotations

import copy
import json
import logging
import multiprocessing
import threading
import time
import uuid

from . import model_keys, presets, uploads
from .message_summary import accumulate_stats, add_stats, finalize_stats
from .run_output import apply_event
from .sessions import settle
from .spare_worker import SpareWorker
from .worker import run_worker

NOTE_DATA_LIMIT = 512 * 1024  # bytes of JSON kept per plugin note ``data``

ACTIVE = ("running", "cancelling")
TERMINAL = ("done", "error", "aborted", "interrupted")
# High-frequency fragments; the final assistant.text/turn events are durable.
STREAM_EVENTS = ("assistant.delta", "agent.chunk")
STREAM_FLUSH_SECONDS = 1.0
# Event rows of runs that ended longer ago than this are deleted. The session
# transcript keeps the conversation; the event log only serves SSE catch-up of a
# live run and debug exports, and old prompts/tool results make it grow without
# bound. The run rows themselves are kept.
EVENT_RETENTION_SECONDS = 7 * 24 * 3600
EVENT_PRUNE_DELAY_SECONDS = 60.0
EVENT_PRUNE_INTERVAL_SECONDS = 6 * 3600
EVENT_PRUNE_BATCH = 2000
# A checkpoint rewrites the session's whole stored transcript, so long transcripts
# are checkpointed less often: one extra second per STREAM_FLUSH_BYTES stored, up to
# STREAM_FLUSH_MAX_SECONDS. Completion always saves in full regardless.
STREAM_FLUSH_BYTES = 1 << 20
STREAM_FLUSH_MAX_SECONDS = 30.0
# Worker-plugin events: broadcast and logged, never folded into the transcript.
PLUGIN_EVENT_PREFIX = "plugin."

log = logging.getLogger(__name__)


class SessionBusy(RuntimeError):
    """The session already has an active run."""


class RpcCall:
    """One in-flight worker -> host request, handed to a registered RPC handler."""

    def __init__(self, service, run_id, session_id, body):
        self.service, self.run_id, self.session_id, self.body = service, run_id, session_id, body
        # Set when the calling run finishes or is cancelled; long handlers should poll it.
        self.cancelled = threading.Event()


class Runs:
    def __init__(self, sessions, workspaces, recipe, *, emit=None,
                 cancel_grace=5.0, process_context=None, worker=run_worker,
                 plugin_handler=None, event_retention=EVENT_RETENTION_SECONDS, spare=False):
        self.sessions, self.workspaces, self.recipe = sessions, workspaces, recipe
        # Seconds after a run ends before its events are pruned; None/0 keeps them.
        self.event_retention = event_retention
        self._prune_wake = threading.Event()
        # Host-side handler for plugin requests raised by a worker's agent tool.
        self.plugin_handler = plugin_handler
        self.rpc = {}
        self.worker_plugins = {}
        self.lock = sessions.lock
        # Serializes SQLite writes from parallel run monitors without holding
        # ``self.lock``, avoiding WAL SQLITE_BUSY backoff sleeps while keeping
        # concurrent WAL readers (API snapshots, session switches) lock-free.
        self._db_write_lock = threading.Lock()
        self.emit = emit or (lambda name, data: None)
        self.cancel_grace = max(0.1, float(cancel_grace))
        self.process_context = process_context or multiprocessing.get_context("spawn")
        self.worker = worker
        self.live = {}
        self.closed = False
        if plugin_handler is not None:
            self.register_rpc("plugin_control", lambda body, call: plugin_handler(body))
        self._init()
        if self.event_retention:
            threading.Thread(target=self._prune_loop, name="run-event-prune", daemon=True).start()
        # One process with its imports done, so that the next run need not wait for them. The first
        # is prepared by whoever knows that the host is up, each later one after a run has started.
        self.spare = SpareWorker(self.process_context, worker) if spare else None

    # -- extension points for plugins ------------------------------------------------

    def register_rpc(self, service, handler):
        """Serve ``host.call(service, body)`` from worker plugins.

        ``handler(body, call)`` runs on its own thread, so it may block (start and
        wait for other runs, ask the UI, ...). ``call`` is an :class:`RpcCall`. Its
        return value must be picklable; exceptions are reported to the caller.
        Returns a disposer.
        """
        if not isinstance(service, str) or not service.strip():
            raise ValueError("rpc service name is required")
        if not callable(handler):
            raise TypeError("rpc handler must be callable")
        with self.lock:
            if service in self.rpc:
                raise ValueError(f"rpc service {service!r} is already registered")
            self.rpc[service] = handler

        def dispose():
            with self.lock:
                if self.rpc.get(service) is handler:
                    del self.rpc[service]
        return dispose

    def register_worker_plugin(self, name):
        """Mount an execution plugin in every subsequently started worker.

        Equivalent to listing it in ``run-store.worker_plugins``, but owned by the
        calling plugin. The plugin must be installed but need not be active in the
        host (worker-only plugins). Host/UI/storage plugins are still refused.
        Returns a disposer.
        """
        if not isinstance(name, str) or not name.strip():
            raise ValueError("plugin name is required")
        with self.lock:
            self.worker_plugins[name] = self.worker_plugins.get(name, 0) + 1

        def dispose():
            with self.lock:
                count = self.worker_plugins.get(name, 0) - 1
                if count > 0:
                    self.worker_plugins[name] = count
                else:
                    self.worker_plugins.pop(name, None)
        return dispose

    def extra_worker_plugins(self):
        with self.lock:
            return set(self.worker_plugins)

    def push(self, run_id, topic, data=None):
        """Deliver ``(topic, data)`` to the run's worker (``host.on_push`` listeners).

        Returns False when the run is no longer live in this host.
        """
        if not isinstance(topic, str) or not topic:
            raise ValueError("push topic is required")
        with self.lock:
            live = self.live.get(run_id)
        if live is None:
            return False
        return self._send(live, {"kind": "push", "topic": topic, "data": data})

    def wait(self, run_id, timeout=None):
        """Block until the run is terminal (or ``timeout`` elapses); return its record."""
        with self.lock:
            live = self.live.get(run_id)
        if live is not None:
            live["finished"].wait(timeout)
        return self.get(run_id)

    def _send(self, live, packet):
        try:
            with live["send_lock"]:
                live["connection"].send(packet)
            return True
        except (BrokenPipeError, EOFError, OSError, ValueError):
            return False

    def _init(self):
        with self.lock:
            self.sessions.current(light=True)    # only sets up the tables; the messages are not needed
            with self.sessions._db() as db:
                db.execute("""CREATE TABLE IF NOT EXISTS runs (
                    id TEXT PRIMARY KEY, session_id TEXT NOT NULL,
                    source TEXT NOT NULL, status TEXT NOT NULL,
                    workspace TEXT NOT NULL, project_id TEXT NOT NULL,
                    created REAL NOT NULL, ended REAL, error TEXT,
                    seq INTEGER NOT NULL DEFAULT 0)""")
                db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS run_session_active
                    ON runs(session_id) WHERE status IN ('running','cancelling')""")
                # The run list is part of every state snapshot. Without these, each one scans and
                # sorts every run ever made while holding the lock that run events also need.
                db.execute("CREATE INDEX IF NOT EXISTS run_created ON runs(created)")
                db.execute("CREATE INDEX IF NOT EXISTS run_session_created ON runs(session_id,created)")
                db.execute("""CREATE TABLE IF NOT EXISTS run_events (
                    run_id TEXT NOT NULL, seq INTEGER NOT NULL,
                    kind TEXT NOT NULL, data TEXT NOT NULL, created REAL NOT NULL,
                    PRIMARY KEY(run_id,seq))""")
                for row in db.execute("SELECT * FROM runs WHERE status IN ('running','cancelling')").fetchall():
                    # A committed stop request survives a host crash, as it does in _finish().
                    cancelled = row["status"] == "cancelling"
                    status = "aborted" if cancelled else "interrupted"
                    error = None if cancelled else "Service interrupted before completion"
                    self._append(db, row["id"], "run.finished", {"status": status, "error": error})
                    db.execute("UPDATE runs SET status=?,ended=?,error=? WHERE id=?",
                               (status, time.time(), error, row["id"]))
                    session = db.execute("SELECT * FROM sessions WHERE id=? AND deleted=0", (row["session_id"],)).fetchone()
                    if session is not None:
                        current = self.sessions._decode(session, db)
                        settle(current["messages"], status, error)
                        self.sessions._write(db, current, current["messages"], current["state"])

    def _prune_loop(self):
        delay = EVENT_PRUNE_DELAY_SECONDS
        while not self._prune_wake.wait(delay) and not self.closed:
            try:
                self.prune_events()
            except Exception:
                log.exception("run event pruning failed")
            delay = EVENT_PRUNE_INTERVAL_SECONDS

    def prune_events(self, *, now=None):
        """Delete events of runs that ended more than ``event_retention`` ago.

        Works in small batches and releases the storage lock between them, so a
        large first cleanup does not stall live runs or requests. Returns the
        number of deleted rows. Freed pages are reused; the file does not shrink
        without a VACUUM.
        """
        if not self.event_retention:
            return 0
        cutoff = (time.time() if now is None else now) - self.event_retention
        with self.lock, self.sessions._db() as db:
            ids = [row[0] for row in db.execute(
                "SELECT id FROM runs WHERE ended IS NOT NULL AND ended < ? "
                "AND status NOT IN ('running','cancelling') "
                "AND EXISTS(SELECT 1 FROM run_events WHERE run_id=runs.id)", (cutoff,))]
        deleted = 0
        for rid in ids:
            while not self.closed:
                with self.lock, self.sessions._db() as db:
                    count = db.execute(
                        "DELETE FROM run_events WHERE rowid IN "
                        "(SELECT rowid FROM run_events WHERE run_id=? LIMIT ?)",
                        (rid, EVENT_PRUNE_BATCH)).rowcount
                deleted += count
                if count < EVENT_PRUNE_BATCH:
                    break
                time.sleep(0.01)
        if deleted:
            log.info("pruned %d run events of %d runs ended before the retention window", deleted, len(ids))
        return deleted

    def _append_seq(self, rid, seq, kind, data):
        payload = json.dumps(data, ensure_ascii=False, allow_nan=False)
        with self._db_write_lock:
            with self.sessions._db() as db:
                db.execute("INSERT INTO run_events VALUES(?,?,?,?,?)",
                           (rid, seq, kind, payload, time.time()))
                db.execute("UPDATE runs SET seq=MAX(seq, ?) WHERE id=?", (seq, rid))

    def _append(self, db, rid, kind, data):
        seq = self._next_seq(db, rid)
        db.execute("INSERT INTO run_events VALUES(?,?,?,?,?)",
                   (rid, seq, kind, json.dumps(data, ensure_ascii=False, allow_nan=False), time.time()))
        return seq

    def _next_seq(self, db, rid):
        # Transient stream events advance the live sequence without event rows,
        # so durable events must continue after the highest sequence broadcast.
        seq = db.execute("SELECT seq FROM runs WHERE id=?", (rid,)).fetchone()[0]
        live = self.live.get(rid)
        if live is not None:
            seq = max(seq, live["seq"])
        seq += 1
        if live is not None:
            live["seq"] = seq
        db.execute("UPDATE runs SET seq=? WHERE id=?", (seq, rid))
        return seq

    def _notify(self, kind, record, **data):
        # Subscribers run outside the storage lock. A subscriber must not roll back
        # a committed run or prevent the monitor from draining the worker pipe.
        envelope = {"run_id": record["id"], "session_id": record["session_id"],
                    "seq": record["seq"], **data}
        try:
            self.emit(kind, envelope)
        except Exception:
            log.exception("run %s: %s subscriber failed", record["id"], kind)

    def get(self, run_id):
        if not isinstance(run_id, str) or not run_id:
            raise ValueError("run_id is required")
        with self.lock, self.sessions._db() as db:
            row = db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
            if row is None:
                raise ValueError("run not found")
            return self._row(row)

    def listing(self, session_id=None, *, limit=100):
        limit = max(1, min(int(limit), 500))
        if session_id is not None and not isinstance(session_id, str):
            raise ValueError("invalid session_id")
        with self.lock, self.sessions._db() as db:
            if session_id is None:
                rows = db.execute("SELECT * FROM runs ORDER BY created DESC LIMIT ?", (limit,))
            else:
                rows = db.execute("SELECT * FROM runs WHERE session_id=? ORDER BY created DESC LIMIT ?", (session_id, limit))
            return [self._row(row) for row in rows]

    def _row(self, row):
        # Stream fragments advance only the in-memory sequence; report it so a
        # state refresh does not move a client's cursor behind broadcast events.
        record = dict(row)
        live = self.live.get(record["id"])
        if live is not None:
            record["seq"] = max(record["seq"], live["seq"])
        return record

    def events(self, run_id, *, after=0, limit=200):
        self.get(run_id)
        after, limit = max(0, int(after)), max(1, min(int(limit), 500))
        with self.lock, self.sessions._db() as db:
            return [{**dict(row), "data": json.loads(row["data"])} for row in db.execute(
                "SELECT * FROM run_events WHERE run_id=? AND seq>? ORDER BY seq LIMIT ?", (run_id, after, limit))]

    def active_for(self, session_id):
        with self.lock, self.sessions._db() as db:
            row = db.execute("SELECT * FROM runs WHERE session_id=? AND status IN ('running','cancelling')", (session_id,)).fetchone()
            return dict(row) if row else None

    def live_snapshot(self, session_id, *, window=None):
        """In-memory transcript and stream position of the session's active run.

        A slice limits copying to a requested page. Capture the absolute range,
        total and stream position under the same lock as the messages.
        """
        with self.lock:
            for rid, live in self.live.items():
                if live["session_id"] == session_id:
                    items = live["messages"]
                    result = {"run_id": rid, "seq": live["seq"]}
                    if window is not None:
                        start = window.indices(len(items))[0]
                        result.update(messages_start=start, messages_total=len(items))
                        if start > 0:
                            cached = live.get("_prefix_stats")
                            if cached and cached[0] == start:
                                prefix = cached[1]
                            elif cached and cached[0] < start:
                                prefix = dict(cached[1])
                                for msg in items[cached[0]:start]:
                                    add_stats(prefix, msg)
                                live["_prefix_stats"] = (start, prefix)
                            else:
                                prefix = accumulate_stats(items[:start], keep_internal=True)
                                live["_prefix_stats"] = (start, prefix)
                            result["history_stats"] = finalize_stats(prefix, end=start)
                        items = items[window]
                    return dict(result, messages=copy.deepcopy(items))
        return None

    @property
    def busy(self):
        with self.lock:
            return bool(self.live)

    def _seed_selection(self, state):
        state = dict(state or {})
        agent = getattr(self.sessions, "agent", None)
        current = model_keys.selection(agent)
        if not state.get("model") and not state.get("model_key") and current["model"]:
            state.update(current)
        if "effort" not in state and agent is not None:
            state["effort"] = getattr(agent, "gah_reasoning_effort", None)
        return state

    def _new_process(self, rid, recipe, payload):
        """A process for this run, not started yet, with the host's and its own connection end."""
        parent, child = self.process_context.Pipe(duplex=True)
        process = self.process_context.Process(target=self.worker, args=(child, recipe, payload),
                                               name="gah-run-" + rid[:8], daemon=True)
        return process, parent, child

    def start(self, task, *, session_id=None, source="user", timeout=None, attachments=None,
              request_id=None, metadata=None):
        files = uploads.resolve(attachments)
        if not isinstance(task, str) or not (task.strip() or files):
            raise ValueError("empty task")
        if not isinstance(source, str) or not source.strip() or len(source) > 100:
            raise ValueError("invalid source")
        if timeout is not None and (isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0 < timeout <= 86400):
            raise ValueError("timeout must be between 0 and 86400 seconds")
        if request_id is not None and (not isinstance(request_id, str) or not request_id or len(request_id) > 200):
            raise ValueError("invalid request_id")
        if metadata is not None and not isinstance(metadata, dict):
            raise ValueError("metadata must be an object")
        parent = child = process = None
        with self.lock:
            if self.closed:
                raise RuntimeError("run service is stopping")
            session = self.sessions.get(session_id) if session_id is not None else self.sessions.current()
            sid = session["id"]
            # Scope the durable id to both the session and its producer. Retrying
            # after a lost submit response must return the original run, even busy.
            rid = (uuid.uuid5(uuid.NAMESPACE_URL, json.dumps([sid, source, request_id])).hex
                   if request_id is not None else uuid.uuid4().hex)
            if request_id is not None:
                with self.sessions._db() as db:
                    existing = db.execute("SELECT * FROM runs WHERE id=?", (rid,)).fetchone()
                if existing is not None:
                    return self._row(existing)
            if self.active_for(sid):
                raise SessionBusy("this session already has an active run")
            scope = self.workspaces.context(sid)
            # The session's mode decides which plugins (tools, prompts) the run gets;
            # no stored preset means the built-in standard mode.
            preset_id = (session["state"] or {}).get("preset")
            preset = presets.get(preset_id)
            if preset is None and preset_id:
                raise ValueError(f"agent preset {preset_id!r} is not available")
            recipe = self.recipe(preset["plugins"] if preset else ())
            if preset:
                recipe = presets.apply(recipe, preset)
            created_at = time.time()
            # A session that never stored a model/effort runs with the selection the
            # UI shows (the host agent's), not the worker's config default.
            session["state"] = self._seed_selection(session["state"])
            messages = copy.deepcopy(session["messages"])
            user = {"role": "user", "text": task.strip(), "run_id": rid, "created_at": created_at}
            if metadata:
                user["metadata"] = copy.deepcopy(metadata)
            if source and source != "user":
                user["source"] = source  # e.g. "conductor": plugin-written wake-up, rendered as a notice
            if files:
                user["attachments"] = [{k: a[k] for k in ("name", "mime", "size", "image", "url")} for a in files]
            messages.extend([user,
                             {"role": "assistant", "text": "", "status": "running", "turns": [],
                              "run_id": rid, "created_at": created_at}])
            payload = {"session_id": sid, "run_id": rid, "state": copy.deepcopy(session["state"]),
                       "scope": scope, "task": uploads.task_text(task.strip(), files), "source": source,
                       "images": uploads.image_paths(files), "timeout": timeout}
            # Prepare the process before reserving storage; starting it comes only
            # after the durable reservation and initial messages have committed.
            taken = self.spare.take() if self.spare else None
            if taken:
                process, parent = taken
                child = None  # the spare already has its end
                process.name = "gah-run-" + rid[:8]
            else:
                process, parent, child = self._new_process(rid, recipe, payload)
            try:
                with self.sessions._db() as db:
                    db.execute("INSERT INTO runs(id,session_id,source,status,workspace,project_id,created) VALUES(?,?,?,'running',?,?,?)",
                               (rid, sid, source, scope["workspace"], scope.get("project_id") or "", created_at))
                    self.sessions._write(db, session, messages, session["state"])
                    started_seq = self._append(db, rid, "run.started", {"status": "running"})
            except Exception:
                parent.close()  # this also ends a spare
                if child is not None:
                    child.close()
                raise
            live = {"process": process, "connection": parent, "messages": messages,
                    "state": copy.deepcopy(session["state"]), "cancel_at": None,
                    "thread": None, "started": time.monotonic(), "timeout": timeout,
                    "session_id": sid, "seq": started_seq, "dirty": False, "flushed": time.monotonic(),
                    "send_lock": threading.Lock(), "calls": {}, "finished": threading.Event()}
            self.live[rid] = live
            self.sessions.active.add(sid)
            start_error = None
            try:
                if child is None:
                    try:
                        parent.send((process.name, recipe, payload))
                    except Exception:
                        log.warning("run %s: the spare process was gone, starting a new one", rid)
                        parent.close()
                        process, parent, child = self._new_process(rid, recipe, payload)
                        live.update(process=process, connection=parent)
                if child is not None:
                    process.start()
                    child.close()
                log.info("run %s start session=%s worker_pid=%s spare=%s", rid, sid, process.pid, child is None)
            except Exception:
                log.exception("run %s: worker could not start", rid)
                if child is not None:
                    child.close()
                parent.close()
                start_error = "Worker could not start"
            thread = threading.Thread(target=self._monitor, args=(rid, live), name="run-monitor-" + rid[:8], daemon=True)
            live["thread"] = thread if start_error is None else None
            started = self.get(rid)
        # Even startup failures notify only after releasing the session lock.
        self._notify("run.started", started, run=started, messages=messages)
        if start_error is not None:
            self._finish(rid, "error", start_error)
        else:
            try:
                thread.start()
            except Exception:
                if process.is_alive():
                    process.terminate()
                process.join(timeout=2)
                parent.close()
                self._finish(rid, "error", "Worker monitor could not start")
        if self.spare:
            self.spare.prepare()
        return self.get(rid)

    def _event(self, rid, packet):
        name, data = packet.get("name"), packet.get("data")
        if not isinstance(name, str):
            return
        if name.startswith(PLUGIN_EVENT_PREFIX):
            # Durable and broadcast. Only explicit ``notes`` reach the transcript.
            with self.lock:
                live = self.live.get(rid)
                if live is None:
                    return
                noted = self._fold_notes(live["messages"], data)
                live["seq"] = seq = live["seq"] + 1
                if noted:
                    # Saved by the regular checkpoint, never under ``self.lock``.
                    live["dirty"] = True
                flush = noted and self._flush_due(live)
                record = {"id": rid, "session_id": live["session_id"], "seq": seq}
                message = live["messages"][-1]
            # Commit outside ``self.lock`` so parallel runs never stall API reads or each other.
            self._append_seq(rid, seq, "run.event", {"name": name, "data": data})
            self._notify("run.event", record, name=name, data=data, message=message)
            if flush:
                self._flush(rid, live)
            return
        with self.lock:
            live = self.live.get(rid)
            if live is None:
                return
            # Output is accumulated in place; only this run's monitor thread mutates it.
            messages = live["messages"]
            now = time.monotonic()
            apply_event(messages, name, data)
            live["seq"] = seq = live["seq"] + 1
            live["dirty"] = True
            flush = self._flush_due(live, now)
            record = {"id": rid, "session_id": live["session_id"], "seq": seq}
        if name in STREAM_EVENTS:
            # Stream fragments are broadcast with a live sequence number but are
            # not stored as event rows.
            patch = None
        else:
            # Persist the durable event row outside ``self.lock`` (shared by every
            # session, run and API request) so SQLite commits across parallel runs
            # cannot serialize /api/state, session switches, or other monitors.
            self._append_seq(rid, seq, "run.event", {"name": name, "data": data})
            patch = self._patch(messages, name, data)
        # Never ship the whole (often hundreds of KB) message per event: stream
        # fragments carry only their delta and durable events carry the one turn
        # they touched. Clients fold them in order and resync on a seq gap.
        if patch is None:
            self._notify("run.event", record, name=name, data=data)
        else:
            self._notify("run.event", record, name=name, data=data, patch=patch)
        if flush:
            self._flush(rid, live)

    def _flush(self, rid, live):
        """Checkpoint the live transcript; called only from the run's monitor thread.

        The checkpoint serializes the whole transcript and commits it. It runs
        after the event is broadcast and outside ``self.lock`` (shared by every
        session, run and API request) so a slow commit cannot stall them. Only
        this run's monitor thread mutates ``live``, and it also performs the
        final save afterwards.
        """
        try:
            with self._db_write_lock:
                with self.sessions._db() as db:
                    self._checkpoint(db, live)
        except Exception:
            # Skipping one checkpoint loses nothing: the transcript stays in memory
            # and the next checkpoint or completion saves it in full. Ending the
            # run here would throw away work that is still going.
            live["flushed"] = time.monotonic()  # wait a full interval before retrying
            log.warning("run %s: transcript checkpoint failed; will retry", rid, exc_info=True)

    @staticmethod
    def _patch(messages, name, data):
        if not messages:
            return {}
        message = messages[-1]
        head = {k: copy.deepcopy(v) for k, v in message.items() if k not in ("turns", "notes")}
        patch = {"head": head}
        if name not in ("assistant.metadata", "usage.total", "agent.chunk"):
            number = data.get("turn", 0) if isinstance(data, dict) else 0
            turns = message.get("turns") or []
            turn = next((t for t in reversed(turns) if t["turn"] == number), None)
            if turn is not None:
                patch["turn"] = copy.deepcopy(turn)
        return patch

    @staticmethod
    def _fold_notes(messages, data):
        """Attach plugin ``notes`` ([{kind, text, data?}]) to the running assistant message.

        A note is placed after ``turn``: the plugin's explicit integer ``turn`` when
        given (plugin events and agent events can arrive in either order), otherwise
        the last started turn. The UI uses it to keep notes in sequence with steps.
        An optional JSON object ``data`` (at most ``NOTE_DATA_LIMIT`` bytes encoded) is
        kept for richer rendering; ``text`` stays the plain fallback.
        """
        notes = data.get("notes") if isinstance(data, dict) else None
        if not isinstance(notes, list) or not messages or messages[-1].get("status") != "running":
            return False
        message = messages[-1]
        turns = [t for t in message.get("turns") or [] if isinstance(t, dict)]
        latest = max((t.get("turn") or 0 for t in turns), default=0) or len(turns)
        added = False
        for note in notes:
            if not isinstance(note, dict):
                continue
            text = note.get("text") if isinstance(note.get("text"), str) else ""
            extra = note.get("data")
            parsed_extra = None
            if isinstance(extra, dict):
                try:
                    raw = json.dumps(extra, ensure_ascii=False)
                except (TypeError, ValueError):
                    raw = None
                if raw is not None and len(raw.encode("utf-8")) <= NOTE_DATA_LIMIT:
                    parsed_extra = json.loads(raw)
            has_attachments = bool(
                isinstance(parsed_extra, dict)
                and isinstance(parsed_extra.get("attachments"), list)
                and parsed_extra["attachments"]
            )
            if not text.strip() and not has_attachments:
                continue
            kind = note.get("kind") if isinstance(note.get("kind"), str) else "note"
            turn = note.get("turn")
            turn = turn if isinstance(turn, int) and not isinstance(turn, bool) else latest
            item = {"kind": kind, "text": text, "turn": turn, "created_at": time.time()}
            if parsed_extra is not None:
                item["data"] = parsed_extra
            message.setdefault("notes", []).append(item)
            added = True
        return added

    def _snapshot(self, rid, live, state):
        """Fold a worker's per-turn model-context snapshot in and save it now.

        Without it the context only reached the host at run end, so a host crash
        mid-run left the visible transcript intact but the session's model
        context without any of this run's turns. Only the monitor thread mutates
        ``live``; ``_finish`` still merges the final state over this one.
        """
        if not isinstance(state, dict):
            return
        live["state"] = {**live["state"], **state}
        live["dirty"] = True
        # Saved at the next due checkpoint (the monitor loop flushes when idle),
        # not unconditionally: several busy runs with long transcripts otherwise
        # rewrite megabytes per turn each and saturate the host.
        if self._flush_due(live):
            self._flush(rid, live)

    @staticmethod
    def _flush_due(live, now=None):
        now = time.monotonic() if now is None else now
        return now - live["flushed"] >= live.get("flush_interval", STREAM_FLUSH_SECONDS)

    @staticmethod
    def _encode(live, digest=None, head_fn=None):
        """Serialize ``live`` for a checkpoint without re-encoding the unchanged part.

        Returns ``(message_bodies, state_json, digests, heads, size)``. While a run is live
        only its last (running) message changes; earlier messages are never mutated.
        Their per-message JSON (and, given ``digest`` / ``head_fn``, their content digests
        and compact heads) is cached and extended as the transcript grows, so a checkpoint
        encodes just the tail and the store rewrites only rows whose digest changed.
        ``state`` is replaced, not mutated, by snapshots, so its encoding is cached per object.
        """
        dumps = lambda value: json.dumps(value, ensure_ascii=False, allow_nan=False)
        messages = live["messages"]
        head = max(len(messages) - 1, 0)
        cached = live.get("encoded_head")
        if (cached is None or cached[0] > head
                or (digest is None) != (cached[2] is None)
                or (head_fn is None) != (cached[3] is None)):
            cached = (0, [], None if digest is None else [], None if head_fn is None else [], 0)
        if cached[0] < head:
            slice_ = messages[cached[0]:head]
            fresh = [dumps(m) for m in slice_]
            cached = (head, cached[1] + fresh,
                      None if digest is None else cached[2] + [digest(b) for b in fresh],
                      None if head_fn is None else cached[3] + [head_fn(m) for m in slice_],
                      cached[4] + sum(len(b) for b in fresh))
        live["encoded_head"] = cached
        bodies, digests, heads, size = cached[1], cached[2], cached[3], cached[4]
        if messages:
            tail = dumps(messages[-1])
            bodies = bodies + [tail]
            if digests is not None:
                digests = digests + [digest(tail)]
            if heads is not None:
                heads = heads + [head_fn(messages[-1])]
            size += len(tail)
        state = live["state"]
        cached = live.get("encoded_state")
        if cached is None or cached[0] is not state:
            cached = live["encoded_state"] = (state, dumps(state))
        return bodies, cached[1], digests, heads, size + len(cached[1])

    def _checkpoint(self, db, live):
        # A None title keeps the stored one, so a checkpoint no longer re-reads and
        # decodes the whole session just to write it back.
        bodies, state_json, digests, heads, size = self._encode(
            live, getattr(self.sessions, "_digest", None), getattr(self.sessions, "_head_json", None)
        )
        self.sessions._write(db, {"id": live["session_id"], "title": None}, live["messages"], live["state"],
                             encoded=(bodies, state_json, digests, heads))
        live["flush_interval"] = min(STREAM_FLUSH_MAX_SECONDS, STREAM_FLUSH_SECONDS + size / STREAM_FLUSH_BYTES)
        live["dirty"], live["flushed"] = False, time.monotonic()

    def _finish(self, rid, status, error=None, *, state=None, text=None):
        with self.lock:
            live = self.live.get(rid)
            if live is None:
                return
            record = self.get(rid)
            if record["status"] not in ACTIVE:
                return
            if record["status"] == "cancelling":
                # Whatever the worker raised while being stopped is not a failure of the run.
                status, error = "aborted", None
            log.info("run %s finish status=%s error=%s", rid, status, error)
            messages = copy.deepcopy(live["messages"])
            if text is not None and messages and not messages[-1].get("turns"):
                messages[-1]["text"] = text
            settle(messages, status, error)
            session = self.sessions.get(record["session_id"], light=True)
            state = {**live["state"], **state} if isinstance(state, dict) else live["state"]
            with self.sessions._db() as db:
                self.sessions._write(db, session, messages, state)
                self._append(db, rid, "run.finished", {"status": status, "error": error})
                db.execute("UPDATE runs SET status=?,ended=?,error=? WHERE id=?", (status, time.time(), error, rid))
            self.sessions.active.discard(record["session_id"])
            del self.live[rid]
            for call in list(live["calls"].values()):
                call.cancelled.set()
            live["finished"].set()
            record = self.get(rid)
        self._notify("run.finished", record, run=record, message=messages[-1])

    def _rpc_request(self, rid, live, packet):
        # Legacy ``plugin`` packets are plugin_control requests.
        legacy = packet.get("kind") == "plugin"
        service = "plugin_control" if legacy else packet.get("service")
        call_id = packet.get("id")
        call = RpcCall(service, rid, live["session_id"], packet.get("body"))
        with self.lock:
            handler = self.rpc.get(service) if isinstance(service, str) else None
            live["calls"][call_id] = call
        if live["cancel_at"] is not None:
            call.cancelled.set()

        def serve():
            reply = {"kind": "plugin_result" if legacy else "rpc_result", "id": call_id}
            try:
                if handler is None:
                    raise LookupError(f"rpc service {service!r} is not available in this host")
                reply["result"] = handler(call.body, call)
            except Exception as exc:  # reported back to the caller, never fatal to the run
                reply["error"] = f"{type(exc).__name__}: {exc}"
            finally:
                with self.lock:
                    live["calls"].pop(call_id, None)
            if not self._send(live, reply) and "result" in reply:
                # Unpicklable results must still answer the caller.
                self._send(live, {"kind": reply["kind"], "id": call_id,
                                  "error": "TypeError: rpc result could not be sent"})

        # Handlers may block; the monitor must keep draining events and cancels.
        threading.Thread(target=serve, name=f"run-rpc-{rid[:8]}", daemon=True).start()

    def _monitor(self, rid, live):
        connection, process = live["connection"], live["process"]
        pending = None
        try:
            while True:
                packet = pending
                pending = None
                if packet is None and connection.poll(0.1):
                    packet = connection.recv()
                if packet is not None:
                    if packet.get("kind") == "event":
                        if (packet.get("name") == "assistant.delta"
                                and isinstance(packet.get("data"), dict)):
                            data = packet["data"]
                            turn, part = data.get("turn"), data.get("part")
                            chunks = [data.get("text") or ""]
                            drained = 0
                            while drained < 64 and connection.poll(0):
                                nxt = connection.recv()
                                if (nxt.get("kind") == "event"
                                        and nxt.get("name") == "assistant.delta"
                                        and isinstance(nxt.get("data"), dict)
                                        and nxt["data"].get("turn") == turn
                                        and nxt["data"].get("part") == part):
                                    chunks.append(nxt["data"].get("text") or "")
                                    drained += 1
                                else:
                                    pending = nxt
                                    break
                            if drained:
                                packet = {**packet, "data": {**data, "text": "".join(chunks)}}
                        self._event(rid, packet)
                    elif packet.get("kind") in ("rpc", "plugin"):
                        self._rpc_request(rid, live, packet)
                    elif packet.get("kind") == "state":
                        self._snapshot(rid, live, packet.get("state"))
                    elif packet.get("kind") == "done":
                        self._finish(rid, "done", state=packet.get("state"), text=packet.get("text"))
                        break
                    elif packet.get("kind") == "error":
                        self._finish(rid, "error", packet.get("error") or "Worker failed", state=packet.get("state"))
                        break
                elif live.get("dirty") and self._flush_due(live):
                    # The worker went quiet (a long tool call, say) with events
                    # newer than the last checkpoint: save them now, not at the next event.
                    self._flush(rid, live)
                with self.lock:
                    cancel_at = live["cancel_at"]
                    closing = self.closed
                grace = min(self.cancel_grace, 0.3) if closing else self.cancel_grace
                if cancel_at is not None and time.monotonic() - cancel_at >= grace:
                    self._finish(rid, "aborted")
                    break
                if live["timeout"] and time.monotonic() - live["started"] > live["timeout"] + self.cancel_grace:
                    self.cancel(rid)
                if not process.is_alive() and not connection.poll():
                    self._finish(rid, "error", "Worker exited before completion")
                    break
        except (EOFError, OSError):
            log.warning("run %s: worker connection closed before completion", rid, exc_info=True)
            try:
                self._finish(rid, "error", "Worker connection closed before completion")
            except Exception:
                log.exception("run %s: could not record closed worker connection", rid)
        except Exception:
            log.exception("run %s: monitor failed", rid)
            try:
                self._finish(rid, "error", "Run output could not be saved")
            except Exception:
                log.exception("run %s: could not record monitor failure", rid)
        finally:
            # The monitor is the only owner of a live run; never exit leaving it active.
            try:
                self._abandon(rid, "Run monitor stopped before completion")
            except Exception:
                log.exception("run %s: could not release abandoned run", rid)
            connection.close()
            if process.is_alive():
                process.join(timeout=0.2)
            if process.is_alive():
                # Only this service's own spawned worker, never a host/GA process.
                process.terminate()
            process.join(timeout=2)

    def _abandon(self, rid, error):
        """Release a run whose monitor exits without a recorded terminal status."""
        with self.lock:
            live = self.live.pop(rid, None)
            if live is None:
                return
            self.sessions.active.discard(live["session_id"])
            for call in list(live["calls"].values()):
                call.cancelled.set()
            live["finished"].set()
        status = "aborted" if live["cancel_at"] is not None else "error"
        log.error("run %s: abandoned while active; marking %s", rid, status)
        messages = copy.deepcopy(live["messages"])
        record = None
        try:
            settle(messages, status, error)
            with self.lock:
                if self.get(rid)["status"] in ACTIVE:
                    session = self.sessions.get(live["session_id"], light=True)
                    with self.sessions._db() as db:
                        self.sessions._write(db, session, messages, live["state"])
                        self._append(db, rid, "run.finished", {"status": status, "error": error})
                        db.execute("UPDATE runs SET status=?,ended=?,error=? WHERE id=?", (status, time.time(), error, rid))
                record = self.get(rid)
        except Exception:
            log.exception("run %s: could not save abandoned transcript", rid)
            try:
                with self.lock, self.sessions._db() as db:
                    db.execute("UPDATE runs SET status=?,ended=?,error=? WHERE id=? AND status IN ('running','cancelling')",
                               (status, time.time(), error, rid))
                    record = self.get(rid)
            except Exception:
                log.exception("run %s: could not mark abandoned run", rid)
        if record is None:
            record = {"id": rid, "session_id": live["session_id"], "seq": None, "status": status, "error": error}
        self._notify("run.finished", record, run=record, message=messages[-1] if messages else None)

    def cancel(self, run_id):
        with self.lock:
            record = self.get(run_id)
            if record["status"] not in ACTIVE:
                return record
            live = self.live.get(run_id)
            if live is None:
                raise RuntimeError("run is not owned by this host")
            if live["cancel_at"] is not None:
                return record
            with self.sessions._db() as db:
                self._append(db, run_id, "run.cancelling", {"status": "cancelling"})
                db.execute("UPDATE runs SET status='cancelling' WHERE id=?", (run_id,))
            live["cancel_at"] = time.monotonic()
            for call in list(live["calls"].values()):
                call.cancelled.set()
            self._send(live, {"kind": "cancel"})
            record = self.get(run_id)
        self._notify("run.cancelling", record, run=record)
        return record

    def close(self):
        with self.lock:
            self.closed = True
            items = list(self.live.items())
        self._prune_wake.set()
        if self.spare:
            self.spare.close()
        for rid, _ in items:
            try:
                self.cancel(rid)
            except Exception:
                pass
        deadline = time.monotonic() + self.cancel_grace + 3
        for _, live in items:
            thread = live["thread"]
            if thread and thread is not threading.current_thread():
                thread.join(timeout=max(0, deadline - time.monotonic()))
        # Release the store's pooled SQLite handles (a later call simply reconnects).
        close = getattr(self.sessions, "close", None)
        if callable(close):
            close()
