#!/usr/bin/env python3
"""REAL-WORLD verification using YOUR keys and the live internet. Run:  ./finswing.sh verify-live [--desk]

  1. Claude: one tiny real call (cost: a fraction of a cent).
  2. Market data: one real request to every integrated provider.
  3. --desk : a full real desk run (about 6 Claude calls, typically a few cents) on BTCUSDT 4h, with a temporary
              database, then prints each employee's parse status and the final decision.
Nothing is written to your real database.
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app import claude_client, config, core, desk, market  # noqa: E402

config.load_env()
ok_all = True


def line(ok, text):
    global ok_all
    ok_all &= bool(ok)
    print(("PASS  " if ok else "FAIL  ") + text)


print("== Claude ==")
if not claude_client.is_configured():
    line(False, "ANTHROPIC_API_KEY is not set. Run ./finswing.sh set-key")
else:
    try:
        r = claude_client.complete("Reply with the single word OK.", [{"role": "user", "content": "ping"}], max_tokens=16)
        line(True, f"real Claude call succeeded, model {r['model']}, reply {r['text']!r}")
    except core.AppError as e:
        line(False, f"Claude call failed: {e.message}")

print("== Market data providers (live) ==")
for s in market.check_sources():
    if not s["integrated"]:
        print(f"SKIP  {s['name']}: not integrated")
    elif s["id"] == "claude":
        continue
    elif s["status"].startswith("verified OK"):
        line(True, f"{s['name']}: {s.get('detail', '')}")
    elif s["status"].startswith("not connected"):
        print(f"SKIP  {s['name']}: {s['status']}")
    else:
        line(False, f"{s['name']}: {s.get('detail', s['status'])}")

if "--desk" in sys.argv:
    print("== Full desk run (real Claude, real market data) ==")
    os.environ["FINSWING_DB"] = os.path.join(tempfile.mkdtemp(), "verify.db")
    os.environ.setdefault("FINSWING_SECRET", "v" * 48)
    core.init_db()
    uid = core.register("verify@example.com", "verify-password-123")
    try:
        run = desk.run_desk(uid, dict(asset="BTCUSDT", market="crypto", timeframe="4h", prompt=None, context=None,
                                      trade=None, fetch_market_data=True, chart_image=None))
        print("status:", run["status"], "| decision:", run["decision"], "| data quality:", run["data_quality"],
              "| calls:", run["claude_calls"], "| tokens:", run["usage_total"])
        for k, r in run["agents"].items():
            line(r["parse_ok"], f"{k}: structured output {'valid' if r['parse_ok'] else 'INVALID (raw text kept)'}"
                                f"{' (truncated: raise ANTHROPIC_MAX_TOKENS)' if r['truncated'] else ''}")
        for k, v in run["errors"].items():
            line(False, f"{k}: {v}")
        print("\n" + run["final_report"])
    except core.AppError as e:
        line(False, f"desk run failed: {e.message}")

print("\nRESULT:", "all checks passed" if ok_all else "some checks FAILED (see above)")
sys.exit(0 if ok_all else 1)
