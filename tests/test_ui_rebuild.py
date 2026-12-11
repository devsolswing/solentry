"""Fox-layout UI rebuild: login first, home, bots, trenches pages.

Rules under test:
- / is not a landing page: logged-out users are sent to /login,
  logged-in users to /wallet.
- The home page (wallet) is the fox layout: fox logo, TOTAL
  PORTFOLIO VALUE, 24h change, chart range selector, BUY / SELL
  buttons that open the buy/sell flow, HOLDINGS list (coins held
  only; the page scrolls, owner 2026-11-12), a Trenches card, a
  Logs button, and a four-button bottom nav (Home / Bots /
  Wallet / Settings) with the mode switch in the topbar.
- The bots page is the fox layout: SOL balance + USD with an eye
  (hide/show), fox logo, + create, - delete (server-rendered
  confirm, never a native confirm()), Edit Bot, an Active Bots
  carousel with < > arrows, and bot cards showing real fields only
  (name, silent status, id, created date, strategy, buy size, stop
  loss) — no per-bot 24H PNL, which the app cannot compute.
- The trenches page is a NEW page with its own black/gold theme and
  the fox-gold logo; it lists the top 10 by 1h gain, each row opening
  the same Buy / Sell / Sell all popup.
- Every page but home fits one screen: home scrolls (owner,
  2026-11-12); the other pages never scroll, lists scroll only
  inside fixed-height panels.
No SOL moves in these tests; real execution is a recording mock.
"""

import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

import tradingbot.prices as prices
import tradingbot.routes as routes
from helpers import csrf, make_client, signup
from tradingbot.solana import generate_keypair

# Gate (the devnet pump.fun coin): the mint the UI tests buy and
# hold, priced at $0.01 with a +2.50% 1h change from the live
# feed's own tick history.
GATE_MINT = "Eu4u5JxX3YvgxWRoB5eWBtor8E79Cru2Y96Nh61v8uLE"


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


def fake_trenches(mint):
    return {"candidates": [{
        "mint": mint, "symbol": "MOON", "name": "Moon Coin",
        "price_usd": 0.00123, "change_1h_pct": 12.5,
        "change_5m_pct": 4.0, "change_24h_pct": 30.0,
        "liquidity_usd": 50000, "market_cap_usd": 120000,
        "dex_id": "pumpfun", "pair_address": "pair1",
        "pair_created_at": 1790000000000}],
        "prices": {}, "source": "dexscreener", "as_of": "test",
        "error": None}


class UiBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app, self.client = make_client(self.tmp.name)
        self.rpc_patch = mock.patch.object(routes, "SolanaRpcClient", FakeRpc)
        self.rpc_patch.start()
        FakeRpc.instances.clear()
        FakeRpc.balance_lamports = 0
        self.prices_patch = mock.patch.object(
            routes, "_feed_sol_price_usd",
            return_value=10.0)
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
        # The live feed prices the Gate mint (stream tick, +2.5%
        # 1h from an hour-old tick); the batched Helius chain read
        # is the pull twin. Coin_meta is mocked out so no test ever
        # hits live RPC/DexScreener.
        self.mint_prices_patch = mock.patch.object(
            routes, "_chain_prices_for_mints",
            return_value={GATE_MINT: 0.01})
        self.mint_prices_patch.start()
        feed = self.app.config["LIVE_FEED"]
        now = time.time()
        feed.ingest(GATE_MINT, 0.01 / 1.025, "helius-stream",
                    now=now - 3600)
        feed.ingest(GATE_MINT, 0.01, "helius-stream", now=now)
        self.mint_idents_patch = mock.patch.object(
            routes, "fetch_mint_identities",
            return_value={GATE_MINT: {"name": "Gate",
                                      "symbol": "GATE"}})
        self.mint_idents_patch.start()
        self.coin_meta_patch = mock.patch.object(
            routes, "ensure_coin_meta", return_value=None)
        self.coin_meta_patch.start()
        routes._TRENCHES_CACHE.update(
            {"at": 0.0, "rows": None, "error": None})
        signup(self.client, "alice")
        self.db = self.app.config["DB"]
        self.user_id = self.db.execute(
            "SELECT id FROM users WHERE username = 'alice'"
        ).fetchone()["id"]

    def tearDown(self):
        self.coin_meta_patch.stop()
        self.mint_idents_patch.stop()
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

    def _buy_mint(self, usd="10"):
        # A real paper buy of the Gate mint: $10 at the mocked
        # $0.01 feed price buys 1000 GATE. SOL is not a buyable
        # coin any more (no SOL detail page, no SOL buy route).
        return self.client.post(f"/coins/{GATE_MINT}/buy", data={
            "csrf_token": csrf(self.client, "/wallet"),
            "usd": usd, "bot_id": ""})

    def _create_bot(self, name="Luna", strategy="bold"):
        resp = self.client.post("/bots/create", data={
            "csrf_token": csrf(self.client, "/bots/create"),
            "name": name, "strategy": strategy, "coins": "SOL, BTC",
            "buy_size_pct": "25", "stop_loss_pct": "5"})
        self.assertEqual(resp.status_code, 200)
        return self.db.execute(
            "SELECT * FROM bots WHERE name = ?", (name,)).fetchone()


