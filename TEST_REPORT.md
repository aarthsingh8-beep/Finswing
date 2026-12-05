# FINSWING test report (as built)

Command: `./finswing.sh test` (= `python -m unittest discover -s tests -t . -p "test_*.py"`) — **96 tests, 96 passed, 0 failed.**
Plus `python scripts/selftest.py --server dev` — **30 checks passed** (HTTP flow against the stdlib dev harness).

| Module | Tests | What it covers | AI / data used |
|---|---|---|---|
| test_core | 8 | original suite preserved; auth, tokens, throttle, roles, registration lock, DB migration, .env/placeholder handling | none |
| test_risk | 9 | position-size math, long/short, wrong-side stop, RR, margin, garbage input | none |
| test_claude_client | 10 | real HTTP client: success, missing/wrong key, retries, 429, timeout, dropped connection, empty/garbage replies, per-agent model | **local mock Anthropic server** |
| test_market | 14 | provider parsers, indicators (SMA/ATR), symbol/timeframe normalisation, provider chain + fallback, honest source status | fixtures + **local mock providers** |
| test_agents | 15 | separate prompts/histories per employee and per user, history window rules, chat vs structured mode, JSON repair, image routing, errors not saved | **mock Claude** |
| test_desk | 21 | call order, disagreement routing, SENTINEL input, veto/guardrails, incomplete runs, rate limit, persistence, image only to VECTOR | **mock Claude + mock market** |
| test_service | 13 | validation, permissions (viewer read-only), isolation between users, admin functions | mocks |
| test_main_wiring | 4 | app/main.py routes and handlers called through a **stubbed** fastapi/pydantic | stub framework |
| test_dashboard_browser | 2 | headless Chromium: login/register, live-price cards, employee chat, desk run rendering, reports, risk, journal, sources, settings, logout, XSS escaping | mock Claude + mock market, dev harness server |

## Tests verified with the REAL Claude API: **none** (no network or key in the build environment).
## Tests verified against LIVE market providers: **none.**
## Not run in the build environment: real FastAPI/uvicorn (not installable there), the Termux install, a real phone browser.

Run these on your device to close those gaps:
1. `./setup.sh` — installs FastAPI/uvicorn and runs the self-test against the **real FastAPI app** (mocked Claude/data, free).
2. `./finswing.sh verify-live` — one real Claude call and one real request per market provider.
3. `./finswing.sh verify-live --desk` — a full real desk run, reporting whether each employee returned valid structured JSON.

Bugs found by these tests during the build and fixed: dropped connections escaped the Claude client and market fetcher as raw
exceptions (now clean 502s); numeric strings from HTML forms were rejected by validation; history windows could begin with an
assistant message (API rejects that); the template `FINSWING_SECRET` placeholder would have been accepted as a real secret.
