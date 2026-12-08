"""Coin images everywhere (2026-12-05, owner).

Every coin surface shows the coin's real logo when one resolves,
else the ticker-initial icon — never a broken image, never a
hardcoded image URL. The image comes from the sources the app
already has: the stored coin_meta row (on-chain Metaplex metadata
image, else DexScreener's pair imageUrl), and for unheld coins
the DexScreener pair the feed already read. Server-rendered
images are HEAD-verified before they reach the page; the
quick-trade search results are allowlist-checked and the JS drops
a dead img instead of showing a broken image.

Surfaces pinned here:
- Trenches list rows (image from the scan pair, verified at scan
  time) and the Coins page rows (image via the existing enrich_row).
- The coin detail page and the coins-page popup, held and unheld.
- The quick-trade search results (image_url on the payload).
- The bots page signer tasks and the bot detail trades/proposals
  tables (stored logo only — DB, no network on render).
- Guard: no template carries a literal image URL, and no changed
  Python file hardcodes one.
No SOL moves in these tests.
"""

import pathlib
import tempfile
import unittest
from unittest import mock

import tradingbot.charts as charts_mod
import tradingbot.coin_meta as coin_meta_mod
import tradingbot.home_holdings as home_holdings_mod
import tradingbot.routes as routes
import tradingbot.trenches as trenches_mod
from helpers import csrf, make_client, signup
from tradingbot.livefeed import LiveFeed
from tradingbot.solana import generate_keypair

ROOT = pathlib.Path(__file__).resolve().parent.parent

MINT = generate_keypair()[1]
MINT2 = generate_keypair()[1]
DEX_IMG = "https://dd.dexscreener.com/pepe.png"
DEAD_IMG = "https://dd.dexscreener.com/gone.png"
OFF_IMG = "https://evil.example.com/x.png"


def _pair(mint, name="Pepe", symbol="PEPE", image=None,
          dex="pumpfun"):
    pair = {"chainId": "solana", "dexId": dex, "pairAddress": "PAIR",
            "baseToken": {"address": mint, "name": name,
                          "symbol": symbol},
            "priceUsd": "0.001", "priceChange": {},
            "liquidity": {"usd": 50000}}
    if image is not None:
        pair["info"] = {"imageUrl": image}
    return pair


def _priced_feed(mint, price):
    feed = LiveFeed()
    feed.ingest(mint, price, "test")
    return feed


class TestTrenchesEntryImage(unittest.TestCase):
    def test_entry_carries_allowlisted_image(self):
        entry = trenches_mod._entry(MINT, _pair(MINT, image=DEX_IMG))
        self.assertEqual(entry["image_url"], DEX_IMG)

    def test_entry_drops_off_host_image(self):
        entry = trenches_mod._entry(MINT, _pair(MINT, image=OFF_IMG))
        self.assertIsNone(entry["image_url"])

    def test_entry_without_info_has_no_image(self):
        entry = trenches_mod._entry(MINT, _pair(MINT))
        self.assertIsNone(entry["image_url"])

    def test_fetch_mint_identities_carries_image(self):
        out = trenches_mod.fetch_mint_identities(
            [MINT], http_get=lambda url: {"pairs": [_pair(MINT, image=DEX_IMG)]})
        self.assertEqual(out[MINT]["image_url"], DEX_IMG)
        out = trenches_mod.fetch_mint_identities(
            [MINT], http_get=lambda url: {"pairs": [_pair(MINT)]})
        self.assertNotIn("image_url", out[MINT])


class TestTrenchesListImage(unittest.TestCase):
    def setUp(self):
        routes._TRENCHES_CACHE.update(
            {"at": 0.0, "rows": None, "error": None})
        home_holdings_mod.clear_image_cache()

    def tearDown(self):
        routes._TRENCHES_CACHE.update(
            {"at": 0.0, "rows": None, "error": None})
        home_holdings_mod.clear_image_cache()

    def _scan(self, entries):
        return {"candidates": entries, "prices": {},
                "source": "test", "as_of": "test", "error": None}

    def _candidate(self, mint, image=None, m5=10.0):
        row = {"mint": mint, "symbol": "PEPE", "name": "Pepe",
               "price_usd": 0.001, "change_1h_pct": 5.0,
               "change_5m_pct": m5}
        if image is not None:
            row["image_url"] = image
        return row

    def _head(self, url):
        return ((200, "image/png") if url == DEX_IMG
                else (404, "text/html"))

    def test_list_verifies_logos(self):
        scan = self._scan([
            self._candidate(MINT, image=DEX_IMG, m5=10.0),
            self._candidate(MINT2, image=DEAD_IMG, m5=9.0),
            self._candidate(generate_keypair()[1], m5=8.0),
        ])
        with mock.patch.object(routes, "fetch_trenches_scan",
                              return_value=scan), \
                mock.patch.object(home_holdings_mod, "_default_head",
                                  side_effect=self._head):
            rows, _err = routes._trenches_list()
        by_mint = {r["mint"]: r for r in rows}
        self.assertEqual(by_mint[MINT]["image_url"], DEX_IMG)
        self.assertIsNone(by_mint[MINT2]["image_url"])
        self.assertIsNone(by_mint[rows[2]["mint"]]["image_url"])

    def test_verdict_cached_across_refreshes(self):
        scan = self._scan([self._candidate(MINT, image=DEX_IMG)])
        head = mock.Mock(side_effect=self._head)
        with mock.patch.object(routes, "fetch_trenches_scan",
                              return_value=scan), \
                mock.patch.object(home_holdings_mod, "_default_head",
                                  head):
            routes._trenches_list()
            routes._TRENCHES_CACHE.update(
                {"at": 0.0, "rows": None, "error": None})
            routes._trenches_list()
        # One HEAD for the one URL across both refreshes: the
        # verdict is cached an hour, so the second scan does not
        # re-check it.
        self.assertEqual(head.call_count, 1)


class CoinImagesBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app, self.client = make_client(self.tmp.name)
        self.feed = self.app.config["LIVE_FEED"]
        self.feed.ingest("SOL", 10.0, "jupiter")
        self.sol_patch = mock.patch.object(
            routes, "_feed_sol_price_usd", return_value=10.0)
        self.sol_patch.start()
        self.mint_prices = {MINT: 0.001, MINT2: 0.002}
        self.mint_prices_patch = mock.patch.object(
            routes, "_chain_prices_for_mints",
            side_effect=lambda app, mints: {
                m: self.mint_prices[m] for m in mints
                if m in self.mint_prices})
        self.mint_prices_patch.start()
        self.mint_id_patch = mock.patch.object(
            routes, "fetch_mint_identities", return_value={})
        self.mint_id_patch.start()
        self.trenches_patch = mock.patch.object(
            routes, "fetch_trenches_scan",
            return_value={"candidates": [], "prices": {},
                          "source": "test", "as_of": "test",
                          "error": None})
        self.trenches_patch.start()
        self.chart_patch = mock.patch.object(
            routes, "fetch_market_chart",
            return_value={"points": [], "error": "no chart history"})
        self.chart_patch.start()
        self.flow_patch = mock.patch.object(
            routes, "fetch_trade_flow", return_value=None)
        self.flow_patch.start()
        self.head_patch = mock.patch.object(
            home_holdings_mod, "_default_head",
            return_value=(200, "image/png"))
        self.head_patch.start()
        self.gt_patch = mock.patch.object(
            home_holdings_mod, "geckoterminal_closes_1h",
            return_value=[])
        self.gt_patch.start()
        routes._TRENCHES_CACHE.update(
            {"at": 0.0, "rows": None, "error": None})
        home_holdings_mod.clear_image_cache()
        signup(self.client, "alice")
        self.db = self.app.config["DB"]
        self.user_id = self.db.execute(
            "SELECT id FROM users WHERE username = 'alice'"
        ).fetchone()["id"]

    def tearDown(self):
        self.gt_patch.stop()
        self.head_patch.stop()
        self.flow_patch.stop()
        self.chart_patch.stop()
        self.trenches_patch.stop()
        self.mint_id_patch.stop()
        self.mint_prices_patch.stop()
        self.sol_patch.stop()
        routes._TRENCHES_CACHE.update(
            {"at": 0.0, "rows": None, "error": None})
        home_holdings_mod.clear_image_cache()
        self.tmp.cleanup()

    def _choose_mode(self, mode):
        resp = self.client.post("/choose-mode", data={
            "csrf_token": csrf(self.client, "/wallet"), "mode": mode})
        self.assertEqual(resp.status_code, 302)
        return resp

    def _html(self, path):
        resp = self.client.get(path)
        self.assertEqual(resp.status_code, 200, path)
        return resp.get_data(as_text=True)

    def _hold_paper(self, coin_id, amount, avg_price):
        self.db.execute(
            "INSERT INTO paper_holdings (user_id, coin_id, amount, "
            "avg_price) VALUES (?, ?, ?, ?)",
            (self.user_id, coin_id, amount, avg_price))
        self.db.commit()

    def _seed_meta(self, mint, image_url):
        coin_meta_mod.save_coin_meta(
            self.db, mint,
            {"name": "Pepe", "symbol": "PEPE",
             "image_url": image_url, "source": "dexscreener"})

    def _make_bot(self):
        cur = self.db.execute(
            "INSERT INTO bots (user_id, name, strategy, coins, "
            "buy_size_pct, stop_loss_pct, mode, silent, "
            "max_open_trades, api_token_hash) VALUES "
            "(?, 'Clyde', 'bold', '[\"SOL\"]', 20, 7, 'paper', 0, 3, "
            "'x')", (self.user_id,))
        self.db.commit()
        return cur.lastrowid


