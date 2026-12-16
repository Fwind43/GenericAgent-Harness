"""Optional real-browser regression for issues #16 and #26: sent images preview inside the current window.

Run with: uv run --extra dev --with playwright pytest tests/test_ui_web_attachments_browser.py
"""
from pathlib import Path
import struct
import zlib

import pytest

pw = pytest.importorskip("playwright.sync_api")

from tests.test_ui_web_output_browser import browser, output_app  # noqa: F401  (fixtures)

BRIDGE_JS = Path(__file__).resolve().parents[1] / "desktop-tauri" / "src" / "bridge.js"

# Captures window.__TAURI_INTERNALS__.invoke calls the same way Tauri's WebView does.
TAURI_STUB_JS = """
window.__tauriCalls = [];
window.__TAURI_INTERNALS__ = {
  invoke(cmd, args) {
    window.__tauriCalls.push({ cmd, args });
    return Promise.resolve(null);
  },
};
"""

# Exact click interceptor shipped in Tauri desktop shell 0.1.5 (capture phase on document).
LEGACY_CAPTURE_BRIDGE_JS = """
(() => {
  const invoke = window.__TAURI_INTERNALS__?.invoke;
  if (!invoke) return;
  const send = (action, payload) => { invoke('desktop_call', { action, payload }); };
  document.addEventListener('click', e => {
    if (e.defaultPrevented || e.button !== 0) return;
    const a = e.target instanceof Element ? e.target.closest('a[href]') : null;
    if (!a || (a.target || '').toLowerCase() !== '_blank') return;
    let url;
    try { url = new URL(a.href, location.href); } catch { return; }
    if (!['http:', 'https:', 'mailto:'].includes(url.protocol)) return;
    e.preventDefault();
    send(url.origin === location.origin ? 'openWindow' : 'openExternal', url.href);
  }, true);
})();
"""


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


def open_page(browser, base, viewport=(1280, 900), init_script=None):
    context = browser.new_context(locale="zh-CN", viewport={"width": viewport[0], "height": viewport[1]})
    if init_script:
        context.add_init_script(init_script)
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


@pytest.mark.parametrize("attachments", [False, True], ids=["inline", "attachments"])
def test_long_gallery_loads_near_viewport(output_app, browser, attachments):
    fe, _, base = output_app
    if attachments:
        fe.messages = []
        for start in range(0, 60, 10):
            fe.messages.extend(history(*(attachment(f"{i}.png", f"/test-img/{i}.png")
                                         for i in range(start, start + 10))))
    else:
        fe.messages = history()
        fe.messages[-1]["turns"][-1]["reply"] = "\n\n".join(
            f"![pic {i}]({base.rstrip('/')}/test-img/{i}.png)" for i in range(60)
        )
    page = browser.new_page(viewport={"width": 390 if attachments else 1200, "height": 780})
    requested = set()
    body = png(480, 320, (25, 139, 124))

    def serve(route):
        requested.add(route.request.url.rsplit("/", 1)[-1])
        route.fulfill(status=200, content_type="image/png", body=body)

    try:
        page.route("**/test-img/**", serve)
        page.goto(base)
        images = page.locator(".gah-msg-img img" if attachments else ".body.md img")
        pw.expect(images).to_have_count(60)
        pw.expect(images.last).to_have_attribute("loading", "lazy")
        pw.expect(images.last).to_have_attribute("decoding", "async")
        # Wait for the real aspect ratio, not just the placeholder in the viewport.
        height = round(220 * 320 / 480) if attachments else 320
        pw.expect(images.last).to_have_js_property("height", height)
        pw.expect(images.last).to_be_in_viewport()
        page.wait_for_function("""() => {
            const s = document.getElementById('scroll');
            return s.scrollHeight - s.scrollTop - s.clientHeight < 2;
        }""")
        assert "59.png" in requested and "0.png" not in requested
        images.first.evaluate("el => el.scrollIntoView({block: 'center'})")
        pw.expect(images.first).to_have_js_property("height", height)
        pw.expect(images.first).to_be_in_viewport()
        assert "0.png" in requested
    finally:
        page.close()


def test_sent_image_previews_in_window(output_app, browser):
    fe, _, base = output_app
    fe.messages = history(attachment("red.png", "/test-img/red.png"), attachment("notes.txt", "/test-img/notes.txt", image=False),
                          attachment("blue.png", "/test-img/blue.png"))
    context, page, pages, errors = open_page(browser, base)
    try:
        thumbs = page.locator(".gah-msg-img")
        pw.expect(thumbs).to_have_count(2)
        # Keep href for middle/ctrl-click & context menu, but omit target="_blank" (#26).
        assert thumbs.first.get_attribute("href") == "/test-img/red.png"
        assert thumbs.first.get_attribute("target") is None
        pw.expect(thumbs.first.locator("img")).to_have_attribute("loading", "lazy")
        pw.expect(thumbs.first.locator("img")).to_have_attribute("decoding", "async")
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
        ext = box.locator(".gah-lightbox-external")
        assert ext.get_attribute("href") == "/test-img/blue.png"
        assert ext.get_attribute("target") == "_blank"
        assert ext.get_attribute("rel") == "noreferrer"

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


def _nav_calls(page):
    calls = page.evaluate("() => window.__tauriCalls")
    return [
        (entry["args"]["action"], entry["args"]["payload"])
        for entry in calls
        if entry["cmd"] == "desktop_call" and entry["args"]["action"] in ("openWindow", "openExternal")
    ]


