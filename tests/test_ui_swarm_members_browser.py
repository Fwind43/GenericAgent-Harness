"""Real-browser regression for the Boss + Direct Employee Collaboration Swarm UI."""
import os

import pytest

pw = pytest.importorskip("playwright.sync_api")

from tests.test_frontend import PLUGINS
from tests.test_ui_web_output_browser import browser, output_app  # noqa: F401


def _mock_swarm_snapshot(sid: str) -> dict:
    return {
        "enabled": [sid],
        "members": {"s-dl": {"swarm": sid, "name": "下载员", "thread": "0614-live"}},
        "current": sid,
        "running": 2,
        "running_workers": 1,
        "persistence_error": None,
        "view": {
            "id": sid,
            "me": "boss",
            "my_thread": None,
            "enabled": True,
            "paused": False,
            "workspace": "/tmp/clips",
            "boss": {"session": sid, "status": "idle", "runs": 3, "error": "", "pending": 0},
            "members": [
                {
                    "name": "下载员",
                    "role": "直播下载",
                    "summary": "下载直播并直接交给剪辑师",
                    "model": "acp:agy:gemini-4-neon",
                    "model_key": None,
                    "effort": "high",
                    "status": "idle",
                    "session": "s-dl",
                    "runs": 1,
                    "running_threads": 0,
                    "pending": 0,
                    "threads": [
                        {"thread": "0614-live", "title": "0614直播", "session": "s-dl", "status": "idle", "runs": 1}
                    ],
                },
                {
                    "name": "剪辑师",
                    "role": "视频剪辑",
                    "summary": "剪辑高光片段",
                    "model": None,
                    "model_key": None,
                    "effort": None,
                    "status": "running",
                    "session": "s-ed",
                    "runs": 1,
                    "running_threads": 1,
                    "pending": 0,
                    "threads": [
                        {"thread": "0614-live", "title": "0614直播", "session": "s-ed", "status": "running", "runs": 1}
                    ],
                },
            ],
            "threads": [
                {
                    "id": "0614-live", "title": "0614直播精剪", "status": "in_progress",
                    "note": "剪辑师正在处理高光片段", "created": 1700000000, "updated": 1700000060,
                    "completed_at": None, "peer_hops": 1, "escalated": False, "explicit_status": True,
                    "checklist": [
                        {"id": "c1", "text": "下载纯净回放并转写", "done": True},
                        {"id": "c2", "text": "高光剪辑与片头解说", "done": False},
                        {"id": "c3", "text": "合规复核并交付", "done": False},
                    ],
                    "members": [
                        {"name": "下载员", "role": "直播下载", "status": "idle", "session": "s-dl", "runs": 1, "error": "", "pending": 0},
                        {"name": "剪辑师", "role": "视频剪辑", "status": "running", "session": "s-ed", "runs": 1, "error": "", "pending": 0},
                    ],
                    "pipeline": ["下载员", "剪辑师"],
                    "current_owner": "剪辑师",
                    "running_count": 1, "error_count": 0, "message_count": 2,
                    "last_message": {"id": 2, "from": "下载员", "to": "剪辑师", "text": "已下载到 clips/0614.mp4，1:20:00 有高能，交给你剪", "kind": "message", "created": 1700000050},
                },
                {
                    "id": "0613-rules", "title": "官方规则核验", "status": "done",
                    "note": "已沉淀 official_rules.md", "created": 1699990000, "updated": 1699995000,
                    "completed_at": 1699995000, "peer_hops": 0, "escalated": False, "explicit_status": True,
                    "members": [], "running_count": 0, "error_count": 0, "message_count": 4,
                    "last_message": None,
                },
                {
                    "id": "0615-plan", "title": "次日选题排期", "status": "todo",
                    "note": "等复盘数据出来后开干", "created": 1700000070, "updated": 1700000070,
                    "completed_at": None, "peer_hops": 0, "escalated": False, "explicit_status": True,
                    "members": [], "running_count": 0, "error_count": 0, "message_count": 0,
                    "last_message": None,
                },
            ],
            "messages": [
                {
                    "id": 1, "thread": "0614-live", "from": "boss", "to": "下载员",
                    "text": "请下载今天 14:00 直播", "kind": "message", "created": 1700000010,
                    "from_session": sid, "to_session": "s-dl",
                },
                {
                    "id": 2, "thread": "0614-live", "from": "下载员", "to": "剪辑师",
                    "text": "已下载到 clips/0614.mp4，1:20:00 有高能，交给你剪", "kind": "message", "created": 1700000050,
                    "from_session": "s-dl", "to_session": "s-ed",
                },
            ],
            "total_messages": 2,
            "questions": [
                {
                    "id": "q1", "question": "封面标题偏搞笑还是偏硬核？",
                    "options": ["偏搞笑", "偏硬核"], "status": "pending", "answer": None, "created": 1700000055,
                }
            ],
            "schedules": [
                {
                    "id": "s1", "title": "每2小时巡检", "prompt": "检查新直播",
                    "interval_seconds": 7200, "enabled": True, "created": 1700000000, "runs": 2,
                    "target": "剪辑师", "thread": "0614-live",
                }
            ],
            "reflections": [
                {
                    "id": "ref-123456", "title": "盯新直播开播", "status": "sleeping",
                    "interval": 30, "once": False, "triggers": 1,
                    "target": "下载员", "thread": "0614-live",
                    "instruction": "检测到开播立即开始录制", "expires": None,
                }
            ],
        },
    }


