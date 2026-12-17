"""Tests for project-memory system injection and Turn 2+ cache preservation."""
from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace as NS

from ga_harness.sessions import Sessions
from ga_harness.workspaces import Workspaces
from tests.test_sessions import agent


def _load_project_memory():
    path = Path(__file__).resolve().parents[1] / "ga_harness" / "plugins" / "project-memory" / "main.py"
    spec = importlib.util.spec_from_file_location("gah_test_project_memory", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _FakeCtx:
    def __init__(self, hooks):
        self._hooks = hooks
        self.handlers: dict[str, list] = {}
        self.provided: dict[str, object] = {}
        self.scope = NS(add=lambda fn: None)

    def get(self, name):
        if name == "ga.hooks":
            return self._hooks
        return None

    def on(self, event, fn):
        self.handlers.setdefault(event, []).append(fn)

    def provide(self, name, value):
        self.provided[name] = value


class _FakeNativeClient:
    """Mimics GA's NativeToolClient.chat() system persistence across turns."""

    def __init__(self):
        self.backend = NS(system="INIT")
        self.set_system_calls = 0

    def set_system(self, content):
        self.set_system_calls += 1
        self.backend.system = f"{content}\n\n[THINKING_PROMPT]"

    def chat(self, messages):
        for msg in messages:
            if msg.get("role") == "system":
                self.set_system(msg["content"])


def test_apply_block_never_inserts_system_when_missing():
    pm = _load_project_memory()
    messages = [{"role": "user", "content": "turn 2 tool result"}]
    pm.apply_block(messages, "[project memory]\nhello\n[/project memory]")
    assert messages == [{"role": "user", "content": "turn 2 tool result"}]


def test_apply_block_replaces_and_removes_on_existing_system():
    pm = _load_project_memory()
    messages = [{"role": "system", "content": "base prompt"}]
    block1 = "[project memory]\nv1\n[/project memory]"
    block2 = "[project memory]\nv2\n[/project memory]"
    pm.apply_block(messages, block1)
    assert messages[0]["content"] == f"base prompt\n\n{block1}"
    pm.apply_block(messages, block2)
    assert messages[0]["content"] == f"base prompt\n\n{block2}"
    assert messages[0]["content"].count("[project memory]") == 1
    pm.apply_block(messages, None)
    assert messages[0]["content"] == "base prompt"


def test_multiturn_preserves_base_system_and_avoids_turn2_overwrite(tmp_path):
    pm = _load_project_memory()
    fake_ga_root = tmp_path / "ga"
    fake_hooks_file = fake_ga_root / "plugins" / "hooks.py"
    fake_hooks_file.parent.mkdir(parents=True)
    fake_hooks_file.write_text("", encoding="utf-8")
    fake_hooks = NS(__file__=str(fake_hooks_file), _registry={})

    for project_first in (True, False):
        raw = agent()
        sessions = Sessions(raw, tmp_path / f"sessions_{project_first}.sqlite3")
        ws = Workspaces(sessions, tmp_path, projects_root=fake_ga_root / "temp" / "projects")
        ws.change({"action": "create", "name": "demo", "workspace": str(tmp_path)})

        ctx = _FakeCtx(fake_hooks)
        pm.apply(ctx, {"facts_limit": 2000, "legacy_limit": 1000})
        pm_before = ctx.handlers["ga.llm_before"][0]

        client = _FakeNativeClient()
        handler = NS(parent=raw, cwd="old")

        def run_llm_before(g):
            order = (pm_before, ws.inject) if project_first else (ws.inject, pm_before)
            for fn in order:
                fn(g, lambda value: value)

        def run(_):
            ws.bind({"handler": handler}, lambda v: v)
            # Turn 1: GA supplies full base system prompt + user input
            t1_msgs = [
                {"role": "system", "content": "GA_BASE_SYS\ncwd = old (./)\nGLOBAL_L1"},
                {"role": "user", "content": "hello"},
            ]
            run_llm_before({"handler": handler, "messages": t1_msgs, "turn": 1})
            client.chat(t1_msgs)
            turn1_system = client.backend.system

            assert client.set_system_calls == 1
            assert "GA_BASE_SYS" in turn1_system
            assert "GLOBAL_L1" in turn1_system
            assert "cwd = old" not in turn1_system
            assert "[Harness execution context]" in turn1_system
            assert "[project memory]" in turn1_system
            assert "Current project: demo" in turn1_system

            # Turn 2 & Turn 3: GA omits role=system from messages
            for turn in (2, 3):
                tn_msgs = [{"role": "user", "content": f"next {turn}", "tool_results": [{"tool_use_id": str(turn), "content": "ok"}]}]
                run_llm_before({"handler": handler, "messages": tn_msgs, "turn": turn})
                assert all(m.get("role") != "system" for m in tn_msgs)
                client.chat(tn_msgs)
                assert client.set_system_calls == 1
                assert client.backend.system == turn1_system

        ws.request({}, run)

        # Next run after unlinking project: Turn 1 updates system cleanly
        ws.change({"action": "enter", "id": ""})

        def run_no_project(_):
            ws.bind({"handler": handler}, lambda v: v)
            t1_msgs = [
                {"role": "system", "content": "GA_BASE_SYS\ncwd = old (./)\nGLOBAL_L1"},
                {"role": "user", "content": "second run"},
            ]
            run_llm_before({"handler": handler, "messages": t1_msgs, "turn": 1})
            client.chat(t1_msgs)
            assert client.set_system_calls == 2
            assert "GA_BASE_SYS" in client.backend.system
            assert "[project memory]" not in client.backend.system
            assert "No project is selected." in client.backend.system

        ws.request({}, run_no_project)


def test_default_and_zero_limits_inject_only_l1_like_global_memory(tmp_path):
    pm = _load_project_memory()
    fake_ga_root = tmp_path / "ga"
    fake_hooks_file = fake_ga_root / "plugins" / "hooks.py"
    fake_hooks_file.parent.mkdir(parents=True)
    fake_hooks_file.write_text("", encoding="utf-8")
    fake_hooks = NS(__file__=str(fake_hooks_file), _registry={})

    workspace = fake_ga_root / "temp" / "projects" / "demo"
    memory = pm.seed(workspace)
    (memory / "project_mem_insight.txt").write_text("# [Project Memory Insight]\nL2: demo-index\n", encoding="utf-8")
    (memory / "project_mem.txt").write_text("# [Project Facts]\nSECRET_L2_BODY_SHOULD_NOT_BE_INJECTED\n", encoding="utf-8")
    (workspace / "project_memory.md").write_text("LEGACY_HISTORY_SHOULD_NOT_BE_INJECTED\n", encoding="utf-8")

    raw = agent()
    raw._ga_project_mode_name = "demo"
    handler = NS(parent=raw, cwd=str(tmp_path))

    for cfg in ({}, {"facts_limit": 0, "legacy_limit": 0}, {"facts_limit": -5, "legacy_limit": ""}):
        ctx = _FakeCtx(fake_hooks)
        pm.apply(ctx, cfg)
        before = ctx.handlers["ga.llm_before"][0]
        msgs = [{"role": "system", "content": "GA_BASE_SYS"}, {"role": "user", "content": "hi"}]
        before({"handler": handler, "messages": msgs, "turn": 1}, lambda v: v)
        sys_text = msgs[0]["content"]
        assert "[Project L1]" in sys_text
        assert "demo-index" in sys_text
        assert "L2: project_mem.txt" in sys_text
        assert str(fake_ga_root / "memory" / "memory_management_sop.md") in sys_text
        assert "[Saved project facts" not in sys_text
        assert "SECRET_L2_BODY_SHOULD_NOT_BE_INJECTED" not in sys_text
        assert "[Legacy project history" not in sys_text
        assert "LEGACY_HISTORY_SHOULD_NOT_BE_INJECTED" not in sys_text

    # seed() does not duplicate a per-project L0 copy.
    assert not (memory / "memory_management_sop.md").exists()

    # Positive limits still pre-inject bounded excerpts when explicitly configured.
    ctx = _FakeCtx(fake_hooks)
    pm.apply(ctx, {"facts_limit": 24, "legacy_limit": 12})
    before = ctx.handlers["ga.llm_before"][0]
    msgs = [{"role": "system", "content": "GA_BASE_SYS"}, {"role": "user", "content": "hi"}]
    before({"handler": handler, "messages": msgs, "turn": 1}, lambda v: v)
    sys_text = msgs[0]["content"]
    assert "[Saved project facts \u2014 L2]" in sys_text
    assert "[Excerpt truncated" in sys_text
    assert "[Legacy project history \u2014 read-only source]" in sys_text
    assert "LEGACY_HISTO" in sys_text
    assert "LEGACY_HISTORY_SHOULD_NOT_BE_INJECTED" not in sys_text


def test_acp_agents_project_memory_reuses_global_l0(tmp_path):
    path = Path(__file__).resolve().parents[1] / "ga_harness" / "plugins" / "acp-agents" / "main.py"
    spec = importlib.util.spec_from_file_location("gah_test_acp_agents_l0", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    gmem = tmp_path / "memory"
    gmem.mkdir(parents=True)
    (gmem / "global_mem_insight.txt").write_text("# [Global]\n", encoding="utf-8")
    pmem = tmp_path / "temp" / "projects" / "demo" / "memory"
    pmem.mkdir(parents=True)
    (pmem / "project_mem_insight.txt").write_text("# [Project]\n", encoding="utf-8")

    raw = agent()
    raw._ga_project_mode_name = "demo"
    ctx = NS(has=lambda k: k == "ga.agent", get=lambda k: raw if k == "ga.agent" else None)

    out = mod.memory_context(ctx, root=tmp_path)
    assert str(gmem / "memory_management_sop.md") in out
    assert str(pmem / "memory_management_sop.md") not in out
    assert "follow the shared global L0 above" in out
