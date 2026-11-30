"""Page 13 wallet concept (2026-11-29, owner): the wallet options
list on /wallet/details — big fox + "Still on the $GATE?" header,
five rounded rows, every row landing on a real page. Nothing
listed is a dead end. Import was removed 2026-11-29 by the
owner's order (no multi-wallet import), ALL wallets the same day
the same way, and the Pump.fun trading wallet row the same day
too (a duplicate of Import, per the owner) — no Import row, no
ALL wallets row, no Pump.fun row, and no /wallet/import,
/wallet/all or /wallet/pumpfun page. The linked_wallets table
stays in the DB, unused now (no table-drop migration). Paper mode
is unchanged.
"""

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

import tradingbot.routes as routes
from helpers import csrf, make_client, signup
from tradingbot import candles as candles_mod
from tradingbot import pnl as pnl_mod
from tradingbot.solana import TOKEN_PROGRAM

_FMT = "%Y-%m-%dT%H:%M:%SZ"

MINT = "Grad1111111111111111111111111111111111111111"
OTHER_MINT = "Othr1111111111111111111111111111111111111111"


class FakeRpc:
    def __init__(self, url, http_post=None, timeout=20):
        self.url = url

    def get_balance_lamports(self, pubkey):
        return 10_000_000_000

    def get_latest_blockhash(self):
        return "11111111111111111111111111111111"

    def get_account_info(self, pubkey):
        if pubkey in (MINT, OTHER_MINT):
            return {"owner": TOKEN_PROGRAM, "data": bytes(82),
                    "lamports": 0, "executable": False}
        return None

    def get_token_account(self, pubkey):
        return {"amount": 10_000_000, "decimals": 6}

    def get_token_account_balance(self, pubkey):
        return 10_000_000

    def get_minimum_balance_for_rent_exemption(self, size):
        return 1_488_440

    def _call(self, method, params):
        # No token accounts on the wallet: the reclaim preview
        # renders "nothing to reclaim right now".
        return {"value": []}


class Page13Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app, self.client = make_client(self.tmp.name)
        self.rpc_patch = mock.patch.object(
            routes, "rpc_client_for_url",
            lambda cfg, url: FakeRpc(url))
        self.rpc_patch.start()
        self.prices_patch = mock.patch.object(
            routes, "_feed_sol_price_usd", return_value=100.0)
        self.prices_patch.start()
        self.mint_prices_patch = mock.patch.object(
            routes, "_chain_prices_for_mints",
            return_value={MINT: 0.002, OTHER_MINT: 0.001})
        self.mint_prices_patch.start()
        self.identities_patch = mock.patch.object(
            routes, "fetch_mint_identities", return_value={})
        self.identities_patch.start()
        self.meta_patch = mock.patch.object(
            routes, "ensure_coin_meta", return_value=None)
        self.meta_patch.start()
        self.enrich_patch = mock.patch.object(
            routes, "enrich_row",
            side_effect=lambda row, **kw: row)
        self.enrich_patch.start()
        signup(self.client, "alice")
        self.db = self.app.config["DB"]
        self.user_id = self.db.execute(
            "SELECT id FROM users WHERE username = 'alice'"
        ).fetchone()["id"]
        resp = self.client.post("/choose-mode", data={
            "csrf_token": csrf(self.client, "/wallet"), "mode": "paper"})
        self.assertEqual(resp.status_code, 302)
        self.wallet_pubkey = self.db.execute(
            "SELECT pubkey FROM wallets WHERE user_id = ?",
            (self.user_id,)).fetchone()["pubkey"]

    def tearDown(self):
        self.enrich_patch.stop()
        self.meta_patch.stop()
        self.identities_patch.stop()
        self.mint_prices_patch.stop()
        self.prices_patch.stop()
        self.rpc_patch.stop()
        self.tmp.cleanup()

    def _real_mode(self):
        resp = self.client.post("/choose-mode", data={
            "csrf_token": csrf(self.client, "/wallet"), "mode": "devnet"})
        self.assertEqual(resp.status_code, 302)

    def _html(self, path):
        resp = self.client.get(path)
        self.assertEqual(resp.status_code, 200, path)
        return resp.get_data(as_text=True)


