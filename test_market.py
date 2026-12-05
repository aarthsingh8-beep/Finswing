"""Parsers are checked against fixtures shaped like each provider's documented format; fetches run against a local
mock server. NONE of this proves the live providers are reachable from your phone: use ./finswing.sh verify-live."""
import os
import unittest

from app import core, market
from tests.support.base import AppTestCase


class ParserTests(unittest.TestCase):
    def test_binance_parser_marks_forming_candle(self):
        raw = [[1700000000000, "100", "110", "90", "105", "12.5", 1700003599999, "0", 5, "0", "0", "0"],
               [1700003600000, "105", "112", "101", "111", "3", 1700007199999, "0", 5, "0", "0", "0"]]
        c, closed = market.parse_binance(raw, now_ms=1700005000000)
        self.assertEqual(c[0], dict(t="2023-11-14T22:13:20Z", o=100.0, h=110.0, l=90.0, c=105.0, v=12.5))
        self.assertFalse(closed)  # second candle ends after "now"
        self.assertTrue(market.parse_binance(raw, now_ms=1800000000000)[1])
        with self.assertRaises(core.AppError): market.parse_binance({"code": -1121, "msg": "Invalid symbol."})

    def test_twelvedata_parser_reverses_newest_first_and_handles_errors(self):
        p = {"status": "ok", "values": [{"datetime": "2026-12-03 11:00:00", "open": "2", "high": "3", "low": "1", "close": "2.5"},
                                         {"datetime": "2026-12-03 10:00:00", "open": "1", "high": "2", "low": "0.5", "close": "1.5"}]}
        c = market.parse_twelvedata(p)
        self.assertEqual([x["c"] for x in c], [1.5, 2.5])
        self.assertEqual(c[0]["t"], "2026-12-03T10:00:00Z")
        with self.assertRaises(core.AppError) as cm: market.parse_twelvedata({"status": "error", "code": 401, "message": "bad key"})
        self.assertIn("bad key", cm.exception.message)
        with self.assertRaises(core.AppError): market.parse_twelvedata({"status": "ok", "values": []})

    def test_yahoo_parser_skips_null_candles_and_reports_errors(self):
        p = {"chart": {"result": [{"meta": {"currency": "INR"}, "timestamp": [1700000000, 1700086400, 1700172800],
                                    "indicators": {"quote": [{"open": [1, None, 3], "high": [2, None, 4], "low": [0.5, None, 2],
                                                              "close": [1.5, None, 3.5], "volume": [10, None, 30]}]}}], "error": None}}
        c, meta = market.parse_yahoo(p)
        self.assertEqual(len(c), 2)
        self.assertEqual(meta["currency"], "INR")
        with self.assertRaises(core.AppError):
            market.parse_yahoo({"chart": {"result": None, "error": {"code": "Not Found", "description": "No data found"}}})

    def test_frankfurter_parser_gives_close_only(self):
        c = market.parse_frankfurter({"rates": {"2026-12-02": {"USD": 1.06}, "2026-12-01": {"USD": 1.05}}}, "USD")
        self.assertEqual([x["c"] for x in c], [1.05, 1.06])
        self.assertIsNone(c[0]["o"])
        with self.assertRaises(core.AppError): market.parse_frankfurter({"rates": {}}, "USD")

    def test_stats(self):
        cs = [dict(t=str(i), o=i, h=i + 1, l=i - 1, c=i + 0.5, v=1) for i in range(1, 61)]
        s = market.compute_stats(cs)
        self.assertEqual(s["last_close"], 60.5)
        self.assertAlmostEqual(s["sma20"], sum(c["c"] for c in cs[-20:]) / 20)
        self.assertAlmostEqual(s["sma50"], sum(c["c"] for c in cs[-50:]) / 50)
        self.assertAlmostEqual(s["atr14"], 2.0, places=6)  # TR = max(h-l=2, |h-pc|=1.5, |l-pc|=0.5) = 2
        self.assertEqual(s["window_high"], 61)
        self.assertEqual(market.compute_stats([]), {})
        closes_only = [dict(t=str(i), o=None, h=None, l=None, c=float(i), v=None) for i in range(1, 30)]
        s2 = market.compute_stats(closes_only)
        self.assertIsNone(s2["atr14"]); self.assertNotIn("window_high", s2)

    def test_symbol_and_timeframe_normalisation(self):
        n = market.normalize_symbol
        self.assertEqual(n("crypto", "btc/usdt"), "BTCUSDT")
        self.assertEqual(n("crypto", "BTC"), "BTCUSDT")
        self.assertEqual(n("crypto", "ETHUSD"), "ETHUSDT")
        self.assertEqual(n("crypto", "ETHBTC"), "ETHBTC")
        self.assertEqual(n("forex", "eur/usd"), "EURUSD")
        self.assertEqual(n("india", "reliance"), "RELIANCE.NS")
        self.assertEqual(n("india", "BSE:500325"), "500325.BO")
        self.assertEqual(n("india", "NSE:TCS"), "TCS.NS")
        self.assertEqual(n("india", "nifty"), "^NSEI")
        for bad in (("forex", "EUR"), ("crypto", ""), ("stocks", "x")):
            with self.assertRaises(core.AppError): n(*bad)
        self.assertEqual(market.normalize_timeframe("4H"), "4h")
        self.assertEqual(market.normalize_timeframe("1D"), "1d")
        self.assertEqual(market.normalize_timeframe("60m"), "1h")
        with self.assertRaises(core.AppError): market.normalize_timeframe("5m")


