"""Optional browser acceptance for native workspace/project extensions; no model calls."""
import os
import re
import time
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
                if width == 390:  # phones fold the project actions into one menu
                    box.locator(".gah-group.current .gah-group-menu .gah-sess-more-btn").click()
                    box.get_by_role("menuitem", name="\u9879\u76ee\u8bbe\u7f6e").click()
                else:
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


@pytest.mark.parametrize("width", [393, 340])
def test_mobile_sidebar_rows_and_project_menu(workspace_app, browser, tmp_path, width):
    _, _, ws, base = workspace_app
    status, state = _req(base + "api/p/web-workspaces", {
        "action": "create", "name": "a-project-with-a-rather-long-name", "workspace": str(tmp_path),
    })
    assert status == 200
    pid = state["scope"]["project_id"]
    now = time.time()
    rows = [("tagged", "A long chat title that needs the whole first line", pid, "", 0, now - 7200),
            ("plain", "Another long chat title without any project tag", "", "", 0, now - 300),
            ("pinned", "Pinned parent chat with a long title and children", pid, "", now, now - 60),
            ("child", "Child", pid, "pinned", 0, now - 60)]
    rows += [(f"old{i}", f"Older chat {i:02d}", "", "", 0, now - 90000 - i) for i in range(20)]
    with ws.sessions._db() as db:
        for sid, title, project, parent, pinned, updated in rows:
            db.execute("INSERT INTO sessions (id,title,updated,messages,state,deleted,project_id,parent_id,pinned,read_at)"
                       " VALUES (?,?,?,'[]','{}',0,?,?,?,?)", (sid, title, updated, project, parent, pinned, now))
    page = browser.new_page(locale="en-US", viewport={"width": width, "height": 852}, has_touch=True, is_mobile=True)
    try:
        page.goto(base)
        page.locator("#sideOpen").click()
        page.locator(".sidebar").evaluate("e => Promise.all(e.getAnimations().map(a => a.finished))")
        recent = page.locator(".gah-group.recent")
        for title in (rows[0][1], rows[1][1], rows[2][1]):
            row = recent.locator(".gah-sess-row", has_text=title)
            pw.expect(row).to_have_count(1)
            box = row.evaluate("""e => {
                const r = s => e.querySelector(s)?.getBoundingClientRect(), t = r('.gah-sess-title'), a = r('.gah-sess-age'), o = r('.gah-sess-open');
                return {row: e.getBoundingClientRect().width, title: t.width, titleBottom: t.bottom, ageTop: a.top, ageRight: a.right, openRight: o.right};
            }""")
            assert box["ageTop"] >= box["titleBottom"] - 1, box  # details sit under the title
            assert box["title"] >= box["row"] * .55, box
            assert box["ageRight"] <= box["openRight"], box
        screenshot(page, f"mobile-sidebar-{width}")
        head = page.locator(f'.gah-group.project[data-key="p:{pid}"] .gah-group-head')
        assert head.locator("button:visible").count() == 3  # toggle, new chat, more
        # An unpinned project shows its name and chat count only.
        assert head.locator(".gah-group-toggle").evaluate("e => e.textContent") == "a-project-with-a-rather-long-name4"
        head.locator(".gah-sess-more-btn").click()
        menu = head.get_by_role("menu")
        pw.expect(menu).to_be_in_viewport(ratio=1)
        assert menu.locator(".danger").evaluate("e => getComputedStyle(e).borderTopWidth") == "0px"
        screenshot(page, f"mobile-project-menu-{width}")
        menu.get_by_role("menuitem", name="Pin", exact=True).click()
        pw.expect(menu).to_have_count(0)
        pw.expect(head.locator(".gah-group-pinned")).to_be_visible()
        more = recent.get_by_role("button", name=re.compile(r"^Show more chats"))
        more.scroll_into_view_if_needed()
        assert more.bounding_box()["height"] >= 40
        # While stuck, the bar sits on the bottom edge: no chat row peeks out below it.
        gap = page.evaluate("""() => document.querySelector('.side-body').getBoundingClientRect().bottom
            - document.querySelector('.gah-group.recent .gah-sess-more-bar').getBoundingClientRect().bottom""")
        assert abs(gap) <= 1, gap
        screenshot(page, f"mobile-more-{width}")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
        page.set_viewport_size({"width": 1280, "height": 820})
        pw.expect(head.locator(".gah-group-menu")).to_be_hidden()
        assert recent.locator(".gah-sess-meta").first.evaluate("e => getComputedStyle(e).display") == "contents"
    finally:
        page.close()


@pytest.mark.parametrize("width", [393, 340])
def test_mobile_menu_composer_and_settings(workspace_app, browser, width):
    base = workspace_app[-1]
    page = browser.new_page(locale="zh-CN", viewport={"width": width, "height": 852}, has_touch=True, is_mobile=True)
    fits = "document.documentElement.scrollWidth <= innerWidth + 1"
    try:
        page.goto(base)
        send = page.locator("#send")
        pw.expect(send).to_be_visible()
        assert send.bounding_box()["height"] >= 36
        pick = page.locator(".gah-scope-pick").first
        pw.expect(pick).to_be_visible()
        assert pick.bounding_box()["height"] >= 34
        # The "more" menu shows a labelled, full-width theme row.
        page.locator(".gah-head-more").click()
        theme = page.locator('.gah-head-slot.open span[data-gah-plugin="web-theme"]')
        pw.expect(theme).to_be_visible()
        assert theme.bounding_box()["height"] >= 44
        assert "\u4e3b\u9898" in theme.evaluate("e => getComputedStyle(e, '::after').content")
        assert page.evaluate(fits)
        page.reload()
        pw.expect(send).to_be_visible()
        page.locator("#sideOpen").click()
        page.locator(".side-foot button").filter(has_text="\u8bbe\u7f6e").first.click()
        dialog = page.locator(".gah-settings-dialog[open]")
        pw.expect(dialog).to_be_visible()
        for button in dialog.locator(".gah-lang-options button").all():
            assert button.bounding_box()["height"] >= 34
        dialog.locator(".gah-settings-nav button").filter(has_text="\u65e5\u5fd7").click()
        bar = dialog.locator(".gah-log-toolbar")
        pw.expect(bar).to_be_visible()
        # Follow switch, refresh and copy share the last toolbar row.
        middles = bar.evaluate("""e => [...e.querySelectorAll('.gah-log-follow,.gah-update-btn')].map(x => {
            const r = x.getBoundingClientRect(); return r.top + r.height / 2;
        })""")
        assert len(middles) == 3 and max(middles) - min(middles) <= 2, middles
        assert page.evaluate(fits)
        screenshot(page, f"mobile-logs-{width}")
    finally:
        page.close()
