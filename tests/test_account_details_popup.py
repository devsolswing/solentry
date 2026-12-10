"""Account details popup (James, 2026-12-10): the Account details
row in Settings opens a popup in the photo's format — dark card,
thin gold border, red fox in a gold-ringed circle, big username,
then Username / Signer Bot ID / Member Since rows and the
SECURE • PRIVATE • TRUSTED footer. Every value is the signed-in
user's real data: the real username, the real 8-digit signer bot
ID, and the real users.created_at date. The photo's example
values ("Alex Rivera", "SB-88421-X9", "March 14, 2023") never
appear. The popup opens ONLY from the Account details tap.
"""

import re
import sqlite3
import tempfile
import unittest
from datetime import datetime

from helpers import login, make_client, signup


class TestAccountDetailsPopup(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app, self.client = make_client(self.tmp.name)
        signup(self.client, "settest", "password123")

    def tearDown(self):
        self.tmp.cleanup()

    def db(self):
        conn = self.app.config["DB"]
        conn.row_factory = sqlite3.Row
        return conn

    def settings_html(self):
        return self.client.get("/settings").get_data(as_text=True)

    def popup_html(self):
        html = self.settings_html()
        start = html.find('id="account-details-popup"')
        self.assertNotEqual(start, -1, "popup missing from Settings")
        return html[start:]

    def test_popup_present_hidden_with_real_data(self):
        html = self.settings_html()
        popup = self.popup_html()
        # Hidden by default: the markup carries the hidden
        # attribute, so nothing opens on page load.
        self.assertIn('id="account-details-popup" class="account-popup" hidden',
                      html)
        # Real username, big and in the rows.
        self.assertIn("settest", popup)
        # Real join date from users.created_at, "Month D, YYYY".
        row = self.db().execute(
            "SELECT created_at FROM users WHERE username = ?",
            ("settest",)).fetchone()
        created = datetime.strptime(row["created_at"][:19],
                                    "%Y-%m-%d %H:%M:%S")
        expected = f"{created.strftime('%B')} {created.day}, {created.year}"
        self.assertIn(expected, popup)
        # Row labels in the photo's format.
        self.assertIn("Username", popup)
        self.assertIn("Signer Bot ID", popup)
        self.assertIn("Member Since", popup)
        self.assertIn("SECURE", popup)
        self.assertIn("PRIVATE", popup)
        self.assertIn("TRUSTED", popup)
        # The fox is the repo's red fox, not a new image.
        self.assertIn("fox-red-480.jpg", popup)

    def test_signer_bot_id_is_the_real_8_digit_id(self):
        from tradingbot.signing_bot import ensure_signing_bot
        conn = self.db()
        user_id = conn.execute(
            "SELECT id FROM users WHERE username = ?",
            ("settest",)).fetchone()["id"]
        bot = ensure_signing_bot(conn, user_id)
        popup = self.popup_html()
        self.assertRegex(bot["support_id"], r"^\d{8}$")
        self.assertIn(bot["support_id"], popup)

    def test_no_signing_bot_yet_says_so_plainly(self):
        # Every account gets a signing bot at signup, so delete the
        # row to exercise the fallback: no invented ID, just words.
        conn = self.db()
        conn.execute("DELETE FROM signing_bots")
        conn.commit()
        popup = self.popup_html()
        self.assertIn("Not set up yet", popup)

    def test_photo_example_values_never_appear(self):
        html = self.settings_html()
        for example in ("Alex Rivera", "SB-88421-X9", "March 14, 2023"):
            self.assertNotIn(example, html,
                             f"photo example leaked into page: {example}")

    def test_row_opens_the_popup(self):
        html = self.settings_html()
        self.assertIn("data-account-details-open", html)
        self.assertIn("data-account-details-close", html)
        # The row still links to #account-details as its no-JS
        # fallback (the Personal Details section below).
        self.assertIn('href="#account-details"', html)
        self.assertIn('id="account-details"', html)

    def test_popup_css_hides_when_hidden(self):
        css = self.client.get("/static/style.css").get_data(as_text=True)
        # Without this the display:flex popup could never hide
        # (the 2026-11-23 lockout).
        self.assertIn(".account-popup[hidden]", css)
        self.assertRegex(css, r"\.account-popup\[hidden\]\s*\{\s*display:\s*none")

    def test_settings_still_requires_login(self):
        other = self.app.test_client()
        resp = other.get("/settings", follow_redirects=False)
        self.assertEqual(resp.status_code, 302)


if __name__ == "__main__":
    unittest.main()
