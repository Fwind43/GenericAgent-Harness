"""Scheduled tasks: run GenericAgent's ``sche_tasks/*.json`` inside the harness.

Task files keep GA's own format (see GA ``memory/scheduled_task_sop.md``)::

    {"schedule": "08:00", "repeat": "daily", "enabled": true,
     "prompt": "...", "max_delay_hours": 6}

``repeat``: daily | weekday | weekly | monthly | once | every_Nh | every_Nm | every_Nd.
Optional harness-only keys: ``session`` ("new" = fresh chat per run, "reuse" = keep
one chat per task; default from the plugin setting) and ``title``.

The prompt sent to the agent matches GA's ``reflect/scheduler.py`` (including the
``sche_tasks/done/<ts>_<id>.md`` report path), so GA's SOP keeps working. Unlike GA,
which only learns that a task ran when the report file appears, every trigger is
also recorded in a harness-side state file, so a run that fails before writing its
report waits for the next cooldown instead of being re-sent every poll.

Routes: ``GET /api/p/scheduler/`` lists tasks; ``POST /api/p/scheduler/run``
with ``{"id": ...}`` starts one now.
"""
from __future__ import annotations

import json
import logging
import os
import threading
from datetime import datetime, timedelta
from pathlib import Path

from ga_harness import paths

log = logging.getLogger("ga_harness.scheduler")
SOURCE = "scheduler"
DEFAULT_MAX_DELAY = 6
STAMP = "%Y-%m-%d_%H%M"
# GA's SOP asks to confirm reflect/scheduler.py via its log and offers a Windows Task Scheduler
# fallback; tell the agent this run already comes from the harness so it does neither.
HARNESS_NOTE = ("本次由 GA Harness 调度触发，无需检查或启动 reflect/scheduler.py，"
                "也不要登记 Windows 计划任务。")


def cooldown(repeat):
    repeat = str(repeat or "daily")
    fixed = {"once": timedelta(days=36500), "daily": timedelta(hours=20), "weekday": timedelta(hours=20),
             "weekly": timedelta(days=6), "monthly": timedelta(days=27)}
    if repeat in fixed:
        return fixed[repeat]
    if repeat.startswith("every_"):
        body = repeat[6:]
        try:
            n, unit = int(body[:-1]), body[-1]
        except (ValueError, IndexError):
            n, unit = 0, ""
        if n > 0 and unit in ("h", "m", "d"):
            return {"h": timedelta(hours=n), "m": timedelta(minutes=n), "d": timedelta(days=n)}[unit]
    raise ValueError(f"unknown repeat: {repeat!r}")


def parse_schedule(text):
    try:
        h, m = map(int, str(text or "00:00").split(":"))
    except ValueError:
        raise ValueError(f"invalid schedule: {text!r}") from None
    if not (0 <= h < 24 and 0 <= m < 60):
        raise ValueError(f"invalid schedule: {text!r}")
    return h, m


def last_report(tid, done_files):
    """Newest ``<YYYY-mm-dd_HHMM>_<tid>.md`` timestamp among ``done_files``."""
    latest = None
    for name in done_files:
        if not name.endswith(f"_{tid}.md") or len(name) != 16 + len(tid) + 3:
            continue
        try:
            at = datetime.strptime(name[:15], STAMP)
        except ValueError:
            continue
        if latest is None or at > latest:
            latest = at
    return latest


def due(task, now, last):
    """(due, reason) for an enabled task at ``now`` given its last run (or None)."""
    repeat = task.get("repeat", "daily")
    h, m = parse_schedule(task.get("schedule", "00:00"))
    gap = cooldown(repeat)
    if repeat == "weekday" and now.weekday() >= 5:
        return False, "weekend"
    late = (now.hour * 60 + now.minute) - (h * 60 + m)
    if late < 0:
        return False, "before schedule"
    try:
        max_delay = float(task.get("max_delay_hours", DEFAULT_MAX_DELAY))
    except (TypeError, ValueError):
        max_delay = DEFAULT_MAX_DELAY
    if late > max_delay * 60:
        return False, "past max_delay_hours"
    if last and now - last < gap:
        return False, "cooldown"
    return True, "due"


def prompt_for(tid, task, report):
    return (f"[定时任务] {tid}\n"
            f"[报告路径] {report}\n"
            f"[调度方] {HARNESS_NOTE}\n\n"
            f"先读 scheduled_task_sop 了解执行流程，然后执行以下任务：\n\n"
            f"{task.get('prompt', '')}\n\n"
            f"完成后将执行报告写入 {report}。")


class State:
    def __init__(self, path):
        self.path = Path(path)
        try:
            self.data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            self.data = {}
        except Exception:
            log.warning("scheduler: unreadable state %s; starting empty", self.path, exc_info=True)
            self.data = {}
        if not isinstance(self.data, dict) or not isinstance(self.data.get("tasks"), dict):
            self.data = {"tasks": {}}

    def has(self, tid):
        return tid in self.data["tasks"]

    def task(self, tid):
        return self.data["tasks"].setdefault(tid, {})

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, self.path)


def _resolve_dir(config):
    if config.get("tasks_dir"):
        return Path(config["tasks_dir"]).expanduser()
    root = config.get("ga_root") or os.environ.get("GA_ROOT")
    if not root:
        from ga_harness import launcher
        root = launcher.resolve_ga_root(None)
    if not root:
        raise RuntimeError("scheduler: no GenericAgent folder (ga_root / GA_ROOT) and no tasks_dir set")
    return Path(root) / "sche_tasks"