class TestPage13Concept(Page13Base):
    ROWS = [
        "Wallet address for deposit",
        "Reclaim rent",
        "Export wallet",
        "Private key",
        "Send history",
    ]

    def test_all_five_rows_present_with_real_links(self):
        self._real_mode()
        html = self._html("/wallet/details")
        for row in self.ROWS:
            self.assertIn(row, html, row)
        self.assertNotIn("Import wallet", html)
        self.assertNotIn("ALL wallets", html)
        self.assertNotIn("Pump.fun trading wallet", html)
        self.assertNotIn('href="/wallet/import"', html)
        self.assertNotIn('href="/wallet/all"', html)
        self.assertNotIn('href="/wallet/pumpfun"', html)
        self.assertIn('href="#deposit"', html)
        self.assertIn('href="/wallet/reclaim"', html)
        self.assertIn('href="/settings#wallet-backup"', html)
        self.assertIn('href="#send-history"', html)
        self.assertIn('id="deposit"', html)
        self.assertIn('id="send-history"', html)
        # Concept header: gold cigar fox + motto, no yellow bar.
        self.assertIn("fox-gold-480.jpg", html)
        self.assertIn("Still on the $GATE?", html)

    def test_no_dead_ends_on_the_page(self):
        self._real_mode()
        html = self._html("/wallet/details")
        self.assertNotIn("Logout", html)
        self.assertNotIn("Password reset", html)
        self.assertNotIn("Withdraw", html)
        # The options list itself carries no Send row: the only
        # /wallet/send on the page is the app-wide page picker in
        # the topbar (Page 14 — Send), which is not part of this
        # page's list, so scope the check to the list.
        start = html.index('<nav class="wallet-option-list"')
        end = html.index("</nav>", start)
        option_list = html[start:end]
        self.assertNotIn('href="/wallet/send"', option_list)
        self.assertNotIn(">Send</b>", option_list)

    def test_support_button_at_the_bottom_links_to_support(self):
        # Gold Support button at the very bottom of the page, below
        # the Send history row, linking to /support. The /support
        # page itself ships with the Settings build (separate
        # worktree) — this button only links to it, so the two
        # pushes must go together (or Page 13 after Settings).
        self._real_mode()
        html = self._html("/wallet/details")
        self.assertIn("Support — Get help from the SolEntry team",
                      html)
        self.assertIn('href="/support"', html)
        self.assertIn("wallet-support-btn", html)
        self.assertLess(html.index('id="send-history"'),
                        html.index('href="/support"'))
        css = open("tradingbot/static/style.css").read()
        self.assertIn(".wallet-support-btn", css)

    def test_every_row_link_resolves(self):
        self._real_mode()
        for path in ("/wallet/reclaim", "/settings"):
            self.assertEqual(self.client.get(path).status_code, 200, path)
        self.assertIn('id="wallet-backup"',
                      self._html("/settings"))

    def test_removed_routes_are_gone(self):
        # Import, ALL wallets and Pump.fun were all removed by the
        # owner's order (2026-11-29): no row, no page, no route.
        self._real_mode()
        for path in ("/wallet/import", "/wallet/all",
                     "/wallet/pumpfun"):
            self.assertEqual(self.client.get(path).status_code,
                             404, path)
        for path in ("/wallet/import", "/wallet/import/use",
                     "/wallet/import/remove", "/wallet/pumpfun"):
            resp = self.client.post(path, data={
                "csrf_token": csrf(self.client, "/wallet/details")},
                follow_redirects=False)
            self.assertEqual(resp.status_code, 404, path)

    def test_paper_mode_unchanged(self):
        # Paper (the setUp mode): balance only, no list.
        html = self._html("/wallet/details")
        self.assertIn("Paper balance", html)
        self.assertNotIn("Import wallet", html)
        self.assertNotIn("ALL wallets", html)
        self.assertNotIn("Pump.fun trading wallet", html)
        self.assertEqual(
            self.client.get("/wallet/pumpfun").status_code, 404)


