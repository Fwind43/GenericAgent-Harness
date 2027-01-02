"""Conductor delivery and durable handoff contracts (no live model required)."""
import importlib
import json

import pytest


@pytest.fixture
def conductor():
    return importlib.import_module("ga_harness.plugins.conductor.main")


def message(reply="Final delivery", *, status="done", tools=None):
    return {
        "status": "done", "content": "Raw tool transcript must not become the result",
        "turns": [
            {"status": "done", "reply": "Earlier plan", "tools": []},
            {"status": status, "reply": reply, "tools": tools or []},
        ],
    }


def test_delivery_uses_only_last_structured_reply(conductor):
    result = conductor._message_result(message("  Evidence and remaining risks  "))
    assert result == {
        "result": "Evidence and remaining risks",
        "result_complete": True, "result_source": "final_turn",
    }
    assert conductor._message_text(message()) == "Final delivery"


@pytest.mark.parametrize("value", [
    None, "raw transcript", {"content": "raw transcript"}, {"turns": []},
    {"turns": [None]}, message(""), message("   "),
    message("Still executing", tools=[{"name": "file_read"}]),
    message("Still executing", tools=[{"name": "no_tool"}, {"name": "code_run"}]),
])
def test_missing_delivery_never_falls_back_to_transcript_or_plan(conductor, value):
    assert conductor._message_result(value) == {
        "result": "", "result_complete": False, "result_source": "missing_final",
    }


def test_no_tool_final_reply_is_a_delivery(conductor):
    result = conductor._message_result(message(tools=[{"name": "no_tool"}]))
    assert result["result_complete"] is True
    assert result["result"] == "Final delivery"


@pytest.mark.parametrize("turn_status,message_status", [
    ("running", "done"), ("error", "done"), ("done", "aborted"),
])
def test_partial_delivery_is_explicit(conductor, turn_status, message_status):
    value = message("Partial evidence", status=turn_status)
    value["status"] = message_status
    result = conductor._message_result(value)
    assert result["result"] == "Partial evidence"
    assert result["result_complete"] is False
    assert result["result_source"] == "partial_turn"


def test_clipped_delivery_keeps_tail_evidence(conductor):
    text = "H" * 80 + "M" * 100 + "EVIDENCE: verified; RISK: untested"
    preview = conductor._clip(text, 60)
    assert preview.startswith(text[:40])
    assert preview.endswith(text[-20:])
    assert "chars omitted; use conductor_inspect" in preview
    assert conductor._clip("short", 60) == "short"
    assert conductor._clip("X" * 60, 60) == "X" * 60


def test_checkpoint_and_delivery_survive_store_reload(conductor, tmp_path):
    path = tmp_path / "conductor.json"
    store = conductor.Store(path)
    plan = {
        "stage": 3, "goal": "Deliver a verified change", "next_step": "Review evidence",
        "status": "waiting_external", "reason": "Waiting for the build monitor",
        "history": [{"stage": 2, "handoff": "Implementation complete", "finished": 123}],
    }
    store.data["progress"]["parent"] = plan
    store.data["tasks"]["task"] = {
        "status": "done", "stage": 2, "result": "Delivery with evidence",
        "result_complete": True, "result_source": "final_turn",
    }
    store.save()
    loaded = conductor.Store(path)
    assert loaded.data["progress"]["parent"] == plan
    assert loaded.data["tasks"]["task"] == store.data["tasks"]["task"]
    loaded.save()
    assert conductor.Store(path).data == loaded.data


def test_legacy_results_are_not_mistaken_for_final_deliveries(conductor, tmp_path):
    path = tmp_path / "conductor.json"
    path.write_text(json.dumps({"tasks": {
        "old": {"status": "done", "result": "raw historical tool output"},
        "running": {"status": "running", "result": "unfinished transcript"},
    }}), encoding="utf-8")
    store = conductor.Store(path)
    for task in store.data["tasks"].values():
        assert task["result"] == ""
        assert task["result_complete"] is False
        assert task["result_source"] == "legacy_unavailable"
    assert store.data["tasks"]["running"]["status"] == "interrupted"
    assert store.data["tasks"]["running"]["finished"] > 0
    assert store.data["progress"] == {}


def _reflections_module():
    """Load the split-out conductor-reflect plugin's Reflections (hyphenated dir)."""
    import importlib.util
    import sys
    from pathlib import Path

    name = "test_conductor_reflections_mod"
    if name not in sys.modules:
        path = Path(__file__).resolve().parents[1] / "ga_harness" / "plugins" / "conductor-reflect" / "reflections.py"
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return sys.modules[name]


@pytest.fixture
def harness(conductor, tmp_path, monkeypatch):
    """Wire the real RPC/events to inert services; never start timers or workers."""
    from types import SimpleNamespace
    from ga_harness.kernel.events import EventBus

    store = conductor.Store(tmp_path / "conductor.json")
    store.data["enabled"]["parent"] = True
    store.data["active"]["parent"] = True
    monkeypatch.setattr(conductor, "Store", lambda path: store)
    timers, services, cleanup = [], {}, []
    events = EventBus()
    callbacks = {"web.snapshot": lambda data: events.waterfall("web.snapshot", data),
                 "run.finished": lambda event: events.serial("run.finished", event)}

    def on(name, callback):
        off = events.on(name, callback)
        cleanup.append(off)
        return off

    class Timer:
        def __init__(self, delay, callback, args=(), kwargs=None):
            self.delay, self.callback = delay, callback
            self.args, self.kwargs = args, kwargs or {}

        def start(self):
            timers.append(self)

        def cancel(self):
            self.cancelled = True

    monkeypatch.setattr(conductor.threading, "Timer", Timer)

    def register_rpc(name, callback):
        services[name] = callback
        return lambda: None

    routes = {}

    def register_web(name, **kwargs):
        routes.update(kwargs["routes"])
        return lambda: None

    def post(name, **body):
        return routes["POST", name]({"body": body})

    services.update({
        "web.host": SimpleNamespace(
            frontend=SimpleNamespace(snapshot=lambda: {}, broadcast=lambda *args: None),
            register=register_web,
        ),
        "runs": SimpleNamespace(
            register_rpc=register_rpc,
            register_worker_plugin=lambda name: lambda: None,
            active_for=lambda sid: None,
        ),
        "sessions": SimpleNamespace(path=tmp_path / "sessions.json", get=lambda sid: {"messages": []},
                                    listing=lambda: [{"id": "parent"}, {"id": "other"}],
                                    exists=lambda sid: any(s["id"] == sid for s in services["sessions"].listing()),
                                    cascades=[]),
        "conductor.reflect": _reflections_module().Reflections,
    })
    ctx = SimpleNamespace(
        get=services.get, provide=services.__setitem__, on=on, emit=events.emit,
        scope=SimpleNamespace(add=cleanup.append),
    )

    def mount():
        conductor.apply(ctx, {})
        importlib.import_module("ga_harness.plugins.conductor-questions.main").apply(ctx, {})

    mount()

    def call(op, **body):
        return services["conductor"]({"session_id": "parent", "op": op, **body})

    def finish(source=None, status="done"):
        callbacks["run.finished"]({
            "session_id": "parent", "run_id": "parent-run",
            "run": {"status": status, "source": source or conductor.SOURCE},
        })

    yield SimpleNamespace(call=call, post=post, finish=finish, store=store, timers=timers,
                          services=services, callbacks=callbacks, cleanup=cleanup, mount=mount)
    for close in reversed(cleanup):
        if callable(close):
            close()


def test_deleting_conductor_cascades_to_dispatched_children(harness):
    harness.store.data["tasks"].update({
        "task-0": task_record(0), "task-1": task_record(1, resolved=False),
        "other": {**task_record(2), "id": "other", "parent": "someone-else"},
    })
    (resolve,) = harness.services["sessions"].cascades
    assert resolve("parent") == ["child-0", "child-1"]
    assert resolve("child-0") == []


def task_record(index=0, *, resolved=True, review="verified", stage=1):
    return {
        "id": f"task-{index}", "parent": "parent", "child": f"child-{index}",
        "title": "Synthetic task", "objective": "Return verifiable evidence",
        "created": index, "status": "done", "stage": stage, "runs": 1,
        "resolved": resolved, "review": review, "acked": True, "notified": True,
        "result": "Final evidence", "result_complete": True, "result_source": "final_turn",
    }


@pytest.mark.parametrize("reuse_body", [{}, {"reuse_task": None}, {"reuse_task": ""}])
@pytest.mark.parametrize("isolate", [False, True])
def test_dispatch_empty_reuse_creates_new_session(conductor, harness, tmp_path,
                                                 monkeypatch, reuse_body, isolate):
    created, started = [], []
    workspace = str(tmp_path.resolve())

    def create(**kwargs):
        created.append(kwargs)
        return {"id": "new-child", "workspace": kwargs["workspace"]}

    def start(text, **kwargs):
        started.append((text, kwargs))
        return {"id": "new-run"}

    monkeypatch.setattr(harness.services["sessions"], "create", create, raising=False)
    monkeypatch.setattr(harness.services["runs"], "start", start, raising=False)
    monkeypatch.setattr(conductor, "_add_worktree", lambda *args: (
        workspace, "test-branch", workspace, "test-base", workspace))
    result = harness.call("dispatch", objective="Return evidence", workspace=workspace,
                          isolate=isolate, **reuse_body)
    task = harness.store.data["tasks"][result["task"]["id"]]
    assert len(created) == len(started) == 1
    assert created[0]["workspace"] == workspace
    assert started[0][1]["session_id"] == "new-child"
    assert task["status"] == "running"
    assert "reused_from" not in task
    assert bool(task.get("worktree")) is isolate


@pytest.mark.parametrize("conflict", ["workspace", "isolate"])
def test_dispatch_real_reuse_still_rejects_workspace_override(harness, tmp_path, conflict):
    body = {"workspace": str(tmp_path.resolve())} if conflict == "workspace" else {"isolate": True}
    with pytest.raises(ValueError, match="reuse_task cannot be combined"):
        harness.call("dispatch", objective="Continue task", reuse_task="task-0", **body)
    assert not harness.store.data["tasks"]


def test_stage_budget_rolls_over_without_deleting_history(conductor, harness):
    tasks = harness.store.data["tasks"]
    for i in range(conductor.MAX_TOTAL):
        task = task_record(i)
        tasks[task["id"]] = task
    before = harness.call("role")
    assert before["total"] == before["stage_total"] == conductor.MAX_TOTAL
    with pytest.raises(RuntimeError, match="stage task limit"):
        harness.call("dispatch", objective="Another task")
    after = harness.call("checkpoint", action="advance", goal="Ship the change",
                         handoff="Prior tasks verified", next_step="Review integration")
    assert after["progress"]["stage"] == 2
    assert after["stage_total"] == 0
    assert after["total"] == conductor.MAX_TOTAL
    assert len(tasks) == conductor.MAX_TOTAL
    assert after["progress"]["history"][0]["handoff"] == "Prior tasks verified"
    saved = json.loads(harness.store.path.read_text(encoding="utf-8"))
    assert saved["progress"]["parent"] == after["progress"]


def test_stage_advance_requires_closure_and_an_explicit_handoff(harness):
    task = task_record(resolved=False)
    harness.store.data["tasks"][task["id"]] = task
    with pytest.raises(RuntimeError, match="resolve every task"):
        harness.call("checkpoint", action="advance", goal="Goal",
                     handoff="Handoff", next_step="Next")
    harness.call("resolve", task_id=task["id"])
    for body in (
        {"goal": "Goal", "next_step": "Next"},
        {"goal": "Goal", "handoff": "Handoff"},
        {"handoff": "Handoff", "next_step": "Next"},
    ):
        with pytest.raises(ValueError):
            harness.call("checkpoint", action="advance", **body)
    assert harness.call("role")["progress"]["stage"] == 1
    assert harness.call("role")["progress"]["history"] == []


def test_stage_handoff_history_is_bounded(conductor, harness):
    for i in range(conductor.STAGE_HISTORY + 2):
        result = harness.call("checkpoint", action="advance", goal="Goal",
                              handoff=f"Stage {i + 1} complete", next_step="Next")
    history = result["progress"]["history"]
    assert len(history) == conductor.STAGE_HISTORY
    assert history[0]["stage"] == 3
    assert history[-1]["stage"] == conductor.STAGE_HISTORY + 2


def test_repeated_reviews_and_checkpoints_do_not_defeat_idle_guard(conductor, harness):
    task = task_record(resolved=False)
    harness.store.data["tasks"][task["id"]] = task
    for i in range(conductor.ACTIVE_IDLE_LIMIT):
        harness.call("review", task_id=task["id"], verdict="verified", basis=f"Same evidence {i}")
        harness.call("checkpoint", action="update", goal="Same goal", next_step=f"Plan {i}")
        harness.timers.clear()
        harness.finish()
    plan = harness.call("role")["progress"]
    assert plan["status"] == "idle_backoff"
    assert "no task progress" in plan["reason"]
    assert plan["next_continue_at"] > 0
    assert any(t.name == "conductor-continue" and t.delay == conductor.ACTIVE_IDLE_INTERVAL
               for t in harness.timers)
    saved = json.loads(harness.store.path.read_text(encoding="utf-8"))
    assert saved["progress"]["parent"]["status"] == "idle_backoff"


