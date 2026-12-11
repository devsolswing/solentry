"""Wallet-homepage redesign + home lift — pump.fun-only rebuild.

Rules under test:
- The wallet is the homepage: sign-up, login (password and passkey)
  and the mode chooser all land on /wallet, and the wallet page
  shows the user's coins as normal-size buttons with ticker, amount
  held, value and 1h % (home lift), the Dogewifhat door art
  (embedded base64), and a Canadian flag. Position P&L and 24h %
  live on the coins page and the coin detail page.
- Coin detail page: tap a pump.fun mint and get a market chart with
  24hr / 1day / 1w / 1m / 1y / all-time ranges, 24h high and low,
  buyers and sellers %, and Buy / Sell / Sell all — all in SOL.
  Chart data is real (the live feed's recorded ticks for the mint)
  or the page says the candles are still building; buyers/sellers %
  comes from DexScreener 24h txn counts, "—" when the feed has none.
  Symbols are not coins any more: SOL is the unit of account, never
  a listed coin, and a symbol detail page 404s.
- Trenches list under the coins list: price + 1h gain per row, and
  tapping a trenches token opens the same Buy / Sell / Sell all
  popup as any other coin.
- The redundant dashboard trade form is gone (see test_buy_mode);
  every page but home fits one screen — home scrolls (owner,
  2026-11-12); the other pages never scroll, lists scroll only
  inside a fixed-height panel.
No SOL moves in these tests; real execution is a recording mock.
"""

import tempfile
import time
import unittest
from unittest import mock

import tradingbot.prices as prices
import tradingbot.routes as routes
from helpers import csrf, grant_fuel, login, make_client, signup
from tradingbot.solana import (TOKEN_2022_PROGRAM, TOKEN_PROGRAM,
                               generate_keypair)

DEST = "11111111111111111111111111111111"

MINT = "11111111111111111111111111111111"
MINT2 = "Grad1111111111111111111111111111111111111111"
MINT_PRICES = {MINT: 0.5, MINT2: 0.25}
MINT_IDENTITIES = {
    MINT: {"name": "Test Coin", "symbol": "TEST"},
    MINT2: {"name": "Second Coin", "symbol": "SCND"},
}
MINT_1H = {MINT: 2.5, MINT2: -1.0}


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


def fake_chart(points):
    return {"points": [{"ts": 1790000000000 + i * 60000, "price": p}
                       for i, p in enumerate(points)], "error": None}


class HomeBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app, self.client = make_client(self.tmp.name)
        self.rpc_patch = mock.patch.object(routes, "SolanaRpcClient", FakeRpc)
        self.rpc_patch.start()
        FakeRpc.instances.clear()
        FakeRpc.balance_lamports = 0
        # get_prices() is SOL-only now: SOL is the unit of account,
        # at $10 from the feed's SOL tick.
        self.prices_patch = mock.patch.object(
            routes, "_feed_sol_price_usd",
            return_value=10.0)
        self.prices_patch.start()
        # _paper_price (single-coin price) must agree with the mocked
        # list prices, or SOL conversions drift between the two.
        self.price_patch = mock.patch.object(
            prices, "get_price", return_value=(10.0, "snapshot", "test"))
        self.price_patch.start()
        # The coins page fetches the trenches feed; keep it local.
        self.trenches_patch = mock.patch.object(
            routes, "fetch_trenches_scan",
            return_value={"candidates": [], "prices": {},
                          "source": "dexscreener", "as_of": "test",
                          "error": None})
        self.trenches_patch.start()
        routes._TRENCHES_CACHE.update(
            {"at": 0.0, "rows": None, "error": None})
        # Mint prices + 1h changes come from the live feed: fresh
        # stream ticks for the price, an hour-old tick each for the
        # 1h change (MINT +2.5%, MINT2 −1.0%). The batched Helius
        # chain read is the pull twin. No live DexScreener or RPC
        # calls from the routes under test.
        self.mint_prices_patch = mock.patch.object(
            routes, "_chain_prices_for_mints",
            side_effect=lambda app, mints: {
                m: MINT_PRICES[m] for m in (mints or [])
                if m in MINT_PRICES})
        self.mint_prices_patch.start()
        feed = self.app.config["LIVE_FEED"]
        now = time.time()
        for mint, price, change in (
                (MINT, MINT_PRICES[MINT], MINT_1H[MINT]),
                (MINT2, MINT_PRICES[MINT2], MINT_1H[MINT2])):
            feed.ingest(mint, price / (1 + change / 100.0),
                        "helius-stream", now=now - 3600)
            feed.ingest(mint, price, "helius-stream", now=now)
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

    def _reset_trenches_cache(self):
        routes._TRENCHES_CACHE.update(
            {"at": 0.0, "rows": None, "error": None})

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

    def _hold_mint(self, mint=MINT, amount=100.0, avg_price=0.01):
        self.db.execute(
            "INSERT INTO paper_holdings (user_id, coin_id, amount, "
            "avg_price) VALUES (?, ?, ?, ?)",
            (self.user_id, mint, amount, avg_price))
        self.db.commit()

    def _ingest_ticks(self, mint=MINT, count=30,
                     start=1790000000000 // 900_000 * 900_000 / 1000.0,
                     step=5.0, base_price=0.5):
        feed = self.app.config["LIVE_FEED"]
        for i in range(count):
            feed.ingest(mint, base_price + (i % 5) * 0.01, "test",
                        now=start + i * step)


