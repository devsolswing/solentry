"""Wallet Backup popup (James, 2026-12-10): the Wallet row in
Settings opens a popup in the SAME shell as ALL the other
Settings popups — Account details, Recovery Question, Passkeys,
Promo code — so it has the same design, layout, sizing, and
shine as the rest of them (same gold glow on the card and the
fox ring). James's photo showed the two windows at different
sizes and it looked sloppy.

IMPORTANT FINDING: no Wallet Backup popup existed before this
build — Settings -> Wallet was only the inline #wallet-backup
section, and the photo is the design for this NEW popup, so the
popup was built, not restyled. Its content is the photo's: gold
cigar fox (fox-gold-480.jpg, NOT the red fox), "Wallet Backup"
title, the photo's explanatory text verbatim, PASSWORD label +
password input + red Enter button (posts to the same
/settings/wallet-export route as the inline form), and the key
box + copy button once unlocked. The key is shown ONLY after
the password POST — the GET never has it. After the unlock POST
the page renders with the popup OPEN (no `hidden`) showing the
key box; X / overlay tap / Escape close it. The inline section
stays untouched as the no-JS fallback. Tests use fixture
accounts only — no real key is ever exposed.
"""

import re
import sqlite3
import tempfile
import unittest

from helpers import csrf, make_client, signup
from tradingbot.solana import (
    base58_decode,
    base58_encode,
    publickey_from_secret,
)

POPUP_OPEN = re.compile(
    r'<div id="wallet-backup-popup" class="account-popup"[^>]*>')
KEY_INPUT = re.compile(
    r'value="([1-9A-HJ-NP-Za-z]+)" id="wallet-backup-key"')
EXPLAIN = ("Your current password unlocks the private key. They "
           "are encrypted together to secure your account. "
           "yourself. Remember to backup your signer bot ID for "
           "support to track account details.")