def test_boss_chat_hides_bg_wakes_and_team_activity_shows_peer_feed(output_app, browser):
    fe, _, base = output_app
    swarm_dir = PLUGINS / "swarm"
    sid = fe.sessions.current(light=True)["id"]
    answered = []
    model_updates = []
    reflect_ops = []
    thread_ops = []
    reset_ops = []

    fe.web.register(
        "swarm",
        script=swarm_dir / "client.js",
        style=swarm_dir / "client.css",
        order=37,
        routes={
            ("POST", "models"): lambda req: (200, {
                "models": [{"key": "m1", "name": "Claude Opus"}],
                "efforts": ["low", "medium", "high", "xhigh", "max"],
                "acp_agents": [],
            }),
            ("POST", "model"): lambda req: (model_updates.append(req.get("body") or {}), (200, {"ok": True}))[1],
            ("POST", "reflect"): lambda req: (reflect_ops.append(req.get("body") or {}), (200, {"ok": True}))[1],
            ("POST", "thread"): lambda req: (thread_ops.append(req.get("body") or {}), (200, {"ok": True}))[1],
            ("POST", "thread_messages"): lambda req: (200, {
                "thread": (req.get("body") or {}).get("thread", ""),
                "total": 2,
                "messages": _mock_swarm_snapshot(sid)["view"]["messages"],
            }),
            ("POST", "answer"): lambda req: (answered.append(req.get("body") or {}), (200, {"ok": True}))[1],
            ("POST", "reset"): lambda req: (reset_ops.append(req.get("body") or {}), (200, {"ok": True, "session": "s-dl-new"}))[1],
            ("POST", "pause"): lambda req: (200, {"paused": True}),
        },
    )

    def snapshot(data, nxt):
        data["swarm"] = _mock_swarm_snapshot(sid)
        return nxt(data)

    fe.ctx.on("web.snapshot", snapshot)

    long_report = (
        "今日 3 条切片已全部完成！" + "详细说明与复核记录：" * 50
        + " 拆台 04 与金秘书 02 完整解说稿尾段验证通过。"
    )
    assert len(long_report) > 450

    # Seed a user turn + a background [Swarm] wake with a long (>400 chars) swarm_report
    fe.messages = [
        {"role": "user", "status": "done", "text": "组建切片组处理今天的直播"},
        {
            "role": "assistant", "status": "done", "text": "",
            "turns": [
                {"turn": 1, "status": "done", "reply": "", "tools": [{"name": "swarm_hire", "args": {"name": "下载员"}, "status": "done", "ok": True}]},
                {"turn": 2, "status": "done", "reply": "已经招好下载员和剪辑师并开始处理今天直播。", "tools": []},
            ],
        },
        {"role": "user", "status": "done", "source": "swarm", "text": "[Swarm] 1 new message(s) for boss\n#2 From 剪辑师: 剪完了"},
        {
            "role": "assistant", "status": "done", "text": "",
            "turns": [
                {"turn": 1, "status": "done", "reply": "internal filler that stays hidden", "tools": [
                    {"name": "swarm_report", "args": {"text": long_report}, "status": "done", "ok": True},
                ]},
            ],
        },
    ]

    page = browser.new_page(locale="zh-CN", viewport={"width": 1280, "height": 860})
    errors = []
    page.on("pageerror", lambda err: errors.append(str(err)))
    try:
        page.goto(base)
        # Main chat hides [Swarm] wake cards and internal filler, shows user message & swarm_report
        page.wait_for_selector("header .gah-sw-chip")
        assert page.locator("#form .gah-sw-chip").count() == 0
        assert page.locator("#form .gah-sw-qcard").count() == 1
        assert page.locator(".swarm-wake").count() == 0
        chat_text = page.locator("#thread").inner_text()
        assert "已经招好下载员和剪辑师" in chat_text
        assert "今日 3 条切片已全部完成！" in chat_text
        assert "拆台 04 与金秘书 02 完整解说稿尾段验证通过。" in chat_text
        assert "internal filler that stays hidden" not in chat_text

        # Header chip opens status popover showing latest peer collaboration & quick actions
        page.locator("header .gah-sw-chip").click()
        page.wait_for_selector(".gah-sw-pop")
        pop_text = page.locator(".gah-sw-pop").inner_text()
        assert "下载员 → 剪辑师" in pop_text

        # Pending non-blocking question tray stays above composer: clicking option fills composer
        # (no accidental blind send), and sending from main composer answers & hides the tray immediately.
        page.locator("#form .gah-sw-qcard .gah-sw-opt", has_text="偏搞笑").click()
        pw.expect(page.locator("#input")).to_have_value("偏搞笑")
        assert not answered
        page.locator("#send").click()
        pw.expect(page.locator("#form .gah-sw-qtray")).to_have_count(0)
        assert answered and answered[0]["question_ids"] == ["q1"] and answered[0]["answer"] == "偏搞笑" and answered[0]["silent"] is True

        # Switch to Team Activity tab via header popover -> Split Task List + Live Workspace opens by default
        page.locator("header .gah-sw-chip").click()
        page.wait_for_selector(".gah-sw-pop")
        page.locator(".gah-sw-pop button", has_text="团队动态").click()
        page.wait_for_selector(".gah-sw-split")
        assert page.locator(".gah-sw-tgroup[data-group='in_progress'] .gah-sw-trow[data-thread='0614-live']").count() == 1
        assert page.locator(".gah-sw-tgroup[data-group='todo'] .gah-sw-trow[data-thread='0615-plan']").count() == 1
        assert page.locator(".gah-sw-tgroup[data-group='done'] .gah-sw-trow[data-thread='0613-rules']").count() == 1

        # Right pane immediately shows active task detail, pipeline, checklist & live feed without modal indirection
        page.wait_for_selector(".gah-sw-detail[data-detail-thread='0614-live']")
        assert "1/3" in page.locator(".gah-sw-detail .gah-sw-kcard-prog").inner_text()
        pipe_text = page.locator(".gah-sw-detail .gah-sw-pipeline").inner_text()
        assert "下载员" in pipe_text and "剪辑师" in pipe_text
        feed_text = page.locator(".gah-sw-detail-feed").inner_text()
        assert "下载员" in feed_text and "剪辑师" in feed_text
        assert "1:20:00 有高能" in feed_text

        # Quick status button in detail header marks task done
        page.locator(".gah-sw-detail-actions button", has_text="标记完成").click()
        page.wait_for_timeout(150)
        assert any(op.get("thread") == "0614-live" and op.get("status") == "done" for op in thread_ops)

        # Selecting a todo task on the left updates right pane and allows one-click dispatch to boss
        page.locator(".gah-sw-trow[data-thread='0615-plan']").click()
        page.wait_for_selector(".gah-sw-detail[data-detail-thread='0615-plan']")
        page.locator(".gah-sw-detail-actions button", has_text="派给老板").click()
        page.wait_for_timeout(150)
        assert any(op.get("action") == "dispatch" and op.get("thread") == "0615-plan" for op in thread_ops)

        # Selecting "All activity" shows cross-thread feed
        page.locator(".gah-sw-trow[data-nav-thread='all']").click()
        page.wait_for_selector(".gah-sw-detail[data-detail-thread='all'] .gah-sw-msg")

        # Collapsing the right detail pane morphs the workspace into the full-width Kanban board
        page.locator(".gah-sw-collapse-btn").click()
        page.wait_for_selector(".gah-sw-board-cols")
        assert page.locator(".gah-sw-col[data-column='in_progress'] .gah-sw-kcard[data-thread='0614-live']").count() == 1
        assert page.locator(".gah-sw-col[data-column='done'] .gah-sw-kcard[data-thread='0613-rules']").count() == 1

        # Clicking any card on the board re-expands the split detail pane on that task
        page.locator(".gah-sw-kcard[data-thread='0614-live']").click()
        page.wait_for_selector(".gah-sw-detail[data-detail-thread='0614-live'] .gah-sw-msg")

        page.get_by_role("tab", name="员工花名册").click()
        page.wait_for_selector(".gah-sw-roster .gah-sw-card[data-member='剪辑师']")
        assert page.locator(".gah-sw-card[data-member='下载员'] .gah-sw-slot").count() == 1
        dl_effort = page.locator(".gah-sw-card[data-member='下载员'] .gah-sw-effort-select")
        assert dl_effort.input_value() == "high"
        ed_effort = page.locator(".gah-sw-card[data-member='剪辑师'] .gah-sw-effort-select")
        ed_effort.select_option("xhigh")
        page.wait_for_timeout(150)
        assert model_updates and model_updates[0]["name"] == "剪辑师" and model_updates[0]["effort"] == "xhigh"
        # Idle employee shows reset-session button; running employee shows stop button instead
        assert page.locator(".gah-sw-card[data-member='剪辑师'] button", has_text="重置会话").count() == 0
        page.locator(".gah-sw-card[data-member='下载员'] button", has_text="重置会话").click()
        page.locator(".gah-ask button", has_text="重置会话").click()
        page.wait_for_timeout(150)
        assert reset_ops and reset_ops[0]["name"] == "下载员"

        page.get_by_role("tab", name="定时与监听").click()
        sched_text = page.locator(".gah-sw-schedules").inner_text()
        assert "→ 剪辑师" in sched_text
        assert "每2小时巡检" in sched_text
        assert "盯新直播开播" in sched_text and "下载员" in sched_text
        page.locator(".gah-sw-card[data-reflect='ref-123456'] button", has_text="停止").click()
        page.wait_for_timeout(150)
        assert reflect_ops and reflect_ops[0]["action"] == "stop" and reflect_ops[0]["reflect_id"] == "ref-123456"
        assert not errors, errors
    finally:
        page.close()


