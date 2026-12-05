"""Desk Manager orchestration tests. Claude is a LOCAL MOCK (replies marked [MOCK]); market data comes from a local
mock server shaped like Binance. These prove the orchestration, guardrails and persistence, not real AI quality."""
import unittest

from app import core, desk
from tests.support.base import AppTestCase
from tests.support.mocks import default_reply

REQ = dict(asset="BTCUSDT", market="crypto", timeframe="4h", prompt=None, context=None, trade=None,
           fetch_market_data=True, chart_image=None)


class GuardrailTests(unittest.TestCase):
    def test_veto_blocks_trade_call(self):
        d, q, o = desk.apply_guardrails({"final_decision": "LONG", "data_quality": "Partial"},
                                        {"verdict": "REJECTED"}, None, True)
        self.assertEqual(d, "NO TRADE"); self.assertTrue(any("Veto" in x for x in o))

    def test_computed_risk_rejection_vetoes_even_if_sentinel_approved(self):
        d, _, o = desk.apply_guardrails({"final_decision": "SHORT", "data_quality": "Sufficient"},
                                        {"verdict": "APPROVED"}, {"status": "REJECTED"}, True)
        self.assertEqual(d, "NO TRADE"); self.assertIn("computed risk check", o[0])

    def test_unreadable_sentinel_blocks_trade_call(self):
        d, _, o = desk.apply_guardrails({"final_decision": "LONG", "data_quality": "Sufficient"}, None, None, True)
        self.assertEqual(d, "WAIT")

    def test_no_data_forces_wait_and_insufficient(self):
        d, q, o = desk.apply_guardrails({"final_decision": "LONG", "data_quality": "Sufficient"},
                                        {"verdict": "APPROVED"}, None, False)
        self.assertEqual((d, q), ("WAIT", "Insufficient"))

    def test_insufficient_quality_forces_wait(self):
        d, _, _ = desk.apply_guardrails({"final_decision": "LONG", "data_quality": "Insufficient"},
                                        {"verdict": "APPROVED"}, None, True)
        self.assertEqual(d, "WAIT")

    def test_clean_trade_call_passes_and_reduced_risk_is_not_a_veto(self):
        for v in ("APPROVED", "APPROVED_WITH_REDUCED_RISK"):
            d, q, o = desk.apply_guardrails({"final_decision": "LONG", "data_quality": "Partial"}, {"verdict": v}, None, True)
            self.assertEqual((d, q, o), ("LONG", "Partial", []))

    def test_wait_and_no_trade_unchanged_and_garbage_decision_defaults_to_wait(self):
        self.assertEqual(desk.apply_guardrails({"final_decision": "NO_TRADE", "data_quality": "Partial"}, {"verdict": "APPROVED"}, None, True)[0], "NO TRADE")
        self.assertEqual(desk.apply_guardrails({"final_decision": "YOLO"}, {"verdict": "APPROVED"}, None, True)[0], "WAIT")
        self.assertEqual(desk.apply_guardrails(None, None, None, False)[0], "WAIT")