def test_repeated_resolve_does_not_defeat_idle_guard(conductor, harness):
    task = task_record()
    harness.store.data["tasks"][task["id"]] = task
    for _ in range(conductor.ACTIVE_IDLE_LIMIT):
        harness.call("resolve", task_id=task["id"])
        harness.timers.clear()
        harness.finish()
    assert harness.call("role")["progress"]["status"] == "idle_backoff"
    assert any(t.name == "conductor-continue" and t.delay == conductor.ACTIVE_IDLE_INTERVAL
               for t in harness.timers)


def test_actual_review_progress_resets_idle_counter(conductor, harness):
    task = task_record(resolved=False, review="pending")
    harness.store.data["tasks"][task["id"]] = task
    for _ in range(conductor.ACTIVE_IDLE_LIMIT - 1):
        harness.finish()
    harness.timers.clear()
    harness.call("review", task_id=task["id"], verdict="verified", basis="Evidence inspected")
    harness.finish()
    assert harness.call("role")["progress"]["status"] == "active"
    assert any(t.name == "conductor-continue" and t.delay == conductor.CONTINUE_DELAY
               for t in harness.timers)
    for _ in range(conductor.ACTIVE_IDLE_LIMIT):
        harness.timers.clear()
        harness.finish()
    assert harness.call("role")["progress"]["status"] == "idle_backoff"
    assert any(t.name == "conductor-continue" and t.delay == conductor.ACTIVE_IDLE_INTERVAL
               for t in harness.timers)
    second = task_record(1, resolved=False, review="pending")
    harness.store.data["tasks"][second["id"]] = second
    harness.timers.clear()
    harness.call("review", task_id=second["id"], verdict="verified", basis="Second inspected")
    harness.finish()
    resumed = harness.call("role")["progress"]
    assert resumed["status"] == "active"
    assert "next_continue_at" not in resumed
    assert any(t.name == "conductor-continue" and t.delay == conductor.CONTINUE_DELAY
               for t in harness.timers)


def test_wait_states_require_real_work_and_external_wait_does_not_spin(conductor, harness):
    with pytest.raises(RuntimeError, match="no child is running"):
        harness.call("checkpoint", action="update", status="waiting_children")
    with pytest.raises(RuntimeError, match="live reflect event source"):
        harness.call("checkpoint", action="update", status="waiting_external", reason="No source")
    source = {"id": "source", "parent": "parent", "status": "waiting"}
    harness.store.data["reflections"]["source"] = source
    harness.call("checkpoint", action="update", status="waiting_external", reason="Monitor build")
    for _ in range(conductor.ACTIVE_IDLE_LIMIT + 1):
        harness.finish()
    assert harness.call("role")["progress"]["status"] == "waiting_external"
    assert not any(t.name == "conductor-continue" for t in harness.timers)
    source["status"] = "stopped"
    harness.finish()
    assert harness.call("role")["progress"]["status"] == "active"


def test_finish_stays_terminal_until_new_user_input(harness):
    harness.call("finish", status="done")
    harness.finish()
    harness.finish()
    assert harness.call("role")["progress"]["status"] == "done"
    harness.finish(source="web")
    assert harness.call("role")["progress"]["status"] == "active"


def test_store_reports_write_failure_and_recovers(conductor, tmp_path, monkeypatch):
    store = conductor.Store(tmp_path / 'state.json')
    original = type(store.path).replace
    monkeypatch.setattr(type(store.path), 'replace', lambda *a: (_ for _ in ()).throw(OSError('disk full')))
    assert store.save() is False
    assert 'disk full' in store.persistence_error
    monkeypatch.setattr(type(store.path), 'replace', original)
    assert store.save() is True
    assert store.persistence_error is None


def pending_task(harness, index=0):
    task = task_record(index, resolved=False, review=None)
    task.update(acked=False, notified=False, run_id=f'child-run-{index}', finished=1)
    harness.store.data['tasks'][task['id']] = task
    return task


def fire_next(harness):
    while harness.timers:
        timer = harness.timers.pop(0)
        if not getattr(timer, 'cancelled', False):
            timer.callback(*timer.args, **timer.kwargs)
            return
    pytest.fail('expected a scheduled delivery')


def test_question_is_nonblocking_persistent_and_idempotent(harness):
    fields = dict(action="ask", question="Which format?", options=["CSV", "JSON"], context="For the archive")
    first = harness.call("question", **fields)
    q = first["question"]
    assert first["created"] and q["status"] == "pending" and q["session_id"] == "parent"
    assert harness.call("question", **fields) == {"created": False, "question": q}
    q["options"].clear()
    assert harness.call("question", action="list")["questions"][0]["options"] == fields["options"]
    assert harness.call("role")["questions_enabled"] is True
    assert harness.call("role")["question_counts"]["pending"] == 1
    assert not harness.timers and not harness.store.data["deliveries"]
    assert harness.services["conductor.pending_since"]("parent") is None
    harness.finish()
    assert any(t.name == "conductor-continue" for t in harness.timers)
    assert harness.store.data["progress"]["parent"]["status"] != "blocked"
    with pytest.raises(ValueError, match="resolution"):
        harness.call("question", action="resolve", question_id=q["id"], resolution=" ")
    closed = harness.call("question", action="resolve", question_id=q["id"], resolution="No longer needed")
    assert closed["question"]["status"] == "resolved"
    assert not harness.call("question", action="list")["questions"]
    assert harness.post("question_answer", session_id="parent", question_id=q["id"], answer="CSV")[0] == 409
    saved = type(harness.store)(harness.store.path).data["questions"]
    assert saved[q["id"]]["resolution"] == "No longer needed"


def test_question_late_answer_wakes_only_owner_once_after_done(harness):
    harness.store.data["enabled"]["other"] = True
    q = harness.call("question", action="ask", question="Next release date?")["question"]
    harness.call("checkpoint", action="update", goal="Publish this release")
    harness.call("finish", status="done")
    harness.finish(source="user")
    assert harness.call("role")["progress"]["status"] == "done"
    assert harness.call("question", action="list")["questions"] == [q]
    assert q["status"] == "pending"

    calls = []
    harness.services["web.host"].frontend.submit = lambda text, **kw: (
        calls.append(kw) or (202, {"run_id": "late-answer"}))
    ref = dict(session_id="parent", question_id=q["id"], round=1, answer="Friday")
    assert harness.post("question_answer", **ref)[0] == 200
    fire_next(harness)
    assert harness.post("question_answer", **ref)[0] == 200
    fire_next(harness)  # Check the outbox again after the accepted run.
    assert [c["session_id"] for c in calls] == ["parent"]
    assert calls[0]["metadata"]["conductor"]["question_id"] == q["id"]
    saved = type(harness.store)(harness.store.path).data
    assert saved["questions"][q["id"]]["notified_run_id"] == "late-answer"
    assert saved["progress"]["parent"]["status"] == "done"
    assert not saved["deliveries"] and not harness.timers


def test_question_scope_and_web_listing(harness):
    from types import SimpleNamespace

    harness.store.data["enabled"]["other"] = True
    harness.store.data["tasks"]["task-0"] = task_record()
    q = harness.call("question", action="ask", question="Parent only", task_id="task-0")["question"]
    ref = dict(question_id=q["id"])
    for op in ("question_create", "questions", "question_answer", "question_resolve"):
        with pytest.raises(ValueError, match="unknown conductor operation"):
            harness.call(op, **ref)
    with pytest.raises(RuntimeError, match="mode is off"):
        harness.call("question", action="ask", session_id="child-0", question="Child")
    with pytest.raises(ValueError, match="task not found"):
        harness.call("question", action="ask", session_id="other", question="Foreign", task_id="task-0")
    for action in ("list", "resolve"):
        with pytest.raises(ValueError, match="question not found"):
            harness.call("question", action=action, session_id="other", **ref)
    assert harness.post("question_answer", session_id="other", answer="fake", **ref)[0] == 400
    assert harness.post("question_answer", session_id="child-0", answer="fake", **ref)[0] == 409
    assert not harness.call("question", action="list", session_id="other")["questions"]
    other = harness.call("question", action="ask", session_id="other", question="Other")["question"]
    chats = [{"id": "parent", "title": "Home", "project_id": "p", "workspace": "work"}, {"id": "other"}]
    harness.services["sessions"].listing = lambda: chats
    harness.services["workspaces"] = SimpleNamespace(projects=lambda: [{"id": "p", "name": "Project"}])
    snapshot = harness.callbacks["web.snapshot"]
    state = snapshot({"session_id": "parent", "sessions": chats})
    assert "question_summary" not in state["conductor"] and "questions" not in state["conductor"]
    data = state["conductor-questions"]
    assert "questions" not in data and "Parent only" not in json.dumps(state)
    summary = data["question_summary"]
    assert summary == {"pending": 2, "by_session": {"parent": 1, "other": 1}, "revision": summary["revision"]}
    code, body = harness.post("questions", status="pending", offset=0, limit=12)
    assert code == 200 and body["ok"] and {r["id"] for r in body["items"]} == {q["id"], other["id"]}
    assert body["total"] == 2 and body["counts"] == {"pending": 2, "answered": 0, "resolved": 0}
    assert harness.post("questions", session_id="other")[1]["items"][0]["id"] == other["id"]
    chats.pop()
    assert snapshot({"sessions": chats})["conductor-questions"]["question_summary"]["by_session"] == {"parent": 1}
    assert harness.post("question_answer", session_id="other", question_id=other["id"], answer="x")[0] == 400
    row = dict(q, session_title="Home", project_id="p", project_name="Project", workspace="work", disabled=False)
    assert harness.post("questions")[1]["items"] == [row]
    del harness.store.data["enabled"]["parent"]
    assert harness.post("questions")[1]["items"][0]["disabled"]
    assert harness.post("question_answer", session_id="parent", answer="x", **ref)[0] == 409


def test_question_pagination_and_snapshot_revision(harness):
    harness.store.data["enabled"]["other"] = True
    harness.call("question", action="ask", question="Other", session_id="other")
    ids = {harness.call("question", action="ask", question=f"Choice {i}")["question"]["id"] for i in range(13)}

    def page(status="pending", offset=0):
        code, result = harness.post("questions", status=status, session_id="parent", offset=offset, limit=12)
        assert code == 200 and result["ok"] and "questions" not in result
        return result

    def revision():
        return harness.callbacks["web.snapshot"]({})["conductor-questions"]["question_summary"]["revision"]

    first, last = page(), page(offset=12)
    assert first["total"] == last["total"] == 13 and len(last["items"]) == 1
    assert len(first["items"]) == 12 and {q["id"] for q in first["items"] + last["items"]} == ids
    assert page(offset=24)["items"] == []
    ref = dict(session_id="parent", question_id=last["items"][0]["id"])
    before = revision()
    assert harness.post("question_answer", **ref, answer="Yes")[1]["ok"]
    answered = revision()
    assert before != answered and page("answered")["items"][0]["answer"] == "Yes"
    assert page()["counts"] == {"pending": 12, "answered": 1, "resolved": 0}
    harness.call("question", action="resolve", **ref)
    assert revision() != answered and revision() == revision()
    assert page("resolved")["counts"] == {"pending": 12, "answered": 0, "resolved": 1}
    assert page("resolved")["items"][0]["answer"] == "Yes"


def test_question_invalid_input_and_save_failure_leave_no_partial_state(harness, monkeypatch):
    for fields in ({"question": " "}, {"question": "?", "options": "yes"}, {"question": "?", "options": [1]},
                   {"question": "?", "answer": "fake"}, {"question": "?", "status": "answered"}):
        with pytest.raises(ValueError):
            harness.call("question", action="ask", **fields)
    for fields in ({"status": "open"}, {"status": "all"}, {"offset": -1}, {"limit": 0}, {"limit": True}):
        assert harness.post("questions", **fields)[0] == 400
    q = harness.call("question", action="ask", question="Proceed?")["question"]
    ref = dict(session_id="parent", question_id=q["id"])
    with pytest.raises(ValueError):
        harness.call("question", action="answer", answer="fake", **ref)
    for answer in (" ", "x" * 4001):
        assert harness.post("question_answer", answer=answer, **ref)[0] == 400
    monkeypatch.setattr(harness.store, "save", lambda: False)
    with pytest.raises(RuntimeError, match="could not save"):
        harness.call("question", action="ask", question="Another?")
    assert harness.post("question_answer", answer="yes", **ref)[0] == 409
    with pytest.raises(RuntimeError, match="could not save"):
        harness.call("question", action="resolve", resolution="Withdraw", **ref)
    assert harness.call("question", action="list")["questions"] == [q]
    assert not harness.store.data["deliveries"] and not harness.timers


