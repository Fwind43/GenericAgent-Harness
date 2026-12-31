"""Optional real-browser regression: uv run --extra dev --with playwright pytest tests/test_ui_web_output_browser.py.

Install Chromium once with `uv run --with playwright playwright install chromium`.
Set GAH_OUTPUT_ARTIFACTS to retain page screenshots outside the repository.
No live model, user configuration or fixed server port is used.
"""
import os
from pathlib import Path
import threading
import time

import pytest

pw = pytest.importorskip("playwright.sync_api")

from ga_harness.sessions import Sessions
from tests.test_frontend import PLUGINS, _mount_with


CODE = 'print("<safe> & readable")\n'
BODY = (
    "## \u5b8c\u6210\u9a8c\u8bc1\n\n"
    "\u6b63\u6587\u652f\u6301 **\u52a0\u7c97**\u3001*\u659c\u4f53* \u548c `inline code`\u3002\n\n"
    "> \u4fdd\u6301\u6e05\u6670\u7684\u4fe1\u606f\u5c42\u7ea7\uff0c\u6267\u884c\u8fc7\u7a0b\u6309\u9700\u5c55\u5f00\u3002\n\n"
    "- [x] \u5b89\u5168\u6e32\u67d3\n- [ ] \u771f\u673a\u9a8c\u6536\n\n"
    "| \u9879\u76ee | \u72b6\u6001 | \u8bf4\u660e |\n| --- | --- | --- |\n"
    "| Markdown | OK | " + "long-value-" * 24 + " |\n\n"
    "```python\n" + CODE + "```\n\n"
    "[safe](https://example.test/docs) [bad](javascript:alert%281%29)\n\n"
    '<img src=x onerror="window.__outputXSS=1"><script>window.__outputXSS=1</script>\n\n'
    "![blocked](data:image/svg+xml;base64,PHN2Zz4=)\n\n"
    "\u5b8c\u6210\u3002"
)
PREFIX = "## Streaming\n\n**partial** reply"


class OutputAgent:
    def __init__(self, ctx):
        self.ctx = ctx
        self.history = []
        self.next_turn = threading.Event()
        self.finish = threading.Event()

    def run(self, task, timeout=None):
        e = self.ctx.emit
        e("turn.start", {"turn": 1})
        e("assistant.text", {"turn": 1, "summary": "\u68c0\u67e5\u8f93\u51fa", "reply": "**Inspect** local output."})
        e("tool.call", {"turn": 1, "id": "1.0", "name": "code_run", "args": {"script": CODE}})
        if not self.next_turn.wait(20):
            raise RuntimeError("browser did not release tool")
        e("tool.result", {"turn": 1, "id": "1.0", "name": "code_run", "ok": True,
                          "data": {"stdout": "<safe> & readable"}, "seconds": 0.25})
        e("turn.end", {"turn": 1})
        e("turn.start", {"turn": 2})
        e("assistant.text", {"turn": 2, "summary": "", "reply": PREFIX})
        if not self.finish.wait(20):
            raise RuntimeError("browser did not release final reply")
        e("assistant.text", {"turn": 2, "summary": "", "reply": BODY})
        e("usage.total", {"calls": 2, "input": 1234, "cache_read": 1000, "cache_write": 0, "output": 234})
        return BODY

    def abort(self):
        self.next_turn.set()
        self.finish.set()


@pytest.fixture
def output_app(tmp_path):
    rt = _mount_with(tmp_path, OutputAgent, "ui-web",
                     {"port": 0, "open_browser": False, "log": lambda *args: None})
    fe = rt.ctx.get("frontend")
    sessions = Sessions(rt.ctx.get("agent"), tmp_path / "sessions.db")
    fe.sessions = sessions
    session_ui = PLUGINS / "web-sessions"
    fe.web.register("web-sessions", script=session_ui / "client.js", style=session_ui / "client.css", order=20)
    theme = PLUGINS / "web-theme"
    fe.web.register("web-theme", head=theme / "head.js", style=theme / "client.css", script=theme / "client.js")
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


@pytest.fixture
def conductor_app(output_app):
    fe, _, _ = output_app
    plugin = PLUGINS / "conductor"
    fe.web.register("conductor", script=plugin / "client.js", style=plugin / "client.css")
    sid = fe.sessions.current(light=True)["id"]

    def snapshot(data, nxt):
        data["conductor"] = {"enabled": [sid], "tasks": [], "limits": {"total": 48, "running": 4}}
        return nxt(data)

    fe.ctx.on("web.snapshot", snapshot)
    return output_app


@pytest.fixture
def browser():
    with pw.sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            yield browser
        finally:
            browser.close()


def test_sse_reconnect_does_not_wait_for_ping_or_reload_state(output_app, browser):
    fe, _, base = output_app
    page = browser.new_page()
    try:
        page.add_init_script("""
            window.streams = [];
            window.EventSource = class extends EventSource {
                constructor(url) {
                    super(url);
                    streams.push(this);
                    this.addEventListener('snapshot', e => { this.snapshotId = e.lastEventId; });
                    this.addEventListener('resume', () => { this.resumed = true; });
                }
            };
            const originalFetch = window.fetch;
            window.fetch = (url, options) => {
                if (url !== '/api/ping') return originalFetch(url, options);
                window.probe = options.signal;
                return new Promise((_, reject) => probe.addEventListener('abort', () => reject(probe.reason)));
            };
        """)
        page.goto(base)
        page.wait_for_function("streams[0]?.snapshotId")
        states = []
        page.on("request", lambda req: states.append(req.url) if '/api/state' in req.url else None)
        with fe._clients_lock:
            client, = fe.clients
            client.put(None)
        page.wait_for_function("streams[1]?.resumed && window.probe?.aborted", timeout=6000)
        assert page.evaluate("new URL(streams[1].url).searchParams.get('last') === streams[0].snapshotId")
        assert not states
    finally:
        page.close()


def seeded_messages():
    return [
        {"role": "user", "status": "done", "text": "\u8bf7\u68c0\u67e5\u5e76\u5c55\u793a\u7ed3\u679c\u3002"},
        {"role": "assistant", "status": "done", "text": "", "turns": [
            {"turn": 1, "summary": "\u68c0\u67e5\u8f93\u51fa\u683c\u5f0f", "status": "done", "reply": "\u5df2\u8bfb\u53d6 **\u672c\u5730\u6570\u636e**\u3002", "tools": [
                {"id": "1.0", "name": "code_run", "args": {"script": CODE}, "data": "<safe> & readable\n" + "x" * 200,
                 "status": "done", "ok": True, "seconds": 0.25}],
             "usage": {"input": 12345, "cache_read": 10000, "cache_write": 0, "output": 456}},
            {"turn": 2, "summary": "", "status": "done", "reply": BODY, "tools": []}],
         "usage": {"calls": 2, "input": 1234, "cache_read": 1000, "output": 234}},
    ]


def test_inline_media_loads_only_on_demand(output_app, browser, tmp_path):
    import wave

    fe, _, base = output_app
    sound = tmp_path / "sample.wav"
    with wave.open(str(sound), "wb") as wav:
        wav.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
        wav.writeframes(bytes(16000))
    clip = tmp_path / "clip.webm"
    fe.messages = seeded_messages()
    fe.messages[-1]["turns"][-1]["reply"] = (
        f"![clip]({clip.as_uri()})\n\n![sound]({sound.as_uri()})"
    )
    page = browser.new_page()
    requested = []
    page.on("request", lambda req: requested.append(req.url) if req.url.endswith((clip.name, sound.name)) else None)
    try:
        page.goto(base)
        video = page.locator(".body.md video.md-video")
        audio = page.locator(".body.md audio.md-audio")
        for player in (video, audio):
            pw.expect(player).to_be_visible()
            pw.expect(player).to_have_js_property("controls", True)
            pw.expect(player).to_have_attribute("preload", "none")
            # Resource selection has finished, but the browser is waiting for play().
            pw.expect(player).to_have_js_property("networkState", 1)  # NETWORK_IDLE
            assert player.evaluate("p => p.readyState") == 0  # HAVE_NOTHING
        assert not requested
        audio.evaluate("p => p.play()")
        assert requested and all(url.endswith(sound.name) for url in requested)
        assert audio.evaluate("p => p.duration") == pytest.approx(1)
        with page.expect_request(lambda req: req.url.endswith(clip.name)):
            video.evaluate("p => { p.play().catch(() => {}); }")  # No video codec fixture needed.
    finally:
        page.close()


def shot(page, name):
    target = os.environ.get("GAH_OUTPUT_ARTIFACTS")
    if target:
        path = Path(target)
        path.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(path / (name + ".png")))


def open_process(page):
    page.locator("#gah-view-tab-conductor").click()
    pw.expect(page.locator("#gah-view-conductor")).to_be_visible()


def assert_layout(page):
    dims = page.evaluate("""() => {
        const root = document.documentElement;
        const process = document.querySelector('#gah-view-conductor:not([hidden])');
        const scroll = process || document.getElementById('scroll');
        return {root: root.scrollWidth - root.clientWidth, thread: scroll.scrollWidth - scroll.clientWidth,
                visible: (process || document.querySelector('.msg.assistant')).getBoundingClientRect().width};
    }""")
    assert dims["root"] <= 1 and dims["thread"] <= 1 and dims["visible"] > 200, dims


@pytest.mark.parametrize("width", [1280, 390])
@pytest.mark.parametrize("running", [False, True])
def test_disclosure_chevrons_position(conductor_app, browser, width, running):
    fe, _, base = conductor_app
    fe.messages = seeded_messages()
    if running:
        message = fe.messages[-1]
        message["status"] = "running"
        message["turns"] = message["turns"][:1]
        message["turns"][0]["tools"][0]["status"] = "running"
    page = browser.new_page(locale="zh-CN", viewport={"width": width, "height": 844})
    page.goto(base)
    open_process(page)
    for selector in (".step", ".tool"):
        disclosure = page.locator(".process-log " + selector).first
        summary = disclosure.locator(":scope > summary")
        assert summary.evaluate("""(s, selector) => {
            const arrow = s.querySelector('.chev'), r = arrow.getBoundingClientRect();
            const content = [...s.children].filter(n => n !== arrow);
            const box = s.getBoundingClientRect();
            const style = getComputedStyle(s);
            const trailing = selector !== '.tool';
            const edge = trailing ? box.right - parseFloat(style.paddingRight)
                                  : box.left + parseFloat(style.paddingLeft);
            return (trailing ? s.lastElementChild === arrow
                              && Math.abs(r.right - edge) < 1
                              && content.every(n => n.getBoundingClientRect().right <= r.left)
                         : s.firstElementChild === arrow
                              && Math.abs(r.left - edge) < 1
                              && content.every(n => n.getBoundingClientRect().left >= r.right));
        }""", selector)
        was_open = disclosure.evaluate("d => d.open")
        summary.press("Enter")
        assert disclosure.evaluate("d => d.open") is not was_open
        summary.press("Space")
        assert disclosure.evaluate("d => d.open") is was_open
        if not was_open:
            summary.click()
        assert disclosure.evaluate("d => d.open")
    assert_layout(page)
    page.locator("#gah-view-conductor").evaluate("p => p.scrollTop=0")
    shot(page, f"{width}-trailing-{'running' if running else 'done'}")
    page.close()


