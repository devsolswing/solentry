"""Homepage Solana card + new Solana page (James, 2026-12-05).

Narrowed scope — NOT a homepage rebuild: the HOME page (/wallet,
the fox layout James photographed) swaps its demo-trading mode
pill + trades-left count for a Solana holdings card (tap it for
the Solana page); everything else on the home page stays exactly
as-is. The Solana page shows live SOL price, 24h stats and a huge
market chart, reusing the coin-detail live tick and candle
machinery. The coins page (/dashboard) is NOT the homepage and is
untouched. Picture numbers from James's screenshot are examples
only and must never appear as literals (guard test).
"""

import json
import os
import tempfile
import time
import unittest
from unittest import mock

import tradingbot.charts as charts_mod
import tradingbot.routes as routes
from helpers import grant_fuel, make_client, signup

# Picture numbers from James's 2026-12-05 homepage screenshot —
# EXAMPLES ONLY. None of them may appear as a literal in the build
# or in a rendered page.
PICTURE_NUMBERS = ["0.98631", "142.50", "95.13", "20.51", "161.90",
                   "124.45", "50.44", "24.55"]

WSOL_MINT = "So11111111111111111111111111111111111111112"
BOND_MINT = "Bond1111111111111111111111111111111111111111"


def _wsol_pairs(**overrides):
    """One canned DexScreener WSOL token response: a SOL/USDC
    Raydium pair with real-looking stats."""
    pair = {
        "chainId": "solana",
        "dexId": "raydium",
        "baseToken": {"address": WSOL_MINT, "name": "Wrapped SOL",
                      "symbol": "SOL"},
        "quoteToken": {"address": "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",
                       "name": "USD Coin", "symbol": "USDC"},
        "priceUsd": "100.00",
        "liquidity": {"usd": 500000000.0},
        "volume": {"h24": 123456789.0},
        "marketCap": 98765432123.0,
        "txns": {"h24": {"buys": 1000, "sells": 800}},
    }
    pair.update(overrides)
    return {"pairs": [pair]}


class HomepageSolanaBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app, self.client = make_client(self.tmp.name)
        self.feed = self.app.config["LIVE_FEED"]
        # The one SOL price: the feed's Jupiter-fed SOL tick.
        self.feed.ingest("SOL", 100.0, "jupiter")
        self.trenches_patch = mock.patch.object(
            routes, "fetch_trenches_scan",
            return_value={"candidates": [], "prices": {},
                          "source": "dexscreener", "as_of": "test",
                          "error": None})
        self.trenches_patch.start()
        self.meta_patch = mock.patch.object(
            routes, "ensure_coin_meta", return_value=None)
        self.meta_patch.start()
        routes._TRENCHES_CACHE.update(
            {"at": 0.0, "rows": None, "error": None})
        # DexScreener for the Solana page's market stats: no live
        # network in tests — the page renders "no data" unless a
        # test patches this with canned pairs.
        self.stats_patch = mock.patch.object(
            routes, "fetch_sol_market_stats",
            return_value={"flow": None, "volume_24h": None,
                          "market_cap": None, "pair_label": None})
        self.stats_patch.start()
        signup(self.client, "alice")
        self.db = self.app.config["DB"]
        self.user_id = self.db.execute(
            "SELECT id FROM users WHERE username = ?",
            ("alice",)).fetchone()["id"]

    def tearDown(self):
        self.stats_patch.stop()
        self.meta_patch.stop()
        self.trenches_patch.stop()
        self.tmp.cleanup()

    def _html(self, path):
        resp = self.client.get(path)
        self.assertEqual(resp.status_code, 200, path)
        return resp.get_data(as_text=True)

    def _seed_sol_history(self):
        """Three SOL ticks an hour apart: $90 -> $95 -> $100, so
        the 24h chart has three candles and a real 24h change.
        The setUp tick is cleared first: the feed rejects an
        older-stamped tick after a fresher one, so seeding
        backwards in time needs a clean slate."""
        self.feed._ticks.pop("SOL", None)
        self.feed._history.pop("SOL", None)
        now = time.time()
        self.feed.ingest("SOL", 90.0, "jupiter", now=now - 3600)
        self.feed.ingest("SOL", 95.0, "jupiter", now=now - 1800)
        self.feed.ingest("SOL", 100.0, "jupiter", now=now)


