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
import time
from pathlib import Path

NAME = "web-suggest"
HERE = Path(__file__).resolve().parent
MARK = "GAH_SUGGEST "
TIMEOUT = 60  # seconds for one prediction, including starting GA
MAX_TEXT = 2000
MAX_GOAL = 8000
MAX_ROUNDS = 10  # messages one Loop may send
CONTINUE = "继续，以当前对话中我提出的目标为准"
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


class Loop:
    """One chat's Loop. Kept in memory only: a restart never resumes sending by itself."""
    def __init__(self, goal):
        self.goal, self.round = goal, 0
        self.text, self.until = "", None  # the next message while it waits


class Suggestions:
    def __init__(self, sessions, runs, publish, enabled, mode=lambda: None, pending=lambda sid: False):
        self.sessions, self.runs = sessions, runs
        self.publish, self.enabled = publish, enabled
        self.mode, self.pending = mode, pending
        self.loops, self.ended = {}, {}
        self.lock = threading.Lock()
        self.slots = threading.Semaphore(2)
        self.snapshots, self.jobs, self.results = {}, {}, {}

    def receive(self, body, call):
        """RPC from the worker, sent just before its run ends."""
        if isinstance(body, dict) and body.get("ask"):
            with self.lock:
                return call.session_id in self.loops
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
            self.loops.clear()
            self.ended.clear()
            self.jobs.clear()
            self.results.clear()
            self.snapshots.clear()
        for job in jobs:
            job.cancel()

    def started(self, data):
        sid = (data or {}).get("session_id")
        if not sid:
            return
        changed = self.drop(sid)
        with self.lock:
            loop = self.loops.get(sid)
            if loop:  # whoever started this run, Loop goes on after it
                loop.text, loop.until = "", None
            changed = self.ended.pop(sid, None) is not None or bool(loop) or changed
        if changed:
            self.publish(sid)

    def finished(self, data):
        data = data or {}
        sid, run = data.get("session_id"), data.get("run") or {}
        with self.lock:
            rid, snapshot = self.snapshots.pop(sid, (None, None))
            loop = self.loops.get(sid)
        # No snapshot: another agent (e.g. ACP) answered, or the run died early.
        fresh, status = bool(snapshot) and rid == data.get("run_id"), run.get("status")
        if loop:
            reason = ("aborted" if status == "aborted" else "error" if status != "done"
                      else "unsupported" if not fresh or snapshot.get("unsupported")
                      else "interrupted" if snapshot.get("complete") is False
                      else "autopilot" if self._driven(sid)
                      else "limit" if loop.round >= MAX_ROUNDS else None)
            if reason:
                self.stop(sid, reason, loop)
                return
        elif not fresh or status != "done" or run.get("source") != "user" or not self.enabled():
            return
        self.drop(sid)
        job = Job()
        with self.lock:
            self.jobs[sid] = job
        threading.Thread(target=self._predict, args=(sid, job, snapshot, loop), name=NAME, daemon=True).start()

    def _state(self, sid):
        return self.runs._seed_selection(self.sessions.state_of(sid))

    def _predict(self, sid, job, snapshot, loop=None):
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
                    extra = {"loop": loop.goal} if loop else {}
                    answer = job.run({**extra, "ga_root": snapshot["ga_root"], "session_id": sid, "state": state,
                                      "system": snapshot.get("system"), "tools": snapshot.get("tools"),
                                      "harness_root": str(Path(__file__).resolve().parents[3])})
            if answer is None:
                return
            text = answer.get("text")
            text = text.strip()[:MAX_TEXT] if isinstance(text, str) else ""
            error = answer.get("error")
            if error:
                log.info("%s: no suggestion for %s: %s", NAME, sid, error)
            if loop:
                self._nudge(sid, job, loop, text, answer)
                return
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
            if loop:
                self.stop(sid, "error", loop)
        finally:
            with self.lock:
                if self.jobs.get(sid) is job:
                    del self.jobs[sid]

    def _driven(self, sid):
        """Autopilot and Conductor also send messages by themselves; never run both."""
        mode = self.mode()
        return bool(mode and (mode.active(sid) or mode.enabled(sid)))

    def start(self, sid, goal):
        goal = goal.strip()
        if len(goal) > MAX_GOAL:
            raise ValueError("the Loop goal is too long")
        if not goal and not self.sessions.get(sid)["messages"]:
            raise ValueError("enter a Loop goal first")
        if self._driven(sid):
            raise ValueError("turn off Autopilot or Conductor in this chat first")
        self.drop(sid)
        loop = Loop(goal or "以当前对话中用户提出的目标为准")
        with self.lock:
            self.loops[sid] = loop
            self.ended.pop(sid, None)
        # A run in progress continues; its end sends the first message.
        if not self.runs.active_for(sid):
            self._send(sid, loop, goal or CONTINUE)
        self.publish(sid)

    def stop(self, sid, reason=None, loop=None):
        """End a Loop. A reply in progress is left alone; ``reason`` is shown to the user."""
        with self.lock:
            now = self.loops.get(sid)
            if now is None or (loop is not None and now is not loop):
                return
            del self.loops[sid]
            if reason:
                self.ended[sid] = {"reason": reason, "round": now.round}
                while len(self.ended) > KEEP:
                    del self.ended[next(iter(self.ended))]
        self.drop(sid)
        self.publish(sid)

    def _nudge(self, sid, job, loop, text, answer):
        error, delay = answer.get("error"), answer.get("delay") or 0
        if error or not text or text.startswith("/"):
            self.stop(sid, "unsupported" if error == "unsupported" else "error" if error else "empty", loop)
            return
        if delay:
            with self.lock:
                if self.jobs.get(sid) is not job or self.loops.get(sid) is not loop:
                    return
                loop.text, loop.until = text, time.time() + delay
            self.publish(sid)
            if job.cancelled.wait(delay):
                return
        self._send(sid, loop, text, job)

    def _send(self, sid, loop, text, job=None):
        from ga_harness.runs import SessionBusy
        if self._driven(sid):
            self.stop(sid, "autopilot", loop)
            return
        waiting = self.pending(sid)
        with self.lock:
            if self.loops.get(sid) is not loop or (job and self.jobs.get(sid) is not job):
                return
            loop.text, loop.until = "", None
            if not waiting:
                if job:
                    del self.jobs[sid]
                loop.round += 1
        if not waiting:  # else the user's queued message goes first; Loop goes on after it
            try:
                self.runs.start(text, session_id=sid, source="loop")
            except SessionBusy:  # another run got in first; Loop goes on after it
                with self.lock:
                    loop.round -= 1
            except Exception as error:
                log.warning("%s: Loop message for %s not sent: %s", NAME, sid, type(error).__name__)
                self.stop(sid, "error", loop)
                return
        self.publish(sid)

    def view(self, sid):
        """Everything the page shows for one chat."""
        out = self.current(sid)
        with self.lock:
            loop, ended = self.loops.get(sid), self.ended.get(sid)
            if loop:
                out["loop"] = {"goal": loop.goal, "round": loop.round, "max": MAX_ROUNDS,
                               "next": loop.text, "until": loop.until}
            elif ended:
                out["ended"] = dict(ended, max=MAX_ROUNDS)
        return out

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
                        lambda: config.get("auto", False) is True,
                        mode=lambda: ctx.get("conductor.mode"),
                        pending=lambda sid: (ctx.get("run_queue.has_pending") or (lambda _: False))(sid))

    def session_id(request):
        sid = (request.get("body") or {}).get("session_id")
        return sid if isinstance(sid, str) and sid else None

    def route_current(request):
        sid = session_id(request)
        return (200, store.view(sid)) if sid else (400, {"error": "session_id required"})

    def route_dismiss(request):
        sid = session_id(request)
        if not sid:
            return 400, {"error": "session_id required"}
        store.drop(sid)
        return 200, {"ok": True}

    def route_loop(request):
        """{session_id, goal} starts a Loop ("" follows the chat); goal null stops it."""
        sid = session_id(request)
        goal = (request.get("body") or {}).get("goal")
        if not sid or not (goal is None or isinstance(goal, str)):
            return 400, {"error": "session_id and a text goal required"}
        try:
            store.stop(sid) if goal is None else store.start(sid, goal)
        except ValueError as error:
            return 400, {"error": str(error)}
        return 200, store.view(sid)

    ctx.scope.add(store.close)
    ctx.scope.add(runs.register_rpc(NAME, store.receive))
    ctx.on("run.started", store.started)
    ctx.on("run.finished", store.finished)
    script = HERE / "client.js"
    ctx.scope.add(web.register(NAME, script=script if script.is_file() else None,
                               style=HERE / "client.css", order=70,
                               routes={("POST", "current"): route_current,
                                       ("POST", "dismiss"): route_dismiss,
                                       ("POST", "loop"): route_loop}))


def report(ctx, config):
    """Worker side: hand over what the saved session state leaves out."""
    auto = config.get("auto", False) is True
    host = ctx.get("run.host")

    def after(g, nxt):
        result = nxt(g)
        try:
            # Loop can be on while automatic suggestions are off.
            if not auto and not host.call(NAME, {"ask": True}, timeout=5.0):
                return result
            root = os.path.dirname(os.path.abspath(sys.modules["agentmain"].__file__))
            # Anything else (ask_user, the turn limit) is not a finished answer.
            exit_reason = g.get("exit_reason") or {}
            body = {"ga_root": root, "complete": exit_reason.get("result") == "CURRENT_TASK_DONE"}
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
