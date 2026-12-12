"""Page 6 (Bots) v2 remake — James, 2026-12-08 ~04:00 MST:
"Start over completely. Take this photo and make page 6 exactly
like this. Clean and crisp and user friendly."

The photo is the live v5 page's own content (his "My Bot" card,
Signer ID 85439010, "Transactions signed: 49"), reframed — so
the remake rebuilds Page 6 fresh to that photo, with two
content differences the photo itself shows:
- the motto is ONE line ("Still on the $GATE?"), not two;
- the status dot is FILLED in both states ("● Off" / "● Active"),
  not hollow ("○ Off").

Settled with James (2026-12-08 ~04:18 MST, "Yes, build it
like this" on the Presets popup preview):
- The in-page header row is DROPPED (no title, no back, no
  Trades Left chip, no Logs link) and the balance line is
  DROPPED (no SOL balance, no USD, no eye toggle). The app
  topbar and the bottom nav (Home, Bots, Wallet, Settings)
  stay, app-wide as-is.
- The four buttons stay; Presets opens a POPUP listing each
  preset with the signed-in user's OWN stats per preset —
  win rate % and W/L, paper + real combined, never all-users
  totals, never another user's numbers. Tapping a row creates
  the bot (or goes to the existing one) and it shows in
  Active Bots. The carousel swap and the 6-second idle timer
  are GONE.
- The Signer tasks panel is DROPPED. GATEkeeper + Buy $GATE
  stay below the fold.
- Zoom fit (James: "Whole page too big, I pinch out"): the
  wordmark and the motto are sized from the screen WIDTH (vw),
  not height — a taller phone used to make the hero wider
  than the screen, so the page loaded looking zoomed in. The
  fox stays LIVE SIZE (never shrunk, not even on short
  screens). The viewport meta is untouched (it was never the
  cause); no maximum-scale / user-scalable=no anywhere.
- Every number is live; the preview's example numbers are
  never hardcoded.

No SOL moves in these tests; real execution is a recording
mock.
"""

import re
import unittest

from helpers import csrf, signup
from test_ui_rebuild import UiBase
from tradingbot.ledger import record_trade, user_preset_wl_summary
from tradingbot.rules import preset_bots

# The Presets popup preview's example numbers (made up for the
# picture only). They must never appear as literals in the app
# source — the real popup shows the user's real stats.
PREVIEW_STATS = (
    "Win rate 62% · 13W · 8L",
    "Win rate 54% · 9W · 8L",
    "Win rate 71% · 17W · 7L",
    "Win rate 68% · 15W · 7L",
    "Win rate 59% · 11W · 8L",
    "Win rate 64% · 14W · 8L",
    "Win rate 60% · 12W · 8L",
)

# The rules line each popup row shows: strategy · Buy % · Stop %
# · Max — the values that preset's create route writes.
EXPECTED_RULES = {
    "Clyde": "bold · Buy 15% · Stop 4% · Max 3",
    "Trenches": "bold · Buy 20% · Stop 7% · Max 3",
    "Scanner": "bold · Buy 15% · Stop 7% · Max 3",
    "Gnat": "bold · Buy 18% · Stop 18% · Max 3",
    "Pit Sweeper v1.0": "bold · Buy 25% · Stop 4.9% · Max 1",
    "Middy": "bold · Buy 20% · Stop 5.5% · Max 2",
    "Rex": "bold · Buy 20% · Stop 1% · Max 2",
    "Atom Agent": "bold · Buy 15% · Stop 10% · Max 3",
}


def _clamp(text):
    """Parse a CSS clamp(min, mid, max) into (min, mid, max)."""
    m = re.search(r"clamp\((\d+)px,\s*([\d.]+)(dvh|vw),\s*(\d+)px\)",
                  text)
    assert m, "no clamp() in %r" % text
    return int(m.group(1)), float(m.group(2)), m.group(3), int(m.group(4))