class TestWalletBackupPopup(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app, self.client = make_client(self.tmp.name)
        signup(self.client, "exporter", "password123")

    def tearDown(self):
        self.tmp.cleanup()

    def settings_html(self):
        return self.client.get("/settings").get_data(as_text=True)

    def popup_block(self, html=None):
        html = html if html is not None else self.settings_html()
        start = html.find('id="wallet-backup-popup"')
        self.assertNotEqual(start, -1, "wallet backup popup missing")
        return html[start:start + 6000]

    def export(self, password, follow=False):
        return self.client.post(
            "/settings/wallet-export",
            data={"csrf_token": csrf(self.client, "/settings"),
                  "password": password},
            follow_redirects=follow)

    def test_popup_present_hidden_by_default(self):
        html = self.settings_html()
        block = self.popup_block(html)
        self.assertIn('class="account-popup"', block)
        self.assertIn('class="account-popup-card"', block)
        self.assertIn("Wallet Backup", block)
        self.assertIn("fox-gold-480.jpg", block)
        self.assertNotIn("fox-red-480.jpg", block)
        self.assertIn("SECURE", block)
        self.assertIn('id="wallet-backup-password"', block)
        self.assertIn('placeholder="Enter password to unlock private key"',
                      block)
        self.assertIn("wallet-backup-enter", block)
        self.assertIn("✓ Enter", block)
        self.assertIn('action="/settings/wallet-export"', block)
        # Hidden until the Wallet tap opens it (no key yet).
        m = POPUP_OPEN.search(html)
        self.assertIsNotNone(m, "popup div missing")
        self.assertIn("hidden", m.group(0))
        # The GET never carries the key.
        self.assertNotIn("wallet-backup-key", html)

    def test_popup_shares_shell_and_shine_with_all_settings_popups(self):
        # Reference set (James, 2026-12-10): ALL the current
        # Settings popups — Account details, Recovery Question,
        # Passkeys, Promo code — plus this Wallet Backup one. All
        # five ride the same shared shell classes, so they share
        # design, layout, sizing, and shine by construction.
        html = self.settings_html()
        for popup_id in ("account-details-popup",
                         "recovery-question-popup",
                         "passkeys-popup",
                         "promo-code-popup",
                         "wallet-backup-popup"):
            self.assertIn('id="%s"' % popup_id, html)
        self.assertEqual(html.count('class="account-popup"'), 5)
        self.assertEqual(html.count('class="account-popup-card"'), 5)
        self.assertEqual(html.count('class="account-popup-close"'), 5)
        self.assertEqual(html.count('class="account-popup-fox"'), 5)
        self.assertEqual(html.count('class="account-popup-name"'), 5)
        self.assertEqual(html.count('class="account-popup-divider"'), 5)
        self.assertEqual(html.count('class="account-popup-foot"'), 5)
        css = self.client.get("/static/style.css").get_data(as_text=True)
        # Exactly ONE rule each for the shared shell pieces — no
        # per-popup card/fox/close/title overrides exist.
        for rule in (".account-popup {", ".account-popup-card {",
                     ".account-popup-close {", ".account-popup-fox {",
                     ".account-popup-name {", ".account-popup-divider {",
                     ".account-popup-foot {"):
            self.assertEqual(css.count(rule), 1, rule)
        # The SHINE, exact values — card glow, fox-ring glow,
        # gradient, gold border, dimmed overlay.
        card = re.search(r"\.account-popup-card \{[^}]*\}", css)
        self.assertIsNotNone(card, "shared card rule missing")
        self.assertIn("max-width: 420px", card.group(0))
        self.assertIn("border-radius: 24px", card.group(0))
        self.assertIn("border: 2px solid #ffb300", card.group(0))
        self.assertIn("linear-gradient(180deg, #161616 0%, #0a0a0a 100%)",
                      card.group(0))
        self.assertIn("box-shadow: 0 0 24px rgba(255, 179, 0, .25)",
                      card.group(0))
        fox = re.search(r"\.account-popup-fox \{[^}]*\}", css)
        self.assertIsNotNone(fox, "shared fox rule missing")
        self.assertIn("width: 110px", fox.group(0))
        self.assertIn("height: 110px", fox.group(0))
        self.assertIn("border: 3px solid #ffb300", fox.group(0))
        self.assertIn("box-shadow: 0 0 18px rgba(255, 179, 0, .55)",
                      fox.group(0))
        overlay = re.search(r"\.account-popup \{[^}]*\}", css)
        self.assertIsNotNone(overlay, "shared overlay rule missing")
        self.assertIn("background: rgba(0,0,0,0.75)", overlay.group(0))
        close = re.search(r"\.account-popup-close \{[^}]*\}", css)
        self.assertIsNotNone(close, "shared close rule missing")
        self.assertIn("width: 44px", close.group(0))
        self.assertIn("border: 2px solid #ffb300", close.group(0))
        self.assertIn("border-radius: 50%", close.group(0))
        name = re.search(r"\.account-popup-name \{[^}]*\}", css)
        self.assertIsNotNone(name, "shared title rule missing")
        self.assertIn("font-size: 30px", name.group(0))
        self.assertIn("font-weight: 800", name.group(0))
        # Same 14px input corners as the Recovery popup's inputs.
        wallet_radius = re.search(
            r"#wallet-backup-popup input\[type=password\][^{]*\{[^}]*"
            r"border-radius: 14px", css)
        self.assertIsNotNone(wallet_radius,
                             "wallet popup inputs lack the 14px radius")
        recovery_radius = re.search(
            r"#recovery-question-popup input\[type=password\][^{]*\{[^}]*"
            r"border-radius: 14px", css)
        self.assertIsNotNone(recovery_radius,
                             "recovery popup inputs lack the 14px radius")

    def test_wallet_row_opens_popup(self):
        html = self.settings_html()
        row = re.search(
            r'<a class="wallet-option-row"[^>]*data-wallet-backup-open[^>]*>',
            html)
        self.assertIsNotNone(row, "Wallet row lacks the popup opener")
        self.assertIn('href="#wallet-backup"', row.group(0))

    def test_explanatory_text_verbatim(self):
        block = self.popup_block()
        self.assertIn(EXPLAIN, block)

    def test_wrong_password_shows_no_key(self):
        resp = self.export("wrong-password", follow=True)
        html = resp.get_data(as_text=True)
        self.assertIn("Wrong password.", html)
        self.assertNotIn("wallet-backup-key", html)
        m = POPUP_OPEN.search(html)
        self.assertIsNotNone(m, "popup div missing")
        self.assertIn("hidden", m.group(0))

    def test_correct_password_opens_popup_with_key(self):
        resp = self.export("password123")
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        # The popup renders OPEN showing the key box.
        m = POPUP_OPEN.search(html)
        self.assertIsNotNone(m, "popup div missing")
        self.assertNotIn("hidden", m.group(0))
        key_m = KEY_INPUT.search(html)
        self.assertIsNotNone(key_m, "no key shown after correct password")
        key = key_m.group(1)
        self.assertIn("wallet-backup-copy", html)
        self.assertIn("data-copy", html)
        self.assertIn("Hide key", html)
        # The shown key IS this wallet's key: it derives the pubkey.
        conn = sqlite3.connect(f"{self.tmp.name}/test.db")
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT w.pubkey FROM wallets w JOIN users u "
            "ON u.id = w.user_id WHERE u.username = ?",
            ("exporter",)).fetchone()
        conn.close()
        self.assertIsNotNone(row, "fixture wallet missing")
        self.assertEqual(
            base58_encode(publickey_from_secret(base58_decode(key))),
            row["pubkey"])
        # The key-bearing response is marked no-store.
        self.assertIn("no-store", resp.headers.get("Cache-Control", ""))

    def test_inline_section_unchanged(self):
        html = self.settings_html()
        self.assertIn('id="wallet-backup"', html)
        self.assertIn("Show wallet key", html)
        # The inline form still posts to the same route.
        self.assertIn('action="/settings/wallet-export"', html)
        # And the GET carries no key anywhere, inline or popup.
        self.assertNotIn("wallet-export-key", html)
        self.assertNotIn("wallet-export-revealed", html)


if __name__ == "__main__":
    unittest.main()