class TestWalletSolCard(HomepageSolanaBase):
    """The home page (/wallet) carries the Solana holdings card
    where the mode pill + trades-left count used to be."""

    def test_sol_card_present_with_zero_paper_sol(self):
        # Paper mode, no SOL held: the card still renders — 0 SOL
        # is a fact, not a missing number — and links to /solana.
        html = self._html("/wallet")
        self.assertIn('class="sol-card"', html)
        self.assertIn('href="/solana"', html)
        self.assertIn("Solana", html)
        self.assertIn("(SOL)", html)
        self.assertIn("0.00000 SOL", html)
        # The mode is still visible, as a small line under the card.
        self.assertIn("Demo trading (paper)", html)
        # The old gate-top-row contents are gone: no mode pill, no
        # trades-left count, no "free ~ ∞" anywhere on the page.
        self.assertNotIn("home-mode-pill", html)
        self.assertNotIn("gate-top-count", html)
        self.assertNotIn("free ~ ∞", html)
        # The Buy $GATE button stays so fuel can be topped up here.
        self.assertIn("gate-fuel-btn", html)

    def test_sol_card_shows_paper_sol_holding(self):
        self.db.execute(
            "INSERT INTO paper_holdings (user_id, coin_id, amount, "
            "avg_price) VALUES (?, 'SOL', 2.5, 80.0)",
            (self.user_id,))
        self.db.commit()
        html = self._html("/wallet")
        self.assertIn("2.50000 SOL", html)
        self.assertIn("≈ $250.00", html)

    def test_sol_card_no_price_says_no_data(self):
        # No live SOL tick at all: the card says so instead of
        # converting at a stale price.
        self.feed._ticks.pop("SOL", None)
        self.feed._history.pop("SOL", None)
        html = self._html("/wallet")
        self.assertIn("no data", html)

    def test_sol_card_real_mode_wallet_balance(self):
        grant_fuel(self.db, self.user_id, 100)
        self.db.execute(
            "UPDATE users SET active_mode = 'devnet' WHERE id = ?",
            (self.user_id,))
        self.db.commit()
        with mock.patch.object(routes, "_real_balance",
                               return_value=1.5), \
                mock.patch.object(
                    routes, "_reconciled_real_holdings",
                    return_value=([], True, True)):
            html = self._html("/wallet")
            self.assertIn("1.50000 SOL", html)
            self.assertIn("Real trading", html)
            self.assertNotIn("gate-top-count", html)
            self.assertIn("gate-fuel-btn", html)

    def test_holdings_sol_row_links_to_solana_page(self):
        # A SOL holding row on the home page opens /solana — the
        # coin detail page 404s a non-mint, so the row must not
        # point there any more.
        self.db.execute(
            "INSERT INTO paper_holdings (user_id, coin_id, amount, "
            "avg_price) VALUES (?, 'SOL', 2.5, 80.0)",
            (self.user_id,))
        self.db.commit()
        html = self._html("/wallet")
        self.assertIn(
            '<a class="coin-row holdings-row" href="/solana" '
            'data-coin-id="SOL">', html)

    def test_holdings_other_row_still_links_to_detail(self):
        self.feed.ingest(BOND_MINT, 0.001, "helius-stream")
        self.db.execute(
            "INSERT INTO paper_holdings (user_id, coin_id, amount, "
            "avg_price) VALUES (?, ?, 10.0, 0.001)",
            (self.user_id, BOND_MINT))
        self.db.commit()
        with mock.patch.object(
                routes, "fetch_mint_identities",
                return_value={BOND_MINT: {"name": "BondCoin",
                                          "symbol": "BOND"}}):
            html = self._html("/wallet")
        self.assertIn(
            f'<a class="coin-row holdings-row" '
            f'href="/coins/{BOND_MINT}/detail" '
            f'data-coin-id="{BOND_MINT}">', html)

    def test_everything_else_on_homepage_untouched(self):
        html = self._html("/wallet")
        # Hero, motto, buttons, BALANCE card, HOLDINGS, Trenches.
        self.assertIn("HOME of the $GATE", html)
        self.assertIn("BUY", html)
        self.assertIn("SELL", html)
        self.assertIn("TOTAL PORTFOLIO VALUE", html)
        self.assertIn("HOLDINGS", html)
        self.assertIn("Trenches", html)


