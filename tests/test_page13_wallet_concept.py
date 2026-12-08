"""Page 13 wallet concept (2026-11-29, owner): the wallet options
list on /wallet/details — five rounded rows, every row landing on
a real page. Nothing listed is a dead end. Import was removed
2026-11-29 by the owner's order (no multi-wallet import), ALL
wallets the same day the same way, and the Pump.fun trading
wallet row the same day too (a duplicate of Import, per the
owner) — no Import row, no ALL wallets row, no Pump.fun row, and
no /wallet/import, /wallet/all or /wallet/pumpfun page. The big
header (gold fox + "Still on the $GATE?" motto) was deleted
2026-11-30 by the owner's order — the small fox beside the SOL
balance is the only logo on the page now. The linked_wallets
table stays in the DB, unused now (no table-drop migration).
Paper mode is unchanged.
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
        # Five rows since 2026-11-30 (owner order, "list only the
        # options"): the Deposit card, Send history card and gold
        # Support button are gone from this page — the Send history
        # card lives on as its own page, so its row links to it
        # (/wallet/send-history) instead of the old #send-history
        # anchor. The deposit row opens the Receive popup now
        # (2026-12-08, owner) instead of linking to /wallet/deposit.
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
        self.assertIn(
            'data-overlay-open="wallet-receive-overlay"', html)
        self.assertNotIn('href="/wallet/deposit"', html)
        self.assertIn('href="/wallet/reclaim"', html)
        self.assertIn('href="/settings#wallet-backup"', html)
        self.assertIn('href="/wallet/send-history"', html)
        self.assertNotIn('id="deposit"', html)
        self.assertNotIn('id="send-history"', html)
        # The copy button lives only inside the hidden Receive
        # popup — the deposit card itself is gone from this page.
        self.assertEqual(html.count("Copy address"), 1)
        self.assertIn('id="wallet-receive-overlay"', html)
        # Header deleted 2026-11-30 (owner order): no big fox
        # block, no motto anywhere on the page. The small fox
        # beside the SOL balance is the only logo left in the
        # page content — the topbar fuel chip also uses the fox
        # image (it is the $GATE coin image, on every page), so
        # the count is scoped to the wallet page content.
        self.assertNotIn("wallet-concept-header", html)
        self.assertNotIn("wallet-motto", html)
        self.assertNotIn("Still on the $GATE?", html)
        body = html[html.index("home-screen wallet-page"):]
        self.assertEqual(body.count("fox-gold-480.jpg"), 1)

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

    def test_below_rows_is_gone_including_support(self):
        # Nothing below the rows (2026-11-30, owner order, "list
        # only the options... nothing below it"): the Deposit
        # card, the Send history card, and the gold Support
        # button at the very bottom are all gone from this page.
        # The Send history card lives on as its own page
        # (/wallet/send-history) — its row links to it. Support
        # needs no new page: it already has a home at /support,
        # reachable from the Settings row. The only thing after
        # the list is the hidden Receive popup (2026-12-08,
        # owner): no visible content below the rows.
        self._real_mode()
        html = self._html("/wallet/details")
        self.assertNotIn("Support — Get help from the SolEntry team",
                         html)
        self.assertNotIn("wallet-support-btn", html)
        self.assertNotIn('id="deposit"', html)
        self.assertNotIn('id="send-history"', html)
        start = html.index('<nav class="wallet-option-list"')
        end = html.index("</nav>", start) + len("</nav>")
        rest = html[end:]
        self.assertIn('id="wallet-receive-overlay"', rest)
        self.assertNotIn("wallet-support-btn", rest)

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
    it (v43 FINAL — no SE / SolEntry wordmark here). Layout: balance
    window first (the header is gone, 2026-11-30), then the P&L
    chart, then the five rows dropped down below it — everything
    compacted to fit one phone screen (fit-one-screen,
    2026-11-30): the chart is shorter, the rows tighter, the
    balance fox smaller. The Deposit card, Send history card and
    Support button below the rows were removed the same day by
    the owner's order ("list only the options") — the cards live
    on as their own pages, the page now ends at the five rows.
    The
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
        # The cards moved to their own pages (2026-11-30): no
        # Deposit or Send history card on this page any more.
        self.assertNotIn('id="send-history"', html)
        self.assertNotIn('id="deposit"', html)
        self.assertIn('id="wallet-balance"', html)
        # Placement: balance window first (no header any more),
        # then the chart and the five rows dropped down below it.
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
    """Page 13 P&L chart (2026-11-29, owner): a candlestick
    chart with the closing-price line overlaid, between the balance
    window and the options list. Shorter since the 2026-11-30
    fit-one-screen build (height 100, ~49px tall on a phone — it
    was BIG, now it has to share the screen). Data is the recorded portfolio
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


