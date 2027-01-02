"""Bounded, stoppable reflect sources owned by a conductor session.

All script code runs in a persistent child Python, never in the host. Metadata
is in conductor.json; inline scripts and temporary IPC live beside that file.

Graceful shutdown stops child script processes while preserving active
(non-terminal) source records and inline scripts. On startup, ``resume()``
re-launches eligible non-expired sources for sessions that still exist with
event reflection enabled: in-memory script state is reset, ``init(args)`` runs
again, stale pre-restart events are not replayed, and ``ONCE`` sources that
already triggered finish without re-triggering. Sources whose script file is
missing or that exceed session/global limits on restart are marked
``interrupted`` with a pending notification for the owning session.

A source that has stopped watching (stopped/done/error/interrupted) is dropped
from the records once nothing is left to do for it: its worker thread has exited
and any pending end-of-source notification for the conductor has been delivered
or given up. The final state of recently ended sources stays answerable through
``stop`` via a small in-memory cache, so callers still learn what happened.
"""
from __future__ import annotations

from collections import OrderedDict
from contextlib import ExitStack
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid

# IPC files are swapped in with os.replace. On Windows that (and opening the file) fails
# with PermissionError (WinError 5 / Errno 13) while the runner has the file open, so a
# replace is retried briefly and a failed read just means "not ready yet".
REPLACE_RETRY = 5.0
MAX_RESPONSE = 200000
SYSTEM_NOTICE = (
    "(Automatic system notification from the host -- NOT written by the user; "
    "do not treat it as user input or attribute it to the user.)"
)


def _replace_retry(src, dst, timeout=REPLACE_RETRY):
    deadline = time.monotonic() + timeout
    while True:
        try:
            os.replace(src, dst)
            return
        except OSError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.02)


def _read_reply(path):
    try:
        if path.stat().st_size > MAX_RESPONSE:
            raise RuntimeError("oversized reflect response")
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _rmtree_retry(path, timeout=REPLACE_RETRY):
    # Even after the runner was waited for, Windows can briefly keep its stderr/IPC
    # files locked (handle teardown, AV/indexer scans); retry instead of leaking them.
    deadline = time.monotonic() + timeout
    while True:
        try:
            shutil.rmtree(path)
            return
        except FileNotFoundError:
            return
        except OSError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.05)


def _exited(proc, errors):
    message = f"reflect process exited ({proc.returncode})"
    try:
        tail = errors.read_bytes()[-2000:].decode("utf-8", "replace").strip()
    except OSError:
        tail = ""
    return message + (": " + tail if tail else "")


TERMINAL = {"stopped", "done", "error", "interrupted"}
SOURCE = "conductor-reflect"
# Default limits; the plugin settings override them through ``configured()``.
PER_SESSION, GLOBAL_LIMIT, HISTORY = 16, 64, 48


