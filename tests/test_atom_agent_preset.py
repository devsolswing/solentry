"""Atom Agent preset (2026-12-11): James's spec — verified entry.

Buy only once a coin is verified by filters: stage 1 fast filters
screen every fresh launch, deep checks run on only a few
survivors, and a coin that pumped past the entry band during
verification is skipped — never chase. Sell ALL at +39% (no
ladder), stop loss 10%, 15% position size, max 3 open, and the
breaker: 3 losses in a row stops the agent until the user
switches it back on. Paper only, silent off.

Every gate, exit, the breaker and the Page 6 card are tested
here, on the same fake-RPC / fake-feed / fake-scan harness as the
Rex and Middy tests. No live network: the fake RPC serves the
bonding-curve, metadata, top-10 and authority surface the deep
check and the pre-buy scam gate read; the fake feed serves the
live ticks the loop reprices onto.

The honest map lives in rules.ATOM_NOTES and the staging
MANIFEST: dev history, bundled launches, socials real-vs-fake
and hype/news are NOT enforced (no data source) — closest
versions are, and these tests assert the closest versions that
ARE enforced and that the not-enforced rules are never faked.
"""

import hashlib
import json
import struct
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

import tradingbot.routes as routes
import tradingbot.silent_loop as sl
from helpers import csrf, make_client, make_config, signup
from tradingbot.coin_meta import metadata_pda
from tradingbot.pumpfun import bonding_curve_pda
from tradingbot.rules import (ATOM_BUY_SIZE_PCT, ATOM_CATEGORY,
                              ATOM_MAX_OPEN_TRADES, ATOM_NOTES,
                              ATOM_PRESET_NAME, ATOM_STOP_LOSS_PCT,
                              atom_ruleset, preset_bots,
                              summarize_rules, validate_ruleset)
from tradingbot.silent_loop import run_once

# Valid base58 addresses (no "I"/"O"/"l"/"0").
ATOM_MINT = "A111111111111111111111111111111111111111111"
ATOM_MINT2 = "B111111111111111111111111111111111111111111"
ATOM_MINT3 = "C111111111111111111111111111111111111111111"
ATOM_MINT4 = "D111111111111111111111111111111111111111111"
ALL_MINTS = (ATOM_MINT, ATOM_MINT2, ATOM_MINT3, ATOM_MINT4)


def _now(offset_seconds=0):
    return (datetime.now(timezone.utc)
            + timedelta(seconds=offset_seconds)).strftime(
                "%Y-%m-%dT%H:%M:%SZ")


def _created_ms(age_minutes=10):
    return int((datetime.now(timezone.utc)
                - timedelta(minutes=age_minutes)).timestamp() * 1000)


def _entry(mint, price, volume_m5=5000, volume_h1=12000, buys=90,
           sells=40, mcap=25000, social_links=2, age_minutes=10,
           symbol=None):
    """A clean Atom Agent candidate: socials published, 90 buys vs
    40 sells in 5 minutes, $5,000 of 5-minute volume on a $25,000
    market cap (turnover 0.2), 10 minutes old. The 5-minute gain
    comes from the loop's recorded marks, never from this entry."""
    return {"mint": mint, "symbol": symbol or mint[:6],
            "name": mint, "price_usd": price,
            "change_5m_pct": None, "change_1h_pct": None,
            "change_6h_pct": None, "change_24h_pct": None,
            "liquidity_usd": 1000, "market_cap_usd": mcap,
            "dex_id": "pumpfun", "pair_address": "pair" + mint,
            "pair_created_at": _created_ms(age_minutes),
            "volume_m5_usd": volume_m5, "volume_h1_usd": volume_h1,
            "txns_m5_buys": buys, "txns_m5_sells": sells,
            "social_links": social_links}


def _curve_bytes(progress_pct, complete=False):
    virtual = int(round((1.0 - progress_pct / 100.0)
                        * 1_073_000_000_000_000))
    return (b"\x00" * 8
            + struct.pack("<Q", virtual)
            + struct.pack("<Q", 30_000_000_000)
            + struct.pack("<Q", 0)
            + struct.pack("<Q", 0)
            + struct.pack("<Q", 1_000_000_000_000_000)
            + (b"\x01" if complete else b"\x00"))


def _borsh_str(text):
    raw = text.encode("utf-8")
    return struct.pack("<I", len(raw)) + raw


def _metadata_bytes(uri="https://example.com/meta.json"):
    return (b"\x04" + b"\x00" * 32 + b"\x00" * 32
            + _borsh_str("Atom Coin") + _borsh_str("ATOM")
            + _borsh_str(uri))


