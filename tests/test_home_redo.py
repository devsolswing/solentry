"""Home-page redo (2026-11-09) + home lift (2026-11-09).

Rules under test:
- Home lift (supersedes the redo's 1/4-screen fine-print panel):
  the holdings section takes HALF the screen and scrolls internally;
  every held coin is a NORMAL-SIZE coin button — real name + ticker,
  amount held, value, and the 1-hour % from the feed ("—" when the
  feed has no 1h figure, never guessed). The action buttons sit in
  one row right under the fox logo, above the holdings list, and the
  page scrolls now (owner, 2026-11-12 — the one-screen fit is
  gone; the holdings list grows with the page).
  Home has Send and Receive buttons; Receive opens a window with
  the app wallet address + copy. The portfolio chart moved off the
  home page to make room for the half-screen list; the total and
  the 24h change stay (the candlestick build later brought a
  compact chart back into the balance card, and the old "Full chart
  ›" link to the P&L page is gone with that page — see the Logs
  build, 2026-11-10).
- The X (back) button is GONE from the home screen: on the homepage
  it looped (back -> login page -> instant redirect to /wallet, so
  the homepage kept re-applying itself). It stays on Bots and
  Trenches, where going back makes sense.
- Coin detail page: tapping a held coin opens its detail page with
  a live price that ticks every second while the page is open
  (GET /api/coins/<id>/tick) — real prices only, never invented;
  a failed tick keeps the last real price and its time. The chart
  itself is a real candlestick chart (live-feed tick history for
  the mint) with a corner button
  switching it to the regular line chart; it re-renders at most
  once per candle interval, never every second. Send,
  Receive, Buy and Sell are four separate windows over the coin
  page, reusing the existing flows (two-step send with a way back
  to the coin page; paper ledger / pump.fun executor guards for
  Buy/Sell). Every action ends on a confirmation with a way back
  to the coin.
- The Demo / Real chooser is remembered in the database as well as
  the session: answering it (or switching mode from the HUD) sets
  users.mode_chosen_at, so a dropped session flag alone can never
  make the chooser reappear mid-session. Signing in clears it, so
  the chooser still shows once after each sign-in.
No SOL moves in these tests; sends are never confirmed.
"""

import json
import tempfile
import time
import unittest
from unittest import mock

import tradingbot.coin_meta as coin_meta_mod
import tradingbot.home_holdings as home_holdings_mod
import tradingbot.jupiter as jupiter_mod
import tradingbot.prices as prices
import tradingbot.routes as routes
from helpers import csrf, login, make_client, signup

DEST = "11111111111111111111111111111111"
MINT = "11111111111111111111111111111111"
# Gate — the devnet pump.fun mint used as the test coin throughout
# this file. SOL is the unit of account, never a listed/buyable
# coin, so every buy/sell/detail test uses this mint instead.
GATE = "Eu4u5JxX3YvgxWRoB5eWBtor8E79Cru2Y96Nh61v8uLE"
GATE_PRICE = 10.0


def fake_chart(points):
    return {"points": [{"ts": 1790000000000 + i * 60000, "price": p}
                       for i, p in enumerate(points)], "error": None}


class HomeRedoBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app, self.client = make_client(self.tmp.name)
        # The price list is SOL only now (unit of account), at $10
        # from the feed's SOL tick; Gate is priced at $10 by the
        # live feed's stream tick, with a +2.5% 1h change from the
        # feed's own tick history (an hour-old tick, then a fresh
        # one), so a $10 buy holds exactly 1.0 GATE.
        self.prices_patch = mock.patch.object(
            routes, "_feed_sol_price_usd",
            return_value=10.0)
        self.prices_patch.start()
        self.price_patch = mock.patch.object(
            prices, "get_price", return_value=(10.0, "live", "test"))
        self.price_patch.start()
        self.mint_prices = {GATE: GATE_PRICE}
        self.mint_identities = {
            GATE: {"name": "Gate", "symbol": "GATE"}}
        self.mint_prices_patch = mock.patch.object(
            routes, "_chain_prices_for_mints",
            side_effect=lambda app, mints: {
                m: self.mint_prices[m] for m in mints
                if m in self.mint_prices})
        self.mint_prices_patch.start()
        feed = self.app.config["LIVE_FEED"]
        now = time.time()
        feed.ingest(GATE, GATE_PRICE / 1.025, "helius-stream",
                    now=now - 3600)
        feed.ingest(GATE, GATE_PRICE, "helius-stream", now=now)
        self.mint_id_patch = mock.patch.object(
            routes, "fetch_mint_identities",
            side_effect=lambda mints, http_get=None: {
                m: self.mint_identities[m] for m in mints
                if m in self.mint_identities})
        self.mint_id_patch.start()
        # Logo fetch on purchase / render must stay local: no live
        # RPC, Metaplex or DexScreener calls in these tests.
        self.meta_patch = mock.patch.object(
            routes, "ensure_coin_meta", return_value=None)
        self.meta_patch.start()
        self.hh_meta_patch = mock.patch.object(
            home_holdings_mod, "ensure_coin_meta", return_value=None)
        self.hh_meta_patch.start()
        self.hh_get_patch = mock.patch.object(
            home_holdings_mod, "_default_get",
            return_value={"pairs": []})
        self.hh_get_patch.start()
        home_holdings_mod.clear_image_cache()
        self.metaplex_patch = mock.patch.object(
            coin_meta_mod, "_from_metaplex", return_value=None)
        self.metaplex_patch.start()
        # Paper trades price from a Jupiter quote when one exists;
        # there is no route in tests, so refuse the quote instead
        # of hitting the live API.
        self.jup_buy_patch = mock.patch.object(
            jupiter_mod, "quote_buy_mint",
            side_effect=jupiter_mod.JupiterError("no route in tests"))
        self.jup_buy_patch.start()
        self.jup_sell_patch = mock.patch.object(
            jupiter_mod, "quote_sell_mint",
            side_effect=jupiter_mod.JupiterError("no route in tests"))
        self.jup_sell_patch.start()
        self.trenches_patch = mock.patch.object(
            routes, "fetch_trenches_scan",
            return_value={"candidates": [], "prices": {},
                          "source": "dexscreener", "as_of": "test",
                          "error": None})
        self.trenches_patch.start()
        routes._TRENCHES_CACHE.update(
            {"at": 0.0, "rows": None, "error": None})
        signup(self.client, "alice")
        self.db = self.app.config["DB"]
        self.user_id = self.db.execute(
            "SELECT id FROM users WHERE username = 'alice'"
        ).fetchone()["id"]
        self.pubkey = self.db.execute(
            "SELECT pubkey FROM wallets WHERE user_id = ?",
            (self.user_id,)).fetchone()["pubkey"]

    def tearDown(self):
        self.trenches_patch.stop()
        self.jup_sell_patch.stop()
        self.jup_buy_patch.stop()
        self.metaplex_patch.stop()
        self.hh_get_patch.stop()
        self.hh_meta_patch.stop()
        self.meta_patch.stop()
        self.mint_id_patch.stop()
        self.mint_prices_patch.stop()
        self.price_patch.stop()
        self.prices_patch.stop()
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

    def _buy_gate(self, usd="10"):
        # $10 at the mocked $10 Gate price buys exactly 1.0 GATE.
        return self.client.post(f"/coins/{GATE}/buy", data={
            "csrf_token": csrf(self.client, f"/coins/{GATE}"),
            "usd": usd, "bot_id": ""})

    def _drop_session_flag(self):
        """Simulate the session flag being lost (e.g. Phantom
        dropping the session cookie's mode flag) while the user
        stays signed in."""
        with self.client.session_transaction() as sess:
            sess.pop("mode_chosen", None)


class TestHomeHasNoX(HomeRedoBase):
    def test_homepage_has_no_back_button(self):
        html = self._html("/wallet")
        self.assertNotIn("data-go-back", html)
        self.assertNotIn('aria-label="Back">✕<', html)

    def test_bots_and_trenches_keep_back_button(self):
        # Going back makes sense on Trenches — only the home
        # screen loses the X, because there is nothing to go
        # back from. The Bots page lost its back button too in
        # the v2 remake (James, 2026-12-08: the whole in-page
        # header is dropped), so it has no data-go-back any more.
        self.assertNotIn("data-go-back", self._html("/bots"))
        self.assertIn("data-go-back", self._html("/trenches"))


