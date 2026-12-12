"""Rex preset (2026-12-03): James's spec — 1-minute scalper.

Buy a coin up 5% in 1 minute (strongest gainer wins); sell about
1 minute later — in one minute, out the next, while gaining.
Exits: sell ALL the moment the price declines from its peak since
the buy (however small the pullback), sell ALL at +13% profit, and
a 1% stop loss. Paper only, silent off.

Every gate, exit, preset default and Page 6 button is tested here,
on the same fake-RPC / fake-feed / fake-scan harness as the Gnat
tests. No live network in these tests: the fake RPC serves the
top-10 / authority surface the pre-buy scam gate reads, and the
fake feed serves the live ticks the loop reprices onto.

The honest map lives in rules.REX_NOTES and the staging MANIFEST:
the 1-minute gain is measured from price marks the loop records
itself (the feed carries no 1-minute change), the four-part
momentum gate is NOT applied (it would block the very entries Rex
exists to catch), the top-10 watch is NOT enforced on a 60-second
hold, and there is no daily-loss breaker. These tests assert the
closest versions that ARE enforced, and that the not-enforced
rules are never faked.
"""

import hashlib
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

import tradingbot.routes as routes
import tradingbot.silent_loop as sl
from helpers import csrf, make_client, make_config, signup
from tradingbot.rules import (REX_BUY_SIZE_PCT, REX_CATEGORY, REX_NOTES,
                              REX_PRESET_NAME, REX_STOP_LOSS_PCT,
                              preset_bots, rex_ruleset, summarize_rules,
                              validate_ruleset)
from tradingbot.scanner import gain_1m_pct
from tradingbot.silent_loop import run_once

# Valid base58 addresses (no "I"/"O"/"l"/"0").
REX_MINT = "R111111111111111111111111111111111111111111"
REX_MINT2 = "S111111111111111111111111111111111111111111"


def _now(offset_seconds=0):
    return (datetime.now(timezone.utc)
            + timedelta(seconds=offset_seconds)).strftime(
                "%Y-%m-%dT%H:%M:%SZ")


def _entry(mint, price, volume_m5=5000, volume_h1=12000, buys=140,
           sells=100, mcap=25000):
    """A realistic Rex candidate: $5,000 of 5-minute volume, buys
    1.4x sells. The gain itself comes from the loop's recorded
    marks, never from this entry — the feed carries no 1-minute
    change, so the change fields are left for the loop to fill."""
    return {"mint": mint, "symbol": mint[:6], "name": mint,
            "price_usd": price, "change_5m_pct": None,
            "change_1h_pct": None, "change_6h_pct": None,
            "change_24h_pct": None, "liquidity_usd": 1000,
            "market_cap_usd": mcap,
            "dex_id": "pumpfun", "pair_address": "pair" + mint,
            "pair_created_at": 0,
            "volume_m5_usd": volume_m5, "volume_h1_usd": volume_h1,
            "txns_m5_buys": buys, "txns_m5_sells": sells}


class _FakeScan:
    def __init__(self, entries):
        self.entries = list(entries)

    def __call__(self, mints=None):
        prices = {e["mint"]: e for e in self.entries}
        return {"candidates": list(self.entries), "prices": prices,
                "source": "dexscreener", "as_of": "test", "error": None}


def _empty_prices():
    return {"prices": {}, "source": "snapshot", "as_of": "test"}


class _FakeRpc:
    """Solana RPC stand-in: the top-10 / authority surface the
    pre-buy scam gate reads. Top 10 own 5% of supply, authorities
    revoked — a clean coin, passes every gate."""

    def __init__(self, mint):
        self.mint = mint
        self.urls = []

    def __call__(self, url):
        self.urls.append(url)
        return self

    def get_account_info(self, pubkey):
        return None

    def get_token_largest_accounts(self, mint):
        total = 50_000_000
        share = total // 10
        return [{"address": f"acct{i}", "amount": str(share),
                 "decimals": 6, "uiAmount": 0.0} for i in range(10)]

    def get_token_supply(self, mint):
        return 1_000_000_000

    def get_mint_authorities(self, mint):
        return (False, False)

    def get_balance_lamports(self, pubkey):
        return 0


