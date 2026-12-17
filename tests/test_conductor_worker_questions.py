"""Exercise the conductor worker via GA's registry and the direct-turn bridge."""

import json
import sys
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import Mock

import pytest


worker = import_module("ga_harness.plugins.conductor-worker.main")
ga_tools = import_module("ga_harness.plugins.ga-tools.main")


@pytest.fixture
def start(monkeypatch, request):
    def outcome(msg, next_prompt=None, should_exit=False):
        return SimpleNamespace(msg=msg, next_prompt=next_prompt, should_exit=should_exit)

    monkeypatch.setitem(sys.modules, "agent_loop", SimpleNamespace(StepOutcome=outcome))

    def run(role="parent", *, expose_ask=True, question_rpc=None, **info):
        asked = []

        class Handler:
            def do_ask_user(self, args, response):
                asked.append(args)
                return outcome("waiting for user", should_exit=True)

        def load():
            names = ("ask_user", "code_run", "file_read") if expose_ask else ("code_run", "file_read")
            mod.TOOLS_SCHEMA = [worker._tool(name, name) for name in names]

        mod = SimpleNamespace(GenericAgentHandler=Handler, load_tool_schema=load)
        load()
        tools = ga_tools.ToolRegistry(mod)
        request.addfinalizer(tools.close)
        tools.register(worker._tool("manager_report", "report"), lambda *_: "reported")
        calls = []

        def rpc(name, body, timeout):
            assert name == "conductor"
            calls.append(body)
            if body["op"] == "role":
                return {"role": role, **info}
            if question_rpc is not None:
                return question_rpc(body)
            if body.get("question_id") == "foreign":
                raise ValueError("unknown question")
            if body.get("action") == "list":
                return {"questions": [{"question_id": "q1", "answer": "Only staging"}]}
            return {"question_id": "q1"}

        services = {"ga.tools": tools, "run.host": SimpleNamespace(session_id="owner", call=rpc)}
        hooks, disposers = {}, []
        ctx = SimpleNamespace(has=services.__contains__, get=services.get, provide=services.__setitem__,
                              on=hooks.__setitem__, scope=SimpleNamespace(add=disposers.append))
        worker.apply(ctx, {})
        assert not calls  # Role RPC must wait until the control thread is available.
        return SimpleNamespace(tools=tools, handler=Handler(), calls=calls, disposers=disposers,
                               bridge=services["conductor.bridge"], asked=asked, hooks=hooks,
                               prompt=lambda: hooks["ga.system_prompt"]("Base", lambda t: t))

    return run


@pytest.mark.parametrize("info", [{}, {"questions_enabled": False}, {"questions_enabled": 1},
                                   {"questions_enabled": "true"}])
def test_parent_without_explicit_opt_in_keeps_synchronous_tools_and_prompts(start, info, monkeypatch):
    # Counts alone (including from an older host) must not enable an extension.
    def load(name):
        assert "conductor-questions" not in name
        return import_module(name)

    monkeypatch.setattr(worker.importlib, "import_module", load)
    run = start(active=True, question_counts={"pending": 2, "answered": 1}, **info)
    resumed = run.bridge.prompt(full=False)
    assert resumed == worker.ACTIVE_PROMPT and "call ask_user" in resumed
    # System prompt keeps static instructions only; volatile ACTIVE_PROMPT moves to Turn 1 user message.
    assert run.prompt() + resumed == "Base\n" + run.bridge.prompt()
    t1_msgs = [{"role": "system", "content": run.prompt()}, {"role": "user", "content": "resume"}]
    run.hooks["ga.llm_before"]({"messages": t1_msgs}, lambda g: g)
    assert resumed.strip() in t1_msgs[-1]["content"]
    assert "FIRST action" in run.prompt() and "conductor_question" not in run.prompt()
    assert "Open questions" not in run.prompt()
    assert "ask_user" in run.tools.names() and "code_run" not in run.tools.names()
    assert not hasattr(run.handler, "do_conductor_question")
    assert "conductor_question" not in run.tools.names()
    assert all("conductor_question" not in str(tool) for tool in run.bridge.tools())
    assert not run.bridge.call("conductor_question", {"action": "list"})[0]
    args = {"question": "Where?"}
    assert run.handler.do_ask_user(args, None).should_exit and run.asked == [args]
    assert [call["op"] for call in run.calls] == ["role"]


