"""Real market-data access. Nothing here invents a price: every candle comes from a provider response.

Markets and providers (tried in order, first success wins):
  crypto : Binance public market data (no key)
  forex  : Twelve Data (needs TWELVEDATA_API_KEY; intraday)  ->  Frankfurter / ECB daily reference rates (no key)
  india  : Twelve Data (needs key; NSE/BSE availability depends on your plan)  ->  Yahoo Finance chart endpoint
           (unofficial, no key, may be delayed; labelled as such)

Not integrated (reported honestly as "not integrated"): news, economic calendar, derivatives (OI/funding/liquidations).
"""
import http.client
import json
import re
import socket
import time
import urllib.error
import urllib.parse
import urllib.request

from . import config, core

MARKETS = ("crypto", "forex", "india")
TIMEFRAMES = ("15m", "1h", "4h", "1d")
UA = "Mozilla/5.0 (compatible; FINSWING-research-desk/" + config.VERSION + ")"
_CHECKS = {}  # provider id -> {"ok": bool, "at": str, "detail": str}  (filled by check_sources)


def _iso(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


# ---------- HTTP ----------

def _get_json(url, headers=None, timeout=None, provider="market data provider"):
    timeout = timeout or config.env_float("MARKET_TIMEOUT", 15)
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read().decode("utf-8", "replace")[:160]
        except Exception:
            pass
        raise core.AppError(502, f"{provider} returned HTTP {e.code}. {detail}".strip())
    except (socket.timeout, TimeoutError):
        raise core.AppError(504, f"{provider} timed out.")
    except urllib.error.URLError as e:
        if isinstance(e.reason, (socket.timeout, TimeoutError)):
            raise core.AppError(504, f"{provider} timed out.")
        raise core.AppError(502, f"Could not reach {provider}. Check the internet connection.")
    except (http.client.HTTPException, OSError):
        raise core.AppError(502, f"The connection to {provider} was interrupted.")
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise core.AppError(502, f"{provider} returned unreadable data.")


# ---------- symbol / timeframe normalisation ----------

def normalize_timeframe(tf):
    t = (tf or "1h").strip().lower().replace(" ", "")
    t = {"60m": "1h", "1hr": "1h", "1hour": "1h", "240m": "4h", "4hr": "4h", "d": "1d", "1day": "1d", "day": "1d",
         "daily": "1d", "15min": "15m"}.get(t, t)
    if t not in TIMEFRAMES:
        raise core.AppError(400, "Timeframe must be one of: " + ", ".join(TIMEFRAMES) + ".")
    return t


def normalize_symbol(market, asset):
    a = (asset or "").strip()
    if not a or len(a) > 40:
        raise core.AppError(400, "Enter an asset symbol.")
    if market == "crypto":
        s = re.sub(r"[^A-Za-z0-9]", "", a).upper()
        if not s:
            raise core.AppError(400, "Enter a crypto symbol such as BTCUSDT.")
        for q in ("USDT", "USDC", "BUSD", "FDUSD", "BTC", "ETH", "BNB"):
            if s.endswith(q) and len(s) > len(q):
                return s
        if s.endswith("USD") and len(s) > 3:
            return s[:-3] + "USDT"
        return s + "USDT"
    if market == "forex":
        s = re.sub(r"[^A-Za-z]", "", a).upper()
        if len(s) != 6:
            raise core.AppError(400, "Forex pairs look like EURUSD or EUR/USD.")
        return s
    if market == "india":
        s = a.upper().replace(" ", "")
        idx = {"NIFTY": "^NSEI", "NIFTY50": "^NSEI", "BANKNIFTY": "^NSEBANK", "SENSEX": "^BSESN"}
        if s in idx:
            return idx[s]
        if s.startswith("^"):
            return s
        if ":" in s:
            ex, sym = s.split(":", 1)
            return sym + (".BO" if ex == "BSE" else ".NS")
        if s.endswith((".NS", ".BO")):
            return s
        return s + ".NS"
    raise core.AppError(400, "Market must be crypto, forex or india.")


# ---------- parsers (pure functions; unit-tested) ----------

def parse_binance(raw, now_ms=None):
    """Binance /api/v3/klines -> candle dicts. Returns (candles, last_candle_closed)."""
    if not isinstance(raw, list):
        raise core.AppError(502, "Binance returned an unexpected response.")
    now_ms = now_ms if now_ms is not None else int(time.time() * 1000)
    out, closed = [], True
    for k in raw:
        out.append(dict(t=_iso(k[0] / 1000), o=_f(k[1]), h=_f(k[2]), l=_f(k[3]), c=_f(k[4]), v=_f(k[5])))
        closed = int(k[6]) < now_ms
    return out, closed


def parse_twelvedata(payload):
    if isinstance(payload, dict) and payload.get("status") == "error":
        raise core.AppError(502, "Twelve Data: " + str(payload.get("message", "request failed"))[:200])
    values = (payload or {}).get("values") if isinstance(payload, dict) else None
    if not values:
        raise core.AppError(502, "Twelve Data returned no candles for this symbol/timeframe.")
    out = []
    for r in reversed(values):  # API returns newest first
        t = str(r["datetime"]).replace(" ", "T")
        if "T" not in t:
            t += "T00:00:00"
        out.append(dict(t=t + "Z", o=_f(r.get("open")), h=_f(r.get("high")), l=_f(r.get("low")),
                        c=_f(r.get("close")), v=_f(r.get("volume"))))
    return out


def parse_yahoo(payload):
    chart = (payload or {}).get("chart") if isinstance(payload, dict) else None
    if not chart:
        raise core.AppError(502, "Yahoo returned an unexpected response.")
    if chart.get("error"):
        raise core.AppError(502, "Yahoo: " + str((chart["error"] or {}).get("description", "no data"))[:200])
    res = (chart.get("result") or [None])[0]
    if not res or not res.get("timestamp"):
        raise core.AppError(502, "Yahoo returned no candles for this symbol.")
    q = res["indicators"]["quote"][0]
    out = []
    for i, ts in enumerate(res["timestamp"]):
        c = _f(q["close"][i]) if i < len(q.get("close", [])) else None
        if c is None:
            continue
        g = lambda name: _f(q[name][i]) if i < len(q.get(name, [])) else None
        out.append(dict(t=_iso(ts), o=g("open"), h=g("high"), l=g("low"), c=c, v=g("volume")))
    if not out:
        raise core.AppError(502, "Yahoo returned no usable candles for this symbol.")
    return out, (res.get("meta") or {})


def parse_frankfurter(payload, quote):
    rates = (payload or {}).get("rates") if isinstance(payload, dict) else None
    if not rates:
        raise core.AppError(502, "Frankfurter returned no rates for this pair (it covers ECB currencies only).")
    out = []
    for d in sorted(rates):
        c = _f((rates[d] or {}).get(quote))
        if c is not None:
            out.append(dict(t=d + "T00:00:00Z", o=None, h=None, l=None, c=c, v=None))
    if not out:
        raise core.AppError(502, "Frankfurter returned no usable rates.")
    return out


# ---------- statistics ----------

def _sma(vals, n):
    return round(sum(vals[-n:]) / n, 8) if len(vals) >= n else None


def compute_stats(candles):
    """Deterministic indicators computed from the candles themselves."""
    closes = [c["c"] for c in candles if c["c"] is not None]
    if not closes:
        return {}
    stats = dict(candle_count=len(candles), last_close=closes[-1], sma20=_sma(closes, 20), sma50=_sma(closes, 50))
    if len(closes) >= 2 and closes[-2]:
        stats["change_pct_last_candle"] = round((closes[-1] / closes[-2] - 1) * 100, 4)
    full = [c for c in candles if None not in (c["h"], c["l"], c["c"])]
    if full:
        stats["window_high"] = max(c["h"] for c in full)
        stats["window_low"] = min(c["l"] for c in full)
        recent = full[-20:]
        stats["recent20_high"] = max(c["h"] for c in recent)
        stats["recent20_low"] = min(c["l"] for c in recent)
    if len(full) >= 15:
        trs = []
        for i in range(1, len(full)):
            pc = full[i - 1]["c"]
            trs.append(max(full[i]["h"] - full[i]["l"], abs(full[i]["h"] - pc), abs(full[i]["l"] - pc)))
        stats["atr14"] = round(sum(trs[-14:]) / 14, 8)
    else:
        stats["atr14"] = None
    return stats


# ---------- providers ----------

BINANCE_INTERVALS = {"15m": "15m", "1h": "1h", "4h": "4h", "1d": "1d"}
TD_INTERVALS = {"15m": "15min", "1h": "1h", "4h": "4h", "1d": "1day"}
YAHOO_INTERVALS = {"15m": ("15m", "5d"), "1h": ("60m", "1mo"), "1d": ("1d", "1y")}


def _binance(symbol, tf, limit):
    bases = [config.env("BINANCE_BASE_URL")] if config.env("BINANCE_BASE_URL") else \
        ["https://data-api.binance.vision", "https://api.binance.com"]
    err = None
    for base in bases:
        url = f"{base.rstrip('/')}/api/v3/klines?" + urllib.parse.urlencode(
            {"symbol": symbol, "interval": BINANCE_INTERVALS[tf], "limit": limit})
        try:
            candles, closed = parse_binance(_get_json(url, provider="Binance"))
            if candles:
                return dict(candles=candles, partial_last_candle=not closed, source="Binance public market data",
                            note="Spot market data from Binance. The newest candle may still be forming.")
            err = core.AppError(502, "Binance returned no candles for " + symbol + ".")
        except core.AppError as e:
            err = e
    raise err


def _twelvedata(market, symbol, tf, limit):
    key = config.env("TWELVEDATA_API_KEY")
    if not key:
        raise core.AppError(503, "TWELVEDATA_API_KEY is not set.")
    base = config.env("TWELVEDATA_BASE_URL", "https://api.twelvedata.com").rstrip("/")
    q = {"interval": TD_INTERVALS[tf], "outputsize": limit, "timezone": "UTC", "apikey": key}
    if market == "forex":
        q["symbol"] = symbol[:3] + "/" + symbol[3:]
    else:
        q["symbol"] = symbol.split(".")[0]
        q["exchange"] = "BSE" if symbol.endswith(".BO") else "NSE"
    candles = parse_twelvedata(_get_json(base + "/time_series?" + urllib.parse.urlencode(q), provider="Twelve Data"))
    return dict(candles=candles, partial_last_candle=True, source="Twelve Data",
                note="Licensed-API data via your Twelve Data plan; delay depends on that plan.")


def _frankfurter(symbol, tf, limit):
    if tf != "1d":
        raise core.AppError(400, "Frankfurter provides daily ECB reference rates only (timeframe 1d). "
                                 "Add TWELVEDATA_API_KEY for intraday forex.")
    base = config.env("FRANKFURTER_BASE_URL", "https://api.frankfurter.app").rstrip("/")
    end = time.time()
    start = end - limit * 86400 * 1.6
    url = f"{base}/{time.strftime('%Y-%m-%d', time.gmtime(start))}..{time.strftime('%Y-%m-%d', time.gmtime(end))}?" + \
          urllib.parse.urlencode({"from": symbol[:3], "to": symbol[3:]})
    candles = parse_frankfurter(_get_json(url, provider="Frankfurter"), symbol[3:])
    return dict(candles=candles[-limit:], partial_last_candle=False, source="Frankfurter (ECB reference rates)",
                note="Daily ECB reference rates: close only (no open/high/low/volume), not tradable quotes.")


def _yahoo(symbol, tf, limit):
    if tf not in YAHOO_INTERVALS:
        raise core.AppError(400, "4h candles are not available for Indian stocks from Yahoo. Use 15m, 1h or 1d "
                                 "(or add TWELVEDATA_API_KEY).")
    interval, rng = YAHOO_INTERVALS[tf]
    base = config.env("YAHOO_BASE_URL", "https://query1.finance.yahoo.com").rstrip("/")
    url = f"{base}/v8/finance/chart/{urllib.parse.quote(symbol)}?" + urllib.parse.urlencode(
        {"interval": interval, "range": rng})
    candles, meta = parse_yahoo(_get_json(url, provider="Yahoo Finance"))
    return dict(candles=candles[-limit:], partial_last_candle=True,
                source="Yahoo Finance chart endpoint (unofficial)",
                note="Unofficial, unlicensed feed; may be delayed or change without notice. "
                     "Verify prices with your broker before acting.",
                currency=meta.get("currency"), exchange=meta.get("exchangeName"))


def _chain(market):
    has_td = bool(config.env("TWELVEDATA_API_KEY"))
    if market == "crypto":
        return [("binance", lambda s, t, n: _binance(s, t, n))]
    if market == "forex":
        return ([("twelvedata", lambda s, t, n: _twelvedata("forex", s, t, n))] if has_td else []) + \
               [("frankfurter", lambda s, t, n: _frankfurter(s, t, n))]
    return ([("twelvedata", lambda s, t, n: _twelvedata("india", s, t, n))] if has_td else []) + \
           [("yahoo", lambda s, t, n: _yahoo(s, t, n))]


def fetch_candles(market, asset, timeframe, limit=150):
    """Fetch real candles. Raises core.AppError if every provider fails."""
    market = (market or "").strip().lower()
    if market not in MARKETS:
        raise core.AppError(400, "Market must be crypto, forex or india.")
    tf = normalize_timeframe(timeframe)
    symbol = normalize_symbol(market, asset)
    limit = max(20, min(int(limit), 500))
    errors = []
    for pid, fn in _chain(market):
        try:
            r = fn(symbol, tf, limit)
        except core.AppError as e:
            errors.append(f"{pid}: {e.message}")
            continue
        r.update(market=market, asset=asset.strip(), symbol=symbol, timeframe=tf, provider=pid,
                 fetched_at=_iso(time.time()), stats=compute_stats(r["candles"]))
        r["last_price"] = r["stats"].get("last_close")
        return r
    raise core.AppError(502, "No market data available. " + " | ".join(errors))


def compact(data, n=60):
    """Shrink a fetch_candles() result for use inside an AI prompt."""
    cs = data["candles"][-n:]
    return {k: data.get(k) for k in ("market", "asset", "symbol", "timeframe", "source", "note", "fetched_at",
                                     "partial_last_candle", "last_price", "stats")} | {
        "candle_columns": ["time_utc", "open", "high", "low", "close", "volume"],
        "candles": [[c["t"], c["o"], c["h"], c["l"], c["c"], c["v"]] for c in cs]}


def summary(data):
    """Small version stored with desk runs (no candle array)."""
    return {k: data.get(k) for k in ("market", "asset", "symbol", "timeframe", "source", "provider", "fetched_at",
                                     "partial_last_candle", "last_price", "stats")}


# ---------- source status ----------

SOURCES = [
    dict(id="claude", name="Claude API (AI employees)", variable="ANTHROPIC_API_KEY", needs_key=True, integrated=True,
         covers="ATLAS, NEXUS, VECTOR, SENTINEL, Desk Manager"),
    dict(id="binance", name="Binance public market data", variable=None, needs_key=False, integrated=True,
         covers="Crypto candles and prices (no key needed)"),
    dict(id="frankfurter", name="Frankfurter (ECB daily reference rates)", variable=None, needs_key=False,
         integrated=True, covers="Forex, daily close only (no key needed)"),
    dict(id="yahoo", name="Yahoo Finance chart endpoint (unofficial)", variable=None, needs_key=False, integrated=True,
         covers="Indian stocks NSE/BSE, 15m/1h/1d (no key; unofficial)"),
    dict(id="twelvedata", name="Twelve Data (optional upgrade)", variable="TWELVEDATA_API_KEY", needs_key=True,
         integrated=True, covers="Forex intraday; Indian stocks if your plan includes NSE/BSE"),
    dict(id="news", name="News", variable="NEWS_API_KEY", needs_key=True, integrated=False,
         covers="Not integrated yet. Agents are told no news was supplied."),
    dict(id="calendar", name="Economic calendar", variable="CALENDAR_API_KEY", needs_key=True, integrated=False,
         covers="Not integrated yet. Agents are told no calendar was supplied."),
    dict(id="derivatives", name="Derivatives (OI, funding, liquidations)", variable="COINGLASS_API_KEY",
         needs_key=True, integrated=False, covers="Not integrated yet."),
]


def source_status():
    out = []
    for s in SOURCES:
        row = dict(s)
        chk = _CHECKS.get(s["id"])
        if not s["integrated"]:
            row["status"] = "not integrated"
        elif s["id"] == "claude" and not config.env("ANTHROPIC_API_KEY"):
            row["status"] = "not connected"
        elif s["id"] == "twelvedata" and not config.env("TWELVEDATA_API_KEY"):
            row["status"] = "not connected (optional)"
        elif chk:
            row["status"] = ("verified OK at " if chk["ok"] else "last check FAILED at ") + chk["at"]
            row["detail"] = chk["detail"]
        elif s["needs_key"]:
            row["status"] = "key present, not yet verified"
        else:
            row["status"] = "ready, not yet verified"
        out.append(row)
    return out


def check_sources(include_claude=False):
    """Run a real, tiny request against each integrated provider and record the result."""
    probes = {
        "binance": lambda: _binance("BTCUSDT", "1h", 20),
        "frankfurter": lambda: _frankfurter("EURUSD", "1d", 20),
        "yahoo": lambda: _yahoo("RELIANCE.NS", "1d", 20),
    }
    if config.env("TWELVEDATA_API_KEY"):
        probes["twelvedata"] = lambda: _twelvedata("forex", "EURUSD", "1h", 20)
    for pid, fn in probes.items():
        try:
            r = fn()
            _CHECKS[pid] = dict(ok=True, at=_iso(time.time()), detail=f"{len(r['candles'])} candles received")
        except core.AppError as e:
            _CHECKS[pid] = dict(ok=False, at=_iso(time.time()), detail=e.message)
    if include_claude and config.env("ANTHROPIC_API_KEY"):
        from . import claude_client
        try:
            r = claude_client.complete("Reply with the single word OK.", [{"role": "user", "content": "ping"}],
                                       max_tokens=16)
            _CHECKS["claude"] = dict(ok=True, at=_iso(time.time()), detail="model " + str(r["model"]))
        except core.AppError as e:
            _CHECKS["claude"] = dict(ok=False, at=_iso(time.time()), detail=e.message)
    return source_status()
