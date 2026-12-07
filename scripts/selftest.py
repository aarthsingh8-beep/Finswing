#!/usr/bin/env python3
"""End-to-end HTTP self-test of a RUNNING server stack using a temporary database and LOCAL MOCKS for Claude and the
market-data providers. Costs nothing and needs no keys or internet.

  python scripts/selftest.py                 start the real FastAPI app with uvicorn and test it  (use on your device)
  python scripts/selftest.py --server dev    use the stdlib dev server (test harness only)

It proves the wiring of the real HTTP layer. It does NOT prove the real Claude API or live market feeds work:
for that run  ./finswing.sh verify-live  (uses your keys).
"""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from tests.support.mocks import MockClaude, MockMarket, TEST_KEY  # noqa: E402

PASS, FAIL = [], []


def call(base, method, path, body=None, token=None):
    req = urllib.request.Request(base + path, method=method, data=None if body is None else json.dumps(body).encode(),
                                 headers={"content-type": "application/json", **({"authorization": "Bearer " + token} if token else {})})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            raw = r.read()
            try:
                return r.status, json.loads(raw or b"null")
            except ValueError:
                return r.status, raw.decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, json.loads(raw)
        except ValueError:
            return e.code, raw.decode("utf-8", "replace")


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("PASS  " if cond else "FAIL  ") + name + (f"   [{extra}]" if (extra and not cond) else ""))


def run(base):
    s, d = call(base, "GET", "/health"); check("health", s == 200 and d["ok"] and d["claude_key_configured"], d)
    s, d = call(base, "POST", "/auth/register", {"email": "self@example.com", "password": "longpassword123"}); check("register", s == 200, d)
    s, d = call(base, "POST", "/auth/register", {"email": "self@example.com", "password": "longpassword123"}); check("duplicate register rejected", s == 409, d)
    s, d = call(base, "POST", "/auth/login", {"email": "self@example.com", "password": "nope-nope-nope"}); check("wrong password rejected", s == 401 and "error" in d, d)
    s, d = call(base, "POST", "/auth/login", {"email": "self@example.com", "password": "longpassword123"}); check("login", s == 200 and d.get("token"), d)
    tok = d["token"]
    s, d = call(base, "GET", "/journal"); check("auth required", s == 401 and "error" in d, d)
    s, d = call(base, "GET", "/auth/me", token=tok); check("me is admin", s == 200 and d["role"] == "admin", d)
    s, d = call(base, "POST", "/journal", {"asset": "BTCUSDT", "side": "Long", "entry": 100}, tok); check("journal add", s == 200, d)
    s, d = call(base, "POST", "/journal", {"asset": "x", "side": "Flat", "entry": 1}, tok); check("journal validation", s in (400, 422) and "error" in d, d)
    s, d = call(base, "PUT", "/limits", {"equity": 5000, "risk_pct": 1, "daily_pct": 3, "dd_pct": 10, "min_rr": 1.5}, tok); check("limits save", s == 200, d)
    s, d = call(base, "POST", "/risk/check", {"direction": "Long", "entry": 100, "stop": 95, "target": 115}, tok); check("risk check", s == 200 and d["status"] == "APPROVED", d)
    s, d = call(base, "GET", "/market-data?market=crypto&asset=BTCUSDT&timeframe=1h&limit=30", token=tok); check("market data", s == 200 and len(d["candles"]) == 30, str(d)[:200])
    s, d = call(base, "GET", "/agents", token=tok); check("five employees listed", s == 200 and len(d) == 5, d)
    for key in ("macro", "fundamental", "chart", "risk", "manager"):
        s, d = call(base, "POST", f"/agents/{key}/run", {"prompt": f"hello {key}"}, tok); check(f"chat with {key}", s == 200 and d["agent_key"] == key, d)
    s, d = call(base, "GET", "/agents/macro/history", token=tok); check("macro history stored", s == 200 and len(d) == 2, d)
    s, d = call(base, "POST", "/agents/macro/run", {"prompt": "report", "mode": "report", "asset": "BTCUSDT", "market": "crypto", "timeframe": "1h"}, tok); check("structured report", s == 200 and d["parse_ok"], d)
    s, d = call(base, "POST", "/desk/run", {"asset": "BTCUSDT", "market": "crypto", "timeframe": "4h", "trade": {"direction": "Long", "entry": 100, "stop": 95, "target": 120}}, tok)
    check("desk run completes", s == 200 and d["status"] == "completed" and d["claude_calls"] == 6, str(d)[:300])
    rid = d.get("id")
    check("desk run has all employee reports", set(d.get("agents", {})) == {"macro", "fundamental", "chart", "manager_disagreements", "risk", "manager_final"})
    s, d = call(base, "GET", f"/desk/runs/{rid}", token=tok); check("saved run retrievable", s == 200 and d["id"] == rid, d)
    s, d = call(base, "GET", "/reports", token=tok); check("report auto-saved", s == 200 and len(d) == 1 and d[0]["run_id"] == rid, d)
    s, d = call(base, "GET", "/data-sources", token=tok); check("sources honest about news", s == 200 and any(x["id"] == "news" and x["status"] == "not integrated" for x in d), d)
    s, d = call(base, "GET", "/audit", token=tok); check("audit log", s == 200 and len(d) >= 5, d)
    s, d = call(base, "GET", "/users", token=tok); check("users (admin)", s == 200 and len(d) == 1, d)
    s, raw = call(base, "GET", "/"); check("dashboard served", s == 200 and "FINSWING" in str(raw))
    s, d = call(base, "GET", "/nonexistent", token=tok); check("unknown route is 404", s == 404, d)
    s, d = call(base, "POST", "/agents/ghost/run", {"prompt": "x"}, tok); check("unknown agent is 404 with error key", s == 404 and "error" in d, d)


def main():
    use_dev = "--server" in sys.argv and sys.argv[sys.argv.index("--server") + 1] == "dev"
    claude, mkt = MockClaude().start(), MockMarket().start()
    tmp = tempfile.mkdtemp()
    env = dict(os.environ, FINSWING_DB=os.path.join(tmp, "selftest.db"), FINSWING_SECRET="s" * 48, ANTHROPIC_API_KEY=TEST_KEY,
               ANTHROPIC_BASE_URL=claude.url, ANTHROPIC_RETRY_BASE="0", FINSWING_NO_DOTENV="1", **mkt.env())
    os.environ.update(env)
    proc = None
    try:
        if use_dev:
            from tests.support import dev_server
            from app import core
            core.init_db()
            srv = dev_server.make_server()
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            base = f"http://127.0.0.1:{srv.server_address[1]}"
            print("Testing the stdlib DEV server (test harness only).")
        else:
            import socket
            s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
            proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port),
                                     "--log-level", "warning"], cwd=ROOT, env=env)
            base = f"http://127.0.0.1:{port}"
            print("Testing the real FastAPI app via uvicorn on", base)
            for _ in range(60):
                try:
                    call(base, "GET", "/health"); break
                except Exception:
                    time.sleep(0.5)
                    if proc.poll() is not None:
                        print("Server failed to start. Is everything installed? Run ./setup.sh"); return 2
        run(base)
    finally:
        if proc:
            proc.terminate()
        claude.stop(); mkt.stop()
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed  (Claude and market feeds were LOCAL MOCKS)")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