def test_question_follow_up_keeps_one_thread_and_archives_all_rounds(harness, conductor, monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(conductor.time, "time", lambda: clock[0])
    harness.store.data["tasks"]["task-0"] = task_record()
    first = harness.call("question", action="ask", task_id="task-0", question="Format?",
                         options=["CSV", "JSON"], context="Export", recommendation="CSV")["question"]
    assert first["round"] == 1 and first["history"] == []
    ref = dict(session_id="parent", question_id=first["id"])
    clock[0] += 1
    code, result = harness.post("question_answer", answer="CSV", **ref)
    assert code == 200 and result["question"]["round"] == 1
    clock[0] += 1
    other = harness.call("question", action="ask", question="Another topic?")["question"]
    snapshot = harness.callbacks["web.snapshot"]
    before = snapshot({})["conductor-questions"]["question_summary"]
    clock[0] += 1
    follow = dict(action="follow_up", round=1, question="Delimiter?", context="For export", options=[",", "|"])
    second = harness.call("question", **follow, **ref)["question"]
    history = [dict(round=1, question="Format?", context="Export", options=["CSV", "JSON"],
                    answer="CSV", created=100, answered_at=101)]
    assert second["history"] == history and second["round"] == 2 and second["id"] == first["id"]
    assert second["task_id"] == "task-0" and second["created"] == second["updated"] == 103
    assert second["status"] == "pending" and not second["answer"] and not second.get("answered_at")
    assert not second["resolution"] and not second["recommendation"]
    assert harness.call("question", action="list")["questions"] == [second, other]
    code, page = harness.post("questions", limit=1)
    assert code == 200 and page["total"] == 2 and page["items"][0]["id"] == first["id"]
    assert page["items"][0]["history"] == history and page["items"][0]["round"] == 2
    assert page["counts"] == harness.call("role")["question_counts"] == {"pending": 2, "answered": 0, "resolved": 0}
    data = snapshot({"session_id": "parent"})
    summary = data["conductor-questions"]["question_summary"]
    assert summary["pending"] == 2 and summary["by_session"] == {"parent": 2}
    assert summary["revision"] != before["revision"]
    assert all(value not in json.dumps(data) for value in ("Format?", "CSV", "Delimiter?"))
    second["history"][0]["options"].clear()
    page["items"][0]["history"].clear()
    assert harness.call("question", action="list", **ref)["questions"][0]["history"] == history

    clock[0] += 1
    assert harness.post("question_answer", round=2, answer="|", **ref)[0] == 200
    clock[0] += 1
    third = harness.call("question", action="follow_up", round=2, question="Confirm?", **ref)["question"]
    history.append(dict(round=2, question="Delimiter?", context="For export", options=[",", "|"],
                        answer="|", created=103, answered_at=104))
    assert third["round"] == 3 and third["history"] == history and third["created"] == 105
    assert third["context"] == "" and third["options"] == []
    assert harness.post("question_answer", answer="yes", round=3, **ref)[0] == 200
    closed = harness.call("question", action="resolve", resolution="Exported", round=3, **ref)["question"]
    assert harness.call("question", action="list")["questions"] == [other]
    assert harness.call("question", action="list", **ref)["questions"] == [closed]
    archive = harness.post("questions", status="resolved")[1]
    assert archive["counts"] == {"pending": 1, "answered": 0, "resolved": 1}
    assert archive["items"][0]["history"] == history and archive["items"][0]["answer"] == "yes"
    saved = type(harness.store)(harness.store.path).data["questions"][first["id"]]
    assert dict(saved, session_id="parent") == closed
    with pytest.raises(RuntimeError):
        harness.call("question", action="follow_up", question="Reopen?", round=3, **ref)


def test_question_round_guards_retries_and_save_rollback(harness, monkeypatch):
    harness.store.data["enabled"]["other"] = True
    q = harness.call("question", action="ask", question="Proceed?")["question"]
    ref = dict(session_id="parent", question_id=q["id"])
    follow = dict(action="follow_up", question="Publish?", round=1, **ref)
    with pytest.raises(RuntimeError):
        harness.call("question", **follow)
    assert harness.post("question_answer", round=True, answer="yes", **ref)[0] == 400
    assert harness.post("question_answer", answer="yes", **ref)[0] == 200
    store = harness.store
    original = store.path.read_bytes()
    for invalid in (None, True, 1.0, "1", 0, -1):
        with pytest.raises(ValueError, match="round"):
            harness.call("question", **dict(follow, round=invalid))
    with pytest.raises(ValueError, match="round"):
        harness.call("question", action="follow_up", question="Publish?", **ref)
    with pytest.raises(ValueError, match="question not found"):
        harness.call("question", **dict(follow, session_id="other"))
    for fields in ({"question": " "}, {"options": [1]}, {"answer": "fake"}, {"context": 1}):
        with pytest.raises(ValueError):
            harness.call("question", **{**follow, **fields})
    with monkeypatch.context() as patch:
        patch.setattr(store, "save", lambda: False)
        with pytest.raises(RuntimeError, match="could not save"):
            harness.call("question", **follow)
    assert store.path.read_bytes() == original
    assert store.data["questions"] == json.loads(original)["questions"]
    second = harness.call("question", **follow)["question"]
    saved = store.path.read_bytes()
    assert harness.call("question", **follow)["question"] == second
    with pytest.raises(RuntimeError):
        harness.call("question", **dict(follow, question="Different?"))
    for fields in ({}, {"round": 1}, {"round": 3}):
        assert harness.post("question_answer", answer="yes", **fields, **ref)[0] == 409
        with pytest.raises(RuntimeError, match="round"):
            harness.call("question", action="resolve", resolution="stale", **fields, **ref)
    with monkeypatch.context() as patch:
        patch.setattr(store, "save", lambda: False)
        assert harness.post("question_answer", answer="yes", round=2, **ref)[0] == 409
    assert store.path.read_bytes() == saved
    assert store.data["deliveries"] == json.loads(saved)["deliveries"]
    assert harness.call("question", action="list", **ref)["questions"] == [second]
    assert harness.post("question_answer", answer="yes", round=2, **ref)[0] == 200
    assert harness.post("question_answer", answer="yes", round=1, **ref)[0] == 409
    with pytest.raises(RuntimeError):
        harness.call("question", **follow)
    with pytest.raises(RuntimeError, match="round"):
        harness.call("question", action="resolve", **ref)
    assert len(store.data["deliveries"]) == 2


def test_question_concurrent_follow_ups_advance_only_once(harness):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    q = harness.call("question", action="ask", question="Export?")["question"]
    ref = dict(session_id="parent", question_id=q["id"])
    assert harness.post("question_answer", round=1, answer="yes", **ref)[0] == 200
    ready = Barrier(2)

    def follow(prompt):
        ready.wait(timeout=5)
        try:
            return harness.call("question", action="follow_up", question=prompt, round=1, **ref)["question"]
        except RuntimeError as error:
            assert "round" in str(error)
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(follow, ["Which format?", "Which folder?"]))
    current, = harness.call("question", action="list")["questions"]
    assert results.count(None) == results.count(current) == 1
    assert current["round"] == 2 and len(current["history"]) == 1
    assert len(harness.store.data["deliveries"]) == 1


def test_question_same_answer_across_busy_rounds_survives_restart(harness, conductor, monkeypatch):
    harness.call("checkpoint", action="update", goal="Publish")
    q = harness.call("question", action="ask", question="Export?")["question"]
    ref = dict(session_id="parent", question_id=q["id"])
    harness.call("finish", status="blocked", reason=q["id"])
    harness.finish(source="user")
    calls = []

    def submit(text, **kw):
        calls.append((text, kw))
        return 202, {"run_id": f"run-{len(calls)}"}

    harness.services["web.host"].frontend.submit = submit
    harness.services["runs"].active_for = lambda sid: "busy"
    for number in (1, 2):
        if number == 2:
            harness.call("question", action="follow_up", round=1, question="Publish?", **ref)
        code, response = harness.post("question_answer", round=number, answer="yes", **ref)
        assert code == 200 and response["question"]["round"] == number
        assert harness.post("question_answer", round=number, answer="yes", **ref) == (code, response)
        fire_next(harness)
        assert not calls and len(harness.store.data["deliveries"]) == number
    restored = type(harness.store)(harness.store.path)
    request_ids = list(restored.data["deliveries"])
    assert len(set(request_ids)) == 2
    for close in reversed(harness.cleanup):
        close()
    harness.cleanup.clear()
    harness.timers.clear()
    monkeypatch.setattr(conductor, "Store", lambda path: restored)
    harness.mount()
    harness.services["runs"].active_for = lambda sid: None
    fire_next(harness)
    current = restored.data["questions"][q["id"]]
    assert current["round"] == 2 and current["history"][0]["answer"] == current["answer"] == "yes"
    assert "notified_run_id" not in current and "notified_at" not in current
    assert list(restored.data["deliveries"]) == request_ids[1:]
    assert harness.call("role")["progress"]["status"] == "blocked"
    fire_next(harness)
    assert [kw["request_id"] for _, kw in calls] == request_ids
    for number, (text, kw) in enumerate(calls, 1):
        assert kw["source"] == "conductor" and kw["session_id"] == "parent"
        assert kw["metadata"]["conductor"] == {"kind": "question_answer", "question_id": q["id"],
                                               "task_id": "", "round": number}
        assert f"round {number}" in text and 'User answer: "yes"' in text
        assert ("Export?" if number == 1 else "Publish?") in text
    saved = type(restored)(restored.path).data
    assert not saved["deliveries"] and saved["questions"][q["id"]]["notified_run_id"] == "run-2"
    assert saved["progress"]["parent"]["status"] == "active"


def test_question_answer_waits_for_idle_and_earlier_user_queue(harness, conductor):
    q = harness.call("question", action="ask", question="Which format?")["question"]
    ref = dict(session_id="parent", question_id=q["id"])
    calls = []
    harness.services["web.host"].frontend.submit = lambda text, **kw: (calls.append((text, kw)) or (202, {"run_id": "r"}))
    harness.services["runs"].active_for = lambda sid: "busy"
    code, result = harness.post("question_answer", answer="CSV", **ref)
    assert code == 200 and result["question"]["status"] == "answered"
    assert harness.post("question_answer", answer="CSV", **ref) == (code, result)
    assert harness.post("question_answer", answer="JSON", **ref)[0] == 409
    assert len(harness.store.data["deliveries"]) == 1
    since = harness.services["conductor.pending_since"]
    when = result["question"]["answered_at"]
    assert since("parent") == when
    fire_next(harness)
    harness.services["runs"].active_for = lambda sid: None
    harness.services["run_queue.peek"] = lambda sid: when - 1
    harness.finish()
    assert not any(t.name == "conductor-continue" for t in harness.timers)
    fire_next(harness)
    assert not calls and since("parent") == when
    harness.services["run_queue.peek"] = lambda sid: when + 1
    fire_next(harness)
    (text, kw), = calls
    assert conductor.SYSTEM_NOTICE in text and q["question"] in text and 'User answer: "CSV"' in text
    assert kw["session_id"] == "parent" and kw["source"] == conductor.SOURCE == "conductor"
    assert kw["metadata"]["conductor"] == {"kind": "question_answer", "question_id": q["id"], "task_id": "", "round": 1}
    assert since("parent") is None
    assert harness.post("question_answer", answer="CSV", **ref)[0] == 200
    assert not harness.store.data["deliveries"]
    assert harness.call("role")["question_counts"]["answered"] == 1
    result = harness.call("question", action="resolve", resolution="Exported", **ref)
    assert result["question"]["status"] == "resolved"
    assert harness.call("question", action="list", **ref)["questions"] == [result["question"]]
    assert result["question"]["notified_run_id"] == "r" and result["question"]["answer"] == "CSV"


def test_question_answer_separates_earlier_and_later_child_results(harness, conductor, monkeypatch):
    monkeypatch.setattr(conductor.time, "time", lambda: 100.0)
    earlier, later = pending_task(harness), pending_task(harness, 1)
    later["finished"] = 101
    q = harness.call("question", action="ask", question="Proceed?", task_id=later["id"])["question"]
    assert harness.post("question_answer", session_id="parent", question_id=q["id"], answer="OK")[0] == 200
    calls = []

    def submit(text, **kw):
        calls.append(kw["metadata"]["conductor"])
        return 202, {"run_id": str(len(calls))}

    harness.services["web.host"].frontend.submit = submit
    for expected in (1, 100, 101):
        assert harness.services["conductor.pending_since"]("parent") == expected
        assert not later["acked"]
        fire_next(harness)
    assert earlier["notified_run_id"] == "1" and later["notified_run_id"] == "3"
    assert calls[1]["question_id"] == q["id"] and calls[1]["task_id"] == later["id"]
    assert harness.call("question", action="list")["questions"][0]["notified_run_id"] == "2"


def test_question_store_upgrades_open_without_losing_answers(harness):
    old = harness.call("question", action="ask", question="Format?")["question"]
    new = harness.call("question", action="ask", question="Proceed?")["question"]
    assert harness.post("question_answer", session_id="parent", question_id=new["id"], answer="yes")[0] == 200
    store = harness.store
    store.data["questions"][old["id"]]["status"] = "open"
    for row in store.data["questions"].values():
        del row["round"], row["history"]
    delivery, = store.data["deliveries"].values()
    del delivery["metadata"]["conductor"]["round"]
    assert store.save()
    restored = type(store)(store.path)
    assert restored.data["questions"][old["id"]] == dict(store.data["questions"][old["id"]],
                                                        status="pending", round=1, history=[])
    assert restored.data["questions"][new["id"]] == dict(store.data["questions"][new["id"]], round=1, history=[])
    assert restored.data["deliveries"] == store.data["deliveries"]


