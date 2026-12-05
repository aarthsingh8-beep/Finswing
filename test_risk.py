import unittest

from app import risk

L = dict(equity=10000, risk_pct=1, daily_pct=3, dd_pct=10, min_rr=1.5)


class RiskTests(unittest.TestCase):
    def test_no_trade_returns_none(self):
        self.assertIsNone(risk.check_trade(L, None))
        self.assertIsNone(risk.check_trade(L, {}))

    def test_approved_long_math(self):
        r = risk.check_trade(L, dict(direction="Long", entry=100, stop=95, target=115))
        self.assertEqual(r["status"], risk.APPROVED)
        self.assertAlmostEqual(r["risk_amount"], 100.0)          # 1% of 10,000
        self.assertAlmostEqual(r["position_size_units"], 20.0)   # 100 / 5
        self.assertAlmostEqual(r["reward_risk"], 3.0)
        self.assertAlmostEqual(r["notional"], 2000.0)

    def test_short_math(self):
        r = risk.check_trade(L, dict(direction="short", entry=100, stop=104, target=88))
        self.assertEqual(r["status"], risk.APPROVED)
        self.assertAlmostEqual(r["position_size_units"], 25.0)
        self.assertAlmostEqual(r["reward_risk"], 3.0)

    def test_wrong_side_stop_rejected(self):
        r = risk.check_trade(L, dict(direction="Long", entry=100, stop=105, target=120))
        self.assertEqual(r["status"], risk.REJECTED)
        r = risk.check_trade(L, dict(direction="Short", entry=100, stop=95, target=80))
        self.assertEqual(r["status"], risk.REJECTED)

    def test_missing_fields_rejected(self):
        r = risk.check_trade(L, dict(direction="Long", entry=100))
        self.assertEqual(r["status"], risk.REJECTED)
        self.assertIn("stop-loss", r["reasons"][0])

    def test_low_rr_and_missing_target_rejected(self):
        self.assertEqual(risk.check_trade(L, dict(direction="Long", entry=100, stop=95, target=105))["status"], risk.REJECTED)
        self.assertEqual(risk.check_trade(L, dict(direction="Long", entry=100, stop=95))["status"], risk.REJECTED)

    def test_requested_risk_above_limit_is_reduced(self):
        r = risk.check_trade(L, dict(direction="Long", entry=100, stop=95, target=120, risk_pct=2.5))
        self.assertEqual(r["status"], risk.REDUCED)
        self.assertAlmostEqual(r["capped_risk_pct"], 1.0)
        self.assertAlmostEqual(r["risk_amount"], 100.0)

    def test_margin_over_equity_rejected(self):
        r = risk.check_trade(L, dict(direction="Long", entry=100, stop=99.9, target=100.5, leverage=1))
        self.assertEqual(r["status"], risk.REJECTED)  # notional 100k vs equity 10k and RR 5 ok -> margin fails
        self.assertTrue(any("margin" in x.lower() for x in r["reasons"]))

    def test_garbage_numbers_do_not_crash(self):
        r = risk.check_trade(L, dict(direction="Long", entry="abc", stop=float("nan"), target=1))
        self.assertEqual(r["status"], risk.REJECTED)


if __name__ == "__main__":
    unittest.main()
