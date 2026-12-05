"""Paper-only $0 exit for unpriceable holdings (James, 2026-12-04).

A coin that went to zero could not be sold in paper mode: the sell
refused with "Price unavailable right now." because no price source
could price it (drained curve, graduated with a dead pool, missing
or unreadable curve). The fix lets a paper sell go through at $0.00
when the chain reads SUCCEEDED and positively show the coin cannot
be priced — and still refuses when any read failed, so a transient
RPC blip can never zero out a live coin. Real mode never gets the
$0 exit: the helper lives only in _paper_sell_for, called only
from the paper branch of the sell route.
"""

import tempfile
import unittest
from unittest import mock

import tradingbot.jupiter as jupiter_mod
import tradingbot.prices as prices
import tradingbot.routes as routes
from helpers import csrf, make_client, signup
from tradingbot.solana import base58_decode
from tradingbot.streaming import chain_dead_coin_reason

DEAD_MINT = "Dead111111111111111111111111111111111111111"
WSOL = "So11111111111111111111111111111111111111112"

POOL = "E111111111111111111111111111111111111111111"
VAULT_BASE = "C111111111111111111111111111111111111111111"
VAULT_QUOTE = "D111111111111111111111111111111111111111111"


def _curve_bytes(vt, vs, complete=False):
    """Bonding-curve account bytes, the layout parse_bonding_curve
    reads (same builder as test_helius_single_source)."""
    data = b"\x00" * 8
    for value in (vt, vs, 0, 0, 10 ** 15):
        data += int(value).to_bytes(8, "little")
    data += b"\x01" if complete else b"\x00"
    return data


def _pool_entry(mint, base_amount, quote_amount):
    """One Raydium pool getProgramAccounts entry for `mint`, with
    its vault balances baked into the account data the vault read
    returns (same layout as _PoolRpc in test_helius_single_source).
    """
    data = bytearray(400)
    data[32:40] = (6).to_bytes(8, "little")   # base decimals
    data[40:48] = (9).to_bytes(8, "little")   # quote decimals
    data[272:304] = base58_decode(VAULT_BASE)
    data[304:336] = base58_decode(VAULT_QUOTE)
    data[336:368] = base58_decode(mint)
    data[368:400] = base58_decode(WSOL)
    return {"pubkey": POOL,
            "account": {"data": bytes(data), "lamports": 1000,
                        "owner": "675kPX9MHTjS2zt1qfr1NYHuzeLXfQM9H24wFSUt1Mp8"}}, {
        VAULT_BASE: base_amount, VAULT_QUOTE: quote_amount}


class _DeadRpc:
    """Helius RPC stand-in with one canned bonding curve for any
    address, an optional Raydium pool, and optional failures.
    `curve` is the raw curve bytes (None = the curve account does
    not exist); `pool` is a (entry, {vault: amount}) pair or None.
    `fail_curve` / `fail_pool` raise from the matching read, the
    way a transient RPC failure does."""

    def __init__(self, curve=None, pool=None, fail_curve=False,
                 fail_pool=False):
        self._curve = curve
        self._pool = pool
        self._fail_curve = fail_curve
        self._fail_pool = fail_pool

    def __call__(self, url):
        return self

    def get_account_info(self, pubkey):
        if self._curve is None:
            return None
        return {"data": self._curve, "lamports": 1000,
                "executable": False, "owner": "pump"}

    def get_multiple_accounts(self, pubkeys):
        if self._fail_curve:
            raise RuntimeError("RPC down")
        out = {}
        for p in pubkeys:
            if self._pool and p in self._pool[1]:
                data = bytearray(165)
                data[64:72] = self._pool[1][p].to_bytes(8, "little")
                out[p] = {"data": bytes(data), "lamports": 1000,
                          "executable": False, "owner": "token"}
            elif self._curve is None:
                out[p] = None
            else:
                out[p] = {"data": self._curve, "lamports": 1000,
                          "executable": False, "owner": "pump"}
        return out

    def get_program_accounts(self, program_id, filters=None):
        if self._fail_pool:
            raise RuntimeError("RPC down")
        if not self._pool:
            return []
        return [self._pool[0]]


