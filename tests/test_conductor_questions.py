"""Exercise the actual plugin manager and web registry without starting a server."""
import importlib
import json
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from ga_harness.kernel import Runtime
from ga_harness.kernel.loader import build_tree, discover, mount
from ga_harness.plugin_manager import PluginPreferences


ROOT = Path(__file__).resolve().parents[1] / "ga_harness"
NAME = "conductor-questions"


def web_tree():
    tree = build_tree("ga-compat", [ROOT / "profiles"])
    tree.extend(dict(name=n, disabled=False, config={}) for n in ("ui-web", "run-store"))
    return tree


def test_questions_profile_dependencies(tmp_path):
    manifests = discover([ROOT / "plugins"])
    tree = web_tree()
    prefs = PluginPreferences(tmp_path / "plugins.json", "test", manifests, tree)
    assert [e["disabled"] for e in tree if e["name"] == NAME] == [False]
    assert manifests[NAME].category == "extension"
    assert not manifests[NAME].settings
    assert prefs.issues(tree) == []
    assert prefs.issues([e for e in tree if e["name"] != NAME]) == []
    without_host = [dict(e, disabled=True) if e["name"] == "conductor" else e for e in tree]
    assert prefs.issues(without_host) == prefs.issues([e for e in without_host if e["name"] != NAME])


def test_questions_hot_toggle_and_host_remount(tmp_path, monkeypatch):
    web = importlib.import_module("ga_harness.plugins.ui-web.main")
    manifests = discover([ROOT / "plugins"])
    # global-manager requires conductor.mode, so disable it for the host unloads.
    tree = web_tree()
    for entry in tree:
        if entry["name"] in (NAME, "global-manager"):
            entry["disabled"] = True
    if not any(e["name"] == "plugin-manager" for e in tree):
        tree.append(dict(name="plugin-manager", disabled=False, config={}))
    prefs = PluginPreferences(tmp_path / "plugins.json", "test", manifests, tree)
    rt = Runtime()
    ctx = rt.ctx
    calls, timers, rpcs = [], [], {}

    class Timer:
        def __init__(self, delay, callback):
            self.callback = callback
            self.cancelled = False

        def start(self):
            timers.append(self)

        def cancel(self):
            self.cancelled = True

    monkeypatch.setattr(threading, "Timer", Timer)

    def drain():
        for _ in range(10):
            if not timers:
                return
            timer = timers.pop(0)
            if not timer.cancelled:
                timer.callback()
        pytest.fail("wake timers did not settle")

    def register(name, fn):
        assert name not in rpcs
        rpcs[name] = fn
        return lambda: rpcs.pop(name)

    def snapshot():
        return ctx.waterfall("web.snapshot", {"session_id": "parent"})

    def submit(text, **kwargs):
        calls.append(kwargs)
        return 202, {"run_id": f"run-{len(calls)}"}

    frontend = SimpleNamespace(snapshot=snapshot, broadcast=lambda *args: None, submit=submit,
                               lock=threading.RLock(), running=False, web_plugins_changed=lambda: None)
    host = web.WebHost(frontend)
    ctx.provide("web.host", host)
    ctx.provide("sessions", SimpleNamespace(path=tmp_path / "sessions.json", exists=lambda sid: sid == "parent",
                                             get=lambda sid, **kw: {"messages": []}, listing=lambda: [{"id": "parent"}]))
    ctx.provide("runs", SimpleNamespace(register_rpc=register, register_worker_plugin=lambda n: lambda: None,
                                        active_for=lambda sid: None))
    ctx.provide("plugin.catalog", {"preferences": prefs, "tree": tree})

    def toggle(name, enabled, busy=False):
        frontend.running = busy
        code, result = web.WebFrontend.plugin_action(frontend, dict(
            name=name, enabled=enabled, revision=frontend.plugins.catalog()["revision"]))
        if busy:
            assert code == 409 and "running" in result["error"]
            return
        assert code == 200 and result["applied"] is True, result
        item = next(i for i in result["items"] if i["name"] == name)
        assert not item["restart_required"]
        assert (item["state"] == "active") is enabled

    def rpc(op, **body):
        return rpcs["conductor"](dict(session_id="parent", op=op, **body))

    def host_only():
        role = rpc("role")
        assert role["role"] == "parent" and not role.get("questions_enabled")
        assert "question_counts" not in role
        assert NAME not in host.items and NAME not in snapshot()
        assert "question_summary" not in snapshot()["conductor"]
        for path in ("questions", "question_answer"):
            assert host.route("conductor", "POST", path) is None
            assert host.route(NAME, "POST", path) is None
        with pytest.raises(ValueError, match="unknown conductor operation"):
            rpc("question", action="list")
        assert ctx.get("conductor.pending_since")("parent") is None
        assert not snapshot()["conductor"]["deliveries"]

    try:
        mount(rt, [e for e in tree if e["name"] in ("plugin-manager", "conductor-reflect", "conductor")], manifests)
        frontend.plugins = ctx.get("plugin.manager")
        assert ctx.get("conductor.mode").toggle("parent", True)
        host_only()
        toggle(NAME, True, busy=True)
        host_only()
        toggle(NAME, True)
        assert rpc("role")["questions_enabled"] is True
        question = rpc("question", action="ask", question="Format?")["question"]
        ref = dict(question_id=question["id"], round=1)
        assert rpc("role")["question_counts"]["pending"] == 1
        assert snapshot()[NAME]["question_summary"]["pending"] == 1
        assert host.route(NAME, "POST", "questions")({"body": {}})[1]["items"][0]["id"] == question["id"]
        answer = host.route(NAME, "POST", "question_answer")
        request = {"body": dict(session_id="parent", answer="CSV", **ref)}
        toggle(NAME, False, busy=True)
        assert answer(request)[0] == 200
        assert ctx.get("conductor.pending_since")("parent") is not None
        toggle(NAME, False)
        host_only()
        assert answer(request)[0] == 409
        drain()
        assert not calls
        saved = json.loads((tmp_path / "conductor.json").read_text(encoding="utf-8"))
        assert saved["questions"][question["id"]]["answer"] == "CSV"
        assert len(saved["deliveries"]) == 1

        toggle("conductor", False)
        toggle(NAME, True)
        assert NAME not in host.items and NAME not in snapshot()
        toggle("conductor", True)
        assert rpc("role")["question_counts"]["answered"] == 1
        drain()
        assert len(calls) == 1 and calls[0]["session_id"] == "parent"
        assert calls[0]["metadata"]["conductor"]["round"] == 1
        next_round = rpc("question", action="follow_up", question="Delimiter?", **ref)["question"]
        assert next_round["round"] == 2 and next_round["history"][0]["answer"] == "CSV"
        toggle("conductor", False)
        assert NAME not in host.items and NAME not in snapshot()
        toggle("conductor", True)
        toggle(NAME, False)
        host_only()
        toggle(NAME, True)
        assert rpc("question", action="list")["questions"] == [next_round]
        answer = host.route(NAME, "POST", "question_answer")
        assert answer(request)[0] == 409
        request["body"].update(round=2, answer=",")
        assert answer(request)[0] == answer(request)[0] == 200
        drain()
        assert [c["metadata"]["conductor"]["round"] for c in calls] == [1, 2]
        assert rpc("question", action="resolve", question_id=question["id"], round=2)["question"]["status"] == "resolved"
        assert ctx.get("conductor.pending_since")("parent") is None
    finally:
        rt.dispose()
    assert NAME not in host.items and NAME not in snapshot() and not rpcs
