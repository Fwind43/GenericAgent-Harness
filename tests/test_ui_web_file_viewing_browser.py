"""Real-browser regression tests for file viewing & image right-click copy optimizations.

Run with: .venv/Scripts/python.exe -m pytest tests/test_ui_web_file_viewing_browser.py
"""
from pathlib import Path
import struct
import zlib

import pytest

pw = pytest.importorskip("playwright.sync_api")

from ga_harness.kernel.loader import discover
from ga_harness.workspaces import Workspaces
from tests.test_frontend import PLUGINS
from tests.test_ui_web_output_browser import browser, output_app  # noqa: F401  (fixtures)

BRIDGE_JS = Path(__file__).resolve().parents[1] / "desktop-tauri" / "src" / "bridge.js"

TAURI_STUB_JS = """
window.__tauriCalls = [];
window.__TAURI_INTERNALS__ = {
  invoke(cmd, args) {
    window.__tauriCalls.push({ cmd, args });
    return Promise.resolve(null);
  },
};
"""

# Captures navigator.clipboard.write / writeText calls without relying on OS clipboard permissions.
CLIPBOARD_STUB_JS = """
window.__copiedTexts = [];
window.__copiedImages = [];
if (typeof window.ClipboardItem !== 'function') {
  window.ClipboardItem = class ClipboardItem {
    constructor(items) { this._items = items; this.types = Object.keys(items); }
    async getType(type) { return await this._items[type]; }
  };
}
Object.defineProperty(navigator, 'clipboard', {
  configurable: true,
  value: {
    async writeText(text) { window.__copiedTexts.push(String(text)); },
    async write(items) {
      for (const item of items) {
        for (const type of item.types || []) {
          const blob = await item.getType(type);
          window.__copiedImages.push({ type, size: blob.size, blobType: blob.type });
        }
      }
    },
  },
});
"""


def png(width, height, rgb):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    row = b"\x00" + bytes(rgb) * width
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(row * height)) + chunk(b"IEND", b""))


def _file_menu_calls(page):
    calls = page.evaluate("() => window.__tauriCalls || []")
    return [c["args"]["payload"] for c in calls if c["cmd"] == "desktop_call" and c["args"]["action"] == "fileMenu"]


@pytest.mark.parametrize("legacy_shell", [False, True], ids=["current-bridge", "legacy-bridge"])
def test_tauri_bridge_allows_native_image_right_click_copy(output_app, browser, tmp_path, legacy_shell):
    fe, _, base = output_app
    pic = tmp_path / "shot.png"
    doc = tmp_path / "notes.txt"
    pic.write_bytes(png(64, 48, (220, 60, 60)))
    doc.write_text("hello", encoding="utf-8")
    fe.messages = [
        {"role": "user", "status": "done", "text": "show files"},
        {"role": "assistant", "status": "done", "text": "", "turns": [{
            "turn": 1, "summary": "ok", "status": "done", "tools": [],
            "reply": f"![shot]({pic.as_uri()})\n\n[notes]({doc.as_uri()})",
        }]},
    ]
    bridge = BRIDGE_JS.read_text(encoding="utf-8").replace("__GAH_PLATFORM__", "win32").replace("__GAH_MAIN__", "true")
    if legacy_shell:
        # Simulate pre-fix desktop-tauri shells whose bridge hijacked <img> in contextmenu.
        bridge = bridge.replace("if (target.closest('img')) return null;\n    const media = target.closest('video, audio');",
                                "const media = target.closest('video, audio, img');")
    context = browser.new_context(locale="zh-CN", viewport={"width": 1200, "height": 800})
    context.add_init_script(TAURI_STUB_JS + "\n" + bridge)
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda err: errors.append(str(err)))
    try:
        page.goto(base)
        img = page.locator(".body.md img").first
        pw.expect(img).to_have_js_property("naturalWidth", 64)

        # Right-clicking an inline /api/file image must NOT call preventDefault or open fileMenu.
        img_prevented = img.evaluate("""el => {
            const ev = new MouseEvent('contextmenu', { bubbles: true, cancelable: true, button: 2 });
            el.dispatchEvent(ev);
            return ev.defaultPrevented;
        }""")
        page.wait_for_timeout(150)
        assert img_prevented is False
        assert _file_menu_calls(page) == []

        # Right-clicking a non-image /api/file link still opens the native file menu.
        link = page.locator("a.md-file").first
        link_prevented = link.evaluate("""el => {
            const ev = new MouseEvent('contextmenu', { bubbles: true, cancelable: true, button: 2 });
            el.dispatchEvent(ev);
            return ev.defaultPrevented;
        }""")
        assert link_prevented is True
        page.wait_for_function("() => (window.__tauriCalls || []).some(c => c.args?.action === 'fileMenu')")
        assert _file_menu_calls(page) == [str(doc.resolve())]
        assert errors == []
    finally:
        context.close()


