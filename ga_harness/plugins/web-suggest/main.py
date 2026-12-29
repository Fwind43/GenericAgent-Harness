"""Next-message suggestions.

In the worker: when a native GA run ends, send the host the system prompt and tool
schema it used. Saved session state leaves both out, and a prediction without them
misses the prompt cache.

In the host: after a finished reply to a typed message, a one-shot child process
(``predict.py``) restores the chat and runs GA's own ``frontends/suggest.py``. The
result is kept in memory per chat and dropped on a new run or a model change.
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import threading
from pathlib import Path

NAME = "web-suggest"
HERE = Path(__file__).resolve().parent
MARK = "GAH_SUGGEST "
TIMEOUT = 60  # seconds for one prediction, including starting GA
MAX_TEXT = 2000
KEEP = 200  # chats whose last suggestion stays in memory
log = logging.getLogger(__name__)


def parse(stdout):
    """The child's answer, or an error when it printed none."""
    for line in reversed((stdout or b"").decode("utf-8", "replace").splitlines()):
        if line.startswith(MARK):
            try:
                value = json.loads(line[len(MARK):])
            except ValueError:
                break
            if isinstance(value, dict):
                return value
            break
    return {"error": "no_result"}


def model_of(state):
    return (state.get("model_key") or "", state.get("model") or "")


class Job:
    def __init__(self):
        self.cancelled = threading.Event()
        self.process = None
        self.lock = threading.Lock()

    def cancel(self):
        self.cancelled.set()
        with self.lock:
            if self.process is not None and self.process.poll() is None:
                self.process.kill()

    def run(self, payload):
        """Run the child and return its answer; None when cancelled."""
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        with self.lock:
            if self.cancelled.is_set():
                return None
            self.process = subprocess.Popen(
                [sys.executable, str(HERE / "predict.py")], cwd=payload["ga_root"],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                creationflags=flags)
        try:
            out, _ = self.process.communicate(json.dumps(payload).encode("utf-8"), timeout=TIMEOUT)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.communicate()
            out = None
        if self.cancelled.is_set():
            return None
        return {"error": "timeout"} if out is None else parse(out)


class Suggestions:
    def __init__(self, sessions, runs, publish, enabled):
        self.sessions, self.runs = sessions, runs
        self.publish, self.enabled = publish, enabled
        self.lock = threading.Lock()
        self.slots = threading.Semaphore(2)
        self.snapshots, self.jobs, self.results = {}, {}, {}

    def receive(self, body, call):
        """RPC from the worker, sent just before its run ends."""
        if isinstance(body, dict) and isinstance(body.get("ga_root"), str):
            with self.lock:
                self.snapshots[call.session_id] = (call.run_id, body)
        return True

    def drop(self, sid):
        """Forget a chat's suggestion and stop a prediction in progress."""
        with self.lock:
            job = self.jobs.pop(sid, None)
            had = self.results.pop(sid, None)
        if job:
            job.cancel()
        return had is not None

    def close(self):
        with self.lock:
            jobs = list(self.jobs.values())
            self.jobs.clear()
            self.results.clear()
            self.snapshots.clear()
        for job in jobs:
            job.cancel()

    def started(self, data):
        sid = (data or {}).get("session_id")
        if sid and self.drop(sid):
            self.publish(sid)

    def finished(self, data):
        data = data or {}
        sid, run = data.get("session_id"), data.get("run") or {}
        with self.lock:
            rid, snapshot = self.snapshots.pop(sid, (None, None))
        # No snapshot: another agent (e.g. ACP) answered, or the run died early.
        if (not snapshot or rid != data.get("run_id") or run.get("status") != "done"
                or run.get("source") != "user" or not self.enabled()):
            return
        self.drop(sid)
        job = Job()
        with self.lock:
            self.jobs[sid] = job
        threading.Thread(target=self._predict, args=(sid, job, snapshot), name=NAME, daemon=True).start()

    def _state(self, sid):
        return self.runs._seed_selection(self.sessions.state_of(sid))

    def _predict(self, sid, job, snapshot):
        try:
            # A queued message starts right away; do not spend a request on it.
            if job.cancelled.wait(1):
                return
            if snapshot.get("unsupported"):
                answer, model = {"error": "unsupported"}, None
            else:
                with self.slots:
                    if job.cancelled.is_set():
                        return
                    state = self._state(sid)
                    model = model_of(state)
                    answer = job.run({"ga_root": snapshot["ga_root"], "session_id": sid, "state": state,
                                      "system": snapshot.get("system"), "tools": snapshot.get("tools"),
                                      "harness_root": str(Path(__file__).resolve().parents[3])})
            if answer is None:
                return
            text = answer.get("text")
            text = text.strip()[:MAX_TEXT] if isinstance(text, str) else ""
            error = answer.get("error")
            if error:
                log.info("%s: no suggestion for %s: %s", NAME, sid, error)
            with self.lock:
                if self.jobs.get(sid) is not job:
                    return
                del self.jobs[sid]
                self.results.pop(sid, None)
                if text or error == "unsupported":
                    self.results[sid] = {"text": text, "model": model, "error": error}
                    while len(self.results) > KEEP:
                        del self.results[next(iter(self.results))]
            self.publish(sid)
        except Exception as error:
            log.warning("%s: prediction for %s failed: %s", NAME, sid, type(error).__name__)
        finally:
            with self.lock:
                if self.jobs.get(sid) is job:
                    del self.jobs[sid]

    def current(self, sid):
        with self.lock:
            item = self.results.get(sid)
        if not item or not self.enabled():
            return {"text": ""}
        if item["error"] == "unsupported":
            return {"text": "", "unsupported": True}
        try:
            same = model_of(self._state(sid)) == item["model"]
        except ValueError:  # deleted chat
            same = False
        if not same:
            self.drop(sid)
            return {"text": ""}
        return {"text": item["text"]}


