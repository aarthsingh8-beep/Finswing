# FINSWING — Four Minds. One Trading Desk.

A research desk for **crypto, forex and Indian stocks**. Four independent Claude analysts plus an AI Desk Manager,
a FastAPI backend, SQLite storage and a phone-friendly dashboard. **Research only: it never places trades.**

| Employee | Role | Output |
|---|---|---|
| **ATLAS** | Macro & global analyst | macro regime, score, catalysts, event risk, scenarios |
| **NEXUS** | Micro & fundamental analyst | fundamental regime, score, key factors, risks |
| **VECTOR** | Chart & technical analyst (reads candles and an optional chart screenshot) | structure, levels, entry zone, invalidation, targets |
| **SENTINEL** | Risk manager with **veto power** | APPROVED / APPROVED WITH REDUCED RISK / REJECTED, flags, required changes |
| **DESK MANAGER** | Coordinator | disagreement list, final decision, consolidated report |

Each employee has its own system prompt, its own per-user conversation history, its own JSON output contract and its own
Claude calls (`ANTHROPIC_MODEL_<KEY>` can even give each a different model). Nothing is hard-coded: if Claude cannot be
reached you get an error, never a made-up answer.

## Install on Android (Termux) — about 5 minutes

1. Install **Termux** from F-Droid (not the Play Store version) and open it.
2. Run these once (copy the ZIP into Termux's home, because shared storage does not allow executable files):
   ```
   termux-setup-storage
   pkg install -y unzip
   cp ~/storage/downloads/FINSWING-complete.zip ~ && cd ~ && unzip -o FINSWING-complete.zip && cd finswing
   ./setup.sh
   ```
3. `./finswing.sh set-key` — paste your Anthropic API key (hidden; stored only in `.env`, owner-only permissions).
4. `./finswing.sh start`, then open **http://127.0.0.1:8000** in Chrome on the same phone. Register — the first account is the admin.

Also works on Linux/macOS with Python 3.10+. You never edit a Python file. API docs: **http://127.0.0.1:8000/docs**.

## Daily use

* **Trading Analysis** → pick market + asset + timeframe (optionally paste your observations, a trade plan, a chart screenshot) → *Run desk analysis*.
* Flow of one run (6 Claude calls, ~1–3 min, a few cents): ATLAS + NEXUS + VECTOR in parallel on the same real market data →
  Desk Manager lists the **disagreements** → SENTINEL reviews reports + disagreements + your limits + a deterministic risk check →
  Desk Manager writes the **final report** → code-enforced guardrails.
* **Guardrails (in code, not up to the AI):** a SENTINEL REJECTED verdict, or a REJECTED computed risk check, turns LONG/SHORT into
  *NO TRADE*. No market data / unreadable SENTINEL verdict / "Insufficient" data quality turns LONG/SHORT into *WAIT*.
  If any analyst fails, the run is marked **incomplete** and no consolidated decision is produced.
* **AI Employees** tab: chat with each employee separately and read its own history. **Research Reports**: every completed run is saved,
  with a link to the full run (every employee's report). **Trade Journal**, **Risk Management** (server-side sizing), **Settings** (limits, roles, audit log).
* Desk runs are rate-limited (`FINSWING_DESK_RUNS_PER_HOUR`, default 20) to protect your Claude spending.

## Credentials and data sources (honest status)

| Need | Provider | Key |
|---|---|---|
| AI employees | Anthropic Claude API | **`ANTHROPIC_API_KEY` required** (paid usage) |
| Crypto candles/prices | Binance public market data | none |
| Forex (daily) | Frankfurter / ECB reference rates (close only, not tradable quotes) | none |
| Forex intraday | Twelve Data | `TWELVEDATA_API_KEY` (optional; free tier exists) |
| Indian stocks | Yahoo Finance chart endpoint — **unofficial**, may be delayed or change | none |
| Indian stocks (licensed) | Twelve Data (NSE/BSE availability depends on your plan) | `TWELVEDATA_API_KEY` |
| News, economic calendar, derivatives (OI/funding/liquidations) | **not integrated** | agents are told none was supplied |

No price or headline is ever invented. If a provider fails, the run says so, the agents are told, and trade calls are blocked.
The Data Sources tab shows each provider's status and only turns green after a real request succeeded (admin "Run live check").

## What has and has not been verified

Run `./finswing.sh test` (unit tests), `./finswing.sh check` (starts the real server, HTTP self-test) and `./finswing.sh verify-live` (**your keys, real services**).

| Area | Status when this package was built |
|---|---|
| Core, auth, roles, journal, reports, limits, audit, risk engine, market parsers/statistics, agents, desk orchestration, guardrails, service layer, dashboard UI (headless Chromium) | **Tested, passing** — see TEST_REPORT.md |
| Claude integration | Exercised against a **local mock** of the Anthropic API with the real HTTP client code. **Not verified against the real Claude API** (no network/key where it was built). Run `./finswing.sh verify-live --desk`. |
| Binance / Frankfurter / Yahoo / Twelve Data | Parsers tested on fixtures shaped like their documented formats; fetching tested against a local mock. **Not verified live.** Run `./finswing.sh verify-live`. |
| FastAPI/uvicorn layer (`app/main.py`) | FastAPI was not installable where this was built. Route functions were tested with a stub framework; **real FastAPI is verified on your device by `./setup.sh` / `./finswing.sh check`.** |
| Android/Termux install | **Not tested on a device.** `setup.sh` tries the standard install and falls back to pure-Python pins. |

## Troubleshooting

* *Dependency install fails (pydantic / Rust):* re-run `./setup.sh` (it falls back to `requirements-legacy.txt`), or `pkg install python-pydantic` first.
* *"Claude is not connected":* `./finswing.sh set-key`, restart. *HTTP 404 model not found:* set `ANTHROPIC_MODEL` to a current model name from your Anthropic console.
* *HTTP 429 / credit errors:* check your Anthropic usage limits and balance.
* *Binance blocked in your region:* set `BINANCE_BASE_URL` to an allowed mirror (e.g. `https://api.binance.us`, symbols differ).
* *Indian stocks 4h:* not available from Yahoo; use 15m/1h/1d. *Forex 1h/4h/15m:* needs `TWELVEDATA_API_KEY`.
* Keep the project in Termux's home folder (not `~/storage/downloads`): SQLite and executable scripts need normal storage.
* Run `termux-wake-lock` (done automatically by `start`) so Android does not suspend the server. A phone browser that sleeps mid-run can drop the page; the run still finishes and appears under *Past runs*.

## Security notes

Passwords are scrypt-hashed; tokens are HMAC-signed (24 h); login attempts are throttled; every dynamic value in the dashboard is escaped;
`.env` is owner-only and git-ignored; the server binds to `127.0.0.1` by default. If you expose it to a network
(`FINSWING_HOST=0.0.0.0`), put it behind HTTPS and set `FINSWING_ALLOW_REGISTRATION=false` after creating your accounts.
Roles: `admin`, `analyst` (can run AI and write), `viewer` (read-only; cannot run the AI).

## Layout

```
app/        config, core (db/auth/audit), claude_client, market, risk, agents, desk, service, main (FastAPI)
frontend/   index.html (served at /)
scripts/    envtool.py, init_db.py, selftest.py, verify_live.py
tests/      unit tests + test-only mocks (tests/support) + browser_check.py
docs/       API.md
setup.sh finswing.sh requirements*.txt .env.example
```
Not financial advice. Markets are risky; verify every price with your broker before acting.
