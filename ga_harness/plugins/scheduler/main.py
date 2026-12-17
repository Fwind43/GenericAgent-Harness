"""Scheduled tasks: run GenericAgent's ``sche_tasks/*.json`` inside the harness.

Task files keep GA's own format (see GA ``memory/scheduled_task_sop.md``)::

    {"schedule": "08:00", "repeat": "daily", "enabled": true,
     "prompt": "...", "max_delay_hours": 6}

``repeat``: daily | weekday | weekly | monthly | once | every_Nh | every_Nm | every_Nd.
Optional harness-only keys: ``session`` ("new" = fresh chat per run, "reuse" = keep
one chat per task; default from the plugin setting), ``autopilot`` (true/false: switch
the chat to Autopilot before the run starts, so the agent keeps going until it calls
``autopilot_finish``; default from the plugin setting, on), ``model`` / ``model_key``
(the chat's model, by name and mykey.py key; empty keeps the default model) and
``effort`` (low | medium | high | xhigh | max; empty keeps the model's own setting), and
``title``.

The prompt sent to the agent matches GA's ``reflect/scheduler.py`` (including the
``sche_tasks/done/<ts>_<id>.md`` report path), so GA's SOP keeps working. Unlike GA,
which only learns that a task ran when the report file appears, every trigger is
also recorded in a harness-side state file, so a run that fails before writing its
report waits for the next cooldown instead of being re-sent every poll.

Routes (under ``/api/p/scheduler/``): ``GET`` lists tasks with their live run state,
``GET history?id=`` the recorded triggers, ``GET output?id=[&session_id=]`` the newest
assistant message of a task's chat (live while it runs), ``GET report?path=`` a report
file from ``done/``, ``GET models`` the selectable models and efforts; ``POST run`` / ``save`` / ``delete`` with ``{"id": ...}`` start a task
now, create or edit a task file, or move it to ``sche_tasks/.trash``. The management page
is ``client.js`` (source in ``src/``).
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
from datetime import datetime, timedelta
from pathlib import Path

from ga_harness import paths
from ga_harness.sessions import EFFORTS

log = logging.getLogger("ga_harness.scheduler")
OPTIONAL = ("session", "autopilot", "model", "model_key", "effort", "weekdays")   # empty -> dropped on save
SOURCE = "scheduler"
DEFAULT_MAX_DELAY = 6
STAMP = "%Y-%m-%d_%H%M"
HERE = Path(__file__).resolve().parent
HISTORY_LIMIT = 50
REPORT_LIMIT = 256 * 1024
TASK_ID = re.compile(r"^[\w\-\u4e00-\u9fff][\w.\-\u4e00-\u9fff]{0,79}$")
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


def parse_weekdays(raw):
    """Validate optional ``weekdays`` (list of 0..6, 0=Monday matching datetime.weekday())."""
    if raw is None or raw == []:
        return None
    if not isinstance(raw, list):
        raise ValueError("weekdays must be a list of integers 0-6 (0=Monday, 6=Sunday)")
    days = []
    for item in raw:
        if isinstance(item, bool) or not isinstance(item, int) or not (0 <= item <= 6):
            raise ValueError("weekdays must contain integers 0-6 (0=Monday, 6=Sunday)")
        if item not in days:
            days.append(item)
    return sorted(days)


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
    weekdays = parse_weekdays(task.get("weekdays"))
    if weekdays is not None:
        if now.weekday() not in weekdays:
            return False, "wrong weekday"
    elif repeat == "weekday" and now.weekday() >= 5:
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
    if last:
        if weekdays is not None and repeat in ("daily", "weekday", "weekly", "monthly"):
            if last.date() == now.date() or now - last < timedelta(hours=20):
                return False, "cooldown"
        elif repeat == "weekly":
            if (now.date() - last.date()).days < 7 or now - last < gap:
                return False, "cooldown"
        elif repeat == "monthly":
            if (now.year, now.month) == (last.year, last.month) or now - last < gap:
                return False, "cooldown"
        elif now - last < gap:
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


NO_ROOT = ("no GenericAgent folder yet: set the GenericAgent folder in settings "
           "(or the scheduler's tasks_dir) to use scheduled tasks")


def _resolve_dir(config):
    """Tasks folder, or None while no GenericAgent folder is known (fresh desktop install)."""
    if config.get("tasks_dir"):
        return Path(config["tasks_dir"]).expanduser()
    root = config.get("ga_root") or os.environ.get("GA_ROOT")
    if not root:
        from ga_harness import launcher
        root = launcher.resolve_ga_root(None)
    if not root:
        return None
    return Path(root) / "sche_tasks"


def apply(ctx, config):
    host, sessions, runs = ctx.get("web.host"), ctx.get("sessions"), ctx.get("runs")
    lock = threading.RLock()
    stop = threading.Event()
    tasks_dir = done_dir = state = None

    def _ready():
        """Resolve the tasks folder on first use. Without a GenericAgent folder the plugin
        stays loaded but idle, and picks the folder up once one is configured."""
        nonlocal tasks_dir, done_dir, state
        with lock:
            if tasks_dir is None:
                found = _resolve_dir(config)
                if found is None:
                    return False
                state = State(paths.home() / "scheduler" / f"{paths.ga_key(str(found))}.json")
                tasks_dir, done_dir = found, found / "done"
                log.info("scheduler: tasks folder %s", tasks_dir)
            return True

    if not _ready():
        log.warning("scheduler: %s; idle until then", NO_ROOT)

    def _cfg(name, default):
        value = config.get(name, default)
        return default if value is None else value

    def _mode(task):
        return task.get("session") or _cfg("session_mode", "new")

    def _autopilot(task):
        value = task.get("autopilot")
        return value if isinstance(value, bool) else bool(_cfg("autopilot", True))

    def _set_autopilot(tid, task, sid):
        """Switch the chat's Autopilot before the run starts (the first turn then already
        runs as Autopilot). An explicit ``"autopilot": false`` also turns a reused chat off."""
        want = _autopilot(task)
        if not want and task.get("autopilot") is not False:
            return False
        mode = ctx.get("conductor.mode")   # looked up per run: conductor may load later or be off
        if mode is None:
            if want:
                log.info("scheduler: %s: conductor plugin not loaded; running without autopilot", tid)
            return False
        try:
            if want or mode.active(sid):
                return bool(mode.set_active(sid, want))
            return False
        except Exception as error:
            log.warning("scheduler: %s: could not set autopilot: %s", tid, error)
            return False

    def _default_model():
        """Plugin-level default model (a mykey.py key); "" follows the current model."""
        return str(_cfg("model", "") or "").strip()

    def _default_effort():
        value = str(_cfg("effort", "") or "").strip()
        return value if value in EFFORTS else ""

    def _set_model(tid, task, sid):
        """Store the task's model / effort on the chat before the run starts (the run
        loads them from the chat state, like a /model or /effort choice)."""
        values = {}
        if task.get("model") or task.get("model_key"):
            values.update(model=task.get("model") or None, model_key=task.get("model_key") or None)
        elif _default_model():
            values.update(model=None, model_key=_default_model())
        effort = task.get("effort") or _default_effort()
        if effort:
            values["effort"] = effort
        if not values:
            return
        try:
            sessions.remember_for(sid, **values)
        except Exception as error:
            log.warning("scheduler: %s: could not set model/effort: %s", tid, error)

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
            entry = {"at": now.timestamp(), "manual": manual, "report": report}
            try:
                done_dir.mkdir(parents=True, exist_ok=True)
                sid = _session(tid, task)
                info["session_id"] = sid
                _set_model(tid, task, sid)
                entry["autopilot"] = _set_autopilot(tid, task, sid)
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
                entry.update(session_id=info.get("session_id"), run_id=info.get("run_id"), error=info.get("error"))
                history = info.setdefault("history", [])
                history.append(entry)
                del history[:-HISTORY_LIMIT]
                state.save()
            return _public(info)

    def tick(now=None):
        """Trigger every due task once; returns the ids started."""
        if not _cfg("enabled", True) or not _ready():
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

    def _public(info):
        return {k: v for k, v in info.items() if k != "history"}

    def _run(rid):
        """Status of a run in the run store, or None when unknown."""
        if runs is None or not rid:
            return None
        try:
            row = runs.get(rid)
        except Exception:
            return None
        return {k: row.get(k) for k in ("id", "status", "error", "created", "updated", "finished") if k in row}

    def _active(sid):
        if runs is None or not sid:
            return None
        try:
            return runs.active_for(sid)
        except Exception:
            return None

    def _query(request, name):
        value = (request.get("query") or {}).get(name)
        if isinstance(value, list):
            value = value[0] if value else None
        return value if isinstance(value, str) and value else None

    def _task_file(tid):
        if not isinstance(tid, str) or not TASK_ID.match(tid) or tid in (".", ".."):
            raise ValueError("task id may only use letters, digits, Chinese, _ - . (max 80)")
        return tasks_dir / f"{tid}.json"

    def _set_aside(path, folder):
        """Move ``path`` into ``tasks_dir/<folder>`` under a timestamped name."""
        target_dir = tasks_dir / folder
        target_dir.mkdir(parents=True, exist_ok=True)
        target = target_dir / f"{path.stem}_{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}.json"
        os.replace(path, target)
        return target

    def _validate(task):
        if not isinstance(task, dict):
            raise ValueError("task must be an object")
        if not isinstance(task.get("prompt"), str) or not task["prompt"].strip():
            raise ValueError("prompt is required")
        parse_schedule(task.get("schedule", "00:00"))
        cooldown(task.get("repeat", "daily"))
        weekdays = parse_weekdays(task.get("weekdays"))
        if not isinstance(task.get("enabled", False), bool):
            raise ValueError("enabled must be true or false")
        if task.get("session") not in (None, "", "new", "reuse"):
            raise ValueError("session must be new or reuse")
        if task.get("autopilot") not in (None, "") and not isinstance(task["autopilot"], bool):
            raise ValueError("autopilot must be true or false")
        for name in ("model", "model_key"):
            if task.get(name) not in (None, "") and not isinstance(task[name], str):
                raise ValueError(f"{name} must be a string")
        if task.get("effort") not in (None, "") and task["effort"] not in EFFORTS:
            raise ValueError("effort must be one of " + ", ".join(EFFORTS))
        delay = task.get("max_delay_hours")
        if delay is not None and (isinstance(delay, bool) or not isinstance(delay, (int, float)) or delay < 0):
            raise ValueError("max_delay_hours must be a non-negative number")
        cleaned = {k: v for k, v in task.items() if not (k in OPTIONAL and v in (None, "", []))}
        if weekdays is not None:
            cleaned["weekdays"] = weekdays
        return cleaned

    def listing(request):
        if not _ready():
            return 200, {"tasks_dir": "", "enabled": bool(_cfg("enabled", True)), "tasks": [],
                         "missing_root": True, "error": NO_ROOT}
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
            info = state.task(tid) if state.has(tid) else None
            row["state"] = _public(info) if info else None
            if info:
                row["run"] = _run(info.get("run_id"))
                row["runs"] = len(info.get("history") or [])
            row["running"] = bool(_active((info or {}).get("session_id")))
            if not task.get("error"):
                row["task"] = task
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

    def history(request):
        tid = _query(request, "id")
        if not tid or not state.has(tid):
            return 200, {"id": tid, "history": []}
        with lock:
            entries = [dict(e) for e in state.task(tid).get("history") or []]
        for entry in entries:
            entry["run"] = _run(entry.get("run_id"))
            report = entry.get("report")
            entry["report_exists"] = bool(report) and Path(report).is_file()
        entries.reverse()
        return 200, {"id": tid, "history": entries}

    def output(request):
        tid = _query(request, "id")
        info = state.task(tid) if tid and state.has(tid) else None
        if info is None:
            return 404, {"error": "task has not run yet"}
        known = {info.get("session_id")} | {e.get("session_id") for e in info.get("history") or []}
        sid = _query(request, "session_id") or info.get("session_id")
        if not sid or sid not in known:
            return 404, {"error": "session does not belong to this task"}
        live = runs.live_snapshot(sid) if runs is not None else None
        if live:
            messages, running, rid = live.get("messages") or [], True, live.get("run_id")
        else:
            try:
                messages = (sessions.get(sid, tail=4) or {}).get("messages") or []
            except ValueError:
                return 404, {"error": "chat was deleted"}
            active = _active(sid)
            running, rid = bool(active), (active or {}).get("id")
        message = next((m for m in reversed(messages) if isinstance(m, dict) and m.get("role") == "assistant"), None)
        return 200, {"id": tid, "session_id": sid, "running": running, "run_id": rid, "message": message}

    def report(request):
        path = _query(request, "path")
        try:
            target = Path(path or "").resolve()
            inside = target.parent == done_dir.resolve() and target.suffix == ".md"
        except Exception:
            inside = False
        if not inside:
            return 400, {"error": "not a report in sche_tasks/done"}
        if not target.is_file():
            return 404, {"error": "report has not been written"}
        data = target.read_bytes()
        return 200, {"path": str(target), "text": data[:REPORT_LIMIT].decode("utf-8", "replace"),
                     "truncated": len(data) > REPORT_LIMIT}

    def save(request):
        body = request.get("body") or {}
        try:
            path = _task_file(body.get("id"))
            task = _validate(body.get("task"))
            original = body.get("original")
            old = _task_file(original) if original else None
        except ValueError as error:
            return 400, {"error": str(error)}
        tid = path.stem
        with lock:
            if old is not None and old != path:
                if path.exists():
                    return 409, {"error": f"task {tid} already exists"}
                if not old.exists():
                    return 404, {"error": f"task {original} not found"}
            elif old is None and path.exists():
                return 409, {"error": f"task {tid} already exists"}
            elif old is not None and not path.exists():
                return 404, {"error": f"task {tid} not found"}
            tasks_dir.mkdir(parents=True, exist_ok=True)
            if old == path and path.exists():
                _set_aside(path, ".backup")
            tmp = path.with_name(f".{tid}.json.tmp")
            tmp.write_text(json.dumps(task, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            os.replace(tmp, path)
            if old is not None and old != path:
                _set_aside(old, ".backup")
                moved = state.data["tasks"].pop(old.stem, None)
                if moved is not None:
                    state.data["tasks"][tid] = moved
                    state.save()
        log.info("scheduler: saved task %s", tid)
        return 200, {"ok": True, "id": tid}

    def delete(request):
        try:
            path = _task_file((request.get("body") or {}).get("id"))
        except ValueError as error:
            return 400, {"error": str(error)}
        with lock:
            if not path.exists():
                return 404, {"error": "no such task"}
            info = state.task(path.stem) if state.has(path.stem) else {}
            if _active(info.get("session_id")):
                return 409, {"error": "task is running"}
            moved = _set_aside(path, ".trash")
        log.info("scheduler: deleted task %s -> %s", path.stem, moved)
        return 200, {"ok": True, "trash": str(moved)}

    def models(request):
        """The models a task can pick (the same catalog as the chat's model picker)."""
        service = ctx.get("models")
        catalog = {"items": [], "current": None}
        if service is not None and hasattr(service, "catalog"):
            try:
                catalog = service.catalog()
            except Exception as error:
                log.warning("scheduler: model catalog failed: %s", error)
        rows = catalog.get("items") or []
        items = [{k: m.get(k) for k in ("key", "name", "model", "provider")} for m in rows]
        current = next((m for m in rows if m.get("id") == catalog.get("current")), None)
        return 200, {"items": items, "current": catalog.get("current"),
                     "current_name": (current or {}).get("name") or None,
                     "default_model": _default_model() or None, "default_effort": _default_effort() or None,
                     "efforts": list(EFFORTS)}

    def defaults(request):
        """Set the plugin-level default model / effort from the scheduler page.

        Unlike a plugin-settings save this does not remount the plugin (which a
        running task would block): the live config is updated in place and the
        values are written to the saved plugin settings."""
        body = request.get("body") or {}
        model = str(body.get("model") or "").strip()
        effort = str(body.get("effort") or "").strip()
        if effort and effort not in EFFORTS:
            return 400, {"error": "effort must be one of " + ", ".join(EFFORTS)}
        if model and model != str(config.get("model") or ""):
            service = ctx.get("models")
            try:
                keys = {m.get("key") for m in (service.catalog().get("items") or []) if m.get("key")}
            except Exception:
                keys = set()
            if model not in keys:
                return 400, {"error": f"unknown model: {model}"}
        values = {"model": model, "effort": effort}
        manager = ctx.get("plugin.manager")
        if manager is not None and hasattr(manager, "update_config"):
            try:
                manager.update_config("scheduler", values)
            except (ValueError, RuntimeError) as error:
                return 409 if isinstance(error, RuntimeError) else 400, {"error": str(error)}
        config.update(values)
        return 200, {"ok": True, "default_model": model or None, "default_effort": effort or None,
                     "persisted": manager is not None}

    ctx.scope.add(ctx.provide("scheduler.tick", tick))
    def _needs_dir(route):
        def guarded(request):
            return route(request) if _ready() else (409, {"error": NO_ROOT, "missing_root": True})
        return guarded

    routes = {("GET", ""): listing, ("POST", "run"): _needs_dir(run_now), ("GET", "history"): _needs_dir(history),
              ("GET", "output"): _needs_dir(output), ("GET", "report"): _needs_dir(report),
              ("POST", "save"): _needs_dir(save), ("GET", "models"): models,
              ("POST", "delete"): _needs_dir(delete), ("POST", "defaults"): defaults}
    ctx.scope.add(host.register("scheduler", script=HERE / "client.js", style=HERE / "client.css",
                                order=47, routes=routes))
    ctx.scope.add(stop.set)
    if _cfg("autostart", True):
        threading.Thread(target=loop, name="gah-scheduler", daemon=True).start()
