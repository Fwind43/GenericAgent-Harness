"""Optional browser acceptance for native workspace/project extensions; no model calls."""
import os
import re
from pathlib import Path

import pytest

pw = pytest.importorskip("playwright.sync_api")
from tests.test_ui_web_output_browser import browser  # noqa: F401
from tests.test_ui_workspaces import workspace_app  # noqa: F401
from tests.test_ui_web import _req, _wait_idle


def screenshot(page, name):
    target = os.environ.get("GAH_WORKSPACE_ARTIFACTS")
    if target:
        path = Path(target)
        path.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(path / (name + ".png")), full_page=True)


def test_project_pin_toggle_and_reload(workspace_app, browser, tmp_path):
    _, _, ws, base = workspace_app
    status, first = _req(base + "api/p/web-workspaces", {
        "action": "create", "name": "alpha", "workspace": str(tmp_path),
    })
    assert status == 200
    pid = first["scope"]["project_id"]
    status, second = _req(base + "api/p/web-workspaces", {
        "action": "create", "name": "beta", "workspace": str(tmp_path),
    })
    assert status == 200
    # Fixed timestamps make the default order independent of clock resolution.
    with ws.sessions._db() as db:
        db.execute("UPDATE projects SET updated=1 WHERE id=?", (pid,))
        db.execute("UPDATE projects SET updated=2 WHERE id=?", (second["scope"]["project_id"],))
    page = browser.new_page(locale="en-US", viewport={"width": 1280, "height": 820})
    try:
        page.goto(base)
        groups = page.locator(".gah-group.project")
        alpha = page.locator(f'.gah-group.project[data-key="p:{pid}"]')
        pw.expect(groups.first.locator(".gah-group-name")).to_have_text("beta")
        alpha.locator(".gah-group-head").hover()
        alpha.locator(".gah-project-pin").click()
        pw.expect(groups.first.locator(".gah-group-name")).to_have_text("alpha")
        pw.expect(alpha.locator(".gah-project-pin")).to_have_attribute("aria-pressed", "true")
        state = _req(base + "api/state")[1]
        assert state["session_id"] == second["session_id"]
        assert state["scope"]["project_id"] == second["scope"]["project_id"]
        page.reload()
        pw.expect(groups.first.locator(".gah-group-name")).to_have_text("alpha")
        alpha.locator(".gah-project-pin").click()
        pw.expect(groups.first.locator(".gah-group-name")).to_have_text("beta")
        pw.expect(alpha.locator(".gah-project-pin")).to_have_attribute("aria-pressed", "false")
        state = _req(base + "api/state")[1]
        assert state["session_id"] == second["session_id"]
        assert state["scope"]["project_id"] == second["scope"]["project_id"]
    finally:
        page.close()