class TestPage13Balance(Page13Base):
    """Page 13 balance window (2026-11-29, owner): the scrollable
    window below Send history is gone — the cards flow on the page
    now — and a small window ABOVE the options list shows ONLY the
    live SOL balance with its USD conversion, the gold fox beside
    it (v43 FINAL — no SE / SolEntry wordmark here). Layout: header,
    balance window, BIG P&L chart, then the five rows dropped down
    below it, compact (the chart is big, so the rows shrank). The
    "SOL Balance" label and the big SOL amount are RED; the USD
    conversion stays gold. The balance and chart windows carry no
    border — clean black blending into the page. No other stats in
    the balance window. Anything stale or unavailable reads "no
    data", never a frozen number.
    """

    ROWS = TestPage13Concept.ROWS

    def _balance_window(self, html):
        start = html.index('id="wallet-balance"')
        end = html.index('id="wallet-pnl-chart"', start)
        return html[start:end]

    def test_scroll_panel_is_gone_balance_is_present(self):
        self._real_mode()
        html = self._html("/wallet/details")
        self.assertNotIn("page-scroll-panel", html)
        self.assertIn('id="send-history"', html)
        self.assertIn('id="wallet-balance"', html)
        # Placement: header, then the balance window, then the
        # chart and the five rows dropped down below it.
        self.assertLess(html.index('id="wallet-balance"'),
                        html.index('id="wallet-pnl-chart"'))
        self.assertLess(html.index('id="wallet-pnl-chart"'),
                        html.index('wallet-option-list'))
        for row in self.ROWS:
            self.assertIn(row, html, row)

    def test_balance_shows_live_sol_and_usd_with_fox(self):
        # Fixtures: FakeRpc balance 10 SOL, SOL price $100.
        # The SOL amount and the USD conversion are separate spans
        # now (red SOL, gold USD), so assert them separately.
        # v43 FINAL: the small circular fox mascot is back next to
        # the balance — no SE / SolEntry wordmark here.
        self._real_mode()
        html = self._html("/wallet/details")
        window = self._balance_window(html)
        self.assertIn("SOL Balance", window)
        self.assertIn("10.0000 SOL", window)
        self.assertIn("≈ $1000.00 USD", window)
        self.assertIn("fox-gold-480.jpg", window)
        self.assertIn("wallet-balance-sol", window)
        self.assertNotIn("wallet-balance-logo", window)
        self.assertLess(window.index("fox-gold-480.jpg"),
                        window.index("wallet-balance-text"))

    def test_balance_window_has_no_other_stats(self):
        self._real_mode()
        html = self._html("/wallet/details")
        window = self._balance_window(html)
        for label in ("Portfolio value", "Holdings value",
                      "Trades left", "GATE balance", "24h change",
                      "SOL price"):
            self.assertNotIn(label, window, label)

    def test_stale_sol_price_shows_no_data(self):
        self._real_mode()
        with mock.patch.object(
                routes, "_feed_sol_price_usd", return_value=None):
            html = self._html("/wallet/details")
        # SOL balance itself is live; only its USD conversion is
        # stale, so only the conversion reads "no data".
        window = self._balance_window(html)
        self.assertIn("10.0000 SOL", window)
        self.assertIn("(≈ no data)", window)

    def test_unavailable_balance_shows_no_data(self):
        self._real_mode()
        with mock.patch.object(
                routes, "_real_balance", return_value=None):
            html = self._html("/wallet/details")
        window = self._balance_window(html)
        self.assertIn("no data", window)
        # No SOL amount at all (the "SOL Balance" label stays —
        # only the amount span is gone).
        self.assertNotIn("wallet-balance-sol", window)

    def test_paper_mode_has_no_balance_window(self):
        html = self._html("/wallet/details")
        self.assertIn("Paper balance", html)
        self.assertNotIn('id="wallet-balance"', html)

    def test_balance_is_red_and_windows_have_no_border(self):
        # Red "SOL Balance" label + red SOL amount (USD stays
        # gold); no outline on the balance or chart windows.
        css = open("tradingbot/static/style.css").read()
        self.assertIn(".wallet-balance-label", css)
        self.assertIn(".wallet-balance-sol", css)
        self.assertIn("color: #ff2d20", css)
        self.assertIn(".wallet-pnl-value", css)
        self.assertIn(".wallet-pnl-pct", css)
        start = css.index(".wallet-pnl-pct")
        rule = css[start:css.index("}", start)]
        self.assertIn("color: #ffd700", rule)
        self.assertIn("border: none", css)

    def test_layout_is_compact_rows_big_chart(self):
        # The rows shrank when the BIG chart arrived (2026-11-29,
        # owner): compact black rows, gold titles, white subtitles,
        # gold icon rings — and the balance amount stays big.
        css = open("tradingbot/static/style.css").read()
        self.assertIn(".wallet-option-row", css)
        self.assertIn("background: #000", css)
        self.assertIn("font-size: 15px", css)
        self.assertIn("font-size: 12px", css)
        self.assertIn("font-size: 22px", css)
        self.assertIn(".wallet-pnl-chart", css)


