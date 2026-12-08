"""Page 6 (Bots) v5 rebuild — concept v5, owner 2026-12-01.

- Header: official gold fox + SolEntry + live Trades Left chip.
  (DROPPED in the v2 remake, James 2026-12-08 — see
  test_bots_page_remake_v2.py; the header tests below now
  assert the header is gone rather than pinning its chip.)
- Hero: big fox left, big "SolEntry" + "Still on the $GATE?"
  right, one row.
- Per-bot cards carry LIVE stats: W/L ratio, total closed
  trades, Silent on/off, realized PnL (24h) in SOL — from the
  trade ledger (on-chain math for real sells, simulated ledger
  math for paper, which has no chain). Stale SOL price is
  "no data", never a converted guess.
- Signer Bot card shows the current user's ID dynamically and
  has no PnL line.
- The four buttons still link to working routes.
- GUARD: the concept's picture-only numbers must NEVER appear
  in code — 0.0010 SOL, $0.16, +0.0003 SOL, 752,
  "Active Bots • 1" are examples only.
No SOL moves in these tests; real execution is a recording mock.
"""

import re
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from helpers import csrf
from test_ui_rebuild import UiBase
from tradingbot import routes
from tradingbot.ledger import record_trade

CONCEPT_NUMBERS = ("0.0010", "$0.16", "+0.0003 SOL", "752",
                   "Active Bots • 1")
GUARDED_FILES = ("tradingbot/templates/bots.html",
                 "tradingbot/routes.py",
                 "tradingbot/ledger.py",
                 "tradingbot/static/style.css")


class TestBotsV5Guard(UiBase):
    def test_concept_numbers_never_in_code(self):
        # The concept picture's numbers are examples only — if
        # one of them ever lands in a template, route, ledger
        # helper or stylesheet, the page would show a made-up
        # number as if it were live data.
        for path in GUARDED_FILES:
            src = open(path).read()
            for literal in CONCEPT_NUMBERS:
                self.assertNotIn(
                    literal, src,
                    "%s in %s — concept number in code" % (literal, path))
        # And the signer bot ID is never hardcoded either: it is
        # read from the signing bot row for the logged-in user.
        for path in GUARDED_FILES:
            src = open(path).read()
            self.assertNotIn("85439010", src,
                             "hardcoded signer ID in %s" % path)


class TestBotsV5LiveStats(UiBase):
    def _seed_closed_sells(self, bot_id, rows):
        # rows: (pnl_usd, hours_ago). A sell with pnl_usd is a
        # closed trade; win when pnl_usd > 0, loss when < 0.
        now = datetime.now(timezone.utc)
        for pnl_usd, hours_ago in rows:
            ts = (now - timedelta(hours=hours_ago)).strftime(
                "%Y-%m-%dT%H:%M:%SZ")
            record_trade(self.db, self.user_id, bot_id, "GATE",
                         "sell", 100.0, 0.01, 1.0, pnl_usd=pnl_usd,
                         mode="paper", now=ts)

    def test_card_shows_live_wl_trades_and_pnl_24h(self):
        self._choose_mode("paper")
        bot = self._create_bot()
        # Two closed sells inside 24h (+5 win, -2 loss) and one
        # older than 24h (+100 win): W/L counts all three, the
        # 24h P&L counts only the recent two. SOL price is the
        # mocked $10.00, so +$3.00 nets +0.3000 SOL.
        self._seed_closed_sells(bot["id"], [(5.0, 2), (-2.0, 5),
                                            (100.0, 48)])
        html = self._html("/bots")
        self.assertIn("W/L Ratio", html)
        self.assertIn("2W · 1L", html)
        self.assertIn("Total Trades", html)
        # Total Trades is the closed-sell count (3), rendered in
        # the card's stat value next to its label.
        self.assertRegex(html, r"Total Trades</span>\s*<span[^>]*>3</span>")
        self.assertIn("PnL (24h)", html)
        self.assertIn("+0.3000 SOL", html)
        self.assertIn("Silent", html)
        # The old closed sell's +$100 must NOT leak into the 24h
        # figure: +$103.00 would render +10.3000 SOL.
        self.assertNotIn("+10.3000 SOL", html)

    def test_no_closed_trades_shows_dash(self):
        self._choose_mode("paper")
        self._create_bot()
        html = self._html("/bots")
        self.assertIn("PnL (24h)", html)
        # No closed trades at all: W/L and 24h P&L are "—", and
        # Total Trades is 0 — never a made-up number.
        self.assertRegex(
            html, r"W/L Ratio</span>\s*<span[^>]*>—</span>")
        self.assertRegex(
            html, r"PnL \(24h\)</span>\s*<span[^>]*>—</span>")
        self.assertRegex(html, r"Total Trades</span>\s*<span[^>]*>0</span>")

    def test_stale_sol_price_is_no_data(self):
        self._choose_mode("paper")
        bot = self._create_bot()
        self._seed_closed_sells(bot["id"], [(5.0, 2)])
        # The feed has no live SOL price: the W/L still renders
        # (it needs no price), but the SOL figure says "no data".
        with mock.patch.object(routes, "_feed_sol_price_usd",
                               return_value=None):
            html = self._html("/bots")
        self.assertIn("1W · 0L", html)
        self.assertIn("no data", html)
        self.assertNotIn("+0.5000 SOL", html)


