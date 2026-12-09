"""Optional real-browser regression for issue #16: sent images preview inside the current window.

Run with: uv run --extra dev --with playwright pytest tests/test_ui_web_attachments_browser.py
"""
import struct
import zlib

import pytest

pw = pytest.importorskip("playwright.sync_api")

from tests.test_ui_web_output_browser import browser, output_app  # noqa: F401  (fixtures)


def png(width, height, rgb):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    row = b"\x00" + bytes(rgb) * width
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(row * height)) + chunk(b"IEND", b""))


IMAGES = {"/test-img/red.png": png(64, 48, (220, 40, 40)), "/test-img/blue.png": png(48, 64, (40, 40, 220))}


def attachment(name, url, image=True):
    return {"id": name, "name": name, "mime": "image/png" if image else "text/plain", "size": 1234, "image": image, "url": url}


def history(*attachments):
    return [
        {"role": "user", "status": "done", "text": "see pictures", "attachments": list(attachments)},
        {"role": "assistant", "status": "done", "text": "ok", "turns": [
            {"turn": 1, "summary": "ok", "status": "done", "reply": "REPLY-16", "tools": []}]},
    ]


def open_page(browser, base, viewport=(1280, 900)):
    context = browser.new_context(locale="zh-CN", viewport={"width": viewport[0], "height": viewport[1]})
    pages = []
    context.on("page", lambda new_page: pages.append(new_page))

    def serve(route):
        body = IMAGES.get("/" + route.request.url.split("/", 3)[3].split("?")[0])
        if body is None:
            route.fulfill(status=404, body="missing")
        else:
            route.fulfill(status=200, body=body, headers={"Content-Type": "image/png"})

    context.route("**/test-img/**", serve)
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda err: errors.append(str(err)))
    page.goto(base)
    page.wait_for_selector(".gah-msg-img img")
    return context, page, pages, errors


def test_sent_image_previews_in_window(output_app, browser):
    fe, _, base = output_app
    fe.messages = history(attachment("red.png", "/test-img/red.png"), attachment("notes.txt", "/test-img/notes.txt", image=False),
                          attachment("blue.png", "/test-img/blue.png"))
    context, page, pages, errors = open_page(browser, base)
    try:
        thumbs = page.locator(".gah-msg-img")
        pw.expect(thumbs).to_have_count(2)
        # The link still targets a new tab for middle/ctrl-click, but a plain click stays here.
        assert thumbs.first.get_attribute("target") == "_blank"
        thumbs.first.click()
        box = page.locator("dialog.gah-lightbox")
        pw.expect(box).to_be_visible()
        assert box.evaluate("d => d.open && d.matches(':modal')")
        assert len(pages) == 1, "a plain click must not open another window"
        img = box.locator(".gah-lightbox-img")
        pw.expect(img).to_have_attribute("src", "/test-img/red.png")
        page.wait_for_function("() => document.querySelector('.gah-lightbox-img')?.naturalWidth === 64")
        pw.expect(box.locator(".gah-lightbox-title")).to_have_text("red.png")
        pw.expect(box.locator(".gah-lightbox-count")).to_have_text("1 / 2")
        pw.expect(box.locator(".gah-lightbox-close")).to_be_focused()

        page.keyboard.press("ArrowRight")
        pw.expect(img).to_have_attribute("src", "/test-img/blue.png")
        pw.expect(box.locator(".gah-lightbox-count")).to_have_text("2 / 2")
        page.keyboard.press("ArrowRight")  # wraps around
        pw.expect(img).to_have_attribute("src", "/test-img/red.png")
        box.locator(".gah-lightbox-nav.prev").click()
        pw.expect(img).to_have_attribute("src", "/test-img/blue.png")
        assert box.locator(".gah-lightbox-download").get_attribute("download") == "blue.png"

        page.keyboard.press("Escape")
        pw.expect(box).to_have_count(0)
        pw.expect(page.locator(".msg.assistant").last).to_contain_text("REPLY-16")
        pw.expect(thumbs.first).to_be_focused()  # focus returns to the opener

        thumbs.nth(1).click()
        pw.expect(box).to_be_visible()
        pw.expect(img).to_have_attribute("src", "/test-img/blue.png")
        img.click()  # clicking the picture itself keeps the preview
        pw.expect(box).to_be_visible()
        vw, vh = page.viewport_size["width"], page.viewport_size["height"]
        page.mouse.click(vw - 20, vh - 20)  # dimmed area around the picture closes
        pw.expect(box).to_have_count(0)

        thumbs.first.click()
        box.locator(".gah-lightbox-close").click()
        pw.expect(box).to_have_count(0)
        assert len(pages) == 1
        assert errors == []
    finally:
        context.close()


def test_missing_image_shows_error_and_fits_mobile(output_app, browser):
    fe, _, base = output_app
    fe.messages = history(attachment("gone.png", "/test-img/gone.png"))
    context, page, pages, errors = open_page(browser, base, viewport=(390, 760))
    try:
        page.locator(".gah-msg-img").first.click()
        box = page.locator("dialog.gah-lightbox")
        pw.expect(box.locator(".gah-lightbox-error")).to_contain_text("gone.png")
        pw.expect(box.locator(".gah-lightbox-nav")).to_have_count(0)
        pw.expect(box.locator(".gah-lightbox-count")).to_have_count(0)
        rect = box.evaluate("d => { const r = d.getBoundingClientRect(); return [r.left, r.top, r.width, r.height]; }")
        assert rect == [0, 0, 390, 760], rect
        close = box.locator(".gah-lightbox-close").bounding_box()
        assert close and close["x"] + close["width"] <= 390 and close["y"] >= 0, close
        page.keyboard.press("Escape")
        pw.expect(box).to_have_count(0)
        assert len(pages) == 1 and errors == []
    finally:
        context.close()


def test_pending_image_previews_before_send(output_app, browser):
    fe, _, base = output_app
    fe.messages = history(attachment("red.png", "/test-img/red.png"))
    context, page, pages, errors = open_page(browser, base)
    try:
        page.locator('input[type="file"]').set_input_files(
            {"name": "draft.png", "mimeType": "image/png", "buffer": IMAGES["/test-img/red.png"]})
        open_btn = page.locator(".gah-attach-open")
        pw.expect(open_btn).to_have_count(1)
        open_btn.click()
        box = page.locator("dialog.gah-lightbox")
        pw.expect(box).to_be_visible()
        pw.expect(box.locator(".gah-lightbox-title")).to_have_text("draft.png")
        pw.expect(box.locator(".gah-lightbox-download")).to_have_count(0)
        page.keyboard.press("Escape")
        pw.expect(box).to_have_count(0)
        pw.expect(page.locator(".gah-attach")).to_have_count(1)  # Esc did not drop the draft
        assert len(pages) == 1 and errors == []
    finally:
        context.close()
