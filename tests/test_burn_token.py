"""Standalone Burn Token (2026-12-01, owner): a Page 13 option,
completely separate from Reclaim rent. The user types a token's
mint address; only a $0.00 holding the wallet actually holds can
burn, after a double-checked value and a confirm screen. Never
costs fuel. Paper mode is a read-only preview. No live send runs
in these tests; the RPC is a fake."""

import tempfile
import unittest
from unittest import mock

import tradingbot.routes as routes
from helpers import csrf, make_client, signup
from test_rent_reclaim import (
    FAKESIG,
    MINT_EMPTY,
    MINT_UNPRICED,
    MINT_VALUABLE,
    MINT_ZERO,
    RENT,
    SOL_BALANCE,
    WALLET,
    FakeReclaimRpc,
    _ata,
    _holding,
)
from tradingbot import gate_fuel as gate_fuel_mod
from tradingbot.rent_reclaim import ZERO_VALUE_USD
from tradingbot.routes import (
    BURN_VALUE_TOLERANCE,
    _burn_candidate,
    _verify_burn_value,
)
from tradingbot.solana import base58_encode

MINT_OTHER = base58_encode(bytes([13]) * 32)


class _FakeFeed:
    """Live feed stub: live_price returns the stubbed price or
    None (no fresh tick) — never a stale number."""

    def __init__(self, prices):
        self.prices = prices

    def live_price(self, coin_id):
        return self.prices.get(coin_id)


class _FakeApp:
    def __init__(self, feed=None):
        from types import SimpleNamespace
        self.config = {
            "LIVE_FEED": feed,
            # _cfg(app) reads TRADINGBOT_CONFIG; the patched
            # rpc_client_for_url ignores the config, but
            # _burn_candidate reads .rpc_url off it.
            "TRADINGBOT_CONFIG": SimpleNamespace(
                rpc_url="https://example.invalid"),
        }


class TestVerifyBurnValue(unittest.TestCase):
    def setUp(self):
        self.chain = {}
        self.calls = []
        self.patch = mock.patch.object(
            routes, "_chain_prices_for_mints",
            side_effect=lambda app, mints: (
                self.calls.append(list(mints)),
                {m: self.chain[m] for m in mints
                 if m in self.chain})[1])
        self.patch.start()

    def tearDown(self):
        self.patch.stop()

    def test_feed_and_chain_agree_returns_chain_price(self):
        app = _FakeApp(_FakeFeed({MINT_ZERO: 0.0000001}))
        self.chain = {MINT_ZERO: 0.0000001}
        price, reason = _verify_burn_value(app, MINT_ZERO)
        self.assertEqual(price, 0.0000001)
        self.assertIsNone(reason)

    def test_feed_disagreeing_with_chain_refuses(self):
        app = _FakeApp(_FakeFeed({MINT_ZERO: 0.0002}))
        self.chain = {MINT_ZERO: 0.0001}
        price, reason = _verify_burn_value(app, MINT_ZERO)
        self.assertIsNone(price)
        self.assertIn("disagreed", reason)

    def test_feed_absent_two_chain_reads_agree(self):
        app = _FakeApp(None)
        self.chain = {MINT_ZERO: 0.0000001}
        price, reason = _verify_burn_value(app, MINT_ZERO)
        self.assertEqual(price, 0.0000001)
        self.assertIsNone(reason)
        # The value was checked twice: two chain reads.
        self.assertEqual(len(self.calls), 2)

    def test_feed_absent_chain_reads_disagree_refuses(self):
        app = _FakeApp(None)
        self.patch.stop()
        self.patch = mock.patch.object(
            routes, "_chain_prices_for_mints",
            side_effect=[{MINT_ZERO: 0.0001},
                         {MINT_ZERO: 0.0002}])
        self.patch.start()
        price, reason = _verify_burn_value(app, MINT_ZERO)
        self.assertIsNone(price)
        self.assertIn("disagreed", reason)

    def test_no_chain_price_refuses(self):
        app = _FakeApp(None)
        self.chain = {}
        price, reason = _verify_burn_value(app, MINT_ZERO)
        self.assertIsNone(price)
        self.assertIn("Could not check", reason)

    def test_zero_chain_price_is_not_a_price(self):
        app = _FakeApp(None)
        self.chain = {MINT_ZERO: 0.0}
        price, reason = _verify_burn_value(app, MINT_ZERO)
        self.assertIsNone(price)

    def test_tolerance_boundary_agrees(self):
        # Exactly at the 5% tolerance: not a disagreement.
        app = _FakeApp(_FakeFeed({MINT_ZERO: 0.000105}))
        self.chain = {MINT_ZERO: 0.0001}
        price, reason = _verify_burn_value(app, MINT_ZERO)
        self.assertEqual(price, 0.0001)
        self.assertIsNone(reason)
        self.assertEqual(BURN_VALUE_TOLERANCE, 0.05)


