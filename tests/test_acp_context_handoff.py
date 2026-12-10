"""acp-agents context handoff between ACP agents and GAH native models (#21)."""
from __future__ import annotations

import importlib.util
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from ga_harness.sessions import Sessions

PLUGIN = Path(__file__).resolve().parent.parent / "ga_harness" / "plugins" / "acp-agents"


@pytest.fixture(scope="module")
def acp():
    spec = importlib.util.spec_from_file_location("gah_acp_agents_handoff_test", PLUGIN / "main.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class FakeRuns:
    def __init__(self, sessions):
        self.lock = sessions.lock

    def active_for(self, sid):
        return None


class DirectRpcBridge:
    """Routes worker DIRECT_RPC calls straight into direct_store's rpc handler."""

    def __init__(self, rpc_fn, sid, run_id):
        self.rpc_fn = rpc_fn
        self.sid = sid
        self.run_id = run_id
        self.cancelled = threading.Event()
        self.calls = []

    def call(self, service, body=None, timeout=None):
        self.calls.append((service, body))
        call = SimpleNamespace(session_id=self.sid, run_id=self.run_id)
        return self.rpc_fn(body or {}, call)


class FakeTurn:
    def __init__(self, ctx, label):
        self.reply = ""

    def start(self):
        pass

    def update(self, *args):
        pass

    def finish(self, stop_reason, usage, error):
        return self.reply or "acp-reply"


class FakeCtx:
    def __init__(self, bridge, workspace):
        self.services = {"run.host": bridge, "run.context": {"workspace": str(workspace)}}
        self.events = []

    def get(self, key):
        return self.services.get(key)

    def has(self, key):
        return key in self.services

    def emit(self, name, data):
        self.events.append((name, data))


class FakeAcp:
    """Stub ACP client recording every session/prompt and controlling resume behavior."""

    serial = 0
    prompts = []
    fail_resume_ids = set()
    fail_prompt = False
    reply_fn = None

    def __init__(self, spec, cwd, **kw):
        self.spec = spec
        self.session = None
        self.on_update = kw.get("on_update")

    def initialize(self):
        pass

    def open(self, cwd, session_id=None, mcp_servers=None):
        if session_id and session_id not in FakeAcp.fail_resume_ids:
            self.session = session_id
            return {}, True
        FakeAcp.serial += 1
        self.session = f"{self.spec['id']}-sess-{FakeAcp.serial}"
        return {}, False

    def request(self, method, params, timeout=None):
        if method == "session/prompt":
            text = params["prompt"][0]["text"]
            FakeAcp.prompts.append((self.spec["id"], self.session, text))
            if FakeAcp.fail_prompt:
                raise ValueError("simulated acp failure")
            return {"stopReason": "end_turn"}
        return {}

    def close(self):
        pass


def _make_agent():
    return SimpleNamespace(
        history=[],
        llmclients=[],
        llmclient=None,
        handler=None,
        task_queue=SimpleNamespace(unfinished_tasks=0),
        is_running=False,
    )


def _save_messages(sessions, sid, messages):
    sessions.save_for(sid, messages, sessions.state_of(sid))


def _user_msg(text, run_id=None, **extra):
    msg = {"role": "user", "text": text}
    if run_id is not None:
        msg["run_id"] = run_id
    msg.update(extra)
    return msg


def _asst_msg(reply, *, model="", status="done", run_id=None, tools=None, thinking="", text=""):
    turns = [{"turn": 1, "reply": reply, "thinking": thinking, "summary": "", "status": status,
              "tools": list(tools or [])}] if (reply or tools or thinking) else []
    msg = {"role": "assistant", "text": text, "model": model, "status": status, "turns": turns}
    if run_id is not None:
        msg["run_id"] = run_id
    return msg


@pytest.fixture
def env(acp, tmp_path, monkeypatch):
    FakeAcp.serial = 0
    FakeAcp.prompts = []
    FakeAcp.fail_resume_ids = set()
    FakeAcp.fail_prompt = False

    monkeypatch.setattr(acp, "Acp", FakeAcp)
    monkeypatch.setattr(acp, "Turn", FakeTurn)
    monkeypatch.setattr(acp, "ga_root", lambda: None)
    test_agents = {
        "claude": {"id": "claude", "name": "Claude Code", "command": ["claude"]},
        "codex": {"id": "codex", "name": "Codex", "command": ["codex"]},
    }
    monkeypatch.setattr(acp, "agents", lambda config: test_agents)

    sessions = Sessions(_make_agent(), tmp_path / "sessions.sqlite3")
    sid = sessions.current()["id"]
    runs = FakeRuns(sessions)
    config = {"ga_memory": False, "ga_tools": False}
    rpc, route, bind, read = acp.direct_store(runs, sessions, config)

    class Harness:
        def __init__(self):
            self.acp = acp
            self.sessions = sessions
            self.runs = runs
            self.sid = sid
            self.config = config
            self.rpc = rpc
            self.bind = bind
            self.read = read
            self.ga_queries = []
            self.ga_history = []
            self.seq = 0

        def restart_store(self):
            """Recreate direct_store against the same SQLite files to simulate host restart."""
            self.rpc, _, self.bind, self.read = self.acp.direct_store(self.runs, self.sessions, self.config)

        def send(self, query, *, ga_reply=None, ga_error=None, acp_reply=None, acp_tools=None,
                 source="user", persist_current=True, model_name="gpt-5.4"):
            self.seq += 1
            rid = f"run-{self.seq}"
            msgs = list(self.sessions.transcript(self.sid)["messages"])
            if persist_current:
                msgs.extend([
                    _user_msg(query, run_id=rid, **({"source": source} if source != "user" else {})),
                    {"role": "assistant", "text": "", "status": "running", "turns": [], "run_id": rid},
                ])
                _save_messages(self.sessions, self.sid, msgs)

            bridge = DirectRpcBridge(self.rpc, self.sid, rid)
            ctx = FakeCtx(bridge, tmp_path)

            def nxt(req):
                self.ga_queries.append(req["query"])
                if ga_error is not None:
                    raise ga_error
                self.ga_history.append(req["query"])
                return ga_reply if ga_reply is not None else f"ga-ok-{self.seq}"

            try:
                reply = self.acp.direct_request(ctx, self.config, {"source": source, "query": query}, nxt)
            except Exception:
                if persist_current:
                    msgs = list(self.sessions.transcript(self.sid)["messages"])
                    msgs[-1] = _asst_msg("", model=model_name, status="error", run_id=rid)
                    _save_messages(self.sessions, self.sid, msgs)
                raise

            if persist_current:
                meta = [d for n, d in ctx.events if n == "assistant.metadata"]
                final_model = meta[-1]["model"] if meta and meta[-1].get("model") else model_name
                final_reply = acp_reply if (final_model.startswith("acp:") and acp_reply is not None) else reply
                msgs = list(self.sessions.transcript(self.sid)["messages"])
                msgs[-1] = _asst_msg(final_reply, model=final_model, status="done", run_id=rid, tools=acp_tools)
                _save_messages(self.sessions, self.sid, msgs)
            return rid, reply

    yield Harness()
    sessions.close()


def test_acp_to_gah_injects_once_and_survives_restart(env):
    """ACP chats 3 turns -> switch back to GAH -> GAH sees all 3 turns once; never repeats after restart."""
    env.bind(env.sid, agent="claude", model="sonnet-4")
    env.send("项目代号是 Orion", acp_reply="明白了，项目代号 Orion。")
    env.send("后端端口用 9090", acp_reply="好的，记录后端端口 9090。")
    env.send("数据库选 PostgreSQL 16", acp_reply="收到，使用 PostgreSQL 16。")

    # Switch back to GAH native model.
    env.bind(env.sid, agent="")
    env.send("刚才我们定下的项目代号、端口和数据库分别是什么？", ga_reply="Orion / 9090 / PostgreSQL 16")

    assert len(env.ga_queries) == 1
    injected = env.ga_queries[0]
    assert "[Prior conversation from ACP agent(s)" in injected
    assert "项目代号是 Orion" in injected
    assert "明白了，项目代号 Orion。" in injected
    assert "后端端口用 9090" in injected
    assert "数据库选 PostgreSQL 16" in injected
    assert "Assistant (acp:claude:sonnet-4):" in injected
    assert injected.endswith("刚才我们定下的项目代号、端口和数据库分别是什么？")

    # Next GAH turn must NOT re-inject.
    env.send("继续聊聊部署方案", ga_reply="好的")
    assert env.ga_queries[1] == "继续聊聊部署方案"

    # Simulate host restart (reload direct_store from .acp.sqlite3) -> still must NOT re-inject.
    env.restart_store()
    env.send("再确认一下监控方案", ga_reply="好的")
    assert env.ga_queries[2] == "再确认一下监控方案"


def test_watermark_persists_across_restart_even_without_new_ga_message(env):
    """Even if a stub/caller didn't append a GA message, persisted watermark stops re-injection."""
    _save_messages(env.sessions, env.sid, [
        _user_msg("记住密码提示：蓝鲸", run_id="r1"),
        _asst_msg("记住了：蓝鲸", model="acp:claude", status="done", run_id="r1"),
    ])
    env.send("提示是什么？", persist_current=False)
    assert len(env.ga_queries) == 1
    assert "蓝鲸" in env.ga_queries[0]

    # Restart store without adding any GA message to sessions.
    env.restart_store()
    env.send("再来一轮", persist_current=False)
    assert env.ga_queries[1] == "再来一轮"


def test_gah_only_receives_acp_turns_after_last_ga_turn(env):
    """Earlier GA turns already in backend.history are NOT re-injected when returning from ACP."""
    env.send("第一轮 GAH 讨论：Alpha", ga_reply="GAH 记住了 Alpha")

    env.bind(env.sid, agent="claude")
    env.send("第二轮 ACP 讨论：Beta", acp_reply="Claude 记住了 Beta")
    env.send("第三轮 ACP 讨论：Gamma", acp_reply="Claude 记住了 Gamma")

    env.bind(env.sid, agent="")
    env.send("汇总一下", ga_reply="Alpha + Beta + Gamma")

    # ga_queries[0] was turn 1; ga_queries[1] is the return turn.
    injected = env.ga_queries[1]
    assert "Alpha" not in injected
    assert "Beta" in injected
    assert "Gamma" in injected
    assert injected.endswith("汇总一下")


def test_failed_ga_turn_does_not_consume_handoff(env):
    """If the first GAH attempt after ACP raises before finishing, the retry still gets the handoff."""
    env.bind(env.sid, agent="claude")
    env.send("秘密数字 42", acp_reply="已记住 42")

    env.bind(env.sid, agent="")
    with pytest.raises(RuntimeError, match="no model"):
        env.send("秘密数字是什么？", ga_error=RuntimeError("no model"))
    assert "秘密数字 42" in env.ga_queries[0]

    # Retry succeeds -> must still receive the handoff.
    env.send("再问一次，秘密数字是什么？", ga_reply="42")
    assert "秘密数字 42" in env.ga_queries[1]

    # Subsequent turn must not repeat.
    env.send("谢谢", ga_reply="不客气")
    assert env.ga_queries[2] == "谢谢"


def test_switch_acp_agent_injects_prior_conversation_once(env):
    """Switching from claude to codex gives codex a summary of claude's conversation, only once."""
    env.bind(env.sid, agent="claude")
    env.send("帮我设计 API 路径 /v2/orders", acp_reply="建议使用 RESTful /v2/orders 端点。")
    env.send("鉴权用 JWT", acp_reply="好的，在 Authorization Bearer 中传 JWT。")

    # Switch to codex.
    env.bind(env.sid, agent="codex")
    env.send("按刚才的方案写接口草稿", acp_reply="已按 /v2/orders + JWT 生成草稿。")

    codex_first = FakeAcp.prompts[-1]
    assert codex_first[0] == "codex"
    assert "/v2/orders" in codex_first[2]
    assert "JWT" in codex_first[2]
    assert "Assistant (acp:claude):" in codex_first[2]
    assert codex_first[2].endswith("按刚才的方案写接口草稿")

    # Follow-up on codex (resumed=True) must NOT re-inject.
    env.send("加上分页参数", acp_reply="已添加 page/limit。")
    codex_second = FakeAcp.prompts[-1]
    assert codex_second[0] == "codex"
    assert codex_second[2] == "加上分页参数"


def test_acp_resume_failure_injects_recovery_summary(env):
    """When an ACP session fails to resume (resumed=False), the fresh session gets prior context."""
    env.bind(env.sid, agent="claude")
    env.send("我们要重构 auth.py", acp_reply="好的，准备重构 auth.py。")
    old_session = env.read(env.sid)["acp_session"]
    assert old_session

    # Simulate the agent losing/rejecting old_session on next open.
    FakeAcp.fail_resume_ids.add(old_session)
    env.send("继续下一步", acp_reply="继续重构 auth.py。")

    recovered_prompt = FakeAcp.prompts[-1][2]
    assert "could not be resumed" in recovered_prompt
    assert "重构 auth.py" in recovered_prompt
    assert recovered_prompt.endswith("继续下一步")

    # Next turn on the new session resumes cleanly -> no re-injection.
    new_session = env.read(env.sid)["acp_session"]
    assert new_session != old_session
    env.send("跑一下测试", acp_reply="测试通过。")
    assert FakeAcp.prompts[-1][2] == "跑一下测试"


def test_acp_resume_failure_without_history_keeps_fallback_note(env):
    """If resume fails with no prior messages in transcript, keep the plain fallback note."""
    env.bind(env.sid, agent="claude")
    # Seed a stale acp_session with empty transcript.
    env.rpc({"acp_session": "stale-sess"}, SimpleNamespace(session_id=env.sid, run_id="seed"))
    FakeAcp.fail_resume_ids.add("stale-sess")

    env.send("你好", acp_reply="你好")
    prompt = FakeAcp.prompts[-1][2]
    assert "without earlier context" in prompt
    assert prompt.endswith("你好")


def test_roundtrip_acp_to_gah_and_back_to_same_acp(env):
    """ACP(claude) -> GAH -> back to resumed ACP(claude): claude gets only the missed GAH turn."""
    env.bind(env.sid, agent="claude")
    env.send("步骤一：初始化仓库", acp_reply="仓库已初始化。")

    env.bind(env.sid, agent="")
    env.send("步骤二：改为 MIT 协议", ga_reply="已决定使用 MIT 协议。")

    # Re-bind claude: its acp_session is still stored and resumes (resumed=True).
    env.bind(env.sid, agent="claude")
    env.send("步骤三：生成 LICENSE 文件", acp_reply="已按 MIT 生成 LICENSE。")

    claude_back = FakeAcp.prompts[-1][2]
    assert "MIT 协议" in claude_back
    assert "初始化仓库" not in claude_back  # claude already knows turn 1
    assert claude_back.endswith("步骤三：生成 LICENSE 文件")

    # Next turn on claude -> nothing missed -> no injection.
    env.send("步骤四：提交", acp_reply="已提交。")
    assert FakeAcp.prompts[-1][2] == "步骤四：提交"


def test_mention_interop_with_gah(env):
    """GAH -> @codex mention -> GAH shares context both ways without repeating."""
    env.send("我在写一个调度器", ga_reply="了解，调度器项目。")
    env.send("@codex 帮我选数据结构", acp_reply="建议用最小堆 heapq。")

    codex_prompt = FakeAcp.prompts[-1][2]
    assert "调度器" in codex_prompt
    assert codex_prompt.endswith("帮我选数据结构")

    env.send("就按刚才建议的数据结构继续", ga_reply="好的，用最小堆。")
    assert "最小堆 heapq" in env.ga_queries[1]
    assert "我在写一个调度器" not in env.ga_queries[1]

    env.send("下一步", ga_reply="下一步。")
    assert env.ga_queries[2] == "下一步"


def test_worldline_rewind_re_injects_handoff(env):
    """If worldline rewinds past the GA turn that consumed the handoff, the new branch gets it again."""
    env.bind(env.sid, agent="claude")
    env.send("关键参数 timeout=30", acp_reply="记住 timeout=30。")
    snapshot_before_ga = list(env.sessions.transcript(env.sid)["messages"])

    env.bind(env.sid, agent="")
    env.send("分支 A 提问", ga_reply="A 答复")
    assert "timeout=30" in env.ga_queries[0]

    # Rewind transcript to before the GA turn (as worldline edit/resend does).
    _save_messages(env.sessions, env.sid, snapshot_before_ga)
    env.send("分支 B 重问", ga_reply="B 答复")
    assert "timeout=30" in env.ga_queries[1]


def test_format_handoff_caps_turns_chars_and_summarizes_tools(acp):
    """Long history is capped to recent turns / ~8K chars, thinking is omitted, tool outputs summarized."""
    huge_output = "LINE " * 5000  # 25,000 chars
    many_tools = [
        {"name": f"Run tool_{i}", "status": "done", "ok": i != 1,
         "data": {"kind": "execute", "status": "completed", "output": f"out-{i} " + huge_output}}
        for i in range(9)
    ]
    messages = []
    for i in range(15):
        messages.append(_user_msg(f"问题 #{i}: " + ("背景细节 " * 60), run_id=f"r{i}"))
        messages.append(_asst_msg(
            f"回答 #{i}: " + ("结论内容 " * 80),
            model="acp:claude:sonnet",
            status="done",
            run_id=f"r{i}",
            tools=many_tools if i == 14 else [],
            thinking="INTERNAL_SECRET_THINKING_DO_NOT_LEAK",
        ))

    text = acp.format_handoff(messages, acp_only=True, header="Test handoff")
    assert text
    # Total size stays near the ~8K budget (header + omission note + body).
    assert len(text) <= acp.HANDOFF_MAX_CHARS + 300
    # Most recent turn is preserved; earliest turns are omitted with a count note.
    assert "问题 #14" in text
    assert "回答 #14" in text
    assert "问题 #0" not in text
    assert "earlier turn(s) omitted" in text
    # Thinking is excluded.
    assert "INTERNAL_SECRET_THINKING_DO_NOT_LEAK" not in text
    # Tool outputs are summarized concisely and capped in count.
    assert "- [tool] Run tool_0 (ok):" in text
    assert "- [tool] Run tool_1 (failed):" in text
    assert f"(+{9 - acp.HANDOFF_MAX_TOOLS} more tool calls)" in text
    assert len(huge_output) > 10000 and huge_output[:500] not in text


def test_format_handoff_fallback_to_plain_text_and_skips_empty_errors(acp):
    """Assistant messages without turns fall back to message.text; empty errored messages are skipped."""
    messages = [
        _user_msg("第一句"),
        {"role": "assistant", "text": "纯文本回复", "model": "acp:codex", "status": "done", "turns": []},
        _user_msg("失败的一句"),
        {"role": "assistant", "text": "", "model": "acp:codex", "status": "error", "turns": []},
    ]
    text = acp.format_handoff(messages, acp_only=True, header="Test")
    assert "纯文本回复" in text
    assert "失败的一句" not in text


def test_failed_acp_prompt_does_not_consume_handoff(env):
    """If the new ACP agent fails on session/prompt before replying, retrying still injects prior context."""
    env.bind(env.sid, agent="claude")
    env.send("模块名叫 billing", acp_reply="记住了，模块名 billing。")

    env.bind(env.sid, agent="codex")
    FakeAcp.fail_prompt = True
    with pytest.raises(RuntimeError, match="simulated acp failure"):
        env.send("继续写 billing 的测试")
    assert "模块名叫 billing" in FakeAcp.prompts[-1][2]

    # Retry succeeds -> codex's session was saved during open(), resumed=True,
    # but handoff was never acked, so retry still injects claude's context.
    FakeAcp.fail_prompt = False
    env.send("重新尝试写 billing 的测试", acp_reply="已生成 billing 测试。")
    assert "模块名叫 billing" in FakeAcp.prompts[-1][2]

    # Next turn on codex does not repeat.
    env.send("补充边界用例", acp_reply="已补充。")
    assert FakeAcp.prompts[-1][2] == "补充边界用例"


def test_gah_stub_answers_followup_from_injected_context_and_keeps_history(env):
    """End-to-end stub: ACP 2 turns -> GAH follow-up answers from injected context -> later turn uses history."""
    env.bind(env.sid, agent="claude", model="sonnet-4")
    env.send("我们决定采用 Redis 7 作为缓存", acp_reply="明白，缓存选型为 Redis 7。")
    env.send("过期时间统一设为 300 秒", acp_reply="已记录默认 TTL 为 300 秒。",
             acp_tools=[{"name": "Read cache.py", "status": "done", "ok": True,
                         "data": {"kind": "read", "status": "completed", "output": "TTL = 300\nBACKEND = 'redis'"}}])

    # Switch back to GAH; simulate a stateful GAH model that answers from its accumulated history.
    env.bind(env.sid, agent="")
    backend_history = []

    def stateful_ga(query):
        # Verify the stub only knows what has ever entered backend_history + current query.
        full_context = "\n".join([*backend_history, query])
        backend_history.append(query)
        found = []
        if "Redis 7" in full_context:
            found.append("Redis 7")
        if "300 秒" in full_context:
            found.append("300s")
        return "记住的选型: " + (", ".join(found) or "未知")

    # Turn 3 (GAH): receives injected ACP transcript and answers correctly.
    rid3 = "run-stateful-3"
    msgs = list(env.sessions.transcript(env.sid)["messages"])
    msgs.extend([_user_msg("刚才我们定的缓存和过期时间是什么？", run_id=rid3),
                 {"role": "assistant", "text": "", "status": "running", "turns": [], "run_id": rid3}])
    _save_messages(env.sessions, env.sid, msgs)
    bridge3 = DirectRpcBridge(env.rpc, env.sid, rid3)
    ctx3 = FakeCtx(bridge3, env.sessions.path.parent)
    reply3 = env.acp.direct_request(
        ctx3, env.config,
        {"source": "user", "query": "刚才我们定的缓存和过期时间是什么？"},
        lambda req: stateful_ga(req["query"]),
    )
    assert reply3 == "记住的选型: Redis 7, 300s"
    assert "- [tool] Read cache.py (ok): TTL = 300 BACKEND = 'redis'" in backend_history[0]
    msgs[-1] = _asst_msg(reply3, model="gpt-5.4", status="done", run_id=rid3)
    _save_messages(env.sessions, env.sid, msgs)

    # Turn 4 (GAH): no re-injection, yet GAH still remembers via backend_history.
    rid4 = "run-stateful-4"
    msgs.extend([_user_msg("再重复一遍选型", run_id=rid4),
                 {"role": "assistant", "text": "", "status": "running", "turns": [], "run_id": rid4}])
    _save_messages(env.sessions, env.sid, msgs)
    bridge4 = DirectRpcBridge(env.rpc, env.sid, rid4)
    ctx4 = FakeCtx(bridge4, env.sessions.path.parent)
    reply4 = env.acp.direct_request(
        ctx4, env.config,
        {"source": "user", "query": "再重复一遍选型"},
        lambda req: stateful_ga(req["query"]),
    )
    assert backend_history[1] == "再重复一遍选型"
    assert reply4 == "记住的选型: Redis 7, 300s"
