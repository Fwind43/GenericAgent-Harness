"""GA Live source selection in an isolated host. No capture worker or model."""
from tests.test_ga_live_plugin import Ctx, Runs, load
from tests.test_ui_web_output_browser import browser, output_app, pw, shot


def test_live_source_picker(output_app, browser, monkeypatch):
    fe, _, base = output_app
    mod, runs = load(), Runs()
    devices = {"audio": ["Mic A", "USB Mic B"], "video": ["Camera A", "USB Camera B"]}
    monkeypatch.setattr(mod.capture, "available_inputs", lambda: devices)
    mod.mount_web(Ctx(**{"web.host": fe.web, "runs": runs}), {})
    sid = fe.sessions.current(light=True)["id"]

    def config():
        return runs.rpc["ga-live"]({"op": "config", "session_id": sid})

    page = browser.new_page(viewport={"width": 1080, "height": 720})
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.set_default_timeout(5000)
    try:
        page.goto(base)
        item = page.get_by_role("menuitemcheckbox").filter(has_text="GA Live")
        dialog = page.locator(".ga-live-picker")
        audio = dialog.locator('select[name="audio"]')
        video = dialog.locator('select[name="video"]')
        submit = dialog.locator('button[type="submit"]')

        def toggle(checked):
            page.locator(".gah-attach-btn").click()
            pw.expect(item).to_have_attribute("aria-checked", str(checked).lower())
            item.click()

        toggle(False)
        pw.expect(audio).to_be_enabled()
        pw.expect(audio).to_have_value("default")
        pw.expect(video).to_have_value("screen")
        audio.select_option("USB Mic B")
        video.select_option("USB Camera B")
        assert not config()["enabled"]
        shot(page, "ga-live-sources")
        submit.click()
        pw.expect(dialog).not_to_be_visible()
        assert config() == {"enabled": True, "audio": "USB Mic B", "video": "USB Camera B", "demo": False}

        toggle(True)
        toggle(False)
        pw.expect(audio).to_be_enabled()
        pw.expect(audio).to_have_value("USB Mic B")
        pw.expect(video).to_have_value("USB Camera B")
        devices["audio"].pop()
        dialog.locator(".dialog-head button").click()
        pw.expect(dialog.locator('[role="status"]')).to_be_visible()
        pw.expect(submit).to_be_disabled()
        pw.expect(audio).to_have_value("USB Mic B")
        audio.select_option("none")
        video.select_option("screen")
        pw.expect(submit).to_be_enabled()
        dialog.locator(".model-actions .secondary").click()
        pw.expect(dialog).not_to_be_visible()
        assert not config()["enabled"] and config()["audio"] == "USB Mic B"
        assert not errors
    finally:
        page.close()
