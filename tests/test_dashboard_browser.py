"""Headless-Chromium walkthrough of the dashboard (needs playwright + chromium; skipped otherwise).
Backend = stdlib dev server running the same service layer; Claude and market data = local MOCKS."""
import os, sys, tempfile, threading, unittest

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

from app import core, desk
from tests.support.base import AppTestCase
from tests.support import dev_server

SHOTS = os.environ.get("FINSWING_SHOTS")


@unittest.skipIf(sync_playwright is None, "playwright not installed")
class DashboardBrowserTests(AppTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.srv = dev_server.make_server()
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.srv.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown(); cls.srv.server_close(); super().tearDownClass()

    def test_full_walkthrough(self):
        with sync_playwright() as p:
            b = p.chromium.launch()
            pg = b.new_page(viewport={"width": 390, "height": 800})
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            pg.on("console", lambda m: errors.append(m.text) if m.type == "error" and "401" not in m.text else None)
            shot = lambda n: SHOTS and pg.screenshot(path=os.path.join(SHOTS, n + ".png"), full_page=True)
            pg.goto(self.url)
            pg.wait_for_selector("#em")
            # wrong login shows an error
            pg.fill("#em", "nobody@example.com"); pg.fill("#pw", "wrongpassword1"); pg.click("#go")
            pg.wait_for_selector(".err"); self.assertIn("Wrong email", pg.inner_text("#am"))
            # register -> logged in as admin
            pg.click("#sw"); pg.fill("#em", "dash@example.com"); pg.fill("#pw", "longpassword123"); pg.click("#go")
            pg.wait_for_selector("#who"); self.assertIn("dash@example.com", pg.inner_text("#who")); self.assertIn("admin", pg.inner_text("#who"))
            pg.wait_for_selector("#tk0 div"); shot("overview")
            self.assertIn("67", pg.inner_text("#tk0"))            # real (mock-provider) BTC price rendered
            # employees: chat with ATLAS
            pg.goto(self.url + "#employees"); pg.wait_for_selector("#q_macro")
            self.assertEqual(pg.locator("[data-send]").count(), 5)
            pg.fill("#q_macro", "What matters this week?"); pg.click("[data-send=macro]")
            pg.wait_for_function("document.querySelector('#chat_macro').innerText.includes('MOCK')")
            self.assertIn("What matters this week?", pg.inner_text("#chat_macro"))
            self.assertNotIn("What matters", pg.inner_text("#chat_chart"))   # independent histories
            shot("employees")
            # market intelligence
            pg.goto(self.url + "#intelligence"); pg.click("#mf"); pg.wait_for_selector("#mo table")
            self.assertIn("BTCUSDT", pg.inner_text("#mo")); self.assertIn("not integrated", pg.inner_text("#view").lower())
            # desk analysis incl. trade plan
            pg.goto(self.url + "#analysis"); pg.wait_for_selector("#go")
            pg.click("summary:has-text('Trade plan')"); pg.select_option("#td", "Long"); pg.fill("#te", "100"); pg.fill("#ts", "95"); pg.fill("#tt", "120")
            pg.click("#go"); pg.wait_for_selector(".decision", timeout=60000)
            txt = pg.inner_text("#ao")
            for needle in ("ATLAS", "NEXUS", "VECTOR", "SENTINEL", "DESK MANAGER", "Disagreements", "[MOCK]", "Computed risk check: APPROVED", "6 Claude calls"):
                self.assertIn(needle, txt)
            self.assertIn("LONG", pg.inner_text(".decision")); shot("analysis")
            # reports list + open + jump to run
            pg.goto(self.url + "#reports"); pg.wait_for_selector("[data-rep]"); pg.click("[data-rep]")
            pg.wait_for_selector("#orun"); self.assertIn("FINSWING DESK REPORT", pg.inner_text("#ro"))
            pg.click("#orun"); pg.wait_for_selector(".decision"); self.assertIn("LONG", pg.inner_text(".decision"))
            # risk calculator (server side)
            pg.goto(self.url + "#risk"); pg.fill("#en", "100"); pg.fill("#sl", "95"); pg.fill("#tp", "103"); pg.click("#calc")
            pg.wait_for_selector(".verdict"); self.assertIn("REJECTED", pg.inner_text("#out")); self.assertIn("below the minimum", pg.inner_text("#out"))
            pg.fill("#tp", "115"); pg.click("#calc"); pg.wait_for_function("document.querySelector('#out').innerText.includes('APPROVED')")
            # journal add/close/delete
            pg.goto(self.url + "#journal"); pg.fill("#ja", "BTCUSDT"); pg.fill("#je", "100"); pg.click("#jadd")
            pg.wait_for_selector("[data-jclose]"); pg.fill("[id^=jx_]", "110"); pg.click("[data-jclose]")
            pg.wait_for_function("document.querySelector('#view').innerText.includes('110')")
            pg.once("dialog", lambda d: d.accept()); pg.click("[data-jdel]"); pg.wait_for_selector("text=No entries yet")
            # sources + live check
            pg.goto(self.url + "#sources"); pg.wait_for_selector("#chk"); self.assertIn("not integrated", pg.inner_text("#view"))
            pg.click("#chk"); pg.wait_for_function("document.body.innerText.includes('verified OK')"); shot("sources")
            # settings: limits + admin tables
            pg.goto(self.url + "#settings"); pg.wait_for_selector("#ssv"); pg.fill("#s2", "0.5"); pg.click("#ssv")
            pg.wait_for_function("document.querySelector('#sm').innerText.includes('saved')")
            self.assertIn("desk_run", pg.inner_text("#view")); self.assertIn("dash@example.com", pg.inner_text("#view"))
            # logout returns to login; token cleared
            pg.click("#lo"); pg.wait_for_selector("#em"); self.assertIsNone(pg.evaluate("localStorage.getItem('fs_token')"))
            self.assertEqual(errors, [])
            b.close()

    def test_xss_is_escaped(self):
        u = self.new_user()
        from app import service
        service.journal_add(u, dict(asset="<img src=x onerror=window.__pwned=1>", side="Long", entry=1, notes="<script>window.__pwned=1</script>"))
        tok = core.make_token(u["id"])
        with sync_playwright() as p:
            b = p.chromium.launch(); pg = b.new_page()
            pg.goto(self.url); pg.evaluate(f"localStorage.setItem('fs_token','{tok}')"); pg.goto(self.url + "#journal"); pg.reload()
            pg.wait_for_selector("table"); pg.wait_for_timeout(300)
            self.assertIsNone(pg.evaluate("window.__pwned")); self.assertIn("<img src=x", pg.inner_text("table"))
            b.close()


if __name__ == "__main__":
    unittest.main()
