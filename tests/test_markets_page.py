"""Markets page + 5-button bottom nav (James, 2026-12-10).

James's concept photo ("SOLENTRY ADVANCED") becomes a live page:
a 5th bottom-nav button, Markets, between Bots and Wallet, opening
/top movers, top losers, top trades, new coins and new graduated
coins, with the portfolio balance in USD and SOL at the top where
the concept's tab buttons were. Everything is live at the current
refresh rate; the photo's coins, prices, caps, volumes, holders
and percentages are made-up examples and must never appear as
literals (guard test). Holders are not shown anywhere — no live
source reports holder counts. Top Trades is fail-closed: the app
has no live source for individual pump.fun trades.

What this file pins:
- the nav is exactly Home, Bots, Markets, Wallet, Settings, in
  that order, on every page that has the nav;
- /markets renders the five sections + the live portfolio header;
- movers/losers rank on the 1h % from the single source (same
  points as the sparkline); new coins and graduated coins rank
  newest first; graduated means the bonding curve is complete
  (ground truth), including a graduated coin whose pump.fun pair
  went quiet;
- Top Trades is empty with its reason, never invented trades;
- /api/markets returns the same sections for the 5s poll.
"""

import pathlib
import re
import tempfile
import time
import unittest
from unittest import mock

import tradingbot.routes as routes
from helpers import make_client, signup
from tradingbot.solana import generate_keypair

ROOT = pathlib.Path(__file__).resolve().parent.parent

# Coin names and figures from James's 2026-12-10 concept photo —
# EXAMPLES ONLY. None of them may appear as a literal in the build
# (routes, trenches, templates, live.js, style.css).
PICTURE_COINS = ["GigaStrike", "PepeMax", "NeonApe", "SolRift",
                 "BonkForge", "RugPup", "DeadFox", "FadedCat",
                 "DumpDog", "ExitApe", "HyperPump", "MoonZilla",
                 "VoltInu", "StarSnipe", "BlazeToken", "WifNova"]
PICTURE_NUMBERS = ["0.03872", "0.00042", "312.9", "68.4"]

MINT_A = generate_keypair()[1]
MINT_B = generate_keypair()[1]
MINT_C = generate_keypair()[1]
MINT_D = generate_keypair()[1]
MINT_E = generate_keypair()[1]
MINT_F = generate_keypair()[1]

def _entry(mint, symbol, name, price_usd, created_min_ago):
    # Fresh clock at fixture-build time, not a module-level
    # constant: a frozen NOW_MS ages past the minute boundary
    # when other test files run first.
    now_ms = int(time.time() * 1000)
    return {
        "mint": mint, "symbol": symbol, "name": name,
        "image_url": None, "price_usd": price_usd,
        "change_1h_pct": None, "change_5m_pct": None,
        "market_cap_usd": 1000000.0, "liquidity_usd": 100000.0,
        "volume_m5_usd": 5000.0, "volume_h1_usd": 50000.0,
        "pair_created_at": now_ms - created_min_ago * 60000,
        "dex_id": "pumpfun", "pair_address": "pair" + mint[:8],
    }


def _scan(candidates):
    return {"candidates": candidates, "prices": {},
            "source": "dexscreener", "as_of": "test", "error": None}


class MarketsBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app, self.client = make_client(self.tmp.name)
        self.feed = self.app.config["LIVE_FEED"]
        self.feed.ingest("SOL", 100.0, "jupiter")
        self.sol_patch = mock.patch.object(
            routes, "_feed_sol_price_usd", return_value=100.0)
        self.sol_patch.start()
        # Six live coins: A +30%, B +12%, C -8%, D -25%, E +5%
        # (graduated), F +2% (graduated, no candidate row).
        self.entries = {
            MINT_A: _entry(MINT_A, "ALPHA", "Alpha", 0.0100, 10),
            MINT_B: _entry(MINT_B, "BETA", "Beta", 0.0200, 30),
            MINT_C: _entry(MINT_C, "GAMMA", "Gamma", 0.0300, 5),
            MINT_D: _entry(MINT_D, "DELTA", "Delta", 0.0400, 60),
            MINT_E: _entry(MINT_E, "EPSI", "Epsilon", 0.0500, 120),
            MINT_F: _entry(MINT_F, "ZETA", "Zeta", 0.0600, 180),
        }
        self.spark_points = {
            MINT_A: [100.0, 130.0],
            MINT_B: [100.0, 112.0],
            MINT_C: [100.0, 92.0],
            MINT_D: [100.0, 75.0],
            MINT_E: [100.0, 105.0],
            MINT_F: [100.0, 102.0],
        }
        for mint, entry in self.entries.items():
            self.feed.ingest(mint, entry["price_usd"], "test")
        self.scan_patch = mock.patch.object(
            routes, "fetch_trenches_scan",
            return_value=_scan([self.entries[m] for m in
                                (MINT_A, MINT_B, MINT_C, MINT_D,
                                 MINT_E)]))
        self.scan_patch.start()
        self.fresh_patch = mock.patch.object(
            routes, "fetch_fresh_profile_mints",
            return_value=[MINT_A, MINT_B, MINT_C, MINT_D, MINT_E,
                          MINT_F])
        self.fresh_patch.start()
        self.graduated_patch = mock.patch.object(
            routes, "_graduated_mints", return_value={MINT_E, MINT_F})
        self.graduated_patch.start()
        self.pairs_patch = mock.patch.object(
            routes, "fetch_pair_entries",
            return_value={MINT_F: self.entries[MINT_F]})
        self.pairs_patch.start()
        self.chain_patch = mock.patch.object(
            routes, "_chain_prices_for_mints", return_value={})
        self.chain_patch.start()
        self.spark_patch = mock.patch.object(
            routes, "sparkline_points_1h",
            side_effect=lambda coin_id, is_mint=False, feed=None,
            http_get=None: list(self.spark_points.get(coin_id, [])))
        self.spark_patch.start()
        self.meta_patch = mock.patch.object(
            routes, "ensure_coin_meta", return_value=None)
        self.meta_patch.start()
        routes._MARKETS_CACHE.update(
            {"at": 0.0, "scan": None, "graduated": None, "error": None})
        routes._TRENCHES_CACHE.update(
            {"at": 0.0, "rows": None, "error": None})
        signup(self.client, "alice")

    def tearDown(self):
        self.meta_patch.stop()
        self.spark_patch.stop()
        self.chain_patch.stop()
        self.pairs_patch.stop()
        self.graduated_patch.stop()
        self.fresh_patch.stop()
        self.scan_patch.stop()
        self.sol_patch.stop()
        routes._MARKETS_CACHE.update(
            {"at": 0.0, "scan": None, "graduated": None, "error": None})
        routes._TRENCHES_CACHE.update(
            {"at": 0.0, "rows": None, "error": None})
        self.tmp.cleanup()

    def _html(self, path):
        resp = self.client.get(path)
        self.assertEqual(resp.status_code, 200, path)
        return resp.get_data(as_text=True)

    def _nav_block(self, html):
        m = re.search(r'<nav class="hud".*?</nav>', html, re.S)
        self.assertIsNotNone(m, "bottom nav missing")
        return m.group(0)

    def _section(self, html, key):
        m = re.search(
            r'data-markets-section="%s">(.*?)</div>\s*<p class="muted small" data-markets-empty-for' % key,
            html, re.S)
        self.assertIsNotNone(m, "section %s missing" % key)
        return m.group(1)