class TestPage13PnlChart(Page13Base):
    """Page 13 P&L chart (2026-11-29, owner): a BIG candlestick
    chart with the closing-price line overlaid, between the balance
    window and the options list. Data is the recorded portfolio
    history only (portfolio_snapshots, same source as the home
    page chart) — the chart starts empty and never backfills fake
    history. Real mode: on-chain SOL balance over time, axis in
    SOL, top = highest / bottom = lowest in the period. The P&L
    figure is the 24h change from the same recorded snapshots
    (pnl.change_24h). Period buttons 1H / 1D / 1W / 1M re-render
    the chart for that period; default 1 day. A period with too
    little history says so plainly. The chart and balance windows
    carry no border — clean black blending into the page.
    """

    def _seed(self, hours_ago, sol):
        when = (datetime.now(timezone.utc)
                - timedelta(hours=hours_ago)).strftime(_FMT)
        pnl_mod.record_snapshot(self.db, self.user_id, 0.0, 0.0,
                                sol, now=when)

    def _chart_section(self, html):
        start = html.index('id="wallet-pnl-chart"')
        end = html.index('<nav class="wallet-option-list"', start)
        return html[start:end]

    def test_empty_history_shows_empty_state_no_chart(self):
        self._real_mode()
        html = self._html("/wallet/details")
        section = self._chart_section(html)
        self.assertIn("No chart history yet", section)
        self.assertNotIn("<svg", section)
        self.assertIn("No P&amp;L yet", section)
        self.assertIn("No snapshots in the last 24 hours yet.",
                      section)

    def test_real_history_renders_overlay_candles_and_line(self):
        # Three recorded SOL balances: 0.0200 (23h ago), 0.0250
        # (30m), 0.0300 (10m). Live balance patched to 0.0250 so
        # the 24h P&L reads +0.0050 SOL (+25.00%) off the 23h
        # baseline — real recorded numbers, nothing invented.
        self._seed(23, 0.0200)
        self._seed(0.5, 0.0250)
        self._seed(1 / 6, 0.0300)
        self._real_mode()
        with mock.patch.object(routes, "_real_balance",
                               return_value=0.025):
            html = self._html("/wallet/details")
        section = self._chart_section(html)
        self.assertIn("<svg", section)
        self.assertIn("<rect", section)  # candle bodies
        self.assertIn("<polyline", section)  # closing-price line
        self.assertIn("Candlestick chart with closing-price line",
                      section)
        # Axis in SOL: top = highest, bottom = lowest in the day.
        self.assertIn("SOL 0.0300", section)
        self.assertIn("SOL 0.0200", section)
        # P&L figure: red SOL delta, GOLD percentage (v46/v47 lock
        # — the polished picture turned the % green; do NOT copy
        # that drift). Both from the same recorded snapshots.
        self.assertIn("+0.0050 SOL", html)
        self.assertIn("(+25.00%)", html)
        self.assertIn("wallet-pnl-value", html)
        self.assertIn("wallet-pnl-pct", html)
        # 24h low/high caption from the recorded history.
        self.assertIn("24h low 0.0200 SOL · 24h high 0.0300 SOL",
                      section)

    def test_range_buttons_switch_period(self):
        self._seed(144, 0.0180)  # 6 days ago
        self._seed(72, 0.0220)   # 3 days ago
        self._seed(23, 0.0200)
        self._seed(0.5, 0.0250)
        self._seed(1 / 6, 0.0300)
        self._real_mode()
        html = self._html("/wallet/details")
        for key in ("1h", "1d", "1w", "1mo"):
            self.assertIn(
                f'href="/wallet/details?range={key}"', html, key)
        # Default period is 1 day.
        self.assertIn(
            'class="wallet-range-btn active" '
            'href="/wallet/details?range=1d"', html)
        # Every period re-renders from the real recorded history.
        for key, label in (("1h", "1H"), ("1d", "1D"),
                           ("1w", "1W"), ("1mo", "1M")):
            html = self._html(f"/wallet/details?range={key}")
            section = self._chart_section(html)
            self.assertIn("<svg", section, key)
            self.assertIn(
                f'class="wallet-range-btn active" '
                f'href="/wallet/details?range={key}"', html, key)
        # An unknown range falls back to the 1-day default.
        html = self._html("/wallet/details?range=bogus")
        self.assertIn(
            'class="wallet-range-btn active" '
            'href="/wallet/details?range=1d"', html)

    def test_period_buttons_are_small_beside_the_profit_figure(self):
        # Small little buttons inside the chart, under the title
        # line and beside the profit figure in the left corner.
        self._real_mode()
        html = self._html("/wallet/details")
        head_start = html.index('class="wallet-pnl-head"')
        head_end = html.index('class="wallet-chart-wrap"', head_start)
        head = html[head_start:head_end]
        self.assertIn("wallet-pnl-figure", head)
        self.assertIn("wallet-chart-ranges", head)
        self.assertLess(head.index("wallet-pnl-figure"),
                        head.index("wallet-chart-ranges"))
        for key in ("1h", "1d", "1w", "1mo"):
            self.assertIn(
                f'href="/wallet/details?range={key}"', head, key)
        css = open("tradingbot/static/style.css").read()
        self.assertIn(".wallet-range-btn", css)
        self.assertIn("font-size: 10px", css)
        self.assertIn("padding: 2px 7px", css)

    def test_period_with_too_little_history_says_so(self):
        # One snapshot only: the page has data, but one point is
        # not a chart — it says so instead of drawing anything.
        self._seed(1 / 6, 0.0250)
        self._real_mode()
        html = self._html("/wallet/details?range=1h")
        section = self._chart_section(html)
        self.assertIn("Not enough history yet for candles in this "
                      "range", section)
        self.assertNotIn("<svg", section)

    def test_chart_amounts_are_sol_not_usd(self):
        self._seed(23, 0.0200)
        self._seed(0.5, 0.0250)
        self._seed(1 / 6, 0.0300)
        self._real_mode()
        html = self._html("/wallet/details")
        section = self._chart_section(html)
        start = section.index("<svg")
        svg = section[start:section.index("</svg>", start)]
        self.assertIn("SOL 0.0300", svg)
        self.assertNotIn("$", svg)

    def test_chart_and_balance_windows_have_no_border(self):
        self._seed(23, 0.0200)
        self._seed(0.5, 0.0250)
        self._seed(1 / 6, 0.0300)
        self._real_mode()
        html = self._html("/wallet/details")
        section = self._chart_section(html)
        self.assertIn("border:none", section)
        self.assertNotIn("border:1px solid #ffb300", section)
        css = open("tradingbot/static/style.css").read()
        self.assertIn("border: none", css)

    def test_paper_mode_has_no_chart(self):
        html = self._html("/wallet/details")
        self.assertIn("Paper balance", html)
        self.assertNotIn('id="wallet-pnl-chart"', html)

    def test_concept_image_numbers_never_appear(self):
        # James 2026-11-29: the concept pictures' numbers (8.274
        # SOL, +40.0%, Profit +2.36 SOL, the 5 SOL low) are
        # picture-only examples — the app computes its own balance,
        # P&L and percentage from live data and never hardcodes
        # them. No number changes: the seeded history below renders
        # its own real values, never the picture's.
        self._seed(23, 0.0200)
        self._seed(0.5, 0.0250)
        self._seed(1 / 6, 0.0300)
        self._real_mode()
        html = self._html("/wallet/details")
        for fake in ("8.274", "2.36", "40.0%"):
            self.assertNotIn(fake, html, fake)

    def test_overlay_svg_is_candles_plus_line_in_sol(self):
        points = [{"ts": 1000 * i, "price": 0.02 + 0.001 * i}
                  for i in range(5)]
        candles = candles_mod.build_candles(points, 1)
        svg = candles_mod.overlay_svg(candles)
        self.assertIn("<rect", svg)
        self.assertIn("<polyline", svg)
        self.assertIn("SOL 0.0240", svg)
        self.assertIn("SOL 0.0200", svg)
        self.assertIn("border:none", svg)
        self.assertEqual(candles_mod.overlay_svg(candles[:1]), "")
        self.assertEqual(candles_mod.overlay_svg([]), "")


if __name__ == "__main__":
    unittest.main()
