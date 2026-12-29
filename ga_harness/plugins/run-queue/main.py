"""Run queue: messages sent while a session is busy wait here.

Queued items can be edited or cancelled. "Steer" hands an item to the running
worker (via the ``ga-steer`` worker plugin), which injects it at the next turn
boundary instead of interrupting the task. When a run finishes, the next queued
item of that session is submitted as an ordinary user message.

The queue lives on the server and is written through to ``run-queue.db`` beside
the session database, so it survives page reloads and server restarts. Items that
were being steered when the server stopped come back as plain queued items.
"""
import json
import logging
import sqlite3
import threading
import time
import uuid
from pathlib import Path

from ga_harness import uploads

HERE = Path(__file__).resolve().parent
log = logging.getLogger(__name__)
MAX_TEXT = 100_000


class Store:
    """Persistent copy of every session's queue (order kept by ``pos``)."""

    def __init__(self, path):
        self.path = Path(path)
        self.lock = threading.RLock()
        with self._db() as db:
            db.execute("CREATE TABLE IF NOT EXISTS queue(id TEXT PRIMARY KEY, session_id TEXT NOT NULL, "
                       "pos INTEGER NOT NULL, text TEXT NOT NULL, created REAL NOT NULL, attachments TEXT)")
            if "attachments" not in {row[1] for row in db.execute("PRAGMA table_info(queue)")}:
                db.execute("ALTER TABLE queue ADD COLUMN attachments TEXT")  # queues saved before files could wait

    def _db(self):
        return sqlite3.connect(self.path, timeout=10)

    def load(self):
        queues = {}
        with self.lock, self._db() as db:
            for item_id, sid, text, created, files in db.execute(
                    "SELECT id, session_id, text, created, attachments FROM queue ORDER BY session_id, pos"):
                item = {"id": item_id, "text": text, "state": "queued", "created": created}
                try:
                    files = json.loads(files) if files else []
                except ValueError:
                    files = []
                if isinstance(files, list) and files:
                    item["attachments"] = files
                queues.setdefault(sid, []).append(item)
        return queues

    def save(self, queues):
        rows = [(i["id"], sid, pos, i["text"], i.get("created") or time.time(),
                 json.dumps(i["attachments"]) if i.get("attachments") else None)
                for sid, items in queues.items() for pos, i in enumerate(items)]
        with self.lock, self._db() as db:  # one transaction: replace the whole (small) table
            db.execute("DELETE FROM queue")
            db.executemany("INSERT INTO queue(id, session_id, pos, text, created, attachments) VALUES(?,?,?,?,?,?)",
                           rows)


def _store_path(sessions):
    base = getattr(sessions, "path", None) or getattr(sessions, "db_path", None)
    return Path(base).with_name("run-queue.db") if base else HERE / "run-queue.db"


