"""Passkeys popup (James, 2026-12-10): the Passkeys row in Settings
opens a popup in the photo's format — dark card, thin gold border,
red fox in a gold-ringed circle, "Passkeys" title, the signed-in
user's real username (display-only), one row per ACTUAL registered
passkey, a big yellow "+ Add Passkey" button, and the SECURE •
PRIVATE • TRUSTED footer. No device name is stored anywhere, so
each row shows "Passkey <first 12 of credential_id>…" plus the
real added date ("Added on Dec 2024") — the photo's "MacBook
Pro" / "iPhone 15" / "user@example.com" never appear. "+ Add
Passkey" starts the app's existing WebAuthn registration
(passkey.js); press-and-hold on a row reveals a delete confirm
for that passkey only (the existing delete route has no confirm
of its own, so the popup adds one). The popup opens ONLY from
the Passkeys tap.
"""

import sqlite3
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

from helpers import csrf, login, make_client, signup
from webauthn.helpers import bytes_to_base64url

FAKE_CREDENTIAL_ID = b"fake-credential-id-1"
FAKE_PUBLIC_KEY = b"fake-public-key-bytes"
FAKE_CREDENTIAL_ID_2 = b"fake-credential-id-2"


def _fake_registration(*args, **kwargs):
    return SimpleNamespace(
        credential_id=FAKE_CREDENTIAL_ID,
        credential_public_key=FAKE_PUBLIC_KEY,
        sign_count=0)


