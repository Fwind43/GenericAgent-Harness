import time
from playwright.sync_api import sync_playwright

with sync_playwright() as pw:
    def ready(version, timeout=150):
        end = time.monotonic() + timeout
        last = None
        while time.monotonic() < end:
            try:
                browser = pw.chromium.connect_over_cdp("http://127.0.0.1:9222", timeout=4000)
                for ctx in browser.contexts:
                    for page in ctx.pages:
                        if page.url.startswith("http://127.0.0.1:"):
                            last = page.evaluate("window.gahDesktop?.updates.state()")
                            if last and last["shellVersion"] == version and last["packaged"]:
                                return page, last
            except Exception as e:
                last = str(e)
            time.sleep(3)
        raise RuntimeError(f"Did not observe {version}: {last}")

    page, before = ready("0.1.0-beta.6")
    page.evaluate("gahDesktop.updates.configure({autoCheck:false})")
    state = page.evaluate("gahDesktop.updates.check()")
    print("pre-upgrade", state, flush=True)
    offer = state["shellUpdate"]
    assert offer["kind"] == "shell" and offer["version"].lstrip("v") == "0.1.0-beta.7"
    page.evaluate("() => {setTimeout(() => gahDesktop.updates.installShell(), 100); return true}")
    _, after = ready("0.1.0-beta.7", 240)
    assert after["settingsFile"] == before["settingsFile"] and after["autoCheck"] is False
    print("post-upgrade", after, flush=True)