def test_boss_chat_hides_steering_queue_and_renders_boss_receipt(output_app, browser):
    fe, _, base = output_app
    swarm_dir = PLUGINS / "swarm"
    queue_dir = PLUGINS / "run-queue"
    sid = fe.sessions.current(light=True)["id"]

    fe.web.register("swarm", script=swarm_dir / "client.js", style=swarm_dir / "client.css", order=37, routes={})
    fe.web.register("run-queue", script=queue_dir / "client.js", style=queue_dir / "client.css", order=35, routes={})

    def snapshot(data, nxt):
        data["running"] = True
        data["swarm"] = _mock_swarm_snapshot(sid)
        data["swarm"]["view"]["questions"] = []
        data["queue"] = [
            {"id": "q-steer", "text": "知道了吗", "state": "steering", "attachments": [{"name": "shot.png", "image": True}]},
        ]
        return nxt(data)

    fe.ctx.on("web.snapshot", snapshot)

    fe.messages = [
        {"role": "user", "status": "done", "text": "金秘书只是飞行嘉宾"},
        {
            "role": "assistant", "status": "running", "text": "",
            "turns": [
                {"turn": 1, "status": "done", "reply": "", "tools": [{"name": "swarm_send", "args": {"to": "剪辑师"}, "status": "done", "ok": True}]},
            ],
            "notes": [
                {"kind": "steer", "turn": 1, "text": "已补充说明", "data": {"steer_id": "q-done"}},
            ],
        },
    ]

    page = browser.new_page(locale="zh-CN", viewport={"width": 1280, "height": 860})
    errors = []
    page.on("pageerror", lambda err: errors.append(str(err)))
    try:
        page.goto(base)
        page.wait_for_selector("header .gah-sw-chip")
        # Steering item stays out of the composer queue box and appears live in chat
        assert page.locator(".gah-queue").count() == 0
        # Without pending questions, composer-top renders no swarm panel at all
        assert page.locator("#form .gah-sw-top").count() == 0
        bubbles = page.locator("#thread .talk-user").all_inner_texts()
        assert any("已补充说明" in b and "老板已接收" in b for b in bubbles), bubbles
        assert any("知道了吗" in b and "shot.png" in b and "待老板接收" in b for b in bubbles), bubbles
        assert not errors, errors
    finally:
        page.close()