class TestChainDeadCoinReason(unittest.TestCase):
    def test_live_curve_is_not_dead(self):
        rpc = _DeadRpc(curve=_curve_bytes(
            1_073_000_000_000_000, 30_000_000_000))
        self.assertIsNone(chain_dead_coin_reason(rpc, DEAD_MINT))

    def test_drained_curve_no_pool(self):
        rpc = _DeadRpc(curve=_curve_bytes(
            1_073_000_000_000_000, 0))
        self.assertEqual(chain_dead_coin_reason(rpc, DEAD_MINT),
                         "drained")

    def test_graduated_curve_no_pool(self):
        rpc = _DeadRpc(curve=_curve_bytes(1, 1, complete=True))
        self.assertEqual(chain_dead_coin_reason(rpc, DEAD_MINT),
                         "graduated-no-pool")

    def test_missing_curve_no_pool(self):
        rpc = _DeadRpc(curve=None)
        self.assertEqual(chain_dead_coin_reason(rpc, DEAD_MINT),
                         "curve-missing")

    def test_unreadable_curve_no_pool(self):
        rpc = _DeadRpc(curve=b"\x00" * 10)
        self.assertEqual(chain_dead_coin_reason(rpc, DEAD_MINT),
                         "curve-unreadable")

    def test_graduated_pool_with_empty_vaults(self):
        entry, vaults = _pool_entry(DEAD_MINT, 0, 0)
        rpc = _DeadRpc(curve=_curve_bytes(1, 1, complete=True),
                       pool=(entry, vaults))
        self.assertEqual(chain_dead_coin_reason(rpc, DEAD_MINT),
                         "pool-drained")

    def test_graduated_pool_with_live_vaults_is_not_dead(self):
        entry, vaults = _pool_entry(
            DEAD_MINT, 1_000_000_000_000, 50_000_000_000)
        rpc = _DeadRpc(curve=_curve_bytes(1, 1, complete=True),
                       pool=(entry, vaults))
        self.assertIsNone(chain_dead_coin_reason(rpc, DEAD_MINT))

    def test_curve_read_failure_is_not_dead(self):
        rpc = _DeadRpc(curve=_curve_bytes(
            1_073_000_000_000_000, 0), fail_curve=True)
        self.assertIsNone(chain_dead_coin_reason(rpc, DEAD_MINT))

    def test_pool_lookup_failure_is_not_dead(self):
        rpc = _DeadRpc(curve=_curve_bytes(
            1_073_000_000_000_000, 0), fail_pool=True)
        self.assertIsNone(chain_dead_coin_reason(rpc, DEAD_MINT))