class TestCoinImagesRendered(CoinImagesBase):
    def test_dashboard_row_shows_image(self):
        self._seed_meta(MINT, DEX_IMG)
        self._hold_paper(MINT, 100.0, 0.01)
        self._choose_mode("paper")
        html = self._html("/dashboard")
        self.assertIn(DEX_IMG, html)
        self.assertIn('class="coin-img"', html)
        self.assertIn(f"/coins/{MINT}/detail", html)

    def test_dashboard_row_without_image_shows_initial(self):
        self._hold_paper(MINT2, 100.0, 0.01)
        self._choose_mode("paper")
        html = self._html("/dashboard")
        self.assertIn(f"/coins/{MINT2}/detail", html)
        self.assertIn("coin-ico", html)
        self.assertNotIn(DEX_IMG, html)

    def test_detail_page_shows_image_for_held_coin(self):
        self._seed_meta(MINT, DEX_IMG)
        self._hold_paper(MINT, 100.0, 0.01)
        self._choose_mode("paper")
        html = self._html(f"/coins/{MINT}/detail")
        self.assertIn(DEX_IMG, html)
        self.assertIn("coin-title-img", html)

    def test_detail_page_shows_image_for_unlisted_coin(self):
        # Not held: the trenches feed names it, the stored coin_meta
        # row carries the logo.
        self._seed_meta(MINT, DEX_IMG)
        scan = {"candidates": [{
            "mint": MINT, "symbol": "PEPE", "name": "Pepe",
            "price_usd": 0.001, "change_1h_pct": 5.0,
            "change_5m_pct": 10.0, "image_url": DEX_IMG}],
            "prices": {}, "source": "test", "as_of": "test",
            "error": None}
        self._choose_mode("paper")
        with mock.patch.object(routes, "fetch_trenches_scan",
                              return_value=scan):
            routes._TRENCHES_CACHE.update(
                {"at": 0.0, "rows": None, "error": None})
            html = self._html(f"/coins/{MINT}/detail")
        self.assertIn("Pepe", html)
        self.assertIn(DEX_IMG, html)

    def test_detail_page_without_image_has_no_img(self):
        self._choose_mode("paper")
        with mock.patch.object(routes, "_chain_prices_for_mints",
                              return_value={}), \
                mock.patch.object(routes, "fetch_mint_identities",
                                  return_value={}):
            html = self._html(f"/coins/{MINT}/detail")
        self.assertIn("Unknown coin", html)
        self.assertNotIn('class="coin-img', html)

    def test_trenches_page_renders_image_or_initial(self):
        # Through the real page: the scan pair carries the logo
        # for one coin and none for the other; the page shows the
        # image for the first and the ticker initial for the second.
        scan = {"candidates": [
            {"mint": MINT, "symbol": "PEPE", "name": "Pepe",
             "price_usd": 0.001, "change_1h_pct": 5.0,
             "change_5m_pct": 10.0, "image_url": DEX_IMG},
            {"mint": MINT2, "symbol": "BOBO", "name": "Bobo",
             "price_usd": 0.002, "change_1h_pct": 1.0,
             "change_5m_pct": 9.0},
        ], "prices": {}, "source": "test", "as_of": "test",
            "error": None}
        self._choose_mode("paper")
        with mock.patch.object(routes, "fetch_trenches_scan",
                              return_value=scan):
            routes._TRENCHES_CACHE.update(
                {"at": 0.0, "rows": None, "error": None})
            html = self._html("/trenches")
        self.assertIn(DEX_IMG, html)
        self.assertIn('class="coin-img"', html)
        self.assertIn("coin-ico", html)


class TestSearchResultsCarryImage(unittest.TestCase):
    def setUp(self):
        # search_coins caches by query: a previous test's payload
        # must not leak into the next one.
        charts_mod._search_cache.clear()
    def test_name_search_carries_image(self):
        payload = {"pairs": [_pair(MINT, image=DEX_IMG)]}
        data = charts_mod.search_coins(
            "pepe", http_get=lambda url: payload,
            feed=_priced_feed(MINT, 0.001))
        self.assertEqual(len(data["results"]), 1)
        self.assertEqual(data["results"][0]["image_url"], DEX_IMG)

    def test_name_search_without_image_has_none(self):
        payload = {"pairs": [_pair(MINT)]}
        data = charts_mod.search_coins(
            "pepe", http_get=lambda url: payload,
            feed=_priced_feed(MINT, 0.001))
        self.assertEqual(len(data["results"]), 1)
        self.assertIsNone(data["results"][0]["image_url"])

    def test_address_search_carries_image(self):
        payload = {"pairs": [_pair(MINT, image=DEX_IMG)]}
        data = charts_mod.search_coins(
            MINT, http_get=lambda url: payload,
            feed=_priced_feed(MINT, 0.001))
        self.assertEqual(len(data["results"]), 1)
        self.assertEqual(data["results"][0]["image_url"], DEX_IMG)