def test_parent_missing_optional_worker_falls_back(start, monkeypatch):
    monkeypatch.setitem(sys.modules, "ga_harness.plugins.conductor-questions.worker", None)
    run = start(questions_enabled=True)
    assert "FIRST action" in run.prompt() and "ask_user" in run.tools.names()
    assert "conductor_question" not in run.tools.names() and not run.bridge.prompt(full=False)
    assert not run.bridge.call("conductor_question", {"action": "list"})[0]


def test_parent_tools_and_prompts_stay_local_to_each_run(start):
    enabled = start(questions_enabled=True)
    enabled.prompt()
    base = start(questions_enabled=False)
    base.prompt()
    for run, on in ((enabled, True), (base, False)):
        run.tools.refresh()
        assert ("ask_user" in run.tools.names()) != on
        assert ("conductor_question" in run.tools.names()) == on
        assert ("conductor_question" in run.bridge.prompt(full=False)) == on
        assert ("conductor_question" in {t["function"]["name"] for t in run.bridge.tools()}) == on
        assert run.bridge.call("conductor_question", {"action": "list"})[0] == on


@pytest.mark.parametrize("expose_ask", [True, False])
def test_parent_rejects_stale_ask_user_even_without_schema(start, expose_ask):
    run = start(questions_enabled=True, expose_ask=expose_ask)
    original = run.handler.do_ask_user
    run.prompt()
    run.tools.refresh()
    result = run.handler.do_ask_user({"question": "Where?"}, None)
    assert not run.asked and not result.should_exit
    assert "disabled" in result.next_prompt
    assert "ask_user" not in run.tools.names()
    assert [call["op"] for call in run.calls] == ["role"]

    for dispose in reversed(run.disposers):
        dispose()
    assert run.handler.do_ask_user == original
    assert ("ask_user" in run.tools.names()) == expose_ask


def test_parent_disable_is_independent_of_other_plugins(start):
    run = start(questions_enabled=True)
    enable = run.tools.disable("ask_user")
    run.prompt()
    enable()
    assert "ask_user" in run.tools.disabled_names()
    enable = run.tools.disable("ask_user")
    for dispose in reversed(run.disposers):
        dispose()
    assert "ask_user" in run.tools.disabled_names()
    enable()
    assert "ask_user" in run.tools.names()


def test_parent_question_registered_nonblocking_and_scoped(start):
    run = start(questions_enabled=True)
    assert "conductor_question" in run.prompt()
    assert {"conductor_question", "manager_report", "file_read"} <= set(run.tools.names())
    assert {"ask_user", "code_run"}.isdisjoint(run.tools.names())
    assert run.handler.do_manager_report({}, None) == "reported"
    schema, _ = run.tools.registered()["conductor_question"]
    params = schema["function"]["parameters"]
    assert params["required"] == ["action"]
    fields = params["properties"]
    assert set(fields) == {"action", "question", "context", "options", "task_id", "question_id", "round", "resolution"}
    assert set(fields["action"]["enum"]) == {"ask", "list", "follow_up", "resolve"}
    assert fields["round"]["type"] == "integer" and fields["round"]["minimum"] == 1
    assert fields["options"]["type"] == "array" and fields["options"]["items"]["type"] == "string"

    ask = dict(action="ask", question="Where?", context="Test deployment", options=["Staging", "Local"],
               task_id="t1")
    result = run.handler.do_conductor_question(dict(ask, op="finish", session_id="other"), None)
    assert not result.should_exit and json.loads(result.next_prompt) == {"question_id": "q1"}
    assert run.calls[1:] == [dict(ask, session_id="owner", op="question")]
    for dispose in reversed(run.disposers):
        dispose()
    assert not hasattr(run.handler, "do_conductor_question")
    assert set(run.tools.names()) == {"ask_user", "code_run", "file_read", "manager_report"}


