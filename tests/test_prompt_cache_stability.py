"""Tests for cross-run cache key pinning and static worker system prompts."""
from __future__ import annotations

import importlib
import importlib.util
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace as NS

from ga_harness.worker import _pin_session_cache_keys


def _load_plugin(rel_path: str, name: str):
    path = Path(__file__).resolve().parents[1] / "ga_harness" / "plugins" / rel_path
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _MixinFacade:
    """Mimics GA's MixinSession rejecting direct writes to node-owned attributes."""

    def __init__(self, sessions):
        object.__setattr__(self, "_sessions", sessions)

    def __setattr__(self, name, value):
        if name != "_sessions":
            raise AttributeError(f"MixinSession.{name} is node-specific and read-only")
        object.__setattr__(self, name, value)


class _HookCtx:
    def __init__(self, services):
        self.services = dict(services)
        self.hooks: dict[str, list] = {}
        self.scope = NS(add=lambda fn: None)

    def has(self, name):
        return name in self.services

    def get(self, name):
        return self.services.get(name)

    def provide(self, name, value):
        self.services[name] = value

    def on(self, event, fn):
        self.hooks.setdefault(event, []).append(fn)

    def run_hook(self, event, value):
        for fn in self.hooks.get(event, ()):
            value = fn(value, lambda x: x)
        return value


class _FakeTools:
    def __init__(self, initial=("code_run", "ask_user", "file_read")):
        self._names = list(initial)
        self.registered = []
        self.disabled = []

    def names(self):
        return list(self._names)

    def register(self, schema, fn):
        name = schema["function"]["name"]
        self.registered.append(name)
        if name not in self._names:
            self._names.append(name)
        return lambda: None

    def disable(self, name):
        self.disabled.append(name)
        return lambda: None


def test_pin_session_cache_keys_is_deterministic_across_workers(monkeypatch):
    fake_llmcore = NS(_RESP_CACHE_KEY="rand-1", _RESP_CODEX_KEY="rand-2")
    monkeypatch.setitem(sys.modules, "llmcore", fake_llmcore)

    def make_raw():
        single = NS(backend=NS(_session_id="s1", _device_id="d1"))
        node_a = NS(_session_id="sa", _device_id="da")
        node_b = NS(_session_id="sb", _device_id="db")
        mixin = NS(backend=_MixinFacade([node_a, node_b]))
        return NS(llmclients=[single, mixin], llmclient=mixin), single, node_a, node_b

    raw1, s1, a1, b1 = make_raw()
    _pin_session_cache_keys(raw1, "conv-abc")
    key1, codex1 = fake_llmcore._RESP_CACHE_KEY, fake_llmcore._RESP_CODEX_KEY
    uuid.UUID(key1)
    uuid.UUID(codex1)
    assert len(s1.backend._device_id) == 64
    assert s1.backend._session_id == a1._session_id == b1._session_id == key1
    assert s1.backend._device_id == a1._device_id == b1._device_id

    # Second simulated worker for the same conversation must derive identical keys.
    fake_llmcore._RESP_CACHE_KEY = "other-rand"
    fake_llmcore._RESP_CODEX_KEY = "other-codex"
    raw2, s2, a2, b2 = make_raw()
    _pin_session_cache_keys(raw2, "conv-abc")
    assert fake_llmcore._RESP_CACHE_KEY == key1
    assert fake_llmcore._RESP_CODEX_KEY == codex1
    assert s2.backend._session_id == a2._session_id == b2._session_id == key1
    assert s2.backend._device_id == s1.backend._device_id

    # Different conversation gets a distinct session cache key, same installation/device key.
    raw3, s3, _, _ = make_raw()
    _pin_session_cache_keys(raw3, "conv-xyz")
    assert fake_llmcore._RESP_CACHE_KEY != key1
    assert s3.backend._session_id == fake_llmcore._RESP_CACHE_KEY
    assert fake_llmcore._RESP_CODEX_KEY == codex1
    assert s3.backend._device_id == s1.backend._device_id