class _FakeScan:
    def __init__(self, entries):
        self.entries = list(entries)

    def __call__(self, mints=None):
        prices = {e["mint"]: e for e in self.entries}
        return {"candidates": list(self.entries), "prices": prices,
                "source": "dexscreener", "as_of": "test",
                "error": None}


def _empty_prices():
    return {"prices": {}, "source": "snapshot", "as_of": "test"}


class _FakeRpc:
    """Solana RPC stand-in: curve + metadata accounts for every
    test mint, top-10 at a configurable share, authorities
    revoked. A clean coin passes every gate by default."""

    def __init__(self, progress_pct=30.0,
                 uri="https://example.com/meta.json",
                 top10_total=50_000_000, complete=False):
        self.progress_pct = progress_pct
        self.uri = uri
        self.top10_total = top10_total
        self.complete = complete
        self.curve_addrs = {bonding_curve_pda(m)[0]
                            for m in ALL_MINTS}
        self.meta_addrs = {metadata_pda(m) for m in ALL_MINTS}
        self.urls = []

    def __call__(self, url):
        self.urls.append(url)
        return self

    def get_account_info(self, pubkey):
        if pubkey in self.curve_addrs:
            return {"data": _curve_bytes(self.progress_pct,
                                         self.complete)}
        if pubkey in self.meta_addrs:
            return {"data": _metadata_bytes(self.uri)}
        return None

    def get_token_largest_accounts(self, mint):
        share = self.top10_total // 10
        return [{"address": f"acct{i}", "amount": str(share),
                 "decimals": 6, "uiAmount": 0.0} for i in range(10)]

    def get_token_supply(self, mint):
        return 1_000_000_000

    def get_mint_authorities(self, mint):
        return (False, False)

    def get_balance_lamports(self, pubkey):
        return 0


class _FakeFeed:
    def __init__(self, ticks=None):
        self.ticks = ticks or {}

    def snapshot(self, coin_ids=None):
        out = {}
        for cid in (coin_ids or list(self.ticks)):
            if cid in self.ticks:
                out[cid] = {"coin_id": cid,
                            "price": self.ticks[cid],
                            "source": "test", "stale": False}
        return out

    def tick_age_seconds(self, coin_id, now=None):
        return 0.0 if coin_id in self.ticks else None

    def live_price(self, coin_id, now=None):
        price = self.ticks.get(coin_id)
        return float(price) if price is not None else None

    def live_tick(self, coin_id, now=None):
        if coin_id not in self.ticks:
            return None
        return {"coin_id": coin_id, "price": self.ticks[coin_id],
                "source": "test", "stale": False}

    def change_over(self, coin_id, window_seconds, now=None):
        return None

    def sanitize_prices_data(self, data):
        return data

    def sanitize_trenches(self, data):
        return data

    def set_tick_listener(self, callback):
        self._listener = callback


class AtomBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app, self.client = make_client(self.tmp.name)
        self.rpc_patch = mock.patch.object(routes, "SolanaRpcClient")
        self.rpc_patch.start()
        signup(self.client, "alice")
        self.db = self.app.config["DB"]
        self.cfg = self.app.config["TRADINGBOT_CONFIG"]
        self.user_id = self.db.execute(
            "SELECT id FROM users WHERE username = 'alice'"
        ).fetchone()["id"]
        self.fake_rpc = _FakeRpc()
        for mint in ALL_MINTS:
            self._seed_meta(mint)
        sl._SELL_IN_FLIGHT.clear()
        sl._TOP10_SKIP_LOGGED_AT.clear()
        with sl._TICK_DIRTY_LOCK:
            sl._TICK_DIRTY_MINTS.clear()
        sl._TICK_EVENT.clear()

    def tearDown(self):
        self.rpc_patch.stop()
        self.tmp.cleanup()

    def _seed_meta(self, mint, name="Atom Coin", symbol="ATOM"):
        self.db.execute(
            "INSERT INTO coin_meta (mint, name, symbol, image_url, "
            "source, fetched_at) VALUES (?, ?, ?, NULL, 'metaplex', ?) "
            "ON CONFLICT(mint) DO UPDATE SET name = excluded.name, "
            "symbol = excluded.symbol",
            (mint, name, symbol, _now()))
        self.db.commit()

    def _insert_bot(self, rules=None, name="Atom Agent",
                    mode="paper", silent=1, buy_size=15,
                    stop_loss=10, max_open=3):
        cur = self.db.execute(
            "INSERT INTO bots (user_id, name, strategy, coins, "
            "buy_size_pct, stop_loss_pct, mode, silent, "
            "max_open_trades, api_token_hash, rules_json) VALUES "
            "(?, ?, 'bold', '[]', ?, ?, ?, ?, ?, ?, ?)",
            (self.user_id, name, buy_size, stop_loss, mode, silent,
             max_open, hashlib.sha256(b"tok").hexdigest(),
             json.dumps(rules if rules is not None
                        else atom_ruleset())))
        self.db.commit()
        return cur.lastrowid

    def _insert_position(self, bot_id, coin, amount, avg_price,
                         peak=None, orig=None, stage=0,
                         opened_at=None, last_price=None,
                         last_price_at=None):
        self.db.execute(
            "INSERT INTO bot_positions (user_id, bot_id, coin_id, "
            "amount, avg_price, mode, opened_at, peak_price, "
            "orig_amount, ladder_stage, last_price, "
            "last_price_at) VALUES (?, ?, ?, ?, ?, 'paper', ?, ?, "
            "?, ?, ?, ?)",
            (self.user_id, bot_id, coin, amount, avg_price,
             opened_at or _now(),
             peak if peak is not None else avg_price,
             orig if orig is not None else amount, stage,
             last_price if last_price is not None else avg_price,
             last_price_at if last_price_at is not None else _now()))
        self.db.execute(
            "INSERT INTO paper_holdings (user_id, coin_id, amount, "
            "avg_price) VALUES (?, ?, ?, ?)",
            (self.user_id, coin, amount, avg_price))
        self.db.commit()

    def _insert_mark(self, bot_id, mint, price, when):
        self.db.execute(
            "INSERT INTO scanner_marks (bot_id, mint, price_usd, "
            "recorded_at) VALUES (?, ?, ?, ?)",
            (bot_id, mint, price, when))
        self.db.commit()

    def _reset_scan(self, bot_id):
        self.db.execute(
            "UPDATE bots SET last_scan_at = '' WHERE id = ?",
            (bot_id,))
        self.db.commit()

    def _position(self, bot_id, coin):
        return self.db.execute(
            "SELECT * FROM bot_positions WHERE bot_id = ? "
            "AND coin_id = ?", (bot_id, coin)).fetchone()

    def _run(self, entries, feed=None, executor=None):
        if feed is None:
            feed = _FakeFeed()
        for _e in entries:
            feed.ticks.setdefault(_e["mint"], _e["price_usd"])
        scan = _FakeScan(entries)
        return run_once(self.db, self.cfg,
                        price_fetcher=_empty_prices,
                        trenches_fetcher=scan,
                        rpc_factory=self.fake_rpc,
                        real_executor=executor, feed=feed)

    def _buys(self, outcomes):
        return [a for o in outcomes for a in o["actions"]
                if a["action"] == "buy"]

    def _sells(self, outcomes):
        return [a for o in outcomes for a in o["actions"]
                if a["action"] == "sell"]

    def _skips(self, outcomes):
        return [a for o in outcomes for a in o["actions"]
                if a["action"] == "skip"]

    def _verify_twice(self, bot_id, entry, feed=None,
                      mark_price=None, mark_age_seconds=400):
        """Two scans: stage 1 records the survivor on the first,
        the deep check + buy happen on the second. The mark is
        the 5-minute baseline (+2% at the default prices)."""
        if mark_price is None:
            mark_price = entry["price_usd"] / 1.02
        self._insert_mark(bot_id, entry["mint"], mark_price,
                          _now(-mark_age_seconds))
        first = self._run([entry], feed=feed)
        self._reset_scan(bot_id)
        second = self._run([entry], feed=feed)
        return first, second


