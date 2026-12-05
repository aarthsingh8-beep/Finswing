"""Service-layer tests: validation, permissions and wiring of every API operation (mock Claude / mock market)."""
import base64
import unittest

from app import core, service
from tests.support.base import AppTestCase


def err(fn, *a, **k):
    try:
        fn(*a, **k)
    except core.AppError as e:
        return e
    raise AssertionError("expected AppError")


class ServiceTests(AppTestCase):
    def test_health_reports_key_state_not_the_key(self):
        h = service.health()
        self.assertTrue(h["ok"]); self.assertTrue(h["claude_key_configured"])
        self.assertNotIn("test-key", str(h))

    def test_header_parsing(self):
        self.assertEqual(err(service.user_from_header, None).status, 401)
        self.assertEqual(err(service.user_from_header, "Token abc").status, 401)
        u = self.new_user()
        self.assertEqual(service.user_from_header("Bearer " + core.make_token(u["id"]))["id"], u["id"])

    def test_journal_crud_validation_and_isolation(self):
        a, b = self.new_user(), self.new_user()
        rid = service.journal_add(a, dict(asset="BTCUSDT", side="long", entry=100, notes="n"))["id"]
        self.assertEqual(service.journal_list(a)[0]["side"], "Long")
        self.assertEqual(service.journal_list(b), [])
        service.journal_update(a, rid, dict(exit=110, notes="closed"))
        row = service.journal_list(a)[0]; self.assertEqual((row["exit"], row["notes"]), (110.0, "closed"))
        self.assertEqual(err(service.journal_update, b, rid, dict(exit=1)).status, 404)
        self.assertEqual(err(service.journal_delete, b, rid).status, 404)
        for bad in (dict(asset="", side="Long", entry=1), dict(asset="x", side="Flat", entry=1),
                    dict(asset="x", side="Long", entry=-1), dict(asset="x", side="Long", entry="abc"),
                    dict(asset="x" * 41, side="Long", entry=1)):
            self.assertIn(err(service.journal_add, a, bad).status, (400, 413))
        service.journal_delete(a, rid); self.assertEqual(service.journal_list(a), [])

    def test_viewer_is_read_only_everywhere_it_matters(self):
        v = self.new_user("viewer")
        self.assertEqual(err(service.journal_add, v, dict(asset="x", side="Long", entry=1)).status, 403)
        self.assertEqual(err(service.limits_set, v, dict(equity=1, risk_pct=1, daily_pct=1, dd_pct=1, min_rr=1)).status, 403)
        self.assertEqual(err(service.agent_run, v, "macro", dict(prompt="hi")).status, 403)
        self.assertEqual(err(service.desk_run, v, dict(asset="BTCUSDT", market="crypto")).status, 403)
        self.assertEqual(err(service.reports_add, v, dict(asset="x", market="crypto", decision="WAIT", body="b")).status, 403)
        self.assertEqual(self.claude.requests, [])
        self.assertEqual(service.journal_list(v), []); service.limits_get(v); service.agents_list(v)

    def test_reports_list_truncates_and_get_returns_full(self):
        u = self.new_user()
        rid = service.reports_add(u, dict(asset="BTC", market="crypto", decision="WAIT", body="x" * 1000))["id"]
        self.assertEqual(len(service.reports_list(u)[0]["body"]), 240)
        self.assertEqual(len(service.reports_get(u, rid)["body"]), 1000)
        self.assertEqual(err(service.reports_get, self.new_user(), rid).status, 404)

    def test_limits_validation(self):
        u = self.new_user()
        ok = dict(equity=5000, risk_pct=0.5, daily_pct=2, dd_pct=8, min_rr=2)
        service.limits_set(u, ok); self.assertEqual(service.limits_get(u)["equity"], 5000)
        for bad in (dict(ok, equity=0), dict(ok, risk_pct=-1), dict(ok, risk_pct=101), dict(ok, min_rr="x"), {k: v for k, v in ok.items() if k != "dd_pct"}):
            self.assertEqual(err(service.limits_set, u, bad).status, 400)

    def test_risk_check_uses_saved_limits(self):
        u = self.new_user()
        service.limits_set(u, dict(equity=20000, risk_pct=0.5, daily_pct=2, dd_pct=8, min_rr=2))
        r = service.risk_check(u, dict(direction="Long", entry=100, stop=98, target=106))
        self.assertEqual(r["status"], "APPROVED"); self.assertAlmostEqual(r["risk_amount"], 100.0)
        self.assertEqual(err(service.risk_check, u, {}).status, 400)

    def test_market_data_and_sources(self):
        u = self.new_user()
        d = service.market_data(u, "crypto", "BTCUSDT", "1h", 30)
        self.assertEqual(len(d["candles"]), 30)
        self.assertEqual(err(service.market_data, u, "stocks", "X", "1h").status, 400)
        self.assertEqual(err(service.data_sources_check, u).status, 403)  # admin only
        admin = self.new_user(); 
        with core.db() as c: c.execute("UPDATE users SET role='admin' WHERE id=?", (admin["id"],))
        admin["role"] = "admin"
        res = {s["id"]: s for s in service.data_sources_check(admin, {"include_claude": True})}
        self.assertTrue(res["claude"]["status"].startswith("verified OK"))
        self.assertTrue(res["binance"]["status"].startswith("verified OK"))

    def test_agent_run_chat_report_and_asset_context(self):
        u = self.new_user()
        r = service.agent_run(u, "macro", dict(prompt="what matters this week?"))
        self.assertEqual(r["mode"], "chat"); self.assertIn("MOCK", r["response"])
        r = service.agent_run(u, "chart", dict(prompt="analyse", mode="report", asset="BTCUSDT", market="crypto", timeframe="1h"))
        self.assertTrue(r["parse_ok"])
        self.assertIn("candle_columns", self.claude.requests[-1]["body"]["messages"][-1]["content"])
        self.assertEqual(err(service.agent_run, u, "macro", dict(prompt="")).status, 400)
        self.assertEqual(err(service.agent_run, u, "macro", dict(prompt="x" * 12001)).status, 413)
        self.assertEqual(err(service.agent_run, u, "ghost", dict(prompt="x")).status, 404)
        self.assertEqual(err(service.agent_run, u, "macro", dict(prompt="x", market="stocks")).status, 400)
        self.assertEqual(err(service.agent_run, u, "macro", dict(prompt="x", timeframe="7m")).status, 400)

    def test_chart_image_validation(self):
        png = base64.b64encode(b"\x89PNG\r\n\x1a\n123").decode()
        self.assertEqual(service._image({"chart_image": {"media_type": "image/png", "data": png}})["media_type"], "image/png")
        for bad in ({"media_type": "image/png", "data": "!!!notbase64"}, {"media_type": "text/html", "data": png},
                    {"media_type": "image/jpeg", "data": png}, {"media_type": "image/png", "data": ""},
                    {"media_type": "image/png", "data": "A" * 5_000_001}):
            self.assertIn(err(service._image, {"chart_image": bad}).status, (400, 413))
        self.assertIsNone(service._image({}))

    def test_desk_run_requires_something_to_analyse_and_saves_run(self):
        u = self.new_user()
        self.assertEqual(err(service.desk_run, u, {}).status, 400)
        run = service.desk_run(u, dict(asset="EURUSD", market="forex", timeframe="1d"))
        self.assertEqual(run["status"], "completed")
        self.assertEqual(service.desk_runs(u)[0]["id"], run["id"])
        self.assertEqual(service.desk_run_get(u, run["id"])["decision"], run["decision"])

    def test_admin_functions(self):
        admin = self.new_user(); 
        with core.db() as c: c.execute("UPDATE users SET role='admin' WHERE id=?", (admin["id"],))
        admin["role"] = "admin"
        other = self.new_user()
        self.assertEqual(err(service.users_list, other).status, 403)
        self.assertEqual(err(service.audit, other).status, 403)
        self.assertTrue(any(x["id"] == other["id"] for x in service.users_list(admin)))
        service.user_role(admin, other["id"], {"role": "viewer"})
        self.assertEqual(err(service.user_role, admin, other["id"], {"role": "root"}).status, 400)
        self.assertTrue(service.audit(admin))


if __name__ == "__main__":
    unittest.main()


class NumericStringTests(AppTestCase):
    use_claude = use_market = False

    def test_numbers_sent_as_text_are_accepted_garbage_is_not(self):
        u = self.new_user()
        r = service.risk_check(u, dict(direction="Long", entry="100", stop="95", target="115", leverage="", risk_pct=""))
        self.assertEqual(r["status"], "APPROVED")
        for bad in ("abc", "nan", "-5", "0"):
            self.assertEqual(err(service.risk_check, u, dict(direction="Long", entry=bad, stop=95, target=115)).status, 400)
