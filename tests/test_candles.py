"""Candlestick charts: Page 5 coin detail + Page 3 homepage chart
+ Page 4 name/ticker rows — pump.fun-only rebuild.

Rules under test:
- Candles are real OHLC buckets of real points: open is the first
  price in the bucket, close the last, high/low the extremes. A
  bucket with one point is a real candle (open = high = low =
  close). Empty input builds no candles — the page says the candles
  are still building (or there is no data yet), never a made-up
  chart. Fewer than two candles draws nothing.
- Page 5: the detail chart is a real candlestick chart by default,
  built from real GeckoTerminal OHLCV history for the coin's own
  pool from the start — so a fresh coin shows its market right
  away instead of "still building" — extended live by the feed's
  recorded ticks past the last history candle
  (mint_candles_from_feed / fetch_market_chart with a feed — there
  is no CoinGecko OHLC any more, and symbols are not coins),
  candles only — the line view and its corner toggle are gone
  (coin detail remake, James 2026-12-08); the chart draws its own
  right price axis and bottom time axis, and the range is a
  dropdown inside the chart card. The chart does not redraw every
  second: live ticks re-render it at most once per candle interval,
  via the candles endpoint. The price number still updates every
  second — that is the price, not the chart. GeckoTerminal is chart
  history display only — never a trading price — and any failure
  falls back to the feed's ticks alone, never a made-up chart.
- Page 3: the homepage balance area has a compact candlestick chart
  with duration options (1h / 1d / 1w / 1m / 1y / All) and the same
  candle/line toggle. Its candles come ONLY from the recorded
  portfolio snapshots — thin history says so plainly.
- Page 4: every coins-list row shows the coin's name and its ticker
  in its own span, so a long name can truncate but the ticker never
  can. Held mints show their real name + symbol from the feed when
  it names them, and the honest "Unknown coin" label (empty ticker)
  when nothing names them — the old "Pump.fun token …" label is
  gone, and a mint address is never shown as a name.
No SOL moves in these tests; real execution is a recording mock.
"""

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from tradingbot import candles as candles_mod
import tradingbot.charts as charts_mod
import tradingbot.prices as prices
import tradingbot.routes as routes
from helpers import csrf, make_client, signup
from tradingbot.pnl import record_snapshot

MINT = "11111111111111111111111111111111"