def test_tauri_legacy_capture_bridge_does_not_open_extra_window(output_app, browser):
    """Frontend fix alone must work with legacy shell 0.1.5's capture-phase bridge (#26)."""
    fe, _, base = output_app
    fe.messages = history(attachment("red.png", "/test-img/red.png"))
    context, page, pages, errors = open_page(browser, base, init_script=TAURI_STUB_JS + LEGACY_CAPTURE_BRIDGE_JS)
    try:
        thumb = page.locator(".gah-msg-img").first
        assert thumb.get_attribute("href") == "/test-img/red.png"
        assert thumb.get_attribute("target") is None

        thumb.click()
        box = page.locator("dialog.gah-lightbox")
        pw.expect(box).to_be_visible()
        assert _nav_calls(page) == [], "plain click on sent image must not trigger openWindow/openExternal"
        assert len(pages) == 1

        box.locator(".gah-lightbox-external").click()
        assert _nav_calls(page) == [("openWindow", f"{base.rstrip('/')}/test-img/red.png")]
        assert len(pages) == 1 and errors == []
    finally:
        context.close()


def test_tauri_bridge_respects_prevent_default_and_routes_target_blank(output_app, browser):
    """Current desktop-tauri/src/bridge.js runs after page handlers so preventDefault() wins (#26)."""
    fe, _, base = output_app
    fe.messages = history(attachment("red.png", "/test-img/red.png"), attachment("blue.png", "/test-img/blue.png"))
    bridge_script = BRIDGE_JS.read_text(encoding="utf-8").replace("__GAH_PLATFORM__", "win32")
    context, page, pages, errors = open_page(browser, base, init_script=TAURI_STUB_JS + "\n" + bridge_script)
    try:
        assert page.evaluate("() => window.gahDesktop?.version") == 1

        page.locator(".gah-msg-img").first.click()
        box = page.locator("dialog.gah-lightbox")
        pw.expect(box).to_be_visible()
        assert _nav_calls(page) == []

        box.locator(".gah-lightbox-external").click()
        assert _nav_calls(page) == [("openWindow", f"{base.rstrip('/')}/test-img/red.png")]

        page.keyboard.press("Escape")
        pw.expect(box).to_have_count(0)

        # Mount test links to verify preventDefault() suppression (element & document bubble)
        # alongside normal same-origin openWindow and cross-origin openExternal routing.
        page.evaluate("""() => {
          const wrap = document.createElement('div');
          wrap.id = 'bridge-test-links';
          wrap.style.cssText = 'position:fixed;top:0;left:0;z-index:99999;background:#fff;padding:8px';
          const mk = (id, href, text) => {
            const a = document.createElement('a');
            a.id = id; a.href = href; a.target = '_blank'; a.textContent = text;
            a.style.marginRight = '8px';
            wrap.append(a);
            return a;
          };
          const preventedEl = mk('t-prevent-el', '/test-img/blue.png', 'prevent-el');
          preventedEl.addEventListener('click', e => e.preventDefault());
          mk('t-prevent-doc', '/test-img/blue.png', 'prevent-doc');
          document.addEventListener('click', e => {
            if (e.target instanceof Element && e.target.closest('#t-prevent-doc')) e.preventDefault();
          });
          mk('t-same', '/test-img/blue.png', 'same');
          mk('t-ext', 'https://example.com/docs', 'ext');
          document.body.append(wrap);
          window.__tauriCalls = [];
        }""")

        page.locator("#t-prevent-el").click()
        page.locator("#t-prevent-doc").click()
        assert _nav_calls(page) == [], "preventDefault() on _blank link must suppress Tauri routing"

        page.locator("#t-same").click()
        page.locator("#t-ext").click()
        assert _nav_calls(page) == [
            ("openWindow", f"{base.rstrip('/')}/test-img/blue.png"),
            ("openExternal", "https://example.com/docs"),
        ]
        assert len(pages) == 1 and errors == []
    finally:
        context.close()


def test_local_image_revalidates_with_304_and_refreshes_on_overwrite(output_app, browser, tmp_path):
    import os

    fe, _, base = output_app
    pic = tmp_path / "cached.png"
    pic.write_bytes(png(64, 48, (220, 40, 40)))
    fe.messages = history()
    fe.messages[-1]["turns"][-1]["reply"] = f"![pic]({pic.as_uri()})"

    context = browser.new_context(locale="zh-CN", viewport={"width": 1200, "height": 800})
    page = context.new_page()
    responses = []
    page.on("response", lambda r: responses.append((r.status, r.headers.get("etag"), r.request.all_headers().get("if-none-match")))
            if "/api/file?" in r.url else None)
    try:
        # First load fetches 200 with ETag.
        page.goto(base)
        img = page.locator(".body.md img").first
        pw.expect(img).to_have_js_property("naturalWidth", 64)
        assert len(responses) == 1
        first_etag = responses[0][1]
        assert responses[0][0] == 200 and first_etag

        # Reload sends If-None-Match and reuses cache via 304.
        responses.clear()
        page.reload()
        pw.expect(img).to_have_js_property("naturalWidth", 64)
        assert len(responses) == 1
        assert responses[0][0] == 304 and responses[0][1] == first_etag and responses[0][2] == first_etag

        # Overwrite on disk -> reload receives 200 with new image dimensions.
        pic.write_bytes(png(96, 48, (40, 40, 220)))
        st = pic.stat()
        os.utime(pic, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
        responses.clear()
        page.reload()
        pw.expect(img).to_have_js_property("naturalWidth", 96)
        assert len(responses) == 1
        assert responses[0][0] == 200 and responses[0][1] != first_etag and responses[0][2] == first_etag
    finally:
        context.close()