class TestBotsRemakeV2Photo(UiBase):
    """The page matches James's photo: one-line motto, filled
    dot, no header row, no balance line, bottom nav, GATEkeeper
    + Buy $GATE, no tasks panel."""

    def test_motto_is_one_line(self):
        # The photo shows "Still on the $GATE?" on ONE line; the
        # old template had a <br> making two. The motto text is
        # one contiguous string in the hero, with no break in it.
        self._choose_mode("paper")
        html = self._html("/bots")
        self.assertIn("Still on the $GATE?", html)
        hero = html[html.find("bots-hero"):]
        hero = hero[:hero.find("</div>", hero.find("bots-motto"))]
        self.assertNotIn("<br>", hero)
        self.assertNotIn("Still on<br>", hero)

    def test_status_dot_is_filled_in_both_states(self):
        # The photo's dot is filled ("● Off"); the old template
        # rendered a hollow circle ("○ Off"). Both states use the
        # filled dot now.
        self._choose_mode("paper")
        bot = self._create_bot()
        html = self._html("/bots")
        self.assertIn("● Off", html)
        self.assertNotIn("○ Off", html)
        self.db.execute("UPDATE bots SET silent = 1 WHERE id = ?",
                        (bot["id"],))
        self.db.commit()
        html = self._html("/bots")
        self.assertIn("● Active", html)
        self.assertNotIn("○ Active", html)

    def test_header_row_dropped(self):
        # James, 2026-12-08: drop the in-page header — no title,
        # no back button, no Trades Left chip, no Logs link on
        # Page 6. (The app topbar above it stays, app-wide.)
        self._choose_mode("paper")
        html = self._html("/bots")
        self.assertNotIn("bots-header", html)
        self.assertNotIn("data-go-back", html)
        self.assertNotIn("Trades Left:", html)
        self.assertNotIn("/dashboard#activity", html)
        self.assertNotIn("bots-trades-left", html)

    def test_balance_line_dropped(self):
        # James, 2026-12-08: drop the balance line — no SOL
        # balance, no USD, no eye toggle on Page 6. (The app
        # topbar's SOL balance stays, app-wide.)
        self._choose_mode("paper")
        html = self._html("/bots")
        self.assertNotIn("bots-balance", html)
        self.assertNotIn("bots-balance-usd", html)
        self.assertNotIn("data-eye-toggle", html)
        self.assertNotIn("eye-btn", html)

    def test_bottom_nav_stays(self):
        self._choose_mode("paper")
        html = self._html("/bots")
        self.assertIn('class="hud"', html)
        for label, href in (("Home", "/wallet"), ("Bots", "/bots"),
                            ("Wallet", "/wallet/details"),
                            ("Settings", "/settings")):
            self.assertIn('href="%s"' % href, html)
            self.assertIn(label, html)

    def test_gatekeeper_and_buy_gate_stay(self):
        self._choose_mode("paper")
        html = self._html("/bots")
        self.assertIn("GATEkeeper", html)
        self.assertIn("Buy $GATE", html)
        self.assertIn("data-gate-buy-open", html)

    def test_tasks_panel_dropped(self):
        # James, 2026-12-08: the Signer tasks panel is dropped —
        # no panel, no toggle, no "Current tasks" on Page 6.
        self._choose_mode("paper")
        html = self._html("/bots")
        self.assertNotIn("signer-tasks-panel", html)
        self.assertNotIn("data-signer-toggle", html)
        self.assertNotIn("Current tasks", html)
        css = open("tradingbot/static/style.css").read()
        self.assertNotIn(".signer-tasks-panel", css)
        self.assertNotIn(".signer-tasks", css)

    def test_signer_card_keeps_id_and_tx_count_no_pnl(self):
        # The photo settles the old Dec 5 question: the Signer
        # card shows the Signer ID and the transactions signed,
        # with NO PnL line on it.
        self._choose_mode("paper")
        html = self._html("/bots")
        start = html.find('class="card bot-card signer-card"')
        self.assertNotEqual(start, -1, "no signer card")
        card = html[start:html.find("gatekeeper-card", start)]
        self.assertIn("Signer ID", card)
        self.assertIn("Transactions signed:", card)
        self.assertNotIn("PnL", card)
        self.assertNotIn("24h", card)


