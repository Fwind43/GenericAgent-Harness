"""With Playwright and Chromium installed, run from the repository root:

    (cd frontend && npm ci && npm run build)
    python -m pytest -q tests/test_conductor_questions_integration_browser.py

Use the actual HTTP/SSE host, SQLite sessions, Runs and worker subprocesses.
Only the GenericAgent runtime and model choices are scripted.
"""
import json
import os
from pathlib import Path
import sys
from threading import Event
from types import SimpleNamespace

import pytest

from ga_harness.kernel import Plugin, Runtime
from ga_harness.kernel.loader import discover
from ga_harness.runs import Runs
from ga_harness.sessions import Sessions
from ga_harness.workspaces import Workspaces

pw = pytest.importorskip("playwright.sync_api")
PLUGINS = Path(__file__).resolve().parents[1] / "ga_harness" / "plugins"


# ga-tools installs the real handlers on the agent module in each spawned worker.
class GenericAgentHandler:
    pass


TOOLS_SCHEMA = []


def load_tool_schema():
    TOOLS_SCHEMA.clear()


class ScriptedAgent:
    def __init__(self, ctx=None):
        self.ctx = ctx
        self.llmclient = SimpleNamespace(backend=SimpleNamespace(history=[], name="fixture-model"), last_tools="")
        self.llmclients = [self.llmclient]
        self.history = []
        self.all_outputs = []
        self.handler = None
        self.is_running = False

    def abort(self):
        pass

    def run(self, task, *, source, **kwargs):
        self.handler = GenericAgentHandler()
        assert self.ctx.get("conductor.bridge").role() == "parent"
        if source == "user":
            args = dict(action="ask", question=task, options=["First", "Second"])
        else:
            assert source == "conductor"
            args = dict(action="list")
        result = self.handler.do_conductor_question(args, None)
        return result.next_prompt


def _apply_agent(ctx, config):
    def outcome(text, **kwargs):
        return SimpleNamespace(text=text, **kwargs)

    sys.modules["agent_loop"] = SimpleNamespace(StepOutcome=outcome)
    agent = ScriptedAgent(ctx)
    ctx.provide("ga.agent", agent)
    ctx.provide("agent", agent)


class AgentManifest:
    name = "scripted-agent"

    def to_plugin(self):
        return Plugin(self.name, _apply_agent)


@pytest.fixture(scope="module")
def browser():
    with pw.sync_playwright() as p:
        chromium = Path(p.chromium.executable_path)
        with p.chromium.launch(executable_path=chromium if chromium.exists() else None) as instance:
            yield instance


