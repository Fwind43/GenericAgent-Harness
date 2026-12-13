"""Real-browser regression for the swarm Members panel layout (issue #31).

Run with: uv run --frozen --extra dev --with playwright==1.64.1 pytest tests/test_ui_swarm_members_browser.py
"""
import pytest

pw = pytest.importorskip("playwright.sync_api")

from tests.test_frontend import PLUGINS
from tests.test_ui_web_output_browser import browser, output_app  # noqa: F401


def _mock_swarm_snapshot(sid: str) -> dict:
    return {
        "enabled": [sid],
        "members": {},
        "current": sid,
        "running": 2,
        "limits": {"max_concurrent": 3, "global_max": 6},
        "persistence_error": None,
        "view": {
            "id": sid,
            "me": "coordinator",
            "enabled": True,
            "awaiting_user": False,
            "paused": None,
            "coordinator": {
                "name": "coordinator",
                "session": sid,
                "model": "acp:agy:gemini-4-neon",
                "effort": "high",
                "status": "idle",
                "runs": 5,
            },
            "members": [
                {
                    "name": "clip-judge",
                    "role": "\u526a\u8f91\u8bc4\u5ba1\uff08\u4e25\u683c\u628a\u5173\u8282\u594f\u3001\u60c5\u7eea\u94a9\u5b50\u4e0e\u53d9\u4e8b\u8fde\u8d2f\u6027\uff09",
                    "session": "s-clip",
                    "groups": ["review"],
                    "model": "acp:agy:gemini-4-neon",
                    "effort": "high",
                    "status": "running",
                    "elapsed": 23.0,
                    "runs": 4,
                    "brief": "\u8d1f\u8d23\u5ba1\u6838\u6210\u7247\u526a\u8f91\u8282\u594f\u4e0e\u9ad8\u5149\u94a9\u5b50\u3002",
                },
                {
                    "name": "story-writer",
                    "role": "\u7f16\u5267\uff08\u6df1\u5ea6\u6316\u6398\u770b\u70b9\u4e0e\u6545\u4e8b\u6df7\u526a\u7ed3\u6784\uff0c\u517c\u987e\u8282\u594f\u63a7\u5236\uff09",
                    "session": "s-story",
                    "groups": ["content"],
                    "model": "acp:agy:claude-opus-4-6-thinking",
                    "effort": "high",
                    "status": "running",
                    "elapsed": 142.0,
                    "stall": True,
                    "branch": "swarm/story-writer",
                    "runs": 3,
                },
                {
                    "name": "extremely-long-specialist-member-handle-name",
                    "role": "\u8d44\u6599\u6838\u9a8c\u4e0e\u4e8b\u5b9e\u6821\u51c6\u4e13\u5458",
                    "session": "s-long",
                    "groups": ["qa", "review"],
                    "model": "openai:gpt-5.4-codex-preview",
                    "effort": "medium",
                    "status": "idle",
                    "runs": 2,
                },
                {
                    "name": "audio-mixer",
                    "role": "\u97f3\u9891\u6df7\u97f3\u4e0e\u65c1\u767d\u8282\u594f\u4f18\u5316",
                    "session": "s-audio",
                    "groups": [],
                    "model": "acp:agy:gemini-4-neon",
                    "effort": "low",
                    "status": "recovering",
                    "recovery": {"attempt": 1, "limit": 3},
                    "pending": 2,
                    "runs": 1,
                },
                {
                    "name": "qa-auditor",
                    "role": "\u6210\u7247\u8d28\u91cf\u5ba1\u8ba1",
                    "session": "s-qa",
                    "groups": [],
                    "model": None,
                    "effort": None,
                    "status": "error",
                    "error": "Worker timed out after 300s",
                    "runs": 1,
                },
            ],
            "groups": {
                "review": ["clip-judge", "extremely-long-specialist-member-handle-name"],
                "content": ["story-writer"],
                "qa": ["extremely-long-specialist-member-handle-name"],
            },
            "posts": [],
            "total_posts": 3,
            "edges": [],
            "wakes": 4,
            "tasks": [],
            "pins": [],
            "escalated": [],
        },
    }


@pytest.fixture
def swarm_app(output_app):
    fe, _, base = output_app
    swarm_dir = PLUGINS / "swarm"
    sid = fe.sessions.current(light=True)["id"]
    fe.web.register(
        "swarm",
        script=swarm_dir / "client.js",
        style=swarm_dir / "client.css",
        order=37,
        routes={
            ("POST", "templates"): lambda req: (200, {"templates": []}),
            ("POST", "models"): lambda req: (200, {"models": [], "acp_agents": []}),
        },
    )

    def snapshot(data, nxt):
        data["swarm"] = _mock_swarm_snapshot(sid)
        return nxt(data)

    fe.ctx.on("web.snapshot", snapshot)
    return fe, base