class TestWalletIsHomepage(HomeBase):
    def test_signup_lands_on_wallet(self):
        resp = signup(self.client, "carol")
        self.assertEqual(resp.status_code, 302)
        self.assertIn("/wallet", resp.headers["Location"])

    def test_login_lands_on_wallet(self):
        self.client.get("/logout")
        resp = login(self.client, "alice")
        self.assertEqual(resp.status_code, 302)
        self.assertIn("/wallet", resp.headers["Location"])

    def test_chooser_lands_on_wallet(self):
        resp = self._choose_mode("paper")
        self.assertIn("/wallet", resp.headers["Location"])

    def test_chooser_shows_on_wallet_after_signup(self):
        html = self._html("/wallet")
        self.assertIn("How do you want to trade?", html)
        self.assertIn("Demo trading", html)
        self.assertIn("Real trading — devnet", html)

    def test_choose_mode_persists_and_chooser_goes_away(self):
        self._choose_mode("paper")
        self.assertEqual(self.db.execute(
            "SELECT active_mode FROM users WHERE id = ?",
            (self.user_id,)).fetchone()["active_mode"], "paper")
        self.assertNotIn("How do you want to trade?", self._html("/wallet"))

    def test_wallet_holdings_normal_size_name_ticker_amount_value_1h(self):
        # Home lift: holdings are a scrollable list of NORMAL-SIZE
        # coin buttons — real name + ticker, amount held, value,
        # and the 1-hour % from the feed. The old 24h % and P&L
        # columns still live on the coins page and the coin detail
        # page; the home rows do not carry them. Compact build
        # Rebuild from scratch (2026-11-11): the HOLDINGS heading
        # is back (the photo has one), still no "All coins" link,
        # no holdings-summary line — the list follows the balance
        # box with only the heading between them.
        self._choose_mode("paper")
        self._buy_mint()
        html = self._html("/wallet")
        self.assertIn("HOLDINGS", html)
        self.assertNotIn("All coins", html)
        self.assertNotIn("holdings-summary", html)
        self.assertIn("Test Coin", html)
        self.assertIn("TEST", html)
        self.assertIn("holdings-row", html)
        self.assertIn("holdings-panel", html)
        # $10 at the mocked $0.50 mint price buys 19.8020 TEST
        # (1% buy haircut), worth $9.90.
        self.assertIn("19.8020 TEST", html)
        self.assertIn("$9.90", html)
        # 1-hour % (mocked +2.5%) on the row.
        self.assertIn("holdings-1h", html)
        self.assertIn("+2.50%", html)
        self.assertNotIn("coin-pnl", html)
        self.assertNotIn("coin-change", html)
        # Tapping a coin goes to its detail page.
        self.assertIn(f"/coins/{MINT}/detail", html)
        # Portfolio header + support ID are on the homepage.
        self.assertIn("portfolio-head", html)
        self.assertIn("Support ID", html)

    def test_wallet_has_fox_header_and_canadian_flag(self):
        self._choose_mode("paper")
        html = self._html("/wallet")
        # Home is the fox layout now; the door art lives on /wallet/details.
        # The home fox is the static file (fox-red-480.jpg), not an
        # embedded base64 blob — no base64 image on the home page.
        self.assertNotIn("data:image/jpeg;base64,", html)
        self.assertIn("fox-red-480.jpg", html)
        self.assertIn("SolEntry fox logo", html)
        self.assertIn("🇨🇦", html)
        self._choose_mode("devnet")
        details = self._html("/wallet/details")
        # Page 13 concept (2026-11-29): the door art is gone — the
        # header was the gold cigar fox beside the red motto, in
        # real HTML/CSS, no embedded image. The big header was
        # deleted 2026-11-30 by the owner's order: the small fox
        # beside the SOL balance (Real mode only) is the only logo.
        self.assertNotIn("data:image/jpeg;base64,", details)
        self.assertNotIn("Dogewifhat walking through a door", details)
        self.assertIn("fox-gold-480.jpg", details)
        self.assertNotIn("Still on the $GATE?", details)

    def test_wallet_paper_and_real_branches(self):
        self._choose_mode("paper")
        paper = self._html("/wallet")
        # The old "Paper balance: $X CAD cash" summary line is
        # gone (2026-11-11 compact): the paper cash is the
        # portfolio total in the balance box.
        self.assertIn("$100.00 CAD", paper)
        self.assertIn('data-live-cash="100.0"', paper)
        self.assertNotIn("Send history", paper)
        self._choose_mode("devnet")
        wallet = self._html("/wallet")
        self.assertNotIn("Deposit", wallet)
        self.assertNotIn("Send history", wallet)
        details = self._html("/wallet/details")
        # Deposit and Send history moved to their own pages
        # 2026-11-30 (owner order): the rows stay — the
        # send-history row links to its page, the deposit row
        # opens the Receive popup instead (2026-12-08, owner) —
        # and the cards are gone from this page.
        self.assertIn("Wallet address for deposit", details)
        self.assertIn(
            'data-overlay-open="wallet-receive-overlay"', details)
        self.assertNotIn('href="/wallet/deposit"', details)
        self.assertIn("Send history", details)
        self.assertIn('href="/wallet/send-history"', details)
        self.assertNotIn('id="deposit"', details)
        self.assertNotIn('id="send-history"', details)
        deposit = self._html("/wallet/deposit")
        self.assertIn("Deposit", deposit)
        self.assertIn("Copy address", deposit)
        history = self._html("/wallet/send-history")
        self.assertIn("Send history", history)
        self.assertIn("No sends yet.", history)
        # Platform wallets are gone with the platforms module: the
        # wallet page shows the one pump.fun wallet only.
        self.assertNotIn("Platform wallets", details)

    def test_brand_link_goes_to_wallet(self):
        html = self._html("/wallet")
        self.assertIn('href="/wallet"', html)
        # Home has NO topbar strip (owner, 2026-11-24 ~17:21 MST):
        # the small top-row brand link is gone from this page only
        # — the big fox + SolEntry header below IS the top of the
        # page. The topbar brand link still lives on other pages.
        self.assertNotIn('class="brand"', html)
        self.assertNotIn('class="topbar"', html)
        self.assertIn('home-wordmark', html)
        self.assertIn("HOME of the $GATE", html)
        bots = self._html("/bots")
        self.assertIn('class="brand"', bots)
        self.assertIn(">SolEntry</a>", bots)


