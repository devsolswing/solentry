"""Preset bots on Page 6 (Bots) — the owner's spec (2026-11-11),
rebuilt as a popup in the v2 remake (James, 2026-12-08).

- A Preset button sits in the bot-actions row (same action-btn
  style as Add Bot / Edit Bot) and opens a POPUP listing each
  preset with the signed-in user's own stats (win rate % and
  W/L, paper + real combined). Tapping a row POSTs to that
  preset's create route, which creates the bot (or goes to the
  existing one) and lands on the bot details page, where it
  shows in Active Bots. The old carousel swap and the 6-second
  idle timer are GONE — there is no data-presets-toggle, no
  PRESETS_IDLE_MS, no preset items in the carousel.
- The popup rows are BUTTONS ONLY (owner, 2026-11-11 ~10:31
  PST, structure corrected ~10:43 PST): one button per preset,
  no description, no rules text, no notes. Each looks identical
  to an active bot card (icon, name, gold Preset pill, its
  rules line and its stats line). SEVEN buttons — Clyde,
  Trenches, Scanner, Gnat, Pit Sweeper, Middy and Rex.
  Scanner has a create route but never had a card in the old
  preset window; the popup is its first surface.
- Clyde (owner's exact rules): scan the pump.fun trenches every
  30 seconds; hard minimum market cap $45,000 CAD; top-10 wallets
  under 12% of supply; entry is a Z-score (buy pressure 2.5
  standard deviations over the trailing average) plus a velocity
  shift; hard 4% stop loss; take profit 10-30% baseline,
  31-1000% for confirmed runners; swap underperformers for
  higher-velocity runners regardless of P&L.
- The engine has no Z-score field, no velocity-swap rule, and no
  pre-buy top-10 screen — those live in the preset data
  (rules.py), never pretended to be enforced. The engine
  enforces the closest available signals: 5% gain in
  3 minutes for entry, the 12% top-10 share as a sell on held
  coins, and the market-cap bar in its USD field (stricter than
  $45,000 CAD).
No SOL moves in these tests; real execution is a recording mock.
"""

import json
import re
import unittest

from helpers import csrf
from test_ui_rebuild import UiBase
from tradingbot.rules import (clyde_ruleset, preset_bots,
                              validate_ruleset)