@pytest.mark.parametrize("width", [1280, 390])
@pytest.mark.parametrize("locale", ["zh-CN", "en-US"])
def test_admin_style_tool_receipts(conductor_app, browser, width, locale):
    fe, _, base = conductor_app
    fe.messages = seeded_messages()
    tools = [
        {"name": "functions.web_execute_js", "args": {"script": "document.title"}},
        {"name": "file_read", "args": {"path": "C:/project/ui/index.html", "start": 176, "count": 39}},
        {"name": "code_run", "args": {"type": "powershell", "script": "Get-Date"}, "status": "running"},
        {"name": "file_patch", "args": {"path": "C:/project/ui/output.css"}, "ok": False},
        {"name": "file_write", "args": {"path": "C:/project/ui/output.js"}},
        {"name": "ask_user", "args": {"question": "<img src=x onerror=window.__receiptXSS=1>"}},
        {"name": "custom_" + "tool_" * 30, "args": {"query": "target-" * 100}},
    ]
    fe.messages[-1]["turns"][0]["tools"] = [
        {"id": f"1.{i}", "status": "done", "ok": True, "seconds": 0.25, "data": "<safe> & readable", **tool}
        for i, tool in enumerate(tools)
    ]
    page = browser.new_page(locale=locale, viewport={"width": width, "height": 900})
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(base)
    open_process(page)
    # The chat also shows the unanswered ask_user (issue #14); these checks are about the step log.
    proc = page.locator("#gah-view-conductor")
    proc.locator(".step > summary").first.click()
    rows = proc.locator(".tool > summary")
    assert rows.count() == 7
    expected = (["\u6d4f\u89c8", "\u8bfb\u53d6", "\u6267\u884c", "\u7f16\u8f91", "\u5199\u5165", "\u8be2\u95ee", "\u5de5\u5177"]
                if locale == "zh-CN" else ["Browse", "Read", "Run", "Edit", "Write", "Ask", "Tool"])
    assert proc.locator(".tool .tkind").all_text_contents() == expected
    assert rows.nth(0).locator(".tname").inner_text() == "web_execute_js"
    assert rows.nth(0).locator(".targ").inner_text() == "JavaScript"
    assert rows.nth(1).locator(".targ").inner_text() == "index.html \u00b7 L176\u2013214"
    assert rows.nth(1).locator(".targ").get_attribute("title") == "C:/project/ui/index.html \u00b7 L176\u2013214"
    assert rows.nth(2).locator(".targ").inner_text() == "PowerShell"
    assert rows.nth(2).locator(".tst").inner_text() == ("\u6267\u884c\u4e2d" if locale == "zh-CN" else "Running")
    assert rows.nth(3).locator(".tst").inner_text() == ("\u5931\u8d25" if locale == "zh-CN" else "Failed")
    assert proc.locator('.tool[data-state="ok"] .tst').count() == 0
    assert proc.locator(".tool img, .tool script").count() == 0
    assert not page.evaluate("window.__receiptXSS || false")
    # ask_user receipts open by default so the question is visible; every other receipt starts closed.
    assert proc.locator(".tool:not(.ask-user) .tool-body:visible").count() == 0
    assert proc.locator(".tool.ask-user .tool-body:visible").count() == 1
    for theme in ["light", "dark", "warm"]:
        page.evaluate("v => document.documentElement.dataset.theme=v", theme)
        assert_layout(page)
        assert rows.evaluate_all("""nodes => nodes.every(s => {
            const c = s.querySelector('.chev'), r = c.getBoundingClientRect();
            const style = getComputedStyle(s.parentElement);
            const box = s.getBoundingClientRect();
            return s.firstElementChild === c && Math.abs(box.left - r.left) < 1
                && style.borderTopWidth === '0px'
                && style.backgroundColor === 'rgba(0, 0, 0, 0)'
                && s.getBoundingClientRect().height <= 36
                && [...s.children].filter(n => n !== c).every(n => n.getBoundingClientRect().left >= r.right);
        })""")
        page.evaluate("document.getElementById('scroll').scrollTop=0")
        shot(page, f"{width}-{locale}-{theme}-receipts")
    rows.nth(1).press("Enter")
    assert proc.locator(".tool").nth(1).evaluate("d => d.open")
    assert "C:/project/ui/index.html" in proc.locator(".tool").nth(1).locator("pre").first.inner_text()
    assert proc.locator(".tool").nth(1).locator("pre").last.inner_text() == "<safe> & readable"
    assert "0.3s" in proc.locator(".tool").nth(1).locator(".tool-meta").inner_text()
    rows.nth(1).press("Space")
    assert not proc.locator(".tool").nth(1).evaluate("d => d.open")
    assert not errors, errors
    page.close()


def test_tool_receipt_summary_handles_argument_shapes(output_app, browser):
    _, _, base = output_app
    page = browser.new_page(locale="en-US")
    page.goto(base)
    cases = [
        ("file_read", {"path": "C:\\ui\\index.html", "start": 3, "count": 1}, "Read", "index.html \u00b7 L3"),
        ("file_read", {"path": "/tmp/index.html", "start": 1}, "Read", "index.html \u00b7 L1\u2013200"),
        ("file_read", {"path": "/tmp/index.html", "start": "bad"}, "Read", "index.html"),
        ("functions.file_patch", '{"path":"/tmp/output.css"}', "Edit", "output.css"),
        ("code_run", {"script": "print('not in the header')"}, "Run", "Python"),
        ("web_scan", {"tabs_only": True}, "Browse", "Tabs"),
        ("web_scan", {}, "Browse", "Page content"),
        ("unknown", "not json", "Tool", ""),
        ("unknown", [], "Tool", ""),
        ("unknown", None, "Tool", ""),
        ("unknown", {"path": {"nested": "data"}}, "Tool", ""),
    ]
    for name, args, kind, target in cases:
        receipt = page.evaluate("([name,args]) => GAHOutput.toolSummary(name,args)", [name, args])
        assert (receipt["kind"], receipt["target"]) == (kind, target)
    page.close()


def test_markdown_cjk_strong_boundaries(output_app, browser):
    _, _, base = output_app
    page = browser.new_page(locale="zh-CN")
    page.goto(base)
    page.wait_for_function("!!window.GAHOutput")
    cases = [
        ("**交付边界：**Git 差异检查已通过；`client.js` 尚未生成。",
         ["交付边界："], [], ["client.js"]),
        ("**注意：**未运行测试。", ["注意："], [], []),
        ("**说明：**Git；**验证：**未测试。", ["说明：", "验证："], [], []),
        ("**说明。**正文", ["说明。"], [], []),
        ("已经把**「以后先用 ELI5 讲」**写进规则", ["「以后先用 ELI5 讲」"], [], []),
        ("把**《书名》**。", ["《书名》"], [], []),
        ("**完成！**下一步", ["完成！"], [], []),
        ("**关键（可选）**正文", ["关键（可选）"], [], []),
        ("**版本“新版”**已就绪", ["版本“新版”"], [], []),
        ("**包含 *斜体*：**正文", ["包含 斜体："], ["斜体"], []),
        ("**包含 `client.js`：**正文", ["包含 client.js："], [], ["client.js"]),
        ("**包含 `标签：**Git`：**正文", ["包含 标签：**Git："], [], ["标签：**Git"]),
        (r"**包含 标签：\*\*Git：**正文", ["包含 标签：**Git："], [], []),
        ("[**说明：**Git](https://example.test/docs)", ["说明："], [], []),
        ("**加粗**，*斜体* 和 **标签：** 正文", ["加粗", "标签："], ["斜体"], []),
        ("***标准嵌套***", ["标准嵌套"], ["标准嵌套"], []),
        ("**English:**text", [], [], []),
        ("** 标签：**正文", [], [], []),
        ("**标签： **正文", [], [], []),
        ("**未闭合：*正文", [], [], []),
        (r"\*\*标签：\*\*正文", [], [], []),
        ("`**标签：**Git`", [], [], ["**标签：**Git"]),
        ("```md\n**标签：**Git\n```", [], [], ["**标签：**Git\n"]),
        ("    **标签：**Git\n", [], [], ["**标签：**Git\n"]),
        ("[链接](https://example.test/标签：**Git)", [], [], []),
    ]
    results = page.evaluate("""sources => sources.map(source => {
        const node = GAHOutput.markdown(source);
        const text = selector => [...node.querySelectorAll(selector)].map(n => n.textContent);
        return {source: node._markdown, strong: text('strong'), em: text('em'), code: text('code')};
    })""", [source for source, *_ in cases])
    for (source, strong, em, code), result in zip(cases, results):
        assert result == {"source": source, "strong": strong, "em": em, "code": code}, source
    page.close()


def test_markdown_cjk_strong_streaming_and_safety(output_app, browser):
    _, _, base = output_app
    page = browser.new_page(locale="zh-CN")
    page.goto(base)
    page.wait_for_function("!!window.GAHOutput")
    result = page.evaluate("""() => {
        const node = GAHOutput.markdown('**交付边界：');
        const partial = {text: node.textContent, strong: node.querySelectorAll('strong').length};
        const source = '**交付边界：**Git **<img src=x onerror="window.__cjkXSS=1">：**正文';
        GAHOutput.setMarkdown(node, source);
        document.body.append(node);
        return {partial, source: node._markdown, text: node.textContent.trim(),
            strong: [...node.querySelectorAll('strong')].map(n => n.textContent),
            unsafe: node.querySelectorAll('img, script, [onerror]').length,
            xss: !!window.__cjkXSS};
    }""")
    assert result["partial"] == {"text": "**交付边界：\n", "strong": 0}
    assert result["source"] == '**交付边界：**Git **<img src=x onerror="window.__cjkXSS=1">：**正文'
    assert result["text"] == '交付边界：Git <img src=x onerror="window.__cjkXSS=1">：正文'
    assert result["strong"] == ["交付边界：", '<img src=x onerror="window.__cjkXSS=1">：']
    assert result["unsafe"] == 0
    assert not result["xss"]
    page.close()