def apply(ctx, config):
    host, sessions, runs = ctx.get("web.host"), ctx.get("sessions"), ctx.get("runs")
    tasks_dir = _resolve_dir(config)
    done_dir = tasks_dir / "done"
    state = State(paths.home() / "scheduler" / f"{paths.ga_key(str(tasks_dir))}.json")
    lock = threading.RLock()
    stop = threading.Event()

    def _cfg(name, default):
        value = config.get(name, default)
        return default if value is None else value

    def _mode(task):
        return task.get("session") or _cfg("session_mode", "new")

    def _tasks():
        found = {}
        if not tasks_dir.is_dir():
            return found
        for f in sorted(tasks_dir.glob("*.json")):
            try:
                task = json.loads(f.read_text(encoding="utf-8"))
                if not isinstance(task, dict):
                    raise ValueError("not an object")
            except Exception as error:
                found[f.stem] = {"error": f"invalid JSON: {error}"}
                continue
            found[f.stem] = task
        return found

    def _done_files():
        return set(os.listdir(done_dir)) if done_dir.is_dir() else set()

    def _last(tid, done_files):
        last = last_report(tid, done_files)
        at = state.task(tid).get("last_trigger") if state.has(tid) else None
        if isinstance(at, (int, float)):
            ran = datetime.fromtimestamp(at)
            last = ran if last is None or ran > last else last
        return last

    def _session(tid, task):
        sid = state.task(tid).get("session_id") if _mode(task) == "reuse" else None
        if sid:
            try:
                sid = sid if sessions.get(sid, light=True) else None
            except Exception:
                sid = None
        if not sid:
            title = str(task.get("title") or f"[定时] {tid}")[:120]
            sid = sessions.create(title=title)["id"]
        return sid

    def fire(tid, task, now=None, manual=False):
        """Start one run for ``tid``; the trigger is recorded even when the start fails."""
        now = now or datetime.now()
        with lock:
            info = state.task(tid)
            sid = info.get("session_id") if _mode(task) == "reuse" else None
            if sid and runs is not None and runs.active_for(sid):
                raise RuntimeError(f"task {tid} is still running")
            report = str(done_dir / f"{now.strftime(STAMP)}_{tid}.md")
            info.update(last_trigger=now.timestamp(), report=report, manual=manual, error=None, run_id=None)
            try:
                done_dir.mkdir(parents=True, exist_ok=True)
                sid = _session(tid, task)
                info["session_id"] = sid
                code, reply = host.frontend.submit(prompt_for(tid, task, report), session_id=sid, source=SOURCE)
                if code >= 400:
                    raise RuntimeError((reply or {}).get("error") or f"HTTP {code}")
                info["run_id"] = (reply or {}).get("run_id")
                log.info("scheduler: triggered %s in session %s", tid, sid)
            except Exception as error:
                info["error"] = str(error)[:300]
                log.warning("scheduler: could not start %s: %s", tid, error)
                raise
            finally:
                state.save()
            return dict(info)

    def tick(now=None):
        """Trigger every due task once; returns the ids started."""
        if not _cfg("enabled", True):
            return []
        now = now or datetime.now()
        fired, done_files = [], _done_files()
        for tid, task in _tasks().items():
            if "error" in task or task.get("enabled") is not True:
                continue
            try:
                ok, _ = due(task, now, _last(tid, done_files))
            except ValueError as error:
                log.warning("scheduler: %s: %s", tid, error)
                continue
            if ok:
                try:
                    fire(tid, task, now)
                    fired.append(tid)
                except Exception:
                    pass
        return fired

    def loop():
        stop.wait(max(0, int(_cfg("start_delay", 30) or 0)))
        while not stop.is_set():
            try:
                tick()
            except Exception:
                log.warning("scheduler: tick failed", exc_info=True)
            stop.wait(max(15, int(_cfg("interval", 60) or 60)))

    def listing(request):
        now, done_files, rows = datetime.now(), _done_files(), []
        for tid, task in _tasks().items():
            row = {"id": tid, "enabled": task.get("enabled") is True, "schedule": task.get("schedule"),
                   "repeat": task.get("repeat", "daily"), "error": task.get("error")}
            if not row["error"]:
                last = _last(tid, done_files)
                row["last_run"] = last.isoformat(timespec="minutes") if last else None
                try:
                    row["due"], row["reason"] = due(task, now, last)
                except ValueError as error:
                    row["error"] = str(error)
            row["state"] = dict(state.task(tid)) if state.has(tid) else None
            rows.append(row)
        return 200, {"tasks_dir": str(tasks_dir), "enabled": bool(_cfg("enabled", True)), "tasks": rows}

    def run_now(request):
        tid = (request.get("body") or {}).get("id")
        task = _tasks().get(tid) if isinstance(tid, str) else None
        if not task:
            return 404, {"error": "no such task"}
        if "error" in task:
            return 400, {"error": task["error"]}
        try:
            return 200, {"ok": True, **fire(tid, task, manual=True)}
        except Exception as error:
            return 409, {"error": str(error)}

    ctx.scope.add(ctx.provide("scheduler.tick", tick))
    ctx.scope.add(host.register("scheduler", routes={("GET", ""): listing, ("POST", "run"): run_now}))
    ctx.scope.add(stop.set)
    if _cfg("autostart", True):
        threading.Thread(target=loop, name="gah-scheduler", daemon=True).start()