class _FakeFeed:
    """Live-feed stand-in: snapshot() returns the tick per mint."""

    def __init__(self, ticks=None):
        self.ticks = ticks or {}

    def snapshot(self, coin_ids=None):
        out = {}
        for cid in (coin_ids or list(self.ticks)):
            if cid in self.ticks:
                out[cid] = {"coin_id": cid, "price": self.ticks[cid],
                            "source": "test", "stale": False}
        return out

    def tick_age_seconds(self, coin_id, now=None):
        # The loop's SOL read: a tick the feed holds is fresh
        # (age 0.0); a coin with no tick has no age at all.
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
        # The fake feed carries no history: no change figure,
        # never a guessed one.
        return None

    def sanitize_prices_data(self, data):
        return data

    def sanitize_trenches(self, data):
        return data

    def set_tick_listener(self, callback):
        self._listener = callback


class RexBase(unittest.TestCase):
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
        # A clean coin: top-10 5% of supply, authorities revoked,
        # metadata on file — passes every gate.
        self.fake_rpc = _FakeRpc(REX_MINT)
        self._seed_meta(REX_MINT)
        self._seed_meta(REX_MINT2)
        sl._SELL_IN_FLIGHT.clear()
        sl._TOP10_SKIP_LOGGED_AT.clear()
        with sl._TICK_DIRTY_LOCK:
            sl._TICK_DIRTY_MINTS.clear()
        sl._TICK_EVENT.clear()

    def tearDown(self):
        self.rpc_patch.stop()
        self.tmp.cleanup()

    def _seed_meta(self, mint, name="Rex Coin", symbol="REX"):
        self.db.execute(
            "INSERT INTO coin_meta (mint, name, symbol, image_url, "
            "source, fetched_at) VALUES (?, ?, ?, NULL, 'metaplex', ?) "
            "ON CONFLICT(mint) DO UPDATE SET name = excluded.name, "
            "symbol = excluded.symbol",
            (mint, name, symbol, _now()))
        self.db.commit()

    def _insert_bot(self, rules=None, name="Rex", mode="paper",
                    silent=1, buy_size=20, stop_loss=1, max_open=2):
        cur = self.db.execute(
            "INSERT INTO bots (user_id, name, strategy, coins, "
            "buy_size_pct, stop_loss_pct, mode, silent, max_open_trades, "
            "api_token_hash, rules_json) VALUES (?, ?, 'bold', '[]', ?, "
            "?, ?, ?, ?, ?, ?)",
            (self.user_id, name, buy_size, stop_loss, mode, silent,
             max_open, hashlib.sha256(b"tok").hexdigest(),
             json.dumps(rules if rules is not None else rex_ruleset())))
        self.db.commit()
        return cur.lastrowid

    def _insert_position(self, bot_id, coin, amount, avg_price,
                         peak=None, orig=None, stage=0, opened_at=None,
                         last_price=None, last_price_at=None):
        self.db.execute(
            "INSERT INTO bot_positions (user_id, bot_id, coin_id, amount, "
            "avg_price, mode, opened_at, peak_price, orig_amount, "
            "ladder_stage, last_price, last_price_at) "
            "VALUES (?, ?, ?, ?, ?, 'paper', ?, ?, ?, ?, ?, ?)",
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
        self.db.execute("UPDATE bots SET last_scan_at = '' WHERE id = ?",
                        (bot_id,))
        self.db.commit()

    def _position(self, bot_id, coin):
        return self.db.execute(
            "SELECT * FROM bot_positions WHERE bot_id = ? AND coin_id = ?",
            (bot_id, coin)).fetchone()

    def _run(self, entries, feed=None, executor=None):
        # Single-price source: a scan entry survives the loop's
        # reprice only with a live feed tick at its price (the
        # chain cannot price these test mints). Seed ticks for
        # entries the feed has none for — never overwriting a tick
        # a test set deliberately — and never a SOL tick, so tests
        # asserting "no live SOL price" still see none.
        if feed is None:
            feed = _FakeFeed()
        for _e in entries:
            feed.ticks.setdefault(_e["mint"], _e["price_usd"])
        scan = _FakeScan(entries)
        return run_once(self.db, self.cfg, price_fetcher=_empty_prices,
                        trenches_fetcher=scan,
                        rpc_factory=self.fake_rpc,
                        real_executor=executor, feed=feed)

    def _buys(self, outcomes):
        return [a for o in outcomes for a in o["actions"]
                if a["action"] == "buy"]

    def _sells(self, outcomes):
        return [a for o in outcomes for a in o["actions"]
                if a["action"] == "sell"]

    def _buy_twice(self, bot_id, entry, feed=None, mark_price=0.01,
                   mark_age_seconds=90):
        """Run two scans (2-scan confirmation) and return the
        outcomes of the second scan. The mark is the 1-minute
        baseline: old enough that the 60-second window can be
        measured on both scans."""
        self._insert_mark(bot_id, entry["mint"], mark_price,
                          _now(-mark_age_seconds))
        self._run([entry], feed=feed)
        self._reset_scan(bot_id)
        return self._run([entry], feed=feed)


class TestGain1m(RexBase):
    def test_gain_1m_from_marks(self):
        bot_id = self._insert_bot()
        self._insert_mark(bot_id, REX_MINT, 0.0100, _now(-90))
        now_ts = datetime.now(timezone.utc).timestamp()
        self.assertAlmostEqual(
            gain_1m_pct(self.db, bot_id, REX_MINT, 0.0105, now_ts),
            5.0, places=4)

    def test_gain_1m_none_without_60s_old_mark(self):
        # A mark 30 seconds old is not a 1-minute window yet —
        # no gain to judge, so no buy.
        bot_id = self._insert_bot()
        self._insert_mark(bot_id, REX_MINT, 0.0100, _now(-30))
        now_ts = datetime.now(timezone.utc).timestamp()
        self.assertIsNone(
            gain_1m_pct(self.db, bot_id, REX_MINT, 0.0105, now_ts))

    def test_gain_1m_none_with_no_marks(self):
        bot_id = self._insert_bot()
        now_ts = datetime.now(timezone.utc).timestamp()
        self.assertIsNone(
            gain_1m_pct(self.db, bot_id, REX_MINT, 0.0105, now_ts))


class TestRexRuleset(RexBase):
    def test_ruleset_validates(self):
        cleaned, err = validate_ruleset(rex_ruleset())
        self.assertIsNone(err, err)
        self.assertEqual(cleaned["kind"], "rex")
        self.assertEqual(cleaned["scan_interval_seconds"], 30)
        self.assertEqual(cleaned["buy"]["window_seconds"], 60)
        self.assertEqual(cleaned["buy"]["metric"], "gain_1m_pct")
        self.assertEqual(cleaned["buy"]["threshold_pct"], 5.0)
        self.assertEqual(cleaned["max_hold_seconds"], 60)
        self.assertEqual(cleaned["take_profit_pct"], 13.0)
        self.assertEqual(cleaned["trailing_stop_pct"], 7.0)
        self.assertEqual(cleaned["max_new_positions_per_scan"], 1)

    def test_rex_requires_the_1m_window(self):
        rules = rex_ruleset()
        rules["buy"]["window_seconds"] = 300
        rules["buy"]["metric"] = "gain_5m_pct"
        _cleaned, err = validate_ruleset(rules)
        self.assertIsNotNone(err)

    def test_rex_requires_max_hold(self):
        rules = rex_ruleset()
        del rules["max_hold_seconds"]
        _cleaned, err = validate_ruleset(rules)
        self.assertIsNotNone(err)

    def test_rex_rejects_trending_ladder_and_regime(self):
        rules = rex_ruleset()
        rules["trending_ladder"] = [{"pct_of_position": 10,
                                     "profit_pct": 31}]
        _cleaned, err = validate_ruleset(rules)
        self.assertIsNotNone(err)
        rules = rex_ruleset()
        rules["regime"] = {"volume_surge_x": 2.0}
        _cleaned, err = validate_ruleset(rules)
        self.assertIsNotNone(err)

    def test_preset_bots_lists_rex_last(self):
        names = [p["name"] for p in preset_bots()]
        self.assertEqual(names, ["Clyde", "Trenches", "Scanner",
                                 "Gnat", "Pit Sweeper", "Middy", "Rex",
                                 "Atom Agent"])
        rex = next(p for p in preset_bots() if p["key"] == "rex")
        self.assertEqual(rex["endpoint"], "bot_preset_rex")
        self.assertEqual(rex["notes"], REX_NOTES)
        self.assertEqual(rex["category"], REX_CATEGORY)

    def test_summary_states_the_1m_entry_and_time_exit(self):
        text = summarize_rules(rex_ruleset())
        self.assertIn("5.0% in 1 minute", text)
        self.assertIn("strongest gainer wins", text)
        self.assertIn("60-second", text)
        self.assertIn("sell ALL about 1 minute after the buy", text)
        self.assertIn("backstop that never fires first", text)
        self.assertIn("declines from its peak", text)
        self.assertIn("+13%", text)
        self.assertIn("1% from entry", text)

    def test_notes_state_what_is_not_enforced(self):
        joined = " ".join(REX_NOTES)
        self.assertIn("NOT enforced", joined)
        self.assertIn("momentum gate", joined)
        self.assertIn("top-10 WATCH", joined)
        self.assertIn("daily-loss breaker", joined)
        self.assertIn("Paper first", joined)


class TestRexEntry(RexBase):
    def test_first_scan_only_confirms_no_buy(self):
        bot_id = self._insert_bot()
        outcomes = self._run([_entry(REX_MINT, 0.0105)])
        # The first run records the confirmation AND the 90s-old
        # mark is absent here, so there is no 1-minute gain yet
        # either way — no buy on the first scan, ever.
        self.assertEqual(self._buys(outcomes), [])
        self._reset_scan(bot_id)
        # Still no 60-second-old mark: the run-1 mark is seconds
        # old, so the window cannot be measured — fail-closed.
        outcomes = self._run([_entry(REX_MINT, 0.0105)])
        self.assertEqual(self._buys(outcomes), [])

    def test_second_scan_buys_at_5pct_in_1m(self):
        bot_id = self._insert_bot()
        outcomes = self._buy_twice(bot_id, _entry(REX_MINT, 0.0105))
        buys = self._buys(outcomes)
        self.assertEqual(len(buys), 1)
        self.assertEqual(buys[0]["coin"], REX_MINT)

    def test_gain_below_5pct_never_buys(self):
        bot_id = self._insert_bot()
        # +4% in 1 minute: below the threshold on both scans.
        outcomes = self._buy_twice(bot_id, _entry(REX_MINT, 0.0104))
        self.assertEqual(self._buys(outcomes), [])

    def test_no_60s_mark_never_buys(self):
        # A coin the loop has watched for less than a minute has
        # no 1-minute gain — fail-closed, even with a rising price
        # and two scans.
        bot_id = self._insert_bot()
        self._insert_mark(bot_id, REX_MINT, 0.0100, _now(-30))
        self._run([_entry(REX_MINT, 0.0105)])
        self._reset_scan(bot_id)
        outcomes = self._run([_entry(REX_MINT, 0.0105)])
        self.assertEqual(self._buys(outcomes), [])

    def test_low_volume_never_buys(self):
        bot_id = self._insert_bot()
        outcomes = self._buy_twice(
            bot_id, _entry(REX_MINT, 0.0105, volume_m5=100))
        self.assertEqual(self._buys(outcomes), [])

    def test_sellers_outnumber_buyers_never_buys(self):
        bot_id = self._insert_bot()
        outcomes = self._buy_twice(
            bot_id, _entry(REX_MINT, 0.0105, buys=10, sells=140))
        self.assertEqual(self._buys(outcomes), [])

    def test_strongest_gainer_wins(self):
        bot_id = self._insert_bot()
        # Two coins spiking: +5% and +12% in 1 minute. Max 1 new
        # buy per scan — the +12% coin wins.
        self._insert_mark(bot_id, REX_MINT, 0.0100, _now(-90))
        self._insert_mark(bot_id, REX_MINT2, 0.0100, _now(-90))
        self._run([_entry(REX_MINT, 0.0105),
                   _entry(REX_MINT2, 0.0112)])
        self._reset_scan(bot_id)
        outcomes = self._run([_entry(REX_MINT, 0.0105),
                              _entry(REX_MINT2, 0.0112)])
        buys = self._buys(outcomes)
        self.assertEqual(len(buys), 1)
        self.assertEqual(buys[0]["coin"], REX_MINT2)


class TestRexTimeExit(RexBase):
    def _held_bot(self, opened_seconds_ago, price_now, avg_price=0.0100):
        bot_id = self._insert_bot()
        self._insert_position(bot_id, REX_MINT, 1000, avg_price,
                              opened_at=_now(-opened_seconds_ago),
                              last_price=avg_price,
                              last_price_at=_now(-opened_seconds_ago))
        return bot_id

    def test_time_exit_sells_after_60s(self):
        bot_id = self._held_bot(90, 0.0105)
        outcomes = self._run([_entry(REX_MINT, 0.0105)])
        sells = self._sells(outcomes)
        self.assertEqual(len(sells), 1)
        self.assertEqual(sells[0]["coin"], REX_MINT)
        self.assertIn("time exit", sells[0]["reason"])
        self.assertIsNone(self._position(bot_id, REX_MINT))

    def test_no_exit_before_60s(self):
        bot_id = self._held_bot(30, 0.0105)
        outcomes = self._run([_entry(REX_MINT, 0.0105)])
        self.assertEqual(self._sells(outcomes), [])
        self.assertIsNotNone(self._position(bot_id, REX_MINT))

    def test_stop_loss_fires_before_time_exit(self):
        # -8% after 90 seconds: the hard stop fires on the same
        # pass, before the time exit gets a say.
        bot_id = self._held_bot(90, 0.0092)
        outcomes = self._run([_entry(REX_MINT, 0.0092)])
        sells = self._sells(outcomes)
        self.assertEqual(len(sells), 1)
        self.assertIn("stop_loss", sells[0]["reason"])

    def test_straight_down_sells_on_the_1pct_stop(self):
        # -3% after 90 seconds: the 1% stop owns the
        # straight-down-from-buy case — the time exit never gets
        # a say, and it can no longer fire at a loss at all: any
        # decline below the peak exits first on the peak-decline
        # rule, so a position that reaches 60 seconds without
        # exiting is at a gain or flat.
        bot_id = self._held_bot(90, 0.0097)
        outcomes = self._run([_entry(REX_MINT, 0.0097)])
        sells = self._sells(outcomes)
        self.assertEqual(len(sells), 1)
        self.assertIn("stop_loss", sells[0]["reason"])
        self.assertIsNone(self._position(bot_id, REX_MINT))


class TestRexPeakDeclineExit(RexBase):
    def _held_bot(self, opened_seconds_ago, price_now, avg_price=0.0100,
                  peak=None):
        bot_id = self._insert_bot()
        self._insert_position(bot_id, REX_MINT, 1000, avg_price,
                              peak=peak,
                              opened_at=_now(-opened_seconds_ago),
                              last_price=avg_price,
                              last_price_at=_now(-opened_seconds_ago))
        return bot_id

    def test_peak_decline_sells_on_first_pullback(self):
        # +5% peak, now +2%: below the peak but above the buy —
        # no stop hit (only -1% from buy would stop), no
        # take-profit (+13% not reached), no time exit yet (30s)
        # — the peak decline sells ALL on the first pullback.
        bot_id = self._held_bot(30, 0.0102, peak=0.0105)
        outcomes = self._run([_entry(REX_MINT, 0.0102)])
        sells = self._sells(outcomes)
        self.assertEqual(len(sells), 1)
        self.assertEqual(sells[0]["coin"], REX_MINT)
        self.assertIn("peak decline", sells[0]["reason"])
        self.assertIsNone(self._position(bot_id, REX_MINT))

    def test_peak_decline_holds_while_rising(self):
        # A new high is not a decline: the price is above the
        # recorded peak, so the peak ratchets up and the position
        # holds.
        bot_id = self._held_bot(30, 0.0105, peak=0.0100)
        outcomes = self._run([_entry(REX_MINT, 0.0105)])
        self.assertEqual(self._sells(outcomes), [])
        self.assertIsNotNone(self._position(bot_id, REX_MINT))

    def test_no_exit_without_fresh_price(self):
        # No fresh mark for the coin: no exit decision at all —
        # the position is left alone, never sold blind.
        bot_id = self._held_bot(30, 0.0102, peak=0.0105)
        outcomes = self._run([])
        self.assertEqual(self._sells(outcomes), [])
        self.assertIsNotNone(self._position(bot_id, REX_MINT))

    def test_peak_decline_fires_below_take_profit(self):
        # Peaked at +15%, now +12%: below the +13% take-profit
        # target, so the take-profit cannot fire — the peak
        # decline does.
        bot_id = self._held_bot(30, 0.0112, peak=0.0115)
        outcomes = self._run([_entry(REX_MINT, 0.0112)])
        sells = self._sells(outcomes)
        self.assertEqual(len(sells), 1)
        self.assertIn("peak decline", sells[0]["reason"])

    def test_peak_decline_fires_before_take_profit(self):
        # Peaked at +15%, now +14%: above the +13% take-profit
        # target AND below the peak — both exits could fire, and
        # the peak decline runs first.
        bot_id = self._held_bot(30, 0.0114, peak=0.0115)
        outcomes = self._run([_entry(REX_MINT, 0.0114)])
        sells = self._sells(outcomes)
        self.assertEqual(len(sells), 1)
        self.assertIn("peak decline", sells[0]["reason"])
        self.assertNotIn("take profit", sells[0]["reason"])


class TestRexTakeProfit(RexBase):
    def _held_bot(self, opened_seconds_ago, price_now, avg_price=0.0100):
        bot_id = self._insert_bot()
        self._insert_position(bot_id, REX_MINT, 1000, avg_price,
                              opened_at=_now(-opened_seconds_ago),
                              last_price=avg_price,
                              last_price_at=_now(-opened_seconds_ago))
        return bot_id

    def test_take_profit_sells_all_at_plus_13(self):
        bot_id = self._held_bot(30, 0.0113)
        outcomes = self._run([_entry(REX_MINT, 0.0113)])
        sells = self._sells(outcomes)
        self.assertEqual(len(sells), 1)
        self.assertEqual(sells[0]["coin"], REX_MINT)
        self.assertIn("take profit", sells[0]["reason"])
        self.assertIsNone(self._position(bot_id, REX_MINT))

    def test_take_profit_below_13_holds(self):
        # +12% after 30 seconds: under the target, still rising
        # (no peak decline), minute not up — hold.
        bot_id = self._held_bot(30, 0.0112)
        outcomes = self._run([_entry(REX_MINT, 0.0112)])
        self.assertEqual(self._sells(outcomes), [])
        self.assertIsNotNone(self._position(bot_id, REX_MINT))

    def test_stop_loss_1pct_sells(self):
        # -1% after 30 seconds: the 1% stop fires — the
        # straight-down case, owned by the stop because the hard
        # exits run before the peak-decline check on the same pass.
        bot_id = self._held_bot(30, 0.0099)
        outcomes = self._run([_entry(REX_MINT, 0.0099)])
        sells = self._sells(outcomes)
        self.assertEqual(len(sells), 1)
        self.assertIn("stop_loss", sells[0]["reason"])
        self.assertIsNone(self._position(bot_id, REX_MINT))


class TestRexPresetRoute(RexBase):
    def _choose_mode(self, mode):
        resp = self.client.get("/bots", query_string={"mode": mode})
        self.assertEqual(resp.status_code, 200)

    def test_create_rex_from_preset_paper(self):
        self._choose_mode("paper")
        resp = self.client.post(
            "/bots/preset/rex",
            data={"csrf_token": csrf(self.client, "/bots")})
        self.assertEqual(resp.status_code, 302)
        row = self.db.execute(
            "SELECT * FROM bots WHERE user_id = ? AND name = 'Rexdemobot'",
            (self.user_id,)).fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(row["mode"], "paper")
        self.assertEqual(row["silent"], 0)
        self.assertEqual(row["buy_size_pct"], REX_BUY_SIZE_PCT)
        self.assertEqual(row["stop_loss_pct"], REX_STOP_LOSS_PCT)
        self.assertEqual(row["max_open_trades"], 2)
        self.assertEqual(row["category"], REX_CATEGORY)
        rules = json.loads(row["rules_json"])
        self.assertEqual(rules["kind"], "rex")
        self.assertEqual(rules["buy"]["threshold_pct"], 5.0)
        self.assertEqual(rules["max_hold_seconds"], 60)
        self.assertEqual(rules["take_profit_pct"], 13.0)

    def test_create_rex_from_real_mode_still_paper(self):
        # Paper only: creating Rex while the session is in real
        # mode still makes a paper bot, never a real one.
        self._choose_mode("real")
        resp = self.client.post(
            "/bots/preset/rex",
            data={"csrf_token": csrf(self.client, "/bots")})
        self.assertEqual(resp.status_code, 302)
        rows = self.db.execute(
            "SELECT * FROM bots WHERE user_id = ? AND name LIKE 'Rex%'",
            (self.user_id,)).fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["mode"], "paper")
        self.assertEqual(rows[0]["name"], "Rexdemobot")

    def test_second_create_goes_to_existing(self):
        self._choose_mode("paper")
        self.client.post("/bots/preset/rex",
                         data={"csrf_token": csrf(self.client, "/bots")})
        resp = self.client.post(
            "/bots/preset/rex",
            data={"csrf_token": csrf(self.client, "/bots")})
        self.assertEqual(resp.status_code, 302)
        rows = self.db.execute(
            "SELECT * FROM bots WHERE user_id = ? AND name = 'Rexdemobot'",
            (self.user_id,)).fetchall()
        self.assertEqual(len(rows), 1)

    def test_rex_card_on_bots_page(self):
        self._choose_mode("paper")
        html = self.client.get("/bots").get_data(as_text=True)
        self.assertIn("Rex", html)
        self.assertIn('action="/bots/preset/rex"', html)
        self.assertIn("⚡", html)
        self.assertIn("bold · Buy 20% · Stop 1% · Max 2", html)
        self.assertIn("<strong>Rex</strong>", html)