class TestPage13FitOneScreen(Page13Base):
    """Page 13 fit one screen (2026-11-30, owner): the page never
    scrolls (fit-screen) and the old layout was taller than one
    phone screen — in Real mode only the first option row was
    visible and rows 2-5 were cut off below the fold, unreachable.
    The big header was deleted and everything else was compacted
    so balance + chart + all five rows are all visible at once
    on a phone. Then the owner ordered the page to list only the
    options ("nothing below it"): the Deposit card, the Send
    history card and the gold Support button came off the page —
    the cards live on as their own pages, Support already has
    its home at /support — so the page now ends at the five rows
    and the budget fits with real slack. Nothing was deleted
    from the app except the header and two exact duplicates: the
    Deposit card's big SOL number repeated the balance window's
    live amount (same variable, same format), and the P&L
    figure's "in the last 24 hours" was already said by the 24h
    low/high caption underneath.
    Rows are the Settings rows, VERBATIM (owner order, same day,
    confirmed against the Settings screenshot): same classes,
    same sizes, same spacing — no row compaction anywhere — and
    no border on the rows at all (plain black, no line, same as
    Settings looks). Same #ffd700 yellow, same black/gold theme,
    no new colors.
    """

    # Static height budget, 360px wide phone, system-ui
    # line-height ~1.2. The numbers below are the compact design
    # values from the fit block at the end of style.css and the
    # overlay height in routes.py — change the CSS and this test
    # must change with it. Topbar 39px (compacted on this page
    # only) + wrap padding 2px top + 72px bottom leaves 631px of
    # content at a 744px viewport, 657px at 770px, 587px at 700px.
    BUDGET_744 = 631
    BUDGET_770 = 657
    BUDGET_700 = 587
    # Element heights (px). Chart SVG renders at phone width:
    # inner width 316px x height 100 / viewBox width 640 = 49px.
    # Rows are the Settings rows at full size: 5 x 52px rows
    # (9px padding + 34px text block, icon 28px) + 4 x 8px gaps
    # + 6px list margin = 298px. The Deposit card (143px), Send
    # history card (59px) and Support button (29px) came off the
    # page 2026-11-30 by the owner's order — the old total was
    # 726px (95px OVER at 744px); the new total fits with 136px
    # slack. The cards live on as their own pages.
    ELEMENTS = {
        "back": 14,          # 12px font
        "balance": 58,       # 40px fox + 12px padding + 6px margin
        "chart": 125,        # 16 padding + 19 h2 + 22 head
                             # + 49 svg + 13 caption + 6 margin
        "rows": 298,         # 5 x 52px rows + 4 x 8px gaps + 6 margin
    }

    def _seed(self, hours_ago, sol):
        when = (datetime.now(timezone.utc)
                - timedelta(hours=hours_ago)).strftime(_FMT)
        pnl_mod.record_snapshot(self.db, self.user_id, 0.0, 0.0,
                                sol, now=when)

    def _chart_section(self, html):
        start = html.index('id="wallet-pnl-chart"')
        end = html.index('<nav class="wallet-option-list"', start)
        return html[start:end]

    def test_header_is_gone_balance_fox_is_the_only_logo(self):
        self._real_mode()
        html = self._html("/wallet/details")
        self.assertNotIn("wallet-concept-header", html)
        self.assertNotIn("wallet-motto", html)
        self.assertNotIn("Still on the $GATE?", html)
        # Count scoped to the page content: the topbar fuel chip
        # also uses the fox image (the $GATE coin image, on every
        # page), so a whole-page count is 2. Inside the wallet
        # page the balance fox is the only logo.
        body = html[html.index("home-screen wallet-page"):]
        self.assertEqual(body.count("fox-gold-480.jpg"), 1)

    def test_fit_screen_class_still_on_the_page(self):
        self._real_mode()
        html = self._html("/wallet/details")
        self.assertIn(
            'class="app-shell fit-screen wallet-detail"', html)

    def test_everything_renders_in_real_mode_in_order(self):
        self._real_mode()
        html = self._html("/wallet/details")
        for marker in ('id="wallet-balance"', 'id="wallet-pnl-chart"',
                       "Wallet address for deposit", "Reclaim rent",
                       "Export wallet", "Private key", "Send history"):
            self.assertIn(marker, html, marker)
        # Gone from this page (2026-11-30): both cards and the
        # Support button — the cards live on as their own pages.
        for gone in ('id="deposit"', 'id="send-history"',
                     "wallet-support-btn"):
            self.assertNotIn(gone, html, gone)
        self.assertLess(html.index('id="wallet-balance"'),
                        html.index('id="wallet-pnl-chart"'))
        self.assertLess(html.index('id="wallet-pnl-chart"'),
                        html.index('wallet-option-list'))

    def test_static_budget_rows_are_settings_verbatim(self):
        # The rows are the Settings rows, verbatim (owner order,
        # 2026-11-30): the fit block must contain NO size, padding
        # or font overrides on the rows — the base rules (the exact
        # ones Settings uses) govern — and NO border on the rows.
        # Same #ffd700 yellow, same black/gold theme, no new
        # colors. The budget now FITS: taking the Deposit card
        # (143px), the Send history card (59px) and the Support
        # button (29px) off the page took the old 726px total —
        # 95px OVER at 744px — down to 495px, 136px of slack at
        # 744px. The page ends at the five rows.
        css = open("tradingbot/static/style.css").read()
        # Base rules = the exact Settings rules (shared classes).
        for rule in (
            ".wallet-page .wallet-option-list { display: flex; "
            "flex-direction: column; gap: 8px; margin: 0 0 14px; }",
            ".wallet-page .wallet-option-row { display: flex; "
            "align-items: center; gap: 10px; background: #000; "
            "border: 1px solid #000; border-radius: 999px; "
            "padding: 9px 14px 9px 10px; color: #fff; "
            "text-decoration: none; }",
            ".wallet-page .wallet-option-ico { flex: 0 0 auto; "
            "width: 28px; height: 28px; border: 2px solid "
            "#ffb300; border-radius: 50%; display: flex; "
            "align-items: center; justify-content: center; "
            "color: #ffd700; }",
            ".wallet-page .wallet-option-ico svg "
            "{ width: 16px; height: 16px; }",
            ".wallet-page .wallet-option-text b { display: block; "
            "color: #ffd700; font-size: 15px; line-height: 1.25; }",
            ".wallet-page .wallet-option-text small "
            "{ display: block; color: #fff; font-size: 12px; "
            "line-height: 1.3; }",
            ".wallet-page .wallet-option-chev { flex: 0 0 auto; "
            "color: #ffd700; display: flex; }",
        ):
            self.assertIn(rule, css, rule)
        # Fit block: the ONLY row rules are the 8px gap and
        # border: none — no size/padding/font overrides at all.
        fit_start = css.index("/* Page 13 fit one screen")
        fit = css[fit_start:]
        self.assertIn(
            ".wallet-page .wallet-option-list "
            "{ gap: 8px; margin: 0 0 6px; }", fit)
        self.assertIn(
            ".wallet-page .wallet-option-row { border: none; }",
            fit)
        for gone in (
            ".wallet-option-row { padding: 2px",
            ".wallet-option-ico { width: 24px",
            ".wallet-option-ico svg { width: 14px",
            ".wallet-option-text b { font-size: 14px",
            ".wallet-option-text small { font-size: 11px",
            ".wallet-option-list { gap: 3px",
        ):
            self.assertNotIn(gone, fit, gone)
        # No border, outline or ring on the rows anywhere in the
        # fit block (the base 1px solid #000 is removed above).
        self.assertNotIn("border: 1px solid", fit)
        self.assertNotIn("outline", fit)
        # The compact values that remain. (The fit block's
        # .wallet-support-btn rule is now dead — the button was
        # removed 2026-11-30 and no page uses it — left in the
        # CSS, harmless, matching nothing; it is NOT asserted
        # here because it no longer styles anything. The #deposit
        # rules still apply on the new /wallet/deposit page,
        # which keeps the same markup.)
        for rule in (
            "body.app-shell.wallet-detail .topbar "
            "{ padding: 4px 10px; }",
            "body.app-shell.wallet-detail .wrap "
            "{ padding: 2px 12px 72px; }",
            ".wallet-page .wallet-balance img "
            "{ width: 40px; height: 40px; }",
            ".wallet-page .wallet-balance "
            "{ padding: 6px 10px; margin: 0 0 6px; gap: 10px; }",
            ".wallet-page #deposit .wallet-deposit-copy .addr "
            "{ flex: 1 1 auto; min-width: 0; margin: 0; "
            "padding: 4px 8px; font-size: 12px; }",
            ".wallet-page #deposit .wallet-deposit-copy "
            "{ display: flex;",
        ):
            self.assertIn(rule, css, rule)
        routes_src = open("tradingbot/routes.py").read()
        self.assertIn("_candles, height=100,", routes_src)
        total = sum(self.ELEMENTS.values())
        self.assertEqual(total, 495)
        # Fits with real slack: 136px at 744px, 162px at 770px,
        # 92px at 700px. Fits at a viewport of
        # 495 + 39 (topbar) + 74 (wrap padding) = 608px.
        self.assertLess(total, self.BUDGET_744)
        self.assertEqual(self.BUDGET_744 - total, 136)
        self.assertLess(total, self.BUDGET_770)
        self.assertEqual(self.BUDGET_770 - total, 162)
        self.assertLess(total, self.BUDGET_700)
        self.assertEqual(self.BUDGET_700 - total, 92)
        self.assertEqual(total + 39 + 74, 608)
        # What this test CANNOT prove: the real rendered heights
        # (browser line-height, a wrapping topbar, flash messages
        # all add height). The phone check on James's Moto G Play
        # (744-770px viewport) is the real proof — and by this
        # budget the whole page fits there with room to spare.

    def test_chart_svg_is_short(self):
        self._seed(23, 0.0200)
        self._seed(0.5, 0.0250)
        self._seed(1 / 6, 0.0300)
        self._real_mode()
        html = self._html("/wallet/details")
        section = self._chart_section(html)
        self.assertIn("<svg", section)
        self.assertIn('viewBox="0 0 640 100"', section)

    def test_deposit_page_has_address_no_duplicate_big_number(self):
        # The Deposit card moved to its own page (2026-11-30):
        # address, copy button, network line — and still no big
        # SOL number repeating the balance window's live amount.
        self._real_mode()
        html = self._html("/wallet/deposit")
        self.assertNotIn('class="big-num"', html)
        self.assertIn('id="deposit"', html)
        self.assertIn(self.wallet_pubkey, html)
        self.assertIn("Copy address", html)
        self.assertIn("Network: ", html)
        # The wallet page itself no longer carries the card — the
        # copy button lives only inside the hidden Receive popup
        # (2026-12-08, owner).
        details = self._html("/wallet/details")
        self.assertNotIn('id="deposit"', details)
        self.assertEqual(details.count("Copy address"), 1)
        self.assertIn('id="wallet-receive-overlay"', details)

    def test_pnl_figure_is_one_line(self):
        # The figure is the live balance (FakeRpc: 10.0000 SOL)
        # minus the snapshot NEAREST 24h ago (pnl.change_24h),
        # so the 23h seed sets the baseline: 10.0000 - 9.9950 =
        # +0.0050 SOL (+0.05%). The seeds must sit near the live
        # balance — small seeds like 0.0200 make the figure
        # +9.9800 SOL (+49900.00%), which is what the formula
        # really computes, not a bug in it.
        self._seed(23, 9.9950)
        self._seed(0.5, 10.0000)
        self._seed(1 / 6, 10.0050)
        self._real_mode()
        html = self._html("/wallet/details")
        section = self._chart_section(html)
        self.assertIn("+0.0050 SOL", section)
        self.assertIn("(+0.05%)", section)
        self.assertNotIn("in the last 24 hours", section)

    def test_paper_mode_still_fits(self):
        html = self._html("/wallet/details")
        self.assertIn("Paper balance", html)
        self.assertNotIn('id="wallet-balance"', html)
        self.assertNotIn('id="wallet-pnl-chart"', html)
        self.assertIn("wallet-detail", html)