class TestBurnCandidate(unittest.TestCase):
    def setUp(self):
        FakeReclaimRpc.accounts = []
        FakeReclaimRpc.incinerator_atas = set()
        FakeReclaimRpc.sol_balance = SOL_BALANCE
        self.app = _FakeApp(None)
        self.chain = {MINT_ZERO: 0.0000001,
                      MINT_VALUABLE: 0.002}
        self.rpc_patch = mock.patch.object(
            routes, "rpc_client_for_url",
            lambda cfg, url: FakeReclaimRpc(url))
        self.rpc_patch.start()
        self.price_patch = mock.patch.object(
            routes, "_chain_prices_for_mints",
            side_effect=lambda app, mints: {
                m: self.chain[m] for m in mints if m in self.chain})
        self.price_patch.start()

    def tearDown(self):
        self.price_patch.stop()
        self.rpc_patch.stop()

    def _candidate(self, mint):
        return _burn_candidate(self.app, WALLET, mint)

    def test_garbage_text_is_not_an_address(self):
        item, error = self._candidate("not a mint")
        self.assertIsNone(item)
        self.assertIn("not a token address", error)

    def test_token_not_held_is_refused(self):
        FakeReclaimRpc.accounts = [
            _holding(MINT_ZERO, 100_000_000)]
        item, error = self._candidate(MINT_OTHER)
        self.assertIsNone(item)
        self.assertIn("does not hold", error)

    def test_zero_balance_is_refused(self):
        FakeReclaimRpc.accounts = [
            _holding(MINT_ZERO, 0)]
        item, error = self._candidate(MINT_ZERO)
        self.assertIsNone(item)
        self.assertIn("balance is zero", error)

    def test_valuable_token_is_refused_showing_value(self):
        # 100 tokens at $0.002 = $0.20 — worth something.
        FakeReclaimRpc.accounts = [
            _holding(MINT_VALUABLE, 100_000_000)]
        item, error = self._candidate(MINT_VALUABLE)
        self.assertIsNone(item)
        self.assertIn("$0.20", error)
        self.assertIn("only burns $0.00", error)

    def test_unpriced_token_is_refused(self):
        FakeReclaimRpc.accounts = [
            _holding(MINT_UNPRICED, 100_000_000)]
        item, error = self._candidate(MINT_UNPRICED)
        self.assertIsNone(item)
        self.assertIn("Could not", error)

    def test_zero_value_token_passes_with_honest_net(self):
        # 100 tokens at $0.0000001 = $0.00001 — displays $0.00.
        FakeReclaimRpc.accounts = [
            _holding(MINT_ZERO, 100_000_000)]
        item, error = self._candidate(MINT_ZERO)
        self.assertIsNone(error)
        self.assertEqual(item["kind"], "burn")
        self.assertEqual(item["amount"], 100_000_000)
        self.assertAlmostEqual(item["verified_value_usd"], 0.00001)
        self.assertLess(item["verified_value_usd"], ZERO_VALUE_USD)
        # First burn of this mint: the incinerator account is
        # created, so the net is ~0 (rent out ≈ rent back).
        self.assertEqual(item["net_lamports"], RENT - RENT - 5_000)

    def test_existing_incinerator_ata_nets_the_rent(self):
        from tradingbot.rent_reclaim import INCINERATOR
        FakeReclaimRpc.accounts = [
            _holding(MINT_ZERO, 100_000_000)]
        FakeReclaimRpc.incinerator_atas = {
            _ata(INCINERATOR, MINT_ZERO)}
        item, error = self._candidate(MINT_ZERO)
        self.assertIsNone(error)
        self.assertEqual(item["net_lamports"], RENT - 5_000)