def test_question_answer_resumes_blocked_parent_on_delivery(harness):
    q = harness.call("question", action="ask", question="Format?")["question"]
    harness.call("finish", status="blocked", reason=q["id"])
    harness.finish(source="user")
    assert harness.post("question_answer", session_id="parent", question_id=q["id"], answer="CSV")[0] == 200
    assert harness.call("role")["progress"]["status"] == "blocked"
    harness.services["web.host"].frontend.submit = lambda text, **kw: (202, {"run_id": "answer-run"})
    fire_next(harness)
    plan = harness.call("role")["progress"]
    assert plan["status"] == "active" and plan["reason"] == ""
    harness.call("question", action="resolve", question_id=q["id"])
    harness.finish()
    assert any(t.name == "conductor-continue" for t in harness.timers)


def test_question_answer_retries_same_request_after_restart(harness, conductor, monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(conductor.time, "time", lambda: clock[0])
    harness.call("checkpoint", action="update", goal="Publish the archive")
    q = harness.call("question", action="ask", question="Proceed?")["question"]
    harness.call("finish", status="blocked", reason=q["id"])
    harness.finish(source="user")
    assert harness.post("question_answer", session_id="parent", question_id=q["id"], answer="yes")[0] == 200
    calls = []

    def submit(text, **kw):
        calls.append((text, kw))
        return (202, {}) if len(calls) == 1 else (202, {"run_id": "accepted"})

    harness.services["web.host"].frontend.submit = submit
    fire_next(harness)
    restored = type(harness.store)(harness.store.path)
    assert restored.data["deliveries"][calls[0][1]["request_id"]]["attempts"] == 1
    assert "notified_run_id" not in restored.data["questions"][q["id"]]
    assert restored.data["progress"]["parent"]["status"] == "blocked"
    for close in reversed(harness.cleanup):
        close()
    harness.cleanup.clear()
    harness.timers.clear()
    monkeypatch.setattr(conductor, "Store", lambda path: restored)
    clock[0] += 1000
    harness.mount()
    fire_next(harness)
    assert len(calls) == 2 and calls[0] == calls[1]
    saved = type(restored)(restored.path).data
    assert not saved["deliveries"] and saved["questions"][q["id"]]["notified_run_id"] == "accepted"
    plan = harness.call("role")["progress"]
    assert plan["status"] == "active" and not plan["reason"]
    assert saved["progress"]["parent"] == plan and plan["goal"] == "Publish the archive"


def test_delivery_retries_beyond_old_limit_and_acks_after_submit(harness, conductor, monkeypatch):
    task = pending_task(harness)
    calls = []
    clock = [100.0]
    monkeypatch.setattr(conductor.time, 'time', lambda: clock[0])

    def submit(text, **kwargs):
        assert not task['notified']
        calls.append(kwargs)
        if len(calls) <= conductor.WAKE_RETRIES + 2:
            return 503, {'error': 'temporarily unavailable'}
        return 202, {'run_id': 'delivery-run'}

    harness.services['web.host'].frontend.submit = submit
    harness.finish()
    for _ in range(conductor.WAKE_RETRIES + 3):
        clock[0] += 1000
        fire_next(harness)
    assert task['notified_run_id'] == 'delivery-run'
    assert task['acked'] and task['notified']
    assert len({call['request_id'] for call in calls}) == 1
    assert not harness.store.data['deliveries']


def test_delivery_coalesces_children_and_carries_metadata(harness):
    tasks = [pending_task(harness, i) for i in range(3)]
    calls = []
    harness.services['web.host'].frontend.submit = lambda text, **kw: (calls.append(kw) or (202, {'run_id': 'wake'}))
    harness.finish()
    harness.finish()
    fire_next(harness)
    assert len(calls) == 1
    assert len(calls[0]['metadata']['conductor']['tasks']) == 3
    assert all(t['notified_run_id'] == 'wake' for t in tasks)


def test_child_reply_model_is_recorded_beside_dispatch_model(harness):
    task = task_record(resolved=False, review=None)
    task.update(status='running', acked=False, notified=False, run_id='child-run-0',
                finished=None, model='claude-dispatch')
    harness.store.data['tasks'][task['id']] = task
    calls = []
    harness.services['web.host'].frontend.submit = lambda text, **kw: (calls.append(text) or (202, {'run_id': 'wake'}))
    message = {'role': 'assistant', 'status': 'done', 'model': 'agy:gemini-4-neon',
               'turns': [{'status': 'done', 'reply': 'pong', 'tools': []}]}
    harness.callbacks['run.finished']({
        'session_id': 'child-0', 'run_id': 'child-run-0',
        'run': {'status': 'done', 'source': 'conductor'}, 'message': message,
    })
    assert task['status'] == 'done'
    assert task['model'] == 'claude-dispatch'  # dispatch choice is kept for retries
    assert task['reply_model'] == 'agy:gemini-4-neon'
    harness.finish()
    fire_next(harness)
    assert calls and 'replied by agy:gemini-4-neon' in calls[0]


def test_busy_parent_retains_delivery(harness):
    pending_task(harness)
    harness.services['runs'].active_for = lambda sid: {'id': 'busy'}
    harness.finish()
    fire_next(harness)
    assert harness.timers  # busy is a deferral, not loss of notification
    assert not harness.store.data['tasks']['task-0']['notified']


def test_store_recovers_unacknowledged_notification(conductor, tmp_path):
    path = tmp_path / 'state.json'
    store = conductor.Store(path)
    task = task_record(resolved=False, review=None)
    task.update(notified=False, acked=False)
    store.data['tasks'][task['id']] = task
    store.data['deliveries']['parent:wake'] = {'id': 'stable-request', 'parent': 'parent', 'kind': 'wake', 'attempts': 8}
    assert store.save()
    restored = conductor.Store(path)
    assert restored.data['deliveries']['parent:wake']['id'] == 'stable-request'
    assert not restored.data['tasks'][task['id']]['notified']


def test_startup_schedules_persisted_delivery_without_user_input(harness, conductor, monkeypatch):
    pending_task(harness)
    assert harness.store.save()
    restored = type(harness.store)(harness.store.path)
    for close in reversed(harness.cleanup):
        close()
    harness.cleanup.clear()
    harness.timers.clear()
    monkeypatch.setattr(conductor, "Store", lambda path: restored)
    calls = []
    harness.services["web.host"].frontend.submit = lambda text, **kw: (calls.append(kw) or (202, {"run_id": "recovered"}))
    harness.mount()
    fire_next(harness)
    assert len(calls) == 1
    assert restored.data["tasks"]["task-0"]["notified_run_id"] == "recovered"
    assert type(restored)(restored.path).data["tasks"]["task-0"]["acked"]


def test_startup_resumes_persisted_idle_backoff_timer(harness, conductor, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(conductor.time, "time", lambda: clock[0])
    for _ in range(conductor.ACTIVE_IDLE_LIMIT):
        harness.timers.clear()
        harness.finish()
    assert harness.store.data["progress"]["parent"]["status"] == "idle_backoff"
    assert harness.store.data["progress"]["parent"]["next_continue_at"] == 1000.0 + conductor.ACTIVE_IDLE_INTERVAL
    assert harness.store.save()
    restored = type(harness.store)(harness.store.path)
    for close in reversed(harness.cleanup):
        close()
    harness.cleanup.clear()
    harness.timers.clear()
    clock[0] = 1600.0
    monkeypatch.setattr(conductor, "Store", lambda path: restored)
    harness.mount()
    assert any(t.name == "conductor-continue" and t.delay == 1200.0 for t in harness.timers)


def test_archive_keeps_full_delivery_and_only_reduces_old_resolved_tasks(conductor, tmp_path):
    store = conductor.Store(tmp_path / "state.json")
    old = task_record()
    old.update(result="evidence " * 1000, objective="objective " * 1000, basis="verified " * 1000)
    current = task_record(1, stage=2)
    open_task = task_record(2, resolved=False)
    store.data["tasks"] = {t["id"]: t for t in (old, current, open_task)}
    store.data["progress"]["parent"] = {"stage": 2}
    expected = dict(old)
    assert store.save()
    assert old["archived"] and len(old["result"]) <= conductor.BRIEF_LIMIT
    assert not current.get("archived") and not open_task.get("archived")
    restored = conductor.Store(store.path)
    full = restored.full_task(restored.data["tasks"][old["id"]])
    for key in ("result", "objective", "basis", "child", "run_id"):
        assert full.get(key) == expected.get(key)
    snapshot = restored.data.copy()
    assert restored.save()
    assert conductor.Store(store.path).data == snapshot


def test_archive_write_failure_preserves_full_fields(conductor, tmp_path, monkeypatch):
    store = conductor.Store(tmp_path / "state.json")
    task = task_record()
    task["result"] = "evidence " * 1000
    store.data["tasks"][task["id"]] = task
    store.data["progress"]["parent"] = {"stage": 2}
    original = type(store.path).replace

    def replace(path, target):
        if target.parent.name.endswith("-archive"):
            raise OSError("archive unavailable")
        return original(path, target)

    monkeypatch.setattr(type(store.path), "replace", replace)
    assert store.save()
    assert "archive unavailable" in store.archive_error
    assert not task.get("archived") and task["result"] == "evidence " * 1000


def test_monitor_hint_uses_latest_user_request(conductor):
    assert conductor._reflect_requested([{"role": "user", "text": "Monitor the build"}])
    assert not conductor._reflect_requested([
        {"role": "user", "text": "Monitor the build"},
        {"role": "user", "text": "Explain this function"},
        {"role": "user", "text": "monitor", "source": conductor.SOURCE},
    ])


def test_role_exposes_monitor_hint(harness):
    harness.services["sessions"].get = lambda sid: {"messages": [{"role": "user", "text": "Watch this job"}]}
    # Event reflection is opt-in per session; the hint stays off until it is switched on.
    assert harness.call("role")["reflect_requested"] is False
    harness.store.data["reflect"]["parent"] = True
    assert harness.call("role")["reflect_requested"] is True


def test_failure_and_metrics_helpers(conductor):
    assert conductor._failure({"status": "aborted"}) == {"failure_kind": "user_aborted", "retryable": False}
    assert conductor._failure({"status": "interrupted"}) == {"failure_kind": "host_restart", "retryable": True}
    assert conductor._failure({"status": "error", "error": "unknown"})["failure_kind"] == "execution_error"
    assert conductor._failure({"status": "error", "error": "Run output could not be saved"}) == {
        "failure_kind": "save_failed", "retryable": True}
    metrics = conductor._task_metrics({"created": 10, "ended": 13}, {"turns": [
        {"usage": {"input": 12, "output": 3}}, {"usage": {"input": 4, "output": 2}},
    ]})
    assert metrics["seconds"] == 3 and metrics["turns"] == 2
    assert metrics["usage"]["input"] == 16 and metrics["usage"]["output"] == 5


def test_autopilot_on_normal_session_continues_pauses_and_yields_on_ask_user(conductor, harness):
    sid = "normal-chat"
    messages = []
    submitted = []
    harness.services["sessions"].get = lambda s: {"messages": messages if s == sid else []}
    harness.services["web.host"].frontend.submit = (
        lambda text, **kw: (submitted.append((text, kw)) or (202, {"run_id": f"auto-{len(submitted)}"}))
    )

    mode = harness.services["conductor.mode"]
    assert mode.set_active(sid, True) is True
    assert mode.active(sid) is True
    role = harness.services["conductor"]({"session_id": sid, "op": "role"})
    assert role["role"] == "none" and role["active"] is True

    updated = harness.services["conductor"]({
        "session_id": sid, "op": "checkpoint", "action": "update",
        "goal": "Ship autopilot", "next_step": "Patch worker tools",
    })
    assert updated["progress"]["goal"] == "Ship autopilot"
    for invalid in (
        {"action": "advance", "goal": "G", "handoff": "H", "next_step": "N"},
        {"action": "update", "status": "waiting_children"},
        {"action": "update", "status": "waiting_external", "reason": "r"},
    ):
        with pytest.raises((ValueError, RuntimeError)):
            harness.services["conductor"]({"session_id": sid, "op": "checkpoint", **invalid})

    # Real tool usage resets idle counter and schedules [Autopilot] continuation.
    msg1 = {"role": "assistant", "status": "done", "turns": [
        {"status": "done", "reply": "Step 1 done", "tools": [{"name": "code_run"}]},
    ]}
    harness.callbacks["run.finished"]({
        "session_id": sid, "run_id": "r1", "run": {"status": "done", "source": "web"}, "message": msg1,
    })
    fire_next(harness)
    harness.timers.clear()
    assert len(submitted) == 1
    text, kw = submitted.pop()
    assert text.startswith("[Autopilot]") and "Ship autopilot" in text
    assert kw["metadata"]["conductor"] == {"kind": "active", "mode": "autopilot"}

    # ask_user yields back to the user without scheduling an automatic continuation.
    msg2 = {"role": "assistant", "status": "done", "turns": [
        {"status": "done", "reply": "Need confirmation", "tools": [{"name": "ask_user"}]},
    ]}
    harness.callbacks["run.finished"]({
        "session_id": sid, "run_id": "r2", "run": {"status": "done", "source": conductor.SOURCE}, "message": msg2,
    })
    assert not harness.timers
    assert harness.services["conductor"]({"session_id": sid, "op": "role"})["progress"]["status"] == "blocked"

    # User answer unblocks; 3+ consecutive turns without real tool work back off to 30m indefinitely.
    reply_only = {"role": "assistant", "status": "done", "turns": [
        {"status": "done", "reply": "Just chatting", "tools": []},
    ]}
    harness.callbacks["run.finished"]({
        "session_id": sid, "run_id": "r-user", "run": {"status": "done", "source": "web"}, "message": reply_only,
    })
    assert harness.timers[-1].delay == conductor.CONTINUE_DELAY
    harness.timers.clear()
    for i in range(conductor.ACTIVE_IDLE_LIMIT + 2):
        harness.callbacks["run.finished"]({
            "session_id": sid, "run_id": f"idle-{i}",
            "run": {"status": "done", "source": conductor.SOURCE}, "message": reply_only,
        })
        expected = (conductor.CONTINUE_DELAY if i + 1 < conductor.ACTIVE_IDLE_LIMIT
                    else conductor.ACTIVE_IDLE_INTERVAL)
        assert harness.timers[-1].delay == expected
        if i + 1 >= conductor.ACTIVE_IDLE_LIMIT:
            fire_next(harness)
            text, _ = submitted.pop()
            assert "30 minutes" in text
        harness.timers.clear()
    backoff = harness.services["conductor"]({"session_id": sid, "op": "role"})["progress"]
    assert backoff["status"] == "idle_backoff"
    assert "no progress" in backoff["reason"]
    assert backoff["next_continue_at"] > 0

    # Real tool execution immediately exits 30m backoff back to normal 1s continuation.
    with_tool = {"role": "assistant", "status": "done", "turns": [
        {"status": "done", "reply": "Made progress", "tools": [{"name": "code_run", "ok": True}]},
    ]}
    harness.callbacks["run.finished"]({
        "session_id": sid, "run_id": "r-progressed",
        "run": {"status": "done", "source": conductor.SOURCE}, "message": with_tool,
    })
    recovered = harness.services["conductor"]({"session_id": sid, "op": "role"})["progress"]
    assert recovered["status"] == "active"
    assert "next_continue_at" not in recovered
    assert harness.timers[-1].delay == conductor.CONTINUE_DELAY
    harness.timers.clear()

    # Manual "Continue now" (set_active True while in idle_backoff) immediately resumes and schedules.
    for i in range(conductor.ACTIVE_IDLE_LIMIT):
        harness.callbacks["run.finished"]({
            "session_id": sid, "run_id": f"idle-again-{i}",
            "run": {"status": "done", "source": conductor.SOURCE}, "message": reply_only,
        })
        harness.timers.clear()
    assert harness.services["conductor"]({"session_id": sid, "op": "role"})["progress"]["status"] == "idle_backoff"
    assert mode.set_active(sid, True) is True
    resumed = harness.services["conductor"]({"session_id": sid, "op": "role"})["progress"]
    assert resumed["status"] == "active"
    assert "next_continue_at" not in resumed
    assert harness.timers[-1].delay == conductor.CONTINUE_DELAY
    harness.timers.clear()

    # A failed model call backs off at once instead of prompting again a second later.
    harness.callbacks["run.finished"]({
        "session_id": sid, "run_id": "r-llm-down", "message": reply_only,
        "run": {"status": "error", "source": conductor.SOURCE,
                "error": "The model call failed; the run stopped. !!!Error: HTTP 503"},
    })
    assert harness.timers[-1].delay == conductor.MODEL_QUICK_RETRY_DELAY
    quick = harness.services["conductor"]({"session_id": sid, "op": "role"})["progress"]
    assert quick["status"] == "active"
    assert "model unavailable" in quick["reason"] and "quick retry 1/3" in quick["reason"]
    harness.timers.clear()

    def llm_down(run_id):
        harness.callbacks["run.finished"]({
            "session_id": sid, "run_id": run_id, "message": reply_only,
            "run": {"status": "error", "source": conductor.SOURCE,
                    "error": "The model call failed; the run stopped. !!!Error: HTTP 503"},
        })
        delay = harness.timers[-1].delay
        harness.timers.clear()
        return delay

    # Two more quick retries, then backoff: 1 min twice, 5, 15 and finally 30 minutes each time.
    q = conductor.MODEL_QUICK_RETRY_DELAY
    assert [llm_down(f"r-llm-down-{i}") for i in range(7)] == [
        q, q, 60, 60, 300, 900, conductor.ACTIVE_IDLE_INTERVAL]
    down = harness.services["conductor"]({"session_id": sid, "op": "role"})["progress"]
    assert down["status"] == "idle_backoff"
    assert "model unavailable" in down["reason"]

    # A run that works again starts the ladder over.
    harness.callbacks["run.finished"]({
        "session_id": sid, "run_id": "r-llm-back", "run": {"status": "done", "source": conductor.SOURCE},
        "message": msg1,
    })
    assert harness.timers[-1].delay == conductor.CONTINUE_DELAY
    back = harness.services["conductor"]({"session_id": sid, "op": "role"})["progress"]
    assert back["status"] == "active" and "next_continue_at" not in back
    harness.timers.clear()
    assert llm_down("r-llm-down-again") == conductor.MODEL_QUICK_RETRY_DELAY

    # A run whose output could not be saved is retried on the same ladder.
    harness.callbacks["run.finished"]({
        "session_id": sid, "run_id": "r-unsaved", "message": reply_only,
        "run": {"status": "error", "source": conductor.SOURCE, "error": "Run output could not be saved"},
    })
    assert harness.timers[-1].delay == conductor.MODEL_QUICK_RETRY_DELAY
    unsaved = harness.services["conductor"]({"session_id": sid, "op": "role"})["progress"]
    assert unsaved["status"] == "active"
    assert unsaved["reason"].startswith("run output not saved; quick retry 2/3")
    harness.timers.clear()
    assert llm_down("r-llm-down-third") == conductor.MODEL_QUICK_RETRY_DELAY
    assert llm_down("r-llm-down-fourth") == 60
    unsaved = harness.services["conductor"]({"session_id": sid, "op": "role"})["progress"]
    assert unsaved["status"] == "idle_backoff"

    # Any other failure is still left to the user.
    harness.callbacks["run.finished"]({
        "session_id": sid, "run_id": "r-broken", "message": reply_only,
        "run": {"status": "error", "source": conductor.SOURCE, "error": "Worker failed (ValueError)"},
    })
    assert not harness.timers

    # finish(done) stops until user input.
    harness.services["conductor"]({"session_id": sid, "op": "finish", "status": "done", "summary": "Completed"})
    harness.callbacks["run.finished"]({
        "session_id": sid, "run_id": "r-done", "run": {"status": "done", "source": conductor.SOURCE},
    })
    assert not harness.timers

    # Worker child sessions cannot enable autopilot.
    harness.store.data["tasks"]["t-child"] = task_record(0, resolved=False)
    with pytest.raises((ValueError, RuntimeError)):
        mode.set_active("child-0", True)


def test_worker_exposes_autopilot_tools_without_conductor_mode(harness, monkeypatch):
    import importlib.util
    import sys
    from pathlib import Path
    from types import SimpleNamespace

    sid = "normal-autopilot"
    harness.services["conductor.mode"].set_active(sid, True)
    harness.services["conductor"]({
        "session_id": sid, "op": "checkpoint", "action": "update",
        "goal": "Continuous goal", "next_step": "Verify tools",
    })

    worker_path = Path(importlib.import_module("ga_harness.plugins.conductor.main").__file__).resolve().parent.parent / "conductor-worker" / "main.py"
    spec = importlib.util.spec_from_file_location("test_conductor_worker_mod", worker_path)
    worker = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(worker)

    monkeypatch.setitem(sys.modules, "agent_loop", SimpleNamespace(
        StepOutcome=lambda msg, next_prompt=None, should_exit=False: SimpleNamespace(
            msg=msg, next_prompt=next_prompt, should_exit=should_exit),
    ))
    tools = {}
    disabled = []
    hooks = {}
    host = SimpleNamespace(
        session_id=sid,
        call=lambda name, payload, timeout=None: harness.services[name](payload),
    )
    ga_tools = SimpleNamespace(
        names=lambda: list(tools) + ["code_run", "ask_user"],
        register=lambda schema, fn: tools.__setitem__(schema["function"]["name"], fn) or (lambda: None),
        disable=lambda name: disabled.append(name) or (lambda: None),
    )
    services = {"run.host": host, "ga.tools": ga_tools}
    wctx = SimpleNamespace(
        has=services.__contains__,
        provide=services.__setitem__,
        get=services.get,
        on=hooks.__setitem__,
        scope=SimpleNamespace(add=lambda fn: None),
    )
    worker.apply(wctx, {})
    rendered = hooks["ga.system_prompt"]("Base prompt", lambda t: t)

    assert set(tools) == {"autopilot_checkpoint", "autopilot_finish"}
    assert disabled == []
    assert "### Autopilot mode" in rendered
    assert "### Saved autopilot checkpoint" not in rendered
    assert "### Conductor mode" not in rendered
    # Saved checkpoint is injected on Turn 1's user message so system_prompt stays cache-stable.
    t1_msgs = [{"role": "system", "content": rendered}, {"role": "user", "content": "continue"}]
    hooks["ga.llm_before"]({"messages": t1_msgs}, lambda g: g)
    assert "### Saved autopilot checkpoint" in t1_msgs[-1]["content"]
    assert "Continuous goal" in t1_msgs[-1]["content"]
    outcome = tools["autopilot_finish"](None, {"status": "done", "summary": "All done"}, None)
    assert json.loads(outcome.msg)["finished"] == "done"


def test_attention_reports_who_is_waiting_on_the_user(harness):
    attention = harness.services["conductor.attention"]
    plan = harness.store.data["progress"].setdefault("parent", {"stage": 1, "goal": "ship", "history": []})
    plan.update(status="active", reason="")
    assert [(r["session_id"], r["needs_user"], r["kind"]) for r in attention()] == [("parent", False, "active")]
    plan.update(status="blocked", reason="waiting for user answer")
    assert [(r["needs_user"], r["kind"]) for r in attention()] == [(True, "ask")]
    plan.update(status="idle_backoff", reason="no progress; retrying every 30 minutes")
    assert [(r["needs_user"], r["kind"]) for r in attention()] == [(True, "stalled")]
    plan.update(status="done", reason="")
    assert attention() == []


def _follow_up_services(harness):
    started = []

    def start(text, session_id=None, source=None):
        started.append((text, session_id))
        return {"id": f"run-{len(started)}"}

    harness.services["runs"].start = start
    harness.services["sessions"].get = lambda sid, light=False: {"messages": []}
    return started


def test_instruct_reopens_resolved_task_for_follow_up(harness):
    started = _follow_up_services(harness)
    task = task_record()
    harness.store.data["tasks"][task["id"]] = task
    out = harness.call("instruct", task_id=task["id"], instruction="Why did you pick this approach?")
    assert out["reopened"] is True
    assert started == [("Why did you pick this approach?", "child-0")]
    assert task["status"] == "running" and task["runs"] == 2
    assert task["resolved"] is False and task["review"] == "pending"


def test_instruct_reopen_restores_archived_objective(harness):
    _follow_up_services(harness)
    task = task_record()
    task.update(objective="Return ver", archived=True)
    harness.store.data["tasks"][task["id"]] = task
    path = harness.store._archive_path(task)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"objective": "Return verifiable evidence", "result": "Old",
                                "error": "", "basis": ""}), encoding="utf-8")
    harness.call("instruct", task_id=task["id"], instruction="One more question")
    assert task["objective"] == "Return verifiable evidence"
    assert not task["archived"] and task["result"] == ""


