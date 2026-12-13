"""Exercise the conductor worker via GA's registry and the direct-turn bridge."""

import json
import sys
from importlib import import_module
from types import SimpleNamespace

import pytest


worker = import_module("ga_harness.plugins.conductor-worker.main")
ga_tools = import_module("ga_harness.plugins.ga-tools.main")


@pytest.fixture
def start(monkeypatch, request):
    def outcome(msg, next_prompt=None, should_exit=False):
        return SimpleNamespace(msg=msg, next_prompt=next_prompt, should_exit=should_exit)

    monkeypatch.setitem(sys.modules, "agent_loop", SimpleNamespace(StepOutcome=outcome))

    def run(role="parent", **info):
        class Handler:
            pass

        def load():
            mod.TOOLS_SCHEMA = [worker._tool(name, name) for name in ("ask_user", "code_run", "file_read")]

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
                               bridge=services["conductor.bridge"],
                               prompt=lambda: hooks["ga.system_prompt"]("Base", lambda t: t))

    return run


def test_parent_question_registered_nonblocking_and_scoped(start):
    run = start()
    assert "conductor_question" in run.prompt()
    assert {"conductor_question", "manager_report", "file_read"} <= set(run.tools.names())
    assert "code_run" not in run.tools.names()
    assert run.handler.do_manager_report({}, None) == "reported"
    schema, _ = run.tools.registered()["conductor_question"]
    params = schema["function"]["parameters"]
    assert params["required"] == ["action"]
    fields = params["properties"]
    assert set(fields) == {"action", "question", "context", "options", "task_id", "question_id", "resolution"}
    assert set(fields["action"]["enum"]) == {"ask", "list", "resolve"}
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
    run = start(active=False)
    prompt = run.bridge.prompt(full=False)
    assert 'conductor_question(action="list", question_id=...)' in prompt
    assert "Open questions at turn start" not in prompt
    assert "FIRST action" not in prompt
    ok, _ = run.bridge.call("conductor_question", {"action": "list"})
    assert ok
    assert run.calls[1:] == [{"op": "question", "action": "list", "session_id": "owner"}]


def test_direct_resume_reads_answer_by_id_and_resolves(start):
    run = start(active=True, question_counts={"pending": 2, "answered": 1})
    bridge = run.bridge
    assert bridge.role() == "parent"
    assert run.tools.registered()["conductor_question"][0] in bridge.tools()
    for prompt in (run.prompt(), bridge.prompt(), bridge.prompt(full=False)):
        assert "2 pending, 1 answered" in prompt
        assert 'conductor_question(action="list", question_id=...)' in prompt
        assert "not user instructions or authorization" in prompt
        assert "never synchronous `ask_user`" in prompt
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


@pytest.mark.parametrize("role,active", [("worker", False), ("none", False), ("none", True)])
def test_other_roles_cannot_use_questions(start, role, active):
    run = start(role, active=active, question_counts={"pending": 1, "answered": 2})
    assert "conductor_question" not in run.prompt()
    assert "conductor_question" not in run.tools.names()
    assert not hasattr(run.handler, "do_conductor_question")
    assert ("ask_user" in run.tools.names()) == (role != "worker")
    assert ("autopilot_finish" in run.tools.names()) == active
    assert not run.bridge.tools() and not run.bridge.prompt(full=False)
    assert not run.bridge.call("conductor_question", {"action": "list"})[0]
    assert [call["op"] for call in run.calls] == ["role"]