class TestNav(MarketsBase):
    def test_five_buttons_in_james_order(self):
        nav = self._nav_block(self._html("/wallet"))
        labels = re.findall(
            r'<a class="hud-item[^>]*>.*?<span>([^<]+)</span></a>',
            nav, re.S)
        self.assertEqual(labels, ["Home", "Bots", "Markets",
                                  "Wallet", "Settings"])

    def test_nav_hrefs(self):
        nav = self._nav_block(self._html("/wallet"))
        hrefs = re.findall(r'<a class="hud-item[^>]*href="([^"]+)"',
                           nav)
        self.assertEqual(hrefs, ["/wallet", "/bots", "/markets",
                                 "/wallet/details", "/settings"])

    def test_no_coins_button_in_nav(self):
        nav = self._nav_block(self._html("/wallet"))
        self.assertNotIn(">Coins<", nav)

    def test_markets_button_active_on_markets_page(self):
        nav = self._nav_block(self._html("/markets"))
        m = re.search(
            r'<a class="hud-item active"[^>]*href="/markets"[^>]*>'
            r'.*?<span>Markets</span></a>', nav, re.S)
        self.assertIsNotNone(m, "Markets nav item is not active")


class TestMarketsPage(MarketsBase):
    def test_requires_login(self):
        with tempfile.TemporaryDirectory() as other:
            _app, anon = make_client(other)
            resp = anon.get("/markets")
            self.assertEqual(resp.status_code, 302)
            self.assertIn("/login", resp.headers["Location"])

    def test_renders_header_and_portfolio(self):
        html = self._html("/markets")
        self.assertIn("SOLENTRY ADVANCED", html)
        self.assertIn("fox-gold-480.jpg", html)
        self.assertIn("PORTFOLIO", html)
        # Paper mode: $100 cash, no holdings — USD total $100.00,
        # SOL figure is the same total at the live SOL price.
        self.assertIn("$100.00", html)
        self.assertIn("1.0000 SOL", html)
        self.assertIn("SECURE • PRIVATE • TRUSTED", html)

    def test_movers_rank_highest_1h_first(self):
        html = self._html("/markets")
        movers = self._section(html, "movers")
        self.assertLess(movers.index("Alpha"), movers.index("Beta"))
        self.assertLess(movers.index("Beta"), movers.index("Epsilon"))
        self.assertIn("+30.0% 1h", movers)
        self.assertIn("+12.0% 1h", movers)

    def test_losers_rank_lowest_1h_first(self):
        html = self._html("/markets")
        losers = self._section(html, "losers")
        self.assertLess(losers.index("Delta"), losers.index("Gamma"))
        self.assertIn("-25.0% 1h", losers)
        self.assertIn("-8.0% 1h", losers)

    def test_new_coins_rank_newest_first(self):
        html = self._html("/markets")
        new = self._section(html, "new_coins")
        self.assertLess(new.index("Gamma"), new.index("Alpha"))
        self.assertLess(new.index("Alpha"), new.index("Beta"))
        self.assertLess(new.index("Beta"), new.index("Delta"))
        # Ages render in minutes form. The exact minute is
        # time-dependent (the fixture's NOW_MS is frozen at import
        # and the page renders later), so pin the shape, not "5m".
        self.assertRegex(new, r">\d+m<")
        self.assertIn("MC $1.0M", new)

    def test_graduated_only_curve_complete_coins(self):
        html = self._html("/markets")
        grad = self._section(html, "graduated")
        self.assertIn("Epsilon", grad)
        self.assertIn("Zeta", grad)
        self.assertNotIn("Delta", grad)
        self.assertNotIn("Gamma", grad)
        self.assertEqual(grad.count("GRADUATED"), 2)

    def test_graduated_quiet_pair_coin_still_listed(self):
        # Zeta has no candidate row (its pump.fun pair went quiet)
        # but its curve is complete: it still appears, via the
        # pair-entries fallback.
        html = self._html("/markets")
        grad = self._section(html, "graduated")
        self.assertIn("Zeta", grad)
        self.assertIn("/coins/%s/detail" % MINT_F, grad)

    def test_rows_link_to_coin_detail(self):
        html = self._html("/markets")
        for mint in (MINT_A, MINT_B, MINT_C, MINT_D, MINT_E):
            self.assertIn("/coins/%s/detail" % mint, html)

    def test_top_trades_fail_closed(self):
        html = self._html("/markets")
        self.assertIn("Live trade feed not connected yet", html)
        trades = re.search(
            r'aria-label="Top trades">(.*?)</section>', html, re.S)
        self.assertIsNotNone(trades)
        self.assertNotIn("data-markets-mint", trades.group(1))

    def test_feed_failure_shows_unavailable_not_fake_rows(self):
        self.scan_patch.stop()
        self.scan_patch = mock.patch.object(
            routes, "fetch_trenches_scan",
            return_value={"candidates": [], "prices": {},
                          "source": "dexscreener", "as_of": "test",
                          "error": "boom"})
        self.scan_patch.start()
        routes._MARKETS_CACHE.update(
            {"at": 0.0, "scan": None, "graduated": None, "error": None})
        html = self._html("/markets")
        self.assertIn("Markets unavailable right now", html)
        self.assertNotIn("Alpha", html)
        # The portfolio header does not depend on the scan.
        self.assertIn("$100.00", html)

    def test_portfolio_sol_no_data_without_sol_price(self):
        self.sol_patch.stop()
        self.sol_patch = mock.patch.object(
            routes, "_feed_sol_price_usd", return_value=None)
        self.sol_patch.start()
        html = self._html("/markets")
        self.assertIn("$100.00", html)
        self.assertIn("no data", html)


