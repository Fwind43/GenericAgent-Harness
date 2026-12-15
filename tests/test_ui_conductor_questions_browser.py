"""Built host + plugins, synthetic sessions only. Build ui-web before running.

GAH_TEST_WEB_DIST can point to an isolated Vite output instead of ui-web/dist.
The session and global boards share drafts, even when question IDs collide.
After a reply, assert the complete list: the previous rows can still be visible
until the asynchronous refresh finishes.
"""
import json
import os
import re
from pathlib import Path
from urllib.parse import urlsplit

import pytest

pw = pytest.importorskip("playwright.sync_api")
PLUGINS = Path(__file__).resolve().parents[1] / "ga_harness" / "plugins"
WEB = PLUGINS / "ui-web"
DIST = Path(os.environ.get("GAH_TEST_WEB_DIST", WEB / "dist"))


@pytest.fixture(scope="module")
def browser():
    with pw.sync_playwright() as p:
        # Also work on installations with full Chromium but no headless shell.
        chromium = Path(p.chromium.executable_path)
        with p.chromium.launch(executable_path=chromium if chromium.exists() else None) as instance:
            yield instance


@pytest.fixture
def messages():
    return []


@pytest.fixture
def web_plugins():
    return ["web-sessions", "conductor", "conductor-questions"]


@pytest.fixture
def conductor_state():
    return dict(enabled=["A", "B"], children={}, tasks=[])


@pytest.fixture
def questions(browser, messages, web_plugins, conductor_state):
    page = browser.new_page()
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    assets = {"/": DIST / "index.html"}
    assets.update({f"/assets/{p.name}": p for p in (DIST / "assets").glob("*")})
    assets.update({f"/ui-web-assets/{p.name}": p for p in WEB.glob("*") if p.suffix in (".css", ".js", ".png")})
    plugins = []
    for name in ("web-sessions", "conductor", "conductor-questions"):
        script, style = f"/{name}/client.js", f"/{name}/client.css"
        assets[script], assets[style] = PLUGINS / name / "client.js", PLUGINS / name / "client.css"
        plugins.append(dict(name=name, rev=1, script=script, style=style))
    # The question ID alone must never identify a draft, a lock or a destination.
    rows = [dict(id="q1", parent=s, question=f"Question {s}", status="pending", created=1700000000,
                 session_title=f"Session {s}", options=["First", "Second"]) for s in ("A", "B")]
    lists, answers = [], []
    current = "A"

    def state():
        by_session = {s: sum(q["status"] == "pending" and q["parent"] == s for q in rows) for s in ("A", "B")}
        summary = dict(pending=sum(by_session.values()), by_session=by_session, revision=len(answers))
        snapshot = dict(session_id=current, sessions=[dict(id=s, title=f"Session {s}") for s in ("A", "B")],
                        running=False, messages=messages, web_plugins=[p for p in plugins if p["name"] in web_plugins],
                        conductor=conductor_state)
        if "conductor-questions" in web_plugins:
            snapshot["conductor-questions"] = dict(question_summary=summary)
        return snapshot

    def serve(route):
        nonlocal current
        path = urlsplit(route.request.url).path
        if path in assets:
            return route.fulfill(path=assets[path])
        if path == "/api/state":
            return route.fulfill(json=state())
        if path == "/api/sessions":
            body = route.request.post_data_json
            assert body["action"] == "select" and body["id"] in ("A", "B")
            current = body["id"]
            return route.fulfill(json=state())
        if path == "/api/events":
            return route.fulfill(content_type="text/event-stream",
                                 body=f"event: snapshot\ndata: {json.dumps(state())}\n\n")
        if path == "/api/p/conductor-questions/questions":
            body = route.request.post_data_json
            lists.append(body)
            scoped = [q for q in rows if q["parent"] == body.get("session_id", q["parent"])]
            counts = {s: sum(q["status"] == s for q in scoped) for s in ("pending", "answered", "resolved")}
            items = [q for q in scoped if q["status"] == body["status"]]
            start = body["offset"]
            return route.fulfill(json=dict(items=items[start:start + body["limit"]], total=len(items), counts=counts))
        if path == "/api/p/conductor-questions/question_answer":
            body = route.request.post_data_json
            answers.append(body)
            for q in rows:
                if (q["parent"], q["id"]) == (body["session_id"], body["question_id"]):
                    if q["status"] != "pending" or q.get("round") != body.get("round"):
                        return route.fulfill(json={"ok": False, "error": "Stale round"})
                    q.update(status="answered", answer=body["answer"])
                    return route.fulfill(json={"ok": True})
        route.fulfill(status=404, json={"error": path})

    page.route("**/*", serve)
    try:
        yield page, lists, answers, rows
    finally:
        page.close()
        assert not errors


