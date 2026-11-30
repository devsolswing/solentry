"""Page 13 wallet concept (2026-11-29, owner): the wallet options
list on /wallet/details — big fox + "Still on the $GATE?" header,
seven rounded rows, every row landing on a real page. Rows with no
home got a page built for them (Pump.fun wallet); nothing listed is
a dead end. Import was removed 2026-11-29 by the owner's order (no
multi-wallet import), and ALL wallets the same day the same way —
no Import row, no ALL wallets row, no /wallet/import or /wallet/all
page. The linked_wallets table stays only for wallets already
linked, shown read-only on the pump.fun page. Paper mode is
unchanged.
"""

import tempfile
import unittest
from unittest import mock

import tradingbot.routes as routes
from helpers import TEST_FEE_RECIPIENT, csrf, make_client, signup
from tradingbot.solana import TOKEN_PROGRAM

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

    def _insert_linked(self, name, address):
        # No Import page exists any more (removed 2026-11-29): a
        # linked wallet can only be seeded straight into the DB,
        # the way a row linked before the removal would sit.
        self.db.execute(
            "INSERT INTO linked_wallets (user_id, name, address) "
            "VALUES (?, ?, ?)", (self.user_id, name, address))
        self.db.commit()


class TestPage13Concept(Page13Base):
    ROWS = [
        "Wallet address for deposit",
        "Reclaim rent",
        "Export wallet",
        "Private key",
        "Pump.fun trading wallet",
        "Send history",
    ]

    def test_all_six_rows_present_with_real_links(self):
        self._real_mode()
        html = self._html("/wallet/details")
        for row in self.ROWS:
            self.assertIn(row, html, row)
        self.assertNotIn("Import wallet", html)
        self.assertNotIn("ALL wallets", html)
        self.assertNotIn('href="/wallet/import"', html)
        self.assertNotIn('href="/wallet/all"', html)
        self.assertIn('href="#deposit"', html)
        self.assertIn('href="/wallet/reclaim"', html)
        self.assertIn('href="/settings#wallet-backup"', html)
        self.assertIn('href="/wallet/pumpfun"', html)
        self.assertIn('href="#send-history"', html)
        self.assertIn('id="deposit"', html)
        self.assertIn('id="send-history"', html)
        # Concept header: gold cigar fox + motto, no yellow bar.
        self.assertIn("fox-gold-480.jpg", html)
        self.assertIn("Still on the $GATE?", html)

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

    def test_every_row_link_resolves(self):
        self._real_mode()
        for path in ("/wallet/reclaim",
                     "/settings", "/wallet/pumpfun"):
            self.assertEqual(self.client.get(path).status_code, 200, path)
        self.assertIn('id="wallet-backup"',
                      self._html("/settings"))

    def test_import_and_all_wallets_routes_are_gone(self):
        self._real_mode()
        self.assertEqual(self.client.get("/wallet/import").status_code,
                         404)
        self.assertEqual(self.client.get("/wallet/all").status_code, 404)
        for path in ("/wallet/import", "/wallet/import/use",
                     "/wallet/import/remove"):
            resp = self.client.post(path, data={
                "csrf_token": csrf(self.client, "/wallet/pumpfun")},
                follow_redirects=False)
            self.assertEqual(resp.status_code, 404, path)

    def test_pumpfun_page_shows_linked_wallet_when_set(self):
        self._real_mode()
        self._insert_linked("My Phantom", TEST_FEE_RECIPIENT)
        self.db.execute(
            "UPDATE users SET pumpfun_wallet = ? WHERE id = ?",
            (TEST_FEE_RECIPIENT, self.user_id))
        self.db.commit()
        html = self._html("/wallet/pumpfun")
        self.assertIn("My Phantom", html)
        self.assertIn(TEST_FEE_RECIPIENT, html)
        # No Import link anywhere on the page.
        self.assertNotIn("/wallet/import", html)

    def test_pumpfun_page_defaults_to_app_wallet(self):
        self._real_mode()
        html = self._html("/wallet/pumpfun")
        self.assertIn(self.wallet_pubkey, html)
        self.assertIn("your app wallet", html)

    def test_paper_mode_unchanged(self):
        # Paper (the setUp mode): balance only, no list, and the
        # real-wallet house pages redirect to Page 13.
        html = self._html("/wallet/details")
        self.assertIn("Paper balance", html)
        self.assertNotIn("Import wallet", html)
        self.assertNotIn("ALL wallets", html)
        resp = self.client.get("/wallet/pumpfun", follow_redirects=False)
        self.assertEqual(resp.status_code, 302)
        self.assertIn("/wallet/details", resp.headers["Location"])


if __name__ == "__main__":
    unittest.main()