class TestAtomRuleset(AtomBase):
    def test_ruleset_validates(self):
        cleaned, err = validate_ruleset(atom_ruleset())
        self.assertIsNone(err, err)
        self.assertEqual(cleaned["kind"], "atom")
        self.assertEqual(cleaned["scan_interval_seconds"], 30)
        self.assertEqual(cleaned["buy"]["window_seconds"], 300)
        self.assertEqual(cleaned["buy"]["metric"], "gain_5m_pct")
        self.assertEqual(cleaned["buy"]["threshold_pct"], 1.0)
        self.assertEqual(cleaned["take_profit_pct"], 39.0)
        self.assertEqual(cleaned["max_hold_seconds"], 1800)
        self.assertEqual(cleaned["trailing_stop_pct"], 8.0)
        self.assertEqual(cleaned["max_new_positions_per_scan"], 1)
        self.assertEqual(cleaned["top10_rug"]["concentration_pct"],
                         15.0)
        # No ladder: the single rung is the +1000% backstop.
        self.assertEqual(cleaned["sell_ladder"],
                         [{"pct_of_position": 100.0,
                           "profit_pct": 1000.0}])
        self.assertEqual(cleaned, atom_ruleset())

    def test_atom_requires_take_profit_and_max_hold(self):
        rules = atom_ruleset()
        del rules["take_profit_pct"]
        _cleaned, err = validate_ruleset(rules)
        self.assertIsNotNone(err)
        rules = atom_ruleset()
        del rules["max_hold_seconds"]
        _cleaned, err = validate_ruleset(rules)
        self.assertIsNotNone(err)

    def test_preset_bots_lists_atom_last(self):
        names = [p["name"] for p in preset_bots()]
        self.assertEqual(names, ["Clyde", "Trenches", "Scanner",
                                 "Gnat", "Pit Sweeper", "Middy",
                                 "Rex", "Atom Agent"])
        atom = next(p for p in preset_bots() if p["key"] == "atom")
        self.assertEqual(atom["endpoint"], "bot_preset_atom")
        self.assertEqual(atom["notes"], ATOM_NOTES)
        self.assertEqual(atom["category"], ATOM_CATEGORY)

    def test_summary_states_verified_entry_and_exits(self):
        text = summarize_rules(atom_ruleset())
        self.assertIn("verifying each one", text)
        self.assertIn("sell ALL at +39%", text)
        self.assertIn("no ladder", text)
        self.assertIn("stop loss 10%", text)
        self.assertIn("3 losses in a row", text)
        self.assertIn("deep check", text)

    def test_notes_state_what_is_not_enforced(self):
        joined = " ".join(ATOM_NOTES)
        self.assertIn("NOT enforced", joined)
        self.assertIn("dev wallet history", joined)
        self.assertIn("bundled launch", joined)
        self.assertIn("socials real vs fake", joined)
        self.assertIn("hype, trend and news", joined)
        self.assertIn("unique buyers", joined)
        self.assertIn("copycat", joined)
        self.assertIn("Paper first", joined)
        self.assertIn("Defaults awaiting James's call", joined)
        self.assertIn("never chase", joined)