def test_streaming_markdown_reuses_only_unchanged_blocks(output_app, browser):
    _, _, base = output_app
    page = browser.new_page()
    page.goto(base)
    page.wait_for_function("!!window.GAHOutput")
    result = page.evaluate(r"""() => {
        const node = document.createElement('div');
        document.body.append(node);
        const paint = (text, live = true) => {
            GAHOutput.setMarkdown(node, text, live);
            if (node.innerHTML !== GAHOutput.markdown(text).innerHTML) throw Error('mismatch: ' + text);
        };
        const first = '```js\nlet a = 1;\n```\n\n[docs][ref]\n\n';
        paint(first + 'a');
        const code = node.querySelector('.md-code');
        paint(first + 'abc');
        const reused = code && code === node.querySelector('.md-code');
        // A late definition changes the already displayed paragraph.
        let text = first + 'abc\n\n[ref]: https://example.org/\n\n';
        paint(text);
        const href = node.querySelector('a')?.href;
        for (const chunk of ['- item', '\n\n- next', '\n\n| a | b |', '\n|---|---|\n| x | y |',
                             '\n\n**strong', '** <img src=x onerror=bad()>', '\n\n```js\nfoo', '\n```']) {
            text += chunk;
            paint(text);
        }
        const unsafe = node.querySelectorAll('img, [onerror]').length;
        paint(text + '\n\nfinal', false);
        paint('replacement\n---\n\ntail');
        paint('short', false);
        return {reused, href, unsafe};
    }""")
    assert result == {"reused": True, "href": "https://example.org/", "unsafe": 0}
    page.close()


def test_markdown_safety_copy_and_themes(conductor_app, browser):
    fe, _, base = conductor_app
    fe.messages = seeded_messages()
    context = browser.new_context(locale="zh-CN", permissions=["clipboard-read", "clipboard-write"])
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(base)
    page.wait_for_selector(".body.md h2")
    assert page.locator(".body.md strong").inner_text() == "\u52a0\u7c97"
    assert page.locator(".body.md .md-table table").count() == 1
    assert page.locator(".body.md .md-code code").inner_text() == CODE
    assert page.locator(".body.md script, .body.md img, .body.md [onerror]").count() == 0
    assert not page.evaluate("window.__outputXSS || false")
    assert page.locator('.body.md a[href^="javascript:"]').count() == 0
    assert page.locator('.body.md a[href="https://example.test/docs"]').get_attribute("rel") == "noopener noreferrer"
    assert page.locator('.body.md input:not([disabled])').count() == 0
    open_process(page)
    pw.expect(page.locator(".gah-proc-head").first).to_contain_text(" · ")
    chip = page.locator(".step > summary .tok")
    # Input/output/cache counts render as icon + number spans (icons are SVG, so no arrow text).
    assert chip.count() == 1
    assert chip.locator(".tok-ico").all_text_contents() == ["12k", "456", "10k", "0"]
    assert chip.locator(".tok-ico svg").count() == 4
    title = chip.get_attribute("title")
    assert "12,345" in title and "10,000" in title
    page.locator("#gah-view-tab-chat").click()
    page.locator(".md-code .output-copy").click()
    page.locator(".md-code .output-copy.copied").wait_for()
    # Windows' system clipboard converts LF to CRLF; the payload is unchanged.
    assert page.evaluate("navigator.clipboard.readText()").replace("\r\n", "\n") == CODE
    page.locator(".message-actions .output-copy").click()
    page.locator(".message-actions .output-copy.copied").wait_for()
    assert page.evaluate("navigator.clipboard.readText()").replace("\r\n", "\n") == BODY
    palette = set()
    for width in (1280, 390):
        page.set_viewport_size({"width": width, "height": 900 if width == 1280 else 844})
        for theme in ("light", "dark", "warm"):
            # Narrow screens fold the header controls into the "more" menu.
            if not page.locator("#theme").is_visible():
                page.locator(".gah-head-more").click()
            page.select_option("#theme", theme)
            if page.locator(".gah-head-more").get_attribute("aria-expanded") == "true":
                page.locator(".gah-head-more").click()
            assert page.locator("html").get_attribute("data-theme") == theme
            palette.add(page.evaluate("getComputedStyle(document.body).backgroundColor"))
            assert_layout(page)
            page.evaluate("document.getElementById('scroll').scrollTop=0")
            shot(page, f"{width}-{theme}-reply")
            open_process(page)
            page.locator(".step > summary").first.click()
            page.locator(".tool > summary").click()
            assert page.locator(".tool[open]").count() == 1
            assert page.locator(".tool-body script").count() == 0
            assert_layout(page)
            page.locator("#gah-view-conductor").evaluate("p => p.scrollTop=0")
            shot(page, f"{width}-{theme}-process")
            page.locator("#gah-view-tab-chat").click()
    assert len(palette) == 3, palette
    assert not errors, errors
    context.close()


def test_streaming_keeps_disclosure_and_final_markdown(conductor_app, browser):
    fe, agent, base = conductor_app
    context = browser.new_context(locale="zh-CN")
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(base)
    page.wait_for_selector(".empty")
    shot(page, "empty")
    page.locator("#input").fill("stream")
    page.locator("#send").click()
    open_process(page)
    page.wait_for_selector(".tool .tst.run")
    step = page.locator(".process-log .step").first
    assert step.evaluate("d => d.open")
    page.locator(".tool > summary").click()
    step.locator(":scope > summary").click()
    agent.next_turn.set()
    pw.expect(page.locator(".process-log .step")).to_have_count(2)
    assert not step.evaluate("d => d.open")
    step.locator(":scope > summary").click()
    assert page.locator(".tool[open]").count() == 1
    assert page.locator('.tool[data-state="ok"]').count() == 1
    assert page.locator(".tool .tool-meta.ok").count() == 1
    assert page.locator(".tool > summary .tst").count() == 0
    page.locator("#gah-view-tab-chat").click()
    agent.finish.set()
    page.wait_for_selector(".message-actions .output-copy")
    assert page.locator(".body.md h2").inner_text() == "\u5b8c\u6210\u9a8c\u8bc1"
    assert page.locator(".body.md .md-code code").inner_text() == CODE
    assert page.locator(".body.cursor").count() == 0
    assert not fe.snapshot()["running"]
    page.reload()
    page.wait_for_selector(".body.md h2")
    assert page.locator(".body.md .md-code code").inner_text() == CODE
    open_process(page)
    pw.expect(page.locator(".process-log .step")).to_have_count(2)
    assert page.locator(".step[open]").count() == 0
    assert not errors, errors
    context.close()


def test_parser_load_failure_is_plain_text(output_app, browser):
    fe, _, base = output_app
    fe.messages = seeded_messages()
    page = browser.new_page(locale="zh-CN")
    page.route("**/marked.umd.js*", lambda route: route.abort())
    page.goto(base)
    page.wait_for_selector(".body.md-plain")
    assert page.locator(".body.md-plain").inner_text() == BODY
    assert page.locator(".body script, .body img").count() == 0
    page.close()


def test_swarm_steer_note_and_reply_to_render_as_wake_card(output_app, browser):
    fe, _, base = output_app
    steer_swarm = (
        "[Swarm] You were mentioned in 4 board posts (#10-#15). 2 older ones are omitted below: "
        "call board_read(since=9) and handle them together in one pass.\n"
        "#12 @alice: Please check the build\n"
        "#15 @bob (re #12): Confirmed, fix is ready\n"
        "Catch up with board_read if needed, do your part, then board_post the result "
        "(pass reply_to=<post id> to keep it in that thread; mention only who must act) and end your turn."
    )
    wake_user = (
        "[Swarm] You were mentioned on the board.\n"
        "#20 @carol (re #15): Looks good to ship\n"
        "Catch up with board_read if needed, do your part, then board_post the result "
        "(pass reply_to=<post id> to keep it in that thread; mention only who must act) and end your turn."
    )
    fe.messages = [
        {"role": "user", "status": "done", "text": wake_user, "source": "swarm"},
        {
            "role": "assistant",
            "status": "done",
            "text": "",
            "turns": [
                {"turn": 1, "summary": "处理中", "status": "done", "reply": "正在处理", "tools": []},
                {"turn": 2, "summary": "", "status": "done", "reply": "已完成。", "tools": []},
            ],
            "notes": [
                {"kind": "steer", "turn": 1, "text": steer_swarm},
                {"kind": "steer", "turn": 1, "text": "用户手动补充的引导"},
            ],
        },
    ]
    page = browser.new_page(locale="zh-CN", viewport={"width": 1280, "height": 844})
    errors = []
    page.on("pageerror", lambda err: errors.append(str(err)))
    page.goto(base)
    page.wait_for_selector(".msg-note.steer.swarm-wake")

    # Steered [Swarm] note renders as a collapsed SwarmWake card, not a raw dashed steer bubble.
    steered_card = page.locator(".msg-note.steer.conductor-wake.swarm-wake")
    assert steered_card.count() == 1
    assert steered_card.locator(".note-body").count() == 0
    assert steered_card.locator(".cw-label").inner_text() == "\u8702\u7fa4"
    assert "\u8fd0\u884c\u4e2d\u6709\u4eba\u5728\u770b\u677f\u63d0\u5230\u4e86\u4f60" in steered_card.locator(".cw-head").inner_text()
    assert "\u53e6\u7701\u7565 2 \u6761\u8f83\u65e9\u63d0\u53ca" in steered_card.locator(".cw-still").inner_text()
    items = steered_card.locator(".cw-tasks li")
    assert items.count() == 2
    assert items.nth(0).locator(".sw-author").inner_text() == "@alice"
    assert items.nth(0).locator(".cw-title").inner_text() == "Please check the build"
    assert items.nth(0).locator(".cw-id").inner_text() == "#12"
    assert items.nth(1).locator(".sw-author").inner_text() == "@bob"
    assert items.nth(1).locator(".cw-title").inner_text() == "Confirmed, fix is ready"
    assert items.nth(1).locator(".cw-id").inner_text() == "#15"
    assert steered_card.locator(".cw-details[open]").count() == 0
    steered_card.locator(".cw-details > summary").click()
    assert steered_card.locator(".cw-details[open]").count() == 1
    assert "#15 @bob (re #12): Confirmed, fix is ready" in steered_card.locator(".cw-text").inner_text()
    align = steered_card.evaluate("el => getComputedStyle(el).alignItems")
    assert align == "stretch", align

    # Outside conductor chats a plain user steer note still uses the regular .note-body bubble.
    plain_steer = page.locator(".msg-note.steer:not(.swarm-wake)")
    assert plain_steer.count() == 1
    assert plain_steer.locator(".note-kind").inner_text() == "\u5f15\u5bfc"
    assert plain_steer.locator(".note-body").inner_text() == "\u7528\u6237\u624b\u52a8\u8865\u5145\u7684\u5f15\u5bfc"

    # Regular user-role SwarmWake also parses (re #N) cleanly.
    user_wake = page.locator(".msg.conductor-wake.swarm-wake")
    assert user_wake.count() == 1
    assert user_wake.locator(".cw-tasks li").count() == 1
    assert user_wake.locator(".cw-tasks .sw-author").inner_text() == "@carol"
    assert user_wake.locator(".cw-tasks .cw-title").inner_text() == "Looks good to ship"
    assert user_wake.locator(".cw-tasks .cw-id").inner_text() == "#20"
    assert not errors, errors
    page.close()


