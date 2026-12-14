"""Real-browser regression for ui-web token cookie auth across cross-site top-level navigation.

Simulates the desktop / external-link entry flow: starting on a different site
(``http://localhost:<other>/``) and navigating top-level to
``http://127.0.0.1:<port>/?gah_token=<token>`` -> 303 ``/``.
"""
import http.server
import threading

import pytest

pw = pytest.importorskip("playwright.sync_api")

from tests.test_ui_web import _ensure_dist, _start
from tests.test_ui_web_output_browser import browser  # noqa: F401  (fixture)


def _start_cross_site_launcher(entry_url, api_base):
    """Serve a minimal page on a separate local port; visited via ``localhost`` so it is
    cross-site to ``127.0.0.1``."""
    html = (
        "<!doctype html><meta charset='utf-8'>"
        f"<a id='enter' href='{entry_url}'>enter</a>"
        f"<form id='csrf' method='POST' action='{api_base}api/run'>"
        "<input name='task' value='csrf-test'>"
        "<button id='submit-csrf' type='submit'>go</button></form>"
    ).encode("utf-8")

    class LauncherHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(html)))
            self.end_headers()
            self.wfile.write(html)

    srv = http.server.HTTPServer(("127.0.0.1", 0), LauncherHandler)
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, name="test-cross-site", daemon=True)
    thread.start()
    return srv, f"http://localhost:{port}/"


def test_cross_site_top_level_entry_sets_lax_cookie_and_blocks_cross_site_subrequests(tmp_path, browser, monkeypatch):
    rt, fe, off, base = _start(tmp_path)
    _ensure_dist(fe, tmp_path, monkeypatch)
    token = "a" * 32
    fe.set_token(token)
    entry = f"{base}?gah_token={token}"
    launcher, launcher_url = _start_cross_site_launcher(entry, base)

    # Record incoming Cookie headers observed by ui-web on /api/* requests.
    seen_api = []
    orig_serve_get = fe.server.RequestHandlerClass._serve_get
    orig_serve_post = fe.server.RequestHandlerClass._serve_post

    def spy_get(self):
        if self.path.startswith("/api/"):
            seen_api.append(("GET", self.path, bool(self.headers.get("Cookie"))))
        return orig_serve_get(self)

    def spy_post(self):
        if self.path.startswith("/api/"):
            seen_api.append(("POST", self.path, bool(self.headers.get("Cookie")), self.headers.get("Origin")))
        return orig_serve_post(self)

    fe.server.RequestHandlerClass._serve_get = spy_get
    fe.server.RequestHandlerClass._serve_post = spy_post

    try:
        ctx = browser.new_context()
        page = ctx.new_page()
        try:
            responses = []
            page.on("response", lambda r: responses.append((r.status, r.url, r.headers.get("content-type", ""))))

            # Cross-site top-level navigation: localhost -> 127.0.0.1/?gah_token=... -> 303 /
            page.goto(launcher_url, wait_until="domcontentloaded")
            with page.expect_navigation(wait_until="domcontentloaded"):
                page.click("#enter")

            assert page.url == base
            entry_resps = [(st, ct) for st, url, ct in responses if url == entry]
            root_resps = [(st, ct) for st, url, ct in responses if url == base]
            assert entry_resps and entry_resps[0][0] == 303
            assert root_resps and root_resps[0][0] == 200 and root_resps[0][1].startswith("text/html")
            assert page.locator("#root").count() == 1

            # Verify stored cookie properties.
            cookies = [c for c in ctx.cookies(base) if c["name"] == fe.cookie_name]
            assert len(cookies) == 1
            assert cookies[0]["httpOnly"] is True
            assert cookies[0]["sameSite"] == "Lax"

            # Same-origin API call works with the cookie.
            state_status = page.evaluate("() => fetch('/api/state').then(r => r.status)")
            assert state_status == 200

            # Now return to the cross-site origin and verify SameSite=Lax + Origin check still hold.
            seen_api.clear()
            page.goto(launcher_url, wait_until="domcontentloaded")
            page.evaluate(
                "url => fetch(url, { credentials: 'include', mode: 'no-cors' }).catch(() => null)",
                base + "api/state",
            )
            assert any(item == ("GET", "/api/state", False) for item in seen_api), seen_api

            # Cross-site POST form receives no cookie and is rejected with 403.
            seen_api.clear()
            with page.expect_response(lambda r: r.url == base + "api/run") as resp_info:
                page.click("#submit-csrf")
            assert resp_info.value.status == 403
            assert any(item[:3] == ("POST", "/api/run", False) for item in seen_api), seen_api
            assert rt.ctx.get("agent").calls == []
        finally:
            ctx.close()
    finally:
        launcher.shutdown()
        off()
        rt.dispose()


def test_unauthorized_page_renders_html_form_and_signs_in(tmp_path, browser, monkeypatch):
    rt, fe, off, base = _start(tmp_path)
    _ensure_dist(fe, tmp_path, monkeypatch)
    token = "b" * 32
    fe.set_token(token)
    try:
        ctx = browser.new_context()
        page = ctx.new_page()
        try:
            resp = page.goto(base, wait_until="domcontentloaded")
            assert resp is not None and resp.status == 401
            assert resp.headers.get("content-type", "").startswith("text/html")
            assert page.locator("form input[name='gah_token']").is_visible()

            # Wrong token stays 401 HTML and displays an error notice.
            page.fill("input[name='gah_token']", "wrong-token-123456")
            with page.expect_response(lambda r: r.url.startswith(base + "?gah_token=")) as bad_resp:
                page.click("button[type='submit']")
            assert bad_resp.value.status == 401
            assert page.locator(".err").is_visible()

            # Valid token sets SameSite=Lax cookie, redirects to clean /, and loads the app.
            page.fill("input[name='gah_token']", token)
            with page.expect_navigation(wait_until="domcontentloaded"):
                page.click("button[type='submit']")
            assert page.url == base
            assert page.locator("#root").count() == 1
            assert page.evaluate("() => fetch('/api/state').then(r => r.status)") == 200
        finally:
            ctx.close()
    finally:
        off()
        rt.dispose()