class FetchTests(AppTestCase):
    use_claude = False

    def test_crypto_fetch_via_binance_shape(self):
        d = market.fetch_candles("crypto", "BTCUSDT", "4h", limit=80)
        self.assertEqual(d["symbol"], "BTCUSDT"); self.assertEqual(d["provider"], "binance")
        self.assertEqual(len(d["candles"]), 80)
        self.assertTrue(d["stats"]["atr14"] > 0)
        self.assertEqual(d["last_price"], d["candles"][-1]["c"])
        self.assertTrue(d["fetched_at"].endswith("Z"))
        self.assertIn("/api/v3/klines", self.market.requests[-1][0])
        self.assertEqual(self.market.requests[-1][1]["interval"], "4h")

    def test_forex_uses_frankfurter_without_key_and_rejects_intraday(self):
        d = market.fetch_candles("forex", "EUR/USD", "1d")
        self.assertEqual(d["provider"], "frankfurter"); self.assertIsNone(d["candles"][0]["h"])
        with self.assertRaises(core.AppError) as cm: market.fetch_candles("forex", "EURUSD", "1h")
        self.assertIn("TWELVEDATA_API_KEY", cm.exception.message)

    def test_forex_prefers_twelvedata_when_key_present(self):
        os.environ["TWELVEDATA_API_KEY"] = "td-test-key"
        self.addCleanup(os.environ.pop, "TWELVEDATA_API_KEY", None)
        d = market.fetch_candles("forex", "EURUSD", "1h", limit=30)
        self.assertEqual(d["provider"], "twelvedata")
        self.assertEqual(self.market.requests[-1][1]["symbol"], "EUR/USD")
        self.assertEqual(self.market.requests[-1][1]["timezone"], "UTC")

    def test_twelvedata_bad_key_falls_back_and_reports(self):
        os.environ["TWELVEDATA_API_KEY"] = "wrong"
        self.addCleanup(os.environ.pop, "TWELVEDATA_API_KEY", None)
        d = market.fetch_candles("forex", "EURUSD", "1d")  # twelvedata fails -> frankfurter
        self.assertEqual(d["provider"], "frankfurter")
        with self.assertRaises(core.AppError) as cm: market.fetch_candles("forex", "EURUSD", "1h")
        self.assertIn("twelvedata", cm.exception.message)

    def test_india_uses_yahoo_and_blocks_4h(self):
        d = market.fetch_candles("india", "RELIANCE", "1d", limit=40)
        self.assertEqual(d["provider"], "yahoo"); self.assertEqual(d["symbol"], "RELIANCE.NS")
        self.assertEqual(d["currency"], "INR"); self.assertIn("unofficial", d["source"].lower())
        with self.assertRaises(core.AppError) as cm: market.fetch_candles("india", "RELIANCE", "4h")
        self.assertIn("4h", cm.exception.message)

    def test_provider_failure_is_an_error_not_invented_data(self):
        self.market.force_error["/api/v3/klines"] = 451
        try:
            with self.assertRaises(core.AppError) as cm: market.fetch_candles("crypto", "BTCUSDT", "1h")
            self.assertEqual(cm.exception.status, 502); self.assertIn("451", cm.exception.message)
        finally:
            self.market.force_error.clear()

    def test_compact_and_summary_shapes(self):
        d = market.fetch_candles("crypto", "ETHUSDT", "1h", limit=100)
        c = market.compact(d, n=10)
        self.assertEqual(len(c["candles"]), 10); self.assertEqual(len(c["candles"][0]), 6)
        self.assertNotIn("candles", market.summary(d))

    def test_source_status_is_honest(self):
        os.environ.pop("TWELVEDATA_API_KEY", None)
        by = {s["id"]: s for s in market.source_status()}
        self.assertEqual(by["news"]["status"], "not integrated")
        self.assertEqual(by["calendar"]["status"], "not integrated")
        self.assertEqual(by["twelvedata"]["status"], "not connected (optional)")
        self.assertEqual(by["claude"]["status"], "not connected")  # no key in this class
        res = {s["id"]: s for s in market.check_sources()}
        for pid in ("binance", "frankfurter", "yahoo"):
            self.assertTrue(res[pid]["status"].startswith("verified OK"), res[pid])


if __name__ == "__main__":
    unittest.main()