# One day of CoinGecko OHLC: 30-minute candles [ts, o, h, l, c].
BASE_TS = 1790000000000
# Feed-tick start, aligned to a 15-minute bucket boundary so a run
# of 5-second ticks never straddles a bucket edge by accident.
ALIGNED_BASE_TS = (BASE_TS // 900_000) * 900_000

MINT_PRICES = {MINT: 0.5}
MINT_IDENTITIES = {MINT: {"name": "Test Coin", "symbol": "TEST"}}
MINT_1H = {MINT: 2.5}


def fake_chart(points):
    return {"points": [{"ts": 1790000000000 + i * 60000, "price": p}
                       for i, p in enumerate(points)], "error": None}


def make_prices(changes):
    out = {}
    for c, tup in changes.items():
        price, ch24 = tup[0], tup[1]
        ch1h = tup[2] if len(tup) > 2 else None
        out[c] = {"price": price, "change_24h": ch24,
                  "change_1h": ch1h}
    return {"prices": out, "source": "snapshot", "as_of": "test"}


class FakeRpc:
    instances = []
    balance_lamports = 0

    def __init__(self, url, http_post=None, timeout=20):
        self.url = url
        self.send_calls = []
        FakeRpc.instances.append(self)

    def get_balance_lamports(self, pubkey):
        return FakeRpc.balance_lamports

    def get_latest_blockhash(self):
        return "11111111111111111111111111111111"

    def send_transaction(self, signed_b64):
        self.send_calls.append(signed_b64)
        return "fakesig1111111111111111111111111111111111111111"

    def confirm_transaction(self, signature, attempts=5, delay_seconds=1.0):
        return True


class CandleBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app, self.client = make_client(self.tmp.name)
        self.rpc_patch = mock.patch.object(routes, "SolanaRpcClient",
                                           FakeRpc)
        self.rpc_patch.start()
        FakeRpc.instances.clear()
        FakeRpc.balance_lamports = 0
        # Single price source: SOL is the feed's SOL tick only
        # (get_prices is gone); mint prices come from one batched
        # Helius chain read; the 1h change comes from the feed's
        # own tick history (feed.change_over).
        self.prices_patch = mock.patch.object(
            routes, "_feed_sol_price_usd", return_value=10.0)
        self.prices_patch.start()
        self.price_patch = mock.patch.object(
            prices, "get_price", return_value=(10.0, "snapshot", "test"))
        self.price_patch.start()
        self.trenches_patch = mock.patch.object(
            routes, "fetch_trenches_scan",
            return_value={"candidates": [], "prices": {},
                          "source": "dexscreener", "as_of": "test",
                          "error": None})
        self.trenches_patch.start()
        routes._TRENCHES_CACHE.update(
            {"at": 0.0, "rows": None, "error": None})
        # Mint feeds: keep every render local — no live DexScreener
        # or RPC calls from the routes under test.
        self.mint_prices_patch = mock.patch.object(
            routes, "_chain_prices_for_mints",
            side_effect=lambda app, mints: {
                m: MINT_PRICES[m] for m in (mints or [])
                if m in MINT_PRICES})
        self.mint_prices_patch.start()
        self.feed = self.app.config["LIVE_FEED"]
        self.mint_1h_patch = mock.patch.object(
            self.feed, "change_over",
            side_effect=lambda coin, window, now=None: MINT_1H.get(coin))
        self.mint_1h_patch.start()
        self.mint_ident_patch = mock.patch.object(
            routes, "fetch_mint_identities",
            side_effect=lambda mints: {
                m: MINT_IDENTITIES[m] for m in (mints or [])
                if m in MINT_IDENTITIES})
        self.mint_ident_patch.start()
        self.meta_patch = mock.patch.object(
            routes, "ensure_coin_meta", return_value=None)
        self.meta_patch.start()
        signup(self.client, "alice")
        self.db = self.app.config["DB"]
        self.user_id = self.db.execute(
            "SELECT id FROM users WHERE username = 'alice'"
        ).fetchone()["id"]

    def tearDown(self):
        self.meta_patch.stop()
        self.mint_ident_patch.stop()
        self.mint_1h_patch.stop()
        self.mint_prices_patch.stop()
        self.trenches_patch.stop()
        self.price_patch.stop()
        self.prices_patch.stop()
        self.rpc_patch.stop()
        self.tmp.cleanup()

    def _html(self, path):
        resp = self.client.get(path)
        self.assertEqual(resp.status_code, 200, path)
        return resp.get_data(as_text=True)

    def _choose_mode(self, mode):
        resp = self.client.post("/choose-mode", data={
            "csrf_token": csrf(self.client, "/wallet"), "mode": mode})
        self.assertEqual(resp.status_code, 302)
        return resp

    def _buy_mint(self, mint=MINT, usd="10"):
        # Paper buy in $ at the mocked mint price (0.5): $10 buys
        # 20 tokens. SOL is never a buyable coin any more.
        return self.client.post(f"/coins/{mint}/buy", data={
            "csrf_token": csrf(self.client, f"/coins/{mint}/detail"),
            "usd": usd, "bot_id": ""})

    def _hold_mint(self, amount=100.0, avg_price=0.01, mint=MINT):
        self.db.execute(
            "INSERT INTO paper_holdings (user_id, coin_id, amount, "
            "avg_price) VALUES (?, ?, ?, ?)",
            (self.user_id, mint, amount, avg_price))
        self.db.commit()

    def _ingest_ticks(self, mint=MINT, count=30,
                     start=ALIGNED_BASE_TS / 1000.0, step=5.0,
                     base_price=0.5):
        feed = self.app.config["LIVE_FEED"]
        for i in range(count):
            feed.ingest(mint, base_price + (i % 5) * 0.01, "test",
                        now=start + i * step)


class TestBuildCandles(unittest.TestCase):
    def test_ohlc_aggregation_across_buckets(self):
        points = [
            {"ts": 0, "price": 10.0},
            {"ts": 30_000, "price": 12.0},
            {"ts": 59_000, "price": 9.0},
            {"ts": 60_000, "price": 11.0},
            {"ts": 90_000, "price": 15.0},
            {"ts": 119_000, "price": 13.0},
        ]
        candles = candles_mod.build_candles(points, 60)
        self.assertEqual(len(candles), 2)
        self.assertEqual(candles[0], {"ts": 0, "open": 10.0,
                                      "high": 12.0, "low": 9.0,
                                      "close": 9.0})
        self.assertEqual(candles[1], {"ts": 60_000, "open": 11.0,
                                      "high": 15.0, "low": 11.0,
                                      "close": 13.0})

    def test_point_on_bucket_edge_starts_new_bucket(self):
        points = [{"ts": 59_999, "price": 10.0},
                  {"ts": 60_000, "price": 11.0}]
        candles = candles_mod.build_candles(points, 60)
        self.assertEqual(len(candles), 2)
        self.assertEqual(candles[1]["open"], 11.0)

    def test_single_point_bucket_is_a_real_candle(self):
        candles = candles_mod.build_candles(
            [{"ts": 0, "price": 10.0}], 60)
        self.assertEqual(candles, [{"ts": 0, "open": 10.0,
                                    "high": 10.0, "low": 10.0,
                                    "close": 10.0}])

    def test_empty_input_builds_no_candles(self):
        self.assertEqual(candles_mod.build_candles([], 60), [])
        self.assertEqual(candles_mod.build_candles(None, 60), [])

    def test_unsorted_points_are_sorted_oldest_first(self):
        points = [{"ts": 120_000, "price": 13.0},
                  {"ts": 0, "price": 10.0},
                  {"ts": 60_000, "price": 11.0}]
        candles = candles_mod.build_candles(points, 60)
        self.assertEqual([c["ts"] for c in candles],
                         [0, 60_000, 120_000])

    def test_snapshot_rows_normalize(self):
        points = [
            {"created_at": "2026-11-10T00:00:00Z",
             "total_value_usd": 100.0},
            {"created_at": "2026-11-10T00:01:00Z",
             "total_value_usd": 102.0},
            {"created_at": "2026-11-10T00:02:00Z",
             "total_value_usd": 101.0},
        ]
        candles = candles_mod.build_candles(points, 60)
        self.assertEqual(len(candles), 3)
        self.assertEqual(candles[0]["open"], 100.0)
        self.assertEqual(candles[2]["close"], 101.0)

    def test_bad_points_are_dropped_never_guessed(self):
        points = [{"ts": 0, "price": 10.0},
                  {"ts": 60_000, "price": None},
                  {"ts": 120_000, "price": "nope"},
                  {"ts": None, "price": 12.0}]
        candles = candles_mod.build_candles(points, 60)
        self.assertEqual(len(candles), 1)

    def test_intervals_fit_the_range(self):
        self.assertEqual(candles_mod.interval_for_home("1h"), 300)
        self.assertEqual(candles_mod.interval_for_home("1d"), 3600)
        self.assertEqual(candles_mod.interval_for_home("1w"), 21600)
        self.assertEqual(candles_mod.interval_for_home("all"), 86400)
        self.assertEqual(candles_mod.interval_for_home(
            "all", 400 * 86400), 604800)
        self.assertEqual(candles_mod.interval_for_mint("24h"), 60)
        self.assertEqual(candles_mod.interval_for_mint("1w"), 900)

    def test_interval_labels_are_plain_words(self):
        self.assertEqual(candles_mod.interval_label(60), "1 minute")
        self.assertEqual(candles_mod.interval_label(1800), "30 minutes")
        self.assertEqual(candles_mod.interval_label(14400), "4 hours")
        self.assertEqual(candles_mod.interval_label(345600), "4 days")


class TestCandlesSvg(unittest.TestCase):
    def _candles(self):
        return [
            {"ts": 0, "open": 10.0, "high": 12.0, "low": 9.0,
             "close": 11.0},
            {"ts": 60_000, "open": 11.0, "high": 11.5, "low": 10.0,
             "close": 10.5},
            {"ts": 120_000, "open": 10.5, "high": 13.0, "low": 10.5,
             "close": 13.0},
        ]

    def test_candle_svg_has_wicks_and_bodies(self):
        svg = candles_mod.candles_svg(self._candles())
        self.assertIn("<svg", svg)
        self.assertIn('aria-label="Candlestick chart"', svg)
        # One wick line + one body rect per candle.
        self.assertEqual(svg.count("<line"), 3)
        self.assertEqual(svg.count("<rect"), 3)
        # Up candles green, down candles red (the app's data colours).
        self.assertIn("#4ade80", svg)
        self.assertIn("#f87171", svg)

    def test_line_svg_uses_the_same_candles(self):
        line = candles_mod.line_svg(self._candles())
        self.assertIn("<svg", line)
        self.assertIn('aria-label="Price chart"', line)
        self.assertIn("<polyline", line)
        # The line passes through the closes: 11.0, 10.5, 13.0.
        # It is drawn from the candle data, not a second fetch.
        self.assertNotIn("Candlestick", line)

    def test_fewer_than_two_candles_draws_nothing(self):
        self.assertEqual(candles_mod.candles_svg([]), "")
        self.assertEqual(candles_mod.candles_svg(
            [{"ts": 0, "open": 10.0, "high": 10.0, "low": 10.0,
              "close": 10.0}]), "")
        self.assertEqual(candles_mod.line_svg([]), "")


def _raising_http_get(url):
    """A GeckoTerminal that is down: every call raises, so the
    chart must fall back to the feed's ticks alone — determinism,
    never the live API in a unit test."""
    raise RuntimeError("geckoterminal down")


def _fixture_gt_http_get(rows_1m=None, rows_5m=None):
    """A GeckoTerminal fixture: the mint's pool lookup returns one
    pump.fun pool, and the OHLCV endpoint returns the given rows
    ([ts_seconds, open, high, low, close, volume], newest first,
    as the real API returns them). Rows are fixture data, never
    picture numbers."""
    def _get(url):
        if "/tokens/" in url and "/pools" in url:
            return {"data": [{"attributes": {
                "address": "POOLADDR", "reserve_in_usd": "100"},
                "relationships": {"dex": {"data": {
                    "id": "pump-fun"}}}}]}
        if "/ohlcv/minute" in url:
            rows = rows_1m if "aggregate=1" in url else rows_5m
            return {"data": {"attributes": {
                "ohlcv_list": list(reversed(rows or []))}}}
        raise AssertionError("unexpected url: %s" % url)
    return _get


class TestFetchMarketChart(unittest.TestCase):
    """The detail chart is real history first: fetch_market_chart
    and mint_candles_from_feed take GeckoTerminal OHLCV history
    for the coin's own pool — so a fresh coin shows its market
    from the start — and extend it live with the feed's recorded
    ticks past the last history candle. GeckoTerminal is chart
    history display only, never a trading price. Any failure
    falls back to the feed's ticks alone; a mint with neither
    returns no points and an error, never a made-up chart.
    CoinGecko OHLC (fetch_ohlc) is gone, and a symbol is not a
    coin any more."""

    def setUp(self):
        charts_mod._gt_history_cache.clear()
        charts_mod._gt_pool_cache.clear()
        charts_mod._gt_ohlcv_cache.clear()

    def _feed_with_ticks(self, count=10, step=60.0, base_price=0.5):
        from tradingbot.livefeed import LiveFeed

        feed = LiveFeed()
        base = ALIGNED_BASE_TS / 1000.0
        for i in range(count):
            feed.ingest(MINT, base_price + i * 0.01, "test",
                        now=base + i * step)
        return feed

    def _gt_rows(self, count=6, step=300, base_price=0.5):
        """Fixture OHLCV rows, oldest first: `count` 5-minute
        candles starting at the aligned base, rising 0.01 each."""
        base = ALIGNED_BASE_TS // 1000
        rows = []
        for i in range(count):
            price = base_price + i * 0.01
            rows.append([base + i * step, price, price + 0.005,
                         price - 0.005, price, 100])
        return rows

    def test_market_chart_from_feed_ticks(self):
        from tradingbot.charts import fetch_market_chart

        feed = self._feed_with_ticks()
        out = fetch_market_chart(MINT, 1, feed=feed,
                                 http_get=_raising_http_get)
        self.assertIsNone(out["error"])
        self.assertEqual(len(out["points"]), 10)
        self.assertEqual(out["points"][0]["price"], 0.5)
        self.assertEqual(out["points"][-1]["price"], 0.59)
        self.assertEqual(out["points"][0]["ts"], ALIGNED_BASE_TS)

    def test_market_chart_window_bounds_old_ticks(self):
        from tradingbot.charts import fetch_market_chart

        feed = self._feed_with_ticks()
        # 10 ticks a minute apart; a ~86-second window keeps only
        # the last two.
        out = fetch_market_chart(MINT, 0.001, feed=feed,
                                 http_get=_raising_http_get)
        self.assertIsNone(out["error"])
        self.assertEqual(len(out["points"]), 2)

    def test_market_chart_mint_with_no_ticks_is_an_error(self):
        from tradingbot.charts import fetch_market_chart
        from tradingbot.livefeed import LiveFeed

        out = fetch_market_chart(MINT, 1, feed=LiveFeed(),
                                 http_get=_raising_http_get)
        self.assertEqual(out["points"], [])
        self.assertIsNotNone(out["error"])
        self.assertIn("no live ticks", out["error"])

    def test_market_chart_symbol_is_not_a_coin(self):
        from tradingbot.charts import fetch_market_chart

        out = fetch_market_chart("SOL", 1,
                                 feed=self._feed_with_ticks(),
                                 http_get=_raising_http_get)
        self.assertEqual(out["points"], [])
        self.assertIn("no chart history", out["error"])

    def test_market_chart_without_feed_is_an_error(self):
        from tradingbot.charts import fetch_market_chart

        out = fetch_market_chart(MINT, 1, feed=None,
                                 http_get=_raising_http_get)
        self.assertEqual(out["points"], [])
        self.assertIn("live feed unavailable", out["error"])

    def test_mint_candles_from_feed(self):
        from tradingbot.charts import mint_candles_from_feed

        feed = self._feed_with_ticks(count=30, step=5.0)
        candles = mint_candles_from_feed(MINT, 60, feed,
                                         http_get=_raising_http_get)
        # 30 ticks over 150s in 1-minute buckets: 3 candles.
        self.assertEqual(len(candles), 3)
        # First bucket: 12 ticks rising 0.50 -> 0.61 in 0.01 steps.
        self.assertEqual(candles[0]["open"], 0.5)
        self.assertEqual(candles[0]["high"], 0.61)
        self.assertEqual(candles[0]["low"], 0.5)
        self.assertEqual(candles[0]["close"], 0.61)

    def test_mint_candles_without_feed_is_empty(self):
        from tradingbot.charts import mint_candles_from_feed
        from tradingbot.livefeed import LiveFeed

        self.assertEqual(
            mint_candles_from_feed(MINT, 60, None,
                                   http_get=_raising_http_get), [])
        self.assertEqual(
            mint_candles_from_feed(MINT, 60, LiveFeed(),
                                   http_get=_raising_http_get), [])

    def test_market_chart_shows_history_for_a_fresh_coin(self):
        """A fresh coin with no feed ticks at all still has a
        chart: its real GeckoTerminal history, from the start."""
        from tradingbot.charts import fetch_market_chart
        from tradingbot.livefeed import LiveFeed

        rows = self._gt_rows()
        out = fetch_market_chart(
            MINT, 1, feed=LiveFeed(),
            http_get=_fixture_gt_http_get(rows_5m=rows))
        self.assertIsNone(out["error"])
        self.assertEqual(len(out["points"]), 6)
        self.assertEqual(out["points"][0]["price"], 0.5)
        self.assertEqual(out["points"][-1]["price"], 0.55)
        self.assertEqual(out["points"][0]["ts"], ALIGNED_BASE_TS)

    def test_mint_candles_show_history_for_a_fresh_coin(self):
        """The same fresh coin's candlesticks are the history
        rows themselves — one real candle per minute."""
        from tradingbot.charts import mint_candles_from_feed
        from tradingbot.livefeed import LiveFeed

        rows = [[ALIGNED_BASE_TS // 1000 + i * 60,
                 0.5 + i * 0.01, 0.5 + i * 0.01 + 0.005,
                 0.5 + i * 0.01 - 0.005, 0.5 + i * 0.01, 100]
                for i in range(5)]
        candles = mint_candles_from_feed(
            MINT, 60, LiveFeed(),
            http_get=_fixture_gt_http_get(rows_1m=rows))
        self.assertEqual(len(candles), 5)
        self.assertEqual(candles[0]["open"], 0.5)
        self.assertEqual(candles[-1]["close"], 0.54)
        self.assertEqual(candles[0]["ts"], ALIGNED_BASE_TS)

    def test_market_chart_merges_history_and_live_tail(self):
        """History closes plus feed ticks newer than the last
        history candle — the live tail extends the series, and
        no point is drawn twice."""
        from tradingbot.charts import fetch_market_chart

        rows = self._gt_rows()
        # Move the feed ticks past the last history candle.
        from tradingbot.livefeed import LiveFeed
        feed = LiveFeed()
        base = ALIGNED_BASE_TS / 1000.0 + 6 * 300
        feed.ingest(MINT, 0.6, "test", now=base)
        feed.ingest(MINT, 0.61, "test", now=base + 60)
        out = fetch_market_chart(
            MINT, 1, feed=feed,
            http_get=_fixture_gt_http_get(rows_5m=rows))
        self.assertIsNone(out["error"])
        self.assertEqual(len(out["points"]), 8)
        self.assertEqual(out["points"][0]["price"], 0.5)
        self.assertEqual(out["points"][-1]["price"], 0.61)

    def test_mint_candles_merge_history_and_live_tail(self):
        """History candles plus tail candles from feed ticks
        newer than the last history candle — no bucket twice."""
        from tradingbot.charts import mint_candles_from_feed
        from tradingbot.livefeed import LiveFeed

        rows = [[ALIGNED_BASE_TS // 1000 + i * 60,
                 0.5 + i * 0.01, 0.5 + i * 0.01 + 0.005,
                 0.5 + i * 0.01 - 0.005, 0.5 + i * 0.01, 100]
                for i in range(5)]
        feed = LiveFeed()
        base = ALIGNED_BASE_TS / 1000.0 + 5 * 60
        feed.ingest(MINT, 0.55, "test", now=base)
        feed.ingest(MINT, 0.56, "test", now=base + 60)
        candles = mint_candles_from_feed(
            MINT, 60, feed,
            http_get=_fixture_gt_http_get(rows_1m=rows))
        self.assertEqual(len(candles), 7)
        self.assertEqual(candles[0]["open"], 0.5)
        self.assertEqual(candles[-1]["close"], 0.56)

    def test_geckoterminal_failure_falls_back_to_feed(self):
        """The API down: the chart is the feed's ticks alone —
        never an error page, never a made-up chart."""
        from tradingbot.charts import fetch_market_chart
        from tradingbot.charts import mint_candles_from_feed

        feed = self._feed_with_ticks()
        out = fetch_market_chart(MINT, 1, feed=feed,
                                 http_get=_raising_http_get)
        self.assertIsNone(out["error"])
        self.assertEqual(len(out["points"]), 10)
        candles = mint_candles_from_feed(
            MINT, 60, self._feed_with_ticks(count=30, step=5.0),
            http_get=_raising_http_get)
        self.assertEqual(len(candles), 3)

    def test_geckoterminal_ohlcv_empty_on_failure(self):
        from tradingbot.charts import geckoterminal_ohlcv

        self.assertEqual(
            geckoterminal_ohlcv(MINT, "minute", 5, 288,
                                http_get=_raising_http_get), [])
        self.assertEqual(
            geckoterminal_ohlcv("SOL", "minute", 5, 288,
                                http_get=_raising_http_get), [])


class TestMintIdentities(unittest.TestCase):
    def test_identity_from_best_pair(self):
        from tradingbot.trenches import fetch_mint_identities

        def fake_get(url):
            return {"pairs": [
                {"chainId": "solana", "dexId": "pumpfun",
                 "priceUsd": "0.5",
                 "liquidity": {"usd": 100},
                 "baseToken": {"address": MINT, "name": "Test Coin",
                               "symbol": "TEST"}},
                {"chainId": "solana", "dexId": "pumpfun",
                 "priceUsd": "0.5",
                 "liquidity": {"usd": 50},
                 "baseToken": {"address": MINT, "name": "Other",
                               "symbol": "OTHR"}},
            ]}

        out = fetch_mint_identities([MINT], http_get=fake_get)
        # Highest-liquidity pair wins.
        self.assertEqual(out[MINT], {"name": "Test Coin",
                                     "symbol": "TEST"})

    def test_unnamed_mint_is_left_out(self):
        from tradingbot.trenches import fetch_mint_identities

        def fake_get(url):
            return {"pairs": [
                {"chainId": "solana", "dexId": "pumpfun",
                 "priceUsd": "0.5", "liquidity": {"usd": 100},
                 "baseToken": {"address": MINT}},
            ]}

        self.assertEqual(
            fetch_mint_identities([MINT], http_get=fake_get), {})

    def test_identity_failure_returns_empty(self):
        from tradingbot.trenches import fetch_mint_identities

        def boom(url):
            raise RuntimeError("feed down")

        self.assertEqual(
            fetch_mint_identities([MINT], http_get=boom), {})


class TestLiveFeedHistory(unittest.TestCase):
    def test_ingest_records_ticks_oldest_first(self):
        from tradingbot.livefeed import LiveFeed

        feed = LiveFeed()
        feed.ingest("SOL", 10.0, "test", now=1000.0)
        feed.ingest("SOL", 11.0, "test", now=1005.0)
        feed.ingest("SOL", 12.0, "test", now=1010.0)
        self.assertEqual(feed.history("SOL"),
                         [(1000.0, 10.0), (1005.0, 11.0),
                          (1010.0, 12.0)])

    def test_rejected_ticks_never_enter_history(self):
        from tradingbot.livefeed import LiveFeed

        feed = LiveFeed()
        feed.ingest("SOL", 10.0, "test", now=1000.0)
        # A 100x jump is rejected by validation...
        self.assertFalse(feed.ingest("SOL", 1000.0, "test",
                                     now=1005.0))
        self.assertEqual(feed.history("SOL"), [(1000.0, 10.0)])

    def test_unknown_coin_has_no_history(self):
        from tradingbot.livefeed import LiveFeed

        self.assertEqual(LiveFeed().history("NOPE"), [])


class TestCoinDetailCandles(CandleBase):
    def setUp(self):
        super().setUp()
        self._choose_mode("paper")
        self.chart_patch = mock.patch.object(
            routes, "fetch_market_chart",
            side_effect=lambda coin, days, feed=None, **kw: fake_chart(
                [80.0, 84.0, 86.0, 90.0, 88.0]))
        self.chart_patch.start()
        self.flow_patch = mock.patch.object(
            routes, "fetch_trade_flow",
            return_value={"buys": 120, "sells": 80,
                          "buys_pct": 60.0, "sells_pct": 40.0})
        self.flow_patch.start()
        # No GeckoTerminal history in these tests: the detail chart
        # is exercised from the feed's recorded ticks alone, so no
        # test depends on the live API. The history path has its
        # own fixture tests below (TestFetchMarketChart).
        self.gt_patch = mock.patch.object(
            charts_mod, "geckoterminal_ohlcv", return_value=[])
        self.gt_patch.start()
        self.addCleanup(self.chart_patch.stop)
        self.addCleanup(self.flow_patch.stop)
        self.addCleanup(self.gt_patch.stop)

    def test_detail_shows_candlesticks_only_with_range_dropdown(self):
        # Held, so the row comes from _coin_rows and carries the
        # feed's real name — an unheld mint's detail row names
        # nothing but its stored coin_meta. Candles only: the line
        # view and its toggle are gone (coin detail remake, James
        # 2026-12-08); the range pills are a dropdown inside the
        # chart card.
        self._hold_mint()
        self._ingest_ticks()
        html = self._html(f"/coins/{MINT}/detail")
        # Candlestick view only — no line view, no toggle.
        self.assertIn('aria-label="Candlestick chart"', html)
        self.assertNotIn('aria-label="Price chart"', html)
        self.assertNotIn('id="chart-view-toggle"', html)
        self.assertNotIn("data-chart-toggle", html)
        self.assertNotIn('data-chart-view="line"', html)
        self.assertIn('data-chart-view="candles"', html)
        # The range dropdown lives inside the chart card.
        self.assertIn("data-chart-range-select", html)
        for label in ("24H", "1D", "1W", "1M", "1Y", "All"):
            self.assertIn(f">{label}<", html)
        self.assertNotIn("chart-ranges", html)
        self.assertNotIn('class="range-btn', html)
        # Mint candles are 1-minute buckets on the 24h range.
        self.assertIn("1 minute each", html)
        # 24h high/low still come from the market chart.
        self.assertIn("24h High", html)
        self.assertIn("$90.0000", html)
        self.assertIn("24h Low", html)
        self.assertIn("$80.0000", html)
        # The row names the mint from the mocked feed identity.
        self.assertIn("Test Coin", html)

    def test_detail_chart_no_longer_redraws_every_second(self):
        self._ingest_ticks()
        html = self._html(f"/coins/{MINT}/detail")
        self.assertNotIn("updating every second", html)
        self.assertNotIn('id="live-chart-svg"', html)
        self.assertNotIn('id="live-chart-line"', html)
        # The live price readout + last-updated time stay.
        self.assertIn('id="live-price"', html)
        self.assertIn('id="live-updated"', html)
        self.assertIn('id="live-chart"', html)
        self.assertIn(f'data-tick-url="/api/coins/{MINT}/tick"', html)

    def test_detail_no_chart_data_says_still_building(self):
        with mock.patch.object(
                routes, "fetch_market_chart",
                return_value={"points": [], "error":
                              "no chart history"}):
            html = self._html(f"/coins/{MINT}/detail")
        # A mint with no feed history says the candles are still
        # building — never a made-up chart.
        self.assertIn("Candles are still building", html)
        self.assertIn("Chart: no chart history", html)
        self.assertNotIn('aria-label="Candlestick chart"', html)
        self.assertNotIn('id="chart-view-toggle"', html)
        # The live price block is still on the page.
        self.assertIn('id="live-chart"', html)
        self.assertIn("Waiting for the first live tick", html)
        self.assertIn("24h High", html)
        self.assertIn("—", html)

    def test_detail_mint_with_no_feed_history_is_still_building(self):
        self._hold_mint()
        # No feed ticks ingested and no GeckoTerminal history
        # (patched to none above): no candles, even though the
        # mocked market chart has points — candles come from real
        # history + the feed, never invented.
        html = self._html(f"/coins/{MINT}/detail")
        self.assertIn("Candles are still building", html)
        self.assertNotIn('aria-label="Candlestick chart"', html)
        self.assertNotIn('id="chart-view-toggle"', html)

    def test_detail_mint_with_feed_history_shows_candles(self):
        self._hold_mint()
        self._ingest_ticks()
        html = self._html(f"/coins/{MINT}/detail")
        self.assertIn('aria-label="Candlestick chart"', html)
        self.assertNotIn('id="chart-view-toggle"', html)
        self.assertIn("1 minute each", html)

    def test_candles_endpoint_returns_fresh_svgs(self):
        self._ingest_ticks()
        resp = self.client.get(f"/api/coins/{MINT}/candles?range=24h")
        self.assertEqual(resp.status_code, 200)
        data = json.loads(resp.get_data(as_text=True))
        self.assertTrue(data["ok"])
        # 30 ticks over 150s in 1-minute buckets: 3 candles.
        self.assertEqual(data["count"], 3)
        self.assertEqual(data["interval"], 60)
        self.assertIn("Candlestick chart", data["candles_svg"])
        # Candles only: no line view in the response any more.
        self.assertNotIn("line_svg", data)
        # The refreshed SVG carries the axes (right price labels).
        self.assertIn('text-anchor="end"', data["candles_svg"])
        self.assertIn("updated", data)

    def test_candles_endpoint_mint_uses_feed_history(self):
        self._ingest_ticks()
        # The 1w range uses 15-minute buckets: all 30 ticks fall
        # in one bucket — one candle, which draws nothing.
        resp = self.client.get(f"/api/coins/{MINT}/candles?range=1w")
        self.assertEqual(resp.status_code, 200)
        data = json.loads(resp.get_data(as_text=True))
        self.assertTrue(data["ok"])
        self.assertEqual(data["count"], 1)
        self.assertEqual(data["interval"], 900)
        self.assertEqual(data["candles_svg"], "")
        self.assertNotIn("line_svg", data)

    def test_candles_endpoint_needs_login(self):
        self.client.get("/logout")
        resp = self.client.get(f"/api/coins/{MINT}/candles")
        self.assertEqual(resp.status_code, 302)
        self.assertIn("/login", resp.headers["Location"])

    def test_candles_endpoint_unknown_coin_404(self):
        resp = self.client.get("/api/coins/NOPE/candles")
        self.assertEqual(resp.status_code, 404)

    def test_detail_symbol_is_not_a_coin(self):
        # Symbols have no detail page any more: SOL is the unit of
        # account, never a listed coin.
        self.assertEqual(
            self.client.get("/coins/SOL/detail").status_code, 404)

    def test_tick_js_still_polls_but_chart_refresh_is_throttled(self):
        resp = self.client.get("/static/coin_tick.js")
        self.assertEqual(resp.status_code, 200)
        js = resp.get_data(as_text=True)
        self.assertIn("setInterval(tick, 1000)", js)
        self.assertIn("visibilitychange", js)
        # No more every-second polyline redraw.
        self.assertNotIn("live-chart-line", js)
        self.assertNotIn("MAX_POINTS", js)
        self.assertIn("maybeRefreshChart", js)
        self.assertIn("chartInterval", js)

    def test_chart_js_is_served_and_toggles(self):
        resp = self.client.get("/static/chart.js")
        self.assertEqual(resp.status_code, 200)
        js = resp.get_data(as_text=True)
        self.assertIn("solentry-chart-view", js)
        self.assertIn("data-chart-toggle", js)
        self.assertIn("sessionStorage", js)


class TestHomeChart(CandleBase):
    def _seed_snapshots(self, start, count, step_seconds, base_value=100.0):
        for i in range(count):
            at = (start + timedelta(seconds=i * step_seconds)
                  ).strftime("%Y-%m-%dT%H:%M:%SZ")
            record_snapshot(self.db, self.user_id, base_value,
                            i * 0.5, None, now=at)

    def test_home_chart_has_durations_and_toggle(self):
        self._choose_mode("paper")
        now = datetime.now(timezone.utc)
        # Two days of snapshots, 2 hours apart: the 1d range gets
        # 12 hourly candles.
        self._seed_snapshots(now - timedelta(days=2), 25, 2 * 3600)
        html = self._html("/wallet?range=1d")
        self.assertIn('id="home-chart"', html)
        for label in ("1h", "1d", "1w", "1m", "1y", "All"):
            self.assertIn(f">{label}<", html)
        self.assertIn('class="home-range-btn active"', html)
        self.assertIn('aria-label="Candlestick chart"', html)
        self.assertIn('aria-label="Price chart"', html)
        self.assertIn('data-chart-toggle', html)
        # The home chart and the holdings list stay. The old "Full
        # chart ›" link to the deleted P&L page is gone, never a
        # dead link.
        self.assertNotIn("Full chart ›", html)
        self.assertNotIn('href="/pnl"', html)
        self.assertIn("holdings-panel", html)

    def test_home_chart_duration_selects_the_range(self):
        self._choose_mode("paper")
        now = datetime.now(timezone.utc)
        self._seed_snapshots(now - timedelta(hours=1), 13, 300)
        html = self._html("/wallet?range=1h")
        self.assertIn('href="/wallet?range=1h"', html)
        self.assertIn('aria-label="Candlestick chart"', html)

    def test_home_chart_one_bucket_is_not_enough_history(self):
        self._choose_mode("paper")
        now = datetime.now(timezone.utc)
        # Three snapshots inside one hour bucket (aligned to the
        # previous hour, so the bucket cannot straddle): the 1-day
        # range has hourly candles, so this is one candle — not a
        # chart — and the page says so instead of drawing it.
        base = (now.replace(minute=0, second=0, microsecond=0)
                - timedelta(hours=1))
        for i, minutes in enumerate((5, 10, 15)):
            at = (base + timedelta(minutes=minutes)
                  ).strftime("%Y-%m-%dT%H:%M:%SZ")
            record_snapshot(self.db, self.user_id, 100.0, i * 0.5,
                            None, now=at)
        html = self._html("/wallet?range=1d")
        self.assertIn("Not enough history yet", html)
        self.assertNotIn('aria-label="Candlestick chart"', html)

    def test_home_chart_thin_history_says_so_plainly(self):
        self._choose_mode("paper")
        now = datetime.now(timezone.utc)
        self._seed_snapshots(now - timedelta(minutes=5), 1, 60)
        html = self._html("/wallet?range=1h")
        self.assertIn("Not enough history yet for candles", html)
        self.assertNotIn('aria-label="Candlestick chart"', html)
        self.assertNotIn('data-chart-toggle', html)


class TestCoinsListNameTicker(CandleBase):
    def test_known_coin_row_shows_name_and_ticker_separately(self):
        self._choose_mode("paper")
        self._hold_mint()
        html = self._html("/dashboard")
        # The ticker is its own span, a flex sibling of the name —
        # a long name truncates, the ticker never can.
        self.assertIn(
            '<span class="coin-name"><strong>Test Coin</strong></span>'
            '<span class="coin-ticker muted small">TEST</span>', html)

    def test_held_mint_shows_real_name_and_symbol_from_feed(self):
        self._choose_mode("paper")
        self._hold_mint()
        with mock.patch.object(
                routes, "fetch_mint_identities",
                return_value={MINT: {"name": "Test Coin",
                                     "symbol": "TEST"}}):
            html = self._html("/dashboard")
        self.assertIn("Test Coin", html)
        self.assertIn(
            '<span class="coin-ticker muted small">TEST</span>', html)
        self.assertNotIn("Pump.fun token 1111", html)

    def test_held_mint_without_feed_identity_is_unknown_coin(self):
        self._choose_mode("paper")
        self._hold_mint()
        with mock.patch.object(
                routes, "fetch_mint_identities", return_value={}):
            html = self._html("/dashboard")
        # Nothing names it: the honest label is "Unknown coin" with
        # an empty ticker — the old "Pump.fun token …" label is
        # gone, and the mint address is never shown as a name.
        self.assertIn("Unknown coin", html)
        self.assertNotIn("Pump.fun token 1111", html)
        self.assertIn(
            '<span class="coin-name"><strong>Unknown coin</strong></span>',
            html)
        self.assertIn(
            '<span class="coin-ticker muted small"></span>', html)

    def test_home_holdings_row_keeps_ticker_visible(self):
        self._choose_mode("paper")
        self._hold_mint()
        html = self._html("/wallet")
        self.assertIn("Test Coin", html)
        self.assertIn(
            '<span class="coin-ticker muted">(TEST)</span>', html)


if __name__ == "__main__":
    unittest.main()
