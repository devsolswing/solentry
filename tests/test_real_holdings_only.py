"""Real-mode holdings list shows only real coins actually held
(2026-12-10).

Rules under test — James sold tokens in real mode, reclaimed all
rent (token accounts closed / dust burned), yet the homepage still
listed the sold tokens:
- Reclaim drops the holding: when a reclaim closes/burns a token's
  account, its real_holdings row and its real bot_positions rows go
  too, when no live account for that mint remains. A mint with
  another live account keeps its rows. Paper rows are never touched.
- A burn's float-dust remainder does not survive: the DB row is
  deleted outright when the mint's accounts are all closed, not
  left at 0.0000001 by the burn subtraction.
- Per-program chain truth: when exactly one token program's read
  answers, a DB row under the answered program with no on-chain
  account is dropped; a row under the failed program (or of unknown
  program) stays. A wholly failed read keeps everything.
- Dust the user still holds on-chain still shows.
No SOL moves in these tests; sends are never confirmed.
"""

import tempfile
import unittest
from unittest import mock

import tradingbot.home_holdings as home_holdings
import tradingbot.routes as routes
from helpers import csrf, make_client, signup
from test_rent_reclaim import (
    FakeReclaimRpc,
    MINT_EMPTY,
    MINT_VALUABLE,
    MINT_ZERO,
    RENT,
    SOL_BALANCE,
    _ata,
)
from tradingbot.solana import TOKEN_2022_PROGRAM, TOKEN_PROGRAM, \
    base58_encode

SPL = TOKEN_PROGRAM
T2022 = TOKEN_2022_PROGRAM
MINT_SPL = base58_encode(bytes([21]) * 32)
MINT_2022 = base58_encode(bytes([22]) * 32)
MINT_OTHER = base58_encode(bytes([23]) * 32)
AUX_ACCOUNT = base58_encode(bytes([31]) * 32)


class _ReclaimBase(unittest.TestCase):
    """make_client app + a real-mode user, reclaim RPC faked."""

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
        self.prices = {MINT_ZERO: 0.0000001, MINT_VALUABLE: 0.002,
                       MINT_EMPTY: 0.0000001}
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
        self.db = db

    def tearDown(self):
        self.price_patch.stop()
        self.rpc_patch.stop()
        self.tmp.cleanup()

    def _set_mode(self, mode):
        self.db.execute(
            "UPDATE users SET active_mode = ? WHERE id = ?",
            (mode, self.user_id))
        self.db.commit()

    def _wallet_pubkey(self):
        return self.db.execute(
            "SELECT pubkey FROM wallets WHERE user_id = ?",
            (self.user_id,)).fetchone()["pubkey"]

    def _confirm(self, account, amount):
        return self.client.post("/wallet/reclaim/confirm", data={
            "csrf_token": csrf(self.client, "/settings"),
            "account": account, "amount": str(amount)})

    def _real_row(self, mint):
        return self.db.execute(
            "SELECT * FROM real_holdings WHERE user_id = ? AND "
            "coin_id = ?", (self.user_id, mint)).fetchone()

    def _make_bot(self, name):
        cur = self.db.execute(
            "INSERT INTO bots (user_id, name, strategy, "
            "api_token_hash) VALUES (?, ?, 'balanced', 'hash')",
            (self.user_id, name))
        self.db.commit()
        return cur.lastrowid