def test_md_lightbox_right_click_copy_gallery_and_controls(output_app, browser, tmp_path):
    fe, _, base = output_app
    a = tmp_path / "alpha.png"
    b = tmp_path / "beta.png"
    a.write_bytes(png(80, 60, (200, 40, 40)))
    b.write_bytes(png(40, 90, (40, 120, 220)))
    fe.messages = [
        {"role": "user", "status": "done", "text": "two pics"},
        {"role": "assistant", "status": "done", "text": "", "turns": [{
            "turn": 1, "summary": "ok", "status": "done", "tools": [],
            "reply": f"![alpha]({a.as_uri()})\n\n![beta]({b.as_uri()})",
        }]},
    ]
    context = browser.new_context(locale="zh-CN", viewport={"width": 1200, "height": 800})
    context.add_init_script(CLIPBOARD_STUB_JS)
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda err: errors.append(str(err)))
    try:
        page.goto(base)
        imgs = page.locator(".body.md img")
        pw.expect(imgs).to_have_count(2)
        pw.expect(imgs.first).to_have_js_property("naturalWidth", 80)

        imgs.first.click()
        lb = page.locator(".md-lightbox")
        pw.expect(lb).to_be_visible()
        pw.expect(lb.locator(".md-lightbox-dims")).to_have_text("80\u00d760")
        pw.expect(lb.locator(".md-lightbox-count")).to_have_text("1 / 2")

        # Right-clicking the image or backdrop must neither zoom nor close the lightbox.
        lb_img = lb.locator(".md-lightbox-stage img")
        lb_img.click(button="right")
        pw.expect(lb).to_be_visible()
        assert lb_img.evaluate("el => el.style.transform") == "translate(0px, 0px) scale(1)"
        lb.locator(".md-lightbox-stage").click(button="right", position={"x": 16, "y": 16})
        pw.expect(lb).to_be_visible()

        # Copy image button writes a valid PNG blob to the clipboard.
        lb.locator(".md-lightbox-copy").click()
        page.wait_for_function("() => window.__copiedImages.length === 1")
        copied = page.evaluate("() => window.__copiedImages[0]")
        assert copied["type"] == "image/png" and copied["size"] > 0

        # ArrowRight steps to the second image in the same message.
        page.keyboard.press("ArrowRight")
        pw.expect(lb.locator(".md-lightbox-count")).to_have_text("2 / 2")
        pw.expect(lb.locator(".md-lightbox-dims")).to_have_text("40\u00d790")

        # Ctrl+C copies the currently viewed image.
        page.keyboard.press("Control+c")
        page.wait_for_function("() => window.__copiedImages.length === 2")

        page.keyboard.press("Escape")
        pw.expect(lb).to_have_count(0)
        assert errors == []
    finally:
        context.close()