class TestHoldingsHalfPanel(HomeRedoBase):
    def test_holdings_panel_fills_remaining_space(self):
        # Scrollable home (owner, 2026-11-12, supersedes the
        # compact build's internal scroll): the page scrolls, so
        # the holdings panel grows with the list, borderless, and
        # never scrolls internally.
        css = open("tradingbot/static/style.css").read()
        self.assertIn(
            ".holdings-panel { max-height: none; border: none; "
            "background: transparent; padding: 0; }", css)
        self.assertNotIn("flex: 0 1 50dvh", css)
        self.assertNotIn("max-height: 50dvh", css)

    def test_holdings_rows_are_normal_size_with_value_and_1h(self):
        self._choose_mode("paper")
        self._buy_gate()
        html = self._html("/wallet")
        self.assertIn("holdings-row", html)
        # Rebuild from scratch (2026-11-11): the HOLDINGS heading
        # is back — the photo has one — but no "All coins" link,
        # no holdings-summary line.
        self.assertIn("HOLDINGS", html)
        self.assertNotIn("All coins", html)
        self.assertNotIn("holdings-summary", html)
        self.assertIn("Gate", html)
        self.assertIn("(GATE)", html)
        # 1 GATE bought at the mocked $10 price: the 1% buy haircut
        # leaves 0.9901 GATE worth $9.90.
        self.assertIn("0.9901 GATE", html)
        self.assertIn("$9.90", html)
        # Normal-size rows now carry the 1-hour % (mocked +2.5%)
        # next to the amount + value.
        self.assertIn("holdings-1h", html)
        self.assertIn("+2.50%", html)
        self.assertIn("1h", html)
        # The old P&L / 24h columns still live on the coins page
        # and the coin detail page, not on the home rows.
        self.assertNotIn("coin-pnl", html)
        self.assertNotIn("coin-change", html)

    def test_home_still_shows_paper_balance(self):
        # The holdings-summary line ("Paper balance: $X CAD cash")
        # is gone (2026-11-11 compact): the paper cash is the
        # portfolio total in the balance box.
        self._choose_mode("paper")
        html = self._html("/wallet")
        self.assertIn("$100.00 USD", html)
        self.assertIn('data-live-cash="100.0"', html)
        self.assertIn("Demo trading (paper)", html)

    def test_home_has_send_and_receive(self):
        self._choose_mode("paper")
        html = self._html("/wallet")
        # Send opens the send popup now (2026-12-08, owner), not
        # the send page.
        self.assertIn('data-overlay-open="home-send-overlay"', html)
        self.assertIn('id="home-send-overlay"', html)
        self.assertIn('data-overlay-open="home-receive-overlay"', html)
        self.assertIn('id="home-receive-overlay"', html)
        self.assertIn(self.pubkey, html)
        self.assertIn(f'data-copy="{self.pubkey}"', html)

    def test_home_ui_enlarged_css(self):
        css = open("tradingbot/static/style.css").read()
        # Bigger portfolio total than the pre-redo size (34px
        # total), sized in dvh so it scales with a short phone.
        # The mascot logo is the brand — full size (118px),
        # never shrunk on Home (James, 2026-11-24): no
        # home-screen size override and no short-screen shrink.
        self.assertIn("clamp(32px, 5dvh, 44px)", css)
        self.assertIn(".fox-logo { width: 118px; height: 118px;", css)
        self.assertNotIn(".home-screen .fox-logo { width:", css)

    def test_fuel_row_has_jerrycan_button_not_wide_buy(self):
        # The Buy $GATE trigger in the fuel row is a jerry-can
        # icon button next to "trades left" (James, 2026-11-24),
        # not a wide button — it still opens the Buy $GATE popup.
        # Page 13 carries no fuel row any more (wallet concept,
        # 2026-11-29): the jerry-can button lives on the home page
        # only, and Page 13 shows fuel in the topbar chip instead.
        css = open("tradingbot/static/style.css").read()
        self.assertIn(".gate-fuel-btn {", css)
        html = open("tradingbot/templates/wallet.html").read()
        self.assertIn("gate-fuel-btn", html)
        self.assertIn("data-gate-buy-open", html)
        self.assertNotIn(">Buy $GATE</button>", html)
        details = open("tradingbot/templates/wallet_detail.html").read()
        self.assertNotIn("gate-fuel-btn", details)
        self.assertNotIn("data-gate-buy-open", details)


