"""Regression tests for global-manager non-blocking delegation and standalone delivery."""
import importlib
import time

from ga_harness.kernel import Context


class _FakeTools:
    def __init__(self, names):
        self._names = list(names)
        self.disabled = []
        self.registered = []

    def names(self):
        return list(self._names)

    def disable(self, name):
        self.disabled.append(name)
        return lambda: None

    def register(self, schema, handler):
        self.registered.append(schema["function"]["name"])
        return lambda: None


class _FakeWorkerHost:
    def __init__(self, role):
        self.role = role
        self.calls = []

    def call(self, service, body, timeout=30.0):
        self.calls.append((service, body))
        if body.get("op") == "role":
            return self.role
        return {}


def test_manager_worker_disables_blocking_tools_and_runs_setup_before_prompt():
    gmw = importlib.import_module("ga_harness.plugins.global-manager-worker.main")
    ctx = Context()
    tools = _FakeTools([
        "code_run", "antigravity_task", "file_read", "file_write", "web_scan",
        "grok_search", "ask_user", "no_tool", "update_working_checkpoint",
    ])
    host = _FakeWorkerHost({
        "manager": True, "notice": False, "commission": None,
        "memory_policy": "[policy]", "memory_index": {"entries": []},
    })
    ctx.provide("run.host", host)
    ctx.provide("ga.tools", tools)

    seen_disabled_in_downstream = []

    def downstream_prompt(value, nxt):
        seen_disabled_in_downstream.extend(tools.disabled)
        return nxt(value) + "BASE"

    gmw.apply(ctx, {})
    ctx.on("ga.system_prompt", downstream_prompt)
    prompt = ctx.waterfall("ga.system_prompt", "")

    for blocking in ("code_run", "antigravity_task", "file_read", "file_write", "web_scan", "grok_search"):
        assert blocking in tools.disabled
    for kept in ("ask_user", "no_tool", "update_working_checkpoint"):
        assert kept not in tools.disabled
    assert "manager_assign" in tools.registered
    assert "manager_report" not in tools.registered
    # setup() must have disabled blocking tools before downstream prompt hooks ran.
    assert "code_run" in seen_disabled_in_downstream
    assert "manager_assign" in prompt
    assert "non-blocking" in prompt


def test_notice_worker_disables_all_tools_including_ask_user():
    gmw = importlib.import_module("ga_harness.plugins.global-manager-worker.main")
    ctx = Context()
    tools = _FakeTools(["code_run", "ask_user", "no_tool"])
    ctx.provide("run.host", _FakeWorkerHost({"manager": True, "notice": True, "commission": None}))
    ctx.provide("ga.tools", tools)
    gmw.apply(ctx, {})
    ctx.waterfall("ga.agent_before", {})

    assert set(tools.disabled) == {"code_run", "ask_user", "no_tool"}
    assert tools.registered == ["manager_projects", "manager_board"]


def test_commission_worker_keeps_full_execution_toolset():
    gmw = importlib.import_module("ga_harness.plugins.global-manager-worker.main")
    ctx = Context()
    tools = _FakeTools(["code_run", "antigravity_task", "grok_search", "ask_user"])
    ctx.provide("run.host", _FakeWorkerHost({"manager": False, "notice": False, "commission": "c1"}))
    ctx.provide("ga.tools", tools)
    gmw.apply(ctx, {})
    ctx.waterfall("ga.agent_before", {})

    assert tools.disabled == []
    assert tools.registered == ["manager_report"]


class _FakeSessions:
    def __init__(self, path):
        self.path = path
        self.data = {}

    def create(self, title="", project_id="", select=False):
        sid = f"s{len(self.data) + 1}"
        self.data[sid] = {"id": sid, "title": title, "project_id": project_id, "messages": []}
        return self.data[sid]

    def get(self, sid, light=False, tail=None):
        if sid not in self.data:
            raise ValueError("missing")
        return self.data[sid]


class _FakeRuns:
    def __init__(self):
        self.records = {}
        self.rpcs = {}
        self.started = []

    def register_rpc(self, name, fn):
        self.rpcs[name] = fn
        return lambda: None

    def register_worker_plugin(self, name):
        return lambda: None

    def start(self, prompt, *, session_id, source, request_id=None):
        rid = f"r{len(self.records) + 1}"
        rec = {"id": rid, "session_id": session_id, "source": source, "status": "running", "error": None}
        self.records[rid] = rec
        self.started.append((rid, session_id, source, prompt))
        return rec

    def get(self, rid):
        return self.records[rid]