def test_attachment_lightbox_copy_and_zoom(output_app, browser):
    fe, _, base = output_app
    body = png(64, 48, (30, 160, 90))
    fe.messages = [
        {"role": "user", "status": "done", "text": "pic", "attachments": [
            {"id": "a1", "name": "green.png", "mime": "image/png", "size": len(body), "image": True, "url": "/test-img/green.png"},
        ]},
        {"role": "assistant", "status": "done", "text": "ok", "turns": [
            {"turn": 1, "summary": "ok", "status": "done", "reply": "done", "tools": []}]},
    ]
    context = browser.new_context(locale="zh-CN", viewport={"width": 1200, "height": 800})
    context.add_init_script(CLIPBOARD_STUB_JS)
    context.route("**/test-img/**", lambda r: r.fulfill(status=200, body=body, headers={"Content-Type": "image/png"}))
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda err: errors.append(str(err)))
    try:
        page.goto(base)
        page.locator(".gah-msg-img").first.click()
        box = page.locator("dialog.gah-lightbox")
        pw.expect(box).to_be_visible()
        pw.expect(box.locator(".gah-lightbox-dims")).to_have_text("64\u00d748")
        pw.expect(box.locator(".gah-lightbox-zoom")).to_have_text("100%")

        box.locator(".gah-lightbox-zoom-in").click()
        pw.expect(box.locator(".gah-lightbox-zoom")).to_have_text("125%")
        box.locator(".gah-lightbox-zoom").click()
        pw.expect(box.locator(".gah-lightbox-zoom")).to_have_text("100%")

        box.locator(".gah-lightbox-copy").click()
        page.wait_for_function("() => window.__copiedImages.length === 1")
        assert page.evaluate("() => window.__copiedImages[0].type") == "image/png"

        page.keyboard.press("Escape")
        pw.expect(box).to_have_count(0)
        assert errors == []
    finally:
        context.close()


def test_web_sidebar_file_viewer_optimizations(output_app, browser, tmp_path):
    fe, _, base = output_app
    ws_dir = tmp_path / "ws"
    ws_dir.mkdir()
    code_file = ws_dir / "hello.py"
    code_file.write_text("alpha = 1\nbeta = 2\nprint(alpha + beta)\n", encoding="utf-8")
    pic_file = ws_dir / "chart.png"
    pic_file.write_bytes(png(72, 54, (40, 90, 200)))

    workspaces = Workspaces(fe.sessions, str(ws_dir))
    fe.ctx.provide("workspaces", workspaces)
    fe.ctx.provide("sessions", fe.sessions)
    fe.ctx.on("web.snapshot", lambda data, nxt: nxt({**data, "scope": workspaces.context(data.get("session_id") or fe.sessions.current(light=True)["id"])}))
    discover([PLUGINS])["web-sidebar"].load_apply()(fe.ctx, {})

    bridge = BRIDGE_JS.read_text(encoding="utf-8").replace("__GAH_PLATFORM__", "win32").replace("__GAH_MAIN__", "true")
    context = browser.new_context(locale="zh-CN", viewport={"width": 1280, "height": 860})
    context.add_init_script(TAURI_STUB_JS + "\n" + CLIPBOARD_STUB_JS + "\n" + bridge)
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda err: errors.append(str(err)))
    try:
        page.goto(base)
        page.locator(".gah-sb-toggle").click()
        pw.expect(page.locator(".gah-sb")).to_be_visible()

        # Open text file -> line numbers, line count meta, copy content, copy path, expand viewer.
        page.locator(".gah-sb-row", has_text="hello.py").click()
        pw.expect(page.locator(".gah-sb-code-tbl tr")).to_have_count(3)
        pw.expect(page.locator(".gah-sb-code-tbl td.ln").first).to_have_attribute("data-n", "1")
        pw.expect(page.locator(".gah-sb-vhead .meta")).to_contain_text("3")

        page.locator('.gah-sb-vhead button[aria-label="复制内容"]').click()
        page.wait_for_function("() => window.__copiedTexts.length === 1")
        assert "print(alpha + beta)" in page.evaluate("() => window.__copiedTexts[0]")

        page.locator(".gah-sb-vname").click()
        page.wait_for_function("() => window.__copiedTexts.length === 2")
        assert page.evaluate("() => window.__copiedTexts[1]").endswith("hello.py")

        page.locator(".gah-sb-expand").click()
        pw.expect(page.locator(".gah-sb-body.full")).to_have_count(1)
        page.locator(".gah-sb-expand").click()
        pw.expect(page.locator(".gah-sb-body.full")).to_have_count(0)

        # Open image file -> dimensions, copy image button, right-click allows native copy, click opens lightbox.
        page.locator(".gah-sb-row", has_text="chart.png").click()
        sb_img = page.locator(".gah-sb-image img")
        pw.expect(sb_img).to_have_js_property("naturalWidth", 72)
        pw.expect(page.locator(".gah-sb-vhead .meta")).to_contain_text("72\u00d754")

        prevented = sb_img.evaluate("""el => {
            const ev = new MouseEvent('contextmenu', { bubbles: true, cancelable: true, button: 2 });
            el.dispatchEvent(ev);
            return ev.defaultPrevented;
        }""")
        page.wait_for_timeout(150)
        assert prevented is False
        assert _file_menu_calls(page) == []

        page.locator(".gah-sb-copy-img").click()
        page.wait_for_function("() => window.__copiedImages.length === 1")
        assert page.evaluate("() => window.__copiedImages[0].type") == "image/png"

        sb_img.click()
        pw.expect(page.locator(".md-lightbox")).to_be_visible()
        pw.expect(page.locator(".md-lightbox-dims")).to_have_text("72\u00d754")
        page.keyboard.press("Escape")
        pw.expect(page.locator(".md-lightbox")).to_have_count(0)
        assert errors == []
    finally:
        context.close()


