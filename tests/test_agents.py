"""Agent tests run the real agent + HTTP client code against a LOCAL MOCK of the Anthropic API (replies marked [MOCK])."""
import base64
import json
import unittest

from app import agents, core
from tests.support.base import AppTestCase


class AgentTests(AppTestCase):
    use_market = False

    def test_five_agents_with_distinct_prompts_and_names(self):
        self.assertEqual({a["name"] for a in agents.AGENTS.values()},
                         {"ATLAS", "NEXUS", "VECTOR", "SENTINEL", "DESK MANAGER"})
        systems = [a["system"] for a in agents.AGENTS.values()]
        self.assertEqual(len(set(systems)), 5)

    def test_each_agent_calls_claude_with_its_own_system_prompt_and_history(self):
        u = self.new_user()
        for key in agents.AGENTS:
            agents.run_agent(u["id"], key, f"hello {key}")
        sent = {r["agent"]: r["body"]["system"] for r in self.claude.requests}
        self.assertEqual(set(sent), {"macro", "fundamental", "chart", "risk", "manager"})
        for key in agents.AGENTS:
            h = agents.get_history(u["id"], key)
            self.assertEqual([m["role"] for m in h], ["user", "assistant"])
            self.assertIn(f"hello {key}", h[0]["content"])
            for other in agents.AGENTS:  # no leakage between employees
                if other != key:
                    self.assertNotIn(f"hello {other}", h[0]["content"])

    def test_history_is_per_user(self):
        a, b = self.new_user(), self.new_user()
        agents.run_agent(a["id"], "macro", "only for A")
        self.assertEqual(agents.get_history(b["id"], "macro"), [])
        self.assertEqual(len(agents.get_history(a["id"], "macro")), 2)

    def test_second_turn_sends_prior_turns_and_starts_with_user(self):
        u = self.new_user()
        agents.run_agent(u["id"], "macro", "first")
        agents.run_agent(u["id"], "macro", "second")
        msgs = self.claude.requests[-1]["body"]["messages"]
        self.assertEqual([m["role"] for m in msgs], ["user", "assistant", "user"])
        self.assertIn("first", msgs[0]["content"]); self.assertIn("second", msgs[2]["content"])

    def test_history_window_never_starts_with_assistant(self):
        u = self.new_user()
        for i in range(10):  # 20 stored messages > the 12-message window
            agents.run_agent(u["id"], "chart", f"turn {i}")
        msgs = self.claude.requests[-1]["body"]["messages"]
        self.assertEqual(msgs[0]["role"], "user")
        roles = [m["role"] for m in msgs]
        self.assertTrue(all(roles[i] != roles[i + 1] for i in range(len(roles) - 1)), roles)
        self.assertLessEqual(len(msgs), 13)

    def test_chat_mode_is_prose_and_report_mode_is_structured(self):
        u = self.new_user()
        chat = agents.run_agent(u["id"], "macro", "thoughts?", mode="chat")
        self.assertIsNone(chat["structured"]); self.assertIn("CHAT MODE", self.claude.requests[-1]["body"]["system"])
        rep = agents.run_agent(u["id"], "macro", "report please", mode="report")
        self.assertTrue(rep["parse_ok"]); self.assertEqual(rep["structured"]["bias"], "neutral")
        self.assertIn("exactly ONE JSON object", self.claude.requests[-1]["body"]["system"])

    def test_fenced_json_is_accepted(self):
        self.assertEqual(agents.extract_json('```json\n{"a": 1}\n```'), {"a": 1})
        self.assertEqual(agents.extract_json('Sure! {"a": 1} hope that helps'), {"a": 1})
        self.assertIsNone(agents.extract_json("no json here")); self.assertIsNone(agents.extract_json("[1,2]"))

    def test_repair_attempt_when_first_reply_is_not_json(self):
        u = self.new_user()
        replies = iter(["I think BTC looks fine.", None])  # None -> default valid mock reply
        self.claude.script[("macro", "report")] = lambda body: next(replies)
        r = agents.run_agent(u["id"], "macro", "report", mode="report")
        self.assertTrue(r["parse_ok"]); self.assertEqual(r["claude_calls"], 2)
        self.assertEqual(len(self.claude.calls("macro")), 2)
        self.assertEqual(r["usage"]["input_tokens"], 200)
        self.assertIn("ONLY the corrected JSON", self.claude.requests[-1]["body"]["messages"][-1]["content"])
        self.assertEqual(len(agents.get_history(u["id"], "macro")), 2)  # repair turn not stored as a separate exchange

    def test_unfixable_output_is_flagged_not_hidden(self):
        u = self.new_user()
        self.claude.script[("chart", "report")] = "still not json"
        r = agents.run_agent(u["id"], "chart", "report", mode="report")
        self.assertFalse(r["parse_ok"]); self.assertIsNone(r["structured"])
        self.assertEqual(r["response"], "still not json"); self.assertIn("summary", r["missing_keys"])

    def test_missing_required_keys_flagged(self):
        u = self.new_user()
        self.claude.script[("risk", "report")] = {"summary": "x"}
        r = agents.run_agent(u["id"], "risk", "report", mode="report")
        self.assertFalse(r["parse_ok"]); self.assertEqual(set(r["missing_keys"]), {"verdict", "confidence"})

    def test_failed_request_is_not_saved_to_history(self):
        u = self.new_user()
        self.claude.fail_plan[:] = [401]
        with self.assertRaises(core.AppError): agents.run_agent(u["id"], "macro", "will fail")
        self.assertEqual(agents.get_history(u["id"], "macro"), [])

    def test_image_is_sent_to_vector_only_as_an_image_block(self):
        u = self.new_user()
        img = {"media_type": "image/png", "data": base64.b64encode(b"\x89PNG\r\n\x1a\nfake").decode()}
        agents.run_agent(u["id"], "chart", "look", image=img)
        content = self.claude.requests[-1]["body"]["messages"][-1]["content"]
        self.assertEqual([b["type"] for b in content], ["image", "text"])
        self.assertEqual(content[0]["source"]["media_type"], "image/png")
        stored = agents.get_history(u["id"], "chart")[0]["content"]
        self.assertNotIn(img["data"], stored); self.assertIn("chart image was attached", stored)

    def test_validation_and_unknown_agent(self):
        u = self.new_user()
        with self.assertRaises(core.AppError) as cm: agents.run_agent(u["id"], "nobody", "x")
        self.assertEqual(cm.exception.status, 404)
        with self.assertRaises(core.AppError): agents.run_agent(u["id"], "macro", "   ")
        with self.assertRaises(core.AppError): agents.run_agent(u["id"], "macro", "x", mode="weird")
        with self.assertRaises(core.AppError): agents.run_agent(u["id"], "macro", "x", mode="report", task="final")

    def test_list_and_clear_history(self):
        u = self.new_user()
        agents.run_agent(u["id"], "risk", "ping")
        row = {a["key"]: a for a in agents.list_agents(u["id"])}
        self.assertEqual(row["risk"]["message_count"], 2); self.assertEqual(row["macro"]["message_count"], 0)
        self.assertTrue(row["risk"]["last_activity"]); self.assertEqual(row["manager"]["kind"], "manager")
        self.assertEqual(agents.clear_history(u["id"], "risk"), 2)
        self.assertEqual(agents.get_history(u["id"], "risk"), [])

    def test_context_is_passed_to_claude_as_unverified_json(self):
        u = self.new_user()
        agents.run_agent(u["id"], "macro", "q", context={"user_notes": "CPI hot"})
        text = self.claude.requests[-1]["body"]["messages"][-1]["content"]
        self.assertIn("CPI hot", text); self.assertIn("unverified", text)


if __name__ == "__main__":
    unittest.main()
