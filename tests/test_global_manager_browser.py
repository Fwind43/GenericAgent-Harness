"""Real-browser regression tests for global-manager pending/progress/error/retry UX.

Runs against an isolated local ui-web server on an ephemeral port with a temporary SQLite DB.
No live model, user config, or fixed port is touched.
"""
import importlib.util
from pathlib import Path
import threading

import pytest

pw = pytest.importorskip("playwright.sync_api")

from ga_harness.sessions import Sessions


def _load_test_frontend():
    spec = importlib.util.spec_from_file_location("_gah_test_frontend", Path(__file__).with_name("test_frontend.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_tf = _load_test_frontend()
PLUGINS, _mount_with = _tf.PLUGINS, _tf._mount_with


class ManagerAgent:
    def __init__(self, ctx):
        self.ctx = ctx
        self.calls = []
        self.tool_started = threading.Event()
        self.release_tool = threading.Event()
        self.stall_started = threading.Event()
        self.release_stall = threading.Event()
        self.fail_once = False

    def run(self, task, timeout=None):
        self.calls.append(task)
        e = self.ctx.emit
        if task == "今天天气如何":
            e("turn.start", {"turn": 1})
            e("assistant.text", {"turn": 1, "summary": "先派后台查实时天气", "reply": ""})
            e("tool.call", {"id": "1.0", "turn": 1, "index": 0, "name": "manager_assign",
                            "args": {"title": "查天气", "goal": "查北京天气"}})
            self.tool_started.set()
            if not self.release_tool.wait(10):
                raise RuntimeError("test did not release tool")
            e("tool.result", {"id": "1.0", "turn": 1, "index": 0, "name": "manager_assign",
                              "ok": True, "data": {"status": "queued"}, "seconds": 0.05})
            e("turn.end", {"turn": 1})
            e("turn.start", {"turn": 2})
            reply = "已安排后台查今天天气，查到后立刻在这里告诉你。"
            e("assistant.text", {"turn": 2, "summary": "", "reply": reply})
            return reply
        if task == "stall-then-ok":
            if len([c for c in self.calls if c == "stall-then-ok"]) == 1:
                e("turn.start", {"turn": 1})
                self.stall_started.set()
                self.release_stall.wait(15)
                return ""
            e("turn.start", {"turn": 1})
            reply = "重新发送后恢复正常。"
            e("assistant.text", {"turn": 1, "summary": "", "reply": reply})
            return reply
        if task == "fail-once":
            if self.fail_once:
                self.fail_once = False
                raise RuntimeError("upstream timeout")
            e("turn.start", {"turn": 1})
            reply = "重试后已成功回复。"
            e("assistant.text", {"turn": 1, "summary": "", "reply": reply})
            return reply
        if task == "tool-only-reply":
            e("turn.start", {"turn": 1})
            e("assistant.text", {"turn": 1, "summary": "", "reply": "工具轮次附带的回复也可见。"})
            e("tool.call", {"id": "1.0", "turn": 1, "index": 0, "name": "manager_board", "args": {}})
            e("tool.result", {"id": "1.0", "turn": 1, "index": 0, "name": "manager_board",
                              "ok": True, "data": {"items": []}, "seconds": 0.02})
            e("turn.end", {"turn": 1})
            return "工具轮次附带的回复也可见。"
        e("turn.start", {"turn": 1})
        reply = f"收到：{task}"
        e("assistant.text", {"turn": 1, "summary": "", "reply": reply})
        return reply

    def abort(self):
        self.release_tool.set()
        self.release_stall.set()


@pytest.fixture
def manager_app(tmp_path, monkeypatch):
    monkeypatch.setenv("GAH_HOME", str(tmp_path / "home"))
    rt = _mount_with(tmp_path, ManagerAgent, "ui-web",
                     {"port": 0, "open_browser": False, "log": lambda *args: None})
    fe = rt.ctx.get("frontend")
    sessions = Sessions(rt.ctx.get("agent"), tmp_path / "sessions.db")
    fe.sessions = sessions
    mgr_sid = sessions.current(light=True)["id"]
    gm_dir = PLUGINS / "global-manager"
    rq_dir = PLUGINS / "run-queue"
    fe.web.register(
        "global-manager",
        script=gm_dir / "client.js",
        style=gm_dir / "client.css",
        order=31,
        routes={
            ("POST", "open"): lambda req: (200, {"session_id": mgr_sid}),
            ("GET", "board"): lambda req: (200, {"session_id": mgr_sid, "items": []}),
        },
    )
    fe.web.register(
        "run-queue",
        script=rq_dir / "client.js",
        style=rq_dir / "client.css",
        order=35,
        routes={
            ("POST", "add"): lambda req: (503, {"error": "queue service unavailable"}),
        },
    )
    offs = fe._subscribe()
    base = fe.start()
    try:
        yield fe, rt.ctx.get("agent"), base
    finally:
        rt.ctx.get("agent").abort()
        for off in offs:
            off()
        rt.dispose()
        sessions.close()


def _launch_browser(p):
    for kwargs in ({}, {"channel": "chromium"}, {"channel": "chrome"}, {"channel": "msedge"}):
        try:
            return p.chromium.launch(**kwargs)
        except Exception:
            continue
    pytest.skip("no Playwright Chromium/Chrome/Edge browser executable available")


def _open_manager_page(browser, base):
    context = browser.new_context(locale="zh-CN")
    page = context.new_page()
    page.add_init_script("localStorage.setItem('gah-lang', 'zh');")
    page.goto(base, wait_until="domcontentloaded")
    page.locator("#input").wait_for()
    # Wait for global-manager plugin to bind and activate the manager placeholder.
    page.wait_for_function(
        "() => document.querySelector('#form #input')?.placeholder?.includes('总管')",
        timeout=10000,
    )
    return context, page


def test_manager_live_progress_and_reply(manager_app):
    _, agent, base = manager_app
    with pw.sync_playwright() as p:
        browser = _launch_browser(p)
        try:
            ctx, page = _open_manager_page(browser, base)
            try:
                page.fill("#input", "今天天气如何")
                page.click("#send")
                assert agent.tool_started.wait(5)
                # While manager_assign is running, the user sees concrete progress instead of blind silence.
                pending = page.locator(".gah-manager-pending")
                pending.wait_for(timeout=5000)
                assert "正在派发后台任务" in pending.inner_text()

                agent.release_tool.set()
                page.locator(".gah-manager-message .talk-say", has_text="已安排后台查今天天气").wait_for(timeout=5000)
                assert page.locator(".gah-manager-pending").count() == 0
            finally:
                ctx.close()
        finally:
            browser.close()


def test_manager_send_failure_keeps_draft_and_retries(manager_app):
    _, _, base = manager_app
    with pw.sync_playwright() as p:
        browser = _launch_browser(p)
        try:
            ctx, page = _open_manager_page(browser, base)
            try:
                failed = {"count": 0}

                def fail_first_run(route):
                    if failed["count"] == 0:
                        failed["count"] += 1
                        route.fulfill(status=503, content_type="application/json",
                                      body='{"error":"gateway unavailable"}')
                    else:
                        route.continue_()

                page.route("**/api/run", fail_first_run)
                page.fill("#input", "测试失败重试")
                page.click("#send")

                notice = page.locator("#notice")
                notice.wait_for(state="visible", timeout=5000)
                assert "gateway unavailable" in notice.inner_text()
                # Draft must remain intact and Retry button must be offered.
                assert page.input_value("#input") == "测试失败重试"
                retry_btn = page.locator("#notice .notice-retry")
                retry_btn.wait_for(state="visible", timeout=5000)
                retry_btn.click()

                page.locator(".gah-manager-message .talk-say", has_text="收到：测试失败重试").wait_for(timeout=5000)
                assert page.input_value("#input") == ""
            finally:
                ctx.close()
        finally:
            browser.close()


def test_manager_stalled_run_offers_recovery_and_stop_retry(manager_app):
    _, agent, base = manager_app
    with pw.sync_playwright() as p:
        browser = _launch_browser(p)
        try:
            ctx, page = _open_manager_page(browser, base)
            try:
                page.evaluate("window.GAH_MANAGER_STALL_MS = 350;")
                page.fill("#input", "stall-then-ok")
                page.click("#send")
                assert agent.stall_started.wait(5)

                warn = page.locator(".gah-manager-pending.warn")
                warn.wait_for(timeout=5000)
                assert "长时间未响应" in warn.inner_text()
                warn.locator("button", has_text="停止并重试").click()

                page.locator(".gah-manager-message .talk-say", has_text="重新发送后恢复正常").wait_for(timeout=8000)
            finally:
                ctx.close()
        finally:
            browser.close()


def test_manager_failed_run_retry_and_tool_turn_reply_preserved(manager_app):
    _, agent, base = manager_app
    agent.fail_once = True
    with pw.sync_playwright() as p:
        browser = _launch_browser(p)
        try:
            ctx, page = _open_manager_page(browser, base)
            try:
                page.fill("#input", "fail-once")
                page.click("#send")
                status = page.locator(".gah-manager-message .status.error")
                status.wait_for(timeout=5000)
                assert "upstream timeout" in status.inner_text()
                status.locator("button", has_text="重试").click()
                page.locator(".gah-manager-message .talk-say", has_text="重试后已成功回复").wait_for(timeout=5000)

                # Tool-turn reply on a settled message must not vanish.
                page.fill("#input", "tool-only-reply")
                page.click("#send")
                page.locator(".gah-manager-message .talk-say", has_text="工具轮次附带的回复也可见").wait_for(timeout=5000)
            finally:
                ctx.close()
        finally:
            browser.close()


def test_manager_followup_interceptor_failure_preserves_draft(manager_app):
    _, agent, base = manager_app
    with pw.sync_playwright() as p:
        browser = _launch_browser(p)
        try:
            ctx, page = _open_manager_page(browser, base)
            try:
                page.fill("#input", "今天天气如何")
                page.click("#send")
                assert agent.tool_started.wait(5)

                # While running, sending a follow-up hits run-queue/add which returns 503.
                page.fill("#input", "改查深圳天气")
                page.click("#send")
                notice = page.locator("#notice")
                notice.wait_for(state="visible", timeout=5000)
                assert "queue service unavailable" in notice.inner_text()
                # Regression: failed interceptor must NOT wipe the follow-up draft.
                assert page.input_value("#input") == "改查深圳天气"
                assert page.locator("#notice .notice-retry").is_visible()
            finally:
                agent.release_tool.set()
                ctx.close()
        finally:
            browser.close()