class TestPasskeysPopup(unittest.TestCase):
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
        start = html.find('id="passkeys-popup"')
        self.assertNotEqual(start, -1, "popup missing from Settings")
        return html[start:]

    def register_passkey(self):
        with mock.patch("tradingbot.routes.verify_registration_response",
                        _fake_registration):
            token = csrf(self.client, "/settings")
            resp = self.client.post(
                "/settings/passkey/register/begin",
                json={"csrf_token": token})
            self.assertEqual(resp.status_code, 200)
            token = csrf(self.client, "/settings")
            resp = self.client.post(
                "/settings/passkey/register/finish", json={
                    "csrf_token": token,
                    "credential": {
                        "id": bytes_to_base64url(FAKE_CREDENTIAL_ID),
                        "rawId": bytes_to_base64url(FAKE_CREDENTIAL_ID),
                        "type": "public-key",
                        "response": {"clientDataJSON": "AAAA",
                                     "attestationObject": "AAAA"}},
                    "transports": ["internal"]})
            self.assertEqual(resp.status_code, 200)
            self.assertTrue(resp.get_json()["ok"])

    def test_popup_present_hidden_with_real_data(self):
        html = self.settings_html()
        popup = self.popup_html()
        # Hidden by default: the markup carries the hidden
        # attribute, so nothing opens on page load.
        self.assertIn('id="passkeys-popup" class="account-popup" hidden',
                      html)
        # Title, username (display-only), footer in the photo's
        # format — the real signed-in username, not an example.
        self.assertIn("Passkeys", popup)
        self.assertIn("settest", popup)
        self.assertIn("Your Passkeys", popup)
        self.assertIn("SECURE", popup)
        self.assertIn("PRIVATE", popup)
        self.assertIn("TRUSTED", popup)
        # The fox is the repo's red fox, not a new image.
        self.assertIn("fox-red-480.jpg", popup)
        # Big yellow Add button, wired to the existing
        # registration flow (passkey.js binds [data-passkey-register]).
        self.assertIn("+ Add Passkey", popup)
        self.assertIn('id="passkeys-popup-add-btn"', popup)
        self.assertIn("data-passkey-register", popup)
        self.assertIn("passkeys-popup-add", popup)

    def test_passkey_row_shows_real_credential_and_date(self):
        self.register_passkey()
        # Pin the added date so the formatted value is exact.
        conn = self.db()
        conn.execute(
            "UPDATE passkey_credentials SET created_at = ?",
            ("2024-12-05 10:00:00",))
        conn.commit()
        popup = self.popup_html()
        short_id = bytes_to_base64url(FAKE_CREDENTIAL_ID)[:12]
        self.assertIn(f"Passkey {short_id}…", popup)
        self.assertIn("Added on Dec 2024", popup)

    def test_no_passkeys_shows_empty_state(self):
        popup = self.popup_html()
        self.assertIn("No passkeys registered yet.", popup)
        self.assertIn("+ Add Passkey", popup)

    def test_photo_example_values_never_appear(self):
        html = self.settings_html()
        # Device names and the example email are concept-image
        # fiction: no device name is stored anywhere, and the
        # username is the real signed-in one.
        for example in ("user@example.com", "MacBook Pro", "iPhone 15"):
            self.assertNotIn(example, html,
                             f"photo example leaked into page: {example}")

    def test_row_opens_the_popup(self):
        html = self.settings_html()
        self.assertIn("data-passkeys-open", html)
        self.assertIn("data-passkeys-close", html)
        # The row still links to #passkeys as its no-JS fallback
        # (the Passkeys section below).
        self.assertIn('href="#passkeys"', html)
        self.assertIn('id="passkeys"', html)

    def test_add_button_wires_to_existing_registration(self):
        html = self.settings_html()
        # Both Add buttons (popup and the inline section below)
        # carry the same attribute, and passkey.js binds that
        # attribute — the popup starts the existing ceremony,
        # it does not invent a new one.
        self.assertIn('id="passkey-register-btn"', html)
        self.assertIn('id="passkeys-popup-add-btn"', html)
        js = self.client.get("/static/passkey.js").get_data(as_text=True)
        self.assertIn("[data-passkey-register]", js)
        self.assertIn("/settings/passkey/register/begin", js)
        self.assertIn("/settings/passkey/register/finish", js)

    def test_long_press_reveals_delete_confirm(self):
        self.register_passkey()
        popup = self.popup_html()
        row_id = self.db().execute(
            "SELECT id FROM passkey_credentials").fetchone()["id"]
        # The row carries the long-press hook; the confirm bar
        # starts hidden and posts to the EXISTING delete route.
        self.assertIn("data-passkey-row", popup)
        self.assertIn("Delete this passkey?", popup)
        self.assertIn(
            f"/settings/passkey/{row_id}/delete", popup)
        self.assertIn("data-passkey-cancel", popup)
        self.assertIn('class="passkeys-popup-confirm" hidden', popup)
        # The row itself is not a link and has no click action —
        # a plain tap does nothing.
        self.assertNotIn("data-passkey-row href", popup)

    def test_delete_removes_only_that_passkey(self):
        self.register_passkey()
        conn = self.db()
        # A second credential, stored directly: the mocked
        # ceremony always returns the same credential ID, and
        # credential_id is UNIQUE.
        conn.execute(
            "INSERT INTO passkey_credentials "
            "(user_id, credential_id, public_key, sign_count, "
            "transports, created_at) VALUES (?, ?, ?, 0, '[]', "
            "datetime('now'))",
            (conn.execute(
                "SELECT id FROM users WHERE username = ?",
                ("settest",)).fetchone()["id"],
             bytes_to_base64url(FAKE_CREDENTIAL_ID_2),
             bytes_to_base64url(FAKE_PUBLIC_KEY)))
        conn.commit()
        rows = conn.execute(
            "SELECT id FROM passkey_credentials ORDER BY id").fetchall()
        self.assertEqual(len(rows), 2)
        resp = self.client.post(
            f"/settings/passkey/{rows[0]['id']}/delete", data={
                "csrf_token": csrf(self.client, "/settings")},
            follow_redirects=False)
        self.assertEqual(resp.status_code, 302)
        remaining = conn.execute(
            "SELECT credential_id FROM passkey_credentials").fetchall()
        self.assertEqual(len(remaining), 1)
        self.assertEqual(
            remaining[0]["credential_id"],
            bytes_to_base64url(FAKE_CREDENTIAL_ID_2))

    def test_popup_css(self):
        css = self.client.get("/static/style.css").get_data(as_text=True)
        self.assertIn(".passkeys-popup-add", css)
        self.assertIn(".passkeys-popup-row", css)
        self.assertIn(".passkeys-popup-confirm", css)
        # The Add button is solid yellow like the photo, not the
        # gradient .btn.
        self.assertRegex(css, r"\.passkeys-popup-add\s*\{[^}]*background:\s*#ffd700")

    def test_settings_still_requires_login(self):
        other = self.app.test_client()
        resp = other.get("/settings", follow_redirects=False)
        self.assertEqual(resp.status_code, 302)


if __name__ == "__main__":
    unittest.main()