class TestCoinDetail(HomeBase):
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
        self.addCleanup(self.chart_patch.stop)
        self.addCleanup(self.flow_patch.stop)

    def test_detail_renders_ranges_high_low_and_flow(self):
        # Held, so the row carries the feed's real name.
        self._hold_mint()
        # Feed ticks so the candlestick chart actually draws.
        self._ingest_ticks()
        html = self._html(f"/coins/{MINT}/detail")
        # The range is a dropdown inside the chart card now, not
        # pills above it (coin detail remake, James 2026-12-08).
        self.assertIn("data-chart-range-select", html)
        for label in ("24H", "1D", "1W", "1M", "1Y", "All"):
            self.assertIn(f">{label}<", html)
        self.assertIn("24h High", html)
        self.assertIn("$90.0000", html)
        self.assertIn("24h Low", html)
        self.assertIn("$80.0000", html)
        self.assertIn("Buyers 60%", html)
        self.assertIn("Sellers 40%", html)
        self.assertIn("<svg", html)
        self.assertIn("Test Coin", html)

    def test_detail_range_dropdown_switches_range(self):
        html = self._html(f"/coins/{MINT}/detail?range=1w")
        # The 1W option is selected; the 24H option still links
        # back to the 24h range.
        self.assertIn(
            f'<option value="/coins/{MINT}/detail?range=1w" selected>'
            f"1W</option>", html)
        self.assertIn(
            f'<option value="/coins/{MINT}/detail?range=24h">24H'
            f"</option>", html)
        html = self._html(f"/coins/{MINT}/detail?range=bogus")
        self.assertEqual(self.client.get(
            f"/coins/{MINT}/detail?range=bogus").status_code, 200)
        # Unknown range falls back to 24h.
        self.assertIn(
            f'<option value="/coins/{MINT}/detail?range=24h" selected>'
            f"24H</option>", html)

    def test_detail_unknown_coin_404(self):
        self.assertEqual(
            self.client.get("/coins/NOPE/detail").status_code, 404)

    def test_detail_symbol_is_not_a_coin(self):
        # SOL is the unit of account, never a listed coin: its
        # detail page 404s, like every other symbol.
        self.assertEqual(
            self.client.get("/coins/SOL/detail").status_code, 404)
        self.assertEqual(
            self.client.get("/coins/BTC/detail").status_code, 404)

    def test_detail_has_buy_sell_sellall_in_sol(self):
        self._buy_mint()  # hold some so Sell all has a form
        html = self._html(f"/coins/{MINT}/detail")
        for word in ("Buy", "Sell", "Sell all"):
            self.assertIn(word, html)
        self.assertIn(f'action="/coins/{MINT}/buy"', html)
        self.assertIn(f'action="/coins/{MINT}/sell"', html)
        self.assertIn('name="amount_sol"', html)
        self.assertIn('name="sell_all"', html)
        self.assertIn("All amounts are in SOL", html)

    def test_detail_no_chart_data_says_still_building(self):
        # A mint with no feed history says the candles are still
        # building — never a made-up chart. The candles come from
        # the live feed's tick history now, so the "no history"
        # state needs an empty feed for this request (the chart
        # fetch mock alone no longer decides it).
        from tradingbot.livefeed import LiveFeed
        old_feed = self.app.config["LIVE_FEED"]
        self.app.config["LIVE_FEED"] = LiveFeed()
        try:
            with mock.patch.object(routes, "fetch_market_chart",
                                   return_value={"points": [], "error":
                                                 "no chart history"}):
                html = self._html(f"/coins/{MINT}/detail")
        finally:
            self.app.config["LIVE_FEED"] = old_feed
        # A mint with no feed history says the candles are still
        # building — never a made-up chart.
        self.assertIn("Candles are still building", html)
        self.assertIn("Chart: no chart history", html)
        # Neither chart view draws anything when it has no candles
        # (the candlestick SVG carries the Candlestick-chart label;
        # the line SVG carries the Price-chart label). The live
        # price block is still on the page — a price that fills with
        # real ticks once they arrive, never invented history.
        self.assertNotIn('aria-label="Candlestick chart"', html)
        self.assertNotIn('aria-label="Price chart"', html)
        self.assertIn('id="live-chart"', html)
        self.assertIn("Waiting for the first live tick", html)
        self.assertIn("24h High", html)
        self.assertIn("—", html)

    def test_detail_no_trade_flow_shows_dash_not_a_guess(self):
        with mock.patch.object(routes, "fetch_trade_flow",
                               return_value=None):
            html = self._html(f"/coins/{MINT}/detail")
        self.assertIn("Buyers / sellers", html)
        self.assertIn("—", html)
        self.assertNotIn("Buyers 0%", html)


