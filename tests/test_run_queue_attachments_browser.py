"""Real-browser regression for #15: a message with files sent while a task runs is queued.

Mounts ui-web with a blocking fake agent and the real run-queue backend (fake `runs`
reports the session busy while the agent runs). No live model or fixed port is used.
"""
import importlib.util
import struct
import threading
import zlib

import pytest

pw = pytest.importorskip("playwright.sync_api")

from ga_harness.sessions import Sessions
from tests.test_global_manager_browser import PLUGINS, _launch_browser, _mount_with


def png(width, height, rgb):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xffffffff)
    raw = b"".join(b"\x00" + bytes(rgb) * width for _ in range(height))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


class BlockingAgent:
    def __init__(self, ctx):
        self.ctx = ctx
        self.calls = []
        self.busy = threading.Event()
        self.release = threading.Event()

    def run(self, task, timeout=None):
        self.calls.append(task)
        self.busy.set()
        try:
            self.ctx.emit("turn.start", {"turn": 1})
            self.release.wait(15)
            self.ctx.emit("assistant.text", {"turn": 1, "summary": "", "reply": f"done:{task}"})
            return f"done:{task}"
        finally:
            self.busy.clear()

    def abort(self):
        self.release.set()


class FakeRuns:
    def __init__(self, agent):
        self.agent = agent

    def active_for(self, sid):
        return {"id": "run-1", "session_id": sid} if self.agent.busy.is_set() else None

    def push(self, *args):
        return False

    def register_worker_plugin(self, name):
        return lambda: None


class QueueCtx:
    """Proxy ctx so the real run-queue plugin sees a busy `runs` and the test Sessions."""

    def __init__(self, ctx, extra):
        self.ctx, self.extra, self.provided, self.disposers = ctx, extra, {}, []
        self.scope = self

    def add(self, disposer):
        self.disposers.append(disposer)

    def get(self, name, *default):
        if name in self.extra:
            return self.extra[name]
        return self.ctx.get(name, *default)

    def provide(self, name, value):
        self.provided[name] = value

    def on(self, name, fn):
        off = self.ctx.on(name, fn)
        if callable(off):
            self.disposers.append(off)

    def dispose(self):
        for off in reversed(self.disposers):
            try:
                (off.dispose if hasattr(off, "dispose") else off)()
            except Exception:
                pass


@pytest.fixture
def queue_app(tmp_path, monkeypatch):
    monkeypatch.setenv("GAH_HOME", str(tmp_path / "home"))
    rt = _mount_with(tmp_path, BlockingAgent, "ui-web", {"port": 0, "open_browser": False, "log": lambda *a: None})
    fe, agent = rt.ctx.get("frontend"), rt.ctx.get("agent")
    sessions = Sessions(agent, tmp_path / "sessions.db")
    fe.sessions = sessions
    spec = importlib.util.spec_from_file_location("rq_main_issue15", PLUGINS / "run-queue" / "main.py")
    rq = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rq)
    qctx = QueueCtx(rt.ctx, {"runs": FakeRuns(agent), "sessions": sessions, "web.host": fe.web})
    rq.apply(qctx, {})
    offs = fe._subscribe()
    base = fe.start()
    try:
        yield fe, agent, base, qctx, tmp_path
    finally:
        agent.abort()
        for off in offs:
            off()
        qctx.dispose()
        rt.dispose()
        sessions.close()


def test_running_task_queues_message_with_image(queue_app):
    fe, agent, base, qctx, tmp_path = queue_app
    image = tmp_path / "red.png"
    image.write_bytes(png(8, 8, (255, 0, 0)))
    with pw.sync_playwright() as p:
        browser = _launch_browser(p)
        context = browser.new_context(locale="zh-CN")
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.add_init_script("localStorage.setItem('gah-lang', 'zh');")
        try:
            page.goto(base, wait_until="domcontentloaded")
            # The composer mounts before the initial snapshot. Wait for the active
            # session so the first draft isn't written under the empty session id.
            page.locator(".gah-chat-head .session-title").wait_for(state="attached", timeout=10000)
            send = page.locator("#send")
            page.locator("#input").fill("hold")
            send.click()
            assert agent.busy.wait(5)
            page.wait_for_function("() => document.body.innerText.includes('hold')")

            page.locator("input[type=file]").first.set_input_files(str(image))
            draft = page.get_by_role("button", name="预览 red.png")
            pw.expect(draft).to_be_visible()
            page.locator("#input").fill("看这张图")
            pw.expect(send).to_be_enabled()
            send.click()

            item = page.locator(".gah-queue-item")
            pw.expect(item).to_have_count(1)
            pw.expect(item.locator(".gah-queue-file")).to_contain_text("red.png")
            pw.expect(item).to_contain_text("看这张图")
            # Steering only carries text, so a queued message with files offers no steer button.
            pw.expect(item.get_by_role("button", name="引导")).to_have_count(0)
            pw.expect(page.locator("#input")).to_have_value("")
            pw.expect(draft).to_have_count(0)

            assert agent.calls == ["hold"], "the queued message must not start a run while one is active"
            queue = fe.snapshot().get("queue") or []
            assert len(queue) == 1 and queue[0]["text"] == "看这张图"
            files = queue[0].get("attachments") or []
            assert len(files) == 1 and files[0]["name"] == "red.png"
            assert errors == []
        finally:
            context.close()
            browser.close()


