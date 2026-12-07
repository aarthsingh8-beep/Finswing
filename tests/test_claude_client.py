"""Exercises the REAL HTTP client code against a local mock of the Anthropic API (not the real Claude API)."""
import os
import socket
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

from app import claude_client, core
from tests.support.base import AppTestCase
from tests.support.mocks import TEST_KEY


class ClientTests(AppTestCase):
    use_market = False

    def call(self, **kw):
        return claude_client.complete("You are ATLAS", [{"role": "user", "content": "hi"}], **kw)

    def test_success_returns_text_and_usage(self):
        r = self.call()
        self.assertTrue(r["text"].startswith("{") or "MOCK" in r["text"])
        self.assertEqual(r["usage"]["input_tokens"], 100)
        req = self.claude.requests[-1]["body"]
        self.assertEqual(req["model"], claude_client.DEFAULT_MODEL)
        self.assertEqual(req["messages"][0]["content"], "hi")

    def test_missing_key_is_503_and_no_network_call(self):
        old = os.environ["ANTHROPIC_API_KEY"]
        os.environ["ANTHROPIC_API_KEY"] = "your-anthropic-api-key"  # template placeholder counts as missing
        try:
            with self.assertRaises(core.AppError) as cm: self.call()
            self.assertEqual(cm.exception.status, 503)
            self.assertEqual(self.claude.requests, [])
        finally:
            os.environ["ANTHROPIC_API_KEY"] = old

    def test_wrong_key_maps_to_502_without_leaking_key(self):
        old = os.environ["ANTHROPIC_API_KEY"]
        os.environ["ANTHROPIC_API_KEY"] = "sk-wrong-secret-value"
        try:
            with self.assertRaises(core.AppError) as cm: self.call()
            self.assertEqual(cm.exception.status, 502)
            self.assertIn("401", cm.exception.message)
            self.assertNotIn("sk-wrong-secret-value", cm.exception.message)
        finally:
            os.environ["ANTHROPIC_API_KEY"] = old

    def test_retries_transient_errors_then_succeeds(self):
        self.claude.fail_plan[:] = [529, 500]
        r = self.call()
        self.assertIn("text", r)
        self.assertEqual(len(self.claude.requests), 3)

    def test_gives_up_after_retries(self):
        self.claude.fail_plan[:] = [500, 500, 500, 500]
        with self.assertRaises(core.AppError) as cm: self.call()
        self.assertEqual(cm.exception.status, 502)
        self.assertEqual(len(self.claude.requests), 3)

    def test_rate_limit_maps_to_429(self):
        self.claude.fail_plan[:] = [429, 429, 429]
        with self.assertRaises(core.AppError) as cm: self.call()
        self.assertEqual(cm.exception.status, 429)

    def test_model_override_per_agent(self):
        os.environ["ANTHROPIC_MODEL_RISK"] = "custom-risk-model"
        self.addCleanup(os.environ.pop, "ANTHROPIC_MODEL_RISK", None)
        self.assertEqual(claude_client.model_for("risk"), "custom-risk-model")
        self.assertEqual(claude_client.model_for("macro"), claude_client.DEFAULT_MODEL)

    def test_unreachable_server_is_502(self):
        s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
        old = os.environ["ANTHROPIC_BASE_URL"]
        os.environ["ANTHROPIC_BASE_URL"] = f"http://127.0.0.1:{port}"
        os.environ["ANTHROPIC_RETRIES"] = "0"
        try:
            with self.assertRaises(core.AppError) as cm: self.call()
            self.assertEqual(cm.exception.status, 502)
        finally:
            os.environ["ANTHROPIC_BASE_URL"] = old
            os.environ.pop("ANTHROPIC_RETRIES")

    def test_timeout_is_504(self):
        class Slow(BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def do_POST(self):
                import time; time.sleep(1.5)
        srv = HTTPServer(("127.0.0.1", 0), Slow)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        old = os.environ["ANTHROPIC_BASE_URL"]
        os.environ["ANTHROPIC_BASE_URL"] = f"http://127.0.0.1:{srv.server_address[1]}"
        os.environ["ANTHROPIC_RETRIES"] = "0"
        try:
            with self.assertRaises(core.AppError) as cm: self.call(timeout=0.3)
            self.assertEqual(cm.exception.status, 504)
        finally:
            os.environ["ANTHROPIC_BASE_URL"] = old
            os.environ.pop("ANTHROPIC_RETRIES")
            srv.shutdown()

    def test_empty_and_garbage_responses_are_errors_not_fakes(self):
        class Bad(BaseHTTPRequestHandler):
            mode = "empty"
            def log_message(self, *a): pass
            def do_POST(self):
                body = b'{"content": []}' if Bad.mode == "empty" else b"<html>nope"
                self.send_response(200); self.send_header("content-length", str(len(body))); self.end_headers()
                self.wfile.write(body)
        srv = HTTPServer(("127.0.0.1", 0), Bad)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        old = os.environ["ANTHROPIC_BASE_URL"]
        os.environ["ANTHROPIC_BASE_URL"] = f"http://127.0.0.1:{srv.server_address[1]}"
        try:
            for mode in ("empty", "garbage"):
                Bad.mode = mode
                with self.assertRaises(core.AppError) as cm: self.call()
                self.assertEqual(cm.exception.status, 502)
        finally:
            os.environ["ANTHROPIC_BASE_URL"] = old
            srv.shutdown()


if __name__ == "__main__":
    unittest.main()
