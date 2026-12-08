"""Coin detail remake (James 2026-12-08, approved preview v2):
full-screen coin detail page — glowing gold-ring header, big white
ticker, white price + MC, buyers/sellers one-liner, tall
candles-only chart with its own axes and an in-card range
dropdown, holdings card, four action buttons in BUY / SELL /
Send / Receive order, and a scrollable info section at the bottom.

Rules under test:
- Market cap comes from the same DexScreener pair the flow
  already fetches (no second call); "—" when DexScreener has none.
- The chart is candles only — no line view, no toggle, no
  moving-average line. Its axes are drawn from the same candles.
- Every number on the page is live: no picture number from the
  concept (PEPE, $0.0001234, $1.2B, 0.377733 SOL) is ever
  hardcoded.
- Buy / Sell / Send / Receive overlays, endpoints and bot rules
  are unchanged; Helius stays the single live-price source.
"""

import unittest
from unittest import mock

from tradingbot import candles as candles_mod
from tradingbot.charts import _flow_from_pair, format_market_cap
import tradingbot.charts as charts_mod
import tradingbot.routes as routes
from test_candles import CandleBase, MINT, fake_chart

PICTURE_NUMBERS = ("0.377733", "$0.0001234", "PEPE", "1.2B")


class TestMarketCapFormatting(unittest.TestCase):
    def test_format_market_cap_compact(self):
        self.assertEqual(format_market_cap(2056), "$2,056")
        self.assertEqual(format_market_cap(2500000), "$2.5M")
        self.assertEqual(format_market_cap(1200000000), "$1.2B")
        self.assertEqual(format_market_cap(999), "$999.00")
        self.assertEqual(format_market_cap(45.5), "$45.50")

    def test_format_market_cap_fail_closed(self):
        for bad in (None, 0, -5, "abc", float("nan"), float("inf")):
            self.assertEqual(format_market_cap(bad), "—", bad)


class TestFlowCarriesMarketCap(unittest.TestCase):
    def _pair(self, **over):
        pair = {"chainId": "solana", "dexId": "pumpfun",
                "txns": {"h24": {"buys": 300, "sells": 100}}}
        pair.update(over)
        return pair

    def test_flow_includes_market_cap(self):
        flow = _flow_from_pair(self._pair(marketCap=2056.0))
        self.assertIsNotNone(flow)
        self.assertEqual(flow["market_cap_usd"], 2056.0)
        self.assertAlmostEqual(flow["buys_pct"], 75.0)

    def test_flow_market_cap_missing_is_none(self):
        flow = _flow_from_pair(self._pair())
        self.assertIsNotNone(flow)
        self.assertIsNone(flow["market_cap_usd"])

    def test_flow_market_cap_bad_value_is_none(self):
        for bad in ("bad", -1, 0):
            flow = _flow_from_pair(self._pair(marketCap=bad))
            self.assertIsNotNone(flow)
            self.assertIsNone(flow["market_cap_usd"], bad)

    def test_flow_no_counts_is_still_none(self):
        pair = {"chainId": "solana", "dexId": "pumpfun",
                "txns": {"h24": {}}, "marketCap": 2056.0}
        self.assertIsNone(_flow_from_pair(pair))


class TestDetailChartAxes(unittest.TestCase):
    def _candles(self, prices):
        points = [{"ts": 1790000000000 + i * 3600000, "price": p}
                  for i, p in enumerate(prices)]
        return candles_mod.build_candles(points, 3600)

    def test_axes_draw_price_and_time_labels(self):
        candles = self._candles(
            [0.000002 + (i % 5) * 0.0000001 for i in range(30)])
        svg = candles_mod.candles_svg(candles, height=280, axes=True)
        # Right price axis: 6 significant-figure labels, never $0.00
        # for a tiny price.
        self.assertEqual(svg.count('text-anchor="end"'), 6)
        self.assertIn("$0.00000240", svg)
        self.assertNotIn("$0.00<", svg)
        # 6 gridlines behind the candles.
        self.assertEqual(svg.count('stroke="#262626"'), 6)
        # Bottom time axis: hour labels for a sub-2-day span.
        self.assertIn('text-anchor="middle"', svg)
        self.assertTrue("AM" in svg or "PM" in svg)

    def test_axes_off_keeps_old_corner_labels(self):
        candles = self._candles(
            [80.0, 84.0, 86.0, 90.0, 88.0, 82.0])
        svg = candles_mod.candles_svg(candles)
        self.assertIn("$90.00", svg)
        self.assertIn("$80.00", svg)
        self.assertNotIn('text-anchor="end"', svg)
        self.assertNotIn('text-anchor="middle"', svg)
        self.assertNotIn('stroke="#262626"', svg)

    def test_axes_empty_is_still_empty(self):
        self.assertEqual(candles_mod.candles_svg([], axes=True), "")
        self.assertEqual(candles_mod.candles_svg(
            [{"ts": 1790000000000, "open": 1.0, "high": 1.0,
              "low": 1.0, "close": 1.0}], axes=True), "")

    def test_axes_time_labels_become_dates_on_long_spans(self):
        # 30 daily candles: the span is 29 days, so the time axis
        # reads dates ("Dec 08"), not hours.
        points = [{"ts": 1790000000000 + i * 86400000,
                   "price": 80.0 + (i % 5)}
                  for i in range(30)]
        candles = candles_mod.build_candles(points, 86400)
        svg = candles_mod.candles_svg(candles, height=280, axes=True)
        self.assertIn('text-anchor="middle"', svg)
        # Sep 21 – Oct 20 2026: dates, never hour labels.
        self.assertIn("Sep", svg)
        self.assertNotIn(" AM</text>", svg)
        self.assertNotIn(" PM</text>", svg)