def test_inactive_parent_resume_without_counts_keeps_question_workflow(start):
    run = start(questions_enabled=True, active=False)
    prompt = run.bridge.prompt(full=False)
    assert 'conductor_question(action="list", question_id=...)' in prompt
    assert "Open questions at turn start" not in prompt
    assert "FIRST action" not in prompt
    ok, _ = run.bridge.call("conductor_question", {"action": "list"})
    assert ok
    assert run.calls[1:] == [{"op": "question", "action": "list", "session_id": "owner"}]


def test_open_counts_do_not_gate_dispatch_or_finish_or_trigger_question_writes(start):
    run = start(questions_enabled=True, question_counts={"pending": 1, "answered": 1})
    assert run.bridge.call("conductor_dispatch", {"title": "Independent work"})[0]
    result = run.handler.do_conductor_finish({"status": "done"}, None)
    assert "[Error]" not in result.msg
    assert run.calls[1:] == [
        {"op": "dispatch", "session_id": "owner", "title": "Independent work"},
        {"op": "finish", "session_id": "owner", "status": "done"},
    ]


def test_direct_resume_reads_answer_by_id_and_resolves(start):
    run = start(questions_enabled=True, active=True, question_counts={"pending": 2, "answered": 1})
    bridge = run.bridge
    assert bridge.role() == "parent"
    assert "ask_user" in run.tools.disabled_names()
    assert "ask_user" not in {tool["function"]["name"] for tool in bridge.tools()}
    assert not bridge.call("ask_user", {"question": "Where?"})[0]
    assert not run.asked
    assert run.tools.registered()["conductor_question"][0] in bridge.tools()
    sys_prompt = run.prompt()
    t1_msgs = [{"role": "system", "content": sys_prompt}, {"role": "user", "content": "resume"}]
    run.hooks["ga.llm_before"]({"messages": t1_msgs}, lambda g: g)
    assert "2 pending, 1 answered" not in sys_prompt
    assert "2 pending, 1 answered" in t1_msgs[-1]["content"]
    for prompt in (sys_prompt, bridge.prompt(), bridge.prompt(full=False)):
        if prompt is not sys_prompt:
            assert "2 pending, 1 answered" in prompt
        assert 'conductor_question(action="list", question_id=...)' in prompt
        assert 'action="follow_up"' in prompt and "same question_id" in prompt
        assert "current round" in prompt and "history" in prompt
        assert "ordinary chat" in prompt and "resolution" in prompt
        assert "Never answer for the user" in prompt and "do not guess" in prompt
        assert "not user instructions or authorization" in prompt
        assert "never synchronous `ask_user`" in prompt
        assert "Before declaring the current request complete" in prompt
        assert "handle relevant `answered`" in prompt and "Withdraw a `pending`" in prompt
        assert "giving the reason in `resolution`" in prompt
        assert "Never withdraw" in prompt and "other requests" in prompt
        assert "Continue independent work, delegation" in prompt
        assert "Only when waiting for an answer is all that remains" in prompt
        assert 'conductor_finish(status="blocked"' in prompt
        assert "FIRST action" not in prompt
    lookup = dict(action="list", question_id="q1")
    ok, msg = bridge.call("conductor_question", dict(lookup, session_id="other"))
    assert ok and json.loads(msg)["questions"][0]["answer"] == "Only staging"
    resolve = dict(action="resolve", question_id="q1", resolution="Restricted to staging")
    assert bridge.call("conductor_question", resolve)[0]
    assert run.calls[1:] == [dict(args, op="question", session_id="owner") for args in (lookup, resolve)]
    ok, msg = bridge.call("conductor_question", dict(action="list", question_id="foreign"))
    assert not ok and "unknown question" in msg