def test_html_file_opens_in_modal_with_relative_assets_and_source_toggle(output_app, browser, tmp_path):
    fe, _, base = output_app
    report_dir = tmp_path / "report"
    report_dir.mkdir()
    (report_dir / "data.js").write_text("document.getElementById('out').textContent = 'LOADED-FROM-JS';", encoding="utf-8")
    html_file = report_dir / "index.html"
    html_file.write_text(
        '<!doctype html><html><body><h1 id="out">PENDING</h1><script src="./data.js"></script></body></html>',
        encoding="utf-8",
    )
    txt_file = report_dir / "plain.txt"
    txt_file.write_text("plain", encoding="utf-8")

    fe.messages = [
        {"role": "user", "status": "done", "text": "open html"},
        {"role": "assistant", "status": "done", "text": "", "turns": [{
            "turn": 1, "summary": "ok", "status": "done", "tools": [],
            "reply": f"查看报告：[index.html]({html_file.as_uri()})",
        }]},
    ]
    context = browser.new_context(locale="zh-CN", viewport={"width": 1280, "height": 860})
    context.add_init_script(CLIPBOARD_STUB_JS)
    pages = []
    context.on("page", lambda p: pages.append(p))
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda err: errors.append(str(err)))
    try:
        page.goto(base)
        # Backend rejects site=1 for non-HTML files with 415.
        non_html_status = page.evaluate(
            """async (p) => (await fetch('api/file?site=1&path=' + encodeURIComponent(p))).status""",
            str(txt_file),
        )
        assert non_html_status == 415

        page.locator("a.md-file", has_text="index.html").click()
        modal = page.locator(".md-docview")
        pw.expect(modal).to_be_visible()
        assert len(pages) == 1

        frame_el = modal.locator("iframe.md-docview-frame")
        pw.expect(frame_el).to_be_visible()
        src = frame_el.get_attribute("src") or ""
        assert "/api/site/" in src and src.endswith("/index.html")
        pw.expect(modal.frame_locator("iframe.md-docview-frame").locator("#out")).to_have_text("LOADED-FROM-JS")

        ext_href = modal.locator(".md-docview-external").get_attribute("href") or ""
        assert "/api/site/" in ext_href

        # Toggle Source view & copy raw HTML source.
        modal.locator(".md-docview-mode").click()
        pw.expect(modal.locator(".md-docview-code")).to_contain_text('<script src="./data.js"></script>')
        modal.locator(".md-docview-copy").click()
        page.wait_for_function("() => window.__copiedTexts.length === 1")
        assert "LOADED-FROM-JS" not in page.evaluate("() => window.__copiedTexts[0]")
        assert '<script src="./data.js"></script>' in page.evaluate("() => window.__copiedTexts[0]")

        # Fullscreen toggle and Esc close.
        modal.locator(".md-docview-full").click()
        pw.expect(page.locator(".md-docview.fullscreen")).to_have_count(1)
        page.keyboard.press("Escape")
        pw.expect(modal).to_have_count(0)
        assert errors == []
    finally:
        context.close()