class TestMarketsApi(MarketsBase):
    def test_api_returns_sections_and_portfolio(self):
        resp = self.client.get("/api/markets")
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["portfolio"]["usd"], 100.0)
        self.assertAlmostEqual(data["portfolio"]["sol"], 1.0)
        self.assertEqual(data["portfolio"]["usd_display"], "$100.00")
        self.assertEqual(data["portfolio"]["sol_display"], "1.0000 SOL")
        self.assertIn("Alpha", data["sections"]["movers"])
        self.assertIn("Delta", data["sections"]["losers"])
        self.assertIn("Gamma", data["sections"]["new_coins"])
        self.assertIn("Epsilon", data["sections"]["graduated"])
        self.assertEqual(data["trades"]["rows"], [])
        self.assertIn("not connected", data["trades"]["error"])
        self.assertIsNone(data["error"])


class TestFmtAge(unittest.TestCase):
    def test_minutes_hours_days(self):
        now = time.time()
        # Interior values, not exact boundaries (float round-trip
        # through milliseconds can land a hair under a boundary).
        self.assertEqual(routes._fmt_age_ms((now - 750) * 1000, now),
                         "12m")
        self.assertEqual(routes._fmt_age_ms((now - 3 * 3600 - 600)
                                            * 1000, now), "3h")
        self.assertEqual(routes._fmt_age_ms((now - 2 * 86400 - 600)
                                            * 1000, now), "2d")

    def test_unusable_age_is_dash(self):
        self.assertEqual(routes._fmt_age_ms(None), "—")
        self.assertEqual(routes._fmt_age_ms("nonsense"), "—")
        self.assertEqual(routes._fmt_age_ms(
            (time.time() + 3600) * 1000), "—")


class TestPictureGuard(unittest.TestCase):
    def test_concept_photo_values_never_in_build(self):
        # The photo's coins and figures are examples only: they
        # must not appear as literals in any file this build
        # touches. (The mockup image is a picture, not code, and
        # is out of scope for this guard.)
        checked = [
            ROOT / "tradingbot" / "routes.py",
            ROOT / "tradingbot" / "trenches.py",
            ROOT / "tradingbot" / "templates" / "markets.html",
            ROOT / "tradingbot" / "templates" / "_markets_row.html",
            ROOT / "tradingbot" / "templates"
            / "_markets_new_row.html",
            ROOT / "tradingbot" / "templates"
            / "_markets_graduated_card.html",
            ROOT / "tradingbot" / "templates" / "base.html",
            ROOT / "tradingbot" / "static" / "live.js",
            ROOT / "tradingbot" / "static" / "style.css",
        ]
        for path in checked:
            text = path.read_text()
            for value in PICTURE_COINS + PICTURE_NUMBERS:
                self.assertNotIn(
                    value, text,
                    "%s appears in %s — it is a photo example, "
                    "never a real value" % (value, path.name))


if __name__ == "__main__":
    unittest.main()
