"""Receive popup remake (2026-12-08, owner): "Receive SOL" everywhere.

Both Receive popups (home + coin detail) and the Page 13 deposit
row open the same restyled popup: pure-black card, gold glow,
big centered "Receive SOL" title, centered address box, flat
bright-yellow full-width Copy button, red "HOME of the $GATE"
motto at the bottom, X only (no Back button). The coin popup
keeps its network line in plain words (standing safety rule);
a non-Solana coin is refused plainly and its address is never
shown. The address is always the signed-in user's live
receive_address — never hardcoded (the preview's address is an
example only).
"""

import re
import tempfile
import unittest
from unittest import mock

from flask import render_template

import tradingbot.routes as routes
from helpers import csrf, make_client, signup
from tradingbot.networks import coin_network, send_refusal

MINT = "So11111111111111111111111111111111111111112"
# James's real app-wallet address as shown in the concept image:
# the build must NEVER hardcode it.
IMAGE_ADDRESS = "Bm3eyGwsPMmKm17uMFcQG5JctTei321QmsPqiPG9fLpi"


class FakeRpc:
    instances = []

    def __init__(self, url, http_post=None, timeout=20):
        self.url = url
        self.send_calls = []
        FakeRpc.instances.append(self)

    def get_balance_lamports(self, pubkey):
        return 0

    def get_latest_blockhash(self):
        return "11111111111111111111111111111111"

    def send_transaction(self, signed_b64):
        self.send_calls.append(signed_b64)
        return "fakesig1111111111111111111111111111111111111111"

    def confirm_transaction(self, signature, attempts=5, delay_seconds=1.0):
        return True


class ReceivePopupBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app, self.client = make_client(self.tmp.name)
        self._patches = [
            mock.patch.object(routes, "SolanaRpcClient", FakeRpc),
            mock.patch.object(
                routes, "_feed_sol_price_usd", return_value=10.0),
            mock.patch.object(
                routes, "fetch_market_chart",
                return_value={"points": [], "error": "no chart history"}),
            mock.patch.object(
                routes, "fetch_trade_flow", return_value=None),
            mock.patch.object(
                routes, "fetch_trenches_scan",
                return_value={"candidates": [], "prices": {},
                              "source": "dexscreener", "as_of": "test",
                              "error": None}),
            mock.patch.object(
                routes, "ensure_coin_meta", return_value=None),
        ]
        for p in self._patches:
            p.start()
        FakeRpc.instances.clear()
        signup(self.client, "alice")
        resp = self.client.post("/choose-mode", data={
            "csrf_token": csrf(self.client, "/wallet"), "mode": "paper"})
        self.assertEqual(resp.status_code, 302)
        self.db = self.app.config["DB"]
        self.user_id = self.db.execute(
            "SELECT id FROM users WHERE username = 'alice'"
        ).fetchone()["id"]
        self.wallet_pubkey = self.db.execute(
            "SELECT pubkey FROM wallets WHERE user_id = ?",
            (self.user_id,)).fetchone()["pubkey"]

    def tearDown(self):
        for p in reversed(self._patches):
            p.stop()
        self.tmp.cleanup()

    def _html(self, path):
        resp = self.client.get(path)
        self.assertEqual(resp.status_code, 200, path)
        return resp.get_data(as_text=True)

    def _choose_mode(self, mode):
        resp = self.client.post("/choose-mode", data={
            "csrf_token": csrf(self.client, "/dashboard"), "mode": mode})
        self.assertEqual(resp.status_code, 302)
        return resp

    def _overlay(self, html, overlay_id):
        """The HTML inside one action overlay, for scoped assertions."""
        m = re.search(
            r'id="%s".*?<div class="coin-popup[^"]*">(.*?)</div>\s*</div>'
            % re.escape(overlay_id), html, re.S)
        self.assertIsNotNone(m, f"overlay {overlay_id} missing")
        return m.group(1)


class TestHomeReceivePopup(ReceivePopupBase):
    def test_home_popup_is_the_new_design(self):
        html = self._html("/wallet")
        receive = self._overlay(html, "home-receive-overlay")
        self.assertIn("<h2>Receive SOL</h2>", receive)
        self.assertIn("HOME of the $GATE", receive)
        self.assertIn("Copy address", receive)
        # The address is the signed-in user's LIVE wallet pubkey.
        self.assertIn(self.wallet_pubkey, receive)
        self.assertIn(
            f'data-copy="{self.wallet_pubkey}"', receive)
        # X only: the Back button is gone from this popup.
        self.assertNotIn("Back to home", receive)
        # The concept image's address is an example only — it is
        # never hardcoded anywhere on the page.
        self.assertNotIn(IMAGE_ADDRESS, html)

    def test_home_popup_uses_receive_popup_classes(self):
        html = self._html("/wallet")
        self.assertIn(
            '<div class="coin-popup receive-popup">', html)
        self.assertIn('class="receive-copy"', html)


