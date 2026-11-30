"""Settings concept (2026-11-29, owner): the Settings page as a list
of seven options, same concept as Page 13 — big fox + "Still on the
$GATE?" header, rounded rows, every row landing on a real page or
section. Support is its own page (/support) where a message really
saves; Reset password is the change-password form in Settings —
there was no in-Settings password reset before this build. Nothing
that was on Settings before is gone: every old section is still
reachable from its row.
"""

import sqlite3
import tempfile
import unittest

from helpers import csrf, login, make_client, signup

ROWS = [
    ("Account details", "#account-details"),
    ("Recovery question", "#recovery-question"),
    ("Passkeys", "#passkeys"),
    ("Promo code", "#promo-code"),
    ("Wallet", "#wallet-backup"),
    ("Support", "/support"),
    ("Reset password", "#reset-password"),
]

ANCHORS = ["account-details", "recovery-question", "passkeys",
           "promo-code", "signing-bot", "wallet-backup",
           "reset-password"]


class SettingsConceptBase(unittest.TestCase):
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


class TestSettingsRows(SettingsConceptBase):
    def test_all_seven_rows_present_with_real_destinations(self):
        html = self.client.get("/settings").get_data(as_text=True)
        for title, href in ROWS:
            self.assertIn(title, html, f"row missing: {title}")
            self.assertIn(f'href="{href}"', html,
                          f"row {title} does not link to {href}")
        for anchor in ANCHORS:
            self.assertIn(f'id="{anchor}"', html,
                          f"anchor missing: #{anchor}")
        # The Support row's page really exists.
        self.assertEqual(self.client.get("/support").status_code, 200)

    def test_header_is_the_page13_concept_header(self):
        for path in ("/settings", "/support"):
            html = self.client.get(path).get_data(as_text=True)
            self.assertIn("fox-gold-480.jpg", html)
            self.assertIn("Still on the $GATE?", html)
            self.assertIn("wallet-concept-header", html)

    def test_no_concept_image_anywhere(self):
        for path in ("/settings", "/support"):
            html = self.client.get(path).get_data(as_text=True)
            self.assertNotIn(".webp", html)
            self.assertNotIn("media-generation", html)
            self.assertNotIn("concept-v", html)

    def test_every_pre_existing_section_still_reachable(self):
        html = self.client.get("/settings").get_data(as_text=True)
        for section in ("Personal Details", "Recovery question",
                        "Passkeys", "Promo code", "Signing bot",
                        "Wallet backup"):
            self.assertIn(section, html, f"section gone: {section}")
        self.assertIn("settest", html)
        self.assertIn("Support ID:", html)
        self.assertIn("Log out", html)

    def test_settings_requires_login(self):
        other = self.app.test_client()
        resp = other.get("/settings", follow_redirects=False)
        self.assertEqual(resp.status_code, 302)
        resp = other.get("/support", follow_redirects=False)
        self.assertEqual(resp.status_code, 302)


class TestSupportPage(SettingsConceptBase):
    def test_post_saves_message_and_shows_it_back(self):
        token = csrf(self.client, "/support")
        resp = self.client.post("/support", data={
            "csrf_token": token, "topic": "General help",
            "message": "My bot will not start, please help.",
        }, follow_redirects=False)
        self.assertEqual(resp.status_code, 302)
        conn = self.db()
        row = conn.execute(
            "SELECT topic, message, status, username "
            "FROM support_messages").fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(row["topic"], "General help")
        self.assertEqual(row["message"],
                         "My bot will not start, please help.")
        self.assertEqual(row["status"], "open")
        self.assertEqual(row["username"], "settest")
        html = self.client.get("/support").get_data(as_text=True)
        self.assertIn("Message sent", html)
        self.assertIn("My bot will not start, please help.", html)
        self.assertIn("General help", html)

    def test_post_rejects_empty_message_and_bad_topic(self):
        token = csrf(self.client, "/support")
        self.client.post("/support", data={
            "csrf_token": token, "topic": "General help",
            "message": "   ",
        }, follow_redirects=False)
        self.client.post("/support", data={
            "csrf_token": token, "topic": "Not a topic",
            "message": "Hello?",
        }, follow_redirects=False)
        conn = self.db()
        count = conn.execute(
            "SELECT COUNT(*) FROM support_messages").fetchone()[0]
        self.assertEqual(count, 0)


class TestChangePassword(SettingsConceptBase):
    def _change(self, current, new, confirm):
        return self.client.post("/settings/change-password", data={
            "csrf_token": csrf(self.client, "/settings"),
            "current_password": current,
            "new_password": new,
            "confirm_password": confirm,
        }, follow_redirects=False)

    def test_success_changes_password(self):
        resp = self._change("password123", "newpass123", "newpass123")
        self.assertEqual(resp.status_code, 302)
        html = self.client.get("/settings").get_data(as_text=True)
        self.assertIn("Password changed", html)
        # New password signs in; the old one no longer does.
        fresh = self.app.test_client()
        ok = login(fresh, "settest", "newpass123")
        self.assertIn("/wallet", ok.headers.get("Location", ""))
        stale = self.app.test_client()
        bad = login(stale, "settest", "password123")
        self.assertNotIn("/wallet", bad.headers.get("Location", ""))

    def test_wrong_current_password_changes_nothing(self):
        self._change("wrongpass", "newpass123", "newpass123")
        fresh = self.app.test_client()
        ok = login(fresh, "settest", "password123")
        self.assertIn("/wallet", ok.headers.get("Location", ""))

    def test_short_and_mismatched_new_passwords_rejected(self):
        self._change("password123", "short", "short")
        self._change("password123", "newpass123", "different123")
        fresh = self.app.test_client()
        ok = login(fresh, "settest", "password123")
        self.assertIn("/wallet", ok.headers.get("Location", ""))


if __name__ == "__main__":
    unittest.main()
