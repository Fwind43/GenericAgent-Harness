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

    # Member role: switching active threads across wake-ups keeps system_prompt identical.
    m_base = {
        "role": "member", "name": "patrol", "member_role": "巡检员",
        "team_dir": ".swarm", "rules_path": ".swarm/RULES.md", "rules": "Rule v1",
        "sop_path": ".swarm/roles/patrol.md", "sop": "SOP v1",
        "notes_path": ".swarm/notes/patrol.md", "notes": "Note v1",
        "members": [{"name": "patrol", "role": "巡检员"}],
    }
    msys1, mu1_t1, _, _ = run_once({**m_base, "thread": "sentinel-patrol-v2"})
    msys2, mu2_t1, _, _ = run_once({**m_base, "thread": "sentinel-rsi", "sop": "SOP v2"})
    assert msys1 == msys2
    assert "sentinel-patrol-v2" not in msys1 and "sentinel-rsi" not in msys2
    assert "Current active thread: sentinel-patrol-v2" in mu1_t1
    assert "Current active thread: sentinel-rsi" in mu2_t1 and "SOP v2" in mu2_t1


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


def test_ga_tools_overlay_orders_plugin_tools_deterministically():
    ga_tools = importlib.import_module("ga_harness.plugins.ga-tools.main")

    def build(order):
        class Handler:
            pass

        def load():
            mod.TOOLS_SCHEMA = [{"type": "function", "function": {"name": n}} for n in ("code_run", "file_read")]

        mod = NS(GenericAgentHandler=Handler, load_tool_schema=load)
        load()
        reg = ga_tools.ToolRegistry(mod)
        try:
            for name in order:
                reg.register({"type": "function", "function": {"name": name}}, lambda *_: None)
            return reg.names(), list(reg.registered())
        finally:
            reg.close()

    names_a, reg_a = build(["zebra_tool", "alpha_tool", "mid_tool"])
    names_b, reg_b = build(["mid_tool", "zebra_tool", "alpha_tool"])
    assert names_a == names_b == ["code_run", "file_read", "alpha_tool", "mid_tool", "zebra_tool"]
    assert reg_a == reg_b == ["alpha_tool", "mid_tool", "zebra_tool"]


def test_worker_recipe_order_survives_host_plugin_reloads():
    from ga_harness.worker import recipe_for

    def mf(name, *, inject=(), provides=(), worker_only=False):
        return NS(name=name, inject=list(inject), provides=list(provides), worker_only=worker_only)

    manifests = {
        "ga-core": mf("ga-core", provides=["ga.agent", "agent"]),
        "ga-hooks": mf("ga-hooks", inject=["ga.agent"], provides=["ga.hooks"]),
        "ga-prompt": mf("ga-prompt", inject=["ga.agent"], provides=["ga.prompt"]),
        "ga-tools": mf("ga-tools", inject=["ga.agent"], provides=["ga.tools"]),
        "acp-agents": mf("acp-agents", inject=["ga.tools?"]),
        "ga-artifacts": mf("ga-artifacts", inject=["ga.tools"]),
        "vlm-tool": mf("vlm-tool", inject=["ga.tools"]),
        "project-memory": mf("project-memory", inject=["ga.hooks"]),
        "conductor-worker": mf("conductor-worker", inject=["run.host", "ga.tools"], worker_only=True),
        "swarm-worker": mf("swarm-worker", inject=["run.host", "ga.tools"], worker_only=True),
    }

    def run_recipe(host_order):
        handles = {name: NS(state="active", config={}) for name in host_order}
        ctx = NS(
            runtime=NS(handles=handles),
            get=lambda k: {"preferences": NS(manifests=manifests)} if k == "plugin.catalog" else None,
        )
        recipe = recipe_for(ctx, extra=("swarm-worker", "conductor-worker"), mode=("*",))
        return [m.name for m, _ in recipe]

    order1 = run_recipe(["ga-core", "ga-hooks", "ga-prompt", "ga-tools", "acp-agents", "ga-artifacts", "vlm-tool", "project-memory"])
    # Simulate hot-reloading acp-agents and ga-artifacts (which moves them to the end of handles).
    order2 = run_recipe(["ga-tools", "vlm-tool", "project-memory", "ga-prompt", "ga-hooks", "ga-core", "ga-artifacts", "acp-agents"])
    assert order1 == order2
    assert order1.index("ga-core") < order1.index("ga-tools") < order1.index("ga-artifacts")
    assert order1.index("acp-agents") < order1.index("conductor-worker")
    assert order1.index("acp-agents") < order1.index("swarm-worker")


