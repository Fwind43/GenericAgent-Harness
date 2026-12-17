import importlib.util
import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parents[1] / "ga_harness" / "plugins" / "scheduler" / "main.py"
spec = importlib.util.spec_from_file_location("gah_scheduler_main", HERE)
sched = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sched)


def test_cooldown_and_bad_repeat():
    assert sched.cooldown("daily") == timedelta(hours=20)
    assert sched.cooldown("every_2h") == timedelta(hours=2)
    assert sched.cooldown("every_30m") == timedelta(minutes=30)
    with pytest.raises(ValueError):
        sched.cooldown("every_xh")
    with pytest.raises(ValueError):
        sched.cooldown("hourly")


def test_last_report_picks_newest_exact_id():
    files = {"2026-12-01_0800_a.md", "2026-12-02_0800_a.md", "2026-12-03_0800_ab.md", "junk_a.md"}
    assert sched.last_report("a", files) == datetime(2026, 12, 2, 8, 0)
    assert sched.last_report("b", files) is None


def test_due_window_cooldown_weekday():
    task = {"schedule": "08:00", "repeat": "daily", "max_delay_hours": 2}
    thu = datetime(2026, 12, 3, 9, 0)
    assert sched.due(task, thu.replace(hour=7), None) == (False, "before schedule")
    assert sched.due(task, thu, None) == (True, "due")
    assert sched.due(task, thu.replace(hour=11), None) == (False, "past max_delay_hours")
    assert sched.due(task, thu, thu - timedelta(hours=1)) == (False, "cooldown")
    assert sched.due(task, thu, thu - timedelta(days=1))[0] is True
    sat = datetime(2026, 12, 5, 9, 0)
    assert sched.due({**task, "repeat": "weekday"}, sat, None) == (False, "weekend")


def test_weekly_no_drift_and_weekdays_filter(tmp_path, monkeypatch):
    # Issue #33: weekly without weekdays must wait 7 calendar days (never drift Mon -> Sun).
    weekly = {"schedule": "09:00", "repeat": "weekly", "max_delay_hours": 6}
    mon1 = datetime(2026, 12, 7, 9, 0)    # Monday
    sun1 = datetime(2026, 12, 13, 9, 0)   # 6 days later (Sunday) -> must NOT fire
    mon2 = datetime(2026, 12, 14, 9, 0)   # 7 days later (Monday) -> due
    assert sched.due(weekly, sun1, mon1) == (False, "cooldown")
    assert sched.due(weekly, mon2, mon1) == (True, "due")
    # Even if Monday #1 ran late (within max_delay_hours), Monday #2 at 09:00 is still due.
    mon1_late = datetime(2026, 12, 7, 14, 30)
    assert sched.due(weekly, sun1, mon1_late) == (False, "cooldown")
    assert sched.due(weekly, mon2, mon1_late) == (True, "due")

    # Explicit weekdays=[0] (Monday only)
    mon_only = {"schedule": "09:00", "repeat": "weekly", "weekdays": [0]}
    tue = datetime(2026, 12, 8, 9, 0)
    assert sched.due(mon_only, sun1, None) == (False, "wrong weekday")
    assert sched.due(mon_only, tue, None) == (False, "wrong weekday")
    assert sched.due(mon_only, mon1, None) == (True, "due")
    assert sched.due(mon_only, mon1.replace(hour=10), mon1) == (False, "cooldown")
    assert sched.due(mon_only, mon2, mon1) == (True, "due")

    # Multiple weekdays (including consecutive days [0, 1]) fire on both days
    mon_tue = {"schedule": "09:00", "repeat": "weekly", "weekdays": [0, 1]}
    assert sched.due(mon_tue, tue, mon1) == (True, "due")
    assert sched.due(mon_tue, datetime(2026, 12, 9, 9, 0), tue) == (False, "wrong weekday")

    # Monthly never double-fires in the same calendar month
    monthly = {"schedule": "09:00", "repeat": "monthly"}
    mar1 = datetime(2026, 3, 1, 9, 0)
    mar29 = datetime(2026, 3, 29, 9, 0)
    apr1 = datetime(2026, 4, 1, 9, 0)
    assert sched.due(monthly, mar29, mar1) == (False, "cooldown")
    assert sched.due(monthly, apr1, mar1) == (True, "due")

    # Validation via save route
    ctx, host, _, tasks = _setup(tmp_path, monkeypatch)
    save = host.routes[("POST", "save")]
    code, body = save({"body": {"id": "bad_wd", "task": {
        "schedule": "09:00", "repeat": "weekly", "weekdays": [7], "enabled": True, "prompt": "hi",
    }}})
    assert code == 400 and "weekdays" in body["error"]
    code, body = save({"body": {"id": "mon_job", "task": {
        "schedule": "09:00", "repeat": "weekly", "weekdays": [3, 0, 0], "enabled": True, "prompt": "hi",
    }}})
    assert code == 200 and body["ok"] is True
    saved = json.loads((tasks / "mon_job.json").read_text(encoding="utf-8"))
    assert saved["weekdays"] == [0, 3]


class _Scope:
    def __init__(self):
        self.items = []

    def add(self, item):
        self.items.append(item)
        return item


class _Ctx:
    def __init__(self, services):
        self.services, self.provided, self.scope = services, {}, _Scope()

    def get(self, name):
        return self.services.get(name)

    def provide(self, name, value):
        self.provided[name] = value
        return lambda: self.provided.pop(name, None)


