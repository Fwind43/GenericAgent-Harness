"""GA Live source selection in an isolated host. No capture worker or model."""
from tests.test_ga_live_plugin import Ctx, ControlRuns, load
from tests.test_ui_web_output_browser import browser, output_app, pw, shot


def test_live_source_picker(output_app, browser, monkeypatch):
    fe, _, base = output_app
    mod, runs = load(), ControlRuns()
    devices = {"audio": ["Mic A", "USB Mic B"], "video": ["Camera A", "USB Camera B"]}
    monkeypatch.setattr(mod.capture, "available_inputs", lambda: devices)
    models = [("claude_vision", "Vision"), ("oai_audio", "Audio")]
    monkeypatch.setattr(mod, "_model_choices", lambda: models)
    runs.ctx = Ctx(**{"web.host": fe.web, "runs": runs})
    mod.mount_web(runs.ctx, {})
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
        vision = dialog.locator('select[name="vision_model"]')
        speech = dialog.locator('select[name="speech_model"]')
        submit = dialog.locator('button[type="submit"]')

        def toggle(checked):
            page.locator(".gah-attach-btn").click()
            pw.expect(item).to_have_attribute("aria-checked", str(checked).lower())
            item.click()

        toggle(False)
        pw.expect(audio).to_be_enabled()
        pw.expect(audio).to_have_value("default")
        pw.expect(video).to_have_value("screen")
        pw.expect(vision).to_have_value("")
        pw.expect(speech).to_have_value("")
        continuous = dialog.locator('input[name="continuous"]')
        pw.expect(continuous).not_to_be_checked()
        pw.expect(speech).not_to_be_visible()
        submit.click()
        pw.expect(dialog).not_to_be_visible()
        assert config() == {"enabled": True, "audio": "default", "video": "screen", "demo": False}
        toggle(True)
        toggle(False)
        continuous.check()
        pw.expect(submit).to_be_enabled()
        vision.select_option("claude_vision")
        submit.click()
        pw.expect(dialog).not_to_be_visible()
        assert config() == {"enabled": True, "audio": "default", "video": "screen", "demo": False,
                            "vision_model": "claude_vision", "continuous": True}
        toggle(True)
        toggle(False)
        audio.select_option("USB Mic B")
        video.select_option("USB Camera B")
        pw.expect(vision).to_have_value("")
        continuous.check()
        vision.select_option("claude_vision")
        dialog.locator("details summary").click()
        pw.expect(speech.locator('option[value="claude_vision"]')).to_have_count(0)
        speech.select_option("oai_audio")
        assert not config()["enabled"]
        shot(page, "ga-live-sources")
        submit.click()
        pw.expect(dialog).not_to_be_visible()
        assert config() == {"enabled": True, "audio": "USB Mic B", "video": "USB Camera B", "demo": False,
                            "vision_model": "claude_vision", "speech_model": "oai_audio", "continuous": True}

        toggle(True)
        toggle(False)
        pw.expect(continuous).not_to_be_checked()
        pw.expect(audio).to_be_enabled()
        pw.expect(audio).to_have_value("USB Mic B")
        pw.expect(video).to_have_value("USB Camera B")
        pw.expect(vision).to_have_value("")
        pw.expect(speech).to_have_value("")
        dialog.locator("details summary").click()
        speech.select_option("oai_audio")
        models.pop()
        devices["audio"].pop()
        dialog.locator(".dialog-head button").click()
        pw.expect(dialog.locator('[role="status"]')).to_be_visible()
        pw.expect(submit).to_be_disabled()
        pw.expect(audio).to_have_value("USB Mic B")
        pw.expect(dialog.locator('[role="alert"]')).to_be_visible()
        audio.select_option("none")
        pw.expect(speech).to_have_count(0)
        video.select_option("screen")
        pw.expect(submit).to_be_enabled()
        dialog.locator(".model-actions .secondary").click()
        pw.expect(dialog).not_to_be_visible()
        assert not config()["enabled"] and config()["audio"] == "USB Mic B"
        assert config()["speech_model"] == "oai_audio"
        toggle(False)
        audio.select_option("none")
        vision.select_option("")
        submit.click()
        pw.expect(dialog).not_to_be_visible()
        assert config() == {"enabled": True, "audio": "none", "video": "USB Camera B", "demo": False}
        assert not runs.starts
        toggle(True)
        toggle(False)
        mode = dialog.locator('select[name="mode"]')
        pw.expect(mode).to_have_value('guide')
        mode.select_option('control')
        video.select_option('screen')
        pw.expect(submit).to_be_enabled()
        shot(page, 'ga-live-control')
        assert not runs.starts
        submit.click()
        pw.expect(dialog).not_to_be_visible()
        assert runs.starts == [(mod.CONTROL_TASK, sid, 'ga-live')]
        assert runs.ctx.get('ga-live.mode').enabled(sid)
        with page.expect_response(lambda r: r.url.endswith('/toggle') and r.request.method == 'POST'):
            toggle(True)
        assert runs.cancelled == ['control-1']
        assert not runs.ctx.get('ga-live.mode').enabled(sid)
        assert not errors
    finally:
        page.close()