class TestLandingPageGone(UiBase):
    """The old landing page is deleted entirely, not bypassed.

    James's 2026-11-09 screenshot showed it live: "Trade with a bot.
    Your call." with Paper Trading / Real SOL Trading cards, an
    "Open your wallet" button, and the old five-tab nav. It is ugly
    and unnecessary — the URL goes straight to the login screen.
    No part of that page survives: no template, no route rendering
    it, none of its copy anywhere in the app.
    """
    LANDING_COPY = ("Trade with a bot", "Your call.",
                    "Paper Trading", "Real SOL Trading",
                    "Open your wallet")

    def test_root_goes_straight_to_login_logged_out(self):
        self.client.get("/logout")
        resp = self.client.get("/", follow_redirects=True)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.request.path, "/login")
        html = resp.get_data(as_text=True)
        for phrase in self.LANDING_COPY:
            self.assertNotIn(phrase, html)
        # The login screen is the first screen — no bottom nav on it.
        self.assertNotIn("hud-item", html)

    def test_root_goes_straight_to_wallet_logged_in(self):
        resp = self.client.get("/", follow_redirects=True)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.request.path, "/wallet")
        html = resp.get_data(as_text=True)
        for phrase in self.LANDING_COPY:
            self.assertNotIn(phrase, html)

    def test_no_landing_template_left(self):
        import os
        self.assertFalse(
            os.path.exists("tradingbot/templates/index.html"),
            "index.html must be deleted, not left on disk")

    def test_no_landing_copy_anywhere_in_templates(self):
        import glob
        for path in glob.glob("tradingbot/templates/*.html"):
            with open(path, encoding="utf-8") as fh:
                html = fh.read()
            for phrase in self.LANDING_COPY:
                self.assertNotIn(phrase, html, f"{path} still has it")


class TestIndexRedirect(UiBase):
    def test_logged_out_root_goes_to_login(self):
        self.client.get("/logout")
        resp = self.client.get("/", follow_redirects=False)
        self.assertEqual(resp.status_code, 302)
        self.assertIn("/login", resp.headers["Location"])

    def test_logged_in_root_goes_to_wallet(self):
        resp = self.client.get("/", follow_redirects=False)
        self.assertEqual(resp.status_code, 302)
        self.assertIn("/wallet", resp.headers["Location"])

    def test_logout_goes_to_login(self):
        resp = self.client.get("/logout", follow_redirects=False)
        self.assertEqual(resp.status_code, 302)
        self.assertIn("/login", resp.headers["Location"])

    def test_login_page_keeps_passkey_forgot_and_donate(self):
        self.client.get("/logout")
        html = self._html("/login")
        self.assertIn("passkey-login-btn", html)
        self.assertIn("Forgot password?", html)
        self.assertIn("donate-connect", html)
        # The dropdowns from the screenshot stay removed.
        self.assertNotIn("Select Token", html)
        self.assertNotIn("Select Network", html)