def test_workspace_editor_lifecycle_and_responsive_themes(workspace_app, browser, tmp_path):
    _, _, _, base = workspace_app
    page = browser.new_page(locale="zh-CN", viewport={"width": 1280, "height": 820})
    page.set_default_timeout(6000)
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    try:
        page.goto(base)
        box = page.locator(".gah-sessions")
        pw.expect(box).to_be_visible()
        pw.expect(box.locator(".gah-group.project")).to_have_count(0)
        pw.expect(box.locator(".gah-group.recent.current")).to_have_count(1)  # f13e165: no-project chats live in "recent"
        # 1fc5a8e removed the scope chip; a new chat now shows a project picker and a directory button
        pick = page.locator(".gah-scope-pick select")
        dirbtn = page.locator(".gah-scope-dir")
        pw.expect(pick).to_be_visible()
        pw.expect(pick).to_have_value("")
        screenshot(page, "desktop-empty")
        create = box.get_by_role("button", name="\u65b0\u5efa\u9879\u76ee", exact=True)
        create.click()
        dialog = page.locator(".gah-ws-dialog")
        dialog.locator('[name="name"]').fill("Alpha \u9879\u76ee")
        dialog.locator('[name="workspace"]').fill(str(tmp_path / "not-present"))
        dialog.locator('button[type="submit"]').click()
        pw.expect(dialog.locator('[role="alert"]')).not_to_be_empty()
        pw.expect(dialog).to_be_visible()
        dialog.locator('[name="workspace"]').fill(str(tmp_path))
        dialog.locator('button[type="submit"]').click()
        pw.expect(dialog).not_to_be_visible()
        pw.expect(box.locator(".gah-group.current .gah-group-name")).to_have_text("Alpha \u9879\u76ee")
        pw.expect(box.locator(".gah-group.current .gah-sess-items")).to_be_visible()
        pw.expect(pick.locator("option:checked")).to_have_text("Alpha \u9879\u76ee")
        scope = _req(base + "api/state")[1]["scope"]
        project_id = scope["project_id"]
        assert scope["workspace"] == str(tmp_path.resolve())
        assert scope["project"]["name"] == "Alpha \u9879\u76ee"
        pw.expect(dialog.locator('[name="rules"], [name="memory"]')).to_have_count(0)
        page.reload()
        pw.expect(box.locator(".gah-group.project.current")).to_have_count(1)
        edit = box.locator(".gah-group.current").get_by_role("button", name=re.compile("^\u9879\u76ee\u8bbe\u7f6e"))
        box.locator(".gah-group.current .gah-group-head").hover()  # group actions only show on hover
        edit.click()
        pw.expect(dialog.locator('[name="project_id"]')).to_have_value(project_id)
        pw.expect(dialog.locator('[name="project_id"]')).to_have_attribute("readonly", "")
        # f13e165 made the project directory optional and editable after creation
        pw.expect(dialog.locator('[name="workspace"]')).to_be_editable()
        pw.expect(dialog.locator('[name="workspace"]')).to_have_value(str(tmp_path.resolve()))
        dialog.locator('[name="name"]').fill("Alpha renamed")
        dialog.locator('button[type="submit"]').click()
        pw.expect(dialog).not_to_be_visible()
        assert _req(base + "api/state")[1]["scope"]["project"]["name"] == "Alpha renamed"
        palettes = set()
        for width in (1280, 390):
            page.set_viewport_size({"width": width, "height": 820})
            for theme in ("light", "dark", "warm"):
                # Narrow screens fold the header controls into the "more" menu (09076a2).
                if not page.locator("#theme").is_visible():
                    page.locator(".gah-head-more").click()
                page.locator("#theme").select_option(theme)
                pw.expect(page.locator("html")).to_have_attribute("data-theme", theme)
                palettes.add(page.evaluate("getComputedStyle(document.body).backgroundColor"))
                if width == 390:
                    page.locator("#sideOpen").click()
                    page.wait_for_timeout(220)
                pw.expect(create).to_be_visible()
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
                screenshot(page, f"{width}-{theme}-sidebar")
                box.locator(".gah-group.current .gah-group-head").hover()  # group actions only show on hover
                edit.click()
                pw.expect(dialog).to_be_visible()
                pw.expect(dialog.locator('[name="name"]')).to_have_value("Alpha renamed")
                # mobile dialogs slide in (gah-sheet-in, translateY 24px); measure the settled box
                dialog.evaluate("e => Promise.all(e.getAnimations().map(a => a.finished))")
                geometry = dialog.evaluate("e => {const r=e.getBoundingClientRect();return {left:r.left,right:r.right,top:r.top,bottom:r.bottom,w:innerWidth,h:innerHeight,overflow:e.scrollWidth-e.clientWidth}}")
                assert geometry["left"] >= 0 and geometry["right"] <= geometry["w"] + 1, geometry
                assert geometry["top"] >= 0 and geometry["bottom"] <= geometry["h"] + 1, geometry
                assert geometry["overflow"] <= 1, geometry
                screenshot(page, f"{width}-{theme}-editor")
                dialog.get_by_role("button", name="\u53d6\u6d88", exact=True).click()
                pw.expect(dialog).not_to_be_visible()
                if width == 390:
                    page.keyboard.press("Escape")
                    page.wait_for_timeout(220)
                bar = page.locator(".gah-scope-bar")
                pw.expect(bar).to_be_visible()
                assert bar.evaluate("e => e.scrollWidth <= e.clientWidth + 1")
        assert len(palettes) == 3, palettes
        page.set_viewport_size({"width": 1280, "height": 820})
        pick.select_option("")
        pw.expect(pick).to_have_value("")
        assert _req(base + "api/state")[1]["scope"]["project"] is None
        # slash commands: completion menu, enter by name, exit; nothing is sent to the model
        composer = page.locator("#input")
        composer.fill("/pro")
        pw.expect(page.locator(".gah-slash-item")).to_have_count(1)
        composer.fill("/project alpha")
        pw.expect(page.locator(".gah-slash-item").first).to_have_text(re.compile("Alpha"))
        composer.press("Enter")
        pw.expect(pick).to_have_value(project_id)
        pw.expect(composer).to_have_value("")
        state = _req(base + "api/state")[1]
        assert state["scope"]["project_id"] == project_id and state["messages"] == []
        composer.fill("/project off")
        composer.press("Enter")
        pw.expect(pick).to_have_value("")
        composer.fill("/project nope")
        page.locator("#form").evaluate("f => f.requestSubmit()")
        pw.expect(page.locator("#notice")).to_contain_text("nope")
        assert _req(base + "api/state")[1]["messages"] == []
        dirbtn.click()
        another = tmp_path / "another"
        another.mkdir()
        dialog.locator('[name="workspace"]').fill(str(another))
        dialog.locator('button[type="submit"]').click()
        pw.expect(dialog).not_to_be_visible()
        pw.expect(dirbtn.locator("b")).to_have_text("another")
        pw.expect(dirbtn).to_have_attribute("title", re.compile(re.escape(str(another.resolve()))))
        assert _req(base + "api/run", {"task": "wait"})[0] == 202
        pw.expect(create).to_be_disabled()
        pw.expect(dirbtn).to_have_count(0)  # hidden while a run is active
        assert _req(base + "api/abort", {})[0] == 202
        _wait_idle(base)
        pw.expect(create).to_be_enabled()
        assert not errors, errors
    finally:
        page.close()