class TestBotsV5Header(UiBase):
    def test_v5_header_row_is_gone(self):
        # The v5 in-page header (title + Trades Left chip +
        # Logs link) was DROPPED in the v2 remake (James,
        # 2026-12-08). The app topbar above it stays, app-wide.
        self._choose_mode("paper")
        html = self._html("/bots")
        self.assertNotIn("bots-header", html)
        self.assertNotIn("Trades Left:", html)
        self.assertNotIn("bots-trades-left", html)
        self.assertNotIn("data-trades-left-chip", html)
        self.assertNotIn("/dashboard#activity", html)

    def test_hero_fox_left_wordmark_motto_right(self):
        self._choose_mode("paper")
        html = self._html("/bots")
        # Hero: one row, fox first, then the wordmark + motto.
        hero = html[html.find("bots-hero"):]
        hero = hero[:hero.find("</div>", hero.find("bots-motto"))]
        self.assertIn("fox-gold-480.jpg", hero)
        self.assertIn("SolEntry", hero)
        self.assertIn("Still on", hero)
        self.assertIn("$GATE?", hero)
        # Wordmark still solid gold (gradient renders blank in
        # the phone WebView) and the fox still live size.
        css = open("tradingbot/static/style.css").read()
        m = re.search(r"\.bots-screen[^{]*\.home-wordmark\s*\{([^}]*)\}",
                      css)
        self.assertIsNotNone(m, "no bots-page wordmark rule")
        self.assertIn("background: none", m.group(1))
        self.assertIn("-webkit-text-fill-color: #ffd700", m.group(1))


class TestBotsV5SignerCard(UiBase):
    def _signer_card(self):
        self._choose_mode("paper")
        html = self._html("/bots")
        start = html.find('class="card bot-card signer-card"')
        self.assertNotEqual(start, -1, "signer card not found")
        # The card is a plain <div> now (v2 remake: the tasks
        # panel it used to toggle is dropped), so the slice ends
        # at the GATEkeeper card below it.
        end = html.find("gatekeeper-card", start)
        return html[start:end]

    def test_signer_id_is_dynamic_and_no_pnl(self):
        row = self.db.execute(
            "SELECT support_id FROM signing_bots WHERE user_id = ?",
            (self.user_id,)).fetchone()
        self.assertIsNotNone(row, "signup should create a signing bot")
        card = self._signer_card()
        self.assertIn("Signer ID", card)
        self.assertIn(row["support_id"], card)
        # The Signer Bot signs trades — it has no P&L of its own.
        self.assertNotIn("PnL", card)
        self.assertNotIn("24h", card)


class TestBotsV5Buttons(UiBase):
    def test_four_buttons_link_to_working_routes(self):
        self._choose_mode("paper")
        bot = self._create_bot()
        html = self._html("/bots")
        # Add Bot: the create page loads.
        self.assertIn('href="/bots/create"', html)
        self.assertEqual(
            self.client.get("/bots/create").status_code, 200)
        # Presets: opens the popup listing the 7 presets (v2
        # remake) — the old carousel swap + 6s timer are gone.
        self.assertIn('data-overlay-open="presets-popup"', html)
        self.assertIn("Presets", html)
        # Delete: the confirm page for the bot in view loads.
        self.assertIn(
            'href="/bots/%d/delete/confirm"' % bot["id"], html)
        self.assertEqual(
            self.client.get(
                "/bots/%d/delete/confirm" % bot["id"]).status_code,
            200)
        # Edit Bot: the edit page for the bot in view loads.
        self.assertIn('href="/bots/%d/edit"' % bot["id"], html)
        self.assertEqual(
            self.client.get("/bots/%d/edit" % bot["id"]).status_code,
            200)


if __name__ == "__main__":
    unittest.main()