class TestReclaimDropsClosedHoldings(_ReclaimBase):
    def test_close_item_drops_its_real_holding_row(self):
        # The ghost: sold in real mode, chain balance 0, account
        # closed by reclaim — but the DB row was never touched.
        self._set_mode("devnet")
        wallet = self._wallet_pubkey()
        FakeReclaimRpc.accounts = [
            {"account": _ata(wallet, MINT_EMPTY), "mint": MINT_EMPTY,
             "amount": 0, "decimals": 6, "lamports": RENT,
             "program": TOKEN_PROGRAM},
        ]
        self.db.execute(
            "INSERT INTO real_holdings (user_id, coin_id, amount, "
            "avg_price) VALUES (?, ?, 5.0, 1.0)",
            (self.user_id, MINT_EMPTY))
        self.db.commit()
        resp = self._confirm(_ata(wallet, MINT_EMPTY), 0)
        self.assertEqual(resp.status_code, 302)
        self.assertIsNone(self._real_row(MINT_EMPTY))

    def test_burn_dust_remainder_does_not_survive(self):
        # The DB amount (100.0000001) is a float hair above the
        # chain balance the burn removes (100.0): the old
        # subtraction left 0.0000001 and the row kept rendering.
        self._set_mode("devnet")
        wallet = self._wallet_pubkey()
        FakeReclaimRpc.accounts = [
            {"account": _ata(wallet, MINT_ZERO), "mint": MINT_ZERO,
             "amount": 100_000_000, "decimals": 6,
             "lamports": RENT, "program": TOKEN_PROGRAM},
        ]
        self.db.execute(
            "INSERT INTO real_holdings (user_id, coin_id, amount, "
            "avg_price) VALUES (?, ?, 100.0000001, 0.0000001)",
            (self.user_id, MINT_ZERO))
        self.db.commit()
        resp = self._confirm(_ata(wallet, MINT_ZERO), 100_000_000)
        self.assertEqual(resp.status_code, 302)
        self.assertIsNone(self._real_row(MINT_ZERO))

    def test_mint_with_another_live_account_keeps_its_row(self):
        # The same mint in a second (auxiliary) account still
        # holds $0.20: closing the empty account must not hide it.
        self._set_mode("devnet")
        wallet = self._wallet_pubkey()
        self.prices[MINT_EMPTY] = 0.002
        FakeReclaimRpc.accounts = [
            {"account": _ata(wallet, MINT_EMPTY), "mint": MINT_EMPTY,
             "amount": 0, "decimals": 6, "lamports": RENT,
             "program": TOKEN_PROGRAM},
            {"account": AUX_ACCOUNT, "mint": MINT_EMPTY,
             "amount": 100_000_000, "decimals": 6,
             "lamports": RENT, "program": TOKEN_PROGRAM},
        ]
        self.db.execute(
            "INSERT INTO real_holdings (user_id, coin_id, amount, "
            "avg_price) VALUES (?, ?, 100.0, 0.0000001)",
            (self.user_id, MINT_EMPTY))
        self.db.commit()
        resp = self._confirm(_ata(wallet, MINT_EMPTY), 0)
        self.assertEqual(resp.status_code, 302)
        row = self._real_row(MINT_EMPTY)
        self.assertIsNotNone(row)
        self.assertAlmostEqual(float(row["amount"]), 100.0)

    def test_bot_positions_go_with_the_mint_paper_untouched(self):
        # A real bot position in the reclaimed mint is gone with
        # it; a paper bot position and a paper holding of the same
        # mint are never touched by a real reclaim.
        self._set_mode("devnet")
        wallet = self._wallet_pubkey()
        FakeReclaimRpc.accounts = [
            {"account": _ata(wallet, MINT_EMPTY), "mint": MINT_EMPTY,
             "amount": 0, "decimals": 6, "lamports": RENT,
             "program": TOKEN_PROGRAM},
        ]
        real_bot = self._make_bot("realbot")
        paper_bot = self._make_bot("paperbot")
        self.db.execute(
            "INSERT INTO bot_positions (user_id, bot_id, coin_id, "
            "amount, avg_price, mode) VALUES (?, ?, ?, 3.0, 1.0, "
            "'real')", (self.user_id, real_bot, MINT_EMPTY))
        self.db.execute(
            "INSERT INTO bot_positions (user_id, bot_id, coin_id, "
            "amount, avg_price, mode) VALUES (?, ?, ?, 3.0, 1.0, "
            "'paper')", (self.user_id, paper_bot, MINT_EMPTY))
        self.db.execute(
            "INSERT INTO paper_holdings (user_id, coin_id, amount, "
            "avg_price) VALUES (?, ?, 7.0, 1.0)",
            (self.user_id, MINT_EMPTY))
        self.db.commit()
        resp = self._confirm(_ata(wallet, MINT_EMPTY), 0)
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(self.db.execute(
            "SELECT COUNT(*) c FROM bot_positions WHERE user_id = ? "
            "AND coin_id = ? AND mode = 'real'",
            (self.user_id, MINT_EMPTY)).fetchone()["c"], 0)
        self.assertEqual(self.db.execute(
            "SELECT COUNT(*) c FROM bot_positions WHERE user_id = ? "
            "AND coin_id = ? AND mode = 'paper'",
            (self.user_id, MINT_EMPTY)).fetchone()["c"], 1)
        self.assertIsNotNone(self.db.execute(
            "SELECT * FROM paper_holdings WHERE user_id = ? AND "
            "coin_id = ?", (self.user_id, MINT_EMPTY)).fetchone())


def _db_rows(*amounts):
    return [{"coin_id": mint, "amount": amount, "avg_price": 1.0}
            for mint, amount in amounts]


