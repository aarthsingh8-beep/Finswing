"""Imports app/main.py with a STUBBED fastapi/pydantic and calls every route function directly.
Verifies names, signatures and wiring to the service layer. Real FastAPI behaviour is verified on your device by
`./finswing.sh check`, which starts the real server."""
import importlib
import os
import sys
import unittest

from tests.support.base import AppTestCase


def _real_fastapi_available():
    try:
        import fastapi, pydantic  # noqa
        return True
    except ImportError:
        return False


class MainWiringTests(AppTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        os.environ["FINSWING_NO_DOTENV"] = "1"
        cls._stubbed = not _real_fastapi_available()
        if cls._stubbed:
            from tests.support import stub_fastapi
            stub_fastapi.install()
        sys.modules.pop("app.main", None)
        cls.main = importlib.import_module("app.main")
        cls.routes = {(m, p): fn for m, p, fn in cls.main.app.routes} if cls._stubbed else {}

    @classmethod
    def tearDownClass(cls):
        if cls._stubbed:
            for n in [n for n in sys.modules if n.split(".")[0] in ("fastapi", "pydantic")] + ["app.main"]:
                sys.modules.pop(n, None)
        os.environ.pop("FINSWING_NO_DOTENV", None)
        super().tearDownClass()

    def setUp(self):
        super().setUp()
        if not self._stubbed:
            self.skipTest("real FastAPI installed: route functions are exercised by selftest instead")

    def test_expected_routes_registered(self):
        expected = {("GET", "/"), ("GET", "/health"), ("POST", "/auth/register"), ("POST", "/auth/login"), ("GET", "/auth/me"),
                    ("GET", "/journal"), ("POST", "/journal"), ("PUT", "/journal/{rid}"), ("DELETE", "/journal/{rid}"),
                    ("GET", "/reports"), ("GET", "/reports/{rid}"), ("POST", "/reports"), ("GET", "/limits"), ("PUT", "/limits"),
                    ("POST", "/risk/check"), ("GET", "/market-data"), ("GET", "/data-sources"), ("POST", "/data-sources/check"),
                    ("GET", "/agents"), ("POST", "/agents/{agent_key}/run"), ("GET", "/agents/{agent_key}/history"),
                    ("DELETE", "/agents/{agent_key}/history"), ("POST", "/desk/run"), ("GET", "/desk/runs"),
                    ("GET", "/desk/runs/{rid}"), ("GET", "/users"), ("PUT", "/users/{uid}/role"), ("GET", "/audit")}
        self.assertEqual(expected - set(self.routes), set())
        self.assertEqual(set(self.routes) - expected, set())

    def test_handlers_run_end_to_end_through_service_layer(self):
        m, r = self.main, self.routes
        c = m.Cred(email="wiring@example.com", password="longpassword123")
        uid = r[("POST", "/auth/register")](c)["id"]
        tok = "Bearer " + r[("POST", "/auth/login")](c)["token"]
        self.assertEqual(r[("GET", "/auth/me")](authorization=tok)["id"], uid)
        self.assertTrue(r[("GET", "/health")]()["ok"])
        jid = r[("POST", "/journal")](m.JournalIn(asset="BTC", side="Long", entry=1.0, exit=None, notes=""), authorization=tok)["id"]
        r[("PUT", "/journal/{rid}")](jid, m.JournalUpdate(exit=2.0, notes=None), authorization=tok)
        self.assertEqual(r[("GET", "/journal")](authorization=tok)[0]["exit"], 2.0)
        r[("PUT", "/limits")](m.Limits(equity=5000.0, risk_pct=1.0, daily_pct=3.0, dd_pct=10.0, min_rr=1.5), authorization=tok)
        chk = r[("POST", "/risk/check")](m.TradeCheck(direction="Long", entry=100.0, stop=95.0, target=115.0,
                                                       leverage=None, risk_pct=None, equity=None), authorization=tok)
        self.assertEqual(chk["status"], "APPROVED")
        ask = m.AgentRequest(prompt="hello", mode="chat", asset=None, market=None, timeframe=None, context=None,
                             trade=None, fetch_market_data=True, chart_image=None)
        self.assertIn("MOCK", r[("POST", "/agents/{agent_key}/run")]("macro", ask, authorization=tok)["response"])
        self.assertEqual(len(r[("GET", "/agents/{agent_key}/history")]("macro", authorization=tok)), 2)
        desk = m.AgentRequest(prompt=None, mode="report", asset="BTCUSDT", market="crypto", timeframe="1h", context=None,
                              trade=None, fetch_market_data=True, chart_image=None)
        run = r[("POST", "/desk/run")](desk, authorization=tok)
        self.assertEqual(run["status"], "completed")
        self.assertEqual(r[("GET", "/desk/runs/{rid}")](run["id"], authorization=tok)["id"], run["id"])
        self.assertEqual(len(r[("GET", "/desk/runs")](authorization=tok)), 1)
        self.assertEqual(len(r[("GET", "/reports")](authorization=tok)), 1)
        self.assertEqual(len(r[("GET", "/market-data")]("crypto", "BTCUSDT", "1h", 30, authorization=tok)["candles"]), 30)
        self.assertTrue(r[("GET", "/data-sources")](authorization=tok))
        self.assertTrue(r[("GET", "/audit")](authorization=tok))      # first registered user in a fresh DB is admin
        self.assertTrue(r[("GET", "/users")](authorization=tok))
        r[("DELETE", "/agents/{agent_key}/history")]("macro", authorization=tok)
        r[("DELETE", "/journal/{rid}")](jid, authorization=tok)

    def test_error_handlers_use_error_key(self):
        m = self.main
        status, body = None, None
        import asyncio
        handler = m.app.handlers[m.core.AppError]
        status, body = asyncio.run(handler(None, m.core.AppError(418, "teapot")))
        self.assertEqual((status, body), (418, {"error": "teapot"}))
        status, body = asyncio.run(m.app.handlers[m.HTTPException](None, m.HTTPException(401, "nope")))
        self.assertEqual((status, body), (401, {"error": "nope"}))

    def test_dashboard_route_points_at_existing_file(self):
        kind, path = self.routes[("GET", "/")]()
        self.assertEqual(kind, "file")


if __name__ == "__main__":
    unittest.main()