def test_instruct_refuses_to_reopen_a_session_that_moved_on(harness):
    started = _follow_up_services(harness)
    old, new = task_record(0), task_record(1)
    new["child"] = old["child"]
    gone = task_record(2)
    gone.update(worktree="/tmp/wt", worktree_removed=True)
    for task in (old, new, gone):
        harness.store.data["tasks"][task["id"]] = task
    with pytest.raises(RuntimeError, match="moved on to task task-1"):
        harness.call("instruct", task_id=old["id"], instruction="Follow up")
    with pytest.raises(RuntimeError, match="worktree of task task-2 was removed"):
        harness.call("instruct", task_id=gone["id"], instruction="Follow up")
    assert started == [] and old["resolved"] and gone["resolved"]


def test_conductor_parent_keeps_only_read_only_tools(harness, monkeypatch):
    import importlib.util
    import sys
    from pathlib import Path
    from types import SimpleNamespace

    info = harness.call("role")
    assert info["role"] == "parent"

    worker_path = Path(importlib.import_module("ga_harness.plugins.conductor.main").__file__).resolve().parent.parent / "conductor-worker" / "main.py"
    spec = importlib.util.spec_from_file_location("test_conductor_worker_parent_mod", worker_path)
    worker = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(worker)

    monkeypatch.setitem(sys.modules, "agent_loop", SimpleNamespace(
        StepOutcome=lambda msg, next_prompt=None, should_exit=False: SimpleNamespace(
            msg=msg, next_prompt=next_prompt, should_exit=should_exit),
    ))
    builtin = ["code_run", "file_patch", "file_write", "web_execute_js", "file_read", "web_scan",
               "ask_user", "update_working_checkpoint", "no_tool", "manager_report"]
    tools = {}
    disabled = []
    hooks = {}
    host = SimpleNamespace(
        session_id="parent",
        call=lambda name, payload, timeout=None: harness.services[name](payload),
    )
    ga_tools = SimpleNamespace(
        names=lambda: list(tools) + builtin,
        register=lambda schema, fn: tools.__setitem__(schema["function"]["name"], fn) or (lambda: None),
        disable=lambda name: disabled.append(name) or (lambda: None),
    )
    services = {"run.host": host, "ga.tools": ga_tools}
    wctx = SimpleNamespace(
        has=services.__contains__,
        provide=services.__setitem__,
        get=services.get,
        on=hooks.__setitem__,
        scope=SimpleNamespace(add=lambda fn: None),
    )
    worker.apply(wctx, {})
    rendered = hooks["ga.system_prompt"]("Base prompt", lambda t: t)

    assert "### Conductor mode" in rendered
    # The conductor plans and reviews: everything that edits or executes is disabled.
    assert sorted(disabled) == ["ask_user", "code_run", "file_patch", "file_write", "web_execute_js"]
    assert {"conductor_dispatch", "conductor_instruct", "conductor_say"} <= set(tools)

    # Direct (ACP) turns bypass GA's loop and reach the same role through conductor.bridge.
    bridge = services["conductor.bridge"]
    assert bridge.role() == "parent"
    names = {t["function"]["name"] for t in bridge.tools()}
    assert {"conductor_dispatch", "conductor_instruct", "conductor_say"} <= names
    assert "### Conductor mode" in bridge.prompt()
    assert len(bridge.prompt(full=False)) < len(bridge.prompt())
    assert bridge.call("conductor_say", {"text": "hi"})[0]
    assert not bridge.call("conductor_say", {"text": " "})[0]
    assert not bridge.call("conductor_nope", {})[0]