class DeskTests(AppTestCase):
    def run_desk(self, u=None, **over):
        u = u or self.new_user()
        return u, desk.run_desk(u["id"], dict(REQ, **over))

    def test_full_flow_order_and_data_routing(self):
        u, run = self.run_desk()
        order = [r["agent"] + ":" + r["task"] for r in self.claude.requests]
        self.assertEqual(sorted(order[:3]), ["chart:report", "fundamental:report", "macro:report"])
        self.assertEqual(order[3:], ["manager:disagreements", "risk:report", "manager:final"])
        self.assertEqual(run["status"], "completed"); self.assertEqual(run["claude_calls"], 6)
        self.assertEqual(run["usage_total"], {"input_tokens": 600, "output_tokens": 300})
        self.assertEqual(set(run["agents"]), {"macro", "fundamental", "chart", "manager_disagreements", "risk", "manager_final"})
        # every specialist received the SAME real market data from the provider
        for key in ("macro", "fundamental", "chart"):
            text = self.claude.calls(key)[0]["body"]["messages"][-1]["content"]
            self.assertIn('"symbol": "BTCUSDT"', text); self.assertIn("candle_columns", text)
        self.assertEqual(run["market_data"]["provider"], "binance")

    def test_sentinel_gets_reports_disagreements_limits_and_manager_gets_sentinel(self):
        self.run_desk()
        sent = self.claude.calls("risk")[0]["body"]["messages"][-1]["content"]
        for needle in ("specialist_reports", "ATLAS", "NEXUS", "VECTOR", "desk_manager_findings", "[MOCK] bias",
                       "configured_risk_limits", "min_rr"):
            self.assertIn(needle, sent)
        final_in = self.claude.calls("manager")[1]["body"]["messages"][-1]["content"]
        self.assertIn("sentinel_report", final_in); self.assertIn("[MOCK] SENTINEL review", final_in)

    def test_independent_histories_after_desk_run(self):
        u, _ = self.run_desk()
        from app import agents
        for key in ("macro", "fundamental", "chart", "risk"):
            self.assertEqual(len(agents.get_history(u["id"], key)), 2, key)
        self.assertEqual(len(agents.get_history(u["id"], "manager")), 4)

    def test_report_saved_and_run_retrievable(self):
        u, run = self.run_desk()
        self.assertIn("FINSWING DESK REPORT", run["final_report"]); self.assertIn("FINAL DECISION: LONG", run["final_report"])
        reps = core.rows("reports", u)
        self.assertEqual(len(reps), 1); self.assertEqual(reps[0]["run_id"], run["id"]); self.assertEqual(reps[0]["decision"], "LONG")
        again = desk.get_run(u["id"], run["id"])
        self.assertEqual(again["decision"], "LONG"); self.assertEqual(again["agents"]["macro"]["agent"], "ATLAS")
        self.assertEqual(desk.list_runs(u["id"])[0]["id"], run["id"])
        with self.assertRaises(core.AppError): desk.get_run(self.new_user()["id"], run["id"])  # other users cannot read it

    def test_sentinel_rejection_overrides_manager_long(self):
        self.claude.script[("risk", "report")] = dict(default_reply("risk", "report"), verdict="REJECTED", veto_reason="[MOCK] too risky")
        _, run = self.run_desk()
        self.assertEqual(run["decision"], "NO TRADE")
        self.assertTrue(any("Veto" in o for o in run["overrides"]))
        self.assertIn("GUARDRAIL", run["final_report"]); self.assertIn("REJECTED", run["final_report"])

    def test_computed_risk_check_reaches_sentinel_and_vetoes(self):
        _, run = self.run_desk(trade=dict(direction="Long", entry=100.0, stop=99.0, target=100.5))  # RR 0.5 < 1.5
        self.assertEqual(run["risk_check"]["status"], "REJECTED")
        self.assertEqual(run["decision"], "NO TRADE")
        self.assertIn("computed_risk_check", self.claude.calls("risk")[0]["body"]["messages"][-1]["content"])

    def test_market_data_unavailable_is_disclosed_and_blocks_trade_call(self):
        self.market.force_error["/api/v3/klines"] = 500
        try:
            _, run = self.run_desk()
        finally:
            self.market.force_error.clear()
        text = self.claude.calls("chart")[0]["body"]["messages"][-1]["content"]
        self.assertIn("UNAVAILABLE", text); self.assertIn("Do not invent", text)
        self.assertIsNone(run["market_data"]); self.assertEqual(run["decision"], "WAIT"); self.assertEqual(run["data_quality"], "Insufficient")

    def test_specialist_failure_gives_incomplete_run_and_no_final_report(self):
        calls = {"n": 0}
        def boom(body):
            raise AssertionError("not reached")  # replaced below via fail_plan
        self.claude.fail_plan[:] = [401, 401, 401]  # first three requests (the parallel specialists) are rejected
        u, run = self.run_desk()
        self.assertEqual(run["status"], "incomplete")
        self.assertTrue(run["errors"]); self.assertIsNone(run["decision"])
        self.assertIn("INCOMPLETE", run["final_report"])
        self.assertEqual(core.rows("reports", u), [])  # no report saved for an incomplete run

    def test_later_failure_keeps_specialist_reports(self):
        # after the 3 specialists succeed, the manager call fails
        self.claude.script[("manager", "disagreements")] = lambda b: (_ for _ in ()).throw(RuntimeError)
        # mock raising kills the handler -> connection error -> AppError(502) in the client
        import os; os.environ["ANTHROPIC_RETRIES"] = "0"
        self.addCleanup(os.environ.pop, "ANTHROPIC_RETRIES", None)
        _, run = self.run_desk()
        self.assertEqual(run["status"], "incomplete"); self.assertIn("desk_manager_or_sentinel", run["errors"])
        self.assertEqual(set(run["agents"]), {"macro", "fundamental", "chart"})

    def test_unparseable_final_manager_output_downgrades_to_warning(self):
        self.claude.script[("manager", "final")] = "not json at all"
        _, run = self.run_desk()
        self.assertEqual(run["status"], "completed_with_warnings"); self.assertEqual(run["decision"], "WAIT")
        self.assertTrue(any("could not be parsed" in o for o in run["overrides"]))

    def test_disagreement_list_flows_into_report(self):
        _, run = self.run_desk()
        self.assertEqual(run["disagreements"]["disagreements"][0]["severity"], "medium")
        self.assertIn("[medium]", run["final_report"])

    def test_rate_limit_protects_spending(self):
        import os; os.environ["FINSWING_DESK_RUNS_PER_HOUR"] = "2"
        self.addCleanup(os.environ.pop, "FINSWING_DESK_RUNS_PER_HOUR", None)
        u = self.new_user()
        desk.run_desk(u["id"], dict(REQ)); desk.run_desk(u["id"], dict(REQ))
        n = len(self.claude.requests)
        with self.assertRaises(core.AppError) as cm: desk.run_desk(u["id"], dict(REQ))
        self.assertEqual(cm.exception.status, 429); self.assertEqual(len(self.claude.requests), n)

    def test_no_claude_key_fails_cleanly_before_any_work(self):
        import os; old = os.environ["ANTHROPIC_API_KEY"]; os.environ["ANTHROPIC_API_KEY"] = ""
        try:
            with self.assertRaises(core.AppError) as cm: desk.run_desk(self.new_user()["id"], dict(REQ))
            self.assertEqual(cm.exception.status, 503); self.assertEqual(self.claude.requests, [])
        finally:
            os.environ["ANTHROPIC_API_KEY"] = old

    def test_chart_image_goes_to_vector_only(self):
        import base64
        img = {"media_type": "image/jpeg", "data": base64.b64encode(b"\xff\xd8\xff\xe0fake").decode()}
        self.run_desk(chart_image=img)
        for r in self.claude.requests:
            content = r["body"]["messages"][-1]["content"]
            has_image = isinstance(content, list)
            self.assertEqual(has_image, r["agent"] == "chart" and r["task"] == "report", r["agent"])


if __name__ == "__main__":
    unittest.main()