def test_markdown_file_opens_in_modal_with_toc_anchors_relative_images_and_nav(output_app, browser, tmp_path):
    fe, _, base = output_app
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "fig.png").write_bytes(png(64, 48, (180, 90, 40)))
    part2 = docs / "part2.md"
    part2.write_text("# 第二章\n\n这是第二章正文。\n", encoding="utf-8")
    guide = docs / "guide.md"
    guide.write_text(
        "# 使用指南\n\n[跳到细节](#细节)\n\n## 概览\n\n![配图](./fig.png)\n\n[阅读第二章](./part2.md)\n\n## 细节\n\n详细说明。\n",
        encoding="utf-8",
    )
    fe.messages = [
        {"role": "user", "status": "done", "text": "open md"},
        {"role": "assistant", "status": "done", "text": "", "turns": [{
            "turn": 1, "summary": "ok", "status": "done", "tools": [],
            "reply": f"查看文档：[guide.md]({guide.as_uri()})",
        }]},
    ]
    context = browser.new_context(locale="zh-CN", viewport={"width": 1280, "height": 860})
    context.add_init_script(CLIPBOARD_STUB_JS)
    pages = []
    context.on("page", lambda p: pages.append(p))
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda err: errors.append(str(err)))
    try:
        page.goto(base)
        page.locator("a.md-file", has_text="guide.md").click()
        modal = page.locator(".md-docview")
        pw.expect(modal).to_be_visible()
        pw.expect(modal.locator(".md-docview-toc-item")).to_have_count(3)

        # Relative image inside docs/guide.md resolves against docs/ and loads.
        doc_img = modal.locator(".md-docview-md img").first
        pw.expect(doc_img).to_have_js_property("naturalWidth", 64)

        # Internal #anchor link stays in-page without opening a blank tab.
        anchor = modal.locator(".md-docview-md a.md-anchor", has_text="跳到细节")
        assert anchor.get_attribute("target") is None
        anchor.click()
        assert len(pages) == 1

        # Clicking an image inside the Markdown modal opens the image lightbox on top;
        # pressing Esc closes only the image lightbox first.
        doc_img.click()
        pw.expect(page.locator(".md-lightbox")).to_be_visible()
        page.keyboard.press("Escape")
        pw.expect(page.locator(".md-lightbox")).to_have_count(0)
        pw.expect(modal).to_be_visible()

        # Navigating to a relative sibling .md keeps history with Back button.
        modal.locator(".md-docview-md a.md-file", has_text="阅读第二章").click()
        pw.expect(modal.locator(".md-docview-md")).to_contain_text("这是第二章正文")
        pw.expect(modal.locator(".md-docview-back")).to_be_visible()
        modal.locator(".md-docview-back").click()
        pw.expect(modal.locator(".md-docview-md")).to_contain_text("详细说明")

        # Toggle Source view & copy Markdown.
        modal.locator(".md-docview-mode").click()
        pw.expect(modal.locator(".md-docview-code")).to_contain_text("# 使用指南")
        modal.locator(".md-docview-copy").click()
        page.wait_for_function("() => window.__copiedTexts.length === 1")
        assert "# 使用指南" in page.evaluate("() => window.__copiedTexts[0]")

        page.keyboard.press("Escape")
        pw.expect(modal).to_have_count(0)
        assert len(pages) == 1 and errors == []
    finally:
        context.close()


def test_web_sidebar_html_and_md_popout_and_relative_images(output_app, browser, tmp_path):
    fe, _, base = output_app
    ws_dir = tmp_path / "ws"
    docs = ws_dir / "docs"
    docs.mkdir(parents=True)
    (docs / "fig.png").write_bytes(png(56, 42, (60, 140, 200)))
    (docs / "readme.md").write_text("# 文档\n\n![图](./fig.png)\n", encoding="utf-8")
    (docs / "demo.html").write_text("<!doctype html><html><body><b>HTML-OK</b></body></html>", encoding="utf-8")

    workspaces = Workspaces(fe.sessions, str(ws_dir))
    fe.ctx.provide("workspaces", workspaces)
    fe.ctx.provide("sessions", fe.sessions)
    fe.ctx.on("web.snapshot", lambda data, nxt: nxt({**data, "scope": workspaces.context(data.get("session_id") or fe.sessions.current(light=True)["id"])}))
    discover([PLUGINS])["web-sidebar"].load_apply()(fe.ctx, {})

    context = browser.new_context(locale="zh-CN", viewport={"width": 1280, "height": 860})
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda err: errors.append(str(err)))
    try:
        page.goto(base)
        page.locator(".gah-sb-toggle").click()
        page.locator(".gah-sb-row", has_text="docs").click()

        # Markdown in workbench resolves relative ./fig.png and pops out to modal viewer.
        page.locator(".gah-sb-row", has_text="readme.md").click()
        pw.expect(page.locator(".gah-sb-md img").first).to_have_js_property("naturalWidth", 56)
        page.locator(".gah-sb-popout").click()
        modal = page.locator(".md-docview")
        pw.expect(modal).to_be_visible()
        pw.expect(modal.locator(".md-docview-md img").first).to_have_js_property("naturalWidth", 56)
        # Jumping back to workbench closes modal and keeps readme.md open in sidebar.
        modal.locator(".md-docview-workbench").click()
        pw.expect(modal).to_have_count(0)
        pw.expect(page.locator(".gah-sb-vname")).to_have_text("readme.md")

        # HTML in workbench exposes rendered new-window link (/api/site/...) and reload button.
        page.locator(".gah-sb-row", has_text="demo.html").click()
        pw.expect(page.locator(".gah-sb-html-reload")).to_be_visible()
        open_link = page.locator(".gah-sb-html-open")
        pw.expect(open_link).to_be_visible()
        assert "/api/site/" in (open_link.get_attribute("href") or "")
        assert errors == []
    finally:
        context.close()