def add_runs(messages, triggers):
    # Runs.start attaches source and metadata to the triggering user row, not the assistant.
    for i, trigger in enumerate(triggers):
        run = dict(run_id=f"r{i}", created_at=1700000000 + i)
        messages.append(dict(role="user", **run, **trigger))
        messages.append(dict(role="assistant", text="Done", status="done", turns=[], **run))


@pytest.mark.parametrize("child", [False, True], ids=["not-enabled", "child"])
def test_only_parent_gets_session_questions(questions, conductor_state, child):
    page, lists, answers, _ = questions
    if child:
        conductor_state["children"]["A"] = dict(parent="B", task_id="t1")
    else:
        conductor_state["enabled"].remove("A")
    page.goto("http://questions.test/")
    link = page.locator('.gah-page-link[data-page="conductor-questions"]')
    pw.expect(link).to_contain_text("(2)")
    pw.expect(page.locator("#gah-view-tab-conductor-questions")).to_have_count(0)
    pw.expect(page.locator("#form .gq-chat")).to_have_count(0)
    link.click()
    pw.expect(page.locator(".gah-questions:visible h3")).to_have_text(["Question A", "Question B"])
    assert lists and all("session_id" not in body for body in lists)
    assert not answers


def open_session_questions(page):
    page.locator("#gah-view-tab-conductor-questions").click()
    return page.locator("#gah-view-conductor-questions")


def test_switching_parents_keeps_questions_opt_in(questions):
    page, _, answers, _ = questions
    page.goto("http://questions.test/")
    chat = page.locator("#gah-view-tab-chat")
    pick = page.locator(".gq-chat-pick")
    pw.expect(pick).to_contain_text("Question A")
    local = open_session_questions(page)
    local.locator("textarea").fill("Draft A")

    # Both parents have the same pending count. Selection belongs only to A.
    for name in ("B", "A"):
        page.locator(".gah-sess-title").filter(has_text=f"Session {name}").click()
        pw.expect(pick).to_contain_text(f"Question {name}")
        pw.expect(chat).to_have_attribute("aria-selected", "true")
        pw.expect(local).to_be_hidden()
        pw.expect(page.locator("#input")).to_be_visible()
    pw.expect(open_session_questions(page).locator("textarea")).to_have_value("Draft A")
    assert not answers