class TestBotsRemakeV2Fit(UiBase):
    """Zoom fit: the hero fits 320/360/412px phones because the
    wordmark and the motto are sized from the WIDTH (vw), while
    the fox stays live size."""

    def _css(self):
        return open("tradingbot/static/style.css").read()

    def test_wordmark_sized_from_width(self):
        # The wordmark was sized from the viewport HEIGHT (dvh):
        # a taller phone made it wider than the screen, so the
        # page loaded looking zoomed in. It is sized from the
        # width now (12vw), solid gold (the gradient renders
        # blank in the phone WebView).
        css = self._css()
        m = re.search(r"\.bots-screen[^{]*\.home-wordmark\s*\{([^}]*)\}",
                      css)
        self.assertIsNotNone(m, "no bots-page wordmark rule")
        self.assertIn("12vw", m.group(1))
        self.assertNotIn("dvh", m.group(1))
        self.assertIn("background: none", m.group(1))
        self.assertIn("-webkit-text-fill-color: #ffd700", m.group(1))

    def test_motto_sized_from_width_and_one_line(self):
        css = self._css()
        m = re.search(r"\.bots-screen \.bots-motto\s*\{([^}]*)\}", css)
        self.assertIsNotNone(m, "no bots-page motto rule")
        self.assertIn("5.5vw", m.group(1))
        self.assertIn("white-space: nowrap", m.group(1))
        self.assertNotIn("dvh", m.group(1))

    def test_fox_stays_live_size(self):
        # The fox is NEVER shrunk (owner rule): live size is
        # clamp(96px, 16dvh, 140px), and the short-screen media
        # query must not shrink it — it only steps the wordmark
        # down now.
        css = self._css()
        m = re.search(
            r"\.bots-screen \.home-logo \.fox-logo\s*\{([^}]*)\}", css)
        self.assertIsNotNone(m, "no bots-page fox rule")
        self.assertIn("clamp(96px, 16dvh, 140px)", m.group(1))
        self.assertNotIn("72px", m.group(1))
        short = re.search(
            r"@media \(max-height: 640px\)\s*\{([^}]*)\}", css,
            re.DOTALL)
        self.assertIsNotNone(short, "no short-screen media query")
        self.assertNotIn("fox-logo", short.group(1))

    def test_viewport_meta_untouched(self):
        # The viewport meta was never the cause, so it stays
        # exactly as it was: no maximum-scale, no
        # user-scalable=no anywhere.
        base = open("tradingbot/templates/base.html").read()
        self.assertIn("width=device-width, initial-scale=1", base)
        self.assertNotIn("maximum-scale", base)
        self.assertNotIn("user-scalable", base)

    def test_hero_fits_at_phone_widths(self):
        # Width math, from the recon's measured ratios: "SolEntry"
        # is ~3.9x its font size wide (Roboto bold), the motto
        # ~0.45em per character (19 chars). The hero row is the
        # fox + 12px gap + wordmark; the content column is the
        # viewport minus the 12px page padding each side. Fox
        # height comes from the viewport height (16dvh, clamped
        # 96–140px) — narrow phones are short, so the fox is at
        # its minimum on a 320px phone.
        css = self._css()
        fox = re.search(
            r"\.bots-screen \.home-logo \.fox-logo\s*\{([^}]*)\}", css)
        fox_min, fox_mid, _, fox_max = _clamp(fox.group(1))
        word = re.search(
            r"\.bots-screen[^{]*\.home-wordmark\s*\{([^}]*)\}", css)
        word_min, word_vw, _, word_max = _clamp(word.group(1))
        motto = re.search(
            r"\.bots-screen \.bots-motto\s*\{([^}]*)\}", css)
        motto_min, motto_vw, _, motto_max = _clamp(motto.group(1))
        for width, height in ((320, 568), (360, 720), (360, 900),
                              (412, 800)):
            fox_px = min(max(fox_mid * height / 100, fox_min),
                         fox_max)
            word_px = min(max(word_vw * width / 100, word_min),
                          word_max)
            motto_px = min(max(motto_vw * width / 100, motto_min),
                           motto_max)
            content = width - 24
            hero = fox_px + 12 + 3.9 * word_px
            self.assertLessEqual(
                hero, content,
                "hero %.0fpx wider than %.0fpx content at %dx%d"
                % (hero, content, width, height))
            motto_w = 19 * 0.45 * motto_px
            column = content - fox_px - 12
            self.assertLessEqual(
                motto_w, column,
                "motto %.0fpx wider than %.0fpx column at %dx%d"
                % (motto_w, column, width, height))


