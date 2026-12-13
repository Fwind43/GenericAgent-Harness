"""With Playwright and Chromium installed, run from the repository root:

    (cd frontend && npm ci && npm run build)
    python -m pytest -q tests/test_conductor_questions_integration_browser.py

Use the actual HTTP/SSE host, SQLite sessions, Runs and worker subprocesses.
Only the GenericAgent runtime and model choices are scripted.
Set QUESTION_SCREENSHOTS to a directory to capture the Chinese example.
"""
import json
import os
from pathlib import Path
from queue import Queue
import sys
from threading import Event
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

from ga_harness.kernel import Plugin, Runtime
from ga_harness.kernel.loader import Manifest, discover, mount
from ga_harness.plugin_manager import PluginPreferences
from ga_harness.runs import Runs
from ga_harness.sessions import Sessions
from ga_harness.workspaces import Workspaces

pw = pytest.importorskip("playwright.sync_api")
PLUGINS = Path(__file__).resolve().parents[1] / "ga_harness" / "plugins"
QUESTIONS = "conductor-questions"
ANSWER = f"/api/p/{QUESTIONS}/question_answer"
LISTING = f"/api/p/{QUESTIONS}/questions"
LINK = f'.gah-page-link[data-page="{QUESTIONS}"]'

POSTER = "春日市集的海报采用哪种配色？"
VENUE = "读书会在哪个场地举办？"
TIME = "读书会几点开始？"
PLACES = ["庭院", "阅览室"]
TIMES = ["上午十点", "下午两点"]
ORDINARY = "请先整理书单，场地稍后确认。"
WHILE_OFF = "暂时关闭了问题单，请继续整理书单。"
OFF_REPLY = "好的，先继续整理书单。"
FOLLOW = "请根据已选场地继续确认时间。"
RESOLUTION = "已确认：周六下午两点，在阅览室举办读书会。"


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
        bridge = self.ctx.get("conductor.bridge")
        assert bridge.role() == "parent"
        # Check the host's role response through both worker entry points on every run.
        enabled = task != WHILE_OFF
        names = self.ctx.get("ga.tools").names()
        assert "conductor_dispatch" in names
        assert ("conductor_question" in names) == enabled
        assert ("conductor_question" in {s["function"]["name"] for s in bridge.tools()}) == enabled
        assert ("conductor_question" in bridge.prompt()) == enabled
        if task == WHILE_OFF:
            assert source == "user"
            return OFF_REPLY

        def tool(action, **params):
            return self.handler.do_conductor_question(dict(action=action, **params), None).next_prompt

        if source == "user" and task != FOLLOW:
            if task == ORDINARY:
                return "好的，我先整理书单，等你确认场地。"
            if task in (POSTER, VENUE):
                options = PLACES if task == VENUE else ["松绿与米白", "杏黄与浅蓝"]
                result = json.loads(tool("ask", question=task, options=options))
                assert result["question"]["status"] == "pending"
                return f"已将场地和时间分开确认。请先选择{'或'.join(options)}。" if task == VENUE else "请确认海报配色。"
            return tool("ask", question=task, options=["First", "Second"])

        # Read the real session's answer before deciding whether to continue or close.
        listed = tool("list")
        q, = json.loads(listed)["questions"]
        if source == "user":
            assert q["question"] == VENUE and q["answer"] == PLACES[1]
            return tool("follow_up", question_id=q["id"], round=q["round"], question=TIME, options=TIMES)
        assert source == "conductor"
        if q["question"] == TIME:
            assert q["answer"] == TIMES[1]
            return tool("resolve", question_id=q["id"], round=q["round"], resolution=RESOLUTION)
        return listed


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
        if key.startswith("GAH_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("GAH_HOME", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("GAH_WEB_HOST", "127.0.0.1")
    monkeypatch.setenv("GAH_WEB_PORT", "0")
    monkeypatch.setenv("GAH_WEB_OPEN_BROWSER", "0")
    plugins = discover([PLUGINS])
    runtime = Runtime()
    ctx = runtime.ctx
    agent = ScriptedAgent()
    sessions = Sessions(agent, tmp_path / "sessions.sqlite3")
    sessions.parallel = True
    workspaces = Workspaces(sessions, tmp_path)

    def recipe(mode):
        # Standard mode inherits the host stack. Our scripted GA has no turn
        # hooks for mid-run steering. Keep the host's actual worker registrations.
        names = runs.extra_worker_plugins() - {"ga-steer"}
        return [(AgentManifest(), {}), (plugins["ga-tools"], {}),
                *((plugins[name], {}) for name in sorted(names))]

    runs = Runs(sessions, workspaces, recipe, emit=ctx.emit, event_retention=0)
    try:
        ctx.provide("agent", agent)
        ctx.provide("ga.agent", agent)
        ctx.provide("sessions", sessions)
        ctx.provide("workspaces", workspaces)
        ctx.provide("runs", runs)
        # Describe the services supplied above to the real dependency checker.
        # Only mount the web/Conductor stack, never the user's configured profile.
        services = Manifest("fixture-services", "", tmp_path,
                            provides=["agent", "ga.agent", "sessions", "workspaces", "runs"])
        names = ("plugin-manager", "ui-web", "web-sessions", "web-plugins",
                 "conductor-reflect", "conductor", QUESTIONS)
        catalog = {name: plugins[name] for name in names}
        catalog[services.name] = services
        tree = [dict(name=name, disabled=False, config={}) for name in (services.name, *names)]
        preferences = PluginPreferences(tmp_path / "plugins.json", "test", catalog, tree)
        assert not preferences.issues(tree), preferences.issues(tree)
        ctx.provide("plugin.catalog", {"preferences": preferences, "tree": tree})
        assert mount(runtime, tree[1:], catalog) == list(names)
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
        tab = page.locator("#gah-view-tab-conductor-questions")
        pw.expect(tab).to_contain_text("(1)")
        pw.expect(page.locator("#gah-view-tab-chat")).to_have_attribute("aria-selected", "true")
        pw.expect(page.locator(".gq-chat-pick")).to_contain_text("Question A")
        tab.click()
        pw.expect(local.locator("h3")).to_have_text("Question A")
        draft = "A only — 尚未提交"
        local.locator("textarea").fill(draft)
        link = page.locator(LINK)
        pw.expect(link).to_contain_text("(2)")
        link.click()
        board = page.locator(".gah-questions:visible")
        pw.expect(board.locator("h3")).to_have_count(2)
        first = board.locator("article").filter(has_text="Question A")
        second = board.locator("article").filter(has_text="Question B")
        pw.expect(first.locator("textarea")).to_have_value(draft)
        pw.expect(second.locator("textarea")).to_have_value("")
        second.get_by_role("button", name="Second").click()
        with page.expect_response("**" + ANSWER) as request:
            second.locator('button[type="submit"]').click()
        response = request.value
        assert response.ok, response.text()
        assert response.request.post_data_json == dict(session_id=b, question_id=qb, round=1, answer="Second")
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
        assert meta["round"] == 1
        assert "Second" in wake["text"] and draft not in wake["text"]
        assert result["status"] == "done", result
        answered, = json.loads(result["text"])["questions"]
        assert (answered["id"], answered["round"], answered["status"], answered["answer"]) == (
            qb, 1, "answered", "Second")

        page.locator(".gah-sess-title").filter(has_text="Parent B").click()
        pw.expect(tab).to_contain_text("(0)")
        pw.expect(page.locator("#gah-view-tab-chat")).to_have_attribute("aria-selected", "true")
        card = page.locator("#thread .cw-label")
        pw.expect(card).to_be_visible()
        pw.expect(card).to_have_text(reply)
        page.locator("#gah-view-tab-conductor").click()
        tag = page.locator("#gah-view-conductor .gah-proc-event-tag").last
        pw.expect(tag).to_be_visible()
        pw.expect(tag).to_have_text(reply)
        assert not errors


def _global_board(page):
    if page.locator("#sideOpen").is_visible():
        page.locator("#sideOpen").click()
    page.locator(LINK).click()
    board = page.locator(f"#gah-page-{QUESTIONS}")
    pw.expect(board).to_be_visible()
    return board


def _capture(page, name):
    directory = os.environ.get("QUESTION_SCREENSHOTS")
    if directory:
        page.evaluate("document.fonts.ready")
        page.screenshot(path=Path(directory) / f"{name}.png", animations="disabled", caret="hide")


@pytest.fixture
def pending_pair(host):
    ctx, sessions, runs, _ = host
    a = sessions.current()["id"]
    sessions.change("rename", a, "春日市集 · 海报设计")
    b = sessions.create(title="周末读书会 · 活动策划")["id"]
    mode = ctx.get("conductor.mode")
    assert mode.toggle(a, True) and mode.toggle(b, True)
    finished = Queue()
    ctx.on("run.finished", finished.put)

    def completed(sid, source):
        event = finished.get(timeout=20)
        record = event["run"]
        assert (event["session_id"], record["source"], record["status"]) == (sid, source, "done"), record
        return sessions.get(sid)["messages"][-2:]

    for sid, question in [(a, POSTER), (b, VENUE)]:
        runs.start(question, session_id=sid)
        completed(sid, "user")
    return a, b, completed, finished


@pytest.mark.parametrize("width,height", [(1440, 960), (390, 844)])
def test_chat_reply_rounds(browser, host, pending_pair, width, height):
    _, sessions, runs, url = host
    a, b, completed, finished = pending_pair
    before = sessions.get(a)["messages"]
    draft = "建议用松绿，等插画定稿后再确认。"
    unsent = "这条普通消息还没写完"
    answers, ordinary, errors = [], [], []

    def observe(request):
        path = urlsplit(request.url).path
        if path == ANSWER:
            answers.append(request.post_data_json)
        if path == "/api/run":
            ordinary.append(request.post_data_json)

    mobile = width < 600
    with browser.new_context(viewport=dict(width=width, height=height),
                             device_scale_factor=2 if mobile else 1) as context:
        context.add_init_script("localStorage.setItem('gah-lang', 'zh')")
        context.on("request", observe)
        page = context.new_page()
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(url)
        local = page.locator("#gah-view-conductor-questions")
        page.locator("#gah-view-tab-conductor-questions").click()
        pw.expect(local.locator("h3")).to_have_text(POSTER)
        local.locator("textarea").fill(draft)
        with page.expect_response(lambda r: urlsplit(r.url).path == LISTING
                                  and "session_id" not in r.request.post_data_json) as listing:
            board = _global_board(page)
        rows = listing.value.json()["items"]
        assert len(rows) == 2
        ids = {q["session_id"]: q["id"] for q in rows}
        qb = ids[b]
        assert qb != ids[a]
        first = board.locator("article").filter(has_text=POSTER)
        second = board.locator("article").filter(has_text=VENUE)
        pw.expect(first.locator("textarea")).to_have_value(draft)
        pw.expect(second.locator("textarea")).to_have_value("")
        pw.expect(second.locator(".gq-go-chat")).to_have_text("去对话")
        if not mobile:
            _capture(page, "global")
        second.locator("textarea").fill("优先考虑室内")
        with page.expect_response("**/api/sessions*") as switch:
            second.locator(".gq-go-chat").click()
        assert switch.value.request.post_data_json == dict(action="select", id=b)
        assert switch.value.json()["session_id"] == b
        chat = page.locator("#form .gq-chat")
        text = chat.locator(".gq-chat-reply textarea")
        pick = chat.locator(".gq-chat-pick")
        composer = page.locator("#input")
        tab = page.locator("#gah-view-tab-chat")
        count = page.locator("#gah-view-tab-conductor-questions")
        pw.expect(board).to_be_hidden()
        pw.expect(tab).to_have_attribute("aria-selected", "true")
        pw.expect(chat.locator("h3")).to_have_text(VENUE)
        pw.expect(count).to_contain_text("(1)")
        pw.expect(text).to_have_value("优先考虑室内")
        chat.locator(".gq-chat-cancel").click()
        pw.expect(text).to_have_count(0)
        pw.expect(pick).to_contain_text(VENUE)
        assert not answers and not ordinary
        composer.fill(ORDINARY)
        with page.expect_response("**/api/run") as sent:
            page.locator("#send").click()
        assert sent.value.ok, sent.value.text()
        message, reply = completed(b, "user")
        assert message["role"] == "user" and message["text"] == ORDINARY
        assert "source" not in message and "metadata" not in message
        pw.expect(page.locator("#thread")).to_contain_text(reply["text"])
        assert not answers and ordinary == [dict(task=ORDINARY, session_id=b, attachments=[])]
        pw.expect(pick).to_contain_text(VENUE)
        pick.click()
        pw.expect(text).to_have_value("优先考虑室内")
        text.fill(PLACES[1])
        pw.expect(chat.locator(".gq-chat-send")).to_be_enabled()
        for control in (chat.locator("h3"), text, chat.locator(".gq-chat-send"), page.locator("#send")):
            pw.expect(control).to_be_in_viewport(ratio=1)
        assert chat.evaluate("el => el.scrollWidth <= el.clientWidth && el.closest('form').scrollWidth <= innerWidth")
        _capture(page, "mobile" if mobile else "chat")

        # Keep a genuinely unsent round-one draft in another UI, independent of the sender's clear-on-success.
        other = context.new_page()
        other.on("pageerror", lambda error: errors.append(str(error)))
        other.goto(url)
        mirror = _global_board(other)
        old_draft = mirror.locator("article").filter(has_text=VENUE).locator("textarea")
        old_draft.fill("首轮旧草稿")
        pw.expect(old_draft).to_have_value("首轮旧草稿")
        page.bring_to_front()
        composer.fill(unsent)
        expected = []

        def send(number, question, answer):
            pw.expect(chat.locator("h3")).to_have_text(question)
            pw.expect(chat.locator(".gq-round")).to_have_text(f"第 {number} 轮")
            pw.expect(text).to_have_value(answer)
            expected.append(dict(session_id=b, question_id=qb, round=number, answer=answer))
            with page.expect_response("**" + ANSWER) as posted:
                chat.locator(".gq-chat-send").click()
            response = posted.value
            assert response.ok, response.text()
            assert response.request.post_data_json == expected[-1]
            payload = response.json()
            assert payload["ok"] is True, payload
            saved = payload["question"]
            assert (saved["session_id"], saved["id"], saved["round"]) == (b, qb, number)
            assert (saved["status"], saved["question"], saved["answer"]) == ("answered", question, answer)
            wake, result = completed(b, "conductor")
            assert wake["role"] == "user" and wake["source"] == "conductor"
            meta = wake["metadata"]["conductor"]
            assert (meta["kind"], meta["question_id"], meta["round"]) == ("question_answer", qb, number)
            assert question in wake["text"] and answer in wake["text"] and draft not in wake["text"]
            assert unsent not in wake["text"]
            pw.expect(page.locator("#thread .cw-label")).to_have_text(["问题单回复"] * number)
            pw.expect(count).to_contain_text("(0)")
            pw.expect(chat).to_have_count(0)
            pw.expect(mirror.locator("h3")).to_have_text([POSTER])
            pw.expect(composer).to_have_value(unsent)
            assert answers == expected and len(ordinary) == 1
            return json.loads(result["text"])

        answered, = send(1, VENUE, PLACES[1])["questions"]
        assert (answered["id"], answered["round"], answered["status"], answered["answer"]) == (
            qb, 1, "answered", PLACES[1])

        # A separate agent turn makes removal and the subsequent SSE update independently observable.
        composer.focus()
        pw.expect(composer).to_be_focused()
        runs.start(FOLLOW, session_id=b)
        _, result = completed(b, "user")
        follow = json.loads(result["text"])["question"]
        assert (follow["id"], follow["status"], follow["round"], follow["answer"]) == (qb, "pending", 2, "")
        pw.expect(count).to_contain_text("(1)")
        pw.expect(pick).to_contain_text(TIME)
        pw.expect(tab).to_have_attribute("aria-selected", "true")
        pw.expect(composer).to_be_focused()
        pw.expect(composer).to_have_value(unsent)
        pw.expect(text).to_have_count(0)
        pw.expect(mirror.locator("article").filter(has_text=TIME).locator("textarea")).to_have_value("")
        pick.click()
        pw.expect(text).to_have_value("")
        text.fill(TIMES[1])
        resolved = send(2, TIME, TIMES[1])["question"]
        assert (resolved["id"], resolved["status"], resolved["resolution"]) == (qb, "resolved", RESOLUTION)
        previous, = resolved["history"]
        for i, (row, question, answer) in enumerate([(previous, VENUE, PLACES[1]), (resolved, TIME, TIMES[1])], 1):
            assert (row["round"], row["question"], row["answer"]) == (i, question, answer)

        board = _global_board(page)
        pw.expect(board.locator("h3")).to_have_text([POSTER])
        pw.expect(first.locator("textarea")).to_have_value(draft)
        board.locator(".gq-filters button").filter(has_text="已解决").click()
        pw.expect(board.locator("h3")).to_have_text([TIME])
        pw.expect(board.locator(".gq-round")).to_have_text("第 2 轮")
        pw.expect(board.locator("article > .gq-history")).to_contain_text([TIMES[1], RESOLUTION])
        history = board.locator(".gq-rounds")
        pw.expect(history.locator(".gq-history")).to_be_hidden()
        history.locator("summary").click()
        past = history.locator(".gq-history")
        pw.expect(past).to_be_visible()
        for value in ["第 1 轮", VENUE, PLACES[1]]:
            pw.expect(past).to_contain_text(value)
        pw.expect(board.locator("textarea")).to_have_count(0)
        if not mobile:
            _capture(page, "history")
        board.locator(".gq-filters button").filter(has_text="待回复").click()
        first.locator(".gq-go-chat").click()
        pw.expect(chat.locator("h3")).to_have_text(POSTER)
        pw.expect(text).to_have_value(draft)
        assert answers == expected and len(ordinary) == 1
        assert sessions.get(a)["messages"] == before and len(runs.listing(a)) == 1
        assert len(runs.listing(b)) == 5 and finished.empty()
        assert not errors


def _toggle_questions(page, enabled):
    page.locator("#settingsBtn").click()
    page.get_by_role("tab", name="插件", exact=True).click()
    panel = page.locator(".gah-plugin-dialog")
    panel.locator(".plugin-search").fill(QUESTIONS)
    card = panel.locator(f'.plugin-card[data-plugin="{QUESTIONS}"]')
    switch = panel.get_by_role("switch", name=("启用 " if enabled else "停用 ") + QUESTIONS, exact=True)
    pw.expect(card).to_have_attribute("data-state", "disabled" if enabled else "active")
    with page.expect_response(lambda r: urlsplit(r.url).path == "/api/plugins" and r.request.method == "POST") as save:
        switch.click()
    response = save.value
    assert response.ok, response.text()
    body = response.request.post_data_json
    assert (body["action"], body["name"], body["enabled"]) == ("save", QUESTIONS, enabled)
    items = {p["name"]: p for p in response.json()["items"]}
    assert items["conductor"]["state"] == "active"
    item = items[QUESTIONS]
    assert item["hot"] and not item["restart_required"] and item["enabled"] is enabled, item
    assert item["state"] == ("active" if enabled else "disabled"), item
    pw.expect(card).to_have_attribute("data-state", item["state"])
    _capture(page, item["state"])
    page.locator(".gah-settings-close").click()
    pw.expect(panel).to_be_hidden()


@pytest.mark.parametrize("reload_page", [False, True], ids=["same-page", "reload"])
def test_hot_toggle_during_follow_up(browser, host, pending_pair, reload_page):
    _, sessions, runs, url = host
    a, b, completed, finished = pending_pair
    before = sessions.get(a)["messages"]
    errors = []
    with browser.new_context(viewport={"width": 1440, "height": 960}) as context:
        context.add_init_script("localStorage.setItem('gah-lang', 'zh')")
        page = context.new_page()
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(url)
        link = page.locator(LINK)
        tab = page.locator("#gah-view-tab-conductor-questions")
        chat = page.locator("#form .gq-chat")
        pick = chat.locator(".gq-chat-pick")

        def pending():
            state = page.request.get(urlsplit(url)._replace(path="/api/state", query="").geturl()).json()
            assert set(state["conductor"]["enabled"]) == {a, b}
            assert "question_summary" not in state["conductor"]
            summary = state[QUESTIONS]["question_summary"]
            assert summary["pending"] == 2 and summary["by_session"] == {a: 1, b: 1}
            with page.expect_response(lambda r: urlsplit(r.url).path == LISTING
                                      and "session_id" not in r.request.post_data_json) as listing:
                board = _global_board(page)
            rows = listing.value.json()["items"]
            assert len(rows) == 2
            pw.expect(board.locator("article")).to_have_count(2)
            return board, {q["session_id"]: q for q in rows}

        board, initial = pending()
        qb = initial[b]["id"]
        board.locator("article").filter(has_text=VENUE).locator(".gq-go-chat").click()
        pw.expect(chat.locator("h3")).to_have_text(VENUE)
        chat.locator("textarea").fill(PLACES[1])
        chat.locator(".gq-chat-send").click()
        completed(b, "conductor")
        pw.expect(tab).to_contain_text("(0)")
        runs.start(FOLLOW, session_id=b)
        _, result = completed(b, "user")
        follow = json.loads(result["text"])["question"]
        assert (follow["id"], follow["round"]) == (qb, 2)
        pw.expect(pick).to_contain_text(TIME)
        pw.expect(link).to_contain_text("(2)")

        # Stay in B throughout the hot change. No navigation, reload or manual UI refresh.
        _toggle_questions(page, False)
        for ui in (link, tab, chat):
            pw.expect(ui).to_have_count(0)
        state = page.request.get(urlsplit(url)._replace(path="/api/state", query="").geturl()).json()
        assert QUESTIONS not in state and set(state["conductor"]["enabled"]) == {a, b}
        for path in (LISTING, ANSWER):
            assert page.request.post(urlsplit(url)._replace(path=path, query="").geturl(), data={}).status == 404
        page.locator("#input").fill(WHILE_OFF)
        with page.expect_response("**/api/run") as sent:
            page.locator("#send").click()
        assert sent.value.ok, sent.value.text()
        assert sent.value.request.post_data_json == dict(task=WHILE_OFF, session_id=b, attachments=[])
        message, reply = completed(b, "user")
        assert message["role"] == "user" and message["text"] == WHILE_OFF
        assert "source" not in message and "metadata" not in message
        assert reply["text"] == OFF_REPLY
        pw.expect(page.locator("#thread")).to_contain_text(OFF_REPLY)
        _capture(page, "off-chat")

        _toggle_questions(page, True)
        # APIRequestContext does not refresh the open tab's store. Check persistence
        # independently of whether the plugin has reappeared in that tab.
        listing = page.request.post(urlsplit(url)._replace(path=LISTING, query="").geturl(), data={})
        assert listing.ok, listing.text()
        rows = listing.json()["items"]
        assert len(rows) == 2
        restored = {q["session_id"]: q for q in rows}
        assert restored[a] == initial[a]
        current = restored[b]
        assert (current["id"], current["round"], current["question"], current["status"]) == (qb, 2, TIME, "pending")
        assert current["history"] == follow["history"]
        previous, = current["history"]
        assert (previous["round"], previous["question"], previous["answer"]) == (1, VENUE, PLACES[1])

        # A separate reload case must not mask a broken live reactivation.
        if reload_page:
            page.reload()
        try:
            pw.expect(link).to_contain_text("(2)")
            pw.expect(tab).to_contain_text("(1)")
            pw.expect(page.locator("#gah-view-tab-chat")).to_have_attribute("aria-selected", "true")
            pw.expect(page.locator("#input")).to_be_visible()
            pw.expect(pick).to_contain_text(TIME)
            pw.expect(pick).to_be_visible()
        finally:
            _capture(page, "after-reload" if reload_page else "same-page")
        board, displayed = pending()
        assert displayed == restored
        pw.expect(board.locator("h3").filter(has_text=POSTER)).to_be_visible()
        board.locator("article").filter(has_text=TIME).locator(".gq-go-chat").click()
        pw.expect(chat.locator("h3")).to_have_text(TIME)
        chat.locator("textarea").fill(TIMES[1])
        with page.expect_response("**" + ANSWER) as posted:
            chat.locator(".gq-chat-send").click()
        assert posted.value.ok, posted.value.text()
        assert posted.value.request.post_data_json == dict(session_id=b, question_id=qb, round=2, answer=TIMES[1])
        _, result = completed(b, "conductor")
        resolved = json.loads(result["text"])["question"]
        assert (resolved["id"], resolved["status"], resolved["resolution"]) == (qb, "resolved", RESOLUTION)
        pw.expect(page.locator("#thread .cw-label")).to_have_text(["问题单回复"] * 2)
        pw.expect(tab).to_contain_text("(0)")
        pw.expect(link).to_contain_text("(1)")
        assert sessions.get(a)["messages"] == before and len(runs.listing(a)) == 1
        assert len(runs.listing(b)) == 5 and finished.empty()
        assert not errors