class TestCoinDetailActions(HomeRedoBase):
    def setUp(self):
        super().setUp()
        self._choose_mode("paper")
        self.chart_patch = mock.patch.object(
            routes, "fetch_market_chart",
            side_effect=lambda coin, days, feed=None, http_get=None: (
                fake_chart([80.0, 84.0, 86.0, 90.0, 88.0])))
        self.chart_patch.start()
        self.flow_patch = mock.patch.object(
            routes, "fetch_trade_flow",
            return_value={"buys": 120, "sells": 80,
                          "buys_pct": 60.0, "sells_pct": 40.0})
        self.flow_patch.start()
        self.addCleanup(self.chart_patch.stop)
        self.addCleanup(self.flow_patch.stop)
        # Real feed history for Gate (three ticks across three
        # 60-second candle buckets) so the detail page draws a
        # real candlestick chart and shows the line-view toggle.
        # Prices stay near the mocked $10 so the feed never rejects
        # the trenches price on render.
        feed = self.app.config["LIVE_FEED"]
        now = time.time()
        for i, price in enumerate([9.9, 10.1, 10.0]):
            feed.ingest(GATE, price, "test", now=now - 180 + i * 90)
        self._buy_gate()

    def test_four_action_buttons_each_open_their_own_window(self):
        html = self._html(f"/coins/{GATE}/detail")
        for overlay in ("coin-send-overlay", "coin-receive-overlay",
                        "coin-buy-overlay", "coin-sell-overlay"):
            self.assertIn(f'data-overlay-open="{overlay}"', html)
            self.assertIn(f'id="{overlay}"', html)
        # Buy / Sell reuse the existing coin endpoints.
        self.assertIn(f'action="/coins/{GATE}/buy"', html)
        self.assertIn(f'action="/coins/{GATE}/sell"', html)
        self.assertIn('name="sell_all"', html)
        # Send reuses the wallet send flow, with a way back to
        # this coin; Receive shows the app wallet address + copy.
        self.assertIn('action="/wallet/send"', html)
        self.assertIn(f'value="coin:{GATE}"', html)
        self.assertIn(self.pubkey, html)
        self.assertIn(f'data-copy="{self.pubkey}"', html)

    def test_live_chart_block_present(self):
        # The detail chart is a real candlestick chart (not a
        # every-second redraw): the live price readout still ticks
        # every second, but the chart re-renders at most once per
        # candle interval. Candles only now (coin detail remake,
        # James 2026-12-08) — the line view and its corner toggle
        # are gone, and the range is a dropdown inside the card.
        html = self._html(f"/coins/{GATE}/detail")
        self.assertIn('id="live-chart"', html)
        self.assertIn(f'data-tick-url="/api/coins/{GATE}/tick"', html)
        self.assertIn('id="live-price"', html)
        self.assertIn('id="live-updated"', html)
        self.assertNotIn('id="live-chart-svg"', html)
        self.assertNotIn("updating every second", html)
        self.assertNotIn('aria-label="Switch chart view"', html)
        self.assertNotIn('id="chart-view-toggle"', html)
        self.assertIn("data-chart-range-select", html)

    def test_coin_result_links_back_to_coin(self):
        resp = self.client.post(f"/coins/{GATE}/buy", data={
            "csrf_token": csrf(self.client, f"/coins/{GATE}"),
            "amount_sol": "1", "bot_id": ""})
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        self.assertIn("Back to coin", html)
        self.assertIn(f'href="/coins/{GATE}/detail"', html)

    def test_tick_endpoint_sol_is_not_a_coin(self):
        # SOL is the unit of account, never a listed coin: its tick
        # endpoint says so instead of returning a price.
        resp = self.client.get("/api/coins/SOL/tick")
        self.assertEqual(resp.status_code, 200)
        data = json.loads(resp.get_data(as_text=True))
        self.assertFalse(data["ok"])
        self.assertIsNone(data["price"])
        self.assertEqual(data["error"], "no data")

    def test_tick_endpoint_unknown_coin_says_so(self):
        resp = self.client.get("/api/coins/NOPE/tick")
        self.assertEqual(resp.status_code, 200)
        data = json.loads(resp.get_data(as_text=True))
        self.assertFalse(data["ok"])
        self.assertIsNone(data["price"])

    def test_tick_endpoint_mint_uses_live_feed(self):
        # The tick endpoint reads the live feed only now: seed the
        # feed's stream tick for the mint and it serves that price.
        self.app.config["LIVE_FEED"].ingest(
            MINT, 0.5, "helius-stream")
        resp = self.client.get(f"/api/coins/{MINT}/tick")
        self.assertEqual(resp.status_code, 200)
        data = json.loads(resp.get_data(as_text=True))
        self.assertTrue(data["ok"])
        self.assertEqual(data["price"], 0.5)
        self.assertEqual(data["source"], "helius-stream")

    def test_tick_endpoint_needs_login(self):
        self.client.get("/logout")
        resp = self.client.get(f"/api/coins/{MINT}/tick")
        self.assertEqual(resp.status_code, 302)
        self.assertIn("/login", resp.headers["Location"])

    def test_tick_js_is_served(self):
        resp = self.client.get("/static/coin_tick.js")
        self.assertEqual(resp.status_code, 200)
        js = resp.get_data(as_text=True)
        self.assertIn("setInterval(tick, 1000)", js)
        self.assertIn("visibilitychange", js)