class TestBotCoinImages(CoinImagesBase):
    def test_signer_task_image_not_on_bots_page(self):
        # The Signer tasks panel was DROPPED in the v2 remake
        # (James, 2026-12-08), so a pending task's stored coin
        # image no longer renders anywhere on /bots. The task
        # still exists and its image still shows on the bot
        # detail page (test_bot_detail_trades_and_proposals_show_image
        # below); the Bots page itself simply has no tasks panel
        # any more — the seeded task must not leak into the page
        # or break it.
        bot_id = self._make_bot()
        self._seed_meta(MINT, DEX_IMG)
        self.db.execute(
            "INSERT INTO bot_proposals (user_id, bot_id, kind, "
            "coin_id, side, detail, status) VALUES "
            "(?, ?, 'buy', ?, 'buy', 'test task', 'pending')",
            (self.user_id, bot_id, MINT))
        self.db.commit()
        self._choose_mode("paper")
        html = self._html("/bots")
        self.assertNotIn(DEX_IMG, html)
        self.assertNotIn("signer-tasks-panel", html)

    def test_bot_detail_trades_and_proposals_show_image(self):
        bot_id = self._make_bot()
        self._seed_meta(MINT, DEX_IMG)
        self.db.execute(
            "INSERT INTO trade_ledger (trade_id, user_id, bot_id, "
            "coin, side, amount, price, total_usd, mode, created_at) "
            "VALUES (?, ?, ?, ?, 'buy', 10.0, 0.001, 0.01, 'paper', "
            "'2026-12-05 00:00:00')",
            ("T1", self.user_id, bot_id, MINT))
        self.db.execute(
            "INSERT INTO bot_proposals (user_id, bot_id, kind, "
            "coin_id, side, detail, status) VALUES "
            "(?, ?, 'buy', ?, 'buy', 'test task', 'pending')",
            (self.user_id, bot_id, MINT))
        self.db.commit()
        self._choose_mode("paper")
        html = self._html(f"/bots/{bot_id}")
        # Once in the trades table, once in the proposals table.
        self.assertEqual(html.count(DEX_IMG), 2)

    def test_bot_detail_without_stored_image_has_no_img(self):
        bot_id = self._make_bot()
        self.db.execute(
            "INSERT INTO trade_ledger (trade_id, user_id, bot_id, "
            "coin, side, amount, price, total_usd, mode, created_at) "
            "VALUES (?, ?, ?, ?, 'buy', 10.0, 0.001, 0.01, 'paper', "
            "'2026-12-05 00:00:00')",
            ("T1", self.user_id, bot_id, MINT))
        self.db.commit()
        self._choose_mode("paper")
        html = self._html(f"/bots/{bot_id}")
        self.assertNotIn('class="coin-img', html)


class TestNoHardcodedImages(unittest.TestCase):
    def test_no_literal_image_url_in_templates(self):
        # Every <img> in a template takes its URL from a variable
        # or url_for — never a pasted image URL. (Script tags carry
        # CDN URLs of their own — those are not images.)
        import re
        img_src = re.compile(r'<img[^>]*src="https://')
        img_src_sq = re.compile(r"<img[^>]*src='https://")
        for path in sorted(ROOT.glob("tradingbot/templates/*.html")):
            text = path.read_text()
            self.assertIsNone(img_src.search(text), path.name)
            self.assertIsNone(img_src_sq.search(text), path.name)

    def test_no_hardcoded_image_url_in_changed_python(self):
        # The changed modules carry no pasted image URL: logos come
        # from coin_meta / DexScreener data at runtime. API base
        # URLs (api.dexscreener.com) are endpoints, not images.
        changed = ["tradingbot/trenches.py",
                   "tradingbot/home_holdings.py",
                   "tradingbot/routes.py", "tradingbot/charts.py"]
        for rel in changed:
            text = (ROOT / rel).read_text()
            for line in text.splitlines():
                if "https://" in line and (
                        ".png" in line or ".jpg" in line
                        or ".jpeg" in line or ".webp" in line
                        or ".gif" in line):
                    self.fail(f"{rel} hardcodes an image URL: "
                              f"{line.strip()}")


if __name__ == "__main__":
    unittest.main()