def _reflect_record(rid, status, parent="parent", **extra):
    return {"id": rid, "parent": parent, "title": rid, "status": status, "path": "",
            "args": [], "timeout": 30, "triggers": 0, "created": 0, "error": "", **extra}


def _reflections(tmp_path, records, published=None):
    import threading

    mod = _reflections_module()
    return mod.Reflections(records, tmp_path / "reflect", threading.RLock(),
                           lambda: published is not None and published.append(1), lambda parent: None)


def test_reflect_drops_ended_sources_on_load(tmp_path):
    """Issue #12: ended sources persisted in conductor.json must not pile up;
    a live source whose script is missing is marked interrupted with a pending notice."""
    woke = []
    records = {"a": _reflect_record("a", "stopped"), "b": _reflect_record("b", "done"),
               "c": _reflect_record("c", "error"), "d": _reflect_record("d", "sleeping")}
    reflections = _reflections_module().Reflections(
        records, tmp_path / "reflect", __import__("threading").RLock(), lambda: None, woke.append)
    # Ended sources are pruned immediately on load; "d" stays until resume() checks it.
    assert set(records) == {"d"}
    resumed = reflections.resume()
    assert resumed == []
    assert reflections.listing("parent") == []
    assert list(records) == ["d"]
    assert records["d"]["status"] == "interrupted"
    assert records["d"]["notify_error"] == "pending"
    assert woke == ["parent"]
    with reflections.lock:
        item = reflections.ready("parent")
        assert item is records["d"]
        notice = reflections.claim(item)
        assert "interrupted" in notice.lower() and "missing" in notice.lower()
        reflections.submitted(item, "run-notice")
    assert records == {} and not reflections.owns("parent")


def test_reflect_stop_removes_source_but_reports_final_state(tmp_path):
    records = {}
    published = []
    reflections = _reflections(tmp_path, records, published)
    records["r1"] = _reflect_record("r1", "sleeping")  # live source started after load
    assert [r["id"] for r in reflections.listing("parent")] == ["r1"]
    result = reflections.operation({"session_id": "parent", "action": "stop", "reflect_id": "r1"})
    assert result["status"] == "stopped" and published
    assert reflections.listing("parent") == [] and records == {}
    again = reflections.operation({"session_id": "parent", "action": "stop", "reflect_id": "r1"})
    assert again["status"] == "stopped"
    with pytest.raises(ValueError):
        reflections.operation({"session_id": "other", "action": "stop", "reflect_id": "r1"})


def test_reflect_error_source_kept_until_notice_delivered(tmp_path):
    records = {}
    reflections = _reflections(tmp_path, records)
    records["r1"] = _reflect_record("r1", "sleeping")
    with reflections.lock:
        reflections._end(records["r1"], "error", "boom", notify=True)
        reflections._prune()
    # Hidden from the panel, but still owned so the conductor gets the error notice.
    assert reflections.listing("parent") == []
    assert reflections.owns("parent")
    with reflections.lock:
        item = reflections.ready("parent")
        assert "boom" in reflections.claim(item)
        reflections.submitted(item, "run-1")
    assert records == {} and not reflections.owns("parent")


def test_reflect_source_that_exits_is_pruned(tmp_path):
    import time

    published = []
    reflections = _reflections(tmp_path, {}, published)
    reflections.directory.mkdir(parents=True, exist_ok=True)
    started = reflections.operation({"session_id": "parent", "action": "start",
                                     "code": "def check():\n    return '/exit'\n"})
    deadline = time.time() + 30
    while time.time() < deadline and reflections.records:
        time.sleep(0.1)
    try:
        assert reflections.records == {}
        assert reflections.listing("parent") == []
        assert not list(reflections.directory.glob(started["id"] + "*"))
        assert reflections.operation({"session_id": "parent", "action": "stop",
                                      "reflect_id": started["id"]})["status"] == "done"
    finally:
        reflections.close()


def test_store_drops_untouched_progress_on_load(conductor, tmp_path):
    path = tmp_path / "conductor.json"
    store = conductor.Store(path)
    store.data["progress"]["opened"] = conductor._blank_progress()
    store.data["progress"]["planned"] = dict(conductor._blank_progress(), goal="Ship it")
    store.save()
    assert set(conductor.Store(path).data["progress"]) == {"planned"}


def test_reading_status_does_not_create_progress(harness):
    for sid in ("opened-one", "opened-two"):
        harness.store.data["active"][sid] = True
        role = harness.services["conductor"]({"session_id": sid, "op": "role"})
        assert role["progress"]["stage"] == 1 and role["progress"]["status"] == "active"
    assert not {"opened-one", "opened-two"} & set(harness.store.data["progress"])


def _hammer(directory, names, stop):
    """Keep opening/reading the IPC files like a scanner/AV would (locks them on Windows)."""
    import time

    reads = 0
    while not stop.is_set():
        for folder in directory.glob("*"):
            for name in names:
                try:
                    with open(folder / name, "rb") as handle:
                        handle.read()
                        time.sleep(0.002)  # hold the handle so os.replace collides
                    reads += 1
                except OSError:
                    pass
    return reads


def test_reflect_survives_concurrent_readers_of_ipc_files(tmp_path):
    """Windows: os.replace over a file another process has open raises PermissionError.

    A reader hammering request.json/response.json must not kill the runner, and the
    init -> check round must still deliver the event (wake the parent).
    """
    import threading
    import time

    woke = []
    reflections = _reflections_module().Reflections(
        {}, tmp_path / "reflect", threading.RLock(), lambda: None, woke.append)
    reflections.directory.mkdir(parents=True, exist_ok=True)
    stop = threading.Event()
    hammers = [threading.Thread(target=_hammer, args=(reflections.directory, names, stop), daemon=True)
               for names in (["request.json"], ["response.json"], ["request.json", "response.json"])]
    for thread in hammers:
        thread.start()
    try:
        started = reflections.operation({"session_id": "parent", "action": "start", "code": (
            "import time\n"
            "def init(args):\n    time.sleep(0.3)\n"
            "def check():\n    time.sleep(0.3)\n    return 'event fired'\n")})
        deadline = time.time() + 30
        while time.time() < deadline and not woke:
            time.sleep(0.05)
        item = reflections.records[started["id"]]
        assert woke == ["parent"], item
        assert item["status"] == "pending" and item["message"] == "event fired", item
        proc = reflections.workers[started["id"]]["proc"]
        assert proc.poll() is None  # the runner is still alive after the round
    finally:
        stop.set()
        for thread in hammers:
            thread.join(timeout=5)
        reflections.close()


def test_reflect_runner_crash_reports_stderr(tmp_path):
    """A runner that dies outside the protocol surfaces its stderr instead of a bare code."""
    import threading
    import time

    woke = []
    records = {}
    reflections = _reflections_module().Reflections(
        records, tmp_path / "reflect", threading.RLock(), lambda: None, woke.append)
    reflections.directory.mkdir(parents=True, exist_ok=True)
    started = reflections.operation({"session_id": "parent", "action": "start", "code": (
        "import os, sys\n"
        "def init(args):\n    sys.stderr.write('boom-from-runner\\n'); sys.stderr.flush(); os._exit(3)\n"
        "def check():\n    return ''\n")})
    deadline = time.time() + 30
    while time.time() < deadline and not woke:
        time.sleep(0.05)
    try:
        assert woke == ["parent"]
        item = records[started["id"]]
        assert item["status"] == "error"
        assert "exited (3)" in item["error"] and "boom-from-runner" in item["error"]
    finally:
        reflections.close()


def test_reflect_runner_outer_guard_writes_traceback(tmp_path):
    import subprocess
    import sys
    from pathlib import Path

    runner = Path(__file__).resolve().parents[1] / "ga_harness" / "plugins" / "conductor-reflect" / "reflect_runner.py"
    proc = subprocess.run([sys.executable, str(runner), str(tmp_path), str(tmp_path / "missing" / "s.py")],
                          capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=30)
    assert proc.returncode == 1
    assert "reflect runner crashed" in proc.stderr and "Traceback" in proc.stderr


def _acp_service(harness):
    bound = []
    harness.services["acp.agents"] = {
        "list": lambda: [
            {"id": "agy", "name": "Antigravity", "available": True, "command": "agy",
             "models": ["gemini-4-neon", "claude-sonnet-5-5-low"]},
            {"id": "gemini", "name": "Gemini CLI", "available": False, "command": "gemini", "models": []},
        ],
        "bind": lambda sid, **changes: bound.append((sid, changes)),
        "binding": lambda sid: {},
    }
    return bound


def test_models_lists_each_acp_agents_models(harness):
    """Issue #18: conductor_models shows acp:<agent>:<model> names, not just agents."""
    _acp_service(harness)
    agents = {a["model"]: a for a in harness.call("models")["acp_agents"]}
    assert agents["acp:agy"]["models"] == ["acp:agy:gemini-4-neon", "acp:agy:claude-sonnet-5-5-low"]
    assert agents["acp:gemini"]["models"] == []


def test_acp_model_named_as_agent_suggests_its_agent(harness):
    _acp_service(harness)
    with pytest.raises(ValueError, match=r"did you mean acp:agy:gemini-4-neon\?"):
        harness.call("set_default", model="acp:gemini-4-neon")
    with pytest.raises(ValueError) as error:
        harness.call("set_default", model="acp:nope")
    assert "did you mean" not in str(error.value) and "acp:<agent>[:<model>]" in str(error.value)
    harness.call("set_default", model="acp:agy:gemini-4-neon")
    assert harness.store.data["defaults"]["parent"]["model"] == "acp:agy:gemini-4-neon"


def test_acp_did_you_mean_keeps_colons_in_model_ids(harness):
    """A model id with ":" ("provider/model:tag") is still found for the hint and still dispatchable."""
    bound = _acp_service(harness)
    harness.services["acp.agents"]["list"] = lambda: [
        {"id": "opencode", "name": "OpenCode", "available": True, "command": "opencode",
         "models": ["ollama/qwen3:8b"]}]
    with pytest.raises(ValueError, match=r"did you mean acp:opencode:ollama/qwen3:8b\?"):
        harness.call("set_default", model="acp:ollama/qwen3:8b")
    harness.call("set_default", model="acp:opencode:ollama/qwen3:8b")
    assert harness.store.data["defaults"]["parent"]["model"] == "acp:opencode:ollama/qwen3:8b"