class TestBotsRemakeV2Popup(UiBase):
    """The Presets popup: 8 presets, per-user stats, tap to
    create. The carousel swap and the 6-second timer are gone."""

    def _popup(self, html):
        start = html.find('id="presets-popup"')
        self.assertNotEqual(start, -1, "no presets popup")
        end = html.find("presets-hint", start)
        return html[start:end]

    def _create_preset(self, key, mode="paper"):
        self._choose_mode(mode)
        resp = self.client.post(
            "/bots/preset/%s" % key,
            data={"csrf_token": csrf(self.client, "/bots")})
        self.assertEqual(resp.status_code, 302)
        return resp.headers["Location"]

    def test_popup_present_hidden_by_default(self):
        self._choose_mode("paper")
        html = self._html("/bots")
        self.assertIn('id="presets-popup"', html)
        self.assertIn('class="overlay hidden" id="presets-popup"',
                      html)
        self.assertIn('data-overlay-open="presets-popup"', html)
        self.assertIn('data-overlay-close', html)
        self.assertIn("Tap a bot to create it", html)

    def test_no_carousel_swap_no_timer(self):
        # The old flow swapped the carousel in place and
        # auto-returned after 6s idle. Both are gone: no toggle,
        # no timer, no preset items in the carousel.
        self._choose_mode("paper")
        html = self._html("/bots")
        self.assertNotIn("data-presets-toggle", html)
        self.assertNotIn("PRESETS_IDLE_MS", html)
        self.assertNotIn("data-preset-item", html)
        self.assertNotIn("showActiveBots", html)
        js = open("tradingbot/static/ui.js").read()
        self.assertNotIn("showActiveBots", js)
        self.assertNotIn("PRESETS_IDLE_MS", js)
        css = open("tradingbot/static/style.css").read()
        self.assertNotIn(".bot-carousel [hidden]", css)
        self.assertNotIn("#active-bots-list form[data-preset-item]",
                         css)

    def test_popup_lists_exactly_eight_presets_in_order(self):
        self._choose_mode("paper")
        html = self._html("/bots")
        popup = self._popup(html)
        names = re.findall(r"<strong>([^<]+)</strong>", popup)
        expected = [p["name"] for p in preset_bots()]
        expected[expected.index("Pit Sweeper")] = "Pit Sweeper v1.0"
        self.assertEqual(names, expected)
        self.assertEqual(len(names), 8)
        # Each row is a POST form to that preset's create route,
        # with a Preset badge, a rules line and a stats line.
        for p in preset_bots():
            self.assertIn('action="/bots/preset/%s"' % p["key"], popup)
        self.assertEqual(popup.count('class="badge preset"'), 8)
        for name, rules in EXPECTED_RULES.items():
            self.assertIn(name, popup)
            self.assertIn(rules, popup)
        # No trades yet: every row shows "Win rate —", never a
        # guess and never another user's numbers.
        self.assertEqual(popup.count("Win rate —"), 8)
        self.assertNotIn("Win rate 0%", popup)
        for stats in PREVIEW_STATS:
            self.assertNotIn(stats, popup)

    def test_popup_stats_are_per_user_paper_plus_real(self):
        # Paper + real combined, for the signed-in user only:
        # 2 paper wins + 1 paper loss and 1 real win + 1 real
        # loss on Trenches = 3W · 2L, win rate 60%.
        paper_loc = self._create_preset("trenches", "paper")
        paper_id = int(paper_loc.rsplit("/", 1)[-1])
        real_loc = self._create_preset("trenches", "devnet")
        real_id = int(real_loc.rsplit("/", 1)[-1])
        self.assertNotEqual(paper_id, real_id)
        for pnl in (10.0, 5.0, -3.0):
            record_trade(self.db, self.user_id, paper_id, "GATE",
                         "sell", 100.0, 0.01, 1.0, pnl_usd=pnl,
                         mode="paper")
        for pnl in (8.0, -2.0):
            record_trade(self.db, self.user_id, real_id, "GATE",
                         "sell", 100.0, 0.01, 1.0, pnl_usd=pnl,
                         mode="real")
        self._choose_mode("paper")
        popup = self._popup(self._html("/bots"))
        trenches = popup[popup.find("Trenches"):]
        trenches = trenches[:trenches.find("</form>")]
        self.assertIn("Win rate 60% · 3W · 2L", trenches)

    def test_rex_and_trenches_stats_are_separate(self):
        # Both are category "Memecoin build" — category alone
        # would lump them together. The rules_json kind splits
        # them: a Trenches win and a Rex loss stay separate.
        t_loc = self._create_preset("trenches", "paper")
        t_id = int(t_loc.rsplit("/", 1)[-1])
        r_loc = self._create_preset("rex", "paper")
        r_id = int(r_loc.rsplit("/", 1)[-1])
        record_trade(self.db, self.user_id, t_id, "GATE", "sell",
                     100.0, 0.01, 1.0, pnl_usd=10.0, mode="paper")
        record_trade(self.db, self.user_id, r_id, "GATE", "sell",
                     100.0, 0.01, 1.0, pnl_usd=-4.0, mode="paper")
        popup = self._popup(self._html("/bots"))
        trenches = popup[popup.find("Trenches"):]
        trenches = trenches[:trenches.find("</form>")]
        self.assertIn("Win rate 100% · 1W · 0L", trenches)
        rex = popup[popup.find(">Rex<"):]
        rex = rex[:rex.find("</form>")]
        self.assertIn("Win rate 0% · 0W · 1L", rex)

    def test_popup_stats_never_include_another_user(self):
        # Another user with five Trenches wins must not move
        # this user's row: it stays "Win rate —".
        bob = self.app.test_client()
        signup(bob, "bob")
        bob_id = self.db.execute(
            "SELECT id FROM users WHERE username = 'bob'"
        ).fetchone()["id"]
        bob_bot = self.db.execute(
            "INSERT INTO bots (user_id, name, strategy, "
            "buy_size_pct, stop_loss_pct, max_open_trades, "
            "silent, mode, api_token_hash, category, rules_json) "
            "VALUES (?, 'Trenches', 'bold', 20, 7, 3, 0, 'paper', "
            "'x', 'Memecoin build', '{\"kind\": \"trenches\"}')"
        , (bob_id,)).lastrowid
        for _ in range(5):
            record_trade(self.db, bob_id, bob_bot, "GATE", "sell",
                         100.0, 0.01, 1.0, pnl_usd=10.0,
                         mode="paper")
        self._choose_mode("paper")
        popup = self._popup(self._html("/bots"))
        trenches = popup[popup.find("Trenches"):]
        trenches = trenches[:trenches.find("</form>")]
        self.assertIn("Win rate —", trenches)

    def test_tap_row_creates_bot_and_existing_goes_to_detail(self):
        # Scanner has a create route but never had a card in the
        # old preset window — the popup is its first surface.
        loc = self._create_preset("scanner", "paper")
        self.assertRegex(loc, r"^/bots/\d+$")
        bot = self.db.execute(
            "SELECT * FROM bots WHERE id = ?",
            (int(loc.rsplit("/", 1)[-1]),)).fetchone()
        # Stored names carry the mode suffix ("Scannerdemobot"
        # in paper); the page strips it for display.
        self.assertEqual(bot["name"], "Scannerdemobot")
        self.assertEqual(bot["strategy"], "bold")
        self.assertEqual(bot["buy_size_pct"], 15)
        self.assertEqual(bot["stop_loss_pct"], 7)
        self.assertEqual(bot["max_open_trades"], 3)
        # It shows in Active Bots on the page.
        html = self._html("/bots")
        self.assertIn("Scanner", html)
        self.assertIn("Active Bots • 1", html)
        # Creating again goes to the same existing bot — no
        # duplicate.
        loc2 = self._create_preset("scanner", "paper")
        self.assertEqual(loc2, loc)
        count = self.db.execute(
            "SELECT COUNT(*) AS n FROM bots WHERE user_id = ? "
            "AND name = 'Scannerdemobot' AND mode = 'paper'",
            (self.user_id,)).fetchone()["n"]
        self.assertEqual(count, 1)

    def test_no_hardcoded_picture_numbers_in_source(self):
        # The preview's example numbers must never be literals
        # in the app source — the popup renders live stats only.
        sources = (
            open("tradingbot/templates/bots.html").read(),
            open("tradingbot/routes.py").read(),
            open("tradingbot/ledger.py").read(),
            open("tradingbot/static/style.css").read(),
        )
        for stats in PREVIEW_STATS:
            for src in sources:
                self.assertNotIn(stats, src)