def test_activity_windows_long_feeds_and_follows_only_at_tail(output_app, browser):
    fe, _, base = output_app
    data = _mock_swarm_snapshot(fe.sessions.current(light=True)["id"])
    view = data["view"]
    view["questions"] = []
    seed = view["messages"][1]
    history, requests = [], []

    def append(count, thread="0614-live"):
        for _ in range(count):
            i = len(history) + 1
            text = f"Item{i} **交接**" + "\n\n检查 `clips/0614.mp4`" * (12 if i % 4 == 0 else 1)
            history.append(dict(seed, id=i, thread=thread, text=text))
        view.update(messages=history[-120:], total_messages=len(history))
        for task in view["threads"]:
            rows = [row for row in history if row["thread"] == task["id"]]
            task.update(message_count=len(rows), last_message=rows[-1] if rows else None)

    def snapshot(state, nxt):
        state["swarm"] = data
        return nxt(state)

    def thread_messages(req):
        body = req["body"]
        requests.append(body["thread"])
        rows = [row for row in history if row["thread"] == body["thread"]]
        return 200, {"thread": body["thread"], "total": len(rows), "messages": rows[-body["limit"]:]}

    append(320)
    swarm = PLUGINS / "swarm"
    fe.web.register("swarm", script=swarm / "client.js", style=swarm / "client.css", order=37,
                    routes={("POST", "thread_messages"): thread_messages})
    fe.ctx.on("web.snapshot", snapshot)
    page = browser.new_page(locale="zh-CN", viewport={"width": 1280, "height": 860})
    page.set_default_timeout(8000)
    errors = []
    page.on("pageerror", lambda err: errors.append(str(err)))
    feed = page.locator(".gah-sw-feed")

    def wait_at_tail(i):
        page.wait_for_function("""id => {
            const feed = document.querySelector('.gah-sw-feed');
            return feed?.querySelector(`[data-feed-id="${id}"] .gah-sw-fold-btn`)
                && Math.abs(feed.scrollHeight - feed.scrollTop - feed.clientHeight) < 2;
        }""", arg=i)

    try:
        page.goto(base)
        page.locator("#gah-view-tab-swarm").click()
        page.wait_for_function("document.querySelectorAll('.gah-sw-feed [data-feed-id]').length === 200")
        wait_at_tail(320)
        assert 0 < feed.locator(".gah-sw-msg-body").count() < 40
        # Expand the newest row, leave its window, then return to it later.
        button = feed.locator('[data-feed-id="320"] .gah-sw-fold-btn')
        button.click()
        pw.expect(button).to_have_attribute("aria-expanded", "true")
        feed.evaluate("el => el.scrollTop = 0")
        feed.locator('[data-feed-id="121"] .gah-sw-msg-body').wait_for()
        button.wait_for(state="detached")

        # The 200-row history slides by one. Keep the visible row anchored.
        row = feed.locator('[data-feed-id="200"]')
        row.evaluate("el => el.scrollIntoView({block: 'start'})")
        row.locator(".gah-sw-fold-btn").wait_for()
        y = row.bounding_box()["y"]
        append(1, thread="0615-plan")
        page.evaluate("() => GAH.host.refresh()")
        append(1)
        page.evaluate("() => GAH.host.refresh()")
        feed.locator('[data-feed-id="322"]').wait_for(state="attached")
        assert abs(row.bounding_box()["y"] - y) < 2
        assert requests == ["0614-live"]

        feed.evaluate("el => el.scrollTop = el.scrollHeight")
        pw.expect(button).to_have_attribute("aria-expanded", "true")
        button.click()
        pw.expect(button).to_have_attribute("aria-expanded", "false")
        feed.evaluate("el => el.scrollTop = el.scrollHeight")
        append(2)
        page.evaluate("() => GAH.host.refresh()")
        wait_at_tail(324)
        assert requests == ["0614-live"]

        # More events than fit in a team snapshot require one backfill.
        append(124)
        page.evaluate("() => GAH.host.refresh()")
        wait_at_tail(448)
        assert requests == ["0614-live", "0614-live"]
        feed.locator('[data-feed-id="249"]').wait_for(state="attached")
        page.locator(".gah-sw-trow-all").click()
        wait_at_tail(448)
        assert 0 < feed.locator(".gah-sw-msg-body").count() < 40

        # Rows swapping with placeholders can clamp the scroll position for a
        # moment. Without reader input that must not stop following the tail.
        feed.evaluate("el => el.scrollTop -= 27")
        wait_at_tail(448)
        feed.hover()
        page.mouse.wheel(0, -60)
        page.wait_for_function("""() => {
            const feed = document.querySelector('.gah-sw-feed');
            return feed.scrollHeight - feed.scrollTop - feed.clientHeight >= 40;
        }""")
        append(1)
        page.evaluate("() => GAH.host.refresh()")
        feed.locator('[data-feed-id="449"]').wait_for(state="attached")
        assert feed.evaluate("el => el.scrollHeight - el.scrollTop - el.clientHeight") >= 40
        assert not errors, errors
    finally:
        page.close()


def test_swarm_roster_acp_submodel_picker(output_app, browser):
    fe, _, base = output_app
    swarm_dir = PLUGINS / "swarm"
    sid = fe.sessions.current(light=True)["id"]
    state = _mock_swarm_snapshot(sid)
    model_updates = []
    option_calls = []

    def handle_model(req):
        body = req.get("body") or {}
        model_updates.append(body)
        for member in state["view"]["members"]:
            if member["name"] == body.get("name"):
                if "model" in body:
                    member["model"] = body["model"] or None
                    member["model_key"] = None
                if "effort" in body:
                    member["effort"] = body["effort"] or None
        fe.broadcast("snapshot", fe.snapshot())
        return 200, {"ok": True}

    def handle_acp_options(req):
        agent = (req.get("query") or {}).get("agent") or ""
        option_calls.append(agent)
        if agent == "agy":
            return 200, {
                "model": {
                    "id": "model",
                    "current": "gemini-4-neon",
                    "options": [
                        {"value": "gemini-4-neon", "name": "Gemini 4 Neon"},
                        {"value": "claude-sonnet-5-5", "name": "Claude Sonnet 5.5"},
                    ],
                },
            }
        if agent == "codex":
            return 200, {
                "model": {
                    "id": "model",
                    "current": "gpt-6.2-codex",
                    "options": [
                        {"value": "gpt-6.2-codex", "name": "GPT 6.2 Codex"},
                        {"value": "gpt-6.2-mini", "name": "GPT 6.2 Mini"},
                    ],
                },
            }
        return 404, {"error": "unknown agent"}

    fe.web.register(
        "acp-agents",
        routes={("GET", "options"): handle_acp_options},
    )
    fe.web.register(
        "swarm",
        script=swarm_dir / "client.js",
        style=swarm_dir / "client.css",
        order=37,
        routes={
            ("POST", "models"): lambda req: (200, {
                "models": [{"key": "m1", "name": "Claude Opus", "provider": "claude", "provider_id": "p1"}],
                "efforts": ["low", "medium", "high", "xhigh", "max"],
                "acp_agents": [
                    {"name": "agy", "model": "acp:agy", "available": True, "models": ["gemini-4-neon"]},
                    {"name": "codex", "model": "acp:codex", "available": True, "models": []},
                ],
            }),
            ("POST", "model"): handle_model,
        },
    )
    fe.ctx.on("web.snapshot", lambda data, nxt: nxt({**data, "swarm": state}))

    page = browser.new_page(locale="zh-CN", viewport={"width": 1280, "height": 860})
    errors = []
    page.on("pageerror", lambda err: errors.append(str(err)))
    try:
        page.goto(base)
        page.wait_for_selector("header .gah-sw-chip")
        page.locator("header .gah-sw-chip").click()
        page.locator(".gah-sw-pop button", has_text="团队动态").click()
        page.get_by_role("tab", name="员工花名册").click()

        dl_card = page.locator(".gah-sw-card[data-member='下载员']")
        dl_agent = dl_card.locator(".gah-sw-model-select")
        dl_sub = dl_card.locator(".gah-sw-acp-model-select")
        pw.expect(dl_agent).to_have_value("acp:agy")
        pw.expect(dl_sub).to_be_visible()
        pw.expect(dl_sub).to_have_value("gemini-4-neon")
        # Wait for rich options from /api/p/acp-agents/options to populate claude-sonnet-5-5.
        pw.expect(dl_sub.locator("option[value='claude-sonnet-5-5']")).to_have_count(1)

        dl_sub.select_option("claude-sonnet-5-5")
        pw.expect(dl_sub).to_have_value("claude-sonnet-5-5")
        assert model_updates[-1] == {"name": "下载员", "model": "acp:agy:claude-sonnet-5-5", "session_id": sid}

        dl_sub.select_option("")
        pw.expect(dl_sub).to_have_value("")
        assert model_updates[-1] == {"name": "下载员", "model": "acp:agy", "session_id": sid}

        # Native-model member has no ACP sub-model picker until switched to an ACP agent.
        ed_card = page.locator(".gah-sw-card[data-member='剪辑师']")
        pw.expect(ed_card.locator(".gah-sw-acp-model-select")).to_have_count(0)
        ed_card.locator(".gah-sw-model-select").select_option("acp:codex")
        ed_sub = ed_card.locator(".gah-sw-acp-model-select")
        pw.expect(ed_sub).to_be_visible()
        # Even though catalog.acp_agents had models=[], options probe populates codex models.
        pw.expect(ed_sub.locator("option[value='gpt-6.2-codex']")).to_have_count(1)
        ed_sub.select_option("gpt-6.2-codex")
        pw.expect(ed_sub).to_have_value("gpt-6.2-codex")
        assert model_updates[-1] == {"name": "剪辑师", "model": "acp:codex:gpt-6.2-codex", "session_id": sid}
        assert "agy" in option_calls and "codex" in option_calls
        assert not errors, errors
    finally:
        page.close()