@pytest.fixture
def host(tmp_path, monkeypatch):
    for key in list(os.environ):
        if key.startswith("GAH_WEB_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("GAH_HOME", str(tmp_path))
    plugins = discover([PLUGINS])
    runtime = Runtime()
    ctx = runtime.ctx
    agent = ScriptedAgent()
    sessions = Sessions(agent, tmp_path / "sessions.sqlite3")
    sessions.parallel = True
    workspaces = Workspaces(sessions, tmp_path)

    def recipe(extra):
        return [(AgentManifest(), {}), (plugins["ga-tools"], {}), (plugins["conductor-worker"], {})]

    runs = Runs(sessions, workspaces, recipe, emit=ctx.emit, event_retention=0)
    try:
        ctx.provide("agent", agent)
        ctx.provide("ga.agent", agent)
        ctx.provide("sessions", sessions)
        ctx.provide("workspaces", workspaces)
        ctx.provide("runs", runs)
        for name in ("ui-web", "web-sessions", "conductor-reflect", "conductor"):
            runtime.add(plugins[name].to_plugin(), {})
        assert all(h["state"] == "active" for h in runtime.status().values()), runtime.status()
        url = ctx.get("frontend").start()
        yield ctx, sessions, runs, url
    finally:
        runtime.dispose()
        runs.close()


def _ask(sessions, runs, sid, question):
    run = runs.start(question, session_id=sid)
    record = runs.wait(run["id"], timeout=20)
    assert record["status"] == "done", record
    response = json.loads(sessions.get(sid)["messages"][-1]["text"])
    q = response["question"]
    assert q["session_id"] == sid and q["question"] == question and q["status"] == "pending"
    return q["id"]


@pytest.mark.parametrize("lang,reply", [("zh", "问题单回复"), ("en", "Question reply")])
def test_global_answer_wakes_only_its_parent(browser, host, lang, reply):
    ctx, sessions, runs, url = host
    a = sessions.current()["id"]
    sessions.change("rename", a, "Parent A")
    b = sessions.create(title="Parent B")["id"]
    mode = ctx.get("conductor.mode")
    assert mode.toggle(a, True) and mode.toggle(b, True)
    qa = _ask(sessions, runs, a, "Question A")
    qb = _ask(sessions, runs, b, "Question B")
    assert qa != qb
    before = sessions.get(a)["messages"]
    finished = Event()

    # Runs.wait can return before the original ask's run.finished is emitted.
    def on_finished(data):
        if data["session_id"] == b and data["run"]["source"] == "conductor":
            finished.set()

    ctx.on("run.finished", on_finished)

    with browser.new_context(viewport=dict(width=1280, height=800)) as context:
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.add_init_script(f"localStorage.setItem('gah-lang', '{lang}')")
        page.goto(url)
        local = page.locator("#gah-view-conductor-questions")
        pw.expect(local.locator("h3")).to_have_text("Question A")
        pw.expect(page.locator("#gah-view-tab-conductor-questions")).to_contain_text("(1)")
        draft = "A only — 尚未提交"
        local.locator("textarea").fill(draft)
        link = page.locator('.gah-page-link[data-page="conductor"]')
        pw.expect(link).to_contain_text("(2)")
        link.click()
        board = page.locator(".gah-questions:visible")
        pw.expect(board.locator("h3")).to_have_count(2)
        first = board.locator("article").filter(has_text="Question A")
        second = board.locator("article").filter(has_text="Question B")
        pw.expect(first.locator("textarea")).to_have_value(draft)
        pw.expect(second.locator("textarea")).to_have_value("")
        second.get_by_role("button", name="Second").click()
        with page.expect_response("**/api/p/conductor/question_answer") as request:
            second.locator('button[type="submit"]').click()
        response = request.value
        assert response.ok, response.text()
        assert response.request.post_data_json == dict(session_id=b, question_id=qb, answer="Second")
        pw.expect(board.locator("h3")).to_have_text(["Question A"])
        pw.expect(link).to_contain_text("(1)")
        board.locator(".gq-filters button").nth(1).click()
        pw.expect(second.locator(".gq-history")).to_contain_text("Second")
        pw.expect(second.locator("textarea")).to_have_count(0)
        page.locator(".gah-page-close").click()
        pw.expect(local).to_be_visible()
        pw.expect(local.locator("textarea")).to_have_value(draft)
        pw.expect(local.locator('button[type="submit"]')).to_be_enabled()

        assert finished.wait(20), runs.listing()
        assert sessions.get(a)["messages"] == before
        assert len(runs.listing(a)) == 1 and len(runs.listing(b)) == 2
        wake, result = sessions.get(b)["messages"][-2:]
        assert wake["source"] == "conductor" and wake["role"] == "user"
        meta = wake["metadata"]["conductor"]
        assert meta["kind"] == "question_answer" and meta["question_id"] == qb
        assert "Second" in wake["text"] and draft not in wake["text"]
        assert result["status"] == "done", result
        answered, = json.loads(result["text"])["questions"]
        assert answered["id"] == qb and answered["status"] == "answered" and answered["answer"] == "Second"

        page.locator(".gah-sess-title").filter(has_text="Parent B").click()
        page.locator("#gah-view-tab-chat").click()
        card = page.locator("#thread .cw-label")
        pw.expect(card).to_be_visible()
        pw.expect(card).to_have_text(reply)
        page.locator("#gah-view-tab-conductor").click()
        tag = page.locator("#gah-view-conductor .gah-proc-event-tag").last
        pw.expect(tag).to_be_visible()
        pw.expect(tag).to_have_text(reply)
        assert not errors