class TestDashboardUntouched(HomepageSolanaBase):
    """The coins page (/dashboard) is NOT the homepage: nothing
    about it changes in this build."""

    def test_dashboard_has_no_sol_card_and_keeps_mode_and_chip(self):
        html = self._html("/dashboard")
        self.assertNotIn('class="sol-card"', html)
        self.assertIn('class="portfolio-mode"', html)
        self.assertIn("Demo trading (paper)", html)
        # The topbar fuel chip stays on the coins page.
        self.assertIn("free ~ ∞", html)
        # The rest of the page is as it was.
        self.assertIn("Buy or Sell Coin", html)
        self.assertIn("Trenches", html)
        self.assertIn("Assistant", html)
        self.assertIn("Recent activity", html)

    def test_dashboard_real_mode_keeps_trades_left_chip(self):
        grant_fuel(self.db, self.user_id, 100)
        self.db.execute(
            "UPDATE users SET active_mode = 'devnet' WHERE id = ?",
            (self.user_id,))
        self.db.commit()
        with mock.patch.object(routes, "_real_balance",
                               return_value=1.5), \
                mock.patch.object(
                    routes, "_reconciled_real_holdings",
                    return_value=([], True, True)):
            html = self._html("/dashboard")
            self.assertIn("Trades Left:", html)
            self.assertIn("Real trading", html)