class _FakeWebHost:
    def __init__(self):
        self.routes = {}
        self.emitted = []

    def emit(self, source, kind):
        self.emitted.append((source, kind))

    def register(self, source, **kw):
        self.routes = kw.get("routes") or {}
        return lambda: None


class _FakeProjects:
    def __init__(self, items=()):
        self._items = list(items)

    def projects(self):
        return list(self._items)


class _FakeMode:
    def __init__(self):
        self.on = set()

    def enabled(self, sid):
        return sid in self.on

    def toggle(self, sid, flag):
        if flag:
            self.on.add(sid)
        else:
            self.on.discard(sid)


def _mount_manager(tmp_path, projects=()):
    gm = importlib.import_module("ga_harness.plugins.global-manager.main")
    ctx = Context()
    sessions = _FakeSessions(tmp_path / "sessions.sqlite3")
    runs = _FakeRuns()
    host = _FakeWebHost()
    mode = _FakeMode()
    ctx.provide("sessions", sessions)
    ctx.provide("runs", runs)
    ctx.provide("workspaces", _FakeProjects(projects))
    ctx.provide("conductor.mode", mode)
    ctx.provide("web.host", host)
    gm.apply(ctx, {})
    _, opened = host.routes[("POST", "open")]({})
    msid = opened["session_id"]
    runs.records["rmgr"] = {"id": "rmgr", "session_id": msid, "source": "user", "status": "running"}
    return ctx, sessions, runs, host, mode, msid