def test_questions_hot_toggle(questions, messages, web_plugins):
    page, lists, answers, _ = questions
    name = "conductor-questions"
    web_plugins.remove(name)
    page.add_init_script("localStorage.setItem('gah-lang', 'en')")
    add_runs(messages, [dict(text="Saved reply", source="conductor",
                             metadata=dict(conductor=dict(kind="question_answer"))), dict(text="Next")])
    assets = page.locator('head [data-gah-plugin="conductor-questions"]')
    local = page.locator("#gah-view-tab-conductor-questions")
    link = page.locator('.gah-page-link[data-page="conductor-questions"]')
    process = page.locator("#gah-view-tab-conductor")
    labels = page.locator("#thread .cw-label")
    rail = page.locator(".gah-msg-nav-node").first
    chat = page.locator("#form .gq-chat")
    page.goto("http://questions.test/")
    pw.expect(process).to_be_visible()
    pw.expect(assets).to_have_count(0)
    pw.expect(local).to_have_count(0)
    pw.expect(labels).to_have_count(0)
    assert not lists

    # Apply full SDK snapshots on a single document, including unchanged historical rows.
    for _ in range(2):
        web_plugins.append(name)
        page.evaluate("() => window.GAH.host.refresh()")
        pw.expect(local).to_be_visible()
        pw.expect(assets).to_have_count(2)
        pw.expect(link).to_have_count(1)
        pw.expect(local).to_contain_text("(1)")
        pw.expect(page.locator("#gah-view-tab-chat")).to_have_attribute("aria-selected", "true")
        pw.expect(labels).to_have_text(["Question reply"])
        pw.expect(rail).to_have_attribute("aria-label", re.compile("Question reply$"))
        chat.locator(".gq-chat-pick").click()
        draft = chat.locator("textarea")
        pw.expect(draft).to_have_value("")
        draft.fill("Unsaved")

        web_plugins.remove(name)
        page.evaluate("() => window.GAH.host.refresh()")
        for element in (assets, local, link, chat, labels):
            pw.expect(element).to_have_count(0)
        pw.expect(rail).to_have_attribute("aria-label", re.compile("Saved reply$"))
        count = len(lists)
        process.click()
        pw.expect(page.locator("#gah-view-conductor .gah-proc-event-tag")).to_have_text(["Task wake-up", "User message"])
        page.locator("#gah-view-tab-chat").click()
        assert len(lists) == count and not answers


@pytest.mark.parametrize("lang,reply,description,active,event", [
    ("zh", "问题单回复", "用户回复了问题单", "自主推进", "事件触发"),
    ("en", "Question reply", "The user replied to the question", "Autopilot", "Event triggered"),
])
def test_chat_question_reply_and_navigation(questions, messages, lang, reply, description, active, event):
    page, _, answers, _ = questions
    page.add_init_script(f"localStorage.setItem('gah-lang', '{lang}')")
    notice = dict(conductor=dict(kind="question_answer", question_id="q1", task_id="t1"))
    text = "Question reply: blue"
    add_runs(messages, [
        dict(text=text, source="conductor", metadata=notice),
        dict(text=text),
        dict(text=text, source="conductor"),
        dict(text=text, source="user", metadata=notice),
        dict(text=text, metadata=notice),
        dict(text="Finished", source="conductor", metadata=dict(conductor=dict(kind="wake"))),
        dict(text="Review", source="conductor", metadata=dict(conductor=dict(kind="review"))),
        dict(text="[Conductor] Delegated task(s) finished:"),
        dict(text="[Conductor] Task(s) still awaiting your review:"),
        dict(text="[Autopilot] Continuing"),
        dict(text="Continuing", source="conductor", metadata=dict(conductor=dict(kind="active"))),
        dict(text="Event", source="conductor-reflect", metadata=dict(conductor=dict(kind="reflect"))),
        dict(text="Repo change", source="conductor-reflect", metadata=notice),
        dict(text="[Conductor] Active mode: green", source="conductor",
             metadata=dict(conductor=dict(kind="question_answer"))),
    ])
    page.goto("http://questions.test/")
    pw.expect(page.locator("#gah-view-tab-conductor-questions")).to_contain_text("(1)")
    pw.expect(page.locator("#gah-view-tab-chat")).to_have_attribute("aria-selected", "true")
    # Jump to the first question so the window includes all 28 fixture messages.
    rail = page.locator(".gah-msg-nav-node")
    rail.first.evaluate("el => el.click()")
    cards = page.locator("#thread .conductor-wake")
    pw.expect(cards.locator(".cw-label")).to_have_text([reply, active, active, event, event, reply])
    for card in (cards.first, cards.last):
        pw.expect(card).to_be_visible()
        pw.expect(card.locator(".cw-head > span").nth(1)).to_have_text(description)
        pw.expect(card.locator(".cw-details")).to_have_count(0)
        pw.expect(card).not_to_contain_text("blue")
        pw.expect(card).not_to_contain_text("green")
    pw.expect(page.locator("#thread .msg.user")).to_have_count(4)
    expected = [reply, text, text, text, text, active, active, event, event, reply]
    pw.expect(rail).to_have_count(len(expected))
    assert rail.first.get_attribute("aria-label").endswith(reply)
    rail.first.hover()
    pw.expect(page.locator(".gah-msg-nav-item .t")).to_have_text(expected)
    assert not answers