class TestSolanaPage(HomepageSolanaBase):
    def test_solana_page_loads_with_live_price_and_stats(self):
        html = self._html("/solana")
        self.assertIn("Solana", html)
        self.assertIn("(SOL)", html)
        self.assertIn('id="live-price"', html)
        self.assertIn('data-live-price="SOL"', html)
        self.assertIn("$100.0000", html)
        self.assertIn('data-tick-url="/api/coins/SOL/tick"', html)
        self.assertIn("Demo trading (paper)", html)
        self.assertIn("24h high:", html)
        self.assertIn("24h low:", html)
        self.assertIn("24h volume:", html)
        self.assertIn("Market cap:", html)
        self.assertIn("Buyers / sellers (24h):", html)
        self.assertIn("You hold no Solana in Demo trading (paper).",
                      html)

    def test_solana_page_no_stats_says_no_data(self):
        # No SOL history and no DexScreener stats: every stat says
        # "no data" and the chart says it is still building.
        html = self._html("/solana")
        self.assertIn("no data", html)
        self.assertIn("Candles are still building", html)

    def test_solana_page_huge_chart_and_24h_stats(self):
        self._seed_sol_history()
        html = self._html("/solana")
        # The huge chart: 360 tall server-side (the coin detail
        # chart is 200).
        self.assertIn('viewBox="0 0 640 360"', html)
        self.assertIn("Candlesticks", html)
        self.assertIn("$100.0000", html)  # 24h high
        self.assertIn("$90.0000", html)   # 24h low
        self.assertIn("+11.1%", html)     # 24h change, 90 -> 100
        # Range pills from the shared ranges.
        self.assertIn('href="/solana?range=1w"', html)
        self.assertIn('href="/solana?range=all"', html)
        self.assertIn('data-candles-url="/api/solana/candles?range=24h"',
                      html)

    def test_solana_page_shows_canned_market_stats(self):
        with mock.patch.object(
                routes, "fetch_sol_market_stats",
                return_value={
                    "flow": {"buys": 1000, "sells": 800,
                             "buys_pct": 55.555, "sells_pct": 44.444},
                    "volume_24h": 123456789.0,
                    "market_cap": 98765432123.0,
                    "pair_label": "SOL/USDC · raydium"}):
            html = self._html("/solana")
        self.assertIn("Buyers 56% / Sellers 44%", html)
        self.assertIn("$123456789", html)
        self.assertIn("$98765432123", html)
        self.assertIn("SOL/USDC · raydium", html)

    def test_solana_page_paper_holding(self):
        self.db.execute(
            "INSERT INTO paper_holdings (user_id, coin_id, amount, "
            "avg_price) VALUES (?, 'SOL', 2.5, 80.0)",
            (self.user_id,))
        self.db.commit()
        html = self._html("/solana")
        self.assertIn("You hold <strong>2.5000 SOL</strong>", html)
        self.assertIn("(≈ $250.00)", html)
        self.assertIn("P&amp;L <strong>+$50.00</strong>", html)

    def test_solana_page_real_mode_holding_no_pnl(self):
        self.db.execute(
            "UPDATE users SET active_mode = 'devnet' WHERE id = ?",
            (self.user_id,))
        self.db.commit()
        with mock.patch.object(routes, "_real_balance",
                               return_value=1.5), \
                mock.patch.object(
                    routes, "fetch_sol_market_stats",
                    return_value={"flow": None, "volume_24h": None,
                                  "market_cap": None,
                                  "pair_label": None}):
            html = self._html("/solana")
        self.assertIn("You hold <strong>1.5000 SOL</strong>", html)
        self.assertIn("(≈ $150.00)", html)
        # Real SOL has no cost basis in the app: no P&L is ever
        # guessed for it.
        self.assertNotIn("P&amp;L", html)

    def test_solana_page_requires_login(self):
        self.client.get("/logout")
        resp = self.client.get("/solana", follow_redirects=False)
        self.assertEqual(resp.status_code, 302)
        self.assertIn("/login", resp.headers["Location"])

    def test_solana_candles_endpoint(self):
        self._seed_sol_history()
        resp = self.client.get("/api/solana/candles?range=24h")
        self.assertEqual(resp.status_code, 200)
        data = json.loads(resp.get_data(as_text=True))
        self.assertTrue(data["ok"])
        self.assertEqual(data["coin_id"], "SOL")
        self.assertEqual(data["count"], 3)
        self.assertIn('viewBox="0 0 640 360"', data["candles_svg"])
        self.assertIn('viewBox="0 0 640 360"', data["line_svg"])

    def test_solana_candles_endpoint_no_history(self):
        # No recorded SOL ticks at all: no candles, no chart —
        # the endpoint says so instead of drawing one.
        self.feed._history.pop("SOL", None)
        resp = self.client.get("/api/solana/candles?range=24h")
        self.assertEqual(resp.status_code, 200)
        data = json.loads(resp.get_data(as_text=True))
        self.assertTrue(data["ok"])
        self.assertEqual(data["count"], 0)
        self.assertEqual(data["candles_svg"], "")


