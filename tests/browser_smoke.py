"""Optional actual-browser smoke test; CI installs Playwright Chromium."""

import os
import tempfile
from pathlib import Path
from threading import Thread

from playwright.sync_api import sync_playwright

from jch.demo_server import DemoApplication, create_server


ROOT = Path(__file__).resolve().parents[1]
TOKEN = "browser-test-operator-token-012345"


def run():
    with tempfile.TemporaryDirectory() as tmp:
        app = DemoApplication(Path(tmp) / "demo.sqlite", ROOT / "evals/onboarding_v1.json", TOKEN)
        with create_server(app, port=0) as server:
            thread = Thread(target=server.serve_forever)
            thread.start()
            try:
                with sync_playwright() as p:
                    options = {"headless": True}
                    if os.environ.get("CHROMIUM_PATH"):
                        options["executable_path"] = os.environ["CHROMIUM_PATH"]
                    browser = p.chromium.launch(**options)
                    page = browser.new_page(viewport={"width": 1440, "height": 1080})
                    errors = []
                    page.on("pageerror", lambda error: errors.append(str(error)))
                    page.goto(f"http://127.0.0.1:{server.server_port}/")
                    page.locator("#token").fill(TOKEN)
                    page.get_by_role("button", name="Open console").click()
                    page.locator("#console").wait_for(state="visible")
                    page.locator("#run").click()
                    page.get_by_text("Agent finished; inspect the request before deciding.").wait_for()
                    page.locator("#eval").click()
                    page.get_by_text("Regression evaluation completed.").wait_for()
                    assert page.locator("#metric-eval").inner_text() == "18/18"
                    assert page.locator("#metric-tools").inner_text() == "5"
                    page.set_viewport_size({"width": 390, "height": 844})
                    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
                    page.locator("#revision").fill("Narrowed demo workspace scope")
                    page.locator("#revise-form button").click()
                    page.get_by_text("New version saved. Review the updated payload before deciding.").wait_for()
                    assert page.locator("#version").inner_text() == "2"
                    page.locator("#approve").click()
                    page.get_by_text("Reviewed version approved. No access was granted.").wait_for()
                    assert page.locator("#metric-state").inner_text() == "approved"
                    assert not errors, errors
                    browser.close()
            finally:
                server.shutdown()
                thread.join()


if __name__ == "__main__":
    run()
    print("Browser smoke passed.")