def _ask(question, tid="1.0"):
    return {"id": tid, "name": "ask_user", "status": "done", "ok": True, "seconds": 0.1,
            "args": {"question": question, "candidates": ["yes", "no"]}, "data": "waiting"}


def _reply(text):
    return {"role": "assistant", "status": "done", "text": text, "turns": [
        {"turn": 1, "summary": text, "status": "done", "reply": text, "tools": []}]}


def ask_variant(kind):
    """Histories for who answers (or does not answer) a conductor ask_user."""
    asker = {"role": "assistant", "status": "done", "text": "", "turns": [
        {"turn": 1, "summary": "ask", "status": "done", "reply": "", "tools": [_ask("QUESTION-A")]},
        {"turn": 2, "summary": "more", "status": "done", "reply": "AFTER-ASK", "tools": []}]}
    messages = [{"role": "user", "status": "done", "text": "start"}, asker]
    if kind == "channel":
        messages += [{"role": "user", "status": "done", "source": "channel:wecom", "text": "ANSWER"}, _reply("THANKS")]
    elif kind == "steer":
        # The user answered mid-run; the steer note landed after the question's turn.
        asker["notes"] = [{"kind": "steer", "text": "ANSWER", "turn": 2, "data": {"steer_id": "s1"}}]
    elif kind == "swarm":
        messages += [{"role": "user", "status": "done", "source": "swarm", "text": "[Swarm] worker done"}, _reply("SWARM-OK")]
    elif kind == "plugin":
        messages += [{"role": "user", "status": "done", "source": "scheduler", "text": "scheduled task"}, _reply("SCHED-OK")]
    elif kind == "reflect":
        messages += [{"role": "user", "status": "done", "source": "conductor-reflect",
                      "text": "[Conductor event \u00b7 watch (ref-1)]\nnew issue\nAction: triage"}, _reply("EVT-OK")]
    return messages


@pytest.mark.parametrize("kind,want", [("channel", "answered"), ("steer", "answered"),
                                       ("swarm", "open"), ("plugin", "open"), ("reflect", "open")])
def test_conductor_ask_user_answer_sources(conductor_app, browser, kind, want):
    """Only a real user/channel reply (or a steer after the question) marks ask_user answered."""
    fe, _, base = conductor_app
    fe.messages = ask_variant(kind)
    page = browser.new_page(locale="zh-CN", viewport={"width": 1280, "height": 900})
    errors = []
    page.on("pageerror", lambda err: errors.append(str(err)))
    page.goto(base)
    page.wait_for_selector(".msg")
    asks = page.locator("#scroll .tool.ask-user:visible")
    pw.expect(asks).to_have_count(1)
    ask = asks.first
    status = ask.locator("summary .tst")
    if want == "answered":
        pw.expect(status).to_have_text("\u5df2\u56de\u7b54")
        assert "answered" in ask.get_attribute("class")
    else:
        pw.expect(status).to_have_text("\u7b49\u5f85\u56de\u590d")
        assert "answered" not in (ask.get_attribute("class") or "")
        assert ask.locator(".ask-candidate").first.is_enabled()
    assert not errors, errors
    page.close()


def test_conductor_multiple_ask_user_only_latest_waits(conductor_app, browser):
    """An earlier question superseded by a later one is not left waiting; the newest one is."""
    fe, _, base = conductor_app
    fe.messages = [
        {"role": "user", "status": "done", "text": "start"},
        {"role": "assistant", "status": "done", "text": "", "turns": [
            {"turn": 1, "summary": "a1", "status": "done", "reply": "", "tools": [_ask("Q-ONE")]},
            {"turn": 2, "summary": "a2", "status": "done", "reply": "", "tools": [_ask("Q-TWO", "2.0")]},
            {"turn": 3, "summary": "more", "status": "done", "reply": "MID", "tools": []}]},
        {"role": "user", "status": "done", "source": "conductor", "text": "[Conductor] Delegated task(s) finished:\n- t1 \u00b7 job \u00b7 done\n0 task(s) still running.",
         "metadata": {"conductor": {"kind": "wake", "tasks": [{"id": "t1", "title": "job", "status": "done"}], "running": 0}}},
        {"role": "assistant", "status": "done", "text": "", "turns": [
            {"turn": 1, "summary": "a3", "status": "done", "reply": "", "tools": [_ask("Q-THREE")]}]},
    ]
    page = browser.new_page(locale="zh-CN", viewport={"width": 1280, "height": 900})
    errors = []
    page.on("pageerror", lambda err: errors.append(str(err)))
    page.goto(base)
    page.wait_for_selector(".msg")
    asks = page.locator("#scroll .tool.ask-user:visible")
    pw.expect(asks).to_have_count(3)
    # Only the newest question waits for a reply; earlier ones read as asked, not pending.
    waiting = page.locator("#scroll .tool.ask-user:visible:has(summary .tst.wait)")
    pw.expect(waiting).to_have_count(1)
    assert "Q-THREE" in waiting.first.locator("summary .targ").inner_text()
    for n in range(2):
        assert asks.nth(n).locator("summary .tst.wait").count() == 0
        assert "answered" not in (asks.nth(n).get_attribute("class") or "")
    assert not errors, errors
    page.close()


def conductor_history(runs=12):
    messages = []
    for n in range(runs):
        messages.append({"role": "user", "status": "done", "text": "[Conductor] Delegated task(s) finished:\n- t%02d \u00b7 job %d \u00b7 done\n0 task(s) still running." % (n, n),
                         "source": "conductor", "metadata": {"conductor": {"kind": "wake", "tasks": [{"id": "t%02d" % n, "title": "job %d" % n, "status": "done"}], "running": 0}}})
        messages.append({"role": "assistant", "status": "done", "text": "run %d done" % n, "turns": [
            {"turn": k + 1, "summary": "run %d step %d" % (n, k + 1), "status": "done", "reply": "reply %d.%d" % (n, k + 1), "tools": []} for k in range(4)]})
    messages.append({"role": "user", "status": "done", "source": "conductor-reflect",
                     "text": "[Conductor event \u00b7 repo issue watch (ref-abc)]\nnew issue #10\nAction: triage it"})
    messages.append({"role": "assistant", "status": "done", "text": "final", "turns": [
        {"turn": 1, "summary": "final step 1", "status": "done", "reply": "r1", "tools": []},
        {"turn": 2, "summary": "final step 2", "status": "done", "reply": "r2", "tools": []},
        {"turn": 3, "summary": "LAST STEP", "status": "done", "reply": "LAST REPLY", "tools": []}]})
    return messages


@pytest.mark.parametrize("process", [False, True], ids=["chat", "process"])
def test_switch_preview_only_shows_the_latest_target(output_app, browser, process):
    fe, _, base = output_app
    names = ["alpha", "beta", "gamma"]
    for name in names:
        if process:
            messages = conductor_history(3)
            messages[-1]["turns"][-1].update(summary=name + " step", reply=name + " reply")
        else:
            messages = [{"role": "user", "status": "done", "text": name + " question " + "x" * 1500},
                        {"role": "assistant", "status": "done", "text": name + " reply",
                         "turns": [{"turn": 1, "status": "done", "reply": name + " reply", "tools": []}]}]
        assert fe.sessions.insert(name, title="Open " + name, messages=messages, state={}, updated=time.time())
    if process:
        plugin = PLUGINS / "conductor"
        fe.web.register("conductor", script=plugin / "client.js", style=plugin / "client.css")

        def snapshot(data, nxt):
            data["conductor"] = {"enabled": names, "tasks": [], "limits": {"total": 48, "running": 4}}
            return nxt(data)

        fe.ctx.on("web.snapshot", snapshot)

    page = browser.new_page(viewport={"width": 1280, "height": 800})
    page.set_default_timeout(5000)
    # Gate the real select request rather than relying on a network timing threshold.
    page.add_init_script("""const send = window.fetch;
        window.fetch = async (...args) => {
            if (window.hold && String(args[0]).includes('/api/sessions') && args[1]?.body?.includes('select')) {
                const ok = await new Promise(resolve => { window.release = resolve; });
                window.release = null;
                if (!ok) throw Error('selection failed');
            }
            return send(...args);
        };""")
    preview = page.locator(".gah-session-preview")
    loading = page.locator(".gah-session-loading")
    real = page.locator("#gah-view-conductor" if process else "#scroll")
    suffix = " step" if process else " reply"

    def pick(name):
        page.locator(".gah-sess-open").filter(has_text="Open " + name).first.click()

    def ready(name):
        loading.wait_for(state="hidden")
        real.get_by_text(name + suffix, exact=True).last.wait_for()
        assert not page.locator("footer[inert]").count()

    try:
        page.goto(base)
        pick("alpha")
        page.locator("#scroll:visible").get_by_text("alpha reply", exact=True).last.wait_for()
        if process:
            open_process(page)
        ready("alpha")
        pick("beta")
        ready("beta")
        page.set_viewport_size({"width": 390, "height": 780})
        page.locator("#sideOpen").click()
        page.evaluate("window.hold = true")
        pick("alpha")
        preview.wait_for()
        page.wait_for_function("document.querySelector('#sidebar').getBoundingClientRect().right <= 0.5")
        assert "Open alpha" in loading.get_by_role("status").inner_text()
        assert "beta" not in preview.inner_text()
        assert "alpha" + suffix in preview.inner_text()
        assert preview.evaluate("el => el.inert && !el.querySelector('button, a, input, details')")
        assert real.is_hidden() and page.locator("footer[inert]").count()
        if process:
            assert "alpha reply" not in preview.inner_text()
        else:
            assert "alpha question" in preview.inner_text()
            assert len(preview.locator(".preview-user").text_content()) < 1000
        assert preview.evaluate("el => el.clientWidth > 0 && el.scrollWidth <= el.clientWidth")
        page.set_viewport_size({"width": 1280, "height": 800})
        page.evaluate("window.release(false)")
        ready("beta")
        page.locator("#notice").get_by_text("selection failed", exact=False).wait_for()

        # A queued, not-yet-visited chat must never display alpha under gamma's title.
        pick("alpha")
        preview.wait_for()
        pick("gamma")
        loading.locator(".gah-session-skeleton").wait_for()
        assert not preview.count() and real.is_hidden()
        page.evaluate("window.hold = false; window.release(true)")
        ready("gamma")

        # A cached chat older than five minutes must use the normal loading state.
        page.evaluate("""() => {
            const now = performance.now.bind(performance);
            performance.now = () => now() + 301000;
            window.hold = true;
        }""")
        pick("beta")
        loading.locator(".gah-session-skeleton").wait_for()
        assert not preview.count()
        page.evaluate("window.release(true)")
        ready("beta")
    finally:
        page.close()