class TestHomePage(UiBase):
    def test_home_has_fox_layout(self):
        self._choose_mode("paper")
        html = self._html("/wallet")
        self.assertIn("TOTAL PORTFOLIO VALUE", html)
        self.assertIn("fox-logo", html)
        # The home fox is the static file now (byte-identical to the
        # base64 blob it replaced) — no embedded image on the page.
        self.assertIn("fox-red-480.jpg", html)
        self.assertNotIn("data:image/jpeg;base64,", html)
        self.assertIn("SolEntry fox logo", html)
        # The HOLDINGS heading is back (rebuild from scratch,
        # 2026-11-11 — the photo has one) and no "Paper balance"
        # summary line any more: the list follows the balance box
        # with only the heading between them, and the paper cash is
        # the portfolio total in the balance box.
        self.assertIn("HOLDINGS", html)
        self.assertIn("holdings-panel", html)
        self.assertIn("Support ID", html)
        self.assertIn("$100.00 CAD", html)
        self.assertIn('data-live-cash="100.0"', html)
        self.assertIn("Trenches", html)
        self.assertIn('href="/trenches"', html)
        self.assertIn("Logs", html)
        # The Logs button opens the dedicated Logs page (Page 11),
        # not the old dashboard activity anchor.
        self.assertIn('href="/logs"', html)

    def test_home_buy_sell_buttons_open_quick_trade(self):
        self._choose_mode("paper")
        html = self._html("/wallet")
        self.assertIn("BUY", html)
        self.assertIn("SELL", html)
        self.assertIn("data-quick-trade-open", html)
        self.assertIn('data-trade="buy"', html)
        self.assertIn('data-trade="sell"', html)
        self.assertIn('id="quick-trade-overlay"', html)

    def test_home_nav_is_five_buttons(self):
        # Five bottom buttons (James 2026-12-10): Home, Bots,
        # Markets (/markets), Wallet, Settings — in that order.
        self._choose_mode("paper")
        html = self._html("/wallet")
        self.assertEqual(html.count("hud-item"), 5)
        for href, label in (("/wallet", "Home"), ("/bots", "Bots"),
                            ("/markets", "Markets"),
                            ("/wallet/details", "Wallet"),
                            ("/settings", "Settings")):
            self.assertIn(f'href="{href}"', html, href)
            self.assertIn(f">{label}</span>", html, label)
        # The old five-tab labels are gone from the NAV (the page
        # picker lists "Coins" as a page name — that is not a tab).
        nav = html.split('<nav class="hud"')[1].split("</nav>")[0]
        self.assertNotIn("Coins</a>", nav)
        self.assertNotIn("P&amp;L</a>", nav)
        # No mode switch anywhere now (mode is locked at sign-in):
        # the topbar shows the fuel chip instead of a switch form.
        self.assertNotIn('action="/mode"', html)
        # The fuel indicator on home is the Solana holdings card
        # now (2026-12-05, owner): the trades-left count lives in
        # the topbar chip on other pages, and paper mode shows
        # "free ~ ∞" there — not on home.
        self.assertIn('class="sol-card"', html)
        self.assertNotIn("gate-top-count", html)
        self.assertNotIn("free ~ ∞", html)

    def test_bottom_nav_uses_svg_icons(self):
        # The bottom nav uses clean inline SVG icons (house, robot,
        # chart, wallet, gear) — no emoji — gold for the active
        # item, grey for the others. Same 5 items, labels,
        # destinations (Markets added James 2026-12-10).
        self._choose_mode("paper")
        html = self._html("/wallet")
        nav = html.split('<nav class="hud"')[1].split("</nav>")[0]
        self.assertEqual(nav.count("<svg"), 5)
        for emoji in ("⌂", "🤖", "💰", "⚙️"):
            self.assertNotIn(emoji, nav)
        for label in ("Home", "Bots", "Markets", "Wallet", "Settings"):
            self.assertIn(f">{label}</span>", nav)
        self.assertIn('stroke="currentColor"', nav)
        css = open("tradingbot/static/style.css").read()
        self.assertIn(".hud-ico svg", css)
        self.assertIn("width: 26px", css)
        # Active item is gold, inactive items are grey.
        self.assertIn(".hud-item.active { color: #ffd700;", css)
        self.assertIn(".hud-item { display: flex; flex-direction: column; align-items: center; gap: 1px; color: #b9a99a;", css)

    def test_home_nav_links_all_resolve(self):
        self._choose_mode("paper")
        for path in ("/wallet", "/bots", "/wallet/details", "/settings",
                     "/logs", "/dashboard", "/trenches"):
            resp = self.client.get(path)
            self.assertEqual(resp.status_code, 200, path)

    def test_home_is_scrollable(self):
        # Page 3 scrolls (owner, 2026-11-12): the one-screen fit
        # is gone — no fit-screen shell on home, the wrap scrolls,
        # and the holdings panel never scrolls internally. The
        # fit-screen shell still exists for the other pages
        # (Bots, Wallet details, Trenches).
        self._choose_mode("paper")
        html = self._html("/wallet")
        self.assertNotIn("fit-screen", html)
        css = open("tradingbot/static/style.css").read()
        self.assertIn("body.app-shell.fit-screen .wrap", css)
        self.assertIn(
            "body.app-shell .wrap { flex: 1 1 auto; "
            "overflow-y: auto;", css)
        self.assertIn(
            ".holdings-panel { max-height: none; border: none; "
            "background: transparent; padding: 0; }", css)

    def test_home_chart_is_back_with_duration_options(self):
        # Candlestick build (2026-11-10, supersedes the home lift's
        # "chart moved off home"): the user ordered a chart back in
        # the home balance area, as a candlestick chart with duration
        # options. The old portfolio-chart / chart-ranges classes
        # stay gone; the full chart lives on the home page itself.
        # The old "Full chart ›" link to the P&L page is gone with
        # that page (Logs build, 2026-11-10) — never a dead link.
        self._choose_mode("paper")
        html = self._html("/wallet?range=1h")
        self.assertIn('href="/wallet?range=1h"', html)
        self.assertIn('id="home-chart"', html)
        self.assertIn("home-chart-durations", html)
        self.assertNotIn("chart-ranges", html)
        self.assertNotIn("portfolio-chart", html)
        self.assertNotIn("Full chart ›", html)
        self.assertNotIn('href="/pnl"', html)

    def test_home_24h_change_dash_without_snapshots(self):
        self._choose_mode("paper")
        html = self._html("/wallet")
        self.assertIn("change-24h", html)
        # No recorded snapshots yet: no invented change. The compact
        # home chart says there is not enough history yet instead of
        # drawing a chart; the full chart lives on the home page.
        self.assertIn("—", html)
        self.assertNotIn("No chart data yet", html)

    def test_home_24h_change_from_snapshot(self):
        self._choose_mode("paper")
        stamp = (datetime.now(timezone.utc)
                 - timedelta(hours=23)).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.db.execute(
            "INSERT INTO portfolio_snapshots (user_id, cash_usd, "
            "holdings_value_usd, total_value_usd, real_sol, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (self.user_id, 40.0, 0.0, 40.0, None, stamp))
        self.db.commit()
        html = self._html("/wallet")
        # Paper total is $100 CAD; the snapshot 23h ago was $40.
        self.assertIn("+$60.00", html)
        self.assertIn("(+150.00%)", html)

    def test_home_holdings_rows_link_to_detail(self):
        # Home lift: holdings rows are normal-size coin buttons
        # (name + ticker, amount held, value, 1h %) — the 24h % and
        # P&L columns live on the coins page and the coin detail
        # page now.
        self._choose_mode("paper")
        self._buy_mint()
        html = self._html("/wallet")
        # The HOLDINGS heading is back (rebuild from scratch,
        # 2026-11-11 — the photo has one).
        self.assertIn("HOLDINGS", html)
        self.assertIn("Gate", html)
        self.assertIn("(GATE)", html)
        self.assertIn("holdings-row", html)
        # $10 at the mocked $0.01 feed price buys 990.099 GATE
        # (1% buy haircut), worth $9.90.
        self.assertIn("990.0990 GATE", html)
        self.assertIn("$9.90", html)
        self.assertNotIn("coin-pnl", html)
        self.assertNotIn("coin-change", html)
        self.assertIn(f"/coins/{GATE_MINT}/detail", html)


class TestBotsPage(UiBase):
    def test_bots_page_fox_layout(self):
        self._choose_mode("paper")
        bot = self._create_bot()
        html = self._html("/bots")
        # The balance line (with its eye toggle) was DROPPED in
        # the v2 remake (James, 2026-12-08) — no SOL balance,
        # no USD, no eye on Page 6 any more.
        self.assertNotIn("data-balance", html)
        self.assertNotIn("data-eye-toggle", html)
        self.assertIn("fox-logo", html)
        # The logo is the realistic gold fox from the static file —
        # the old flat gold fox was an embedded base64 blob, deleted.
        self.assertIn("fox-gold-480.jpg", html)
        self.assertNotIn("data:image/jpeg;base64,", html)
        self.assertIn('href="/bots/create"', html)
        self.assertIn(f'href="/bots/{bot["id"]}/delete/confirm"', html)
        self.assertIn(f'href="/bots/{bot["id"]}/edit"', html)
        self.assertIn("Edit Bot", html)
        self.assertIn("bot-carousel", html)
        # The < and > arrow buttons were REMOVED (owner,
        # 2026-11-26) — the strip scrolls sideways by touch.
        self.assertNotIn("data-carousel-prev", html)
        self.assertNotIn("data-carousel-next", html)
        css = open("tradingbot/static/style.css").read()
        self.assertRegex(css, r"\.bot-carousel\s*\{[^}]*overflow-x:\s*auto")
        self.assertIn("Active Bots • 1", html)
        # The card shows real fields only.
        self.assertIn("Luna", html)
        self.assertIn(f"ID: {bot['id']}", html)
        self.assertIn("Created:", html)
        # Strategy is no longer picked on the form (builderBot builds
        # bots now): every bot created through the form is "balanced".
        self.assertIn("balanced", html)
        self.assertIn("Buy 25.0%", html)
        self.assertIn("Stop 5.0%", html)
        # Per-bot 24h P&L (concept v5, 2026-12-01): the app CAN
        # compute it now — realized P&L from the trade ledger,
        # in SOL (see test_bots_page6_v5.py). A bot with no closed
        # trades in 24h shows "—".
        self.assertIn("PnL (24h)", html)
        self.assertIn("W/L Ratio", html)
        self.assertIn("Total Trades", html)
        # Card taps through to the bot detail page.
        self.assertIn(f'href="/bots/{bot["id"]}"', html)
        # The lower scrolling section is gone (Page 6 rebuild): no
        # Trenches card/link in the page body any more — the
        # Trenches page is still reachable from home (and stays in
        # the topbar page picker, which lists every page).
        self.assertNotIn("trenches-link", html)
        self.assertIn("Logs", html)

    def test_bots_page_no_bots_state(self):
        self._choose_mode("paper")
        html = self._html("/bots")
        self.assertIn("No bots yet", html)
        self.assertIn("Active Bots • 0", html)
        # + still creates; - and Edit are disabled, never dead links.
        self.assertIn('href="/bots/create"', html)
        self.assertIn("disabled", html)

    def test_bots_delete_goes_to_server_confirm_page(self):
        self._choose_mode("paper")
        bot = self._create_bot()
        html = self._html(f"/bots/{bot['id']}/delete/confirm")
        self.assertIn("Delete", html)
        self.assertIn("Luna", html)

    def test_bots_page_is_one_screen(self):
        self._choose_mode("paper")
        html = self._html("/bots")
        self.assertIn("fit-screen", html)
        css = open("tradingbot/static/style.css").read()
        self.assertIn(".bot-carousel", css)
        # The Page 13 scroll panel is gone (removed 2026-11-29 by
        # the owner's order) — the balance window took its place.
        self.assertNotIn(".page-scroll-panel", css)
        self.assertIn(".wallet-balance", css)


class TestTrenchesPage(UiBase):
    def test_trenches_page_black_gold_theme(self):
        self._choose_mode("paper")
        html = self._html("/trenches")
        self.assertIn("trenches-theme", html)
        self.assertIn("fox-logo", html)
        # The logo is the realistic gold fox from the static file —
        # the old flat gold fox was an embedded base64 blob, deleted.
        self.assertIn("fox-gold-480.jpg", html)
        self.assertNotIn("data:image/jpeg;base64,", html)
        self.assertIn("Trenches", html)
        self.assertIn("Back home", html)
        self.assertIn("No trenches tokens right now.", html)
        css = open("tradingbot/static/style.css").read()
        self.assertIn("body.trenches-theme", css)

    def test_trenches_page_lists_top10_with_price_and_1h_gain(self):
        mint = generate_keypair()[1]
        self.trenches_patch.stop()
        self.trenches_patch = mock.patch.object(
            routes, "fetch_trenches_scan",
            return_value=fake_trenches(mint))
        self.trenches_patch.start()
        self._reset_trenches_cache()
        # Trenches rows are repriced onto the single source: the
        # row only lists when the live feed prices the mint, and
        # its 1h gain comes from the feed's own tick history — so
        # seed both (an hour-old tick, then the fresh $0.00123
        # tick: +12.5% over the hour).
        feed = self.app.config["LIVE_FEED"]
        now = time.time()
        feed.ingest(mint, 0.00123 / 1.125, "helius-stream",
                    now=now - 3600)
        feed.ingest(mint, 0.00123, "helius-stream", now=now)
        html = self._html("/trenches")
        self.assertIn("Moon Coin", html)
        self.assertIn("MOON", html)
        self.assertIn("$0.0012", html)
        self.assertIn("+12.5% 1h", html)
        self.assertIn(f"/coins/{mint}", html)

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

    def test_trenches_reachable_from_home(self):
        self._choose_mode("paper")
        self.assertIn('href="/trenches"', self._html("/wallet"))
        # The Bots page no longer links Trenches (Page 6 rebuild
        # removed its lower scrolling section).


class TestWalletDetails(UiBase):
    def test_details_paper_shows_paper_balance_no_header(self):
        # Page 13 concept (2026-11-29): the Dogewifhat door-art
        # hero is gone. The big header (gold cigar fox beside the
        # red "Still on the $GATE?" motto) was deleted 2026-11-30
        # by the owner's order — the small fox beside the SOL
        # balance is the only logo, and it only renders in Real
        # mode, so paper mode has no fox and no motto at all.
        # Paper mode still shows only the paper balance. The 🇨🇦
        # flag went with the old "Your wallet" title; it stays on
        # the home page.
        self._choose_mode("paper")
        html = self._html("/wallet/details")
        self.assertIn("Paper balance", html)
        self.assertNotIn("fox-gold-480.jpg", html)
        self.assertNotIn("Still on the $GATE?", html)
        self.assertNotIn("wallet-concept-header", html)
        self.assertNotIn("data:image/jpeg;base64,", html)
        self.assertNotIn("Dogewifhat walking through a door", html)
        self.assertNotIn("Send history", html)

    def test_details_real_links_deposit_and_history_pages(self):
        # The pump.fun-only rebuild deleted platforms entirely:
        # one wallet (the per-user app wallet) is the pump.fun
        # wallet, so there is no "Platform wallets" section any
        # more. Deposit and Send history moved to their own pages
        # 2026-11-30 by the owner's order (the wallet page lists
        # only the option rows now) — the Send history row links
        # to its page, and the deposit row opens the Receive
        # popup instead (2026-12-08, owner), so no Deposit or
        # Send history card sits on this page. The
        # Pump.fun trading wallet ROW was removed 2026-11-29 by
        # the owner's order (a duplicate of Import): it is gone
        # from the list and its page is gone too.
        self._choose_mode("devnet")
        html = self._html("/wallet/details")
        self.assertIn("Wallet address for deposit", html)
        self.assertIn(
            'data-overlay-open="wallet-receive-overlay"', html)
        self.assertNotIn('href="/wallet/deposit"', html)
        self.assertIn("Send history", html)
        self.assertIn('href="/wallet/send-history"', html)
        self.assertNotIn('id="deposit"', html)
        self.assertNotIn('id="send-history"', html)
        self.assertNotIn("Platform wallets", html)
        self.assertNotIn("/platforms/", html)
        self.assertNotIn("Pump.fun trading wallet", html)
        self.assertNotIn("/wallet/pumpfun", html)

    def test_home_keeps_flag_but_not_wallet_sections(self):
        self._choose_mode("devnet")
        html = self._html("/wallet")
        self.assertIn("🇨🇦", html)
        self.assertNotIn("Send history", html)
        self.assertNotIn("Platform wallets", html)

    def test_details_same_theme_as_home_compact(self):
        # Wallet page redesign (owner, 2026-11-24 ~17:25 MST):
        # same black/gold theme as the new home page. Clean gold
        # headings (no emoji), wallet-page scope. Page 13 concept
        # (2026-11-29) replaced the old header: no "Your wallet"
        # title, no Dogewifhat door art, no fuel row, no mode
        # banner. The big header itself (fox + motto) was deleted
        # 2026-11-30 by the owner's order — the small fox beside
        # the SOL balance is the only logo, and it renders in Real
        # mode only; the balance window sits above the five-row
        # options list. The topbar stays on this page (the
        # mini-logo deletion was home-only).
        for mode in ("paper", "devnet"):
            self._choose_mode(mode)
            html = self._html("/wallet/details")
            self.assertIn("wallet-page", html)
            self.assertNotIn("Still on the $GATE?", html)
            self.assertIn('class="topbar"', html)
            self.assertIn('class="brand"', html)
            self.assertNotIn("Dogewifhat walking through a door", html)
            self.assertNotIn("gate-top-row", html)
            self.assertNotIn("mode-banner", html)
            self.assertNotIn("Your wallet", html)
            if mode == "devnet":
                # The balance fox is the only logo; the five-row
                # list is Real-only.
                self.assertIn("fox-gold-480.jpg", html)
                self.assertIn("wallet-option-list", html)
            else:
                # Paper shows the paper balance card and nothing
                # else — no fox, no rows.
                self.assertNotIn("fox-gold-480.jpg", html)
                self.assertIn("Paper balance", html)
                self.assertNotIn("wallet-option-list", html)
            for emoji in ("💰", "📄", "🫧", "⬆", "↩", "♻"):
                self.assertNotIn(emoji, html)
        css = open("tradingbot/static/style.css").read()
        for token in (".wallet-page .card {",
                      ".wallet-page .card h2 {",
                      ".wallet-page .wallet-title {"):
            self.assertIn(token, css, f"missing {token} in CSS")


class TestQuickTradeShared(UiBase):
    def test_quick_trade_overlay_on_home_and_dashboard(self):
        self._choose_mode("paper")
        for path in ("/wallet", "/dashboard"):
            html = self._html(path)
            self.assertIn('id="quick-trade-overlay"', html, path)
            self.assertIn("Buy or Sell Coin", html, path)

    def test_quick_trade_js_served(self):
        for path in ("/static/quick_trade.js", "/static/ui.js"):
            resp = self.client.get(path)
            self.assertEqual(resp.status_code, 200, path)
        qt = self.client.get("/static/quick_trade.js").get_data(as_text=True)
        self.assertIn("quick-trade-overlay", qt)
        ui = self.client.get("/static/ui.js").get_data(as_text=True)
        self.assertIn("data-eye-toggle", ui)
        # The carousel arrow handlers are gone (owner, 2026-11-26)
        # — the strip scrolls by touch; ui.js only keeps the card
        # sync that retargets Edit/Delete to the card in view.
        self.assertIn("data-carousel", ui)
        self.assertNotIn("data-carousel-prev", ui)
        self.assertNotIn("data-carousel-next", ui)
        self.assertIn("data-go-back", ui)


if __name__ == "__main__":
    unittest.main()