class TestCoinReceivePopup(ReceivePopupBase):
    def test_coin_popup_title_is_receive_sol_not_coin_name(self):
        self.app.config["LIVE_FEED"].ingest(
            MINT, 0.002, "helius-stream")
        html = self._html(f"/coins/{MINT}/detail")
        receive = self._overlay(html, "coin-receive-overlay")
        self.assertIn("<h2>Receive SOL</h2>", receive)
        self.assertNotIn("Receive Unknown coin", receive)
        self.assertIn("HOME of the $GATE", receive)
        self.assertIn("Copy address", receive)
        self.assertIn(self.wallet_pubkey, receive)
        self.assertIn(
            f'data-copy="{self.wallet_pubkey}"', receive)
        self.assertNotIn("Back to coin", receive)
        self.assertNotIn(IMAGE_ADDRESS, html)

    def test_coin_popup_keeps_network_line(self):
        # Standing safety rule: the coin popup states the network
        # in plain words, restyled small — never dropped.
        self.app.config["LIVE_FEED"].ingest(
            MINT, 0.002, "helius-stream")
        html = self._html(f"/coins/{MINT}/detail")
        receive = self._overlay(html, "coin-receive-overlay")
        self.assertIn("Solana (devnet)", receive)
        self.assertIn("Only send on the Solana network", receive)

    def test_non_solana_coin_is_refused_address_never_shown(self):
        coin = {"name": "Nope Coin", "ticker": "NOPE",
                "coin_id": "NOPE", "image_url": None,
                "held": 0, "price": None, "is_mint": False}
        ctx = {
            "coin": coin, "bots": [], "mode": "paper",
            "mode_label": "Paper trading",
            "receive_address": self.wallet_pubkey,
            "coin_network": coin_network("NOPE"),
            "send_refusal": send_refusal("NOPE"),
            "network_label": "Solana (devnet)",
            "network": "devnet", "sell_prefill_sol": None,
            "held_sol_value": None, "sol_price_usd": None,
            "csrf_token": "test",
        }
        with self.app.test_request_context("/wallet"):
            html = render_template(
                "_coin_action_windows.html", **ctx)
        receive = self._overlay(html, "coin-receive-overlay")
        self.assertIn("Can't receive Nope Coin here.", receive)
        self.assertIn("not a Solana token", receive)
        # The address is never shown for a coin that cannot be
        # received, and there is no copy button for it.
        self.assertNotIn(self.wallet_pubkey, receive)
        self.assertNotIn("data-copy", receive)


class TestWalletDetailsReceivePopup(ReceivePopupBase):
    def test_deposit_row_opens_popup_not_deposit_page(self):
        self._choose_mode("devnet")
        html = self._html("/wallet/details")
        self.assertIn("Wallet address for deposit", html)
        self.assertIn(
            'data-overlay-open="wallet-receive-overlay"', html)
        self.assertNotIn('href="/wallet/deposit"', html)
        receive = self._overlay(html, "wallet-receive-overlay")
        self.assertIn("<h2>Receive SOL</h2>", receive)
        self.assertIn("HOME of the $GATE", receive)
        self.assertIn("Copy address", receive)
        self.assertIn(self.wallet_pubkey, receive)
        self.assertIn(
            f'data-copy="{self.wallet_pubkey}"', receive)
        self.assertNotIn(IMAGE_ADDRESS, html)

    def test_deposit_page_still_exists_unlinked(self):
        # The deposit page and route stay — only the row stops
        # linking there. Deleting them is a separate step.
        self._choose_mode("devnet")
        deposit = self._html("/wallet/deposit")
        self.assertIn(self.wallet_pubkey, deposit)


class TestReceivePopupCss(unittest.TestCase):
    def test_receive_popup_variant_rules(self):
        css = open("tradingbot/static/style.css").read()
        for rule in (
            ".receive-popup { background: radial-gradient(",
            ".receive-popup h2 { font-size: 34px; font-weight: 800; "
            "color: #fff; text-align: center;",
            ".receive-popup .popup-close { color: #fff; }",
            ".receive-popup .addr { text-align: center; "
            "border-radius: 14px;",
            ".receive-popup .receive-copy { display: block; "
            "width: 100%; background: #ffd500; color: #000;",
            ".receive-popup .home-subtitle { margin-top: 18px; }",
        ):
            self.assertIn(rule, css, rule)
        # The variant sits before the Page 13 fit block, so the
        # fit slice (read by the fit test) stays untouched.
        fit = css[css.index("/* Page 13 fit one screen"):]
        self.assertNotIn(".receive-popup", fit)


if __name__ == "__main__":
    unittest.main()