def test_parallel_switch_does_not_wait_for_stale_selection(output_app, browser):
    from types import SimpleNamespace

    fe, _, base = output_app
    fe.sessions.parallel = True
    fe.runs = SimpleNamespace(active_for=lambda sid: None, listing=lambda: [])
    default = fe.sessions.current()["id"]
    for name in ("slow", "latest"):
        messages = [{"role": "user", "status": "done", "text": name + " question"}]
        assert fe.sessions.insert(name, title="Open " + name, messages=messages, state={}, updated=time.time())

    page = browser.new_page(viewport={"width": 1280, "height": 800})
    page.set_default_timeout(5000)
    # Keep the first fetch pending until the host actually cancels its signal.
    page.add_init_script("""const send = window.fetch.bind(window);
        window.fetch = async (...args) => {
            if (String(args[0]).includes('/api/sessions') && JSON.parse(args[1].body).id === 'slow') {
                window.waiting = true;
                await new Promise((resolve, reject) => args[1].signal.addEventListener('abort', () => {
                    window.cancelled = true;
                    reject(new DOMException('cancelled', 'AbortError'));
                }));
            }
            return send(...args);
        };""")
    try:
        page.goto(base)
        page.locator(".gah-sess-open").filter(has_text="Open slow").first.click()
        page.wait_for_function("window.waiting")
        page.locator(".gah-sess-open").filter(has_text="Open latest").first.click()
        page.locator("#scroll:visible").get_by_text("latest question", exact=True).last.wait_for()
        assert page.evaluate("window.cancelled")
        assert fe.sessions.current()["id"] == default
        assert not page.locator(".gah-session-loading").count()
    finally:
        page.close()


def test_composer_regains_focus_after_session_switch(output_app, browser):
    """#46: the footer is inert while a session loads, which drops the composer's focus."""
    fe, _, base = output_app
    for name in ("one", "two"):
        messages = [{"role": "user", "status": "done", "text": name + " question"}]
        assert fe.sessions.insert(name, title="Open " + name, messages=messages, state={}, updated=time.time())
    page = browser.new_page(viewport={"width": 1280, "height": 800})
    page.set_default_timeout(5000)

    def pick(name):
        page.locator(".gah-sess-open").filter(has_text="Open " + name).first.click()
        page.locator("#scroll:visible").get_by_text(name + " question", exact=True).last.wait_for()
        page.wait_for_function("!document.querySelector('.gah-session-loading')")

    try:
        page.goto(base)
        pick("one")
        page.wait_for_function("document.activeElement?.id === 'input'")
        page.keyboard.type("typed without clicking")
        assert page.locator("#input").input_value() == "typed without clicking"

        # An open dialog keeps the focus.
        page.evaluate("""() => {
            const box = document.createElement('div');
            box.id = 'x-dialog'; box.setAttribute('role', 'dialog');
            document.body.append(box);
        }""")
        pick("two")
        page.wait_for_timeout(200)
        assert page.evaluate("document.activeElement?.id") != "input"
    finally:
        page.close()


def test_history_stream_keeps_reader_position_and_live_navigation(output_app, browser):
    _, _, base = output_app
    page = browser.new_page(viewport={"width": 1100, "height": 560})
    page.set_default_timeout(5000)
    try:
        page.add_init_script("""
            window.EventSource = class extends EventSource {
                constructor(url) {
                    super(url);
                    window.stream = this;
                    this.addEventListener('snapshot', e => window.initial = JSON.parse(e.data), {once: true});
                }
            };
        """)
        page.goto(base)
        page.wait_for_function("window.initial && document.querySelector('.empty')")
        page.evaluate("""() => {
            const emit = (name, data) => stream.dispatchEvent(new MessageEvent(name, {data: JSON.stringify(data)}));
            const session_id = initial.session_id, messages = [];
            for (let i = 0; i < 20; i++) {
                messages.push({role: 'user', status: 'done', text: `Question ${i}`},
                              {role: 'assistant', status: 'done', text: 'Previous reply. '.repeat(30)});
            }
            messages.push({role: 'user', status: 'done', text: 'Latest'},
                          {role: 'assistant', status: 'running', text: '', run_id: 'live'});
            emit('snapshot', {...initial, _snapshot_id: 'history', messages, parallel_runs: true,
                running: true, run_id: 'live', runs: [{id: 'live', seq: 0, status: 'running', session_id}]});
            window.delta = (seq, text) => emit('run.event', {run_id: 'live', session_id, seq,
                name: 'assistant.delta', data: {turn: 1, part: 'reply', text}});
        }""")
        box = page.locator('#scroll')
        ticks = page.locator('.gah-msg-nav-node')
        pw.expect(ticks).to_have_count(21)
        page.wait_for_function('el => el.scrollTop > 400', arg=box.element_handle())
        top = box.evaluate('el => { el.scrollTop -= 300; return el.scrollTop; }')
        page.evaluate('() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))')
        # Catch up while the rail is closed, including a duplicate from replay.
        page.evaluate("() => { delta(1, 'First'); delta(1, 'duplicate'); delta(2, ' second'); }")
        pw.expect(box).to_contain_text('First second')
        ticks.last.hover()
        item = page.locator('.gah-msg-nav-item').last
        pw.expect(item).to_have_attribute('title', 'Latest\n\nFirst second')
        page.evaluate("() => delta(3, ' third')")
        pw.expect(item).to_have_attribute('title', 'Latest\n\nFirst second third')
        page.keyboard.press('Escape')
        page.evaluate("() => delta(4, ' more'.repeat(500) + ' end')")
        pw.expect(box).to_contain_text('more end')
        assert abs(box.evaluate('el => el.scrollTop') - top) <= 1
    finally:
        page.close()


@pytest.mark.parametrize("process", [False, True])
def test_history_pages_only_on_demand_and_keeps_position(conductor_app, browser, process):
    from urllib.parse import parse_qs, urlsplit

    fe, _, base = conductor_app
    messages = conductor_history(12)
    if not process:
        for n in range(0, len(messages), 2):
            messages[n] = {"role": "user", "status": "done", "text": f"question {n}"}
    fe.sessions.save(messages)
    fe.messages = messages
    page = browser.new_page(viewport={"width": 1100, "height": 560})
    page.set_default_timeout(5000)
    pages, errors = [], []
    page.on("pageerror", lambda err: errors.append(str(err)))

    def record(req):
        url = urlsplit(req.url)
        if url.path == "/api/messages":
            query = parse_qs(url.query)
            pages.append((int(query["start"][0]), int(query["end"][0])))

    page.on("request", record)
    try:
        page.goto(base)
        page.wait_for_selector("#scroll .msg")
        if process:
            open_process(page)
        box = page.locator("#gah-view-conductor" if process else "#scroll")
        row = ".gah-proc-run" if process else ".msg"
        rows = box.locator(row)
        button = box.locator(".gah-load-earlier")
        count = 6 if process else 12
        pw.expect(rows).to_have_count(count)
        pw.expect(button).to_contain_text("14")
        if process:
            pw.expect(rows.last.locator(".gah-proc-head")).to_contain_text("26")
        else:
            # Session stats must show full-session totals immediately, with no "load totals" button.
            pw.expect(page.locator(".gah-stats button")).to_have_count(0)
            pw.expect(page.locator(".gah-stats")).to_contain_text("13")
        assert pages == []
        # Track the first previously rendered row through an automatic prepend.
        page.wait_for_function("el => el.scrollTop > 96", arg=box.element_handle())
        before = box.evaluate("""(el, row) => {
            el.scrollTop = 48;
            return el.querySelector(row).getBoundingClientRect().top;
        }""", row)
        pw.expect(rows).to_have_count(count * 2)
        after = rows.nth(count).evaluate("el => el.getBoundingClientRect().top")
        assert abs(after - before) <= 2, (before, after)
        assert pages == [(2, 14)]
        # A live append must not evict the first rows or shift the reader's position.
        appended = messages + [{"role": "user", "status": "done", "text": "one more"},
                               {"role": "assistant", "status": "done", "text": "new reply",
                                "turns": [{"turn": 1, "status": "done", "reply": "new reply", "tools": []}]}]
        fe.sessions.save(appended)
        fe.messages = appended
        fe.broadcast("snapshot", fe.snapshot())
        pw.expect(rows).to_have_count(13 if process else 26)
        top = rows.nth(count).evaluate("el => el.getBoundingClientRect().top")
        assert abs(top - after) <= 2, (after, top)
        assert pages == [(2, 14)]
        # Activate without scrolling to exercise the keyboard/button path independently.
        button.evaluate("el => el.click()")
        pw.expect(rows).to_have_count(14 if process else 28)
        pw.expect(button).to_have_count(0)
        if not process:
            pw.expect(page.locator(".gah-stats")).to_contain_text("14")
            pw.expect(page.locator(".gah-stats button")).to_have_count(0)
        assert pages == [(2, 14), (0, 2)]
        assert not errors, errors
    finally:
        page.close()


