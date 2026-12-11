"""Promo code popup (James, 2026-12-10): the Promo code row in
Settings opens a popup in the photo's format — dark card, thin
gold border, red fox in a gold-ringed circle, "Promo code" title
in the same big white bold font as the other popups' titles,
the "Home of the $GATE" motto under it in that same font, one
empty gold-bordered input labelled "Promo code", a gold Redeem
button, and the SECURE • PRIVATE • TRUSTED footer. The input
starts EMPTY — no code value is ever pre-filled or hinted at.
Redeem posts to the same /settings/promo-code route as the
inline form, so an invalid or already-used code shows the same
generic error and a valid code credits its trades the same way.
"""

import re
import sqlite3
import tempfile
import unittest

import tradingbot.gate_fuel as gate_fuel_mod
from helpers import csrf, make_client, signup


class TestPromoCodePopup(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app, self.client = make_client(self.tmp.name)
        signup(self.client, "alice")
        self.db = self.app.config["DB"]
        self.user_id = self.db.execute(
            "SELECT id FROM users WHERE username = 'alice'"
        ).fetchone()["id"]

    def tearDown(self):
        self.tmp.cleanup()

    def settings_html(self):
        return self.client.get("/settings").get_data(as_text=True)

    def popup_html(self):
        html = self.settings_html()
        start = html.find('id="promo-code-popup"')
        self.assertNotEqual(start, -1, "popup missing from Settings")
        return html[start:]

    def _redeem(self, code):
        token = csrf(self.client, "/settings")
        return self.client.post("/settings/promo-code", data={
            "csrf_token": token, "code": code}, follow_redirects=True)

    def _fuel(self):
        return gate_fuel_mod.get_fuel(self.db, self.user_id)[
            "trades_remaining"]

    def test_popup_present_hidden_with_title_motto_and_footer(self):
        html = self.settings_html()
        popup = self.popup_html()
        # Hidden by default: the markup carries the hidden
        # attribute, so nothing opens on page load.
        self.assertIn('id="promo-code-popup" class="account-popup" hidden',
                      html)
        self.assertIn("Promo code", popup)
        # The motto sits under the title, in the same font.
        self.assertIn("Home of the $GATE", popup)
        self.assertIn("SECURE", popup)
        self.assertIn("PRIVATE", popup)
        self.assertIn("TRUSTED", popup)
        # The fox is the repo's red fox, not a new image.
        self.assertIn("fox-red-480.jpg", popup)

    def test_input_starts_empty_with_neutral_placeholder(self):
        popup = self.popup_html()
        code_input = re.search(r'<input[^>]*name="code"[^>]*>', popup)
        self.assertIsNotNone(code_input, "promo code input missing")
        tag = code_input.group(0)
        self.assertNotIn("value=", tag)
        self.assertIn('placeholder="Enter your promo code"', tag)

    def test_no_hardcoded_code_values_in_popup(self):
        popup = self.popup_html()
        # The seeded codes are real values — they must never be
        # baked into the popup markup (the inline form below still
        # carries its own pre-existing placeholder; this test
        # scopes to the popup only).
        for code in ("BetaGate1994", "Still on the gate"):
            self.assertNotIn(code, popup,
                             f"code value leaked into popup: {code}")

    def test_row_opens_the_popup(self):
        html = self.settings_html()
        self.assertIn("data-promo-code-open", html)
        self.assertIn("data-promo-code-close", html)
        # The row still links to #promo-code as its no-JS
        # fallback (the inline section below).
        self.assertIn('href="#promo-code"', html)
        self.assertIn('id="promo-code"', html)

    def test_redeem_form_wires_to_existing_route(self):
        popup = self.popup_html()
        self.assertIn('action="/settings/promo-code"', popup)
        self.assertIn('name="code"', popup)
        self.assertIn("Redeem code", popup)
        redeem = re.search(
            r'<button[^>]*class="btn big promo-popup-redeem"[^>]*>',
            popup)
        self.assertIsNotNone(redeem, "gold Redeem button missing")
        self.assertIn('type="submit"', redeem.group(0))

    def test_motto_uses_the_same_font_as_the_title(self):
        css = self.client.get("/static/style.css").get_data(as_text=True)
        motto_css = re.search(r"\.account-popup-motto\s*\{[^}]*\}", css)
        self.assertIsNotNone(motto_css, "motto CSS missing")
        self.assertIn("font-weight: 800", motto_css.group(0))
        self.assertIn("color: #fff", motto_css.group(0))
        title_css = re.search(r"\.account-popup-name\s*\{[^}]*\}", css)
        self.assertIn("font-weight: 800", title_css.group(0))
        self.assertIn("color: #fff", title_css.group(0))

    def test_invalid_code_shows_existing_error(self):
        before = self._fuel()
        resp = self._redeem("no-such-code-at-all")
        self.assertIn("Invalid or already used code.",
                      resp.get_data(as_text=True))
        self.assertEqual(self._fuel(), before)

    def test_valid_code_credits_trades(self):
        # The seeded per-account code (mirrors
        # test_promo_codes.py) — the popup posts to the same
        # route, so redeeming through it credits the same way.
        before = self._fuel()
        resp = self._redeem("Still on the gate")
        html = resp.get_data(as_text=True)
        self.assertIn("Promo code accepted", html)
        self.assertIn("50 trades added", html)
        self.assertEqual(self._fuel(), before + 50)


if __name__ == "__main__":
    unittest.main()