@pytest.mark.parametrize("lang,reply,wake,event,user", [
    ("zh", "问题单回复", "子任务唤醒", "事件通知", "用户消息"),
    ("en", "Question reply", "Task wake-up", "Event", "User message"),
])
def test_process_question_reply_label(questions, messages, lang, reply, wake, event, user):
    page, _, answers, _ = questions
    page.add_init_script(f"localStorage.setItem('gah-lang', '{lang}')")
    notice = dict(conductor=dict(kind="question_answer", question_id="q1", task_id="t1"))
    text = "Question reply: approved"
    add_runs(messages, [
        dict(text=text, source="conductor", metadata=notice),
        dict(text=text),
        dict(text=text, source="user", metadata=notice),
        dict(text=text, source="conductor"),
        dict(text="Finished", source="conductor", metadata=dict(conductor=dict(kind="wake", tasks=[]))),
        dict(text="[Conductor] Delegated task(s) finished:"),
        dict(text="Repo change", source="conductor-reflect"),
        dict(text="[Conductor event · repo]"),
    ])

    page.goto("http://questions.test/")
    page.locator("#gah-view-tab-conductor").click()
    # Avoid scrolling the button into view, which can trigger an automatic prepend.
    page.locator("#gah-view-conductor .gah-load-earlier").evaluate("el => el.click()")
    tags = page.locator("#gah-view-conductor .gah-proc-event-tag")
    pw.expect(tags).to_have_text([reply, user, user, wake, wake, wake, event, event])
    assert not answers


@pytest.mark.parametrize("width", [1280, 375])
def test_global_reply_preserves_local_draft(questions, width):
    page, lists, answers, _ = questions
    page.set_viewport_size(dict(width=width, height=800))
    page.goto("http://questions.test/")
    local = open_session_questions(page)
    pw.expect(local.locator("h3")).to_have_text("Question A")
    pw.expect(page.locator("#gah-view-tab-conductor-questions")).to_contain_text("(1)")
    draft = "A only — 尚未提交"
    local.locator("textarea").fill(draft)
    assert lists[0]["session_id"] == "A"

    if width == 375:
        page.locator("#sideOpen").click()
    link = page.locator('.gah-page-link[data-page="conductor-questions"]')
    pw.expect(link).to_contain_text("(2)")
    link.click()
    board = page.locator(".gah-questions:visible")
    pw.expect(board.locator("h3")).to_have_text(["Question A", "Question B"])
    assert "session_id" not in lists[-1]
    assert board.evaluate("el => el.scrollWidth <= el.clientWidth && el.querySelector('.gq-scroll').scrollWidth <= el.clientWidth")
    a = board.locator("article").filter(has_text="Question A")
    b = board.locator("article").filter(has_text="Question B")
    pw.expect(a.locator("textarea")).to_have_value(draft)
    pw.expect(b.locator("textarea")).to_have_value("")
    b.get_by_role("button", name="Second").click()
    pw.expect(b.locator("textarea")).to_have_value("Second")
    b.locator('button[type="submit"]').click()
    pw.expect(board.locator("h3")).to_have_text(["Question A"])
    pw.expect(link).to_contain_text("(1)")
    board.locator(".gq-filters button").nth(1).click()
    pw.expect(b.locator(".gq-history")).to_contain_text("Second")
    pw.expect(b.locator("textarea")).to_have_count(0)

    page.locator(".gah-page-close").click()
    pw.expect(local).to_be_visible()
    pw.expect(local.locator("h3")).to_have_text("Question A")
    pw.expect(local.locator("textarea")).to_have_value(draft)
    pw.expect(local.locator('button[type="submit"]')).to_be_enabled()
    assert answers == [dict(session_id="B", question_id="q1", answer="Second")]