def serve(ctx, config):
    web = ctx.get("web.host")
    runs = ctx.get("runs")
    store = Suggestions(ctx.get("sessions"), runs,
                        lambda sid: web.emit(NAME, "changed", {"session_id": sid}),
                        lambda: config.get("auto", False) is True)

    def session_id(request):
        sid = (request.get("body") or {}).get("session_id")
        return sid if isinstance(sid, str) and sid else None

    def route_current(request):
        sid = session_id(request)
        return (200, store.current(sid)) if sid else (400, {"error": "session_id required"})

    def route_dismiss(request):
        sid = session_id(request)
        if not sid:
            return 400, {"error": "session_id required"}
        store.drop(sid)
        return 200, {"ok": True}

    ctx.scope.add(store.close)
    ctx.scope.add(runs.register_rpc(NAME, store.receive))
    ctx.on("run.started", store.started)
    ctx.on("run.finished", store.finished)
    script = HERE / "client.js"
    ctx.scope.add(web.register(NAME, script=script if script.is_file() else None, order=70,
                               routes={("POST", "current"): route_current,
                                       ("POST", "dismiss"): route_dismiss}))


def report(ctx, config):
    """Worker side: hand over what the saved session state leaves out."""
    if config.get("auto", False) is not True:
        return
    host = ctx.get("run.host")

    def after(g, nxt):
        result = nxt(g)
        try:
            root = os.path.dirname(os.path.abspath(sys.modules["agentmain"].__file__))
            body = {"ga_root": root}
            if os.path.isfile(os.path.join(root, "frontends", "suggest.py")):
                backend = ctx.get("ga.agent").llmclient.backend
                body.update(system=getattr(backend, "system", None), tools=getattr(backend, "tools", None))
            else:
                body["unsupported"] = True
            host.call(NAME, body, timeout=5.0)
        except Exception as error:  # A suggestion must never affect the run.
            log.info("%s: snapshot not sent: %s", NAME, type(error).__name__)
        return result

    ctx.on("ga.agent_after", after)


def apply(ctx, config):
    if ctx.get("run.context") is not None:
        report(ctx, config)
    elif ctx.has("plugin.catalog"):
        # Requiring these services in the manifest would exclude us from workers.
        from ga_harness.kernel import Plugin
        ctx.scope.add(ctx.runtime.add(Plugin(NAME + ".host", lambda sub, _=None: serve(sub, config),
                                             inject=["web.host", "sessions", "runs"])))