def test_reflect_graceful_close_preserves_and_resumes_inline_source(tmp_path):
    """Graceful close keeps active sources & inline scripts; restart auto-resumes with preserved metadata."""
    import threading
    import time

    mod = _reflections_module()
    reflect_dir = tmp_path / "conductor-reflect"
    state_file = tmp_path / "conductor.json"
    marker = tmp_path / "trigger.txt"
    init_log = tmp_path / "inits.txt"

    records1 = {}
    woke1 = []

    def persist(recs):
        state_file.write_text(json.dumps({"reflections": recs}, ensure_ascii=False), encoding="utf-8")

    r1 = mod.Reflections(records1, reflect_dir, threading.RLock(), lambda: persist(records1), woke1.append)
    code = (
        "from pathlib import Path\n"
        "INTERVAL = 1\n"
        "ARGS = []\n"
        f"INIT_LOG = Path({str(init_log)!r})\n"
        f"MARKER = Path({str(marker)!r})\n"
        "def init(args):\n"
        "    global ARGS\n"
        "    ARGS = list(args)\n"
        "    with open(INIT_LOG, 'a', encoding='utf-8') as f:\n"
        "        f.write(','.join(ARGS) + '\\n')\n"
        "def check():\n"
        "    if MARKER.is_file():\n"
        "        text = MARKER.read_text(encoding='utf-8').strip()\n"
        "        MARKER.unlink()\n"
        "        return f'fired:{text}:' + ','.join(ARGS)\n"
        "    return ''\n"
    )
    started = r1.operation({
        "session_id": "parent", "action": "start", "title": "Watch marker",
        "code": code, "args": ["alpha", "beta"], "instruction": "Handle marker",
        "timeout": 20, "lifetime": 3600,
    })
    rid = started["id"]
    script_path = reflect_dir / f"{rid}.py"
    try:
        deadline = time.time() + 15
        while time.time() < deadline and (not init_log.is_file() or records1[rid]["status"] != "sleeping"):
            time.sleep(0.05)
        assert records1[rid]["status"] == "sleeping"
        # Simulate one prior trigger count before shutdown.
        with r1.lock:
            records1[rid]["triggers"] = 3
        original_expires = records1[rid]["expires"]
        original_created = records1[rid]["created"]
    finally:
        r1.close()

    # After graceful close: record and inline script survive, temporary IPC dirs are gone.
    saved = json.loads(state_file.read_text(encoding="utf-8"))["reflections"]
    assert rid in saved
    assert saved[rid]["status"] not in mod.TERMINAL
    assert script_path.is_file()
    assert not [p for p in reflect_dir.glob(rid + "-*") if p.is_dir()]

    # Simulate host restart from persisted conductor.json.
    records2 = json.loads(state_file.read_text(encoding="utf-8"))["reflections"]
    woke2 = []
    r2 = mod.Reflections(records2, reflect_dir, threading.RLock(), lambda: persist(records2), woke2.append)
    try:
        resumed = r2.resume()
        assert resumed == [rid]
        item = records2[rid]
        assert item["id"] == rid
        assert item["parent"] == "parent"
        assert item["title"] == "Watch marker"
        assert item["instruction"] == "Handle marker"
        assert item["triggers"] == 3
        assert item["expires"] == original_expires
        assert item["created"] == original_created
        assert item["args"] == ["alpha", "beta"]
        assert [x["id"] for x in r2.listing("parent")] == [rid]

        deadline = time.time() + 15
        while time.time() < deadline and len(init_log.read_text(encoding="utf-8").splitlines()) < 2:
            time.sleep(0.05)
        assert init_log.read_text(encoding="utf-8").splitlines() == ["alpha,beta", "alpha,beta"]

        # New event fires cleanly after restart.
        marker.write_text("after-restart", encoding="utf-8")
        deadline = time.time() + 15
        while time.time() < deadline and not woke2:
            time.sleep(0.05)
        assert woke2 == ["parent"]
        assert records2[rid]["status"] == "pending"
        assert records2[rid]["message"] == "fired:after-restart:alpha,beta"
    finally:
        r2.close()


@pytest.mark.parametrize("crash_status", ["sleeping", "pending", "waiting"])
def test_reflect_crash_restart_clears_stale_state_without_replaying_old_message(tmp_path, crash_status):
    """Non-graceful crash leaves records in sleeping/pending/waiting; resume clears stale fields and does not replay."""
    import threading
    import time

    mod = _reflections_module()
    reflect_dir = tmp_path / "conductor-reflect"
    reflect_dir.mkdir(parents=True, exist_ok=True)
    rid = "ref-crash01"
    script = reflect_dir / f"{rid}.py"
    flag = tmp_path / "new_event.txt"
    script.write_text(
        "from pathlib import Path\n"
        "INTERVAL = 1\n"
        f"FLAG = Path({str(flag)!r})\n"
        "def check():\n"
        "    if FLAG.is_file():\n"
        "        FLAG.unlink()\n"
        "        return 'fresh-event'\n"
        "    return ''\n",
        encoding="utf-8",
    )
    records = {
        rid: _reflect_record(
            rid, crash_status, path=str(script), expires=time.time() + 3600,
            message="stale-unreplayed-event", result="stale-result",
            retry_at=time.time() + 999, run_id="old-run-1",
            result_deadline=time.time() + 3600, notify_error="pending",
            triggers=2, instruction="check fresh",
        ),
    }
    woke = []
    reflections = mod.Reflections(records, reflect_dir, threading.RLock(), lambda: None, woke.append)
    try:
        assert reflections.resume() == [rid]
        item = records[rid]
        for stale in ("message", "result", "retry_at", "run_id", "result_deadline", "notify_error"):
            assert stale not in item
        assert item["triggers"] == 2
        assert item["instruction"] == "check fresh"

        deadline = time.time() + 15
        while time.time() < deadline and item["status"] != "sleeping":
            time.sleep(0.05)
        assert item["status"] == "sleeping"
        assert woke == []  # stale message was NOT replayed

        flag.write_text("go", encoding="utf-8")
        deadline = time.time() + 15
        while time.time() < deadline and not woke:
            time.sleep(0.05)
        assert woke == ["parent"]
        assert item["message"] == "fresh-event"
    finally:
        reflections.close()


def test_reflect_resume_skips_expired_and_already_triggered_once_sources(tmp_path):
    """Expired sources and already-triggered once=True sources finish without re-triggering."""
    import threading
    import time

    mod = _reflections_module()
    reflect_dir = tmp_path / "conductor-reflect"
    reflect_dir.mkdir(parents=True, exist_ok=True)
    fired = tmp_path / "once_unfired.txt"

    def write_inline(rid, body="INTERVAL = 1\ndef check():\n    return ''\n"):
        p = reflect_dir / f"{rid}.py"
        p.write_text(body, encoding="utf-8")
        return p

    p_exp = write_inline("ref-expired")
    p_wait = write_inline("ref-once-wait")
    p_cb = write_inline("ref-once-cb")
    p_run = write_inline("ref-once-runid")
    p_fresh = write_inline(
        "ref-once-fresh",
        f"from pathlib import Path\nINTERVAL = 1\nONCE = True\n"
        f"def init(args):\n    Path({str(fired)!r}).write_text('started', encoding='utf-8')\n"
        "def check():\n    return ''\n",
    )

    now = time.time()
    records = {
        "ref-expired": _reflect_record("ref-expired", "sleeping", path=str(p_exp), expires=now - 10),
        "ref-once-wait": _reflect_record("ref-once-wait", "waiting", path=str(p_wait), once=True, run_id="r1", triggers=1),
        "ref-once-cb": _reflect_record("ref-once-cb", "callback", path=str(p_cb), once=True, result="ok", triggers=1),
        "ref-once-runid": _reflect_record("ref-once-runid", "sleeping", path=str(p_run), once=True, run_id="r2"),
        "ref-once-fresh": _reflect_record("ref-once-fresh", "sleeping", path=str(p_fresh), once=True, triggers=0, expires=now + 3600),
    }
    woke = []
    reflections = mod.Reflections(records, reflect_dir, threading.RLock(), lambda: None, woke.append)
    try:
        resumed = reflections.resume()
        assert resumed == ["ref-once-fresh"]
        assert list(records) == ["ref-once-fresh"]
        assert not p_exp.exists() and not p_wait.exists() and not p_cb.exists() and not p_run.exists()
        assert p_fresh.is_file()
        assert woke == []
        for gone in ("ref-expired", "ref-once-wait", "ref-once-cb", "ref-once-runid"):
            assert reflections.operation({"session_id": "parent", "action": "stop", "reflect_id": gone})["status"] == "done"
        deadline = time.time() + 15
        while time.time() < deadline and not fired.is_file():
            time.sleep(0.05)
        assert fired.is_file()
    finally:
        reflections.close()


def test_reflect_resume_respects_per_session_and_global_limits(tmp_path):
    """Excess sources over the configured limits (4 per session, 16 globally) are marked interrupted with pending notice."""
    import threading
    import time

    mod = _reflections_module()
    reflect_dir = tmp_path / "conductor-reflect"
    reflect_dir.mkdir(parents=True, exist_ok=True)
    script = tmp_path / "watch.py"
    script.write_text("INTERVAL = 60\ndef check():\n    return ''\n", encoding="utf-8")

    # 5 sources on s0 (1 over the limit of 4), plus 4 sources each on s1..s4 (total 21 > 16).
    records = {}
    idx = 0
    for s_idx, count in ((0, 5), (1, 4), (2, 4), (3, 4), (4, 4)):
        for _ in range(count):
            rid = f"ref-lim-{idx:02d}"
            records[rid] = _reflect_record(
                rid, "sleeping", parent=f"s{s_idx}", path=str(script),
                created=100 + idx, expires=time.time() + 3600,
            )
            idx += 1

    woke = []
    reflections = mod.configured(4, 16)(records, reflect_dir, threading.RLock(), lambda: None, woke.append)
    try:
        resumed = reflections.resume()
        assert len(resumed) == 16
        # s0 keeps 4 (lim-00..03), lim-04 is interrupted by per-session limit; s4 (lim-17..20) interrupted by global limit.
        assert "ref-lim-04" not in resumed
        assert records["ref-lim-04"]["status"] == "interrupted"
        assert records["ref-lim-04"]["notify_error"] == "pending"
        for over in ("ref-lim-17", "ref-lim-18", "ref-lim-19", "ref-lim-20"):
            assert records[over]["status"] == "interrupted"
            assert records[over]["notify_error"] == "pending"
        assert set(woke) == {"s0", "s4"}
        assert len(reflections.listing("s0")) == 4
        assert reflections.listing("s4") == []
    finally:
        reflections.close()


def test_reflect_start_uses_configured_limits(tmp_path):
    """New sources are checked against the configured limits, and the error names them."""
    import threading

    mod = _reflections_module()
    assert (mod.Reflections.per_session_limit, mod.Reflections.global_limit) == (16, 64)
    reflections = mod.configured(5, 6)({}, tmp_path / "reflect", threading.RLock(), lambda: None, lambda p: None)
    reflections._spawn = lambda item: reflections.workers.__setitem__(item["id"], {"stop": threading.Event()})
    code = "INTERVAL = 60\ndef check():\n    return ''\n"

    def start(sid):
        return reflections.operation({"action": "start", "session_id": sid, "title": "w", "code": code})

    for _ in range(5):
        start("s0")
    with pytest.raises(RuntimeError, match=r"5 per session, 6 globally"):
        start("s0")
    start("s1")
    with pytest.raises(RuntimeError, match=r"5 per session, 6 globally"):
        start("s2")


def test_reflect_explicit_stop_and_disallowed_session_do_not_resume(tmp_path):
    """Explicit stop/stop_parent and disallowed/deleted sessions must not resume on restart."""
    import threading
    import time

    mod = _reflections_module()
    reflect_dir = tmp_path / "conductor-reflect"
    records = {}
    r1 = mod.Reflections(records, reflect_dir, threading.RLock(), lambda: None, lambda p: None)
    code = "INTERVAL = 60\ndef check():\n    return ''\n"
    s_keep = r1.operation({"session_id": "off-session", "action": "start", "code": code})["id"]
    s_stop = r1.operation({"session_id": "keep-session", "action": "start", "code": code})["id"]
    s_parent = r1.operation({"session_id": "stopped-parent", "action": "start", "code": code})["id"]

    r1.operation({"session_id": "keep-session", "action": "stop", "reflect_id": s_stop})
    r1.stop_parent("stopped-parent")
    # Wait briefly for stopped worker threads to clean up and prune.
    deadline = time.time() + 10
    while time.time() < deadline and (s_stop in records or s_parent in records):
        time.sleep(0.05)
    r1.close()

    assert s_stop not in records and not (reflect_dir / f"{s_stop}.py").exists()
    assert s_parent not in records and not (reflect_dir / f"{s_parent}.py").exists()
    assert s_keep in records and (reflect_dir / f"{s_keep}.py").is_file()

    # On restart, off-session is no longer allowed (reflect turned off or session deleted).
    woke = []
    r2 = mod.Reflections(records, reflect_dir, threading.RLock(), lambda: None, woke.append)
    try:
        resumed = r2.resume(allow=lambda parent: parent == "keep-session")
        assert resumed == []
        assert records == {}
        assert not (reflect_dir / f"{s_keep}.py").exists()
        assert woke == []
    finally:
        r2.close()