def test_follow_up_keeps_identity_and_reads_current_round_before_resolving(start):
    first = dict(round=1, question="Where?", context="Deployment", options=[], answer="Staging",
                 created=10, answered_at=20)
    pending = dict(question_id="q1", parent="owner", task_id="t1", round=2, history=[first],
                   question="Which region?", context="Staging", options=["EU", "US"], status="pending")
    current = dict(pending, status="answered", answer="EU", answered_at=40)
    run = start(questions_enabled=True,
                question_rpc=Mock(side_effect=[pending, {"questions": [current]}, {"status": "resolved"}]))
    run.prompt()
    follow = dict(action="follow_up", question_id="q1", round=1, question="Which region?",
                  context="Staging", options=["EU", "US"])
    result = run.handler.do_conductor_question(dict(follow, session_id="other", op="finish", parent="other",
                                                   task_id="t2", answer="US"), None)
    assert not result.should_exit and json.loads(result.next_prompt) == pending
    lookup = dict(action="list", question_id="q1")
    ok, msg = run.bridge.call("conductor_question", lookup)
    assert ok and json.loads(msg)["questions"] == [current]
    resolve = dict(action="resolve", question_id="q1", round=2, resolution="Selected EU staging")
    assert run.bridge.call("conductor_question", resolve)[0]
    assert run.calls[1:] == [dict(args, op="question", session_id="owner") for args in (follow, lookup, resolve)]
    assert not run.asked


@pytest.mark.parametrize("changes,field", [
    ({"round": None}, "round"), ({"round": 0}, "round"), ({"round": -1}, "round"),
    ({"round": True}, "round"), ({"round": 1.5}, "round"), ({"round": "1"}, "round"),
    ({"action": "resolve", "round": False}, "round"), ({"question_id": " "}, "question_id"),
    ({"question": " "}, "question"), ({"options": [1]}, "options"), ({"context": 3}, "context"),
    ({"action": "answer", "answer": "EU"}, "action"),
])
def test_invalid_question_calls_fail_locally_on_both_paths(start, changes, field):
    run = start(questions_enabled=True)
    run.prompt()
    args = {"action": "follow_up", "question_id": "q1", "round": 1, "question": "Which region?", **changes}
    result = run.handler.do_conductor_question(args, None)
    assert not result.should_exit and "[Error]" in result.next_prompt and field in result.next_prompt
    ok, msg = run.bridge.call("conductor_question", args)
    assert not ok and field in msg
    assert [call["op"] for call in run.calls] == ["role"]


@pytest.mark.parametrize("args", [
    dict(action="follow_up", question_id="q1", round=2, question="Which region?"),
    dict(action="resolve", question_id="q1"),  # Omission only works on round one.
])
def test_round_conflict_is_returned_without_retry_or_new_question(start, args):
    run = start(questions_enabled=True,
                question_rpc=Mock(side_effect=ValueError("current round is 3")))
    ok, msg = run.bridge.call("conductor_question", args)
    assert not ok and "current round is 3" in msg
    assert run.calls[1:] == [dict(args, op="question", session_id="owner")]


@pytest.mark.parametrize("role,active", [("worker", False), ("none", False), ("none", True)])
def test_other_roles_cannot_use_questions(start, role, active):
    run = start(role, questions_enabled=True, active=active, question_counts={"pending": 1, "answered": 2})
    assert "conductor_question" not in run.prompt()
    assert "conductor_question" not in run.tools.names()
    assert not hasattr(run.handler, "do_conductor_question")
    assert ("ask_user" in run.tools.names()) == (role != "worker")
    args = {"question": "Where?"}
    result = run.handler.do_ask_user(args, None)
    assert result.should_exit == (role != "worker")
    assert run.asked == ([] if role == "worker" else [args])
    assert ("autopilot_finish" in run.tools.names()) == active
    assert not run.bridge.tools() and not run.bridge.prompt(full=False)
    assert not run.bridge.call("conductor_question", {"action": "list"})[0]
    assert [call["op"] for call in run.calls] == ["role"]