class TestDetailTradingMint(HomeBase):
    def test_paper_buy_in_sol_converts_at_sol_price(self):
        # 1 SOL at the mocked $10 SOL price buys $10 of the mint
        # at $0.50 — 20 tokens, no fee (removed 2026-11-12).
        resp = self.client.post(f"/coins/{MINT}/buy", data={
            "csrf_token": csrf(self.client, f"/coins/{MINT}/detail"),
            "amount_sol": "1", "bot_id": ""})
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        self.assertIn("Bought", html)
        self.assertIn("Back to coins", html)
        holding = self.db.execute(
            "SELECT amount FROM paper_holdings WHERE coin_id = ?",
            (MINT,)).fetchone()
        self.assertIsNotNone(holding)
        self.assertAlmostEqual(holding["amount"], 20.0 / 1.01, places=9)
        cash = self.db.execute(
            "SELECT cash_usd FROM paper_portfolio").fetchone()["cash_usd"]
        self.assertAlmostEqual(cash, 100.0 - 10.0)

    def test_paper_sell_in_sol_converts_at_prices(self):
        self._buy_mint()  # $10 -> 20 tokens at $0.50
        resp = self.client.post(f"/coins/{MINT}/sell", data={
            "csrf_token": csrf(self.client, f"/coins/{MINT}/detail"),
            "amount_sol": "0.5"})
        self.assertEqual(resp.status_code, 200)
        self.assertIn("Sold", resp.get_data(as_text=True))
        holding = self.db.execute(
            "SELECT amount FROM paper_holdings WHERE coin_id = ?",
            (MINT,)).fetchone()
        # 0.5 SOL = $5 = 10 tokens sold, 19.8020 - 10 = 9.8020 left.
        self.assertAlmostEqual(holding["amount"], 20.0 / 1.01 - 10.0,
                               places=9)

    def test_paper_sell_all_sells_whole_holding(self):
        self._buy_mint()
        resp = self.client.post(f"/coins/{MINT}/sell", data={
            "csrf_token": csrf(self.client, f"/coins/{MINT}/detail"),
            "sell_all": "1"})
        self.assertEqual(resp.status_code, 200)
        self.assertIn("Sold", resp.get_data(as_text=True))
        self.assertIsNone(self.db.execute(
            "SELECT * FROM paper_holdings WHERE coin_id = ?",
            (MINT,)).fetchone())
        cash = self.db.execute(
            "SELECT cash_usd FROM paper_portfolio").fetchone()["cash_usd"]
        # Sell all 19.8020 tokens at $0.50: $9.80 (the 1% sell
        # haircut), on top of the $90 cash left after the buy.
        self.assertAlmostEqual(cash, 90.0 + 20.0 / 1.01 * 0.5 * 0.99,
                               places=6)

    def test_sell_all_with_nothing_held_refuses_plainly(self):
        resp = self.client.post(f"/coins/{MINT}/sell", data={
            "csrf_token": csrf(self.client, f"/coins/{MINT}/detail"),
            "sell_all": "1"})
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        self.assertIn("Nothing was sold", html)
        self.assertIn("hold none", html)

    def test_real_sell_all_with_mocked_executor(self):
        # Package fuel (2026-11-23): the real sell costs 1 credit.
        grant_fuel(self.db, self.user_id, 100)
        self._choose_mode("devnet")
        mint = generate_keypair()[1]
        self.client.post("/bots/create", data={
            "csrf_token": csrf(self.client, "/bots/create"),
            "name": "Nova", "strategy": "balanced", "platform": "pump.fun",
            "coins": mint, "buy_size_pct": "20", "stop_loss_pct": "7",
            "mode": "real"})
        bot_id = self.db.execute(
            "SELECT id FROM bots WHERE name = 'Nova'").fetchone()["id"]
        self.db.execute(
            "INSERT INTO real_holdings (user_id, coin_id, amount, "
            "avg_price) VALUES (?, ?, ?, ?)",
            (self.user_id, mint, 10.0, 0.01))
        self.db.commit()

        def fake_execute(*args, **kwargs):
            return {"status": "executed", "signature": "fakesigALL",
                    "coin_amount": 10.0}

        def fake_chain_balances(rpc, pubkey):
            return ([{"mint": mint, "amount": "1000000000",
                      "ui_amount": 1000000000.0}], True,
                    {TOKEN_PROGRAM, TOKEN_2022_PROGRAM})

        with mock.patch.object(routes, "execute_real_trade",
                               fake_execute), \
                mock.patch.object(
                    routes, "fetch_chain_token_balances_detailed",
                    side_effect=fake_chain_balances), \
                mock.patch.object(routes, "is_curve_complete",
                                  return_value=False), \
                mock.patch.object(
                    routes, "_chain_prices_for_mints",
                    side_effect=lambda app, mints: {
                        m: 0.5 for m in (mints or [])}):
            resp = self.client.post(f"/coins/{mint}/sell", data={
                "csrf_token": csrf(self.client,
                                   f"/coins/{mint}/detail"),
                "sell_all": "1", "bot_id": str(bot_id)})
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        self.assertIn("Sold", html)
        self.assertIn("fakesigALL", html)
        self.assertIsNone(self.db.execute(
            "SELECT * FROM real_holdings WHERE coin_id = ?",
            (mint,)).fetchone())