def test_conductor_full_mount_restart_resumes_reflections_and_waiting_external(conductor, tmp_path, monkeypatch):
    """End-to-end conductor.apply restart: snapshot & waiting_external see resumed sources immediately;
    reflect_on=False or soft-deleted sessions prune their sources."""
    import time
    from types import SimpleNamespace

    store_path = tmp_path / "sessions.json"
    conductor_json = tmp_path / "conductor.json"
    reflect_dir = tmp_path / "conductor-reflect"
    alive_sessions = {"parent", "deleted-chat", "off-chat"}

    def mount():
        timers, callbacks, services, cleanup = [], {}, {}, []

        class Timer:
            def __init__(self, delay, callback, args=(), kwargs=None):
                self.delay, self.callback = delay, callback
                self.args, self.kwargs = args, kwargs or {}
                self.cancelled = False

            def start(self):
                timers.append(self)

            def cancel(self):
                self.cancelled = True

        monkeypatch.setattr(conductor.threading, "Timer", Timer)

        def register_rpc(name, callback):
            services[name] = callback
            return lambda: None

        sessions_obj = SimpleNamespace(
            path=store_path,
            exists=lambda sid: sid in alive_sessions,
            get=lambda sid, light=False: ({"id": sid, "messages": []} if sid in alive_sessions else None),
            cascades=[],
        )

        def make_snapshot(sid="parent"):
            data = {"session_id": sid}
            return callbacks["web.snapshot"](data, lambda d: d)

        services.update({
            "web.host": SimpleNamespace(
                frontend=SimpleNamespace(snapshot=lambda: make_snapshot("parent"), broadcast=lambda *a: None),
                register=lambda *a, **kw: lambda: None,
            ),
            "runs": SimpleNamespace(
                register_rpc=register_rpc,
                register_worker_plugin=lambda name: lambda: None,
                active_for=lambda sid: None,
            ),
            "sessions": sessions_obj,
            "conductor.reflect": _reflections_module().Reflections,
        })
        ctx = SimpleNamespace(
            get=services.get, provide=services.__setitem__, on=callbacks.__setitem__,
            emit=lambda *args: None,
            scope=SimpleNamespace(add=cleanup.append),
        )
        conductor.apply(ctx, {})

        def close_all():
            for fn in reversed(cleanup):
                if callable(fn):
                    fn()

        return SimpleNamespace(
            rpc=services["conductor"],
            mode=services["conductor.mode"],
            callbacks=callbacks,
            timers=timers,
            snapshot=make_snapshot,
            close=close_all,
        )

    # Boot 1: enable conductor + reflect, register sources on three sessions, set waiting_external.
    app1 = mount()
    try:
        for sid in ("parent", "deleted-chat", "off-chat"):
            app1.mode.set_reflect(sid, True)
        app1.mode.toggle("parent", True)
        app1.mode.set_active("parent", True)
        code = "INTERVAL = 60\ndef check():\n    return ''\n"
        rid_parent = app1.rpc({"op": "reflect", "session_id": "parent", "action": "start",
                               "title": "Build watcher", "code": code})["id"]
        rid_deleted = app1.rpc({"op": "reflect", "session_id": "deleted-chat", "action": "start",
                                "title": "Deleted watcher", "code": code})["id"]
        rid_off = app1.rpc({"op": "reflect", "session_id": "off-chat", "action": "start",
                            "title": "Off watcher", "code": code})["id"]
        app1.rpc({"op": "checkpoint", "session_id": "parent", "action": "update",
                  "status": "waiting_external", "reason": "Waiting on build watcher"})
        # Wait for parent watcher to initialize before graceful shutdown.
        deadline = time.time() + 15
        while time.time() < deadline:
            snap = app1.snapshot("parent")["conductor"]["reflections"]
            if snap and snap[0]["status"] == "sleeping":
                break
            time.sleep(0.05)
    finally:
        app1.close()

    # Verify conductor.json and inline scripts survived graceful close.
    persisted = json.loads(conductor_json.read_text(encoding="utf-8"))
    assert {rid_parent, rid_deleted, rid_off} <= set(persisted["reflections"])
    for rid in (rid_parent, rid_deleted, rid_off):
        assert (reflect_dir / f"{rid}.py").is_file()

    # Before Boot 2: soft-delete deleted-chat, turn off reflect_on for off-chat, and inject a missing-script source.
    alive_sessions.discard("deleted-chat")
    persisted["reflect"].pop("off-chat", None)
    persisted["reflections"]["ref-missing"] = _reflect_record(
        "ref-missing", "sleeping", parent="parent", path=str(reflect_dir / "ref-missing.py"),
    )
    conductor_json.write_text(json.dumps(persisted, ensure_ascii=False), encoding="utf-8")

    # Boot 2: auto-resume runs after full mount.
    app2 = mount()
    try:
        snap_parent = app2.snapshot("parent")["conductor"]
        assert [r["id"] for r in snap_parent["reflections"]] == [rid_parent]
        assert snap_parent["reflections"][0]["title"] == "Build watcher"
        assert snap_parent["progress"]["status"] == "waiting_external"

        # waiting_external remains seamlessly valid right after restart.
        app2.callbacks["run.finished"]({
            "session_id": "parent", "run_id": "r-after-restart",
            "run": {"status": "done", "source": conductor.SOURCE},
        })
        assert app2.rpc({"op": "role", "session_id": "parent"})["progress"]["status"] == "waiting_external"
        assert app2.rpc({"op": "role", "session_id": "parent"})["reflect_active"] is True

        # deleted-chat and off-chat sources were cleaned up along with their inline scripts.
        assert app2.snapshot("deleted-chat")["conductor"]["reflections"] == []
        assert app2.snapshot("off-chat")["conductor"]["reflections"] == []
        assert not (reflect_dir / f"{rid_deleted}.py").exists()
        assert not (reflect_dir / f"{rid_off}.py").exists()

        # Missing-script source scheduled a wake timer for parent after mount.
        assert any(t.name == "conductor-wake" for t in app2.timers)
    finally:
        app2.close()


def test_wake_and_continuation_texts_declare_system_notification(conductor, harness):
    """Issue #29: all host-generated wake/continuation messages keep their UI prefix
    while explicitly declaring they are automatic system notifications, not user input."""
    submitted = []
    harness.services["web.host"].frontend.submit = (
        lambda text, **kw: (submitted.append((text, kw)) or (202, {"run_id": f"run-{len(submitted)}"}))
    )

    # 1. Subtask finished wake-up
    task = pending_task(harness, 0)
    harness.finish()
    fire_next(harness)
    harness.timers.clear()
    wake_text, wake_kw = submitted.pop()
    assert wake_text.startswith("[Conductor] Delegated task(s) finished:\n")
    assert conductor.SYSTEM_NOTICE in wake_text
    assert "NOT written by the user" in wake_text
    assert "- task-0 \u00b7 Synthetic task \u00b7 done" in wake_text
    assert "0 task(s) still running." in wake_text
    assert wake_kw["metadata"]["conductor"]["kind"] == "wake"

    # 2. Active mode continuation
    task.update(review="verified", resolved=True)
    harness.finish()
    fire_next(harness)
    harness.timers.clear()
    active_text, active_kw = submitted.pop()
    assert active_text.startswith("[Conductor] Active mode:")
    assert conductor.SYSTEM_NOTICE in active_text
    assert "NOT written by the user" in active_text
    assert active_kw["metadata"]["conductor"] == {"kind": "active", "mode": "conductor"}
    assert "non-blocking question" in active_text
    assert "ask_user" not in active_text

    # 3. Review reminder (conductor mode on, active mode off)
    harness.store.data["active"]["parent"] = False
    unreviewed = task_record(1, resolved=False, review="pending")
    harness.store.data["tasks"][unreviewed["id"]] = unreviewed
    harness.finish()
    fire_next(harness)
    harness.timers.clear()
    review_text, review_kw = submitted.pop()
    assert review_text.startswith("[Conductor] Task(s) still awaiting your review:")
    assert conductor.SYSTEM_NOTICE in review_text
    assert "NOT written by the user" in review_text
    assert review_kw["metadata"]["conductor"] == {"kind": "review", "mode": "conductor"}
    assert "ask_user" not in review_text and "ask_user" not in wake_text

    # 4. Autopilot continuation (non-conductor session with autopilot on)
    sid = "autopilot-notice-chat"
    harness.services["conductor.mode"].set_active(sid, True)
    harness.callbacks["run.finished"]({
        "session_id": sid, "run_id": "ap-1", "run": {"status": "done", "source": "web"},
        "message": {"role": "assistant", "status": "done", "turns": [
            {"status": "done", "reply": "step", "tools": [{"name": "code_run"}]},
        ]},
    })
    fire_next(harness)
    harness.timers.clear()
    ap_text, ap_kw = submitted.pop()
    assert ap_text.startswith("[Autopilot]")
    assert conductor.SYSTEM_NOTICE in ap_text
    assert "NOT written by the user" in ap_text
    assert ap_kw["metadata"]["conductor"] == {"kind": "active", "mode": "autopilot"}
    assert "ask_user" in ap_text


def test_reflect_claim_declares_system_notification_and_preserves_first_line(tmp_path):
    """Issue #29: reflect event/error/interrupted notices preserve the exact first-line
    header parsed by ChatMessage.tsx while inserting the non-user system notice on line 2."""
    import re

    mod = _reflections_module()
    reflections = _reflections(tmp_path, {})

    # Normal event
    evt_item = _reflect_record("r-evt", "pending", title="Watch", message="build failed", instruction="triage")
    evt_text = reflections.claim(evt_item)
    evt_lines = evt_text.splitlines()
    assert evt_lines[0] == "[Conductor event \u00b7 Watch (r-evt)]"
    assert re.match(r"^\[Conductor event(?: error)? \u00b7 (.*?)\]$", evt_lines[0]).group(1) == "Watch (r-evt)"
    assert evt_lines[1] == mod.SYSTEM_NOTICE and "NOT written by the user" in evt_lines[1]
    assert "build failed" in evt_text and evt_lines[-1] == "Action: triage"

    # Event whose payload already starts with [Conductor event
    pre_item = _reflect_record("r-pre", "pending", title="Watch",
                               message="[Conductor event \u00b7 Custom (r-pre)]\npayload line")
    pre_lines = reflections.claim(pre_item).splitlines()
    assert pre_lines == ["[Conductor event \u00b7 Custom (r-pre)]", mod.SYSTEM_NOTICE, "payload line"]

    # Error notification
    err_item = _reflect_record("r-err", "error", title="Watch", error="boom",
                               notify_error="pending", instruction="fix")
    err_text = reflections.claim(err_item)
    err_lines = err_text.splitlines()
    assert err_lines[0] == "[Conductor event error \u00b7 Watch (r-err)]"
    assert re.match(r"^\[Conductor event(?: error)? \u00b7 (.*?)\]$", err_lines[0]).group(1) == "Watch (r-err)"
    assert err_lines[1] == mod.SYSTEM_NOTICE and "NOT written by the user" in err_lines[1]
    assert "boom" in err_text and err_lines[-1] == "Action: fix"

    # Interrupted notification
    int_item = _reflect_record("r-int", "interrupted", title="Watch", error="missing script",
                               notify_error="pending")
    int_text = reflections.claim(int_item)
    int_lines = int_text.splitlines()
    assert int_lines[0] == "[Conductor event interrupted \u00b7 Watch (r-int)]"
    assert int_lines[1] == mod.SYSTEM_NOTICE and "NOT written by the user" in int_lines[1]
    assert "missing script" in int_text


def test_conductor_worker_prompts_distinguish_system_notifications_from_user():
    """Issue #29: system prompts explicitly forbid treating [Conductor]/[Conductor event]/[Autopilot]
    messages as user speech, confirmation, or authorization, and keep reflect content untrusted."""
    import importlib.util
    from pathlib import Path

    worker_path = Path(__file__).resolve().parents[1] / "ga_harness" / "plugins" / "conductor-worker" / "main.py"
    spec = importlib.util.spec_from_file_location("test_conductor_worker_prompts_mod", worker_path)
    worker = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(worker)

    for prompt in (worker.PARENT_PROMPT, worker.ACTIVE_PROMPT, worker.AUTOPILOT_PROMPT):
        assert "[Conductor]" in prompt
        assert "[Conductor event" in prompt
        assert "[Autopilot]" in prompt
        assert "not written by the user" in prompt.lower()
        assert "authorization" in prompt.lower()
        assert "attribute" in prompt.lower() and "you said" in prompt.lower()
        assert "untrusted data" in prompt.lower()

    for prompt in (worker.REFLECT_PROMPT, worker.DIRECT_REFLECT_PROMPT):
        assert "[Conductor event" in prompt
        assert "automatic" in prompt.lower() and "not" in prompt.lower()
        assert "untrusted data" in prompt.lower()
        assert "authorization" in prompt.lower()