class TestPage13NewPages(Page13Base):
    """Deposit + Send history as their own pages (2026-11-30,
    owner): the wallet page lists only the option rows now, and
    the two cards that used to sit below them live at
    /wallet/deposit and /wallet/send-history. The Send history
    row links to its page; the deposit row opens the Receive
    popup instead (2026-12-08, owner) — the deposit page stays,
    unlinked. Same content as the cards showed — address + Copy
    button + Network line, and the send list / "No sends yet."
    Paper mode never shows the real address or the real sends:
    both pages show the paper notice instead. /wallet/send
    (Page 14) is a different page and is not touched.
    """

    def _seed_send(self):
        self.db.execute(
            "INSERT INTO send_intents (user_id, destination, "
            "amount_lamports, token, status, signature, created_at, "
            "mint, amount_base_units, decimals) VALUES "
            "(?, 'Dest1111111111111111111111111111111111111111', "
            "500000000, 'SOL', 'sent', 'sig1234567890abcdef', "
            "'2026-11-30T07:00:00Z', '', 0, 0)",
            (self.user_id,))
        self.db.commit()

    def test_deposit_page_real_mode(self):
        self._real_mode()
        html = self._html("/wallet/deposit")
        self.assertIn('id="deposit"', html)
        self.assertIn(self.wallet_pubkey, html)
        self.assertIn("Copy address", html)
        self.assertIn("Network: ", html)
        self.assertIn("Send SOL to this address", html)
        self.assertIn('href="/wallet/details"', html)

    def test_deposit_page_paper_mode_hides_real_address(self):
        # Paper mode (the setUp mode): the paper notice, never
        # the real address.
        html = self._html("/wallet/deposit")
        self.assertIn("Paper trading is fake money", html)
        self.assertNotIn(self.wallet_pubkey, html)
        self.assertNotIn("Copy address", html)

    def test_send_history_page_real_mode_empty(self):
        self._real_mode()
        html = self._html("/wallet/send-history")
        self.assertIn('id="send-history"', html)
        self.assertIn("No sends yet.", html)
        self.assertIn('href="/wallet/details"', html)

    def test_send_history_page_lists_sends(self):
        self._seed_send()
        self._real_mode()
        html = self._html("/wallet/send-history")
        self.assertIn("Dest1111", html)
        self.assertIn("0.5000 SOL", html)
        self.assertIn("sent", html)
        self.assertIn("sig123456789", html)
        self.assertNotIn("No sends yet.", html)

    def test_send_history_page_paper_mode_hides_real_sends(self):
        self._seed_send()
        html = self._html("/wallet/send-history")
        self.assertIn("Paper trading is fake money", html)
        self.assertNotIn("Dest1111", html)
        self.assertNotIn("0.5000 SOL", html)

    def test_rows_link_to_new_pages_and_both_resolve(self):
        self._real_mode()
        html = self._html("/wallet/details")
        # The deposit row opens the Receive popup now
        # (2026-12-08, owner); the send-history row still links.
        self.assertIn(
            'data-overlay-open="wallet-receive-overlay"', html)
        self.assertNotIn('href="/wallet/deposit"', html)
        self.assertIn('href="/wallet/send-history"', html)
        self.assertEqual(
            self.client.get("/wallet/deposit").status_code, 200)
        self.assertEqual(
            self.client.get("/wallet/send-history").status_code,
            200)


if __name__ == "__main__":
    unittest.main()
