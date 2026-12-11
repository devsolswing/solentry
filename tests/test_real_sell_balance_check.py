"""Real-sell live-balance pre-check (2026-12-10).

The bug: the real-sell pre-check unpacked 2 values from
fetch_chain_token_balances, which returns 3 — every real sell
raised ValueError inside the pre-check's own try/except, so the
check never ran and sells were never validated against the live
on-chain balance. The sell-path test mocks even returned the same
2-tuple, which is why the suite never caught it.

Rules under test:
- A sell exceeding the live on-chain balance is refused, and the
  executor never runs.
- A sell within the live balance proceeds.
- A live-read failure refuses the sell plainly (fail-closed) —
  never silently passes.
- A mint absent from the chain list with both programs answered
  is really gone (balance 0) — refused.
- A mint absent with only its own program answered is really
  gone — refused; a mint under the program that never answered
  cannot be judged from this read, so the sell falls through to
  the executor, which enforces live.
No SOL moves; execution is a recording mock.
"""

import tempfile
import unittest
from unittest import mock

import tradingbot.routes as routes
from helpers import csrf
from test_manual_sell_no_bot import BONDING_MINT, ManualSellBase
from tradingbot.solana import TOKEN_2022_PROGRAM, TOKEN_PROGRAM

SPL = TOKEN_PROGRAM
T2022 = TOKEN_2022_PROGRAM


class TestRealSellBalanceCheck(ManualSellBase):
    def _sell_with_chain(self, mint, form, chain_result,
                         programs=None, curve_complete=False):
        """POST a real sell with the chain balance read faked.

        chain_result is the (balances, ok, answered) 3-tuple from
        fetch_chain_token_balances_detailed; programs is the
        {mint: program} for mint_token_programs, or None to let
        the real helper run. Returns (response, executor mock).
        """
        executor = mock.Mock(side_effect=lambda *a, **k: {
            "status": "executed", "signature": "fakesigSELL",
            "coin_amount": 1.0})
        patches = [
            mock.patch.object(routes, "is_curve_complete",
                              return_value=curve_complete),
            mock.patch.object(
                routes, "fetch_chain_token_balances_detailed",
                return_value=chain_result),
            mock.patch.object(routes, "execute_jupiter_swap"),
            mock.patch.object(routes, "execute_real_trade", executor),
        ]
        if programs is not None:
            patches.append(mock.patch.object(
                routes, "mint_token_programs",
                return_value=programs))
        for p in patches:
            p.start()
        try:
            resp = self.client.post(f"/coins/{mint}/sell", data={
                "csrf_token": csrf(self.client, f"/coins/{mint}"),
                **form})
        finally:
            for p in reversed(patches):
                p.stop()
        return resp, executor

    def _holding(self, mint, amount=10.0):
        self._choose_mode("devnet")
        self.db.execute(
            "INSERT INTO real_holdings (user_id, coin_id, amount, "
            "avg_price) VALUES (?, ?, ?, ?)",
            (self.user_id, mint, amount, 0.01))
        self.db.commit()

    def _row_amount(self, mint):
        row = self.db.execute(
            "SELECT amount FROM real_holdings WHERE user_id = ? AND "
            "coin_id = ?", (self.user_id, mint)).fetchone()
        return None if row is None else float(row["amount"])

    def test_sell_exceeding_live_balance_refused(self):
        # DB says 10 held, the chain says 3: selling 4 is refused
        # and the executor never runs.
        self._holding(BONDING_MINT)
        chain = ([{"mint": BONDING_MINT, "amount": "3000000",
                   "ui_amount": 3.0}], True, {SPL, T2022})
        resp, executor = self._sell_with_chain(
            BONDING_MINT, {"amount": "4"}, chain)
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        self.assertIn("Nothing was sold", html)
        self.assertIn("on-chain right now", html)
        self.assertNotIn("Sold", html)
        self.assertEqual(executor.call_count, 0)
        self.assertAlmostEqual(self._row_amount(BONDING_MINT), 10.0)

    def test_sell_within_live_balance_proceeds(self):
        # Chain says 10 held: selling 4 executes and shrinks the
        # row — the pre-check runs and passes.
        self._holding(BONDING_MINT)
        chain = ([{"mint": BONDING_MINT, "amount": "10000000",
                   "ui_amount": 10.0}], True, {SPL, T2022})
        resp, executor = self._sell_with_chain(
            BONDING_MINT, {"amount": "4"}, chain)
        self.assertEqual(resp.status_code, 200)
        self.assertIn("Sold", resp.get_data(as_text=True))
        self.assertEqual(executor.call_count, 1)
        self.assertAlmostEqual(self._row_amount(BONDING_MINT), 6.0)

    def test_live_read_failure_refuses_plainly(self):
        # Both program reads down: the sell is refused with a
        # plain message instead of silently passing the check.
        self._holding(BONDING_MINT)
        resp, executor = self._sell_with_chain(
            BONDING_MINT, {"amount": "4"}, ([], False, set()))
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        self.assertIn("Nothing was sold", html)
        # The apostrophe renders HTML-escaped in the page.
        self.assertIn("couldn&#39;t be read right now", html)
        self.assertNotIn("Sold", html)
        self.assertEqual(executor.call_count, 0)
        self.assertAlmostEqual(self._row_amount(BONDING_MINT), 10.0)

    def test_mint_absent_both_answered_is_zero(self):
        # Both programs answered and the mint is in neither list:
        # the balance is really 0 — selling anything is refused.
        self._holding(BONDING_MINT)
        resp, executor = self._sell_with_chain(
            BONDING_MINT, {"amount": "4"},
            ([], True, {SPL, T2022}))
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        self.assertIn("Nothing was sold", html)
        self.assertIn("You hold 0.0000", html)
        self.assertEqual(executor.call_count, 0)

    def test_mint_absent_own_program_answered_is_zero(self):
        # Only SPL answered, and the mint is an SPL mint: the
        # answered program lists every account it owns, so the
        # mint's absence means the balance is really 0.
        self._holding(BONDING_MINT)
        resp, executor = self._sell_with_chain(
            BONDING_MINT, {"amount": "4"}, ([], True, {SPL}),
            programs={BONDING_MINT: SPL})
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        self.assertIn("Nothing was sold", html)
        self.assertIn("You hold 0.0000", html)
        self.assertEqual(executor.call_count, 0)

    def test_mint_absent_unanswered_program_falls_through(self):
        # Only SPL answered, but the mint is a Token-2022 mint:
        # this read says nothing about it, so the check leaves it
        # alone and the executor decides (here: executes).
        self._holding(BONDING_MINT)
        resp, executor = self._sell_with_chain(
            BONDING_MINT, {"amount": "4"}, ([], True, {SPL}),
            programs={BONDING_MINT: T2022})
        self.assertEqual(resp.status_code, 200)
        self.assertIn("Sold", resp.get_data(as_text=True))
        self.assertEqual(executor.call_count, 1)
        self.assertAlmostEqual(self._row_amount(BONDING_MINT), 6.0)


if __name__ == "__main__":
    unittest.main()