class TestBurnTokenFlow(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app, self.client = make_client(self.tmp.name)
        self.rpc_patch = mock.patch.object(
            routes, "rpc_client_for_url",
            lambda cfg, url: FakeReclaimRpc(url))
        self.rpc_patch.start()
        FakeReclaimRpc.instances.clear()
        FakeReclaimRpc.accounts = []
        FakeReclaimRpc.incinerator_atas = set()
        FakeReclaimRpc.sol_balance = SOL_BALANCE
        FakeReclaimRpc.confirm_result = True
        FakeReclaimRpc.send_error = None
        self.prices = {MINT_ZERO: 0.0000001, MINT_VALUABLE: 0.002}
        self.price_patch = mock.patch.object(
            routes, "_chain_prices_for_mints",
            side_effect=lambda app, mints: {
                m: self.prices[m] for m in mints if m in self.prices})
        self.price_patch.start()
        signup(self.client, "alice")
        db = self.app.config["DB"]
        self.user_id = db.execute(
            "SELECT id FROM users WHERE username = 'alice'"
            ).fetchone()["id"]
        self._feed = None

    def tearDown(self):
        self.price_patch.stop()
        self.rpc_patch.stop()
        self.app.config["LIVE_FEED"] = None
        self.tmp.cleanup()

    def _set_mode(self, mode):
        db = self.app.config["DB"]
        db.execute("UPDATE users SET active_mode = ? WHERE id = ?",
                   (mode, self.user_id))
        db.commit()

    def _wallet_pubkey(self):
        db = self.app.config["DB"]
        return db.execute(
            "SELECT pubkey FROM wallets WHERE user_id = ?",
            (self.user_id,)).fetchone()["pubkey"]

    def _fuel(self):
        return gate_fuel_mod.get_fuel(
            self.app.config["DB"], self.user_id)["trades_remaining"]

    def _sends(self):
        return sum(len(i.send_calls) for i in FakeReclaimRpc.instances)

    def _activity(self, kind):
        db = self.app.config["DB"]
        return db.execute(
            "SELECT * FROM activity WHERE user_id = ? AND kind = ?",
            (self.user_id, kind)).fetchall()

    def _check(self, mint):
        return self.client.post("/wallet/burn/check", data={
            "csrf_token": csrf(self.client, "/settings"),
            "mint": mint})

    def _confirm(self, mint, account, amount):
        return self.client.post("/wallet/burn/confirm", data={
            "csrf_token": csrf(self.client, "/settings"),
            "mint": mint, "account": account,
            "amount": str(amount)})

    def test_wallet_page_lists_burn_token_row(self):
        self._set_mode("devnet")
        html = self.client.get("/wallet/details").get_data(as_text=True)
        self.assertIn("Burn Token", html)
        self.assertIn("/wallet/burn", html)

    def test_burn_page_renders_input(self):
        self._set_mode("devnet")
        html = self.client.get("/wallet/burn").get_data(as_text=True)
        self.assertIn("Burn token", html)
        self.assertIn('name="mint"', html)
        self.assertIn('name="csrf_token"', html)
        # Reclaim rent is untouched: no reclaim copy on this page.
        self.assertNotIn("Reclaim SOL rent", html)

    def test_check_zero_value_shows_confirm(self):
        self._set_mode("devnet")
        wallet = self._wallet_pubkey()
        FakeReclaimRpc.accounts = [
            _holding(MINT_ZERO, 100_000_000)]
        # The wallet holds it — use the wallet's own ATA.
        FakeReclaimRpc.accounts[0]["account"] = _ata(wallet, MINT_ZERO)
        resp = self._check(MINT_ZERO)
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        self.assertIn("Ready to burn", html)
        self.assertIn(MINT_ZERO, html)
        self.assertIn("100", html)
        self.assertIn("/wallet/burn/confirm", html)
        self.assertIn("Net into your wallet", html)

    def test_check_valuable_token_refused(self):
        self._set_mode("devnet")
        wallet = self._wallet_pubkey()
        FakeReclaimRpc.accounts = [
            _holding(MINT_VALUABLE, 100_000_000)]
        FakeReclaimRpc.accounts[0]["account"] = _ata(wallet, MINT_VALUABLE)
        html = self._check(MINT_VALUABLE).get_data(as_text=True)
        self.assertIn("worth $0.20", html)
        self.assertNotIn("/wallet/burn/confirm", html)
        self.assertNotIn("Ready to burn", html)

    def test_check_unknown_mint_refused(self):
        self._set_mode("devnet")
        FakeReclaimRpc.accounts = [
            _holding(MINT_ZERO, 100_000_000)]
        html = self._check(MINT_OTHER).get_data(as_text=True)
        self.assertIn("does not hold", html)
        self.assertNotIn("Ready to burn", html)

    def test_check_garbage_text_refused(self):
        self._set_mode("devnet")
        html = self._check("hello").get_data(as_text=True)
        self.assertIn("not a token address", html)

    def test_check_unpriced_token_refused(self):
        self._set_mode("devnet")
        wallet = self._wallet_pubkey()
        FakeReclaimRpc.accounts = [
            _holding(MINT_UNPRICED, 100_000_000)]
        FakeReclaimRpc.accounts[0]["account"] = _ata(wallet, MINT_UNPRICED)
        html = self._check(MINT_UNPRICED).get_data(as_text=True)
        self.assertIn("Could not", html)
        self.assertNotIn("Ready to burn", html)

    def test_check_price_disagreement_refused(self):
        self._set_mode("devnet")
        wallet = self._wallet_pubkey()
        FakeReclaimRpc.accounts = [
            _holding(MINT_ZERO, 100_000_000)]
        FakeReclaimRpc.accounts[0]["account"] = _ata(wallet, MINT_ZERO)
        # Feed says $0.0002, chain says $0.0000001 — disagree.
        self.app.config["LIVE_FEED"] = _FakeFeed({MINT_ZERO: 0.0002})
        html = self._check(MINT_ZERO).get_data(as_text=True)
        self.assertIn("disagreed", html)
        self.assertNotIn("Ready to burn", html)

    def test_check_paper_mode_shows_preview_only(self):
        # Default mode after signup is paper.
        wallet = self._wallet_pubkey()
        FakeReclaimRpc.accounts = [
            _holding(MINT_ZERO, 100_000_000)]
        FakeReclaimRpc.accounts[0]["account"] = _ata(wallet, MINT_ZERO)
        html = self._check(MINT_ZERO).get_data(as_text=True)
        self.assertIn("Preview only", html)
        self.assertIn("Ready to burn", html)
        # No confirm form in paper mode.
        self.assertNotIn("/wallet/burn/confirm", html)

    def test_confirm_refused_in_paper_mode(self):
        wallet = self._wallet_pubkey()
        FakeReclaimRpc.accounts = [
            _holding(MINT_ZERO, 100_000_000)]
        FakeReclaimRpc.accounts[0]["account"] = _ata(wallet, MINT_ZERO)
        resp = self._confirm(MINT_ZERO, _ata(wallet, MINT_ZERO),
                             100_000_000)
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(self._sends(), 0)

    def test_confirm_executes_with_zero_fuel_and_fuel_untouched(self):
        self._set_mode("devnet")
        wallet = self._wallet_pubkey()
        FakeReclaimRpc.accounts = [
            _holding(MINT_ZERO, 100_000_000)]
        FakeReclaimRpc.accounts[0]["account"] = _ata(wallet, MINT_ZERO)
        db = self.app.config["DB"]
        db.execute(
            "INSERT INTO real_holdings (user_id, coin_id, amount, "
            "avg_price) VALUES (?, ?, ?, ?)",
            (self.user_id, MINT_ZERO, 100.0, 0.0000001))
        db.commit()
        # Fuel is 0 — burning is not a trade, so the fuel gate
        # must not block it and no fuel is consumed.
        self.assertEqual(self._fuel(), 0)
        resp = self._confirm(MINT_ZERO, _ata(wallet, MINT_ZERO),
                             100_000_000)
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(self._sends(), 1)
        self.assertEqual(self._fuel(), 0)
        db = self.app.config["DB"]
        self.assertEqual(db.execute(
            "SELECT COUNT(*) c FROM gate_fuel_uses WHERE user_id = ?",
            (self.user_id,)).fetchone()["c"], 0)
        rows = self._activity("burn_token")
        self.assertEqual(len(rows), 1)
        self.assertIn("Burned", rows[0]["detail"])
        self.assertEqual(rows[0]["mode"], "real")
        # The burned holding leaves real_holdings.
        self.assertIsNone(db.execute(
            "SELECT * FROM real_holdings WHERE user_id = ? AND "
            "coin_id = ?", (self.user_id, MINT_ZERO)).fetchone())

    def test_confirm_tampered_amount_sends_nothing(self):
        self._set_mode("devnet")
        wallet = self._wallet_pubkey()
        FakeReclaimRpc.accounts = [
            _holding(MINT_ZERO, 100_000_000)]
        FakeReclaimRpc.accounts[0]["account"] = _ata(wallet, MINT_ZERO)
        resp = self._confirm(MINT_ZERO, _ata(wallet, MINT_ZERO),
                             999)
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(self._sends(), 0)

    def test_confirm_tampered_account_sends_nothing(self):
        self._set_mode("devnet")
        wallet = self._wallet_pubkey()
        FakeReclaimRpc.accounts = [
            _holding(MINT_ZERO, 100_000_000)]
        FakeReclaimRpc.accounts[0]["account"] = _ata(wallet, MINT_ZERO)
        resp = self._confirm(MINT_ZERO, _ata(wallet, MINT_OTHER),
                             100_000_000)
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(self._sends(), 0)

    def test_confirm_value_changed_since_check_sends_nothing(self):
        self._set_mode("devnet")
        wallet = self._wallet_pubkey()
        FakeReclaimRpc.accounts = [
            _holding(MINT_ZERO, 100_000_000)]
        FakeReclaimRpc.accounts[0]["account"] = _ata(wallet, MINT_ZERO)
        # The check passes at $0.0000001 — then the price jumps
        # so the holding is worth $0.20 before the confirm lands.
        html = self._check(MINT_ZERO).get_data(as_text=True)
        self.assertIn("Ready to burn", html)
        self.prices[MINT_ZERO] = 0.002
        resp = self._confirm(MINT_ZERO, _ata(wallet, MINT_ZERO),
                             100_000_000)
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(self._sends(), 0)

    def test_confirm_without_check_still_verifies_fresh(self):
        # The confirm re-verifies from the chain: a direct POST
        # with the right mint/account/amount burns without ever
        # visiting the check page first.
        self._set_mode("devnet")
        wallet = self._wallet_pubkey()
        FakeReclaimRpc.accounts = [
            _holding(MINT_ZERO, 100_000_000)]
        FakeReclaimRpc.accounts[0]["account"] = _ata(wallet, MINT_ZERO)
        resp = self._confirm(MINT_ZERO, _ata(wallet, MINT_ZERO),
                             100_000_000)
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(self._sends(), 1)

    def test_confirm_nothing_confirmed_sends_nothing(self):
        self._set_mode("devnet")
        resp = self.client.post("/wallet/burn/confirm", data={
            "csrf_token": csrf(self.client, "/settings")})
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(self._sends(), 0)