def test_failed_reply_preserves_text_for_retry(questions):
    page, _, answers, _ = questions
    page.route("**/api/p/conductor-questions/question_answer*",
               lambda route: route.fulfill(json={"ok": False}), times=1)
    page.goto("http://questions.test/")
    local = open_session_questions(page)
    text = local.locator("textarea")
    submit = local.locator('button[type="submit"]')
    text.fill("   ")
    pw.expect(submit).to_be_disabled()
    text.fill("  Retry this  ")
    submit.click()
    pw.expect(local.locator('form [role="alert"]')).to_be_visible()
    pw.expect(text).to_have_value("  Retry this  ")
    pw.expect(submit).to_be_enabled()
    submit.click()
    pw.expect(local.locator("article")).to_have_count(0)
    pw.expect(local.locator('.gq-scroll[aria-busy="false"] .gq-empty')).to_be_visible()
    assert answers == [dict(session_id="A", question_id="q1", answer="Retry this")]


def test_answering_last_page_returns_to_first_page(questions):
    page, lists, answers, rows = questions
    rows.extend(dict(rows[0], id=f"q{i}", question=f"Item {i}") for i in range(2, 14))
    page.goto("http://questions.test/")
    local = open_session_questions(page)
    pw.expect(local.locator("article")).to_have_count(12)
    local.locator("textarea").first.fill("First page draft")
    local.locator(".gq-pages button").last.click()
    pw.expect(local.locator("h3")).to_have_text(["Item 13"])
    assert lists[-1]["offset"] == 12
    local.locator("textarea").fill("Last page answer")
    local.locator('button[type="submit"]').click()
    pw.expect(local.locator("article")).to_have_count(12)
    pw.expect(local.locator(".gq-pages")).to_have_count(0)
    pw.expect(local.locator("textarea").first).to_have_value("First page draft")
    assert lists[-1]["offset"] == 0
    assert answers == [dict(session_id="A", question_id="q13", answer="Last page answer")]


def global_board(page):
    if page.locator("#sideOpen").is_visible():
        page.locator("#sideOpen").click()
    page.locator('.gah-page-link[data-page="conductor-questions"]').click()
    return page.locator("#gah-page-conductor-questions")


@pytest.mark.parametrize("width,lang,go,send", [
    (1280, "en", "Go to chat", "Reply and run"),
    (375, "zh", "去对话", "回复并执行"),
])
def test_go_to_parent_chat_and_reply(questions, width, lang, go, send):
    page, lists, answers, rows = questions
    for q in rows:
        q.update(round=1, task_id="t1")
    page.set_viewport_size(dict(width=width, height=800))
    page.add_init_script(f"localStorage.setItem('gah-lang', '{lang}')")
    runs = []
    page.on("request", lambda r: runs.append(r.url) if urlsplit(r.url).path == "/api/run" else None)
    page.goto("http://questions.test/")
    local = open_session_questions(page)
    local.locator("textarea").fill("A draft")
    board = global_board(page)
    pw.expect(board.locator(".gq-go-chat")).to_have_text([go, go])
    b = board.locator("article").filter(has_text="Question B")
    b.locator("textarea").fill("B draft")
    with page.expect_request("**/api/sessions*") as request:
        b.locator(".gq-go-chat").click()
    assert request.value.post_data_json == dict(action="select", id="B")
    chat = page.locator("#form .gq-chat")
    pw.expect(chat.locator("h3")).to_have_text("Question B")
    pw.expect(page.locator("#gah-view-tab-chat")).to_have_attribute("aria-selected", "true")
    pw.expect(local).to_be_hidden()
    assert lists[-1]["session_id"] == "B"
    assert chat.evaluate("el => el.scrollWidth <= el.clientWidth && el.closest('form').scrollWidth <= innerWidth")
    text = chat.locator(".gq-chat-reply textarea")
    pw.expect(text).to_have_value("B draft")
    page.locator("#input").fill("Ordinary message")
    text.press("End")
    text.press("Enter")
    pw.expect(text).to_have_value("B draft\n")
    chat.get_by_role("button", name="Second").click()
    pw.expect(text).to_have_value("Second")
    pw.expect(chat.locator(".gq-chat-send")).to_have_text(send)
    chat.locator(".gq-chat-send").click()
    pw.expect(chat).to_have_count(0)
    pw.expect(page.locator("#input")).to_have_value("Ordinary message")
    pw.expect(page.locator("#gah-view-tab-conductor-questions")).to_contain_text("(0)")
    assert not runs
    assert answers == [dict(session_id="B", question_id="q1", round=1, answer="Second")]
    board = global_board(page)
    pw.expect(board.locator("h3")).to_have_text(["Question A"])
    board.locator(".gq-go-chat").click()
    pw.expect(chat.locator("h3")).to_have_text("Question A")
    pw.expect(text).to_have_value("A draft")
    pw.expect(page.locator("#input")).to_have_value("")