@pytest.mark.parametrize("process", [False, True])
def test_history_window_unmounts_and_returns_to_latest(conductor_app, browser, process):
    fe, _, base = conductor_app
    messages = conductor_history(35)  # six pages, three times the initial window's capacity after one prepend
    if not process:
        for n in range(0, len(messages), 2):
            messages[n] = {"role": "user", "status": "done", "text": f"question {n}"}
    fe.sessions.save(messages)
    fe.messages = messages
    page = browser.new_page(viewport={"width": 1100, "height": 560})
    page.set_default_timeout(5000)
    errors = []
    page.on("pageerror", lambda err: errors.append(str(err)))
    try:
        page.goto(base)
        page.wait_for_selector("#scroll .msg")
        if process:
            open_process(page)
        box = page.locator("#gah-view-conductor" if process else "#scroll")
        rows = box.locator(".gah-history-row")
        pw.expect(rows).to_have_count(12)
        pw.expect(rows.first).to_have_attribute("data-message-index", "60")
        for start in range(48, -1, -12):
            box.evaluate("el => el.scrollTop = 32")
            pw.expect(rows.first).to_have_attribute("data-message-index", str(start))
            pw.expect(rows).to_have_count(min(36, len(messages) - start))
            # Wait for the prepend to restore the previously visible row before scrolling again.
            page.wait_for_function("el => el.scrollTop > 96", arg=box.element_handle())
        pw.expect(box.locator(".gah-load-earlier")).to_have_count(0)
        pw.expect(box.locator('[data-message-index="71"]')).to_have_count(0)
        # Switching tabs must preserve this view's window and reading position.
        position = box.evaluate("el => el.scrollTop")
        first_index = rows.first.get_attribute("data-message-index")
        page.locator("#gah-view-tab-chat" if process else "#gah-view-tab-conductor").click()
        other = page.locator("#scroll" if process else "#gah-view-conductor")
        pw.expect(other).to_be_visible()
        other.evaluate("el => el.scrollTop = el.scrollHeight")
        page.locator("#gah-view-tab-conductor" if process else "#gah-view-tab-chat").click()
        pw.expect(box).to_be_visible()
        page.wait_for_function("({el, top}) => Math.abs(el.scrollTop - top) < 2",
                               arg={"el": box.element_handle(), "top": position})
        pw.expect(rows.first).to_have_attribute("data-message-index", first_index)
        box.evaluate("el => el.scrollTop = el.scrollHeight")
        pw.expect(rows.last).to_have_attribute("data-message-index", "71")
        pw.expect(rows.last).to_be_in_viewport()
        pw.expect(rows).to_have_count(36)
        pw.expect(box.locator('[data-message-index="0"]')).to_have_count(0)
        if process:
            pw.expect(rows.last.locator(".gah-proc-head")).to_contain_text("36")
        else:
            page.locator(".gah-msg-nav-node").nth(3).evaluate("el => el.click()")
            target = box.locator('[data-message-index="6"]')
            pw.expect(target).to_contain_text("question 6")
            pw.expect(target).to_be_in_viewport()
            pw.expect(rows).to_have_count(36)
        assert not errors, errors
    finally:
        page.close()


def test_conductor_process_shows_last_run_after_switching_view(conductor_app, browser):
    fe, _, base = conductor_app
    fe.messages = conductor_history()
    page = browser.new_page(locale="zh-CN", viewport={"width": 1280, "height": 720})
    errors = []
    page.on("pageerror", lambda err: errors.append(str(err)))
    page.goto(base)
    page.wait_for_selector(".msg")
    open_process(page)
    last = page.locator(".gah-proc-run").last
    pw.expect(last.locator(".step > summary").last).to_contain_text("LAST STEP")
    page.wait_for_timeout(300)
    box = page.evaluate("""() => {
        const v = document.getElementById('gah-view-conductor');
        const runs = v.querySelectorAll('.gah-proc-run');
        const r = runs[runs.length - 1].getBoundingClientRect(), vr = v.getBoundingClientRect();
        const c = document.querySelector('.composer');
        return {bottom: r.bottom, view: vr.bottom, composer: c ? c.getBoundingClientRect().top : vr.bottom,
                gap: v.scrollHeight - v.scrollTop - v.clientHeight};
    }""")
    # The newest run must be scrolled fully into view (not hidden below the fold or under the composer).
    assert box["gap"] <= 2, box
    assert box["bottom"] <= min(box["view"], box["composer"]) + 1, box
    assert not errors, errors
    page.close()


def ask_history(answered):
    ask = {"id": "1.0", "name": "ask_user", "status": "done", "ok": True, "seconds": 0.1,
           "args": {"question": "QUESTION-14", "candidates": ["yes", "no"]}, "data": "waiting"}
    messages = [
        {"role": "user", "status": "done", "text": "start"},
        {"role": "assistant", "status": "done", "text": "", "turns": [
            {"turn": 1, "summary": "ask", "status": "done", "reply": "", "tools": [ask]},
            # Autopilot kept going after the question: ask_user is no longer the last turn.
            {"turn": 2, "summary": "more", "status": "done", "reply": "AFTER-ASK", "tools": []}]},
    ]
    if answered:
        messages += [
            {"role": "user", "status": "done", "source": "conductor", "text": "[Conductor] Delegated task(s) finished:\n- t1 \u00b7 job \u00b7 done\n0 task(s) still running.",
             "metadata": {"conductor": {"kind": "wake", "tasks": [{"id": "t1", "title": "job", "status": "done"}], "running": 0}}},
            {"role": "assistant", "status": "done", "text": "woke", "turns": [
                {"turn": 1, "summary": "woke", "status": "done", "reply": "WOKE", "tools": []}]},
            {"role": "user", "status": "done", "text": "ANSWER-14"},
            {"role": "assistant", "status": "done", "text": "thanks", "turns": [
                {"turn": 1, "summary": "thanks", "status": "done", "reply": "THANKS", "tools": []}]},
        ]
    return messages


@pytest.mark.parametrize("answered", [False, True])
def test_conductor_ask_user_stays_in_chat(conductor_app, browser, answered):
    """Issue #14: a conductor ask_user that is not the final turn still shows in the chat."""
    fe, _, base = conductor_app
    fe.messages = ask_history(answered)
    page = browser.new_page(locale="zh-CN", viewport={"width": 1280, "height": 900})
    errors = []
    page.on("pageerror", lambda err: errors.append(str(err)))
    page.goto(base)
    page.wait_for_selector(".msg")
    asks = page.locator("#scroll .tool.ask-user:visible")
    pw.expect(asks).to_have_count(1)
    ask = asks.first
    pw.expect(ask.locator(".ask-question")).to_contain_text("QUESTION-14") if not answered else None
    status = ask.locator("summary .tst")
    if answered:
        pw.expect(status).to_have_text("\u5df2\u56de\u7b54")
        assert "answered" in ask.get_attribute("class")
        assert not ask.evaluate("d => d.open")
        assert "QUESTION-14" in ask.locator("summary .targ").inner_text()
        ask.locator("summary").click()
        assert ask.locator(".ask-candidate").first.is_disabled()
    else:
        pw.expect(status).to_have_text("\u7b49\u5f85\u56de\u590d")
        assert ask.evaluate("d => d.open")
        assert ask.locator(".ask-candidate").first.is_enabled()
    assert not errors, errors
    page.close()


def test_conductor_process_shows_event_notifications(conductor_app, browser):
    fe, _, base = conductor_app
    fe.messages = conductor_history(2)
    page = browser.new_page(locale="zh-CN", viewport={"width": 1280, "height": 900})
    page.goto(base)
    page.wait_for_selector(".msg")
    open_process(page)
    pw.expect(page.locator(".gah-proc-run")).to_have_count(3)
    events = page.locator("#gah-view-conductor .gah-proc-event")
    pw.expect(events).to_have_count(3)
    assert "job 0" in events.nth(0).inner_text()
    assert "repo issue watch" in events.nth(2).inner_text()
    # Each notification sits right before the run it woke up.
    order = page.evaluate("""() => [...document.querySelectorAll('#gah-view-conductor .gah-proc-event, #gah-view-conductor .gah-proc-run')]
        .map(e => e.classList.contains('gah-proc-event') ? 'E' : 'R').join('')""")
    assert order == "ERERER", order
    ev = events.nth(2)
    ev.locator("summary").click()
    assert "triage it" in ev.inner_text()
    page.close()


def test_message_nav_shows_scrollbar_and_loads_outlines_lazily_on_scroll_up(output_app, browser):
    from urllib.parse import parse_qs, urlsplit

    fe, _, base = output_app
    messages = []
    for i in range(60):
        messages.append({"role": "user", "status": "done", "text": f"question {i}"})
        messages.append({"role": "assistant", "status": "done", "text": f"answer {i}",
                         "turns": [{"turn": 1, "status": "done", "reply": f"answer {i}", "tools": []}]})
    fe.sessions.save(messages)
    fe.messages = messages
    page = browser.new_page(locale="zh-CN", viewport={"width": 1280, "height": 720})
    page.set_default_timeout(5000)
    outline_reqs, errors = [], []
    page.on("pageerror", lambda err: errors.append(str(err)))

    def record(req):
        url = urlsplit(req.url)
        if url.path == "/api/messages":
            q = parse_qs(url.query)
            if q.get("outlines") == ["1"]:
                outline_reqs.append((int(q["start"][0]), int(q["end"][0])))

    page.on("request", record)
    try:
        page.goto(base)
        page.wait_for_selector("#scroll .msg")
        # Hovering opens the panel without fetching the whole history upfront.
        page.locator(".gah-msg-nav-node").last.hover()
        panel = page.locator(".gah-msg-nav-panel")
        pw.expect(panel).to_be_visible()
        items = panel.locator(".gah-msg-nav-item")
        pw.expect(items).to_have_count(6)
        pw.expect(panel.locator(".gah-msg-nav-more")).to_be_visible()
        assert outline_reqs == []
        # Panel scrollbar must not be hidden.
        assert panel.evaluate("el => getComputedStyle(el).scrollbarWidth") != "none"

        # Wheeling up at the top loads one page (40 messages = 20 questions), not all 60.
        panel.dispatch_event("wheel", {"deltaY": -120})
        pw.expect(items).to_have_count(26)
        assert outline_reqs == [(68, 108)]
        metrics = panel.evaluate("el => ({sh: el.scrollHeight, ch: el.clientHeight, st: el.scrollTop})")
        assert metrics["sh"] > metrics["ch"], metrics
        assert metrics["st"] > 0, metrics

        # Scrolling up near the top loads the next page and keeps scroll position anchored.
        panel.evaluate("el => { el.scrollTop = 10; }")
        pw.expect(items).to_have_count(46)
        assert outline_reqs == [(68, 108), (28, 68)]
        assert panel.evaluate("el => el.scrollTop") > 100

        # Clicking the top button loads the final remaining page and hides the button.
        panel.locator(".gah-msg-nav-more").evaluate("el => el.click()")
        pw.expect(items).to_have_count(60)
        pw.expect(panel.locator(".gah-msg-nav-more")).to_have_count(0)
        assert outline_reqs == [(68, 108), (28, 68), (0, 28)]
        assert not errors, errors
    finally:
        page.close()


