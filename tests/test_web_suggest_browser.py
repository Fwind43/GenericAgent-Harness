"""Real-browser check of web-suggest: grey text, Tab, Escape. No model is called."""
import importlib.util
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
        def __init__(self, *args):
            super().__init__(*args)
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