class TestTrenchesList(HomeBase):
    def test_trenches_list_under_coins_with_price_and_1h_gain(self):
        # The trenches list moved off the home page onto its own page.
        mint = generate_keypair()[1]
        self.trenches_patch.stop()
        self.trenches_patch = mock.patch.object(
            routes, "fetch_trenches_scan",
            return_value={"candidates": [{
                "mint": mint, "symbol": "MOON", "name": "Moon Coin",
                "price_usd": 0.00123, "change_1h_pct": 12.5,
                "change_5m_pct": 4.0, "change_24h_pct": 30.0,
                "liquidity_usd": 50000, "market_cap_usd": 120000,
                "dex_id": "pumpfun", "pair_address": "pair1",
                "pair_created_at": 1790000000000}],
                "prices": {}, "source": "dexscreener", "as_of": "test",
                "error": None})
        self.trenches_patch.start()
        self._reset_trenches_cache()
        # Trenches rows are repriced onto the single source: seed
        # the feed with the mint's price and 1h history (+12.5%
        # over the last hour) or the row is dropped as unpriced.
        feed = self.app.config["LIVE_FEED"]
        now = time.time()
        feed.ingest(mint, 0.00123 / 1.125, "helius-stream",
                    now=now - 3600)
        feed.ingest(mint, 0.00123, "helius-stream", now=now)
        html = self._html("/trenches")
        self.assertIn("Trenches", html)
        self.assertIn("Moon Coin", html)
        self.assertIn("MOON", html)
        self.assertIn("$0.0012", html)
        self.assertIn("+12.5% 1h", html)
        # A Trenches row links to the coin's detail page now,
        # not to a buy popup.
        self.assertIn(f"/coins/{mint}/detail", html)

    def test_trenches_coin_opens_its_detail_page(self):
        mint = generate_keypair()[1]
        self.trenches_patch.stop()
        self.trenches_patch = mock.patch.object(
            routes, "fetch_trenches_scan",
            return_value={"candidates": [{
                "mint": mint, "symbol": "MOON", "name": "Moon Coin",
                "price_usd": 0.00123, "change_1h_pct": 12.5,
                "change_5m_pct": 4.0, "change_24h_pct": 30.0,
                "liquidity_usd": 50000, "market_cap_usd": 120000,
                "dex_id": "pumpfun", "pair_address": "pair1",
                "pair_created_at": 1790000000000}],
                "prices": {}, "source": "dexscreener", "as_of": "test",
                "error": None})
        self.trenches_patch.start()
        self._reset_trenches_cache()
        # Hold some of the token so the Sell all form renders.
        # Seed the feed's stream tick so the coin page can price
        # it (the single price source — no trenches-feed price
        # is used any more).
        self.app.config["LIVE_FEED"].ingest(
            mint, 0.00123, "helius-stream")
        self.db.execute(
            "INSERT INTO paper_holdings (user_id, coin_id, amount, "
            "avg_price) VALUES (?, ?, ?, ?)",
            (self.user_id, mint, 5.0, 0.001))
        self.db.commit()
        # Tapping a Trenches coin opens its detail page now, not
        # a buy popup — the old URL redirects there. The page
        # names the coin from identity resolution, not from the
        # scan row, so a mint nothing has named yet shows
        # "Unknown coin" — the price and the Buy / Sell / Sell
        # all forms are what the tap is for.
        resp = self.client.get(f"/coins/{mint}")
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp.headers["Location"],
                         f"/coins/{mint}/detail")
        html = self._html(f"/coins/{mint}/detail")
        self.assertIn("$0.0012", html)
        self.assertIn("Buy", html)
        self.assertIn("Sell", html)
        self.assertIn("Sell all", html)
        self.assertIn('name="amount_sol"', html)
        self.assertIn('name="sell_all"', html)

    def test_trenches_feed_failure_says_unavailable(self):
        self.trenches_patch.stop()
        self.trenches_patch = mock.patch.object(
            routes, "fetch_trenches_scan",
            return_value={"candidates": [], "prices": {},
                          "source": "dexscreener", "as_of": "test",
                          "error": "feed down"})
        self.trenches_patch.start()
        self._reset_trenches_cache()
        html = self._html("/trenches")
        self.assertIn("Trenches unavailable right now", html)