class TestPaperZeroExit(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app, self.client = make_client(self.tmp.name)
        self.price_patch = mock.patch.object(
            prices, "get_price", return_value=(100.0, "snapshot", "test"))
        self.price_patch.start()
        self.prices_patch = mock.patch.object(
            routes, "_feed_sol_price_usd", return_value=100.0)
        self.prices_patch.start()
        # Nothing can price the dead mint: no feed tick is ever
        # ingested for it, and the chain read comes back empty.
        self.mint_prices_patch = mock.patch.object(
            routes, "_chain_prices_for_mints", return_value={})
        self.mint_prices_patch.start()
        self.mint_id_patch = mock.patch.object(
            routes, "fetch_mint_identities", return_value={})
        self.mint_id_patch.start()
        self.meta_patch = mock.patch.object(
            routes, "ensure_coin_meta", return_value=None)
        self.meta_patch.start()
        self.trenches_patch = mock.patch.object(
            routes, "fetch_trenches_scan",
            return_value={"candidates": [], "prices": {},
                          "source": "dexscreener", "as_of": "test",
                          "error": None})
        self.trenches_patch.start()
        self.jupiter_patch = mock.patch.object(
            jupiter_mod, "quote_sell_mint",
            side_effect=jupiter_mod.JupiterError("no route"))
        self.jupiter_patch.start()
        routes._TRENCHES_CACHE.update(
            {"at": 0.0, "rows": None, "error": None})
        self.rpc_patch = mock.patch.object(routes, "SolanaRpcClient")
        fake = self.rpc_patch.start()
        fake.return_value.get_balance_lamports.return_value = 0
        signup(self.client, "alice")
        self.db = self.app.config["DB"]
        self.user_id = self.db.execute(
            "SELECT id FROM users WHERE username = 'alice'"
        ).fetchone()["id"]
        # The dead coin is held (bought when it was alive, at
        # $0.01): seed the holding directly — a buy would refuse
        # with no price, which is exactly the bug's other side.
        self.db.execute(
            "INSERT INTO paper_holdings (user_id, coin_id, amount, "
            "avg_price) VALUES (?, ?, ?, ?)",
            (self.user_id, DEAD_MINT, 400.0, 0.01))
        self.db.commit()

    def tearDown(self):
        self.rpc_patch.stop()
        self.jupiter_patch.stop()
        self.trenches_patch.stop()
        self.meta_patch.stop()
        self.mint_id_patch.stop()
        self.mint_prices_patch.stop()
        self.price_patch.stop()
        self.prices_patch.stop()
        self.tmp.cleanup()

    def _set_rpc(self, rpc):
        patch = mock.patch.object(
            routes, "rpc_client_for_config", return_value=rpc)
        patch.start()
        self.addCleanup(patch.stop)

    def _sell_all(self, coin=DEAD_MINT):
        return self.client.post(f"/coins/{coin}/sell", data={
            "csrf_token": csrf(self.client, f"/coins/{coin}"),
            "sell_all": "1"})

    def _holding(self):
        row = self.db.execute(
            "SELECT amount FROM paper_holdings WHERE user_id = ? "
            "AND coin_id = ?", (self.user_id, DEAD_MINT)).fetchone()
        return float(row["amount"]) if row else 0.0

    def test_drained_coin_sells_at_zero_and_clears_holding(self):
        self._set_rpc(_DeadRpc(curve=_curve_bytes(
            1_073_000_000_000_000, 0)))
        resp = self._sell_all()
        html = resp.get_data(as_text=True)
        self.assertEqual(resp.status_code, 200)
        self.assertIn("dead coin, worth $0", html)
        self.assertEqual(self._holding(), 0.0)
        trade = self.db.execute(
            "SELECT price, total_usd FROM paper_trades WHERE "
            "user_id = ? AND coin_id = ? AND side = 'sell'",
            (self.user_id, DEAD_MINT)).fetchone()
        self.assertIsNotNone(trade)
        self.assertEqual(trade["price"], 0.0)
        self.assertEqual(trade["total_usd"], 0.0)

    def test_graduated_no_pool_sells_at_zero(self):
        self._set_rpc(_DeadRpc(curve=_curve_bytes(1, 1, complete=True)))
        resp = self._sell_all()
        self.assertIn("dead coin, worth $0",
                      resp.get_data(as_text=True))
        self.assertEqual(self._holding(), 0.0)

    def test_partial_coin_amount_sell_at_zero(self):
        self._set_rpc(_DeadRpc(curve=_curve_bytes(
            1_073_000_000_000_000, 0)))
        resp = self.client.post(f"/coins/{DEAD_MINT}/sell", data={
            "csrf_token": csrf(self.client, f"/coins/{DEAD_MINT}"),
            "amount": "150"})
        self.assertIn("dead coin, worth $0",
                      resp.get_data(as_text=True))
        self.assertEqual(self._holding(), 250.0)

    def test_transient_read_failure_still_refuses(self):
        self._set_rpc(_DeadRpc(curve=_curve_bytes(
            1_073_000_000_000_000, 0), fail_curve=True))
        resp = self._sell_all()
        html = resp.get_data(as_text=True)
        self.assertIn("Price unavailable right now.", html)
        self.assertNotIn("worth $0", html)
        self.assertEqual(self._holding(), 400.0)

    def test_pool_lookup_failure_still_refuses(self):
        self._set_rpc(_DeadRpc(curve=_curve_bytes(
            1_073_000_000_000_000, 0), fail_pool=True))
        resp = self._sell_all()
        self.assertIn("Price unavailable right now.",
                      resp.get_data(as_text=True))
        self.assertEqual(self._holding(), 400.0)

    def test_sol_amount_sell_of_dead_coin_still_refuses(self):
        # A SOL/$ amount cannot be converted into coins without a
        # price — the $0 exit covers sell-all and coin-amount
        # sells only, never a conversion.
        self._set_rpc(_DeadRpc(curve=_curve_bytes(
            1_073_000_000_000_000, 0)))
        resp = self.client.post(f"/coins/{DEAD_MINT}/sell", data={
            "csrf_token": csrf(self.client, f"/coins/{DEAD_MINT}"),
            "amount_sol": "0.01"})
        html = resp.get_data(as_text=True)
        self.assertIn("Price unavailable right now", html)
        self.assertNotIn("worth $0", html)
        self.assertEqual(self._holding(), 400.0)

    def test_real_mode_never_gets_the_zero_exit(self):
        # The $0 exit lives only in _paper_sell_for, called only
        # from the paper branch: in real mode the sell computes
        # its amount from real holdings (none here), so the paper
        # holding is untouched and no $0 sale happens.
        self._set_rpc(_DeadRpc(curve=_curve_bytes(
            1_073_000_000_000_000, 0)))
        self.client.post("/choose-mode", data={
            "csrf_token": csrf(self.client, "/dashboard"),
            "mode": "devnet"})
        resp = self._sell_all()
        html = resp.get_data(as_text=True)
        self.assertIn("Nothing was sold", html)
        self.assertNotIn("worth $0", html)
        self.assertEqual(self._holding(), 400.0)


if __name__ == "__main__":
    unittest.main()