def apply(ctx, config):
    host, runs, sessions = ctx.get("web.host"), ctx.get("runs"), ctx.get("sessions")
    frontend = host.frontend
    lock = threading.RLock()
    store = Store(_store_path(sessions))
    # session_id -> [{"id", "text", "created", "state": "queued" | "steering", "run_id"?, "attachments"?}]
    queues = store.load()
    # A Live instruction belongs to exactly one run. Never persist it in the
    # ordinary queue: restart, unused steering and drain must not replay it.
    live_items = {}
    held = set()  # sessions whose queue stopped after an aborted run

    def peek(sid):
        """Creation time of the message that will be sent next on its own, else None."""
        with lock:
            items = queues.get(sid) or []
            if sid in held or not items or items[0]["state"] != "queued":
                return None
            return items[0].get("created") or 0

    def has_pending(sid):
        """True when this session has an unheld user message waiting to run or steer."""
        with lock:
            return sid not in held and bool(queues.get(sid))

    def _items(sid):
        return queues.setdefault(sid, [])

    def _find(sid, item_id):
        for item in queues.get(sid, []):
            if item["id"] == item_id:
                return item
        raise ValueError("queue item not found")

    def _public(sid):
        with lock:
            return [{"id": i["id"], "text": i["text"], "state": i["state"],
                     **({"attachments": [{"name": a.get("name"), "image": bool(a.get("image"))}
                                         for a in i["attachments"]]} if i.get("attachments") else {})}
                    for i in (*queues.get(sid, []), *live_items.get(sid, []))]

    def _persist():
        with lock:
            snapshot_ = {sid: [dict(i) for i in items] for sid, items in queues.items() if items}
            for sid in [sid for sid, items in queues.items() if not items]:
                del queues[sid]
        try:
            store.save(snapshot_)
        except Exception as error:  # keep serving from memory; report instead of failing the request
            log.warning("run-queue: could not save queue: %s", error)

    def _publish():
        _persist()
        try:
            frontend.broadcast("snapshot", frontend.snapshot())
        except Exception:
            pass

    def _text(body, files=False):
        text = body.get("text")
        if files and (text is None or text == ""):
            return ""  # a message may be only files
        if not isinstance(text, str) or not text.strip():
            raise ValueError("text is required")
        if len(text) > MAX_TEXT:
            raise ValueError("text is too long")
        return text

    def _sid(body):
        sid = body.get("session_id")
        if not isinstance(sid, str) or not sid:
            raise ValueError("session_id is required")
        return sid

    def _live_enabled(sid):
        mode = ctx.get("ga-live.mode")  # provided by live-input plugins such as skydive (not bundled)
        return bool(mode and runs is not None and mode.enabled(sid))

    def snapshot(data, nxt=None):
        try:
            sid = data.get("session_id")
            if sid:
                data["queue"] = _public(sid)
                data["queue_manager_chat"] = _manager_chat(sid)
                data["queue_live_enabled"] = _live_enabled(sid)
        except Exception:
            pass
        return nxt(data) if nxt else data

    def _route(fn):
        def route(request):
            try:
                result = fn(request.get("body") or {})
            except ValueError as error:
                return 400, {"error": str(error)}
            except RuntimeError as error:
                return 409, {"error": str(error)}
            _publish()
            return 200, {"ok": True, **(result or {})}
        return route

    def _attachments(body):
        # Validated now so a bad descriptor fails the send instead of the later run;
        # only the client-facing fields are kept, the run resolves paths again.
        files = uploads.resolve(body.get("attachments"))
        return [{k: a[k] for k in ("name", "mime", "size", "image", "url")} for a in files]

    def live(body):
        sid, text, run_id = _sid(body), _text(body), body.get("run_id")
        if body.get("attachments"):
            raise ValueError("Live accepts text only")
        active = runs.active_for(sid) if run_id and _live_enabled(sid) else None
        if not active or active["id"] != run_id:
            raise RuntimeError("Live is off or the task has changed")
        item = {"id": uuid.uuid4().hex[:12], "text": text, "run_id": run_id, "state": "steering"}
        with lock:
            live_items.setdefault(sid, []).append(item)
        try:
            ok = runs.push(run_id, "steer", {"id": item["id"], "text": text})
        except Exception:
            ok = False
        if not ok:
            with lock:
                if item in live_items.get(sid, []):
                    live_items[sid].remove(item)
            raise RuntimeError("the running task can no longer be steered")
        return {"item": {"id": item["id"]}, "steered": True}

    def add(body):
        sid, files = _sid(body), _attachments(body)
        text = _text(body, bool(files))
        if runs is None or not runs.active_for(sid):
            # Nothing is running: send right away instead of queueing.
            code, reply = frontend.submit(text, session_id=sid, source="user", attachments=files or None)
            if code >= 400:
                raise RuntimeError(reply.get("error") or "run could not be started")
            return {"sent": True}
        item = {"id": uuid.uuid4().hex[:12], "text": text, "state": "queued", "created": time.time()}
        if files:
            item["attachments"] = files
        with lock:
            _items(sid).append(item)
        # Long-lived chats (Swarm / Conductor / Manager; text-only for live input) auto-steer
        # directly into the running turn so messages (including images/files) never stall in queue.
        if _auto_steer(sid, has_files=bool(files)):
            # Deliver at the next turn boundary without interrupting a running tool.
            try:
                steer({"session_id": sid, "id": item["id"]})
                return {"item": {"id": item["id"]}, "steered": True}
            except (RuntimeError, ValueError):
                pass  # stays queued; sent when the run ends
        return {"item": {"id": item["id"]}}

    def _manager_chat(sid):
        match = ctx.get("global_manager.is_manager")
        return bool(callable(match) and match(sid))

    def _auto_steer(sid, *, has_files=False):
        if _manager_chat(sid):
            return True
        keys = ("conductor.mode", "swarm.mode") if has_files else ("conductor.mode", "swarm.mode", "ga-live.mode")
        for key in keys:
            mode = ctx.get(key)
            try:
                if mode is not None and mode.enabled(sid):
                    return True
            except Exception:
                pass
        return False

    def edit(body):
        sid = _sid(body)
        with lock:
            item = _find(sid, body.get("id"))
            text = _text(body, bool(item.get("attachments")))
            if item["state"] != "queued":
                raise RuntimeError("item is already being steered")
            item["text"] = text

    def remove(body):
        sid = _sid(body)
        with lock:
            for failed in live_items.get(sid, []):
                if failed["id"] == body.get("id") and failed["state"] == "unused":
                    live_items[sid].remove(failed)
                    return
            item = _find(sid, body.get("id"))
            if item["state"] != "queued":
                raise RuntimeError("item is already being steered")
            queues[sid].remove(item)

    def steer(body):
        sid = _sid(body)
        run = runs.active_for(sid) if runs is not None else None
        with lock:
            item = _find(sid, body.get("id"))
            if item["state"] != "queued":
                return
            if not run:
                raise RuntimeError("no running task to steer")
            atts = list(item.get("attachments") or ())
            resolved = uploads.resolve(atts) if atts else []
            item["state"], item["run_id"] = "steering", run["id"]
        payload = {"id": item["id"], "text": item["text"]}
        if resolved:
            payload["prompt"] = uploads.task_text(item["text"], resolved)
            payload["images"] = uploads.image_paths(resolved)
            payload["attachments"] = atts
        try:
            ok = runs.push(run["id"], "steer", payload)
        except Exception:
            ok = False
        if not ok:
            with lock:
                item["state"] = "queued"
                item.pop("run_id", None)
            raise RuntimeError("the running task can no longer be steered")

    def on_event(data, nxt=None):
        try:
            name, payload, sid = data.get("name"), data.get("data") or {}, data.get("session_id")
            if name in ("plugin.steer.applied", "plugin.steer.unused") and sid:
                ids = set(payload.get("ids") or [])
                with lock:
                    items = queues.get(sid, [])
                    if name == "plugin.steer.applied":
                        if sid in live_items:
                            live_items[sid] = [i for i in live_items[sid] if i["id"] not in ids]
                        queues[sid] = [i for i in items if i["id"] not in ids]
                    else:
                        for i in live_items.get(sid, []):
                            if i["id"] in ids:
                                i["state"] = "unused"
                        back = [i for i in items if i["id"] in ids]
                        for i in back:
                            i["state"] = "queued"
                            i.pop("run_id", None)
                        # Unused steering goes back to the head of the queue, in order.
                        queues[sid] = back + [i for i in items if i["id"] not in ids]
                _publish()
        except Exception:
            pass
        return nxt(data) if nxt else None

    def send(body):
        """Send one queued item now (used after a stopped run left items waiting)."""
        sid = _sid(body)
        if runs is not None and runs.active_for(sid):
            raise RuntimeError("a task is still running; steer the item instead")
        with lock:
            item = _find(sid, body.get("id"))
            text, files = item["text"], item.get("attachments")
        code, reply = frontend.submit(text, session_id=sid, source="user", attachments=files)
        if code >= 400:
            raise RuntimeError(reply.get("error") or "run could not be started")
        with lock:
            held.discard(sid)
            if item in queues.get(sid, []):
                queues[sid].remove(item)

    def _drain(sid, auto=True):
        # Arrival order with conductor wake-ups: children that finished before the
        # first queued message are reported first; that run's end drains us again.
        since = ctx.get("conductor.pending_since")
        first = since(sid) if callable(since) else None
        with lock:
            items = queues.get(sid, [])
            if not auto and items:
                held.add(sid)  # a stopped run waits for the user, not for auto-send
            elif auto:
                held.discard(sid)
            for i in items:
                if i["state"] == "steering":  # worker ended without reporting
                    i["state"] = "queued"
                    i.pop("run_id", None)
            if (not auto or not items or (runs is not None and runs.active_for(sid))
                    or (first is not None and first < items[0].get("created", 0))):
                stopped = True
            else:
                stopped = False
                item = items[0]
        if stopped:
            _publish()
            return
        code, _reply = frontend.submit(item["text"], session_id=sid, source="user", attachments=item.get("attachments"))
        if code < 400:
            with lock:
                held.discard(sid)
                if item in queues.get(sid, []):
                    queues[sid].remove(item)
        _publish()

    def on_finished(data, nxt=None):
        sid = data.get("session_id")
        status = (data.get("run") or {}).get("status") or data.get("status")
        if sid:
            run_id = data.get("run_id") or (data.get("run") or {}).get("id")
            # A run the user stopped does not pull the next message in automatically.
            auto = status != "aborted"
            with lock:
                for i in live_items.get(sid, []):
                    if i["run_id"] == run_id:
                        i["state"] = "unused"
                items = queues.get(sid, [])
                if not auto and items:
                    held.add(sid)
                elif auto:
                    held.discard(sid)
                # Flip unconsumed steers to queued synchronously before _drain starts so
                # background dispatchers (swarm/conductor) see user priority immediately.
                for i in items:
                    if i["state"] == "steering":
                        i["state"] = "queued"
                        i.pop("run_id", None)
            # Off the monitor thread: submit starts a new run and emits events.
            threading.Thread(target=_drain, args=(sid, auto), name="run-queue-drain", daemon=True).start()
        return nxt(data) if nxt else None

    ctx.provide("run_queue.peek", peek)
    ctx.provide("run_queue.has_pending", has_pending)
    if runs is not None:
        ctx.scope.add(runs.register_worker_plugin("ga-steer"))
    ctx.on("web.snapshot", snapshot)
    ctx.on("run.event", on_event)
    ctx.on("run.finished", on_finished)
    script = HERE / "client.js"
    ctx.scope.add(host.register("run-queue", script=script if script.is_file() else None,
                                style=HERE / "client.css", order=35,
                                routes={("POST", "live"): _route(live),
                                        ("POST", "add"): _route(add), ("POST", "edit"): _route(edit),
                                        ("POST", "remove"): _route(remove), ("POST", "steer"): _route(steer),
                                        ("POST", "send"): _route(send)}))