def test_swarm_multi_question_batch_reply_collapse_and_dismiss(output_app, browser):
    """Multiple pending questions support collapse, batch option-fill into main composer, and dismiss."""
    fe, _, base = output_app
    sid = fe.sessions.current(light=True)["id"]
    swarm_dir = PLUGINS / "swarm"
    answered = []
    dismissed = []

    state = _mock_swarm_snapshot(sid)
    state["view"]["questions"] = [
        {"id": "q1", "question": "清理哪一档磁盘空间？", "options": ["批准 Tier 1+2", "暂不清理"], "status": "pending", "created": 1700000100},
        {"id": "q2", "question": "今晚几点发布成片？", "options": ["20:00", "21:00"], "status": "pending", "created": 1700000105},
        {"id": "q3", "question": "旧问题（已在别处答复）", "options": ["知道了"], "status": "pending", "created": 1700000050},
    ]

    def handle_answer(req):
        body = req.get("body") or {}
        answered.append(body)
        want = set(body.get("question_ids") or ([body["question_id"]] if body.get("question_id") else []))
        for q in state["view"]["questions"]:
            if q["id"] in want:
                q["status"] = "answered"
        return 200, {"ok": True, "question_ids": sorted(want)}

    def handle_dismiss(req):
        body = req.get("body") or {}
        dismissed.append(body)
        want = set(body.get("question_ids") or [])
        for q in state["view"]["questions"]:
            if body.get("all") or q["id"] in want:
                q["status"] = "dismissed"
        return 200, {"ok": True, "dismissed": sorted(want)}

    fe.web.register(
        "swarm",
        script=swarm_dir / "client.js",
        style=swarm_dir / "client.css",
        order=37,
        routes={
            ("POST", "answer"): handle_answer,
            ("POST", "dismiss"): handle_dismiss,
        },
    )
    fe.ctx.on("web.snapshot", lambda data, nxt: nxt({**data, "swarm": state}))

    page = browser.new_page(locale="zh-CN", viewport={"width": 1280, "height": 860})
    errors = []
    page.on("pageerror", lambda err: errors.append(str(err)))
    try:
        page.goto(base)
        page.wait_for_selector("#form .gah-sw-qtray")
        pw.expect(page.locator("#form .gah-sw-qcard")).to_have_count(3)

        # Collapse & expand works so long questions never block reading chat
        page.locator(".gah-sw-qtray-fold").click()
        pw.expect(page.locator("#form .gah-sw-qtray.is-collapsed")).to_have_count(1)
        pw.expect(page.locator("#form .gah-sw-qcard")).to_have_count(0)
        page.locator(".gah-sw-qtray-fold").click()
        pw.expect(page.locator("#form .gah-sw-qcard")).to_have_count(3)

        # Dismiss a stale question answered elsewhere without waking boss
        page.locator(".gah-sw-qcard[data-question='q3'] .gah-sw-qdismiss").click()
        pw.expect(page.locator("#form .gah-sw-qcard")).to_have_count(2)
        assert dismissed and dismissed[0]["question_ids"] == ["q3"]

        # Pick options across q1 and q2 -> merges into main composer cleanly
        page.locator(".gah-sw-qcard[data-question='q1'] .gah-sw-opt", has_text="批准 Tier 1+2").click()
        page.locator(".gah-sw-qcard[data-question='q2'] .gah-sw-opt", has_text="20:00").click()
        pw.expect(page.locator("#input")).to_have_value("#q1: 批准 Tier 1+2\n#q2: 20:00")

        # Switching q2 option updates the #q2 line in place rather than duplicating
        page.locator(".gah-sw-qcard[data-question='q2'] .gah-sw-opt", has_text="21:00").click()
        pw.expect(page.locator("#input")).to_have_value("#q1: 批准 Tier 1+2\n#q2: 21:00")
        assert not answered

        # Sending once answers both q1 and q2 together and hides the tray immediately
        page.locator("#send").click()
        pw.expect(page.locator("#form .gah-sw-qtray")).to_have_count(0)
        assert answered and answered[0]["question_ids"] == ["q1", "q2"] and answered[0]["silent"] is True
        assert "#q1: 批准 Tier 1+2" in answered[0]["answer"] and "#q2: 21:00" in answered[0]["answer"]
        assert not errors, errors
    finally:
        page.close()