class TestPerProgramReconcile(unittest.TestCase):
    def test_answered_program_drop_failed_program_kept(self):
        # SPL answered, Token-2022 down: the SPL coin with no
        # account is really gone; the 2022 coin stays — that read
        # said nothing about it.
        merged = home_holdings.reconcile_holdings(
            _db_rows((MINT_SPL, 10.0), (MINT_2022, 10.0),
                     (MINT_OTHER, 10.0)),
            [], chain_complete=False,
            answered_programs={SPL},
            program_for_mint={MINT_SPL: SPL, MINT_2022: T2022})
        kept = {r["coin_id"] for r in merged}
        self.assertNotIn(MINT_SPL, kept)
        self.assertIn(MINT_2022, kept)
        # Unknown program: kept, never dropped on a guess.
        self.assertIn(MINT_OTHER, kept)

    def test_wholly_failed_read_keeps_everything(self):
        merged = home_holdings.reconcile_holdings(
            _db_rows((MINT_SPL, 10.0), (MINT_2022, 10.0)),
            [], chain_complete=False, answered_programs=set(),
            program_for_mint={MINT_SPL: SPL, MINT_2022: T2022})
        self.assertEqual(len(merged), 2)

    def test_complete_read_still_drops_every_absent_row(self):
        merged = home_holdings.reconcile_holdings(
            _db_rows((MINT_SPL, 10.0), (MINT_2022, 10.0)),
            [], chain_complete=True)
        self.assertEqual(merged, [])

    def test_dust_still_held_on_chain_still_shows(self):
        merged = home_holdings.reconcile_holdings(
            _db_rows((MINT_SPL, 10.0)),
            [{"mint": MINT_SPL, "amount": 1, "decimals": 6,
              "ui_amount": 0.000001}],
            chain_complete=False, answered_programs={SPL},
            program_for_mint={MINT_SPL: SPL})
        self.assertEqual(len(merged), 1)
        self.assertAlmostEqual(merged[0]["amount"], 0.000001)


class TestMintTokenPrograms(unittest.TestCase):
    def test_batched_owner_lookup_and_cache(self):
        class Rpc:
            def __init__(self):
                self.calls = 0

            def get_multiple_accounts(self, pubkeys):
                self.calls += 1
                return {m: {"owner": p} for m, p in
                        zip(pubkeys, [SPL, T2022])}

        rpc = Rpc()
        cache = {}
        got = home_holdings.mint_token_programs(
            rpc, [MINT_SPL, MINT_2022], cache=cache)
        self.assertEqual(got, {MINT_SPL: SPL, MINT_2022: T2022})
        self.assertEqual(rpc.calls, 1)
        # Second call is served from the cache — no RPC.
        got = home_holdings.mint_token_programs(
            rpc, [MINT_SPL, MINT_2022], cache=cache)
        self.assertEqual(rpc.calls, 1)
        self.assertEqual(got, {MINT_SPL: SPL, MINT_2022: T2022})

    def test_failed_lookup_is_not_cached_and_never_raises(self):
        class Rpc:
            def get_multiple_accounts(self, pubkeys):
                raise RuntimeError("rpc down")

        got = home_holdings.mint_token_programs(
            Rpc(), [MINT_SPL], cache={})
        self.assertEqual(got, {})


class _PartialChainBase(unittest.TestCase):
    """make_client app + a real-mode user, chain RPC faked."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app, self.client = make_client(self.tmp.name)
        signup(self.client, "alice")
        self.db = self.app.config["DB"]
        self.user_id = self.db.execute(
            "SELECT id FROM users WHERE username = 'alice'"
        ).fetchone()["id"]
        self.db.execute(
            "UPDATE users SET active_mode = 'devnet' WHERE id = ?",
            (self.user_id,))
        self.db.commit()

    def tearDown(self):
        self.tmp.cleanup()


class PartialChainRpc:
    """SPL answers, Token-2022 fails; mint owners via a map."""

    def __init__(self, owners):
        self._owners = owners

    def _call(self, method, params):
        program_id = (params[1] or {}).get("programId")
        if program_id == T2022:
            raise RuntimeError("2022 down")
        return {"value": []}

    def get_multiple_accounts(self, pubkeys):
        return {m: {"owner": self._owners[m]} for m in pubkeys
                if m in self._owners}


class TestReconciledPartialRead(_PartialChainBase):
    def test_partial_read_drops_only_the_answered_programs_coins(
            self):
        for mint in (MINT_SPL, MINT_2022):
            self.db.execute(
                "INSERT INTO real_holdings (user_id, coin_id, "
                "amount, avg_price) VALUES (?, ?, 10.0, 1.0)",
                (self.user_id, mint))
        self.db.commit()
        rpc = PartialChainRpc({MINT_SPL: SPL, MINT_2022: T2022})
        with mock.patch.object(
                routes, "rpc_client_for_url", return_value=rpc):
            rows, chain_ok, chain_complete = \
                routes._reconciled_real_holdings(
                    self.app, self.db, self.user_id)
        self.assertTrue(chain_ok)
        self.assertFalse(chain_complete)
        kept = {r["coin_id"] for r in rows}
        # SPL answered and lists no account for the coin: gone.
        self.assertNotIn(MINT_SPL, kept)
        # Token-2022 never answered: the coin stays listed.
        self.assertIn(MINT_2022, kept)


if __name__ == "__main__":
    unittest.main()
