"""Held-$GATE conversion packages (James, 2026-12-20).

New rule: held $GATE CAN buy credits at 10,000 $GATE = 1 trade,
packages 1/10/15/20/25/50 trades, sent to the dev wallet, credited
only after on-chain confirmation, idempotent, live SOL cost shown.
"""
import os
import sqlite3
import tempfile
import unittest
from unittest import mock

import tradingbot.gate_fuel as gate_fuel_mod
from helpers import make_client, make_config, signup

DEV = "4XWpRuKMH5uVGiXkvV5PSKSBi36dBQVSy9QJ59Kvda7Q"
WALLET = "11111111111111111111111111111111"


class _Rpc:
    def __init__(self, balance_units, decimals=6):
        self.balance_units = balance_units
        self.decimals = decimals

    def get_account_info(self, pubkey):
        return {"owner": "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb",
                "data": b""}

    def get_token_account(self, ata):
        if self.balance_units is None:
            return None
        return {"amount": self.balance_units, "decimals": self.decimals}


class _DownRpc:
    def get_account_info(self, pubkey):
        raise RuntimeError("rpc down")


class HeldGateMath(unittest.TestCase):
    def test_packages_and_rate(self):
        self.assertEqual(gate_fuel_mod.HELD_TRADE_PACKAGES,
                         (1, 10, 15, 20, 25, 50))
        self.assertEqual(gate_fuel_mod.GATE_PER_TRADE, 10_000)
        pkg = gate_fuel_mod.held_package(20)
        self.assertEqual(pkg["coins"], 200_000)
        self.assertEqual(pkg["trades"], 20)
        self.assertIsNone(gate_fuel_mod.held_package(7))
        self.assertIsNone(gate_fuel_mod.held_package(0))

    def test_sol_per_trade_math(self):
        # 10,000 GATE at $0.0000028 with SOL $70 -> 0.0004 SOL/trade.
        self.assertAlmostEqual(
            gate_fuel_mod.sol_per_trade(0.0000028, 70.0), 0.0004)
        self.assertIsNone(gate_fuel_mod.sol_per_trade(None, 70.0))
        self.assertIsNone(gate_fuel_mod.sol_per_trade(0.1, None))
        self.assertIsNone(gate_fuel_mod.sol_per_trade(0, 70.0))

    def test_balance_read_and_no_data(self):
        cfg = make_config(tempfile.mkdtemp())
        mint = gate_fuel_mod.gate_mint(cfg)
        bal = gate_fuel_mod.read_held_gate_balance(
            _Rpc(250_000_000_000), WALLET, mint)
        self.assertEqual(bal["whole"], 250_000)
        zero = gate_fuel_mod.read_held_gate_balance(
            _Rpc(None), WALLET, mint)
        self.assertEqual(zero["whole"], 0)
        self.assertIsNone(gate_fuel_mod.read_held_gate_balance(
            _DownRpc(), WALLET, mint))


class HeldGateConvert(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.app, self.client = make_client(self.tmp)
        signup(self.client, "helduser")
        self.db = sqlite3.connect(os.path.join(self.tmp, "test.db"))
        self.db.row_factory = sqlite3.Row
        self.uid = self.db.execute(
            "SELECT id FROM users WHERE username='helduser'"
        ).fetchone()["id"]
        self.db.execute(
            "UPDATE wallets SET pubkey = ? WHERE user_id = ?",
            (WALLET, self.uid))
        self.db.commit()
        self.cfg = make_config(self.tmp)

    def _convert(self, trades=20, key="key-1", price=0.0000028,
                 sol=70.0, balance=250_000_000_000, send=None):
        send = send or mock.Mock(return_value=("sigABC", None))
        with mock.patch.object(
                gate_fuel_mod, "send_bundle_to_dev_wallet", send):
            result = gate_fuel_mod.convert_held_gate(
                self.db, self.cfg, self.uid, trades, key, price, sol,
                rpc_client=_Rpc(balance))
        return result, send

    def test_convert_credits_after_send_exact_amount(self):
        result, send = self._convert()
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["trades_credited"], 20)
        self.assertEqual(result["coins_sent"], 200_000)
        # exact base units to dev wallet from env config
        args = send.call_args[0]
        self.assertIn(200_000_000_000, args)
        self.assertIn(DEV, args)
        self.assertEqual(
            gate_fuel_mod.get_fuel(self.db, self.uid)["trades_remaining"],
            20)

    def test_idempotent_double_tap_no_double_credit(self):
        first, _ = self._convert()
        second, send2 = self._convert()
        self.assertTrue(first["ok"])
        self.assertTrue(second["ok"])
        self.assertTrue(second.get("already_credited"))
        send2.assert_not_called()
        self.assertEqual(
            gate_fuel_mod.get_fuel(self.db, self.uid)["trades_remaining"],
            20)

    def test_insufficient_balance_refuses_no_send(self):
        result, send = self._convert(balance=100_000_000_000)  # 100k
        self.assertFalse(result["ok"])
        self.assertIn("Not enough $GATE", result["error"])
        send.assert_not_called()

    def test_no_price_blocks_confirm(self):
        result, send = self._convert(price=None)
        self.assertFalse(result["ok"])
        self.assertIn("no data", result["error"].lower())
        send.assert_not_called()

    def test_send_failure_no_credit(self):
        result, _ = self._convert(
            send=mock.Mock(return_value=(None, "rpc exploded")))
        self.assertFalse(result["ok"])
        self.assertEqual(
            gate_fuel_mod.get_fuel(self.db, self.uid)["trades_remaining"],
            0)

    def test_unknown_package_refused(self):
        result, send = self._convert(trades=7)
        self.assertFalse(result["ok"])
        send.assert_not_called()


class HeldGatePopup(unittest.TestCase):
    def test_popup_has_balance_dropdown_and_live_cost(self):
        tmp = tempfile.mkdtemp()
        _app, client = make_client(tmp)
        signup(client, "popupuser")
        html = client.get("/wallet").get_data(as_text=True)
        self.assertIn("data-gate-held-balance", html)
        self.assertIn("data-gate-held-select", html)
        for trades in (1, 10, 15, 20, 25, 50):
            self.assertIn(f'value="{trades}"', html)
        self.assertIn("data-gate-held-cost", html)
        self.assertIn("10,000 $GATE = 1 trade", html)


if __name__ == "__main__":
    unittest.main()