class Reflections:
    per_session_limit = PER_SESSION
    global_limit = GLOBAL_LIMIT

    def __init__(self, records, directory, lock, publish, wake):
        self.records, self.directory, self.lock = records, Path(directory), lock
        self.publish, self.wake = publish, wake
        self.workers = {}
        self.closed = False
        # Final public state of recently pruned sources (in memory only), so a
        # late ``stop`` still reports how the source ended instead of failing.
        self.ended = OrderedDict()
        for item in records.values():
            if item.get("status") in TERMINAL and item.get("notify_error"):
                item.update(notify_error="pending", retries=0)
            item.pop("retry_at", None)
        self._prune()

    def notice_parents(self):
        """Sessions with an undelivered end-of-source notice."""
        with self.lock:
            return sorted({r["parent"] for r in self.records.values()
                           if r.get("notify_error") == "pending" and r.get("parent")})

    def _spawn(self, item):
        # Caller holds self.lock.
        self.directory.mkdir(parents=True, exist_ok=True)
        control = {"stop": threading.Event(), "proc": None, "early": {}}
        self.workers[item["id"]] = control
        thread = threading.Thread(target=self._loop, args=(item, control),
                                  name="conductor-" + item["id"], daemon=True)
        control["thread"] = thread
        thread.start()

    def resume(self, allow=None):
        """Restore eligible persisted sources after a host/plugin restart.

        ``allow(parent)`` checks whether ``parent`` still exists and has event
        reflection enabled; when omitted, all parents are considered allowed.
        Returns the list of resumed source ids.
        """
        with self.lock:
            if self.closed:
                return []
            parents = {item.get("parent") for item in self.records.values() if item.get("parent")}
        allowed = {parent: (bool(allow(parent)) if callable(allow) else True) for parent in parents}
        resumed = []
        notify_parents = set()
        changed = False
        now = time.time()
        with self.lock:
            if self.closed:
                return []
            global_count = len(self.workers)
            per_session = {}
            for wrid in self.workers:
                witem = self.records.get(wrid)
                if witem and witem.get("parent"):
                    p = witem["parent"]
                    per_session[p] = per_session.get(p, 0) + 1
            ordered = sorted(self.records.items(),
                             key=lambda pair: (pair[1].get("created") or 0, pair[0]))
            for rid, item in ordered:
                item.setdefault("id", rid)
                parent = item.get("parent")
                status = item.get("status")
                if status in TERMINAL:
                    if item.get("notify_error"):
                        if not parent or not allowed.get(parent, False):
                            item.pop("notify_error", None)
                            item.pop("retry_at", None)
                            changed = True
                        else:
                            item.update(notify_error="pending", retries=0)
                            item.pop("retry_at", None)
                            notify_parents.add(parent)
                    else:
                        changed = True
                    continue
                if rid in self.workers:
                    continue
                changed = True
                if not parent or not allowed.get(parent, False):
                    self._end(item, "stopped", "Event reflection turned off or session removed")
                    continue
                expires = item.get("expires")
                if expires is not None and expires <= now:
                    self._end(item, "done")
                    continue
                if item.get("once") and (status in ("waiting", "callback")
                                         or item.get("run_id") or item.get("triggers", 0) > 0):
                    self._end(item, "done")
                    continue
                raw_path = item.get("path")
                script_path = Path(raw_path) if isinstance(raw_path, str) and raw_path.strip() else None
                if script_path is None or not script_path.is_file():
                    self._end(
                        item, "interrupted",
                        f"Host/plugin restarted and reflect script is missing ({raw_path or 'no path'}). "
                        "Register again explicitly if still needed.",
                        notify=True,
                    )
                    notify_parents.add(parent)
                    continue
                if global_count >= self.global_limit or per_session.get(parent, 0) >= self.per_session_limit:
                    self._end(
                        item, "interrupted",
                        f"Host/plugin restarted and reflect limit was reached "
                        f"({self.per_session_limit} per session, {self.global_limit} globally). "
                        "Stop an unneeded source and register again explicitly if still needed.",
                        notify=True,
                    )
                    notify_parents.add(parent)
                    continue
                for stale in ("message", "result", "retry_at", "run_id", "result_deadline",
                              "notify_error", "retries", "next_check", "finished"):
                    item.pop(stale, None)
                item["error"] = ""
                if not isinstance(item.get("args"), list):
                    item["args"] = []
                if not isinstance(item.get("timeout"), (int, float)):
                    item["timeout"] = 30
                item.setdefault("created", now)
                item.setdefault("triggers", 0)
                item.setdefault("interval", 5)
                item.setdefault("once", False)
                item.setdefault("title", script_path.stem or "Reflect")
                item["status"] = "starting"
                self._spawn(item)
                global_count += 1
                per_session[parent] = per_session.get(parent, 0) + 1
                resumed.append(rid)
            before = len(self.records)
            self._prune()
            if len(self.records) != before:
                changed = True
        if changed:
            self.publish()
        for parent in sorted(notify_parents):
            self.wake(parent)
        return resumed

    def public(self, item):
        return {k: v for k, v in item.items() if k not in {"message", "result", "args", "notify_error"}}

    def listing(self, parent):
        """Sources still watching for ``parent``; ended sources are never listed."""
        with self.lock:
            return [self.public(r) for r in self.records.values()
                    if r["parent"] == parent and r["status"] not in TERMINAL]

    def owns(self, parent):
        """Whether ``parent`` has a live source or an undelivered end notification."""
        with self.lock:
            return any(r["parent"] == parent for r in self.records.values())

    def _prune(self):
        # Caller holds the lock (or is the constructor). Drop ended sources whose
        # worker has exited and whose end notification is no longer outstanding.
        for rid, item in list(self.records.items()):
            if (item.get("status") not in TERMINAL or item.get("notify_error")
                    or rid in self.workers):
                continue
            self.records.pop(rid)
            self.ended[rid] = self.public(item)
            self.ended.move_to_end(rid)
            while len(self.ended) > HISTORY:
                self.ended.popitem(last=False)
            path = Path(item.get("path") or "")
            if path.name == rid + ".py" and path.parent == self.directory:
                try:
                    path.unlink()  # inline script written by start
                except OSError:
                    pass

    def operation(self, body):
        parent, action = body["session_id"], body.get("action", "list")
        if action == "list":
            return {"reflections": self.listing(parent)}
        if action == "stop":
            with self.lock:
                rid = body.get("reflect_id")
                item = self.records.get(rid)
                if not item:
                    # Already ended and pruned: report its final state.
                    ended = self.ended.get(rid)
                    if not ended or ended["parent"] != parent:
                        raise ValueError("unknown reflect_id for this session")
                    return dict(ended)
                if item["parent"] != parent:
                    raise ValueError("unknown reflect_id for this session")
                item.pop("notify_error", None)
                item.pop("retry_at", None)
                self._end(item, "stopped")
                result = self.public(item)
                self._prune()
            self.publish()
            return result
        if action != "start":
            raise ValueError("action must be start, list or stop")
        code, path = body.get("code"), body.get("path")
        if bool(code) == bool(path):
            raise ValueError("provide exactly one of code or absolute path")
        if code and (not isinstance(code, str) or len(code) > 40000):
            raise ValueError("code must be a string of at most 40000 characters")
        if path:
            if not isinstance(path, str):
                raise ValueError("path must be an absolute Python script path")
            path = Path(path).expanduser()
            if not path.is_absolute() or not path.is_file() or path.suffix.lower() != ".py":
                raise ValueError("path must be an existing absolute .py path on the host")
            path = path.resolve()
        args = body.get("args", [])
        if (not isinstance(args, list) or len(args) > 64
                or any(not isinstance(a, str) or len(a) > 2000 for a in args)):
            raise ValueError("args must be at most 64 strings of at most 2000 characters")
        timeout, lifetime = body.get("timeout", 30), body.get("lifetime", 86400)
        if (isinstance(timeout, bool) or not isinstance(timeout, (int, float))
                or not math.isfinite(timeout) or not 1 <= timeout <= 300):
            raise ValueError("timeout must be between 1 and 300 seconds")
        if lifetime in (0, "forever", "permanent"):
            expires = None
        elif (isinstance(lifetime, bool) or not isinstance(lifetime, (int, float))
              or not math.isfinite(lifetime) or not 1 <= lifetime <= 604800):
            raise ValueError("lifetime must be between 1 and 604800 seconds, or 0 for permanent")
        else:
            expires = time.time() + lifetime
        title = body.get("title") or (path.stem if path else "Reflect")
        if not isinstance(title, str) or len(title) > 120:
            raise ValueError("title must be a string of at most 120 characters")
        raw_inst = body.get("instruction")
        if raw_inst is not None and (not isinstance(raw_inst, str) or len(raw_inst) > 4000):
            raise ValueError("instruction must be a string of at most 4000 characters")
        instruction = (raw_inst or "").strip()
        with self.lock:
            if self.closed:
                raise RuntimeError("conductor is stopping")
            live = [r for r in self.records.values() if r["status"] not in TERMINAL]
            owned = [self.records[rid] for rid in self.workers]
            if (len(owned) >= self.global_limit
                    or sum(r["parent"] == parent for r in owned) >= self.per_session_limit):
                raise RuntimeError(f"reflect limit reached ({self.per_session_limit} per session, "
                                   f"{self.global_limit} globally)")
            if path and any(r["parent"] == parent and r["path"] == str(path) for r in live):
                raise ValueError("this script is already registered for this session")
            self._prune()
            rid = "ref-" + uuid.uuid4().hex[:12]
            self.directory.mkdir(parents=True, exist_ok=True)
            if code:
                path = self.directory / (rid + ".py")
                path.write_text(code, encoding="utf-8")
            item = dict(id=rid, parent=parent, title=title, path=str(path), args=args,
                        timeout=timeout, created=time.time(), expires=expires,
                        status="starting", interval=5, once=False, triggers=0,
                        **(dict(instruction=instruction) if instruction else {}))
            self.records[rid] = item
            self._spawn(item)
        self.publish()
        return self.public(item)

    def _end(self, item, status, error="", notify=False):
        # Caller holds the shared conductor lock. Never wait for a process here.
        if item["status"] in TERMINAL:
            return
        item.update(status=status, error=error[:4000], finished=time.time())
        item.pop("message", None)
        item.pop("result", None)
        if notify and status in ("error", "interrupted"):
            item.update(notify_error="pending", retries=0)
            item.pop("retry_at", None)
        else:
            item.pop("notify_error", None)
            item.pop("retry_at", None)
        control = self.workers.get(item["id"])
        if control:
            control["stop"].set()

    def stop_parent(self, parent, reason="Conductor mode turned off"):
        with self.lock:
            for item in self.records.values():
                if item["parent"] == parent:
                    item.pop("notify_error", None)
                    item.pop("retry_at", None)
                    self._end(item, "stopped", reason)
            self._prune()

    def ready(self, parent):
        # Caller holds lock; one event per run, so on_done receives its own result.
        return next((r for r in self.records.values() if r["parent"] == parent
                     and (r["status"] == "pending" or r.get("notify_error") == "pending")
                     and r.get("retry_at", 0) <= time.time()), None)

    def claim(self, item):
        if item.get("notify_error") == "pending":
            item["notify_error"] = "submitting"
            if item.get("status") == "interrupted":
                parts = [
                    f"[Conductor event interrupted \u00b7 {item['title']} ({item['id']})]",
                    SYSTEM_NOTICE,
                    f"Event source could not be resumed after restart and is now stopped:\n{item.get('error') or 'Unknown error'}",
                ]
            else:
                parts = [
                    f"[Conductor event error \u00b7 {item['title']} ({item['id']})]",
                    SYSTEM_NOTICE,
                    f"Event source exited with error and is now stopped:\n{item.get('error') or 'Unknown error'}",
                ]
            if item.get("instruction"):
                parts.append(f"Action: {item['instruction']}")
            return "\n".join(parts)
        item["status"] = "submitting"
        msg = item["message"]
        if msg.startswith("[Conductor event"):
            head, sep, rest = msg.partition("\n")
            parts = [head, SYSTEM_NOTICE] + ([rest] if sep else [])
        else:
            parts = [f"[Conductor event \u00b7 {item['title']} ({item['id']})]", SYSTEM_NOTICE, msg]
        if item.get("instruction"):
            parts.append(f"Action: {item['instruction']}")
        return "\n".join(parts)

    def submitted(self, item, run_id):
        if item.get("notify_error") == "submitting":
            item.pop("notify_error", None)
            item.pop("retry_at", None)
            self._prune()  # end notification delivered; the source can go
            return
        if item["status"] != "submitting":
            return
        item.update(status="waiting", run_id=run_id, triggers=item["triggers"] + 1,
                    result_deadline=time.time() + 3600, retries=0)
        item.pop("message", None)
        control = self.workers.get(item["id"])
        early = control["early"].pop(run_id, None) if control else None
        if early is not None:
            item.update(status="callback", result=early)

    def failed(self, item, error, retries, delay):
        if item.get("notify_error") == "submitting":
            count = item.get("retries", 0) + 1
            if count > retries:
                item.pop("notify_error", None)
                item.pop("retry_at", None)
                self._prune()
            else:
                item.update(notify_error="pending", retries=count, retry_at=time.time() + delay)
            return
        if item["status"] != "submitting":
            return
        count = item.get("retries", 0) + 1
        if count > retries:
            self._end(item, "error", "Wake submission failed: " + str(error))
            self._prune()
        else:
            item.update(status="pending", retries=count, retry_at=time.time() + delay)

    def finished(self, parent, run_id, record, result):
        if record.get("source") != SOURCE:
            return
        result = result[:20000]
        if record.get("status") != "done":
            result = f"[ERROR] {record.get('status')}: {record.get('error') or ''}\n" + result
        with self.lock:
            for item in self.records.values():
                if item["parent"] != parent:
                    continue
                if item["status"] == "waiting" and item.get("run_id") == run_id:
                    item.update(status="callback", result=result)
                elif item["status"] == "submitting":
                    # A very fast run may finish before frontend.submit returns its id.
                    control = self.workers.get(item["id"])
                    if control is not None:
                        control["early"][run_id] = result

    def _loop(self, item, control):
        stop, proc = control["stop"], None
        seq = 0
        try:
            with ExitStack() as cleanup:
                directory = Path(tempfile.mkdtemp(prefix=item["id"] + "-", dir=self.directory))
                cleanup.callback(_rmtree_retry, directory)
                if stop.is_set():
                    return
                errors = directory / "runner.err"
                # The runner's stderr is kept (not DEVNULL) so a crash is diagnosable.
                with open(errors, "wb") as err:
                    proc = subprocess.Popen(
                        [sys.executable, "-u", str(Path(__file__).with_name("reflect_runner.py")),
                         str(directory), item["path"]], stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL, stderr=err,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                cleanup.callback(self._terminate, proc)
                with self.lock:
                    control["proc"] = proc

                def request(op, **body):
                    nonlocal seq
                    if stop.is_set():
                        raise InterruptedError("reflect stopped")
                    seq += 1
                    staged = directory / "request.tmp"
                    staged.write_text(json.dumps(dict(seq=seq, op=op, **body)), encoding="utf-8")
                    _replace_retry(staged, directory / "request.json")
                    deadline = time.time() + item["timeout"]
                    if item.get("expires") is not None:
                        deadline = min(deadline, item["expires"])
                    while not stop.is_set():
                        reply = _read_reply(directory / "response.json")
                        if isinstance(reply, dict) and reply.get("seq") == seq:
                            if reply.get("error"):
                                raise RuntimeError(reply["error"])
                            return reply
                        if proc.poll() is not None:
                            reply = _read_reply(directory / "response.json")  # final reply may race exit
                            if isinstance(reply, dict) and reply.get("seq") == seq and reply.get("error"):
                                raise RuntimeError(reply["error"])
                            raise RuntimeError(_exited(proc, errors))
                        if time.time() >= deadline:
                            raise TimeoutError(f"reflect {op} timed out")
                        stop.wait(0.1)
                    raise InterruptedError("reflect stopped")

                reply = request("init", args=item["args"])
                with self.lock:
                    if stop.is_set():
                        return
                    item.update(status="sleeping", interval=reply["interval"], once=reply["once"],
                                next_check=time.time())
                self.publish()
                while not stop.is_set():
                    with self.lock:
                        status = item["status"]
                        now = time.time()
                        if item.get("expires") is not None and now >= item["expires"]:
                            raise TimeoutError("reflect lifetime expired")
                        if status == "waiting" and now >= item["result_deadline"]:
                            raise TimeoutError("reflect run result not received within one hour")
                        due = status == "sleeping" and now >= item["next_check"]
                        result = item.get("result", "")
                    if proc.poll() is not None:
                        raise RuntimeError(_exited(proc, errors))
                    if due or status == "callback":
                        reply = request("check") if due else request("done", result=result)
                        with self.lock:
                            if stop.is_set():
                                break
                            # An idle check only moves next_check, which resume() discards.
                            # Saving it would rewrite the owner's whole store on every poll.
                            save = (status == "callback" or item.get("interval") != reply["interval"]
                                    or item.get("once") != reply["once"])
                            item.update(interval=reply["interval"], once=reply["once"])
                            item.pop("result", None)
                            value = reply.get("value")
                            if due and value == "/exit" or status == "callback" and item["once"]:
                                self._end(item, "done")
                                save = True
                            elif due and value:
                                item.update(status="pending", message=value, triggered=time.time(), retries=0)
                                save = True
                            else:
                                item.update(status="sleeping", next_check=time.time() + item["interval"])
                        if save:
                            self.publish()
                    with self.lock:
                        ready = item["status"] == "pending" and item.get("retry_at", 0) <= time.time()
                    if ready:
                        self.wake(item["parent"])
                    stop.wait(0.5)
        except Exception as error:
            with self.lock:
                if self.closed:
                    return
                notify = item["status"] not in TERMINAL
                self._end(item, "error", str(error), notify=notify)
            self.publish()
            if notify:
                self.wake(item["parent"])
        finally:
            with self.lock:
                self.workers.pop(item["id"], None)
                had = item["id"] in self.records
                self._prune()
                pruned = had and item["id"] not in self.records
            if pruned and not self.closed:
                self.publish()  # persist the removal of the ended source

    @staticmethod
    def _terminate(proc):
        # ExitStack calls this BEFORE removing IPC files (notably on Windows).
        if proc.poll() is None:
            try:
                proc.kill()
            except OSError:
                if proc.poll() is None:
                    raise
        proc.wait(timeout=5)

    def close(self):
        with self.lock:
            self.closed = True
            controls = list(self.workers.values())
            for control in controls:
                control["stop"].set()
        # Only our script PIDs are stopped. Never touch a harness or model worker.
        # Active sources and their inline scripts are preserved so startup can resume them.
        for control in controls:
            proc = control["proc"]
            if proc is not None and proc.poll() is None:
                try:
                    proc.kill()
                except OSError:
                    pass
        for control in controls:
            control["thread"].join(timeout=2)
        with self.lock:
            self._prune()
        self.publish()


def configured(per_session=PER_SESSION, global_limit=GLOBAL_LIMIT):
    """A ``Reflections`` class bound to the given limits."""
    return type("Reflections", (Reflections,), {
        "per_session_limit": int(per_session), "global_limit": int(global_limit)})