@pytest.mark.parametrize("width", [390, 360])
def test_mobile_acp_composer_controls_do_not_overlap_send_button(output_app, browser, width):
    fe, _, base = output_app
    models_dir = PLUGINS / "web-models"
    acp_dir = PLUGINS / "acp-agents"
    fe.web.register("web-models", script=models_dir / "client.js", style=models_dir / "client.css", order=30)
    fe.web.register(
        "acp-agents",
        script=acp_dir / "client.js",
        style=acp_dir / "client.css",
        order=35,
        routes={
            ("GET", "agents"): lambda req: (200, {
                "items": [{"id": "agy", "name": "Antigravity", "available": True}],
                "default": "agy",
            }),
            ("GET", "direct"): lambda req: (200, {
                "agent": "agy", "enabled": True, "model": "gemini-4-neon", "effort": "high",
            }),
            ("GET", "options"): lambda req: (200, {
                "model": {
                    "id": "model", "current": "gemini-4-neon",
                    "options": [{"value": "gemini-4-neon", "name": "Gemini 4 Neon"}],
                },
                "effort": {
                    "id": "effort", "current": "high",
                    "options": [{"value": "high", "name": "High"}, {"value": "xhigh", "name": "Extra High"}],
                },
            }),
        },
    )
    page = browser.new_page(locale="zh-CN", viewport={"width": width, "height": 844})
    errors = []
    page.on("pageerror", lambda err: errors.append(str(err)))
    try:
        page.goto(base)
        controls = page.locator(".acp-controls")
        pw.expect(controls).to_be_visible()
        pw.expect(controls.locator("select")).to_have_count(3)
        pw.expect(controls.locator("button.acp-refresh")).to_be_visible()

        box = page.evaluate("""() => {
            const form = document.getElementById('form').getBoundingClientRect();
            const send = document.getElementById('send').getBoundingClientRect();
            const ctrl = document.querySelector('.acp-controls');
            const cr = ctrl.getBoundingClientRect();
            const wrap = ctrl.closest('[data-gah-plugin="web-models"]').getBoundingClientRect();
            return {
                formRight: form.right, sendLeft: send.left, sendRight: send.right,
                ctrlRight: cr.right, wrapRight: wrap.right,
                scrollW: ctrl.scrollWidth, clientW: ctrl.clientWidth,
                pageOverflow: document.documentElement.scrollWidth - window.innerWidth,
            };
        }""")
        assert box["ctrlRight"] <= box["sendLeft"] + 0.5, box
        assert box["wrapRight"] <= box["sendLeft"] + 0.5, box
        assert box["sendRight"] <= box["formRight"] + 0.5, box
        assert box["pageOverflow"] <= 0, box
        # Scrolling the controls strip horizontally reaches the refresh button at the tail.
        assert box["scrollW"] > box["clientW"], box
        scrolled = page.evaluate("""() => {
            const ctrl = document.querySelector('.acp-controls');
            ctrl.scrollLeft = ctrl.scrollWidth;
            const cr = ctrl.getBoundingClientRect();
            const btn = ctrl.querySelector('.acp-refresh').getBoundingClientRect();
            return { scrollLeft: ctrl.scrollLeft, btnRight: btn.right, ctrlRight: cr.right };
        }""")
        assert scrolled["scrollLeft"] > 0 and scrolled["btnRight"] <= scrolled["ctrlRight"] + 1, scrolled
        assert not errors, errors
    finally:
        page.close()


def test_swarm_hidden_tail_auto_backfills_and_stays_visible(output_app, browser):
    from urllib.parse import parse_qs, urlsplit

    fe, _, base = output_app
    sid = fe.sessions.current(light=True)["id"]

    def swarm_snapshot(data, nxt):
        data["swarm"] = {"enabled": [sid]}
        return nxt(data)

    off_hook = fe.ctx.on("web.snapshot", swarm_snapshot)

    def silent_wake(n):
        return [
            {"role": "user", "status": "done", "source": "swarm",
             "text": f"[Swarm] 1 new message(s)\n#1 From worker: step {n}\nHandle this update now."},
            {"role": "assistant", "status": "done", "text": f"internal note {n}", "turns": [
                {"turn": 1, "status": "done", "reply": f"internal note {n}", "tools": [
                    {"id": f"{n}.0", "name": "swarm_send", "args": {"to": "worker", "text": "go"},
                     "status": "done", "ok": True, "data": "ok"}]}]},
        ]

    def report_turn(n, text):
        return [
            {"role": "user", "status": "done", "source": "swarm",
             "text": f"[Swarm] 1 new message(s)\n#2 From worker: milestone {n}\nHandle this update now."},
            {"role": "assistant", "status": "done", "text": text, "turns": [
                {"turn": 1, "status": "done", "reply": "", "tools": [
                    {"id": f"r{n}.0", "name": "swarm_report", "args": {"text": text},
                     "status": "done", "ok": True, "data": "sent"}]}]},
        ]

    messages = [
        {"role": "user", "status": "done", "text": "Initial goal"},
        {"role": "assistant", "status": "done", "text": "Starting now", "turns": [
            {"turn": 1, "status": "done", "reply": "Starting now", "tools": []}]},
    ]
    for i in range(25):  # 50 hidden messages between initial goal and latest report
        messages.extend(silent_wake(i))
    messages.append({"role": "user", "status": "done", "text": "How is progress?"})
    messages.append({"role": "assistant", "status": "done", "text": "Latest visible report", "turns": [
        {"turn": 1, "status": "done", "reply": "", "tools": [
            {"id": "rep.0", "name": "swarm_report", "args": {"text": "Latest visible report"},
             "status": "done", "ok": True, "data": "sent"}]}]})
    for i in range(43):  # 86 hidden messages (> WINDOW=36) at the tail
        messages.extend(silent_wake(100 + i))

    fe.sessions.save(messages)
    fe.messages = messages
    page = browser.new_page(locale="zh-CN", viewport={"width": 1100, "height": 640})
    page.set_default_timeout(8000)
    reqs, errors = [], []
    page.on("pageerror", lambda err: errors.append(str(err)))
    page.on("request", lambda r: reqs.append((int(parse_qs(urlsplit(r.url).query)["start"][0]),
                                              int(parse_qs(urlsplit(r.url).query)["end"][0])))
            if urlsplit(r.url).path == "/api/messages" else None)
    try:
        # Opening a Swarm boss chat whose tail is all hidden must auto-backfill instead of showing a blank screen.
        page.goto(base)
        msgs = page.locator("#scroll .msg")
        pw.expect(msgs).to_have_count(2)
        pw.expect(msgs.nth(0)).to_contain_text("How is progress?")
        pw.expect(msgs.nth(1)).to_contain_text("Latest visible report")
        pw.expect(msgs.nth(1)).to_be_in_viewport()
        # Exponential step growth finds the visible turn past 86 hidden messages in at most 2 fetches.
        assert 1 <= len(reqs) <= 3, reqs
        # Hidden messages past the last visible turn must not create phantom bottom spacer height.
        spacers = page.evaluate("""() => [...document.querySelectorAll('#thread .gah-history-spacer')]
            .map(el => parseFloat(el.style.height || '0'))""")
        assert spacers == [0, 0], spacers

        # Appending more silent background wake-ups live must keep the latest visible report on screen.
        messages = messages + silent_wake(200) + silent_wake(201)
        fe.sessions.save(messages)
        fe.messages = messages
        fe.broadcast("snapshot", fe.snapshot())
        pw.expect(msgs).to_have_count(2)
        pw.expect(msgs.nth(1)).to_contain_text("Latest visible report")
        pw.expect(msgs.nth(1)).to_be_in_viewport()

        # One click on "Show earlier" skips all 50 hidden messages in between and reveals the initial goal.
        btn = page.locator("#scroll .gah-load-earlier")
        pw.expect(btn).to_be_visible()
        btn.evaluate("el => el.click()")
        pw.expect(msgs).to_have_count(4)
        pw.expect(msgs.nth(0)).to_contain_text("Initial goal")
        pw.expect(msgs.nth(1)).to_contain_text("Starting now")
        pw.expect(btn).to_have_count(0)

        # A subsequent live visible swarm_report renders immediately alongside the existing conversation.
        messages = messages + report_turn(300, "Brand new report")
        fe.sessions.save(messages)
        fe.messages = messages
        fe.broadcast("snapshot", fe.snapshot())
        pw.expect(msgs).to_have_count(5)
        pw.expect(msgs.last).to_contain_text("Brand new report")
        assert not errors, errors
    finally:
        page.close()
        off_hook()


def test_acp_agy_message_and_session_stats_render_accurately(output_app, browser):
    fe, _, base = output_app
    fe.messages = [
        {"role": "user", "status": "done", "text": "legacy acp run"},
        {
            "role": "assistant", "status": "done", "model": "acp:agy:gemini-4-neon", "text": "",
            "turns": [
                {"turn": 1, "status": "done", "reply": "", "tools": [
                    {"id": "acp:1", "name": "cmd", "status": "done", "ok": True, "seconds": 233.7},
                ]},
                {"turn": 2, "status": "done", "reply": "legacy done", "tools": [],
                 "llm": {"seconds": 562.734, "ttft": 7.516},
                 "usage": {"calls": None, "input": 179978, "output": 25890, "cache_read": 2502631, "cache_write": 0}},
            ],
        },
        {"role": "user", "status": "done", "text": "new acp run"},
        {
            "role": "assistant", "status": "done", "model": "acp:agy:gemini-4-neon", "text": "",
            "usage": {"calls": 2, "input": 2682609, "output": 25890, "cache_read": 2502631, "cache_write": 0},
            "turns": [
                {"turn": 1, "status": "done", "reply": "", "llm": {"seconds": 300.0, "ttft": 7.516}, "tools": [
                    {"id": "acp:2", "name": "cmd", "status": "done", "ok": True, "seconds": 233.7},
                ]},
                {"turn": 2, "status": "done", "reply": "new done", "llm": {"seconds": 29.034, "ttft": 2.5}, "tools": []},
            ],
        },
        {"role": "user", "status": "done", "text": "native run"},
        {
            "role": "assistant", "status": "done", "model": "claude-sonnet", "text": "",
            "turns": [
                {"turn": 1, "status": "done", "reply": "native done", "tools": [],
                 "llm": {"seconds": 12.0, "ttft": 2.0},
                 "usage": {"input": 1000, "output": 500, "cache_read": 800, "cache_write": 0}},
            ],
        },
    ]
    page = browser.new_page(locale="zh-CN")
    errors = []
    page.on("pageerror", lambda err: errors.append(str(err)))
    try:
        page.goto(base)
        bars = page.locator(".msg.assistant .usage.stats")
        pw.expect(bars).to_have_count(3)

        legacy_text = bars.nth(0).inner_text()
        assert "9m23s" in legacy_text and "13m16s" not in legacy_text, legacy_text
        assert "7.52s" in legacy_text, legacy_text
        assert "2.7M" in legacy_text and "2.5M" in legacy_text and "26k" in legacy_text, legacy_text
        assert "93%" in legacy_text and "1391%" not in legacy_text, legacy_text
        assert "tok/s" not in legacy_text, legacy_text

        new_text = bars.nth(1).inner_text()
        assert "9m23s" in new_text, new_text
        assert "7.52s" in new_text, new_text
        assert "2.7M" in new_text and "2.5M" in new_text and "26k" in new_text, new_text
        assert "93%" in new_text, new_text
        assert "tok/s" not in new_text, new_text
        # New ACP replies report run totals only, never attaching all tokens to the last step header.
        pw.expect(page.locator(".msg.assistant").nth(1).locator(".final-step-label .tok")).to_have_count(0)

        native_text = bars.nth(2).inner_text()
        assert "50.0 tok/s" in native_text and "80%" in native_text, native_text

        session_text = page.locator(".gah-stats").inner_text()
        assert "缓存命中 93%" in session_text and "1391%" not in session_text, session_text
        assert not errors, errors
    finally:
        page.close()