def test_sidebar_groups_sessions_by_scope(workspace_app, browser, tmp_path):
    _, _, _, base = workspace_app
    url = base + "api/p/web-workspaces"
    alpha = tmp_path / "alpha"
    alpha.mkdir()
    created = _req(url, {"action": "create", "name": "Alpha", "workspace": str(alpha)})
    assert created[0] == 200, created
    project_id = created[1]["scope"]["project_id"]
    assert _req(url, {"action": "select"})[0] == 200
    page = browser.new_page(locale="zh-CN", viewport={"width": 1280, "height": 820})
    page.set_default_timeout(6000)
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    try:
        page.goto(base)
        box = page.locator(".gah-sessions")
        current = box.locator(".gah-group.current")
        project = box.locator(".gah-group.project")
        pw.expect(current).to_have_count(1)
        pw.expect(current).to_have_class(re.compile(r"\brecent\b"))
        pw.expect(current.locator(".gah-sess-items")).to_be_visible()
        pw.expect(project.locator(".gah-group-name")).to_have_text("Alpha")
        pw.expect(project.locator(".gah-sess-items")).to_be_hidden()
        project.locator(".gah-group-head").hover()  # group actions only show on hover
        project.get_by_role("button", name=re.compile("^\u65b0\u5efa\u5bf9\u8bdd")).click()
        pw.expect(project).to_have_class(re.compile("current"))
        pw.expect(project.locator(".gah-sess-items .gah-sess-row.current")).to_have_count(1)
        state = _req(base + "api/state")[1]
        assert state["scope"]["project_id"] == project_id
        assert state["scope"]["workspace"] == str(alpha.resolve())
        toggle = project.locator(".gah-group-toggle")
        toggle.click()
        pw.expect(project.locator(".gah-sess-items")).to_be_hidden()
        pw.expect(toggle).to_have_attribute("aria-expanded", "false")
        page.reload()
        pw.expect(box.locator(".gah-group.project .gah-sess-items")).to_be_hidden()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
        screenshot(page, "sidebar-groups")
        assert not errors, errors
    finally:
        page.close()


def test_english_locale_has_no_chinese_ui_text(workspace_app, browser, tmp_path):
    _, _, _, base = workspace_app
    page = browser.new_page(locale="en-US", viewport={"width": 1280, "height": 820})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    try:
        page.goto(base)
        page.locator(".gah-sessions").wait_for()
        page.wait_for_timeout(300)
        text = page.evaluate("""() => [...document.body.querySelectorAll('*')].filter(e => e.id !== 'langBtn' && !e.children.length && !['SCRIPT','STYLE'].includes(e.tagName) && !e.closest('.gah-ws-path')).map(e => e.innerText || '').join(' ') + ' ' + [...document.querySelectorAll(
            '[title],[placeholder],[aria-label]')].filter(e => e.id !== 'langBtn').map(e => [e.title, e.placeholder,
            e.getAttribute('aria-label')].join(' ')).join(' ')""")
        assert page.evaluate("document.documentElement.lang") == "en"
        text = text.replace(str(tmp_path), "")  # the OS user name in temp paths is data, not UI copy
        found = re.findall("[\u4e00-\u9fff]+", text)
        assert found == [], found
        assert errors == []
    finally:
        page.close()


def test_project_list_pages_and_collapse_stays_reachable(workspace_app, browser, tmp_path):
    _, _, _, base = workspace_app
    total = 30
    for i in range(total):
        status, _ = _req(base + "api/p/web-workspaces", {
            "action": "create", "name": f"proj-{i:02d}", "workspace": str(tmp_path),
        })
        assert status == 200
    page = browser.new_page(locale="en-US", viewport={"width": 1280, "height": 600})
    try:
        page.goto(base)
        section = page.locator('.gah-sess-section[data-section="projects"]')
        groups = section.locator(".gah-group.project")
        more = section.get_by_role("button", name=re.compile(r"^Show more projects"))
        fewer = section.get_by_role("button", name="Show fewer projects")
        pw.expect(more).to_be_visible()
        pw.expect(fewer).to_have_count(0)
        first = groups.count()
        assert 0 < first < total
        pw.expect(more).to_have_text(f"Show more projects ({total - first} more)")
        more.click()
        second = min(total, first + max(first, 10))
        pw.expect(groups).to_have_count(second)
        # One click no longer expands everything, and collapse is offered right away.
        assert second < total
        pw.expect(fewer).to_be_visible()
        assert section.locator(".gah-sess-more-bar").evaluate("e => getComputedStyle(e).position") == "sticky"
        while more.count():
            more.click()
        pw.expect(groups).to_have_count(total)
        pw.expect(fewer).to_be_in_viewport()
        fewer.click()
        pw.expect(groups).to_have_count(first)
        pw.expect(fewer).to_have_count(0)
        pw.expect(more).to_be_visible()
    finally:
        page.close()
