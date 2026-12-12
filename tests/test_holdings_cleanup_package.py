"""Holdings cleanup package (2026-12-11, James: "fix this ASAP").

The homepage still showed sold/reclaimed coins at full amounts and
an inflated TOTAL PORTFOLIO VALUE. Rules under test:
- Retroactive write-through cleanup: a COMPLETE chain read (both
  token programs answered) permanently deletes real_holdings and
  real bot_positions rows for mints the chain proves absent.
  Partial/failed reads delete nothing. Paper and legacy symbol
  rows are never touched. A buy landing mid-read survives.
- Honest total: when the token read fails, the portfolio total is
  wallet SOL only, labelled so on Home and Markets — unconfirmed
  rows never inflate it.
- CAD label: the USD-computed figure and the currency selector
  say USD (no FX conversion exists).
- Read resilience: token-program failures are logged (method +
  program + error); JSON-RPC error responses fail over to the
  backup endpoint (sendTransaction never re-sent).
No SOL moves in these tests; sends are never confirmed.
"""

import tempfile
import unittest
from unittest import mock

import tradingbot.home_holdings as home_holdings
import tradingbot.routes as routes
from helpers import make_client, signup
from tradingbot.solana import (TOKEN_2022_PROGRAM, TOKEN_PROGRAM,
                               RpcError, SolanaRpcClient, base58_encode)

SPL = TOKEN_PROGRAM
T2022 = TOKEN_2022_PROGRAM
MINT_GONE = base58_encode(bytes([41]) * 32)
MINT_HELD = base58_encode(bytes([42]) * 32)
MINT_PAPER = base58_encode(bytes([43]) * 32)


def _accounts(mint, ui_amount):
    return {"value": [{
        "account": {"data": {"parsed": {"info": {
            "mint": mint,
            "tokenAmount": {
                "amount": str(int(ui_amount * 10 ** 6)),
                "decimals": 6, "uiAmount": float(ui_amount)}}}}}}]}


class ChainRpc:
    """getTokenAccountsByOwner per program; balance read works."""

    def __init__(self, spl=None, token_2022=None, fail=False,
                 on_call=None):
        self._results = {SPL: spl, T2022: token_2022}
        self._fail = fail
        self._on_call = on_call

    def _call(self, method, params):
        if self._on_call is not None:
            self._on_call()
        if self._fail:
            raise RuntimeError("rpc down")
        program_id = (params[1] or {}).get("programId")
        result = self._results.get(program_id)
        if isinstance(result, Exception):
            raise result
        return result if result is not None else {"value": []}

    def get_balance_lamports(self, pubkey):
        return 226_370_000  # 0.22637 SOL

    def get_multiple_accounts(self, pubkeys):
        return {m: {"owner": SPL} for m in pubkeys}


class _Base(unittest.TestCase):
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

    def _bot(self):
        cur = self.db.execute(
            "INSERT INTO bots (user_id, name, strategy, "
            "api_token_hash) VALUES (?, 'b', 'balanced', 'hash')",
            (self.user_id,))
        self.db.commit()
        return cur.lastrowid

    def _seed_gone(self):
        bot_id = self._bot()
        self.db.execute(
            "INSERT INTO real_holdings (user_id, coin_id, amount, "
            "avg_price) VALUES (?, ?, 8701828.9508, 0.0001)",
            (self.user_id, MINT_GONE))
        self.db.execute(
            "INSERT INTO bot_positions (user_id, bot_id, coin_id, "
            "amount, avg_price, mode) VALUES (?, ?, ?, 100.0, 0.1, "
            "'real')", (self.user_id, bot_id, MINT_GONE))
        self.db.execute(
            "INSERT INTO bot_positions (user_id, bot_id, coin_id, "
            "amount, avg_price, mode) VALUES (?, ?, ?, 100.0, 0.1, "
            "'paper')", (self.user_id, bot_id, MINT_PAPER))
        self.db.execute(
            "INSERT INTO paper_holdings (user_id, coin_id, amount, "
            "avg_price) VALUES (?, ?, 5.0, 1.0)",
            (self.user_id, MINT_GONE))
        self.db.execute(
            "INSERT INTO real_holdings (user_id, coin_id, amount, "
            "avg_price) VALUES (?, 'LEGACY', 3.0, 1.0)",
            (self.user_id,))
        self.db.commit()
        return bot_id

    def _count(self, table, coin_id, mode=None):
        sql = (f"SELECT COUNT(*) AS n FROM {table} "
               "WHERE user_id = ? AND coin_id = ?")
        args = [self.user_id, coin_id]
        if mode is not None:
            sql += " AND mode = ?"
            args.append(mode)
        return self.db.execute(sql, args).fetchone()["n"]

    def _reconcile(self, rpc):
        with mock.patch.object(routes, "rpc_client_for_url",
                               return_value=rpc):
            return routes._reconciled_real_holdings(
                self.app, self.db, self.user_id)