def test_swarm_boss_chat_streams_reply_and_shows_live_status_and_steer_reply(output_app, browser):
    """Boss chat shows live working status, streams user-facing replies live, and keeps replies to steered wake-ups."""
    fe, _, base = output_app
    sid = fe.sessions.current(light=True)["id"]
    swarm_dir = PLUGINS / "swarm"
    state = _mock_swarm_snapshot(sid)
    state["view"]["questions"] = []

    fe.web.register("swarm", script=swarm_dir / "client.js", style=swarm_dir / "client.css", order=37, routes={})
    fe.ctx.on("web.snapshot", lambda data, nxt: nxt({**data, "swarm": state}))

    # Seed: 1) silent background wake (hidden), 2) background wake with user steer + closing reply (visible!),
    #       3) active user message with boss running a tool (shows .talk-working).
    fe.messages = [
        {"role": "user", "status": "done", "source": "swarm", "text": "[Swarm] 1 new message(s) for boss\n#1 From 下载员: ok"},
        {"role": "assistant", "status": "done", "text": "", "turns": [
            {"turn": 1, "status": "done", "reply": "internal quiet note", "tools": []},
        ]},
        {"role": "user", "status": "done", "source": "swarm", "text": "[Swarm] 1 new message(s) for boss\n#2 From 剪辑师: ready"},
        {"role": "assistant", "status": "done", "text": "", "notes": [
            {"kind": "steer", "turn": 1, "text": "先别发那条视频"},
        ], "turns": [
            {"turn": 1, "status": "done", "reply": "好的，已经暂停发布那条视频。", "tools": []},
        ]},
        {"role": "user", "status": "done", "text": "现在进度怎么样？"},
        {"role": "assistant", "status": "running", "text": "", "turns": [
            {"turn": 1, "status": "running", "reply": "", "tools": [
                {"id": "t1", "name": "swarm_roster", "args": {}, "status": "running"},
            ]},
        ]},
    ]

    page = browser.new_page(locale="zh-CN", viewport={"width": 1280, "height": 860})
    errors = []
    page.on("pageerror", lambda err: errors.append(str(err)))
    try:
        page.goto(base)
        page.wait_for_selector("header .gah-sw-chip")
        thread_text = page.locator("#thread").inner_text()
        # Silent background wake stays hidden
        assert "internal quiet note" not in thread_text
        # Steered background wake preserves BOTH user's steer AND boss's closing reply
        assert "先别发那条视频" in thread_text
        assert "好的，已经暂停发布那条视频。" in thread_text
        # Active user turn shows live working status instead of blank screen
        pw.expect(page.locator("#thread .talk-working")).to_have_count(1)
        assert "老板正在执行" in page.locator("#thread .talk-working").inner_text()

        # Once boss starts streaming final tool-free reply, stream it live with cursor!
        fe.messages[-1]["turns"].append({"turn": 2, "status": "running", "reply": "收到，目前剪辑已完成 80%…", "tools": []})
        fe.broadcast("snapshot", fe.snapshot())
        pw.expect(page.locator("#thread .talk-say.cursor")).to_have_count(1)
        pw.expect(page.locator("#thread .talk-say.cursor")).to_contain_text("收到，目前剪辑已完成 80%")
        pw.expect(page.locator("#thread .talk-working")).to_have_count(0)
        assert not errors, errors
    finally:
        page.close()


def test_boss_chat_keeps_attachment_only_steer_after_receipt(output_app, browser):
    """An image-only steer on a Swarm wake stays visible after Runs._fold_notes accepts it."""
    from ga_harness.runs import Runs

    fe, _, base = output_app
    sid = fe.sessions.current(light=True)["id"]
    swarm_dir = PLUGINS / "swarm"
    queue_dir = PLUGINS / "run-queue"
    state = _mock_swarm_snapshot(sid)
    state["view"]["questions"] = []
    queue_items = [
        {"id": "q-img", "text": "", "state": "steering", "attachments": [{"name": "filmstrip.webp", "image": True}]},
    ]

    fe.web.register("swarm", script=swarm_dir / "client.js", style=swarm_dir / "client.css", order=37, routes={})
    fe.web.register("run-queue", script=queue_dir / "client.js", style=queue_dir / "client.css", order=35, routes={})
    fe.ctx.on("web.snapshot", lambda data, nxt: nxt({**data, "running": True, "swarm": state, "queue": list(queue_items)}))

    fe.messages = [
        {"role": "user", "status": "done", "source": "swarm", "text": "[Swarm] 1 new message(s) for boss\n#1 From toolsmith: update"},
        {"role": "assistant", "status": "running", "text": "", "turns": [
            {"turn": 1, "status": "running", "reply": "", "tools": []},
        ]},
    ]

    page = browser.new_page(locale="zh-CN", viewport={"width": 1280, "height": 860})
    errors = []
    page.on("pageerror", lambda err: errors.append(str(err)))
    try:
        page.goto(base)
        page.wait_for_selector("header .gah-sw-chip")
        pw.expect(page.locator("#thread .talk-user")).to_have_count(1)
        assert "filmstrip.webp" in page.locator("#thread .talk-user").inner_text()
        assert "待老板接收" in page.locator("#thread .talk-user").inner_text()
        pw.expect(page.locator("#thread .talk-working")).to_have_count(1)

        # Simulate plugin.steer.applied: Runs._fold_notes folds the image-only note and run-queue clears queue.
        att = {"name": "filmstrip.webp", "mime": "image/webp", "size": 55820, "image": True,
               "url": "/api/upload/20261219/filmstrip.webp"}
        assert Runs._fold_notes(fe.messages, {
            "ids": ["q-img"],
            "notes": [{"kind": "steer", "text": "", "turn": 1, "data": {"steer_id": "q-img", "attachments": [att]}}],
        }) is True
        queue_items.clear()
        fe.broadcast("snapshot", fe.snapshot())

        pw.expect(page.locator("#thread .talk-user")).to_have_count(1)
        pw.expect(page.locator("#thread .talk-user small")).to_have_text("老板已接收")
        pw.expect(page.locator("#thread .talk-user .gah-msg-img img")).to_have_count(1)
        pw.expect(page.locator("#thread .talk-working")).to_have_count(1)
        assert not errors, errors
    finally:
        page.close()