def _wait_for(predicate, timeout=1.5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


class _Call:
    def __init__(self, session_id, run_id="rmgr"):
        self.session_id = session_id
        self.run_id = run_id


def test_standalone_commission_auto_delivers_reply_via_run_finished(tmp_path):
    ctx, sessions, runs, host, _, msid = _mount_manager(tmp_path)
    try:
        item = runs.rpcs["global-manager"](
            {"op": "assign", "title": "查北京天气", "goal": "查询北京今日实时天气"},
            _Call(msid),
        )
        assert _wait_for(lambda: any(s[1] == item["session_id"] for s in runs.started))
        child_rid = [s[0] for s in runs.started if s[1] == item["session_id"]][0]

        sessions.data[item["session_id"]]["messages"] = [
            {"role": "user", "text": "查询北京今日实时天气", "run_id": child_rid},
            {"role": "assistant", "status": "done", "run_id": child_rid,
             "turns": [{"turn": 1, "status": "done", "reply": "北京今天阴，5.3°C", "tools": []}]},
        ]
        runs.records[child_rid]["status"] = "done"
        t0 = time.monotonic()
        ctx.emit("run.finished", {"session_id": item["session_id"], "run_id": child_rid, "status": "done"})

        assert _wait_for(lambda: any(s[1] == msid for s in runs.started), timeout=1.0)
        elapsed = time.monotonic() - t0
        assert elapsed < 1.0  # woken immediately by run.finished instead of 2s polling delay
        _, board = host.routes[("GET", "board")]({})
        assert board["items"][0]["status"] == "reported"
        assert "5.3°C" in board["items"][0]["summary"]
        notice = [s for s in runs.started if s[1] == msid][-1]
        assert "5.3°C" in notice[3]
    finally:
        ctx.scope.dispose()


def test_standalone_commission_auto_delivers_ask_user_as_waiting(tmp_path):
    ctx, sessions, runs, host, _, msid = _mount_manager(tmp_path)
    try:
        item = runs.rpcs["global-manager"](
            {"op": "assign", "title": "查天气", "goal": "查用户所在城市天气"},
            _Call(msid),
        )
        assert _wait_for(lambda: any(s[1] == item["session_id"] for s in runs.started))
        child_rid = [s[0] for s in runs.started if s[1] == item["session_id"]][0]

        sessions.data[item["session_id"]]["messages"] = [
            {"role": "assistant", "status": "done", "run_id": child_rid,
             "turns": [{"turn": 1, "status": "done", "reply": "",
                        "tools": [{"name": "ask_user", "status": "done", "ok": True,
                                   "args": {"question": "你想查哪个城市的天气？"}}]}]},
        ]
        runs.records[child_rid]["status"] = "done"
        ctx.emit("run.finished", {"session_id": item["session_id"], "run_id": child_rid, "status": "done"})

        assert _wait_for(lambda: any(s[1] == msid for s in runs.started), timeout=1.0)
        _, board = host.routes[("GET", "board")]({})
        assert board["items"][0]["status"] == "waiting"
        assert "哪个城市" in board["items"][0]["summary"]
    finally:
        ctx.scope.dispose()


def test_standalone_commission_empty_reply_reports_failure(tmp_path):
    ctx, sessions, runs, host, _, msid = _mount_manager(tmp_path)
    try:
        item = runs.rpcs["global-manager"](
            {"op": "assign", "title": "空返回任务", "goal": "测试空返回"},
            _Call(msid),
        )
        assert _wait_for(lambda: any(s[1] == item["session_id"] for s in runs.started))
        child_rid = [s[0] for s in runs.started if s[1] == item["session_id"]][0]

        sessions.data[item["session_id"]]["messages"] = [
            {"role": "assistant", "status": "done", "run_id": child_rid,
             "turns": [{"turn": 1, "status": "done", "reply": "", "tools": []}]},
        ]
        runs.records[child_rid]["status"] = "done"
        ctx.emit("run.finished", {"session_id": item["session_id"], "run_id": child_rid, "status": "done"})

        assert _wait_for(lambda: any(s[1] == msid for s in runs.started), timeout=1.0)
        _, board = host.routes[("GET", "board")]({})
        assert board["items"][0]["status"] == "failed"
    finally:
        ctx.scope.dispose()


def test_project_conductor_commission_stays_awaiting_report(tmp_path):
    ctx, sessions, runs, host, _, msid = _mount_manager(
        tmp_path, projects=[{"id": "p1", "name": "Demo"}],
    )
    try:
        item = runs.rpcs["global-manager"](
            {"op": "assign", "project_id": "p1", "title": "修 bug", "goal": "修复登录问题"},
            _Call(msid),
        )
        assert _wait_for(lambda: any(s[1] == item["session_id"] for s in runs.started))
        child_rid = [s[0] for s in runs.started if s[1] == item["session_id"]][0]

        sessions.data[item["session_id"]]["messages"] = [
            {"role": "assistant", "status": "done", "run_id": child_rid,
             "turns": [{"turn": 1, "status": "done", "reply": "已派给子任务", "tools": []}]},
        ]
        runs.records[child_rid]["status"] = "done"
        ctx.emit("run.finished", {"session_id": item["session_id"], "run_id": child_rid, "status": "done"})

        assert _wait_for(lambda: host.routes[("GET", "board")]({})[1]["items"][0]["status"] == "awaiting_report")
        assert [s for s in runs.started if s[1] == msid] == []
    finally:
        ctx.scope.dispose()


def test_explicit_manager_report_not_duplicated_on_finish(tmp_path):
    ctx, sessions, runs, host, _, msid = _mount_manager(tmp_path)
    try:
        item = runs.rpcs["global-manager"](
            {"op": "assign", "title": "显式汇报", "goal": "查状态"},
            _Call(msid),
        )
        assert _wait_for(lambda: any(s[1] == item["session_id"] for s in runs.started))
        child_rid = [s[0] for s in runs.started if s[1] == item["session_id"]][0]

        runs.rpcs["global-manager"](
            {"op": "report", "status": "reported", "summary": "显式报告结果"},
            _Call(item["session_id"], child_rid),
        )
        assert _wait_for(lambda: len([s for s in runs.started if s[1] == msid]) == 1)
        runs.records[child_rid]["status"] = "done"
        ctx.emit("run.finished", {"session_id": item["session_id"], "run_id": child_rid, "status": "done"})
        time.sleep(0.15)
        assert len([s for s in runs.started if s[1] == msid]) == 1
    finally:
        ctx.scope.dispose()


def test_board_splits_driven_sessions_by_whether_they_need_the_user(tmp_path):
    ctx, sessions, runs, host, _, msid = _mount_manager(tmp_path)
    try:
        asking = sessions.create(title="Asking", select=False)["id"]
        working = sessions.create(title="Working", select=False)["id"]
        ctx.provide("conductor.attention", lambda: [
            {"source": "conductor", "session_id": working, "needs_user": False, "kind": "active"},
            {"source": "conductor", "session_id": asking, "needs_user": True, "kind": "ask"},
            {"source": "conductor", "session_id": msid, "needs_user": True, "kind": "blocked"},
            {"source": "conductor", "session_id": "deleted", "needs_user": True, "kind": "blocked"},
        ])
        _, board = host.routes[("GET", "board")]({})
        assert [(r["title"], r["needs_user"]) for r in board["attention"]] == [("Asking", True), ("Working", False)]
    finally:
        ctx.scope.dispose()


def test_board_survives_without_optional_attention_providers(tmp_path):
    ctx, _, _, host, _, _ = _mount_manager(tmp_path)
    try:
        _, board = host.routes[("GET", "board")]({})
        assert board["attention"] == []
    finally:
        ctx.scope.dispose()