def test_web_sidebar_backend_file_management_and_fencing(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / ".git").mkdir()
    (ws / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")

    mod_apply = discover([PLUGINS])["web-sidebar"].load_apply()
    mod = __import__(mod_apply.__module__, fromlist=["*"])

    # Create dir & file
    d = mod.create_entry(ws, "docs", "dir")
    assert d["path"] == "docs" and d["type"] == "dir"
    f = mod.create_entry(ws, "docs/note.md", "file", "# hi\n")
    assert f["path"] == "docs/note.md" and (ws / "docs" / "note.md").read_text(encoding="utf-8") == "# hi\n"

    # Duplicate rejected with 409; .git & traversal rejected with 403/400
    with pytest.raises(mod.Fence) as dup:
        mod.create_entry(ws, "docs/note.md", "file")
    assert dup.value.code == 409
    with pytest.raises(mod.Fence) as git_err:
        mod.create_entry(ws, ".git/evil", "file")
    assert git_err.value.code == 403
    with pytest.raises(mod.Fence) as trav_err:
        mod.create_entry(ws, "../escape.txt", "file")
    assert trav_err.value.code == 400

    # Rename file & refuse moving folder into itself
    r = mod.rename_entry(ws, "docs/note.md", "docs/guide.md")
    assert r == {"from": "docs/note.md", "to": "docs/guide.md"}
    assert (ws / "docs" / "guide.md").is_file() and not (ws / "docs" / "note.md").exists()
    with pytest.raises(mod.Fence) as self_err:
        mod.rename_entry(ws, "docs", "docs/sub")
    assert self_err.value.code == 400

    # list_dir includes mtime; BFS search returns both dirs and files
    entries, _ = mod.list_dir(ws, ws, None)
    assert any(e["name"] == "docs" and e["mtime"] > 0 for e in entries)
    hits, _ = mod.search(ws, "docs")
    assert {"path": "docs", "type": "dir"} in hits
    assert {"path": "docs/guide.md", "type": "file"} in hits

    # Delete file and folder; refuse deleting root or .git
    assert mod.delete_entry(ws, "docs/guide.md") == {"deleted": "docs/guide.md"}
    assert not (ws / "docs" / "guide.md").exists()
    assert mod.delete_entry(ws, "docs") == {"deleted": "docs"}
    assert not (ws / "docs").exists()
    with pytest.raises(mod.Fence) as del_git:
        mod.delete_entry(ws, ".git/HEAD")
    assert del_git.value.code == 403


def test_web_sidebar_file_management_crud_sort_and_search(output_app, browser, tmp_path):
    fe, _, base = output_app
    ws_dir = tmp_path / "ws"
    ws_dir.mkdir()
    (ws_dir / ".env").write_text("SECRET=1\n", encoding="utf-8")
    (ws_dir / "alpha.py").write_text("x = 1\n", encoding="utf-8")
    (ws_dir / "big.txt").write_text("x" * 2048, encoding="utf-8")

    workspaces = Workspaces(fe.sessions, str(ws_dir))
    fe.ctx.provide("workspaces", workspaces)
    fe.ctx.provide("sessions", fe.sessions)
    fe.ctx.on("web.snapshot", lambda data, nxt: nxt({**data, "scope": workspaces.context(data.get("session_id") or fe.sessions.current(light=True)["id"])}))
    discover([PLUGINS])["web-sidebar"].load_apply()(fe.ctx, {})

    context = browser.new_context(locale="zh-CN", viewport={"width": 1280, "height": 860})
    context.add_init_script(CLIPBOARD_STUB_JS)
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda err: errors.append(str(err)))
    page.on("dialog", lambda d: d.accept())
    try:
        page.goto(base)
        page.locator(".gah-sb-toggle").click()
        pw.expect(page.locator(".gah-sb-ficon.k-code")).to_have_count(2)

        # Dotfiles toggle hides & shows .env
        pw.expect(page.locator(".gah-sb-row", has_text=".env")).to_have_count(1)
        page.locator(".gah-sb-hidden").click()
        pw.expect(page.locator(".gah-sb-row", has_text=".env")).to_have_count(0)
        page.locator(".gah-sb-hidden").click()
        pw.expect(page.locator(".gah-sb-row", has_text=".env")).to_have_count(1)

        # Sort cycles Name -> Time -> Size (big.txt appears before alpha.py when sorted by size)
        page.locator(".gah-sb-sort").click()
        page.locator(".gah-sb-sort").click()
        pw.expect(page.locator(".gah-sb-sort")).to_have_text("大小")
        names = page.locator(".gah-sb-row .name").all_inner_texts()
        assert names.index("big.txt") < names.index("alpha.py")

        # Create folder "notes" inline
        page.locator(".gah-sb-new-dir").click()
        inp = page.locator(".gah-sb-input")
        inp.fill("notes")
        inp.press("Enter")
        pw.expect(page.locator(".gah-sb-row", has_text="notes")).to_be_visible()
        assert (ws_dir / "notes").is_dir()

        # Create file "todo.md" inside "notes" via row hover action
        notes_item = page.locator(".gah-sb-item", has=page.locator(".gah-sb-row", has_text="notes"))
        notes_item.hover()
        notes_item.locator('button[aria-label="新建文件"]').click()
        inp = page.locator(".gah-sb-input")
        inp.fill("todo.md")
        inp.press("Enter")
        pw.expect(page.locator(".gah-sb-vname")).to_have_text("todo.md")
        assert (ws_dir / "notes" / "todo.md").is_file()

        # Rename "todo.md" -> "plan.md" inline; active viewer follows the rename
        todo_item = page.locator(".gah-sb-item", has=page.locator(".gah-sb-row", has_text="todo.md"))
        todo_item.hover()
        todo_item.locator('button[aria-label="重命名"]').click()
        inp = page.locator(".gah-sb-input")
        inp.fill("plan.md")
        inp.press("Enter")
        pw.expect(page.locator(".gah-sb-vname")).to_have_text("plan.md")
        assert (ws_dir / "notes" / "plan.md").is_file() and not (ws_dir / "notes" / "todo.md").exists()

        # Search matches both folder "notes" and file "notes/plan.md"; clear button resets search
        search_box = page.locator(".gah-sb-search input")
        search_box.fill("notes")
        pw.expect(page.locator(".gah-sb-hits")).to_have_text("2")
        pw.expect(page.locator(".gah-sb-row.hit", has_text="notes")).to_have_count(2)
        page.locator(".gah-sb-clear").click()
        pw.expect(search_box).to_have_value("")

        # Collapse all folds "notes"
        page.locator(".gah-sb-collapse").click()
        pw.expect(page.locator(".gah-sb-row", has_text="plan.md")).to_have_count(0)
        # Re-expand "notes" and delete "plan.md" -> closes viewer and removes from disk
        page.locator(".gah-sb-row", has_text="notes").click()
        plan_item = page.locator(".gah-sb-item", has=page.locator(".gah-sb-row", has_text="plan.md"))
        pw.expect(plan_item).to_be_visible()
        plan_item.hover()
        plan_item.locator('button[aria-label="删除"]').click()
        pw.expect(page.locator(".gah-sb-vname")).to_have_count(0)
        assert not (ws_dir / "notes" / "plan.md").exists()
        assert errors == []
    finally:
        context.close()