class TestOneScreen(HomeBase):
    def test_one_screen_styles_exist(self):
        css = open("tradingbot/static/style.css").read()
        for token in (".one-screen", ".wallet-hero", ".wallet-flag",
                      ".coin-list-panel", ".chart-ranges", ".range-btn",
                      ".detail-chart", ".detail-stats", ".section-title",
                      ".trenches-list", ".ticket-sellall-panel",
                      "body.app-shell", "overflow: hidden"):
            self.assertIn(token, css, f"missing {token} in CSS")

    def test_red_and_yellow_theme_kept(self):
        css = open("tradingbot/static/style.css").read()
        for token in ("#2a0705", "#160b08", "#ffb300", "#ffd700",
                      "#e62e1b"):
            self.assertIn(token, css, f"red/yellow {token} missing")

    def test_coin_rows_link_to_detail_not_popup(self):
        # The coins list shows held coins only — hold both first.
        self._buy_mint(MINT)
        self._buy_mint(MINT2)
        html = self._html("/dashboard")
        self.assertIn(f"/coins/{MINT}/detail", html)
        self.assertIn(f"/coins/{MINT2}/detail", html)


class TestChartsModule(unittest.TestCase):
    def test_ranges_cover_all_labels(self):
        from tradingbot.charts import CHART_RANGES
        self.assertEqual(list(CHART_RANGES), ["24h", "1d", "1w", "1m",
                                              "1y", "all"])
        self.assertEqual(CHART_RANGES["24h"][0], "24hr")
        self.assertEqual(CHART_RANGES["1d"][0], "1day")
        self.assertEqual(CHART_RANGES["24h"][1], CHART_RANGES["1d"][1])

    def test_market_chart_uses_feed_ticks_for_mint(self):
        # A down GeckoTerminal falls back to the feed's recorded
        # ticks for the mint — no CoinGecko, never the live API
        # in a unit test.
        from tradingbot.charts import fetch_market_chart
        from tradingbot.livefeed import LiveFeed

        def _down(url):
            raise RuntimeError("geckoterminal down")

        feed = LiveFeed()
        base = 1790000000000 // 900_000 * 900_000 / 1000.0
        feed.ingest(MINT, 0.5, "test", now=base)
        feed.ingest(MINT, 0.55, "test", now=base + 60.0)
        out = fetch_market_chart(MINT, 1, feed=feed, http_get=_down)
        self.assertIsNone(out["error"])
        self.assertEqual(len(out["points"]), 2)
        self.assertEqual(out["points"][0]["price"], 0.5)
        self.assertEqual(out["points"][1]["price"], 0.55)

    def test_market_chart_mint_has_no_history(self):
        from tradingbot.charts import fetch_market_chart
        from tradingbot.livefeed import LiveFeed

        def _down(url):
            raise RuntimeError("geckoterminal down")

        out = fetch_market_chart(MINT, 1, feed=LiveFeed(),
                                 http_get=_down)
        self.assertEqual(out["points"], [])
        self.assertIsNotNone(out["error"])

    def test_market_chart_symbol_and_missing_feed_are_errors(self):
        from tradingbot.charts import fetch_market_chart
        from tradingbot.livefeed import LiveFeed

        def _down(url):
            raise RuntimeError("geckoterminal down")

        # A symbol is not a coin any more — never fake data.
        out = fetch_market_chart("SOL", 7, feed=LiveFeed(),
                                 http_get=_down)
        self.assertEqual(out["points"], [])
        self.assertIn("no chart history", out["error"])
        # No feed at all is an error, not an empty chart.
        out = fetch_market_chart(MINT, 7, feed=None, http_get=_down)
        self.assertEqual(out["points"], [])
        self.assertIn("live feed unavailable", out["error"])

    def test_high_low_from_series(self):
        from tradingbot.charts import high_low_24h
        self.assertEqual(high_low_24h([{"price": 80.0}, {"price": 90.0},
                                       {"price": 84.0}]),
                         (90.0, 80.0))
        self.assertEqual(high_low_24h([]), (None, None))

    def test_trade_flow_from_dexscreener_counts(self):
        from tradingbot.charts import fetch_trade_flow

        def fake_get(url):
            return {"pairs": [{
                "chainId": "solana", "dexId": "pumpfun",
                "priceUsd": "0.001",
                "txns": {"h24": {"buys": 300, "sells": 100}},
                "liquidity": {"usd": 1000}}]}

        flow = fetch_trade_flow(generate_keypair()[1], http_get=fake_get)
        self.assertIsNotNone(flow)
        self.assertEqual(flow["buys"], 300)
        self.assertEqual(flow["sells"], 100)
        self.assertAlmostEqual(flow["buys_pct"], 75.0)
        self.assertAlmostEqual(flow["sells_pct"], 25.0)

    def test_trade_flow_missing_counts_is_none(self):
        from tradingbot.charts import fetch_trade_flow

        def fake_get(url):
            return {"pairs": [{
                "chainId": "solana", "dexId": "pumpfun",
                "priceUsd": "0.001", "txns": {"h24": {}},
                "liquidity": {"usd": 1000}}]}

        self.assertIsNone(fetch_trade_flow(generate_keypair()[1],
                                           http_get=fake_get))

    def test_trade_flow_failure_is_none(self):
        from tradingbot.charts import fetch_trade_flow

        def boom(url):
            raise RuntimeError("down")

        self.assertIsNone(fetch_trade_flow("SOL", http_get=boom))


if __name__ == "__main__":
    unittest.main()