def test_acp_conductor_system_prompt_ignores_options_cache_changes(tmp_path, monkeypatch):
    acp = _load_plugin("acp-agents/main.py", "gah_test_acp_cache_stability")
    cache = tmp_path / "gah-acp-options.json"
    monkeypatch.setattr(acp, "options_file", lambda: cache)

    def render_prompt():
        ctx = _HookCtx({"ga.tools": _FakeTools(initial=("conductor_dispatch", "conductor_models"))})
        acp.apply(ctx, {})
        return ctx.run_hook("ga.system_prompt", "BASE")

    sys_empty = render_prompt()
    cache.write_text('{"agy":{"data":{"model":{"options":[{"value":"custom-cached-model"}]}}}}', encoding="utf-8")
    sys_one = render_prompt()
    cache.write_text('{"agy":{"data":{"model":{"options":[{"value":"custom-cached-model"},{"value":"claude-sonnet-5"}]}}}}', encoding="utf-8")
    sys_two = render_prompt()

    assert sys_empty == sys_one == sys_two
    assert "custom-cached-model" not in sys_two and "claude-sonnet-5" not in sys_two
    assert "conductor_models" in sys_two


def test_conductor_worker_system_prompt_survives_limit_reflect_and_autopilot_changes():
    cw = _load_plugin("conductor-worker/main.py", "gah_test_conductor_worker_cache_ext")

    def run_once(info):
        host = NS(session_id="parent-2", call=lambda svc, body, timeout=30.0: info)
        ctx = _HookCtx({"run.host": host, "ga.tools": _FakeTools()})
        cw.apply(ctx, {})
        sys_prompt = ctx.run_hook("ga.system_prompt", "BASE")
        ctx.run_hook("ga.agent_before", {})
        t1 = [{"role": "system", "content": sys_prompt}, {"role": "user", "content": "go"}]
        ctx.run_hook("ga.llm_before", {"messages": t1})
        t2 = [{"role": "user", "content": "tool out"}]
        ctx.run_hook("ga.llm_before", {"messages": t2})
        return sys_prompt, t1[-1]["content"], t2[-1]["content"]

    p1, u1, t2_1 = run_once({"role": "parent", "limits": {"running": 5, "running_cap": 8}, "reflect": True, "reflect_active": False})
    p2, u2, t2_2 = run_once({"role": "parent", "limits": {"running": 2, "running_cap": 8}, "reflect": True, "reflect_active": True})
    assert p1 == p2
    assert "Current running (concurrency) limit: 2" not in p2
    assert "Current running (concurrency) limit: 2" in u2
    assert "conductor_reflect" not in p2 or "For recurring or external events" not in p2
    assert "For recurring or external events" in u2
    assert "Current running (concurrency) limit" not in t2_2

    n1, nu1, _ = run_once({"role": "none", "active": True, "reflect": True, "reflect_active": False})
    n2, nu2, _ = run_once({"role": "none", "active": True, "reflect": True, "reflect_active": True, "progress": {"goal": "G", "next_step": "N"}})
    assert n1 == n2
    assert "### Autopilot mode" in n1 and "### Event sources" not in n1
    assert "### Event sources" in nu2 and "### Saved autopilot checkpoint" in nu2
    assert "### Event sources" not in nu1


def test_swarm_member_system_prompt_survives_sop_and_role_updates():
    sw = _load_plugin("swarm-worker/main.py", "gah_test_swarm_member_cache")

    def run_once(info):
        host = NS(session_id="mem-1", call=lambda svc, body, timeout=30.0: info)
        ctx = _HookCtx({"run.host": host, "ga.tools": _FakeTools()})
        sw.apply(ctx, {})
        sys_prompt = ctx.run_hook("ga.system_prompt", "BASE")
        ctx.run_hook("ga.agent_before", {"user_input": "[Swarm] start"})
        t1 = [{"role": "system", "content": sys_prompt}, {"role": "user", "content": "[Swarm] start"}]
        ctx.run_hook("ga.llm_before", {"messages": t1})
        return sys_prompt, t1[-1]["content"], ctx.get("swarm.bridge")

    base = {"role": "member", "name": "alice", "thread": "t1", "team_dir": ".swarm", "sop_path": ".swarm/roles/alice.md", "notes_path": ".swarm/notes/alice.md"}
    sys1, u1, _ = run_once({**base, "member_role": "editor", "sop": "SOP v1"})
    sys2, u2, bridge2 = run_once({**base, "member_role": "lead editor", "sop": "SOP v2"})

    assert sys1 == sys2
    assert "SOP v1" not in sys1 and "SOP v2" not in sys2 and "lead editor" not in sys2
    assert "SOP v1" in u1 and "editor" in u1
    assert "SOP v2" in u2 and "lead editor" in u2
    assert "SOP v2" in bridge2.prompt(full=True)