class TestAtomEntry(AtomBase):
    def test_first_scan_only_verifies_no_buy(self):
        bot_id = self._insert_bot()
        entry = _entry(ATOM_MINT, 0.0102)
        self._insert_mark(bot_id, ATOM_MINT, 0.0100, _now(-400))
        outcomes = self._run([entry])
        self.assertEqual(self._buys(outcomes), [])
        self.assertIsNone(self._position(bot_id, ATOM_MINT))

    def test_second_scan_deep_checks_and_buys(self):
        bot_id = self._insert_bot()
        _first, second = self._verify_twice(
            bot_id, _entry(ATOM_MINT, 0.0102))
        buys = self._buys(second)
        self.assertEqual(len(buys), 1)
        self.assertEqual(buys[0]["coin"], ATOM_MINT)
        self.assertIsNotNone(self._position(bot_id, ATOM_MINT))

    def test_no_socials_never_buys(self):
        bot_id = self._insert_bot()
        _first, second = self._verify_twice(
            bot_id, _entry(ATOM_MINT, 0.0102, social_links=0))
        self.assertEqual(self._buys(second), [])

    def test_too_few_buys_never_buys(self):
        bot_id = self._insert_bot()
        _first, second = self._verify_twice(
            bot_id, _entry(ATOM_MINT, 0.0102, buys=10, sells=5))
        self.assertEqual(self._buys(second), [])

    def test_weak_buy_sell_ratio_never_buys(self):
        # 90 buys vs 80 sells: dominance passes the buy filter,
        # the 1.5x ratio gate refuses.
        bot_id = self._insert_bot()
        _first, second = self._verify_twice(
            bot_id, _entry(ATOM_MINT, 0.0102, buys=90, sells=80))
        self.assertEqual(self._buys(second), [])

    def test_missing_txn_data_never_buys(self):
        bot_id = self._insert_bot()
        entry = _entry(ATOM_MINT, 0.0102)
        entry["txns_m5_buys"] = None
        entry["txns_m5_sells"] = None
        _first, second = self._verify_twice(bot_id, entry)
        self.assertEqual(self._buys(second), [])

    def test_old_coin_never_buys(self):
        bot_id = self._insert_bot()
        _first, second = self._verify_twice(
            bot_id, _entry(ATOM_MINT, 0.0102, age_minutes=45))
        self.assertEqual(self._buys(second), [])

    def test_missing_creation_time_never_buys(self):
        bot_id = self._insert_bot()
        entry = _entry(ATOM_MINT, 0.0102)
        entry["pair_created_at"] = None
        _first, second = self._verify_twice(bot_id, entry)
        self.assertEqual(self._buys(second), [])

    def test_low_volume_never_buys(self):
        bot_id = self._insert_bot()
        _first, second = self._verify_twice(
            bot_id, _entry(ATOM_MINT, 0.0102, volume_m5=100))
        self.assertEqual(self._buys(second), [])

    def test_thin_turnover_never_buys(self):
        # $1,500 of volume on a $1,000,000 market cap: turnover
        # 0.0015 — a big coin with thin flow fails.
        bot_id = self._insert_bot()
        _first, second = self._verify_twice(
            bot_id, _entry(ATOM_MINT, 0.0102, volume_m5=1500,
                           mcap=1_000_000))
        self.assertEqual(self._buys(second), [])

    def test_gain_below_floor_never_buys(self):
        # +0.5% in 5 minutes: alive but under the 1% floor.
        bot_id = self._insert_bot()
        _first, second = self._verify_twice(
            bot_id, _entry(ATOM_MINT, 0.01005), mark_price=0.0100)
        self.assertEqual(self._buys(second), [])

    def test_copycat_of_older_coin_never_buys(self):
        bot_id = self._insert_bot()
        copy = _entry(ATOM_MINT, 0.0102, symbol="MOON",
                      age_minutes=8)
        original = _entry(ATOM_MINT2, 0.0204, symbol="MOON",
                          age_minutes=20, mcap=90000)
        self._insert_mark(bot_id, ATOM_MINT, 0.0100, _now(-400))
        self._insert_mark(bot_id, ATOM_MINT2, 0.0200, _now(-400))
        self._run([copy, original])
        self._reset_scan(bot_id)
        outcomes = self._run([copy, original])
        bought = [b["coin"] for b in self._buys(outcomes)]
        self.assertNotIn(ATOM_MINT, bought)

    def test_curve_past_band_never_chases(self):
        # Curve 85% filled at deep-check time: past the 70% band
        # — skipped, never chase.
        self.fake_rpc = _FakeRpc(progress_pct=85.0)
        bot_id = self._insert_bot()
        _first, second = self._verify_twice(
            bot_id, _entry(ATOM_MINT, 0.0102))
        self.assertEqual(self._buys(second), [])

    def test_curve_too_early_never_buys(self):
        self.fake_rpc = _FakeRpc(progress_pct=5.0)
        bot_id = self._insert_bot()
        _first, second = self._verify_twice(
            bot_id, _entry(ATOM_MINT, 0.0102))
        self.assertEqual(self._buys(second), [])

    def test_graduated_coin_never_buys(self):
        self.fake_rpc = _FakeRpc(progress_pct=99.0, complete=True)
        bot_id = self._insert_bot()
        _first, second = self._verify_twice(
            bot_id, _entry(ATOM_MINT, 0.0102))
        self.assertEqual(self._buys(second), [])

    def test_no_metadata_uri_never_buys(self):
        self.fake_rpc = _FakeRpc(uri="")
        bot_id = self._insert_bot()
        _first, second = self._verify_twice(
            bot_id, _entry(ATOM_MINT, 0.0102))
        self.assertEqual(self._buys(second), [])

    def test_top10_over_15pct_never_buys(self):
        # Top-10 hold 20% of supply: under the engine's 21%
        # standard, over Atom Agent's 15% cap — refused.
        self.fake_rpc = _FakeRpc(top10_total=200_000_000)
        bot_id = self._insert_bot()
        _first, second = self._verify_twice(
            bot_id, _entry(ATOM_MINT, 0.0102))
        self.assertEqual(self._buys(second), [])

    def test_never_rebuy_same_coin(self):
        bot_id = self._insert_bot()
        _first, second = self._verify_twice(
            bot_id, _entry(ATOM_MINT, 0.0102))
        self.assertEqual(len(self._buys(second)), 1)
        # Close the position, then offer the same coin again:
        # one buy per coin per bot copy, ever.
        self.db.execute(
            "DELETE FROM bot_positions WHERE bot_id = ?",
            (bot_id,))
        self.db.execute(
            "DELETE FROM paper_holdings WHERE user_id = ?",
            (self.user_id,))
        self.db.commit()
        self._reset_scan(bot_id)
        entry = _entry(ATOM_MINT, 0.0102)
        self._run([entry])
        self._reset_scan(bot_id)
        outcomes = self._run([entry])
        self.assertEqual(self._buys(outcomes), [])

    def test_max_three_open(self):
        bot_id = self._insert_bot()
        for mint in (ATOM_MINT2, ATOM_MINT3, ATOM_MINT4):
            self._insert_position(bot_id, mint, 1000, 0.0100)
        _first, second = self._verify_twice(
            bot_id, _entry(ATOM_MINT, 0.0102))
        self.assertEqual(self._buys(second), [])

    def test_position_size_15pct(self):
        bot_id = self._insert_bot()
        balance_before = self.db.execute(
            "SELECT cash_usd FROM paper_portfolio WHERE user_id = ?",
            (self.user_id,)).fetchone()[0]
        _first, second = self._verify_twice(
            bot_id, _entry(ATOM_MINT, 0.0102))
        self.assertEqual(len(self._buys(second)), 1)
        balance_after = self.db.execute(
            "SELECT cash_usd FROM paper_portfolio WHERE user_id = ?",
            (self.user_id,)).fetchone()[0]
        spent = balance_before - balance_after
        self.assertAlmostEqual(spent, balance_before * 0.15,
                               delta=balance_before * 0.01)