class TestChooserRememberedInDb(HomeRedoBase):
    def test_chooser_shows_once_after_signup(self):
        html = self._html("/wallet")
        self.assertIn("How do you want to trade?", html)

    def test_chooser_stays_away_when_session_flag_is_dropped(self):
        self._choose_mode("paper")
        self.assertNotIn("How do you want to trade?",
                         self._html("/wallet"))
        # The database remembers the answer now.
        row = self.db.execute(
            "SELECT mode_chosen_at FROM users WHERE id = ?",
            (self.user_id,)).fetchone()
        self.assertTrue(row["mode_chosen_at"])
        # Drop the session flag: the chooser must NOT come back.
        self._drop_session_flag()
        self.assertNotIn("How do you want to trade?",
                         self._html("/wallet"))

    def test_chooser_shows_again_after_next_signin(self):
        self._choose_mode("paper")
        self._drop_session_flag()
        self.assertNotIn("How do you want to trade?",
                         self._html("/wallet"))
        self.client.get("/logout")
        login(self.client, "alice")
        self.assertIn("How do you want to trade?",
                      self._html("/wallet"))

    def test_hud_mode_switch_also_marks_chosen(self):
        # The chooser is the mode-setting route now (the /mode
        # switch is gone): choosing a mode marks it chosen.
        resp = self.client.post("/choose-mode", data={
            "csrf_token": csrf(self.client, "/wallet"),
            "mode": "devnet"})
        self.assertEqual(resp.status_code, 302)
        self._drop_session_flag()
        self.assertNotIn("How do you want to trade?",
                         self._html("/wallet"))

    def test_never_answered_chooser_still_shows(self):
        # A user who never answered still gets the chooser, even
        # with no session flag at all.
        self._drop_session_flag()
        self.assertIn("How do you want to trade?",
                      self._html("/wallet"))


class TestSendReturnToCoin(HomeRedoBase):
    def _create_intent(self, return_to):
        resp = self.client.post("/wallet/send", data={
            "csrf_token": csrf(self.client, "/wallet/send"),
            "destination": DEST, "amount": "0.01", "token": "SOL",
            "return_to": return_to})
        self.assertEqual(resp.status_code, 302)
        return resp.headers["Location"]

    def test_send_carries_coin_return_to_confirm_page(self):
        location = self._create_intent(f"coin:{GATE}")
        self.assertIn("/wallet/send/", location)
        self.assertIn(f"return_to=coin:{GATE}", location)
        html = self._html(location)
        self.assertIn("Back to coin", html)
        self.assertIn(f'href="/coins/{GATE}/detail"', html)

    def test_send_return_to_coins_still_works(self):
        location = self._create_intent("coins")
        self.assertIn("return_to=coins", location)
        html = self._html(location)
        self.assertIn("Back to coins", html)
        self.assertIn('href="/dashboard"', html)

    def test_send_return_to_garbage_falls_back_to_wallet(self):
        location = self._create_intent("coin:NOPE")
        self.assertNotIn("return_to=", location)
        html = self._html(location)
        self.assertNotIn("Back to coin", html)
        self.assertIn("Cancel", html)