class TestCoinDetailRemake(CandleBase):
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
                          "buys_pct": 60.0, "sells_pct": 40.0,
                          "market_cap_usd": 2056.0})
        self.flow_patch.start()
        self.gt_patch = mock.patch.object(
            charts_mod, "geckoterminal_ohlcv", return_value=[])
        self.gt_patch.start()
        self.addCleanup(self.chart_patch.stop)
        self.addCleanup(self.flow_patch.stop)
        self.addCleanup(self.gt_patch.stop)

    def _detail_html(self):
        self._hold_mint()
        self._ingest_ticks()
        return self._html(f"/coins/{MINT}/detail")

    def test_full_screen_hides_app_chrome_by_css(self):
        html = self._detail_html()
        self.assertIn('class="app-shell coin-detail-page"', html)
        resp = self.client.get("/static/style.css")
        self.assertEqual(resp.status_code, 200)
        css = resp.get_data(as_text=True)
        self.assertIn("body.coin-detail-page .topbar,", css)
        self.assertIn("body.coin-detail-page nav.hud", css)
        self.assertIn("display: none", css)

    def test_back_control_goes_to_coins_list(self):
        html = self._detail_html()
        self.assertIn('aria-label="Back to Coins"', html)
        self.assertIn('href="/dashboard"', html)

    def test_buttons_in_approved_order_with_colours(self):
        html = self._detail_html()
        order = ["coin-action-buy", "coin-action-sell",
                 "coin-action-send", "coin-action-receive"]
        idxs = [html.index(cls) for cls in order]
        self.assertEqual(idxs, sorted(idxs))
        self.assertIn(">BUY<", html)
        self.assertIn(">SELL<", html)
        self.assertIn(">Send<", html)
        self.assertIn(">Receive<", html)
        # The overlay forms are unchanged and still open.
        self.assertIn('data-overlay-open="coin-buy-overlay"', html)
        self.assertIn('data-overlay-open="coin-sell-overlay"', html)
        self.assertIn('data-overlay-open="coin-send-overlay"', html)
        self.assertIn('data-overlay-open="coin-receive-overlay"',
                      html)

    def test_market_cap_shown_next_to_price(self):
        html = self._detail_html()
        self.assertIn("MC <strong>$2,056</strong>", html)

    def test_market_cap_missing_is_dash(self):
        with mock.patch.object(
                routes, "fetch_trade_flow",
                return_value={"buys": 120, "sells": 80,
                              "buys_pct": 60.0, "sells_pct": 40.0}):
            html = self._html(f"/coins/{MINT}/detail")
        self.assertIn("MC <strong>—</strong>", html)

    def test_holdings_card_shows_sol_and_usd_and_pnl(self):
        html = self._detail_html()
        self.assertIn("coin-holdings-card", html)
        # 100 held at $0.50 with SOL at $10: 5 SOL = $50.
        self.assertIn("5.000000 SOL", html)
        self.assertIn("$50.00 USD", html)
        self.assertIn("at avg $0.0100", html)
        self.assertIn("P&amp;L", html)

    def test_no_holdings_says_so_plainly(self):
        self._ingest_ticks()
        html = self._html(f"/coins/{MINT}/detail")
        self.assertNotIn("coin-holdings-card", html)
        self.assertIn("You hold none of this coin", html)

    def test_info_section_at_bottom_holds_the_rest(self):
        html = self._detail_html()
        self.assertIn("coin-detail-info", html)
        # The 24h % line, the candle note and the SOL footer note
        # live below the buttons now, not in the main flow.
        self.assertIn("data-live-change-24h", html)
        self.assertIn("Candlesticks ·", html)
        self.assertIn("1 minute each", html)
        self.assertIn("All amounts are in SOL", html)
        # The old top links moved down here too.
        self.assertIn('href="/wallet"', html)
        self.assertIn("↻ Refresh", html)
        # The page scrolls: the one-screen wrapper is gone.
        self.assertNotIn("one-screen", html)
        # The info section comes after the button row.
        self.assertLess(html.index("coin-actions-row"),
                        html.index("coin-detail-info"))

    def test_header_leads_with_ticker_and_glow_ring(self):
        html = self._detail_html()
        self.assertIn("coin-detail-ticker", html)
        self.assertIn(">TEST<", html)
        # The coin image itself renders only when the row has one
        # (same conditional as before); the glow-ring styling is
        # what this build adds, and it lives in the CSS.
        resp = self.client.get("/static/style.css")
        css = resp.get_data(as_text=True)
        self.assertIn(".coin-detail-img", css)
        self.assertIn("box-shadow: 0 0 22px", css)

    def test_no_picture_numbers_are_hardcoded(self):
        html = self._detail_html()
        for number in PICTURE_NUMBERS:
            self.assertNotIn(number, html, number)

    def test_no_line_view_or_toggle_anywhere(self):
        html = self._detail_html()
        self.assertNotIn('data-chart-view="line"', html)
        self.assertNotIn("chart-view-toggle", html)
        self.assertNotIn("data-chart-toggle", html)

    def test_range_dropdown_has_js_handler(self):
        resp = self.client.get("/static/coin_tick.js")
        self.assertEqual(resp.status_code, 200)
        js = resp.get_data(as_text=True)
        self.assertIn("data-chart-range-select", js)
        # No inline handler: the CSP forbids them.
        html = self._detail_html()
        self.assertNotIn("onchange=", html)


if __name__ == "__main__":
    unittest.main()