class TestAtomExits(AtomBase):
    def _held_bot(self, price_now, avg_price=0.0100, peak=None,
                  opened_seconds_ago=120):
        bot_id = self._insert_bot()
        self._insert_position(
            bot_id, ATOM_MINT, 1000, avg_price, peak=peak,
            opened_at=_now(-opened_seconds_ago),
            last_price=avg_price,
            last_price_at=_now(-opened_seconds_ago))
        return bot_id

    def test_take_profit_sells_all_at_plus_39(self):
        bot_id = self._held_bot(0.0139)
        outcomes = self._run([_entry(ATOM_MINT, 0.0139)])
        sells = self._sells(outcomes)
        self.assertEqual(len(sells), 1)
        self.assertIn("take profit", sells[0]["reason"])
        self.assertIsNone(self._position(bot_id, ATOM_MINT))

    def test_below_take_profit_holds(self):
        # +30% with the peak at the price: under +39%, trailing
        # armed but no pullback — hold.
        bot_id = self._held_bot(0.0130, peak=0.0130)
        outcomes = self._run([_entry(ATOM_MINT, 0.0130)])
        self.assertEqual(self._sells(outcomes), [])
        self.assertIsNotNone(self._position(bot_id, ATOM_MINT))

    def test_stop_loss_10pct_sells(self):
        bot_id = self._held_bot(0.0090)
        outcomes = self._run([_entry(ATOM_MINT, 0.0090)])
        sells = self._sells(outcomes)
        self.assertEqual(len(sells), 1)
        self.assertIn("stop_loss", sells[0]["reason"])
        self.assertIsNone(self._position(bot_id, ATOM_MINT))

    def test_above_stop_holds(self):
        # -5%: above the -10% stop, no other exit — hold.
        bot_id = self._held_bot(0.0095)
        outcomes = self._run([_entry(ATOM_MINT, 0.0095)])
        self.assertEqual(self._sells(outcomes), [])
        self.assertIsNotNone(self._position(bot_id, ATOM_MINT))

    def test_trailing_arms_near_take_profit(self):
        # Peaked +30%, pulled back 8% from the peak to +19.6%:
        # trailing protection locks in the run.
        bot_id = self._held_bot(0.01196, peak=0.0130)
        outcomes = self._run([_entry(ATOM_MINT, 0.01196)])
        sells = self._sells(outcomes)
        self.assertEqual(len(sells), 1)
        self.assertIn("trailing stop", sells[0]["reason"])
        self.assertIsNone(self._position(bot_id, ATOM_MINT))

    def test_trailing_not_armed_below_25(self):
        # Peaked +20%, pulled back to +10.4% (8% off the peak):
        # trailing never armed below +25% — hold.
        bot_id = self._held_bot(0.01104, peak=0.0120)
        outcomes = self._run([_entry(ATOM_MINT, 0.01104)])
        self.assertEqual(self._sells(outcomes), [])
        self.assertIsNotNone(self._position(bot_id, ATOM_MINT))

    def test_time_stop_sells_dead_coin(self):
        # Held 31 minutes at +2%: went nowhere — sell all.
        bot_id = self._held_bot(0.0102, opened_seconds_ago=1860)
        outcomes = self._run([_entry(ATOM_MINT, 0.0102)])
        sells = self._sells(outcomes)
        self.assertEqual(len(sells), 1)
        self.assertIn("time stop", sells[0]["reason"])
        self.assertIsNone(self._position(bot_id, ATOM_MINT))

    def test_time_stop_leaves_working_coin(self):
        # Held 31 minutes at +10%: working — left to the
        # take-profit / trailing / stop exits.
        bot_id = self._held_bot(0.0110, peak=0.0110,
                                opened_seconds_ago=1860)
        outcomes = self._run([_entry(ATOM_MINT, 0.0110)])
        self.assertEqual(self._sells(outcomes), [])
        self.assertIsNotNone(self._position(bot_id, ATOM_MINT))

    def test_rug_sell_overrides(self):
        # -16% inside a minute of marks: the rug sell fires
        # first, before the -10% stop is even considered.
        bot_id = self._held_bot(0.0084, opened_seconds_ago=50)
        outcomes = self._run([_entry(ATOM_MINT, 0.0084)])
        sells = self._sells(outcomes)
        self.assertEqual(len(sells), 1)
        self.assertIn("rug", sells[0]["reason"].lower())
        self.assertIsNone(self._position(bot_id, ATOM_MINT))

    def test_no_exit_without_fresh_price(self):
        bot_id = self._held_bot(0.0139)
        outcomes = self._run([])
        self.assertEqual(self._sells(outcomes), [])
        self.assertIsNotNone(self._position(bot_id, ATOM_MINT))