def test_chat_pick_cancel_and_follow_up(questions):
    page, _, answers, rows = questions
    first = rows[0]
    first.update(round=1)
    rows.append(dict(first, id="q2", question="Another question"))
    page.goto("http://questions.test/")
    pw.expect(page.locator("#gah-view-tab-conductor-questions")).to_contain_text("(2)")
    picks = page.locator(".gq-chat-pick")
    pw.expect(picks).to_have_count(2)
    text = page.locator(".gq-chat-reply textarea")
    pw.expect(text).to_have_count(0)
    picks.last.click()
    text.fill("Keep q2")
    page.locator(".gq-chat-cancel").click()
    picks.first.click()
    pw.expect(text).to_have_value("")
    assert not answers
    text.fill("  Blue  ")
    page.locator(".gq-chat-send").click()
    pw.expect(picks).to_have_count(1)
    pw.expect(picks).to_contain_text("Another question")
    assert answers == [dict(session_id="A", question_id="q1", round=1, answer="Blue")]

    # Same parent and question ID; only the new round can accept a new answer.
    history = [dict(round=1, question=first["question"], answer=first.pop("answer"), created=first["created"])]
    first.update(round=2, status="pending", question="Which shade?", history=history)
    board = global_board(page)
    follow_up = board.locator("article").filter(has_text="Which shade?")
    pw.expect(follow_up.locator("textarea")).to_have_value("")
    follow_up.locator(".gq-go-chat").click()
    pw.expect(page.locator(".gq-chat h3")).to_have_text("Which shade?")
    page.locator(".gq-rounds summary").click()
    pw.expect(page.locator(".gq-rounds")).to_contain_text("Question A")
    pw.expect(page.locator(".gq-rounds")).to_contain_text("Blue")
    pw.expect(text).to_have_value("")
    text.fill("Navy")
    page.locator(".gq-chat-send").click()
    pw.expect(picks).to_have_count(1)
    picks.click()
    pw.expect(text).to_have_value("Keep q2")
    assert answers[1:] == [dict(session_id="A", question_id="q1", round=2, answer="Navy")]


def test_stale_chat_reply_requires_reselection(questions):
    page, _, answers, rows = questions
    rows[0].update(round=1)
    page.goto("http://questions.test/")
    page.locator(".gq-chat-pick").click()
    text = page.locator(".gq-chat-reply textarea")
    text.fill("Old answer")
    rows[0].update(round=2, question="Changed question")
    page.locator(".gq-chat-send").click()
    pw.expect(page.locator('.gq-chat[aria-busy="false"] [role="status"]')).to_be_visible()
    pw.expect(text).to_have_count(0)
    page.locator(".gq-chat-cancel").click()
    page.locator(".gq-chat-pick").filter(has_text="Changed question").click()
    pw.expect(text).to_have_value("")
    assert rows[0]["status"] == "pending"
    assert answers == [dict(session_id="A", question_id="q1", round=1, answer="Old answer")]