class TestWriteThroughCleanup(_Base):
    def test_complete_read_deletes_absent_rows_for_good(self):
        self._seed_gone()
        self.db.execute(
            "INSERT INTO real_holdings (user_id, coin_id, amount, "
            "avg_price) VALUES (?, ?, 10.0, 1.0)",
            (self.user_id, MINT_HELD))
        self.db.commit()
        rpc = ChainRpc(spl=_accounts(MINT_HELD, 10.0))
        with self.assertLogs("tradingbot.routes",
                             level="INFO") as logs:
            rows, chain_ok, chain_complete = self._reconcile(rpc)
        self.assertTrue(chain_ok)
        self.assertTrue(chain_complete)
        self.assertEqual(self._count("real_holdings", MINT_GONE), 0)
        self.assertEqual(
            self._count("bot_positions", MINT_GONE, "real"), 0)
        # Held mint, paper rows and legacy symbol rows untouched.
        self.assertEqual(self._count("real_holdings", MINT_HELD), 1)
        self.assertEqual(self._count("paper_holdings", MINT_GONE), 1)
        self.assertEqual(
            self._count("bot_positions", MINT_PAPER, "paper"), 1)
        self.assertEqual(self._count("real_holdings", "LEGACY"), 1)
        self.assertTrue(any(MINT_GONE in line
                            for line in logs.output))
        kept = {r["coin_id"] for r in rows}
        self.assertNotIn(MINT_GONE, kept)
        self.assertIn(MINT_HELD, kept)

    def test_partial_read_deletes_nothing(self):
        self._seed_gone()
        rpc = ChainRpc(token_2022=RuntimeError("2022 down"))
        rows, chain_ok, chain_complete = self._reconcile(rpc)
        self.assertTrue(chain_ok)
        self.assertFalse(chain_complete)
        self.assertEqual(self._count("real_holdings", MINT_GONE), 1)
        self.assertEqual(
            self._count("bot_positions", MINT_GONE, "real"), 1)

    def test_failed_read_deletes_nothing(self):
        self._seed_gone()
        rows, chain_ok, chain_complete = self._reconcile(
            ChainRpc(fail=True))
        self.assertFalse(chain_ok)
        self.assertFalse(chain_complete)
        self.assertEqual(self._count("real_holdings", MINT_GONE), 1)
        self.assertEqual(
            self._count("bot_positions", MINT_GONE, "real"), 1)

    def test_buy_landing_mid_read_survives(self):
        self._seed_gone()
        bumped = []

        def buy_lands():
            if bumped:
                return
            bumped.append(True)
            self.db.execute(
                "UPDATE real_holdings SET amount = amount + 500 "
                "WHERE user_id = ? AND coin_id = ?",
                (self.user_id, MINT_GONE))
            self.db.commit()

        rows, chain_ok, chain_complete = self._reconcile(
            ChainRpc(on_call=buy_lands))
        self.assertTrue(chain_complete)
        # The amount changed after the snapshot: the manual row
        # (the fresh buy) must not be deleted by the stale read.
        self.assertEqual(self._count("real_holdings", MINT_GONE), 1)