class TestAtomBreaker(AtomBase):
    def _ledger_sell(self, bot_id, pnl_usd, win):
        self.db.execute(
            "INSERT INTO trade_ledger (trade_id, user_id, bot_id, "
            "coin, side, amount, price, total_usd, pnl_usd, win, "
            "mode, created_at) VALUES (?, ?, ?, ?, 'sell', 1000, "
            "0.01, 10.0, ?, ?, 'paper', ?)",
            (f"t{bot_id}-{pnl_usd}-{win}-{_now()}-{id(self)}-"
             f"{self.db.execute('SELECT COUNT(*) FROM trade_ledger').fetchone()[0]}",
             self.user_id, bot_id, ATOM_MINT, pnl_usd, win,
             _now()))
        self.db.commit()

    def _silent(self, bot_id):
        return self.db.execute(
            "SELECT silent FROM bots WHERE id = ?",
            (bot_id,)).fetchone()[0]

    def test_three_losses_stop_the_agent(self):
        bot_id = self._insert_bot()
        for _ in range(3):
            self._ledger_sell(bot_id, -5.0, 0)
        outcomes = self._run([_entry(ATOM_MINT, 0.0102)])
        self.assertEqual(self._buys(outcomes), [])
        skips = [s for s in self._skips(outcomes)
                 if "atom breaker" in s["reason"]]
        self.assertEqual(len(skips), 1)
        # Flat, so it switched itself OFF.
        self.assertEqual(self._silent(bot_id), 0)

    def test_two_losses_do_not_stop(self):
        bot_id = self._insert_bot()
        for _ in range(2):
            self._ledger_sell(bot_id, -5.0, 0)
        _first, second = self._verify_twice(
            bot_id, _entry(ATOM_MINT, 0.0102))
        self.assertEqual(len(self._buys(second)), 1)
        self.assertEqual(self._silent(bot_id), 1)

    def test_win_resets_the_streak(self):
        bot_id = self._insert_bot()
        self._ledger_sell(bot_id, -5.0, 0)
        self._ledger_sell(bot_id, -5.0, 0)
        self._ledger_sell(bot_id, 9.0, 1)
        self._ledger_sell(bot_id, -5.0, 0)
        self._ledger_sell(bot_id, -5.0, 0)
        _first, second = self._verify_twice(
            bot_id, _entry(ATOM_MINT, 0.0102))
        self.assertEqual(len(self._buys(second)), 1)
        self.assertEqual(self._silent(bot_id), 1)

    def test_breakeven_neither_counts_nor_resets(self):
        bot_id = self._insert_bot()
        self._ledger_sell(bot_id, -5.0, 0)
        self._ledger_sell(bot_id, -5.0, 0)
        self._ledger_sell(bot_id, 0.0, None)
        self._ledger_sell(bot_id, -5.0, 0)
        outcomes = self._run([_entry(ATOM_MINT, 0.0102)])
        self.assertEqual(self._buys(outcomes), [])
        self.assertEqual(self._silent(bot_id), 0)

    def test_breaker_keeps_exits_while_holding(self):
        # Tripped with a position open: buys stop, but the
        # position keeps its exits and the bot does NOT switch
        # off until flat.
        bot_id = self._insert_bot()
        for _ in range(3):
            self._ledger_sell(bot_id, -5.0, 0)
        self._insert_position(bot_id, ATOM_MINT, 1000, 0.0100)
        outcomes = self._run([_entry(ATOM_MINT, 0.0090)])
        sells = self._sells(outcomes)
        self.assertEqual(len(sells), 1)
        self.assertIn("stop_loss", sells[0]["reason"])
        self.assertEqual(self._buys(outcomes), [])
        # The sell flattened it on this pass; the switch-off
        # lands on the next flat pass.
        self._reset_scan(bot_id)
        self._run([])
        self.assertEqual(self._silent(bot_id), 0)

    def test_manual_switch_on_reenables(self):
        bot_id = self._insert_bot()
        for _ in range(3):
            self._ledger_sell(bot_id, -5.0, 0)
        self._run([])
        self.assertEqual(self._silent(bot_id), 0)
        # The user switches silent back on through the confirm
        # flow — that is the acknowledgement.
        self.client.get("/bots", query_string={"mode": "paper"})
        resp = self.client.post(
            f"/bots/{bot_id}/silent",
            data={"csrf_token": csrf(self.client, "/bots"),
                  "confirmed": "yes", "silent": "1"})
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(self._silent(bot_id), 1)
        # The acknowledged streak does not re-trip: it buys
        # again on the next verified coin.
        self._reset_scan(bot_id)
        _first, second = self._verify_twice(
            bot_id, _entry(ATOM_MINT, 0.0102))
        self.assertEqual(len(self._buys(second)), 1)
        self.assertEqual(self._silent(bot_id), 1)

    def test_one_more_loss_after_switch_on_stops_again(self):
        bot_id = self._insert_bot()
        for _ in range(3):
            self._ledger_sell(bot_id, -5.0, 0)
        self._run([])
        self.assertEqual(self._silent(bot_id), 0)
        sl.clear_atom_breaker(self.db, bot_id)
        self.db.execute("UPDATE bots SET silent = 1 WHERE id = ?",
                        (bot_id,))
        self.db.commit()
        self._ledger_sell(bot_id, -5.0, 0)
        self._reset_scan(bot_id)
        outcomes = self._run([_entry(ATOM_MINT, 0.0102)])
        self.assertEqual(self._buys(outcomes), [])
        self.assertEqual(self._silent(bot_id), 0)