def test_boss_chat_hides_silent_wake_that_only_changed_files(output_app, browser):
    """Changed files or mid-run team updates alone never leave an empty reply in the Boss chat."""
    fe, _, base = output_app
    sid = fe.sessions.current(light=True)["id"]
    swarm_dir = PLUGINS / "swarm"
    state = _mock_swarm_snapshot(sid)
    state["view"]["questions"] = []
    fe.web.register("swarm", script=swarm_dir / "client.js", style=swarm_dir / "client.css", order=37, routes={})
    fe.ctx.on("web.snapshot", lambda data, nxt: nxt({**data, "swarm": state}))

    def files(name):
        return {"kind": "files", "turn": 1, "text": f"~ {name}", "data": {"base": "/tmp", "files": [
            {"path": f"/tmp/{name}", "display": name, "added": 1, "removed": 1, "diff": "@@ -1 +1 @@\n-a\n+b"}]}}

    def wake(n):
        return {"role": "user", "status": "done", "source": "swarm",
                "text": f"[Swarm] 1 new message(s) for boss\n#{n} From 下载员: ok"}

    def boss(reply, notes, tools=()):
        return {"role": "assistant", "status": "done", "text": reply, "notes": notes,
                "turns": [{"turn": 1, "status": "done", "reply": reply, "tools": list(tools)}]}

    report = {"id": "r1", "name": "swarm_report", "args": {"text": "里程碑已完成"}, "status": "done", "ok": True, "data": "sent"}
    fe.messages = [
        {"role": "user", "status": "done", "text": "开始吧"},
        boss("已经开工", [files("user.md")]),
        wake(1), boss("", [files("spoken.md")], [report]),
        wake(2), boss("internal quiet note", [files("RULES.md")]),
        wake(3), boss("internal quiet note", [
            {"kind": "steer", "turn": 1, "text": "[Swarm] 1 new message(s) for boss\n#4 From 剪辑师: ready"}]),
    ]

    page = browser.new_page(locale="zh-CN", viewport={"width": 1280, "height": 860})
    errors = []
    page.on("pageerror", lambda err: errors.append(str(err)))
    try:
        page.goto(base)
        page.wait_for_selector("header .gah-sw-chip")
        replies = page.locator("#thread .msg.assistant")
        pw.expect(replies).to_have_count(2)
        # Turns that did speak keep their file list.
        pw.expect(replies.nth(0)).to_contain_text("已经开工")
        pw.expect(replies.nth(0)).to_contain_text("修改的文件")
        pw.expect(replies.nth(1)).to_contain_text("里程碑已完成")
        pw.expect(replies.nth(1)).to_contain_text("修改的文件")
        assert "internal quiet note" not in page.locator("#thread").inner_text()
        assert not errors, errors
    finally:
        page.close()


def test_boss_chat_hides_recap_after_report_and_undelivered_report(output_app, browser):
    """A short recap after swarm_report stays internal; real closings survive and failed reports do not show."""
    fe, _, base = output_app
    sid = fe.sessions.current(light=True)["id"]
    swarm_dir = PLUGINS / "swarm"
    state = _mock_swarm_snapshot(sid)
    state["view"]["questions"] = []
    fe.web.register("swarm", script=swarm_dir / "client.js", style=swarm_dir / "client.css", order=37, routes={})
    fe.ctx.on("web.snapshot", lambda data, nxt: nxt({**data, "swarm": state}))

    def tool(name, args=None, ok=True):
        return {"id": f"{name}-1", "name": name, "args": args or {}, "status": "done", "ok": ok, "data": "x"}

    def report(text, ok=True):
        return tool("swarm_report", {"text": text}, ok)

    def boss(closing, *steps):
        turns = [{"turn": i, "status": "done", "reply": "", "tools": list(tools)} for i, tools in enumerate(steps, 1)]
        turns.append({"turn": len(turns) + 1, "status": "done", "reply": closing, "tools": []})
        return {"role": "assistant", "status": "done", "text": closing, "turns": turns}

    def user(text):
        return {"role": "user", "status": "done", "text": text}

    long = "这是一份给用户看的完整进展汇报，内容明显比收尾复述更长，"
    fe.messages = [
        user("问一"), boss("RECAP-HIDDEN", [report(long + "REPORT-A"), tool("swarm_send")]),
        user("问二"), boss("CLOSING-AFTER-WORK", [report(long + "REPORT-B")], [tool("code_run")]),
        user("问三"), boss(long * 3 + "CLOSING-LONGER", [report(long + "REPORT-C")]),
        user("问四"), boss("CLOSING-QUESTION？", [report(long + "REPORT-D")]),
        user("问五"), boss("CLOSING-AFTER-FAILURE", [report(long + "REPORT-FAILED", ok=False)]),
    ]

    page = browser.new_page(locale="zh-CN", viewport={"width": 1280, "height": 860})
    errors = []
    page.on("pageerror", lambda err: errors.append(str(err)))
    try:
        page.goto(base)
        page.wait_for_selector("header .gah-sw-chip")
        thread = page.locator("#thread")
        for shown in ("REPORT-A", "REPORT-B", "CLOSING-AFTER-WORK", "REPORT-C", "CLOSING-LONGER",
                      "REPORT-D", "CLOSING-QUESTION", "CLOSING-AFTER-FAILURE"):
            pw.expect(thread).to_contain_text(shown)
        pw.expect(thread).not_to_contain_text("RECAP-HIDDEN")
        pw.expect(thread).not_to_contain_text("REPORT-FAILED")
        # Copy yields what the chat shows, not the recap it left out.
        page.evaluate("""() => Object.defineProperty(navigator, 'clipboard', {configurable: true,
            value: {writeText: async text => { window.__copied = text; }}})""")
        first = thread.locator(".msg.assistant").first
        first.hover()
        first.get_by_role("button", name="复制回复").click()
        page.wait_for_function("() => !!window.__copied")
        copied = page.evaluate("window.__copied")
        assert "REPORT-A" in copied and "RECAP-HIDDEN" not in copied
        assert not errors, errors
    finally:
        page.close()