class TestSolMarketHelpers(unittest.TestCase):
    def test_sol_market_points_from_feed_history(self):
        from tradingbot.livefeed import LiveFeed

        feed = LiveFeed()
        now = time.time()
        feed.ingest("SOL", 90.0, "jupiter", now=now - 3600)
        feed.ingest("SOL", 100.0, "jupiter", now=now)
        out = charts_mod.sol_market_points(feed, 1)
        self.assertIsNone(out["error"])
        self.assertEqual([p["price"] for p in out["points"]],
                         [90.0, 100.0])

    def test_sol_market_points_empty_says_building(self):
        from tradingbot.livefeed import LiveFeed

        out = charts_mod.sol_market_points(LiveFeed(), 1)
        self.assertEqual(out["points"], [])
        self.assertIsNotNone(out["error"])

    def test_fetch_sol_market_stats_from_dexscreener(self):
        out = charts_mod.fetch_sol_market_stats(
            http_get=lambda url: _wsol_pairs())
        self.assertEqual(out["flow"]["buys"], 1000)
        self.assertEqual(out["flow"]["sells"], 800)
        self.assertEqual(out["volume_24h"], 123456789.0)
        self.assertEqual(out["market_cap"], 98765432123.0)
        self.assertEqual(out["pair_label"], "SOL/USDC · raydium")

    def test_fetch_sol_market_stats_failure_is_all_none(self):
        def _boom(url):
            raise RuntimeError("dexscreener down")

        out = charts_mod.fetch_sol_market_stats(http_get=_boom)
        self.assertEqual(out, {"flow": None, "volume_24h": None,
                               "market_cap": None, "pair_label": None})

    def test_fetch_sol_market_stats_wrong_base_no_mcap(self):
        # The deepest pair has USDC as its base token: its market
        # cap is USDC's, never SOL's — so market cap reads None
        # while the pair's own flow and volume still stand.
        payload = _wsol_pairs()
        pair = payload["pairs"][0]
        pair["baseToken"] = {"address": "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",
                             "name": "USD Coin", "symbol": "USDC"}
        pair["quoteToken"] = {"address": WSOL_MINT,
                              "name": "Wrapped SOL", "symbol": "SOL"}
        out = charts_mod.fetch_sol_market_stats(
            http_get=lambda url: payload)
        self.assertIsNone(out["market_cap"])
        self.assertEqual(out["volume_24h"], 123456789.0)
        self.assertIsNotNone(out["flow"])


class TestPictureNumbersNeverAppear(unittest.TestCase):
    """The screenshot's numbers are examples only — a literal of
    any of them in the build or on a rendered page fails."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app, self.client = make_client(self.tmp.name)
        self.feed = self.app.config["LIVE_FEED"]
        self.feed.ingest("SOL", 100.0, "jupiter")
        self.trenches_patch = mock.patch.object(
            routes, "fetch_trenches_scan",
            return_value={"candidates": [], "prices": {},
                          "source": "dexscreener", "as_of": "test",
                          "error": None})
        self.trenches_patch.start()
        self.meta_patch = mock.patch.object(
            routes, "ensure_coin_meta", return_value=None)
        self.meta_patch.start()
        routes._TRENCHES_CACHE.update(
            {"at": 0.0, "rows": None, "error": None})
        self.stats_patch = mock.patch.object(
            routes, "fetch_sol_market_stats",
            return_value={"flow": None, "volume_24h": None,
                          "market_cap": None, "pair_label": None})
        self.stats_patch.start()
        signup(self.client, "alice")

    def tearDown(self):
        self.stats_patch.stop()
        self.meta_patch.stop()
        self.trenches_patch.stop()
        self.tmp.cleanup()

    def test_rendered_pages_carry_no_picture_numbers(self):
        for path in ("/wallet", "/dashboard", "/solana"):
            html = self.client.get(path).get_data(as_text=True)
            for number in PICTURE_NUMBERS:
                self.assertNotIn(number, html, f"{number} on {path}")

    def test_changed_sources_carry_no_picture_numbers(self):
        root = os.path.join(os.path.dirname(__file__), "..",
                            "tradingbot")
        changed = ["charts.py", "routes.py",
                   os.path.join("templates", "wallet.html"),
                   os.path.join("templates", "solana.html"),
                   os.path.join("templates", "_home_holdings_row.html"),
                   os.path.join("static", "style.css")]
        for rel in changed:
            with open(os.path.join(root, rel)) as fh:
                text = fh.read()
            for number in PICTURE_NUMBERS:
                self.assertNotIn(number, text, f"{number} in {rel}")


if __name__ == "__main__":
    unittest.main()