class TestAtomPresetRoute(AtomBase):
    def _choose_mode(self, mode):
        resp = self.client.get("/bots", query_string={"mode": mode})
        self.assertEqual(resp.status_code, 200)

    def test_create_atom_from_preset_paper(self):
        self._choose_mode("paper")
        resp = self.client.post(
            "/bots/preset/atom",
            data={"csrf_token": csrf(self.client, "/bots")})
        self.assertEqual(resp.status_code, 302)
        row = self.db.execute(
            "SELECT * FROM bots WHERE user_id = ? "
            "AND name = 'Atom Agentdemobot'",
            (self.user_id,)).fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(row["mode"], "paper")
        self.assertEqual(row["silent"], 0)
        self.assertEqual(row["buy_size_pct"], ATOM_BUY_SIZE_PCT)
        self.assertEqual(row["stop_loss_pct"], ATOM_STOP_LOSS_PCT)
        self.assertEqual(row["max_open_trades"],
                         ATOM_MAX_OPEN_TRADES)
        self.assertEqual(row["category"], ATOM_CATEGORY)
        rules = json.loads(row["rules_json"])
        self.assertEqual(rules["kind"], "atom")
        self.assertEqual(rules["take_profit_pct"], 39.0)
        self.assertEqual(rules["max_hold_seconds"], 1800)

    def test_create_atom_from_real_mode_still_paper(self):
        # Paper first: creating Atom Agent while the session is
        # in real mode still makes a paper bot, never a real one.
        self._choose_mode("real")
        resp = self.client.post(
            "/bots/preset/atom",
            data={"csrf_token": csrf(self.client, "/bots")})
        self.assertEqual(resp.status_code, 302)
        rows = self.db.execute(
            "SELECT * FROM bots WHERE user_id = ? "
            "AND name LIKE 'Atom Agent%'",
            (self.user_id,)).fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["mode"], "paper")
        self.assertEqual(rows[0]["name"], "Atom Agentdemobot")

    def test_second_create_goes_to_existing(self):
        self._choose_mode("paper")
        self.client.post(
            "/bots/preset/atom",
            data={"csrf_token": csrf(self.client, "/bots")})
        resp = self.client.post(
            "/bots/preset/atom",
            data={"csrf_token": csrf(self.client, "/bots")})
        self.assertEqual(resp.status_code, 302)
        rows = self.db.execute(
            "SELECT * FROM bots WHERE user_id = ? "
            "AND name = 'Atom Agentdemobot'",
            (self.user_id,)).fetchall()
        self.assertEqual(len(rows), 1)

    def test_atom_card_on_bots_page(self):
        self._choose_mode("paper")
        html = self.client.get("/bots").get_data(as_text=True)
        self.assertIn("Atom Agent", html)
        self.assertIn('action="/bots/preset/atom"', html)
        self.assertIn("⚛️", html)
        self.assertIn("bold · Buy 15% · Stop 10% · Max 3", html)
        self.assertIn("<strong>Atom Agent</strong>", html)


if __name__ == "__main__":
    unittest.main()