class TestBotsRemakeV2StatsHelper(UiBase):
    """The per-user stats helper itself: paper + real combined,
    Rex/Trenches split by kind, never site-wide."""

    def _create_preset(self, key, mode="paper"):
        self._choose_mode(mode)
        resp = self.client.post(
            "/bots/preset/%s" % key,
            data={"csrf_token": csrf(self.client, "/bots")})
        self.assertEqual(resp.status_code, 302)
        return resp.headers["Location"]

    def test_helper_combines_modes_and_ignores_break_even(self):
        self._choose_mode("paper")
        loc = self._create_preset("trenches", "paper")
        bot_id = int(loc.rsplit("/", 1)[-1])
        # A buy never counts; a break-even sell counts as
        # neither win nor loss; a sell with no P&L never counts.
        record_trade(self.db, self.user_id, bot_id, "GATE", "buy",
                     100.0, 0.01, 1.0, pnl_usd=None, mode="paper")
        record_trade(self.db, self.user_id, bot_id, "GATE", "sell",
                     100.0, 0.01, 1.0, pnl_usd=0.0, mode="paper")
        record_trade(self.db, self.user_id, bot_id, "GATE", "sell",
                     100.0, 0.01, 1.0, pnl_usd=None, mode="paper")
        record_trade(self.db, self.user_id, bot_id, "GATE", "sell",
                     100.0, 0.01, 1.0, pnl_usd=10.0, mode="paper")
        record_trade(self.db, self.user_id, bot_id, "GATE", "sell",
                     100.0, 0.01, 1.0, pnl_usd=-4.0, mode="real")
        out = user_preset_wl_summary(self.db, self.user_id,
                                     "Memecoin build", "trenches")
        self.assertEqual(out["trades"], 3)
        self.assertEqual(out["wins"], 1)
        self.assertEqual(out["losses"], 1)
        self.assertAlmostEqual(out["win_rate"], 0.5)
        self.assertAlmostEqual(out["net_pnl_usd"], 6.0)

    def test_helper_returns_none_rate_with_no_decided_trades(self):
        out = user_preset_wl_summary(self.db, self.user_id,
                                     "Memecoin build", "rex")
        self.assertEqual(out["trades"], 0)
        self.assertIsNone(out["win_rate"])

    def test_bots_route_never_uses_site_wide_helper(self):
        # The /bots preset stats must come from the per-user
        # helper — kind_wl_summary sums ALL users and must not
        # be used for a user's own stats.
        src = open("tradingbot/routes.py").read()
        start = src.find("def bots():")
        self.assertNotEqual(start, -1, "no bots() route")
        end = src.find('return render_template("bots.html"',
                       start)
        fn = src[start:end]
        self.assertIn("user_preset_wl_summary", fn)
        self.assertNotIn("kind_wl_summary", fn)
        self.assertNotIn("paper_wl", fn)


if __name__ == "__main__":
    unittest.main()