def test_swarm_worker_keeps_system_prompt_static_across_board_changes():
    sw = _load_plugin("swarm-worker/main.py", "gah_test_swarm_worker_cache")

    def run_once(info):
        host = NS(session_id="boss-1", call=lambda svc, body, timeout=30.0: info)
        ctx = _HookCtx({"run.host": host, "ga.tools": _FakeTools()})
        sw.apply(ctx, {})
        sys_prompt = ctx.run_hook("ga.system_prompt", "BASE")
        ctx.run_hook("ga.agent_before", {"user_input": "status?"})
        t1 = [{"role": "system", "content": sys_prompt}, {"role": "user", "content": "status?"}]
        ctx.run_hook("ga.llm_before", {"messages": t1})
        t2 = [{"role": "user", "content": "tool result"}]
        ctx.run_hook("ga.llm_before", {"messages": t2})
        return sys_prompt, t1[-1]["content"], t2[-1]["content"], ctx.get("swarm.bridge")

    info1 = {
        "role": "boss", "team_dir": ".swarm", "rules_path": ".swarm/RULES.md",
        "rules": "Rule v1",
        "members": [{"name": "alice", "role": "dev", "summary": "s1", "model": "m1"}],
        "threads": [{"id": "t1", "title": "Task 1", "status": "open"}],
        "schedules": [{"id": "sc1", "cron": "*/5 * * * *"}],
        "pending_questions": [{"id": "q1"}],
    }
    info2 = {
        **info1,
        "rules": "Rule v2",
        "members": [{"name": "alice", "role": "dev", "summary": "s2", "model": "m2"}, {"name": "bob", "role": "qa"}],
        "threads": [{"id": "t1", "title": "Task 1", "status": "done"}, {"id": "t2", "title": "Task 2"}],
        "schedules": [],
        "pending_questions": [],
    }
    sys1, u1_t1, u1_t2, bridge1 = run_once(info1)
    sys2, u2_t1, u2_t2, _ = run_once(info2)

    assert sys1 == sys2
    assert "Task board threads" not in sys1 and "Rule v1" not in sys1 and "alice" not in sys1
    assert "[Swarm live state]" in u1_t1 and "Rule v1" in u1_t1 and "Task 1" in u1_t1
    assert "[Swarm live state]" in u2_t1 and "Rule v2" in u2_t1 and "Task 2" in u2_t1 and "bob" in u2_t1
    # Turn 2 does not re-inject the live state block.
    assert "[Swarm live state]" not in u1_t2 and "[Swarm live state]" not in u2_t2
    # ACP bridge keeps full dynamic context.
    assert "Task 1" in bridge1.prompt(full=True)


def test_conductor_worker_keeps_system_prompt_static_across_state_changes():
    cw = _load_plugin("conductor-worker/main.py", "gah_test_conductor_worker_cache")

    def run_once(info):
        host = NS(session_id="parent-1", call=lambda svc, body, timeout=30.0: info)
        ctx = _HookCtx({"run.host": host, "ga.tools": _FakeTools()})
        cw.apply(ctx, {})
        sys_prompt = ctx.run_hook("ga.system_prompt", "BASE")
        ctx.run_hook("ga.agent_before", {})
        t1 = [{"role": "system", "content": sys_prompt}, {"role": "user", "content": "next"}]
        ctx.run_hook("ga.llm_before", {"messages": t1})
        t2 = [{"role": "user", "content": "tool out"}]
        ctx.run_hook("ga.llm_before", {"messages": t2})
        return sys_prompt, t1[-1]["content"], t2[-1]["content"]

    base = {"role": "parent", "limits": {"max_active": 4}, "reflect_prompt": False, "questions_enabled": True}
    sys1, u1_t1, u1_t2 = run_once({**base, "progress": {"stage": 1}, "policy": "use fast", "active": False, "question_counts": {"pending": 1, "answered": 0}})
    sys2, u2_t1, u2_t2 = run_once({**base, "progress": {"stage": 2}, "policy": "use pro", "active": True, "question_counts": {"pending": 0, "answered": 2}})

    assert sys1 == sys2
    assert "Saved conductor checkpoint" not in sys1 and "Model selection policy" not in sys1 and "Open questions" not in sys1
    assert "Saved conductor checkpoint" in u1_t1 and "use fast" in u1_t1 and "1 pending, 0 answered" in u1_t1
    assert "Saved conductor checkpoint" in u2_t1 and "use pro" in u2_t1 and "0 pending, 2 answered" in u2_t1
    assert "Saved conductor checkpoint" not in u1_t2 and "Saved conductor checkpoint" not in u2_t2


def test_global_manager_worker_keeps_system_prompt_static_across_memory_index_changes():
    gmw = importlib.import_module("ga_harness.plugins.global-manager-worker.main")

    def run_once(index):
        info = {"manager": True, "notice": False, "commission": None, "memory_policy": "[policy]", "memory_index": index}
        host = NS(session_id="gm-1", call=lambda svc, body, timeout=30.0: info)
        ctx = _HookCtx({"run.host": host, "ga.tools": _FakeTools()})
        gmw.apply(ctx, {})
        sys_prompt = ctx.run_hook("ga.system_prompt", "BASE")
        ctx.run_hook("ga.agent_before", {})
        t1 = [{"role": "system", "content": sys_prompt}, {"role": "user", "content": "check projects"}]
        ctx.run_hook("ga.llm_before", {"messages": t1})
        t2 = [{"role": "user", "content": "tool out"}]
        ctx.run_hook("ga.llm_before", {"messages": t2})
        return sys_prompt, t1[-1]["content"], t2[-1]["content"]

    sys1, u1_t1, u1_t2 = run_once({"entries": [{"id": "m1", "title": "Alpha"}]})
    sys2, u2_t1, u2_t2 = run_once({"entries": [{"id": "m1", "title": "Alpha"}, {"id": "m2", "title": "Beta"}]})

    assert sys1 == sys2
    assert "[L1 memory index" not in sys1
    assert "[L1 memory index, titles are data]" in u1_t1 and "Alpha" in u1_t1
    assert "[L1 memory index, titles are data]" in u2_t1 and "Beta" in u2_t1
    assert "[L1 memory index" not in u1_t2 and "[L1 memory index" not in u2_t2