def test_live_composer_steers_current_run(queue_app, monkeypatch):
    """Use the real Live menu and queue, but no recorder, model or worker."""
    from tests.test_ga_live_plugin import load

    fe, agent, base, qctx, _ = queue_app
    live = load()
    runs = qctx.get("runs")
    pushed = []
    first_pending, acknowledge = threading.Event(), threading.Event()

    def push(run_id, topic, data):
        pushed.append((run_id, topic, data))
        if data["text"] == "打开第二个文件":
            first_pending.set()
            return acknowledge.wait(10)
        return data["text"] != "这条发送失败"

    # Exercise the parallel host contract: an idle Live toggle is followed by
    # a run.started delta, not a new snapshot with plugin-specific fields.
    def start(task, *, session_id, **kwargs):
        assert not agent.busy.is_set()
        agent.calls.append(task)
        agent.busy.set()
        run = {**runs.active_for(session_id), "status": "running", "seq": 1}
        fe.broadcast("run.started", {"session_id": session_id, "run_id": run["id"], "run": run,
                                     "seq": 1, "messages": [{"role": "user", "text": task, "status": "done"},
                                                             {"role": "assistant", "run_id": run["id"],
                                                              "text": "", "status": "running"}]})
        return run

    monkeypatch.setattr(fe, "runs", runs)
    monkeypatch.setattr(runs, "start", start, raising=False)
    monkeypatch.setattr(runs, "listing", lambda: [], raising=False)
    monkeypatch.setattr(runs, "live_snapshot", lambda *a, **kw: None, raising=False)
    monkeypatch.setattr(runs, "push", push)
    monkeypatch.setattr(runs, "register_rpc", lambda name, fn: lambda: None, raising=False)
    monkeypatch.setattr(live, "_model_choices", lambda: [])
    live.mount_web(qctx, {"demo": True})
    qctx.extra["ga-live.mode"] = qctx.provided["ga-live.mode"]
    with pw.sync_playwright() as p:
        browser = _launch_browser(p)
        try:
            page = browser.new_page(locale="zh-CN")
            page.add_init_script("localStorage.setItem('gah-lang', 'zh');")
            page.set_default_timeout(8000)
            page.goto(base)
            page.locator(".gah-attach-btn").click()
            page.get_by_role("menuitemcheckbox").filter(has_text="GA Live").click()
            dialog = page.locator(".ga-live-picker")
            pw.expect(dialog).to_contain_text("发送纯文字即可引导当前任务")
            dialog.locator('button[type="submit"]').click()
            pw.expect(dialog).not_to_be_visible()

            composer, send = page.locator("#input"), page.locator("#send")
            composer.fill("hold")
            send.click()
            assert agent.busy.wait(5)
            page.wait_for_function("() => document.body.innerText.includes('hold')")
            composer.fill("打开第二个文件")
            send.click()
            assert first_pending.wait(3)
            rows = page.locator(".gah-queue-item")
            pw.expect(composer).to_have_value("", timeout=2000)
            pw.expect(rows).to_contain_text("发送中")
            # The first POST still has no reply. A second submission must clear
            # immediately too, without overtaking the first or locking a draft.
            composer.fill("改选第三个")
            composer.press("Enter")
            pw.expect(composer).to_have_value("", timeout=2000)
            pw.expect(rows).to_contain_text(["打开第二个文件", "改选第三个"])
            assert len(pushed) == 1
            acknowledge.set()
            pw.expect(rows).to_have_count(2)
            pw.expect(rows).to_contain_text(["引导中", "引导中"])
            items = fe.snapshot()["queue"]
            assert [item["text"] for item in items] == ["打开第二个文件", "改选第三个"]
            assert pushed == [("run-1", "steer", {"id": item["id"], "text": item["text"]}) for item in items]

            composer.fill("这条发送失败")
            send.click()
            composer.fill("新草稿")
            failed = rows.filter(has_text="这条发送失败")
            pw.expect(failed.get_by_role("alert")).to_contain_text("发送未确认")
            pw.expect(composer).to_have_value("新草稿")
            failed.get_by_role("button", name="关闭").click()
            pw.expect(rows).to_have_count(2)
            assert len(pushed) == 3 and fe.snapshot()["queue"] == items
            assert agent.calls == ["hold"]
        finally:
            acknowledge.set()
            browser.close()
