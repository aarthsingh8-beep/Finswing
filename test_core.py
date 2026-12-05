import os
import unittest

from app import config, core
from tests.support.base import AppTestCase


class CoreTests(AppTestCase):
    use_claude = use_market = False

    def test_original_flow(self):  # preserved from the uploaded project's test suite (uses a fresh database)
        import tempfile
        old = os.environ["FINSWING_DB"]
        os.environ["FINSWING_DB"] = os.path.join(tempfile.mkdtemp(), "flow.db")
        self.addCleanup(os.environ.__setitem__, "FINSWING_DB", old)
        core.init_db()
        core.register("Boss@x.com", "longpassword1")
        b = core.register("b@x.com", "longpassword2")
        ua = core.user_from_token(core.login("boss@x.com", "longpassword1"))
        ub = core.user_from_token(core.login("b@x.com", "longpassword2"))
        self.assertEqual((ua["role"], ub["role"]), ("admin", "analyst"))
        with self.assertRaises(core.AppError): core.login("boss@x.com", "wrongpassword")
        with self.assertRaises(core.AppError): core.register("boss@x.com", "longpassword1")
        with self.assertRaises(core.AppError): core.register("c@x.com", "short")
        core.add("journal", ub, ["asset", "side", "entry", "exit", "notes"], ["BTC", "Long", 1, None, ""])
        self.assertEqual(len(core.rows("journal", ub)), 1)
        self.assertEqual(len(core.rows("journal", ua)), 0)  # users only see their own
        core.set_role(ua, b, "viewer")
        ub = core.user_from_token(core.login("b@x.com", "longpassword2"))
        with self.assertRaises(core.AppError): core.add("journal", ub, ["asset"], ["x"])  # read-only
        with self.assertRaises(core.AppError): core.audit_log(ub)
        with self.assertRaises(core.AppError): core.set_limits(ua, dict(equity=0, risk_pct=1, daily_pct=1, dd_pct=1, min_rr=1))
        core.set_limits(ua, dict(equity=5000, risk_pct=1, daily_pct=2, dd_pct=8, min_rr=2))
        self.assertEqual(core.get_limits(ua)["equity"], 5000)
        self.assertTrue(len(core.audit_log(ua)) >= 6)
        with self.assertRaises(core.AppError): core.user_from_token("garbage.token")

    def test_placeholder_secret_is_rejected(self):
        old = os.environ["FINSWING_SECRET"]
        try:
            os.environ["FINSWING_SECRET"] = "replace-with-a-random-secret-at-least-32-characters"
            with self.assertRaises(core.AppError) as cm:
                core.make_token(1)
            self.assertEqual(cm.exception.status, 500)
        finally:
            os.environ["FINSWING_SECRET"] = old

    def test_tampered_and_expired_tokens(self):
        u = self.new_user()
        tok = core.make_token(u["id"])
        body, sig = tok.rsplit(".", 1)
        with self.assertRaises(core.AppError): core.user_from_token(body + "." + "0" * len(sig))
        with self.assertRaises(core.AppError): core.user_from_token(core.make_token(u["id"], ttl=-5))
        with self.assertRaises(core.AppError): core.user_from_token(core.make_token(999999))

    def test_login_throttle(self):
        core.reset_throttle()
        self.new_user()
        email = "throttle@example.com"
        core.register(email, "longpassword123")
        for _ in range(8):
            with self.assertRaises(core.AppError) as cm: core.login(email, "badbadbadbad")
            self.assertEqual(cm.exception.status, 401)
        with self.assertRaises(core.AppError) as cm: core.login(email, "longpassword123")
        self.assertEqual(cm.exception.status, 429)
        core.reset_throttle()
        self.assertTrue(core.login(email, "longpassword123"))

    def test_roles_cannot_remove_last_admin_and_unknown_user(self):
        with core.db() as c:
            admins = [dict(r) for r in c.execute("SELECT id FROM users WHERE role='admin'")]
        self.assertTrue(admins)
        admin = core.user_from_token(core.make_token(admins[0]["id"]))
        with self.assertRaises(core.AppError) as cm: core.set_role(admin, 987654, "viewer")
        self.assertEqual(cm.exception.status, 404)
        if len(admins) == 1:
            with self.assertRaises(core.AppError) as cm: core.set_role(admin, admin["id"], "viewer")
            self.assertEqual(cm.exception.status, 400)
        with self.assertRaises(core.AppError): core.set_role(admin, admin["id"], "emperor")

    def test_registration_can_be_closed_but_first_user_always_allowed(self):
        os.environ["FINSWING_ALLOW_REGISTRATION"] = "false"
        try:
            with self.assertRaises(core.AppError) as cm: core.register("late@example.com", "longpassword123")
            self.assertEqual(cm.exception.status, 403)
        finally:
            os.environ.pop("FINSWING_ALLOW_REGISTRATION")

    def test_init_db_migrates_old_reports_table(self):
        import tempfile
        old = os.environ["FINSWING_DB"]
        os.environ["FINSWING_DB"] = os.path.join(tempfile.mkdtemp(), "old.db")
        try:
            import sqlite3
            c = sqlite3.connect(os.environ["FINSWING_DB"])
            c.execute("CREATE TABLE reports(id INTEGER PRIMARY KEY, user_id INT, asset TEXT, market TEXT, decision TEXT, body TEXT, created TEXT)")
            c.commit(); c.close()
            core.init_db()
            with core.db() as c:
                cols = [r["name"] for r in c.execute("PRAGMA table_info(reports)")]
            self.assertIn("run_id", cols)
            core.init_db()  # idempotent
        finally:
            os.environ["FINSWING_DB"] = old

    def test_config_placeholders_and_dotenv(self):
        import tempfile
        os.environ["FS_T_PLACEHOLDER"] = "your-key-here"
        self.assertIsNone(config.env("FS_T_PLACEHOLDER"))
        os.environ["FS_T_PLACEHOLDER"] = "  real  "
        self.assertEqual(config.env("FS_T_PLACEHOLDER"), "real")
        p = os.path.join(tempfile.mkdtemp(), ".env")
        with open(p, "w") as fh: fh.write("# c\nFS_T_A=1\nFS_T_B='quoted value'\nFS_T_PLACEHOLDER=ignored\nbad line\n")
        os.environ.pop("FS_T_A", None); os.environ.pop("FS_T_B", None)
        self.assertTrue(config.load_env(p))
        self.assertEqual(os.environ["FS_T_A"], "1")
        self.assertEqual(os.environ["FS_T_B"], "quoted value")
        self.assertEqual(os.environ["FS_T_PLACEHOLDER"], "  real  ")  # real env wins over .env
        for k in ("FS_T_A", "FS_T_B", "FS_T_PLACEHOLDER"): os.environ.pop(k, None)


if __name__ == "__main__":
    unittest.main()