def test_swarm_sidebar_switch_reconnect_and_odd_tail_backfill(output_app, browser):
    """Switching via web-sessions (beginSessionSwitch -> setState -> endSwitch), non-reusable
    reconnect snapshots, and odd-tail assistant boundaries must never strand a Swarm boss chat blank."""
    from urllib.parse import parse_qs, urlsplit

    fe, _, base = output_app
    first_sid = fe.sessions.current(light=True)["id"]
    fe.sessions.save([
        {"role": "user", "status": "done", "text": "Plain chat hello"},
        {"role": "assistant", "status": "done", "text": "Plain chat reply", "turns": [
            {"turn": 1, "status": "done", "reply": "Plain chat reply", "tools": []}]},
    ])

    def silent_wake(n):
        return [
            {"role": "user", "status": "done", "source": "swarm",
             "text": f"[Swarm] 1 new message(s)\n#1 From worker: step {n}\nHandle this update now."},
            {"role": "assistant", "status": "done", "text": f"internal note {n}", "turns": [
                {"turn": 1, "status": "done", "reply": f"internal note {n}", "tools": [
                    {"id": f"{n}.0", "name": "swarm_send", "args": {"to": "worker", "text": "go"},
                     "status": "done", "ok": True, "data": "ok"}]}]},
        ]

    # Create a second session (Swarm boss) with an odd message count at the tail so the tail
    # starts on a silent background assistant reply whose [Swarm] wake user sits at low - 1.
    swarm_row = fe.sessions.change("new", title="Swarm Boss Chat")
    swarm_sid = swarm_row["id"]
    swarm_msgs = [
        {"role": "user", "status": "done", "text": "Boss goal"},
        {"role": "assistant", "status": "done", "text": "Visible milestone report", "turns": [
            {"turn": 1, "status": "done", "reply": "", "tools": [
                {"id": "rep.0", "name": "swarm_report", "args": {"text": "Visible milestone report"},
                 "status": "done", "ok": True, "data": "sent"}]}]},
        # Extra visible user message makes total count odd (2 + 1 + 40 = 43 -> tail starts at 31, an assistant msg).
        {"role": "user", "status": "done", "text": "Keep going"},
    ]
    for i in range(20):
        swarm_msgs.extend(silent_wake(i))
    fe.sessions.save(swarm_msgs)

    # Start on the plain session so the test must actually switch via the sidebar (web-sessions).
    fe.sessions.change("select", first_sid)
    fe.messages = fe.sessions.get(first_sid)["messages"]

    def swarm_snapshot(data, nxt):
        data["swarm"] = {"enabled": [swarm_sid]}
        return nxt(data)

    off_hook = fe.ctx.on("web.snapshot", swarm_snapshot)
    page = browser.new_page(locale="zh-CN", viewport={"width": 1100, "height": 640})
    page.set_default_timeout(8000)
    reqs, errors = [], []
    page.on("pageerror", lambda err: errors.append(str(err)))
    page.on("request", lambda r: reqs.append((int(parse_qs(urlsplit(r.url).query)["start"][0]),
                                              int(parse_qs(urlsplit(r.url).query)["end"][0])))
            if urlsplit(r.url).path == "/api/messages" else None)
    try:
        page.goto(base)
        msgs = page.locator("#scroll .msg")
        pw.expect(msgs).to_have_count(2)
        pw.expect(msgs.nth(0)).to_contain_text("Plain chat hello")

        # Click the Swarm boss session in the sidebar (exercises beginSessionSwitch -> setState -> endSwitch).
        reqs.clear()
        page.locator(".gah-sess-open", has_text="Swarm Boss Chat").click()
        # Must NOT stay blank with only "显示更早的 12 条消息", and must NOT leak the odd-boundary internal note.
        pw.expect(msgs).to_have_count(3)
        pw.expect(msgs.nth(0)).to_contain_text("Boss goal")
        pw.expect(msgs.nth(1)).to_contain_text("Visible milestone report")
        pw.expect(msgs.nth(2)).to_contain_text("Keep going")
        assert "internal note" not in page.locator("#thread").inner_text()

        # Simulate a non-reusable reconnect snapshot after 20+ new silent wake-up turns arrive while away.
        reqs.clear()
        for i in range(20, 40):
            swarm_msgs.extend(silent_wake(i))
        fe.sessions.save(swarm_msgs)
        fe.messages = swarm_msgs
        fe.broadcast("snapshot", fe.snapshot())
        pw.expect(msgs).to_have_count(3)
        pw.expect(msgs.nth(1)).to_contain_text("Visible milestone report")
        pw.expect(msgs.nth(2)).to_contain_text("Keep going")
        # Exponential backfill from the new tail must not degenerate into a many-page hole waterfall.
        assert 1 <= len(reqs) <= 4, reqs
        assert not errors, errors
    finally:
        page.close()
        off_hook()


@pytest.mark.parametrize("width", [393, 340, 1280])
def test_mobile_step_rows_use_two_lines(output_app, browser, width):
    fe, _, base = output_app
    phone = width <= 760
    usage = {"input": 128345, "cache_read": 103700, "cache_write": 16000, "output": 1100}
    turns = [{"turn": n, "summary": f"Step {n} checks the narrow layout and keeps a long readable title", "status": "done",
              "reply": "ok", "usage": usage, "tools": [
                  {"id": f"{n}.{i}", "name": "code_run", "args": {}, "data": "ok", "status": "done", "ok": True, "seconds": 0.1}
                  for i in range(3)]} for n in range(1, 25)]
    turns.append({"turn": 25, "summary": "Final answer", "status": "done", "reply": BODY, "tools": [], "usage": usage})
    fe.messages = [{"role": "user", "status": "done", "text": "go"},
                   {"role": "assistant", "status": "done", "text": "", "turns": turns}]
    page = browser.new_page(locale="zh-CN", viewport={"width": width, "height": 852})
    try:
        page.goto(base)
        page.locator(".steps > summary").first.click()
        row = page.locator(".step > summary").first
        pw.expect(row).to_be_visible()
        box = row.evaluate("""e => {
            const r = s => { const b = e.querySelector(s).getBoundingClientRect();
                return {left: b.left, right: b.right, top: b.top, bottom: b.bottom, width: b.width, mid: b.top + b.height / 2}; };
            const own = e.getBoundingClientRect();
            return {row: {right: own.right, width: own.width}, no: r('.no'), ttl: r('.ttl'), cnt: r('.cnt'), tok: r('.tok'), chev: r('.chev')};
        }""")
        assert abs(box["no"]["mid"] - box["ttl"]["mid"]) <= 4, box
        assert abs(box["chev"]["mid"] - box["ttl"]["mid"]) <= 4, box
        assert box["tok"]["right"] <= box["row"]["right"] + 1, box
        if phone:
            # The title owns the first line; tool count and usage share the second.
            assert box["ttl"]["width"] >= box["row"]["width"] * 0.6, box
            assert box["cnt"]["top"] >= box["ttl"]["bottom"] - 1, box
            assert abs(box["cnt"]["mid"] - box["tok"]["mid"]) <= 3, box
            # The second line starts under the title, whatever the step number's width.
            for n in (0, 11):
                lefts = page.locator(".step > summary").nth(n).evaluate(
                    "e => ['.ttl', '.cnt'].map(s => e.querySelector(s).getBoundingClientRect().left)")
                assert abs(lefts[0] - lefts[1]) <= 1, (n, lefts)
            final = page.locator(".final-step-label").evaluate(
                "e => ['.ttl', '.tok'].map(s => e.querySelector(s).getBoundingClientRect().left)")
            assert abs(final[0] - final[1]) <= 1, final
        else:
            assert abs(box["tok"]["mid"] - box["ttl"]["mid"]) <= 4, box
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
        page.locator("#thread").evaluate("e => { for (let n = e; n; n = n.parentElement) n.scrollTop = 0; }")
        down = page.locator(".gah-to-bottom")
        pw.expect(down).to_be_visible()
        spot = down.bounding_box()
        if phone:
            assert width - 20 <= spot["x"] + spot["width"] <= width, spot
        target = os.environ.get("GAH_OUTPUT_ARTIFACTS")
        if target:
            Path(target).mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(Path(target) / f"step-rows-{width}.png"))
            down.click()
            page.wait_for_timeout(900)
            page.screenshot(path=str(Path(target) / f"step-rows-{width}-end.png"))
    finally:
        page.close()


def _live_message(status, *replies):
    return [
        {"role": "user", "status": "done", "text": "question"},
        {"role": "assistant", "status": status, "text": "", "turns": [
            {"turn": i, "summary": "", "status": "done", "reply": reply, "tools": []}
            for i, reply in enumerate(replies, 1)]},
    ]


@pytest.mark.parametrize("status", ["done", "running"])
def test_live_standby_keeps_last_answer_open(output_app, browser, status):
    fe, _, base = output_app
    answer = "First line of the full answer.\n\nSecond line of the full answer."
    fe.messages = _live_message(status, "An older answer, long enough.", answer, "我在听。", "继续观察。", "Standing by.")
    page = browser.new_page()
    try:
        page.goto(base)
        kept = page.locator("details.kept-reply")
        pw.expect(kept).to_have_count(1)
        pw.expect(kept.get_by_text("Second line of the full answer.")).to_be_visible()
        kept.locator("summary").click()
        pw.expect(kept.get_by_text("Second line of the full answer.")).to_be_hidden()
    finally:
        page.close()


@pytest.mark.parametrize("replies", [
    ("The previous answer, long enough.", "A new answer replaces the previous one."),
    ("我在听。", "继续观察。"),
])
def test_live_keeps_nothing_without_a_hidden_answer(output_app, browser, replies):
    fe, _, base = output_app
    fe.messages = _live_message("done", *replies)
    page = browser.new_page()
    try:
        page.goto(base)
        pw.expect(page.locator(".final-step-label")).to_be_visible()
        pw.expect(page.locator("details.kept-reply")).to_have_count(0)
    finally:
        page.close()