class TestHonestTotalAndUsdLabel(_Base):
    def _patches(self, rpc):
        return [
            mock.patch.object(routes, "rpc_client_for_url",
                              return_value=rpc),
            mock.patch.object(routes, "_feed_sol_price_usd",
                              return_value=100.0),
            mock.patch.object(
                routes, "_chain_prices_for_mints",
                return_value={MINT_GONE: 2.0}),
            mock.patch.object(routes, "fetch_mint_identities",
                              return_value={}),
            mock.patch.object(routes, "ensure_coin_meta",
                              return_value=None),
            mock.patch.object(home_holdings, "ensure_coin_meta",
                              return_value=None),
            mock.patch.object(home_holdings, "_default_get",
                              return_value={"pairs": []}),
            mock.patch.object(home_holdings, "_default_head",
                              return_value=(404, "text/html")),
            mock.patch.object(
                routes, "_markets_sections",
                return_value={
                    "movers": [], "losers": [], "new_coins": [],
                    "graduated_rows": [],
                    "trades": {"error": "not connected"},
                    "markets_error": None}),
        ]

    def test_stale_total_is_wallet_sol_only_and_labelled(self):
        # 10 coins at $2 = $20 = 0.2 SOL of unconfirmed rows on
        # top of 0.22637 wallet SOL. The old total read 0.4264.
        self.db.execute(
            "INSERT INTO real_holdings (user_id, coin_id, amount, "
            "avg_price) VALUES (?, ?, 10.0, 1.0)",
            (self.user_id, MINT_GONE))
        self.db.commit()
        patches = self._patches(ChainRpc(fail=True))
        for p in patches:
            p.start()
        try:
            html = self.client.get("/wallet").get_data(as_text=True)
            self.assertIn("0.2264 SOL", html)
            self.assertNotIn("0.4264 SOL", html)
            self.assertIn("≈ $22.64 USD", html)
            self.assertIn("Wallet SOL only", html)
            self.assertIn("🇺🇸", html)
            self.assertNotIn("🇨🇦", html)
            data = self.client.get("/api/markets").get_json()
            self.assertTrue(data["portfolio"]["stale"])
            self.assertAlmostEqual(data["portfolio"]["sol"],
                                   0.22637, places=5)
            markets = self.client.get(
                "/markets").get_data(as_text=True)
            self.assertIn("Wallet SOL only", markets)
        finally:
            for p in reversed(patches):
                p.stop()

    def test_paper_total_and_selector_say_usd(self):
        self.db.execute(
            "UPDATE users SET active_mode = 'paper' WHERE id = ?",
            (self.user_id,))
        self.db.commit()
        html = self.client.get("/wallet").get_data(as_text=True)
        self.assertIn("$100.00 USD", html)
        self.assertIn("Prices are shown in USD.", html)
        self.assertNotIn("🇨🇦", html)


class TestReadResilience(unittest.TestCase):
    def test_program_failures_are_logged(self):
        class Down:
            def _call(self, method, params):
                raise RuntimeError("rate limited -32600")

        with self.assertLogs("tradingbot.home_holdings",
                             level="WARNING") as logs:
            balances, ok, answered = \
                home_holdings.fetch_chain_token_balances_detailed(
                    Down(), "WALLET")
        self.assertEqual((balances, ok, answered), ([], False, set()))
        self.assertEqual(len(logs.output), 2)
        for line in logs.output:
            self.assertIn("getTokenAccountsByOwner", line)
            self.assertIn("rate limited", line)

    def test_json_error_fails_over_and_last_error_raises(self):
        calls = []

        def both_error(url, payload):
            calls.append(url)
            code = -32000 if "primary" in url else -32601
            return {"error": {"code": code, "message": "nope"}}

        client = SolanaRpcClient(
            "https://primary.example", http_post=both_error,
            fallback_rpc_url="https://fallback.example")
        with self.assertRaises(RpcError) as ctx:
            client.get_balance_lamports("1111111111111111")
        self.assertEqual(len(calls), 2)
        self.assertIn("-32601", str(ctx.exception))

    def test_send_transaction_error_is_never_resent(self):
        calls = []

        def rejected(url, payload):
            calls.append(url)
            return {"error": {"code": -32002,
                              "message": "preflight failed"}}

        client = SolanaRpcClient(
            "https://primary.example", http_post=rejected,
            fallback_rpc_url="https://fallback.example")
        with self.assertRaises(RpcError):
            client.send_transaction("AAAA")
        self.assertEqual(calls, ["https://primary.example"])


if __name__ == "__main__":
    unittest.main()