class TestBotsPresets(UiBase):
    def _popup(self, html):
        start = html.find('id="presets-popup"')
        self.assertNotEqual(start, -1, "no presets popup")
        end = html.find("presets-hint", start)
        return html[start:end]

    def test_preset_button_present_same_style_as_add_bot(self):
        self._choose_mode("paper")
        html = self._html("/bots")
        self.assertIn("Presets", html)
        # The button opens the popup (v2 remake) — no carousel
        # toggle any more.
        self.assertIn('data-overlay-open="presets-popup"', html)
        self.assertNotIn("data-presets-toggle", html)
        self.assertNotIn('aria-controls="preset-list"', html)
        # Same sizing class as Add Bot / Edit Bot.
        m = re.search(r'class="([^"]*action-btn[^"]*)"[^>]*>Presets',
                      html)
        self.assertIsNotNone(m, "Presets button not found")
        self.assertIn("action-btn", m.group(1).split())

    def test_no_carousel_swap_no_idle_timer(self):
        """The old flow swapped the carousel in place and
        auto-returned after 6s idle. Both are gone in the v2
        remake (James, 2026-12-08): the preset rows live in the
        popup only, never in the carousel."""
        self._choose_mode("paper")
        html = self._html("/bots")
        self.assertNotIn("data-preset-item", html)
        self.assertNotIn("PRESETS_IDLE_MS", html)
        self.assertNotIn("showActiveBots", html)
        self.assertNotIn("setCarouselItems", html)
        self.assertNotIn("data-presets-title", html)
        self.assertNotIn("data-active-title", html)
        js = open("tradingbot/static/ui.js").read()
        self.assertNotIn("showActiveBots", js)
        self.assertNotIn("PRESETS_IDLE_MS", js)
        css = open("tradingbot/static/style.css").read()
        self.assertNotIn(".bot-carousel [hidden]", css)
        self.assertNotIn("data-preset-item", css)

    def test_preset_popup_is_eight_buttons(self):
        """Owner (2026-11-11) + Gnat (2026-11-21) + Pit Sweeper
        (2026-11-23) + Middy (2026-11-24) + Trenches returned
        (2026-11-24) + Rex (2026-12-03) + Scanner's first card
        (v2 remake, 2026-12-08) + Atom Agent (2026-12-11): the
        popup is BUTTONS ONLY — no description, no rules text,
        no notes. Eight buttons, Clyde, Trenches, Scanner,
        Gnat, Pit Sweeper, Middy, Rex and Atom Agent, each like
        an active bot card (icon, name, gold
        Preset pill, rules line, stats line), each POSTing to
        create its preset."""
        self._choose_mode("paper")
        html = self._html("/bots")
        # The preset rows live in the popup only — never in the
        # carousel, and there is no separate preset list element.
        self.assertNotIn("preset-list", html)
        popup = self._popup(html)
        # Eight POST forms, to the eight create routes — in the
        # preset_bots() order.
        self.assertEqual(popup.count("<form"), 8)
        for key in ("clyde", "trenches", "scanner", "gnat", "pit",
                    "middy", "rex", "atom"):
            self.assertIn('action="/bots/preset/%s"' % key, popup)
        order = [popup.find('action="/bots/preset/%s"' % key)
                 for key in ("clyde", "trenches", "scanner", "gnat",
                             "pit", "middy", "rex", "atom")]
        self.assertEqual(order, sorted(order),
                         "preset rows out of order")
        # The button IS the card: same classes as a bot card.
        m = re.search(r'<button class="([^"]*)" type="submit"',
                      popup)
        self.assertIsNotNone(m, "Clyde button not found")
        self.assertIn("card", m.group(1).split())
        self.assertIn("bot-card", m.group(1).split())
        # Identical to the Moonshot card: 🔥 icon, name, chevron.
        self.assertIn("🔥", popup)
        self.assertIn("<strong>Clyde</strong>", popup)
        self.assertIn("bot-arrow", popup)
        # Trenches' card: 📈 icon, name, same gold Preset pill.
        self.assertIn("📈", popup)
        self.assertIn("<strong>Trenches</strong>", popup)
        # Scanner's card: 🎯 icon, name — its first surface.
        self.assertIn("🎯", popup)
        self.assertIn("<strong>Scanner</strong>", popup)
        # Gnat's card: 🦟 icon, name, same gold Preset pill.
        self.assertIn("🦟", popup)
        self.assertIn("<strong>Gnat</strong>", popup)
        # Pit Sweeper's card: ⛏️ icon, name tag with the active
        # version, same gold Preset pill.
        self.assertIn("⛏️", popup)
        self.assertIn("<strong>Pit Sweeper v1.0</strong>", popup)
        # Gold Preset pill — never "Active" / "Silent ON": no bot
        # exists yet.
        self.assertIn('badge preset">Preset<', popup)
        self.assertNotIn("Silent ON", popup)
        self.assertNotIn("● Active", popup)
        # The rules lines, same format as a bot card.
        self.assertIn("bold · Buy 15% · Stop 4% · Max 3", popup)
        self.assertIn("bold · Buy 20% · Stop 7% · Max 3", popup)
        self.assertIn("bold · Buy 15% · Stop 7% · Max 3", popup)
        self.assertIn("bold · Buy 18% · Stop 18% · Max 3", popup)
        self.assertIn("bold · Buy 20% · Stop 1% · Max 2", popup)
        self.assertIn("bold · Buy 25% · Stop 4.9% · Max 1", popup)
        self.assertIn("bold · Buy 20% · Stop 5.5% · Max 2", popup)
        # No bot-yet lines, no description of any kind.
        self.assertNotIn("ID:", popup)
        self.assertNotIn("Created:", popup)
        self.assertNotIn("preset-rules", popup)
        self.assertNotIn("preset-note", popup)
        self.assertNotIn("preset-card", popup)
        self.assertNotIn("data-preset=", popup)
        # None of the rules text survives in the popup.
        self.assertNotIn("30 seconds", popup)
        self.assertNotIn("$45,000", popup)
        self.assertNotIn("2.5 standard deviations", popup)
        self.assertNotIn("velocity-swap", popup)

    def test_preset_row_same_card_styling(self):
        """A preset row takes the same card styling as a bot
        card (no outer wrapper, no second card border): the
        button fills its form and carries the card styling
        (same .card + .bot-card as an active bot card)."""
        self._choose_mode("paper")
        self._html("/bots")
        css = open("tradingbot/static/style.css").read()
        # No preset-window styling left at all.
        self.assertNotIn("bots-presets", css)
        self.assertNotIn("preset-list", css)
        # The popup rows are styled as cards in a list.
        self.assertIn(".presets-list", css)
        self.assertIn(".preset-row", css)
        # The <button> UA chrome is reset so it renders like the
        # <a class="card bot-card">.
        self.assertIn("button.bot-card", css)
        self.assertRegex(css,
                         r"button\.bot-card\s*\{[^}]*font:\s*inherit")
        self.assertRegex(css,
                         r"button\.bot-card\s*\{[^}]*text-align:\s*left")
        self.assertRegex(css,
                         r"button\.bot-card\s*\{[^}]*cursor:\s*pointer")
        # Gold Preset pill.
        self.assertRegex(css, r"\.badge\.preset\s*\{[^}]*#ffd700")
        # The button still gets the card look from the shared
        # classes (gold border, dark background).
        self.assertRegex(css, r"\.card\s*\{[^}]*#ffb300")

    def test_clyde_ruleset_validates(self):
        cleaned, err = validate_ruleset(clyde_ruleset())
        self.assertIsNone(err, err)
        self.assertEqual(cleaned["kind"], "scanner")
        self.assertEqual(cleaned["scan_interval_seconds"], 30)
        self.assertEqual(cleaned["top10_rug"]["concentration_pct"], 12.0)
        self.assertEqual(cleaned["buy_filter"]["min_market_cap_usd"],
                         45000.0)
        self.assertEqual(cleaned["trailing_stop_pct"], 4.0)
        # Baseline ladder stays inside 10-30%.
        self.assertEqual(
            [r["profit_pct"] for r in cleaned["sell_ladder"]],
            [10.0, 20.0, 30.0])
        # Runner ladder stays inside 31-1000%.
        self.assertEqual(
            [r["profit_pct"] for r in cleaned["trending_ladder"]],
            [31.0, 100.0, 500.0, 1000.0])

    def test_preset_bots_order(self):
        names = [p["name"] for p in preset_bots()]
        self.assertEqual(names, ["Clyde", "Trenches", "Scanner",
                                 "Gnat", "Pit Sweeper", "Middy", "Rex",
                                 "Atom Agent"])

    def test_create_clyde_from_preset(self):
        self._choose_mode("paper")
        resp = self.client.post(
            "/bots/preset/clyde",
            data={"csrf_token": csrf(self.client, "/bots")})
        self.assertEqual(resp.status_code, 302)
        row = self.db.execute(
            "SELECT * FROM bots WHERE user_id = ? AND name = 'Clydedemobot'",
            (self.user_id,)).fetchone()
        self.assertIsNotNone(row, "Clyde bot was not created")
        # Clyde's hard numbers, on the bot and in its rules.
        self.assertEqual(row["stop_loss_pct"], 4.0)
        self.assertEqual(row["mode"], "paper")
        self.assertEqual(row["silent"], 0)
        self.assertEqual(row["platform"], "pump.fun")
        rules = json.loads(row["rules_json"])
        self.assertEqual(rules["kind"], "scanner")
        self.assertEqual(rules["scan_interval_seconds"], 30)
        self.assertEqual(rules["top10_rug"]["concentration_pct"], 12.0)
        self.assertEqual(rules["buy_filter"]["min_market_cap_usd"],
                         45000.0)
        self.assertEqual(rules["trailing_stop_pct"], 4.0)
        self.assertEqual(
            [r["profit_pct"] for r in rules["sell_ladder"]],
            [10.0, 20.0, 30.0])
        self.assertEqual(
            [r["profit_pct"] for r in rules["trending_ladder"]],
            [31.0, 100.0, 500.0, 1000.0])
        # The created bot's rules validate — the loop can run them.
        cleaned, err = validate_ruleset(rules)
        self.assertIsNone(err, err)
        # Lands on the new bot's detail page.
        self.assertIn("/bots/", resp.headers.get("Location", ""))

    def test_create_clyde_twice_goes_to_existing(self):
        self._choose_mode("paper")
        self.client.post(
            "/bots/preset/clyde",
            data={"csrf_token": csrf(self.client, "/bots")})
        resp = self.client.post(
            "/bots/preset/clyde",
            data={"csrf_token": csrf(self.client, "/bots")})
        self.assertEqual(resp.status_code, 302)
        rows = self.db.execute(
            "SELECT id FROM bots WHERE user_id = ? AND name = 'Clydedemobot'",
            (self.user_id,)).fetchall()
        self.assertEqual(len(rows), 1, "duplicate Clyde bot created")


if __name__ == "__main__":
    unittest.main()