def test_boss_chat_shows_words_spoken_while_handing_out_work(output_app, browser):
    """An answer written next to tool calls stays visible when the boss then ends silently."""
    fe, _, base = output_app
    sid = fe.sessions.current(light=True)["id"]
    swarm_dir = PLUGINS / "swarm"
    state = _mock_swarm_snapshot(sid)
    state["view"]["questions"] = []
    fe.web.register("swarm", script=swarm_dir / "client.js", style=swarm_dir / "client.css", order=37, routes={})
    fe.ctx.on("web.snapshot", lambda data, nxt: nxt({**data, "swarm": state}))

    def tool(name, **args):
        return {"id": name, "name": name, "args": args, "status": "done", "ok": True, "data": "ok"}

    def user(text):
        return {"role": "user", "status": "done", "text": text}

    def wake(n):
        return {"role": "user", "status": "done", "source": "swarm",
                "text": f"[Swarm] 1 new message(s) for boss\n#{n} From 下载员: ok"}

    def boss(*turns, notes=(), status="done"):
        return {"role": "assistant", "status": status, "text": "", "notes": list(notes), "turns": [
            {"turn": i, "status": "done", "reply": reply, "tools": list(tools)}
            for i, (reply, tools) in enumerate(turns, 1)]}

    send, end = tool("swarm_send", to="下载员", message="换选题"), tool("swarm_end_turn")
    report = tool("swarm_report", text="这是一段足够长的正式汇报内容，用来和后面的复述区分 REPORT")
    files = {"kind": "files", "turn": 2, "text": "~ RULES.md", "data": {"base": "/tmp", "files": [
        {"path": "/tmp/RULES.md", "display": "RULES.md", "added": 1, "removed": 0, "diff": "@@ -1 +1,2 @@\n a\n+b"}]}}
    fe.messages = [
        user("都不发，换选题"), boss(("ANSWER-MID", [send]), ("", [tool("code_run")]), ("", [end]), notes=[files]),
        wake(1), boss(("WAKE-QUIET", [send]), ("", [end])),
        wake(2), boss(("BEFORE-STEER", [send]), ("AFTER-STEER", [send]), ("", [end]),
                      notes=[{"kind": "steer", "turn": 1, "text": "先别发"}]),
        user("进度"), boss(("NARRATE", [report]), ("RECAP", [send]), ("", [end])),
        user("继续"), boss(("LIVE-MID", [send]), status="running"),
    ]

    page = browser.new_page(locale="zh-CN", viewport={"width": 1280, "height": 860})
    errors = []
    page.on("pageerror", lambda err: errors.append(str(err)))
    try:
        page.goto(base)
        page.wait_for_selector("header .gah-sw-chip")
        thread = page.locator("#thread")
        for shown in ("ANSWER-MID", "AFTER-STEER", "REPORT", "LIVE-MID"):
            pw.expect(thread).to_contain_text(shown)
        for hidden in ("WAKE-QUIET", "BEFORE-STEER", "NARRATE", "RECAP"):
            pw.expect(thread).not_to_contain_text(hidden)
        first = thread.locator(".msg.assistant").first
        text = first.inner_text()
        assert text.count("ANSWER-MID") == 1
        assert text.index("ANSWER-MID") < text.index("修改的文件")
        assert not errors, errors
    finally:
        page.close()


def test_boss_chat_follows_the_recorded_audience(output_app, browser):
    """A turn marked by the worker shows by its mark, even where the rules for old turns disagree."""
    fe, _, base = output_app
    sid = fe.sessions.current(light=True)["id"]
    swarm_dir = PLUGINS / "swarm"
    state = _mock_swarm_snapshot(sid)
    state["view"]["questions"] = []
    fe.web.register("swarm", script=swarm_dir / "client.js", style=swarm_dir / "client.css", order=37, routes={})
    fe.ctx.on("web.snapshot", lambda data, nxt: nxt({**data, "swarm": state}))

    def tool(name, **args):
        return {"id": name, "name": name, "args": args, "status": "done", "ok": True, "data": "ok"}

    def user(text):
        return {"role": "user", "status": "done", "text": text}

    def boss(*turns):
        return {"role": "assistant", "status": "done", "text": "", "turns": [
            {"turn": i, "status": "done", "reply": reply, "tools": tools, **({"audience": mark} if mark else {})}
            for i, (reply, tools, mark) in enumerate(turns, 1)]}

    send, end = tool("swarm_send", to="下载员", message="换选题"), tool("swarm_end_turn")
    report = tool("swarm_report", text="这是一段足够长的正式汇报内容，用来和后面的复述区分 REPORT")
    wake = {"role": "user", "status": "done", "source": "swarm",
            "text": "[Swarm] 1 new message(s) for boss\n#1 From 下载员: ok"}
    fe.messages = [
        user("一"), boss(("MID-USER", [send], "user"), ("MID-PROCESS", [send], "process"), ("", [end], None)),
        user("二"), boss(("", [report], None), ("CLOSE-USER", [end], "user")),
        user("三"), boss(("OLD-MID", [send], None), ("CLOSE-PROCESS", [end], "process")),
        wake, boss(("WAKE-MID", [send], "user"), ("WAKE-CLOSE", [end], "process")),
    ]

    page = browser.new_page(locale="zh-CN", viewport={"width": 1280, "height": 860})
    errors = []
    page.on("pageerror", lambda err: errors.append(str(err)))
    try:
        page.goto(base)
        page.wait_for_selector("header .gah-sw-chip")
        thread = page.locator("#thread")
        for shown in ("MID-USER", "REPORT", "CLOSE-USER", "OLD-MID", "WAKE-MID"):
            pw.expect(thread).to_contain_text(shown)
        for hidden in ("MID-PROCESS", "CLOSE-PROCESS", "WAKE-CLOSE"):
            pw.expect(thread).not_to_contain_text(hidden)
        assert not errors, errors
    finally:
        page.close()


def test_board_shows_waiting_tasks_with_reason_and_resumes_them(output_app, browser, tmp_path):
    fe, _, base = output_app
    swarm_dir = PLUGINS / "swarm"
    sid = fe.sessions.current(light=True)["id"]
    thread_ops = []
    fe.web.register(
        "swarm", script=swarm_dir / "client.js", style=swarm_dir / "client.css", order=37,
        routes={
            ("POST", "thread"): lambda req: (thread_ops.append(req.get("body") or {}), (200, {"ok": True}))[1],
            ("POST", "thread_messages"): lambda req: (200, {"thread": "", "total": 0, "messages": []}),
        },
    )

    def snapshot(data, nxt):
        snap = _mock_swarm_snapshot(sid)
        task = next(t for t in snap["view"]["threads"] if t["id"] == "0615-plan")
        task.update(status="waiting", waiting_on="运营", resume_when="复盘数据发来")
        data["swarm"] = snap
        return nxt(data)

    fe.ctx.on("web.snapshot", snapshot)
    page = browser.new_page(locale="zh-CN", viewport={"width": 1280, "height": 860})
    errors = []
    page.on("pageerror", lambda err: errors.append(str(err)))
    try:
        page.goto(base)
        page.locator("header .gah-sw-chip").click()
        page.locator(".gah-sw-pop button", has_text="团队动态").click()
        page.wait_for_selector(".gah-sw-split")
        page.locator(".gah-sw-collapse-btn").click()
        card = page.locator(".gah-sw-col[data-column='waiting'] .gah-sw-kcard[data-thread='0615-plan']")
        pw.expect(card).to_contain_text("在等：运营 · 唤起条件：复盘数据发来")
        page.screenshot(path=os.environ.get("SWARM_BOARD_SHOT") or str(tmp_path / "board.png"))
        card.get_by_text("恢复推进").click()
        page.wait_for_timeout(300)
        assert any(op.get("thread") == "0615-plan" and op.get("status") == "in_progress" for op in thread_ops)
        assert not errors
    finally:
        page.close()