class _Frontend:
    def __init__(self, code=200):
        self.code, self.calls = code, []

    def submit(self, text, *, session_id=None, source="user", **_):
        self.calls.append((text, session_id, source))
        return (self.code, {"run_id": "r1"} if self.code < 400 else {"error": "boom"})


class _Host:
    def __init__(self, frontend):
        self.frontend, self.routes = frontend, None

    def register(self, name, *, routes=None, **_):
        self.routes = routes
        return lambda: None


class _Sessions:
    def __init__(self):
        self.made = []

    def create(self, *, title=None, **_):
        sid = f"s{len(self.made) + 1}"
        self.made.append(title)
        return {"id": sid}

    def get(self, sid, light=False):
        return {"id": sid}


class _Runs:
    def active_for(self, sid):
        return None


def _setup(tmp_path, monkeypatch, code=200):
    monkeypatch.setattr(sched.paths, "home", lambda: tmp_path / "home")
    tasks = tmp_path / "sche_tasks"
    tasks.mkdir()
    (tasks / "t1.json").write_text(json.dumps(
        {"schedule": "08:00", "repeat": "daily", "enabled": True, "prompt": "do it"}), encoding="utf-8")
    (tasks / "off.json").write_text(json.dumps({"schedule": "08:00", "enabled": False}), encoding="utf-8")
    (tasks / "bad.json").write_text("{", encoding="utf-8")
    frontend = _Frontend(code)
    host = _Host(frontend)
    ctx = _Ctx({"web.host": host, "sessions": _Sessions(), "runs": _Runs()})
    sched.apply(ctx, {"tasks_dir": str(tasks), "autostart": False})
    return ctx, host, frontend, tasks


def test_tick_fires_once_and_records_state(tmp_path, monkeypatch):
    ctx, host, frontend, tasks = _setup(tmp_path, monkeypatch)
    tick = ctx.provided["scheduler.tick"]
    now = datetime(2026, 12, 3, 8, 5)
    assert tick(now) == ["t1"]
    text, sid, source = frontend.calls[0]
    assert sid == "s1" and source == "scheduler"
    assert "[定时任务] t1" in text and str(tasks / "done" / "2026-12-03_0805_t1.md") in text
    # no report written, but the trigger is remembered: no re-send on the next poll
    assert tick(now + timedelta(minutes=1)) == []
    code, body = host.routes[("GET", "")]({})
    rows = {r["id"]: r for r in body["tasks"]}
    # listing evaluates against the wall clock, so check the recorded trigger rather than "reason"
    assert rows["t1"]["state"]["last_trigger"] == now.timestamp() and rows["bad"]["error"]
    assert rows["off"]["enabled"] is False


def test_failed_start_is_recorded_and_not_retried(tmp_path, monkeypatch):
    ctx, host, frontend, _ = _setup(tmp_path, monkeypatch, code=500)
    tick = ctx.provided["scheduler.tick"]
    now = datetime(2026, 12, 3, 8, 5)
    assert tick(now) == []
    assert tick(now + timedelta(minutes=1)) == []
    assert len(frontend.calls) == 1
    code, body = host.routes[("GET", "")]({})
    assert {r["id"]: r for r in body["tasks"]}["t1"]["state"]["error"] == "boom"


def test_run_now_route(tmp_path, monkeypatch):
    ctx, host, frontend, _ = _setup(tmp_path, monkeypatch)
    run = host.routes[("POST", "run")]
    assert run({"body": {"id": "nope"}})[0] == 404
    assert run({"body": {"id": "bad"}})[0] == 400
    code, body = run({"body": {"id": "t1"}})
    assert code == 200 and body["manual"] is True and body["run_id"] == "r1"


def test_prompt_marks_harness_as_scheduler():
    text = sched.prompt_for("t1", {"prompt": "do it"}, "R.md")
    assert sched.HARNESS_NOTE in text and "reflect/scheduler.py" in sched.HARNESS_NOTE
    assert text.index("[报告路径] R.md") < text.index(sched.HARNESS_NOTE) < text.index("do it")
    assert text.endswith("完成后将执行报告写入 R.md。")


def test_no_ga_root_stays_idle_then_picks_folder_up(tmp_path, monkeypatch):
    monkeypatch.setattr(sched.paths, "home", lambda: tmp_path / "home")
    monkeypatch.delenv("GA_ROOT", raising=False)
    from ga_harness import launcher
    root = {"value": None}
    monkeypatch.setattr(launcher, "resolve_ga_root", lambda _=None: root["value"])
    frontend = _Frontend()
    host = _Host(frontend)
    ctx = _Ctx({"web.host": host, "sessions": _Sessions(), "runs": _Runs()})
    sched.apply(ctx, {"autostart": False})   # must not raise without a GenericAgent folder
    tick = ctx.provided["scheduler.tick"]
    assert tick(datetime(2026, 12, 3, 8, 5)) == []
    code, body = host.routes[("GET", "")]({})
    assert code == 200 and body["missing_root"] is True and body["tasks"] == []
    code, body = host.routes[("POST", "save")]({"body": {"id": "t1", "task": {}}})
    assert code == 409 and body["missing_root"] is True
    tasks = tmp_path / "ga" / "sche_tasks"
    tasks.mkdir(parents=True)
    (tasks / "t1.json").write_text(json.dumps(
        {"schedule": "08:00", "repeat": "daily", "enabled": True, "prompt": "do it"}), encoding="utf-8")
    root["value"] = str(tmp_path / "ga")
    assert tick(datetime(2026, 12, 3, 8, 5)) == ["t1"]
    code, body = host.routes[("GET", "")]({})
    assert body["tasks_dir"] == str(tasks) and "missing_root" not in body