def _open_members(browser, base, *, width=1280, height=860, theme="light"):
    page = browser.new_page(locale="zh-CN", viewport={"width": width, "height": height})
    page.add_init_script(
        f"localStorage.setItem('gah_theme', '{theme}');"
        f"document.documentElement.setAttribute('data-theme', '{theme}');"
    )
    page.goto(base)
    page.wait_for_selector(".gah-sw-chip", state="attached")
    page.evaluate(f"document.documentElement.setAttribute('data-theme', '{theme}')")
    more_btn = page.locator(".gah-head-more")
    if more_btn.is_visible():
        more_btn.click()
    page.locator(".gah-sw-chip").wait_for(state="visible")
    page.locator(".gah-sw-chip").click()
    page.wait_for_selector(".gah-sw")
    page.get_by_role("tab", name="\u6210\u5458").click()
    page.wait_for_selector(".gah-sw-list .gah-sw-member")
    return page


def test_swarm_members_fixed_columns_alignment_and_accessibility(swarm_app, browser):
    _, base = swarm_app
    page = _open_members(browser, base, width=1280, height=860, theme="light")
    try:
        metrics = page.evaluate("""() => {
            const rows = [...document.querySelectorAll('.gah-sw-list .gah-sw-member')];
            return {
                listOverflow: document.querySelector('.gah-sw-list').scrollWidth - document.querySelector('.gah-sw-list').clientWidth,
                rows: rows.map(row => {
                    const handle = row.querySelector('.gah-sw-handle');
                    const top = row.querySelector('.gah-sw-main-top');
                    const detail = row.querySelector('.gah-sw-detail');
                    const modelTag = row.querySelector('.gah-sw-model-tag');
                    const role = row.querySelector('.gah-sw-role');
                    const st = row.querySelector('.gah-sw-st');
                    const stall = row.querySelector('.gah-sw-stall');
                    const dot = row.querySelector('.gah-sw-dot');
                    const openBtn = row.querySelector('.gah-sw-act-open');
                    const stopBtn = row.querySelector('.gah-sw-act-stop');
                    const delBtn = row.querySelector('.gah-sw-act-danger');
                    const rect = el => el ? el.getBoundingClientRect() : null;
                    const hRect = rect(handle);
                    const hStyle = getComputedStyle(handle);
                    return {
                        name: handle.textContent,
                        handleTitle: handle.getAttribute('title'),
                        handleLines: handle.getClientRects().length,
                        handleWhiteSpace: hStyle.whiteSpace,
                        handleHeight: hRect.height,
                        rowHeight: rect(row.querySelector('.gah-sw-row')).height,
                        rowBg: getComputedStyle(row).backgroundColor,
                        hasMeBadge: !!row.querySelector('.gah-sw-me'),
                        topBottom: rect(top).bottom,
                        detailTop: rect(detail).top,
                        detailTitle: detail.getAttribute('title'),
                        roleTitle: role ? role.getAttribute('title') : null,
                        modelText: modelTag ? modelTag.textContent : null,
                        modelTitle: modelTag ? modelTag.getAttribute('title') : null,
                        modelTruncated: modelTag ? modelTag.scrollWidth > modelTag.clientWidth + 1 : false,
                        stRight: Math.round(rect(st).right),
                        stallHeight: stall ? rect(stall).height : null,
                        dotBg: getComputedStyle(dot).backgroundColor,
                        openBtn: openBtn ? {
                            left: Math.round(rect(openBtn).left),
                            title: openBtn.getAttribute('title'),
                            ariaLabel: openBtn.getAttribute('aria-label'),
                        } : null,
                        stopBtn: stopBtn ? {
                            left: Math.round(rect(stopBtn).left),
                            right: Math.round(rect(stopBtn).right),
                            title: stopBtn.getAttribute('title'),
                            ariaLabel: stopBtn.getAttribute('aria-label'),
                            color: getComputedStyle(stopBtn).color,
                        } : null,
                        delBtn: delBtn ? {
                            left: Math.round(rect(delBtn).left),
                            title: delBtn.getAttribute('title'),
                            ariaLabel: delBtn.getAttribute('aria-label'),
                            color: getComputedStyle(delBtn).color,
                        } : null,
                    };
                }),
            };
        }""")

        assert metrics["listOverflow"] <= 1, metrics["listOverflow"]
        rows = metrics["rows"]
        assert len(rows) == 6

        # 1. No member handle wraps; every handle has tooltip and uniform row height.
        row_heights = [r["rowHeight"] for r in rows]
        assert max(row_heights) - min(row_heights) <= 2, row_heights
        for r in rows:
            assert r["handleWhiteSpace"] == "nowrap", r
            assert r["handleHeight"] < 24, r
            assert r["handleTitle"] == r["name"], r
            # Two-line layout: detail sits strictly below top row
            assert r["detailTop"] >= r["topBottom"] - 1, r

        # 2. Model + effort stays fully readable for typical long slugs and always has tooltip.
        clip_row = next(r for r in rows if r["name"] == "@clip-judge")
        assert clip_row["modelText"] == "acp:agy:gemini-4-neon \u00b7 high"
        assert not clip_row["modelTruncated"]
        assert clip_row["modelTitle"] == "acp:agy:gemini-4-neon \u00b7 high"
        assert "\u526a\u8f91\u8bc4\u5ba1" in (clip_row["roleTitle"] or "")

        # 3. Fixed columns: status right edge & each action slot align across all rows.
        st_rights = {r["stRight"] for r in rows}
        assert max(st_rights) - min(st_rights) <= 1, st_rights
        open_lefts = {r["openBtn"]["left"] for r in rows if r["openBtn"]}
        stop_lefts = {r["stopBtn"]["left"] for r in rows if r["stopBtn"]}
        del_lefts = {r["delBtn"]["left"] for r in rows if r["delBtn"]}
        assert max(open_lefts) - min(open_lefts) <= 1, open_lefts
        assert max(stop_lefts) - min(stop_lefts) <= 1, stop_lefts
        assert max(del_lefts) - min(del_lefts) <= 1, del_lefts

        # Stalled badge stays single-line.
        story_row = next(r for r in rows if r["name"] == "@story-writer")
        assert story_row["stallHeight"] is not None and story_row["stallHeight"] < 24

        # 4. Semantic status dot colors are distinct across idle / running / recovering / error.
        by_name = {r["name"]: r for r in rows}
        dot_colors = {
            by_name["@coordinator"]["dotBg"],
            by_name["@clip-judge"]["dotBg"],
            by_name["@audio-mixer"]["dotBg"],
            by_name["@qa-auditor"]["dotBg"],
        }
        assert len(dot_colors) == 4, dot_colors

        # 5. Current-session row uses explicit badge, not a fake gray selection fill.
        assert by_name["@coordinator"]["hasMeBadge"] is True
        assert by_name["@clip-judge"]["hasMeBadge"] is False
        assert by_name["@coordinator"]["rowBg"] == by_name["@clip-judge"]["rowBg"]

        # 6. Action icons have title & aria-label, and stop vs remove are visually distinct & spaced.
        for r in rows:
            for key in ("openBtn", "stopBtn", "delBtn"):
                btn = r[key]
                if btn:
                    assert btn["title"], (r["name"], key)
                    assert btn["ariaLabel"], (r["name"], key)
            if r["stopBtn"] and r["delBtn"]:
                assert r["delBtn"]["left"] - r["stopBtn"]["right"] >= 10, r
                assert r["stopBtn"]["color"] != r["delBtn"]["color"], r

        # 7. Expanding a row marks it open consistently and renders a clean Respawn button.
        member_btn = page.locator(".gah-sw-member").nth(1).locator(".gah-sw-name")
        member_btn.click()
        pw.expect(member_btn).to_have_attribute("aria-expanded", "true")
        pw.expect(page.locator(".gah-sw-member").nth(1)).to_have_class(
            "gah-sw-member open"
        )
        respawn_rect = page.locator(".gah-sw-respawn").bounding_box()
        assert respawn_rect is not None
        assert respawn_rect["width"] >= 70 and respawn_rect["height"] <= 34, respawn_rect
    finally:
        page.close()


def test_swarm_members_mobile_viewport_no_horizontal_overflow(swarm_app, browser):
    _, base = swarm_app
    page = _open_members(browser, base, width=390, height=844, theme="dark")
    try:
        overflow = page.evaluate("""() => {
            const pop = document.querySelector('.gah-sw');
            const list = document.querySelector('.gah-sw-list');
            return {
                popOverflow: pop.scrollWidth - pop.clientWidth,
                listOverflow: list.scrollWidth - list.clientWidth,
                maxHandleHeight: Math.max(...[...document.querySelectorAll('.gah-sw-handle')].map(el => el.getBoundingClientRect().height)),
            };
        }""")
        assert overflow["popOverflow"] <= 1, overflow
        assert overflow["listOverflow"] <= 1, overflow
        assert overflow["maxHandleHeight"] < 24, overflow
    finally:
        page.close()
