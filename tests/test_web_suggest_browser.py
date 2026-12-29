"""Real-browser check of web-suggest: grey text, Tab, Escape, Loop. No model is called."""
import importlib.util
import time
from pathlib import Path

import pytest

pw = pytest.importorskip("playwright.sync_api")


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


HERE = Path(__file__).resolve().parent
_rq = load("web_suggest_rq_helpers", HERE / "test_run_queue_attachments_browser.py")
queue_app = _rq.queue_app
TEXT = "继续写测试"


def test_tab_fills_and_escape_dismisses(queue_app, monkeypatch):
    fe, agent, base, qctx, _ = queue_app
    mod = load("web_suggest_browser_main", HERE.parent / "ga_harness" / "plugins" / "web-suggest" / "main.py")
    stores = []

    class Captured(mod.Suggestions):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            stores.append(self)

    monkeypatch.setattr(mod, "Suggestions", Captured)
    runs = qctx.extra["runs"]
    runs.register_rpc = lambda name, fn: (lambda: None)
    runs._seed_selection = lambda state: state
    mod.serve(qctx, {"auto": True})
    store, sid = stores[0], fe.snapshot()["session_id"]

    def suggest():
        store.results[sid] = {"text": TEXT, "model": mod.model_of(store._state(sid)), "error": None}
        store.publish(sid)

    with pw.sync_playwright() as p:
        browser = _rq._launch_browser(p)
        page = browser.new_context(locale="zh-CN").new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.add_init_script("localStorage.setItem('gah-lang', 'zh');")
        try:
            page.goto(base, wait_until="domcontentloaded")
            page.locator(".gah-chat-head .session-title").wait_for(state="attached", timeout=10000)
            box = page.locator("#input")
            default = box.get_attribute("placeholder")
            suggest()
            pw.expect(box).to_have_attribute("placeholder", f"{TEXT}  [Tab]")

            box.fill("自己写的")
            box.press("Tab")
            pw.expect(box).to_have_value("自己写的")

            box.fill("")
            box.press("Tab")
            pw.expect(box).to_have_value(TEXT)
            assert agent.calls == [], "Tab must not send"

            box.fill("")
            box.press("Escape")
            pw.expect(box).to_have_attribute("placeholder", default)
            page.wait_for_timeout(300)
            assert sid not in store.results
            assert errors == []
        finally:
            browser.close()


def test_loop_switch_goal_progress_stop_and_end_reason(queue_app, monkeypatch):
    fe, agent, base, qctx, _ = queue_app
    mod = load("web_suggest_browser_loop_main", HERE.parent / "ga_harness" / "plugins" / "web-suggest" / "main.py")
    stores, sent = [], []

    class Captured(mod.Suggestions):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            stores.append(self)

    monkeypatch.setattr(mod, "Suggestions", Captured)
    runs = qctx.extra["runs"]
    runs.register_rpc = lambda name, fn: (lambda: None)
    runs._seed_selection = lambda state: state
    runs.start = lambda text, *, session_id, source: sent.append((text, session_id, source))
    mod.serve(qctx, {"auto": False})  # Loop works with grey text off
    store, sid = stores[0], fe.snapshot()["session_id"]

    with pw.sync_playwright() as p:
        browser = _rq._launch_browser(p)
        page = browser.new_context(locale="zh-CN").new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.add_init_script("localStorage.setItem('gah-lang', 'zh');")
        try:
            page.goto(base, wait_until="domcontentloaded")
            page.locator(".gah-chat-head .session-title").wait_for(state="attached", timeout=10000)
            bar = page.locator(".gah-loop-bar")
            item = page.locator(".gah-plus-menu [role=menuitemcheckbox]", has_text="Loop")
            goal = bar.get_by_label("Loop 目标")

            def toggle():
                page.locator(".gah-plus > button").first.click()
                item.click()

            pw.expect(item).to_have_attribute("aria-checked", "false")
            pw.expect(bar).to_have_count(0)

            toggle()
            pw.expect(goal).to_be_visible()
            assert bar.evaluate("el => getComputedStyle(el).display") == "flex", "client.css is not loaded"
            goal.press("Escape")
            pw.expect(bar).to_have_count(0)

            toggle()
            goal.press("Enter")  # empty chat and no goal: refused, nothing sent
            pw.expect(page.get_by_text("请先填写 Loop 目标").first).to_be_visible()
            assert sent == [] and not store.loops

            goal.fill("修好测试")
            goal.press("Enter")
            pw.expect(bar).to_contain_text("Loop 1/10")
            pw.expect(bar).to_contain_text("修好测试")
            pw.expect(item).to_have_attribute("aria-checked", "true")
            assert sent == [("修好测试", sid, "loop")]

            store.loops[sid].text, store.loops[sid].until = TEXT, time.time() + 50
            store.publish(sid)
            pw.expect(bar).to_contain_text(f"后发送：{TEXT}")

            bar.get_by_role("button", name="停止 Loop").click()
            pw.expect(bar).to_have_count(0)
            pw.expect(item).to_have_attribute("aria-checked", "false")
            assert not store.loops

            toggle()
            goal.fill("再来一次")
            bar.get_by_role("button", name="开始").click()
            pw.expect(bar).to_contain_text("Loop 1/10")
            store.stop(sid, "limit")
            pw.expect(bar).to_contain_text("Loop 已结束（第 1 轮）：已到 10 轮上限")
            bar.get_by_role("button", name="知道了").click()
            pw.expect(bar).to_have_count(0)

            toggle()  # a later Loop that ends the same way must report it again
            goal.fill("第三次")
            bar.get_by_role("button", name="开始").click()
            pw.expect(bar).to_contain_text("Loop 1/10")
            store.stop(sid, "limit")
            pw.expect(bar).to_contain_text("Loop 已结束（第 1 轮）：已到 10 轮上限")
            bar.get_by_role("button", name="知道了").click()
            pw.expect(bar).to_have_count(0)
            assert len(sent) == 3 and agent.calls == []

            messages = [{"role": "user", "text": TEXT, "status": "done", "source": "loop"},
                        {"role": "assistant", "text": "好了", "status": "done"}]
            fe.sessions.save(messages)
            fe.messages = messages
            page.reload(wait_until="domcontentloaded")
            pw.expect(page.locator(".msg-source.loop")).to_have_text("来自 Loop")
            assert errors == []
        finally:
            browser.close()
