"""Watchdog stage 1 tests (James, 2026-11-25): watcher + breaker only.

Stage 1 never pushes, never restores, never writes trading logic,
never turns silent back on. It watches, switches silent OFF on
untrusted data, and logs one brief professional finding.

Covered here:
- one Watchdog per account, 8-digit ID, unique across signing bots
  too, immutable, allocated at signup;
- feed-wide staleness trips (90s), a 45s stream gap does not, and
  no ticks at all never trips (fresh deploy);
- feed-vs-chain disagreement needs two straight confirmations;
- holdings mismatches and bot errors are findings only, never a
  trip;
- stream silence is a finding only, never a trip;
- a Watchdog failure never breaks the loop;
- run_once skips a tripped user's bots and leaves other users
  alone; recovery clears the tripped state but never re-enables.
"""

import hashlib
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from helpers import make_client, signup
from tradingbot import watchdog as watchdog_mod
from tradingbot.livefeed import LiveFeed
from tradingbot.silent_loop import run_once

COIN = "Coin111111111111111111111111111111111111111"
COIN2 = "Coin222222222222222222222222222222222222222"
T0 = 1795000000.0  # fixed epoch for feed ticks (2026-11-25-ish)


def _now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class FakeStream:
    """Helius stream stub: silent for exactly `silence_s`."""

    def __init__(self, silence_s=None):
        self._silence = silence_s

    def seconds_since_last_message(self, now=None):
        return self._silence


class RaisingFeed:
    """A feed that fails on every read: the watcher must degrade,
    never raise."""

    def tick_age_seconds(self, coin_id, now=None):
        raise RuntimeError("feed is down")

    def snapshot(self, coin_ids=None, now=None):
        raise RuntimeError("feed is down")


class WatchdogBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app, self.client = make_client(self.tmp.name)
        signup(self.client, "alice")
        self.db = self.app.config["DB"]
        self.cfg = self.app.config["TRADINGBOT_CONFIG"]
        self.user_id = self.db.execute(
            "SELECT id FROM users WHERE username = 'alice'"
        ).fetchone()["id"]

    def tearDown(self):
        self.tmp.cleanup()

    # -- setup helpers ------------------------------------------------
    def _insert_bot(self, name="Luna", mode="real", silent=1):
        cur = self.db.execute(
            "INSERT INTO bots (user_id, name, strategy, coins, "
            "buy_size_pct, stop_loss_pct, mode, silent, max_open_trades, "
            "api_token_hash) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (self.user_id, name, "balanced", json.dumps(["AAA"]), 20, 7,
             mode, silent, 3, hashlib.sha256(b"tok").hexdigest()))
        self.db.commit()
        return cur.lastrowid

    def _hold(self, bot_id, coin, amount, price=1.0):
        self.db.execute(
            "INSERT INTO bot_positions (user_id, bot_id, coin_id, "
            "amount, avg_price, mode) VALUES (?, ?, ?, ?, ?, 'real')",
            (self.user_id, bot_id, coin, amount, price))
        self.db.commit()

    def _feed_with_tick(self, coin, age_s, price=1.0):
        feed = LiveFeed()
        assert feed.ingest(coin, price, "test", now=T0)
        return feed

    def _watchdog_rows(self):
        return self.db.execute(
            "SELECT * FROM activity WHERE user_id = ? AND kind = "
            "'watchdog' ORDER BY id", (self.user_id,)).fetchall()

    def _bot_silent(self, bot_id):
        return self.db.execute(
            "SELECT silent FROM bots WHERE id = ?",
            (bot_id,)).fetchone()["silent"]

    def _state(self):
        row = self.db.execute(
            "SELECT * FROM watchdog_state WHERE user_id = ?",
            (self.user_id,)).fetchone()
        return dict(row) if row else None


class TestWatchdogIdentity(WatchdogBase):
    def test_allocated_at_signup(self):
        row = watchdog_mod.get_watchdog(self.db, self.user_id)
        self.assertIsNotNone(row)
        wid = row["watchdog_id"]
        self.assertRegex(wid, r"^[1-9][0-9]{7}$")
        support = self.db.execute(
            "SELECT support_id FROM signing_bots WHERE user_id = ?",
            (self.user_id,)).fetchone()["support_id"]
        self.assertNotEqual(wid, support)

    def test_ensure_is_idempotent_and_unique_per_user(self):
        first = watchdog_mod.ensure_watchdog(self.db, self.user_id)
        second = watchdog_mod.ensure_watchdog(self.db, self.user_id)
        self.assertEqual(first["watchdog_id"], second["watchdog_id"])
        signup(self.client, "bob")
        bob_id = self.db.execute(
            "SELECT id FROM users WHERE username = 'bob'"
        ).fetchone()["id"]
        bob = watchdog_mod.ensure_watchdog(self.db, bob_id)
        self.assertNotEqual(first["watchdog_id"], bob["watchdog_id"])

    def test_id_skips_a_clash_with_a_signing_bot_id(self):
        # The generator's first offer is the user's own support ID:
        # the Watchdog must refuse it and take the next one.
        support = self.db.execute(
            "SELECT support_id FROM signing_bots WHERE user_id = ?",
            (self.user_id,)).fetchone()["support_id"]
        self.db.execute("DELETE FROM watchdogs WHERE user_id = ?",
                        (self.user_id,))
        self.db.commit()
        fresh = "87654321"
        self.assertNotEqual(fresh, support)
        with mock.patch.object(
                watchdog_mod, "generate_support_id",
                side_effect=[support, fresh]):
            row = watchdog_mod.ensure_watchdog(self.db, self.user_id)
        self.assertEqual(row["watchdog_id"], fresh)

    def test_backfill_covers_legacy_accounts(self):
        self.db.execute("DELETE FROM watchdogs WHERE user_id = ?",
                        (self.user_id,))
        self.db.commit()
        from tradingbot.db import _backfill_watchdogs
        _backfill_watchdogs(self.db)
        self.assertIsNotNone(
            watchdog_mod.get_watchdog(self.db, self.user_id))


class TestWatchdogStaleness(WatchdogBase):
    def test_fresh_feed_no_trip(self):
        bot = self._insert_bot()
        self._hold(bot, COIN, 100.0)
        feed = self._feed_with_tick(COIN, 0)
        result = watchdog_mod.evaluate_watchdog(
            self.db, self.cfg, self.user_id, feed=feed, now=T0 + 5)
        self.assertFalse(result["tripped"])
        self.assertEqual(self._bot_silent(bot), 1)
        self.assertEqual(self._watchdog_rows(), [])

    def test_45s_gap_does_not_trip(self):
        # The known normal gap (29x/hour in the logs) must not flip
        # silent off: the breaker needs 90s of feed-wide staleness.
        bot = self._insert_bot()
        self._hold(bot, COIN, 100.0)
        feed = self._feed_with_tick(COIN, 0)
        result = watchdog_mod.evaluate_watchdog(
            self.db, self.cfg, self.user_id, feed=feed, now=T0 + 45)
        self.assertFalse(result["tripped"])
        self.assertEqual(self._bot_silent(bot), 1)

    def test_stale_feed_trips_and_switches_off_once(self):
        bot = self._insert_bot()
        self._hold(bot, COIN, 100.0)
        feed = self._feed_with_tick(COIN, 0)
        result = watchdog_mod.evaluate_watchdog(
            self.db, self.cfg, self.user_id, feed=feed, now=T0 + 120)
        self.assertTrue(result["tripped"])
        self.assertIn("stale", result["reason"])
        self.assertEqual(self._bot_silent(bot), 0)
        self.assertEqual(result["bots_switched_off"][0]["id"], bot)
        rows = self._watchdog_rows()
        self.assertEqual(len(rows), 1)
        self.assertIn("Watchdog: data untrusted", rows[0]["detail"])
        self.assertIn("switched off", rows[0]["detail"])
        self.assertEqual(self._state()["status"], "tripped")
        # A second stale pass stays tripped but logs nothing new.
        result2 = watchdog_mod.evaluate_watchdog(
            self.db, self.cfg, self.user_id, feed=feed, now=T0 + 150)
        self.assertTrue(result2["tripped"])
        self.assertEqual(len(self._watchdog_rows()), 1)

    def test_no_ticks_never_trips(self):
        # Fresh deploy / stream not started: the loop already skips
        # unpriced coins, so there is nothing to break on.
        bot = self._insert_bot()
        self._hold(bot, COIN, 100.0)
        feed = LiveFeed()
        result = watchdog_mod.evaluate_watchdog(
            self.db, self.cfg, self.user_id, feed=feed, now=T0 + 120)
        self.assertFalse(result["tripped"])
        self.assertEqual(self._bot_silent(bot), 1)

    def test_one_fresh_tick_proves_feed_alive(self):
        bot = self._insert_bot()
        self._hold(bot, COIN, 100.0)
        self._hold(bot, COIN2, 50.0)
        feed = LiveFeed()
        assert feed.ingest(COIN, 1.0, "test", now=T0)
        assert feed.ingest(COIN2, 2.0, "test", now=T0 + 115)
        # COIN goes stale, COIN2 stays fresh: the feed is alive.
        result = watchdog_mod.evaluate_watchdog(
            self.db, self.cfg, self.user_id, feed=feed, now=T0 + 120)
        self.assertFalse(result["tripped"])


class TestWatchdogDisagreement(WatchdogBase):
    def test_needs_two_straight_confirmations(self):
        bot = self._insert_bot()
        self._hold(bot, COIN, 100.0)
        feed = self._feed_with_tick(COIN, 0, price=1.0)
        # Feed $1.00 vs chain $1.10: 10% apart, over the 5% gate.
        first = watchdog_mod.evaluate_watchdog(
            self.db, self.cfg, self.user_id, feed=feed, now=T0 + 5,
            chain_prices={COIN: 1.10})
        self.assertFalse(first["tripped"])
        self.assertEqual(self._state()["consecutive_disagreements"], 1)
        self.assertEqual(self._bot_silent(bot), 1)
        # A fresh tick for the second check: the T0 tick would be
        # 35s old (stale) by then, and a stale tick is never
        # compared — in production the stream delivers new ticks
        # constantly, so the second pass always has a fresh one.
        assert feed.ingest(COIN, 1.0, "test", now=T0 + 30)
        second = watchdog_mod.evaluate_watchdog(
            self.db, self.cfg, self.user_id, feed=feed, now=T0 + 35,
            chain_prices={COIN: 1.10})
        self.assertTrue(second["tripped"])
        self.assertIn("disagrees with the chain", second["reason"])
        self.assertEqual(self._bot_silent(bot), 0)

    def test_agreement_resets_the_streak(self):
        bot = self._insert_bot()
        self._hold(bot, COIN, 100.0)
        feed = self._feed_with_tick(COIN, 0, price=1.0)
        watchdog_mod.evaluate_watchdog(
            self.db, self.cfg, self.user_id, feed=feed, now=T0 + 5,
            chain_prices={COIN: 1.10})
        self.assertEqual(self._state()["consecutive_disagreements"], 1)
        assert feed.ingest(COIN, 1.0, "test", now=T0 + 30)
        result = watchdog_mod.evaluate_watchdog(
            self.db, self.cfg, self.user_id, feed=feed, now=T0 + 35,
            chain_prices={COIN: 1.0})
        self.assertFalse(result["tripped"])
        self.assertEqual(self._state()["consecutive_disagreements"], 0)

    def test_small_disagreement_within_tolerance(self):
        bot = self._insert_bot()
        self._hold(bot, COIN, 100.0)
        feed = self._feed_with_tick(COIN, 0, price=1.0)
        result = watchdog_mod.evaluate_watchdog(
            self.db, self.cfg, self.user_id, feed=feed, now=T0 + 5,
            chain_prices={COIN: 1.04})
        self.assertFalse(result["tripped"])
        self.assertEqual(self._state()["consecutive_disagreements"], 0)


class TestWatchdogMonitoringOnly(WatchdogBase):
    def test_holdings_mismatch_is_finding_not_trip(self):
        bot = self._insert_bot()
        self._hold(bot, COIN, 100.0)
        feed = self._feed_with_tick(COIN, 0, price=1.0)
        result = watchdog_mod.evaluate_watchdog(
            self.db, self.cfg, self.user_id, feed=feed, now=T0 + 5,
            chain_balances=([{"mint": COIN, "ui_amount": 50.0}],
                            True, True))
        self.assertFalse(result["tripped"])
        self.assertEqual(self._bot_silent(bot), 1)
        rows = self._watchdog_rows()
        self.assertEqual(len(rows), 1)
        self.assertIn("Holdings mismatch", rows[0]["detail"])
        self.assertIn(COIN, rows[0]["detail"])

    def test_ghost_position_is_finding_not_trip(self):
        bot = self._insert_bot()
        self._hold(bot, COIN, 100.0)
        feed = self._feed_with_tick(COIN, 0, price=1.0)
        result = watchdog_mod.evaluate_watchdog(
            self.db, self.cfg, self.user_id, feed=feed, now=T0 + 5,
            chain_balances=([], True, True))
        self.assertFalse(result["tripped"])
        rows = self._watchdog_rows()
        self.assertEqual(len(rows), 1)
        self.assertIn("0 on-chain", rows[0]["detail"])

    def test_holdings_match_is_quiet(self):
        bot = self._insert_bot()
        self._hold(bot, COIN, 100.0)
        feed = self._feed_with_tick(COIN, 0, price=1.0)
        watchdog_mod.evaluate_watchdog(
            self.db, self.cfg, self.user_id, feed=feed, now=T0 + 5,
            chain_balances=([{"mint": COIN, "ui_amount": 100.0}],
                            True, True))
        self.assertEqual(self._watchdog_rows(), [])

    def test_holdings_check_is_throttled(self):
        # The check runs once, then not again inside 10 minutes —
        # a chain outage must not hammer the RPC every loop pass.
        # The stored timestamp is set to the controlled clock so
        # the throttle is tested, not wall-clock time.
        from datetime import datetime, timezone

        def _iso(ts):
            return datetime.fromtimestamp(
                ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

        bot = self._insert_bot()
        self._hold(bot, COIN, 100.0)
        feed = self._feed_with_tick(COIN, 0, price=1.0)
        watchdog_mod.evaluate_watchdog(
            self.db, self.cfg, self.user_id, feed=feed, now=T0 + 5,
            chain_balances=([{"mint": COIN, "ui_amount": 50.0}],
                            True, True))
        self.assertEqual(len(self._watchdog_rows()), 1)
        self.db.execute(
            "UPDATE watchdog_state SET last_holdings_check_at = ? "
            "WHERE user_id = ?", (_iso(T0 + 5), self.user_id))
        self.db.commit()
        # 30s later: throttled — the new (worse) chain read is
        # never even looked at.
        watchdog_mod.evaluate_watchdog(
            self.db, self.cfg, self.user_id, feed=feed, now=T0 + 35,
            chain_balances=([{"mint": COIN, "ui_amount": 10.0}],
                            True, True))
        self.assertEqual(len(self._watchdog_rows()), 1)
        # 610s later: due again — the mismatch logs a second row.
        # (A fresh tick first: the T0 tick would be 615s old by
        # now, which is a staleness trip, not a holdings check.)
        assert feed.ingest(COIN, 1.0, "test", now=T0 + 610)
        watchdog_mod.evaluate_watchdog(
            self.db, self.cfg, self.user_id, feed=feed, now=T0 + 615,
            chain_balances=([{"mint": COIN, "ui_amount": 10.0}],
                            True, True))
        self.assertEqual(len(self._watchdog_rows()), 2)

    def test_repeated_bot_errors_are_a_finding(self):
        bot = self._insert_bot(name="Luna")
        self._hold(bot, COIN, 100.0)
        feed = self._feed_with_tick(COIN, 0, price=1.0)
        for _ in range(3):
            self.db.execute(
                "INSERT INTO activity (user_id, kind, detail, "
                "created_at, mode) VALUES (?, 'silent_skip', ?, ?, '')",
                (self.user_id,
                 "Silent bot 'Luna': evaluation failed — boom.",
                 _now_iso()))
        self.db.commit()
        result = watchdog_mod.evaluate_watchdog(
            self.db, self.cfg, self.user_id, feed=feed, now=T0 + 5)
        self.assertFalse(result["tripped"])
        rows = self._watchdog_rows()
        self.assertEqual(len(rows), 1)
        self.assertIn("Luna", rows[0]["detail"])
        self.assertIn("3x", rows[0]["detail"])
        state = self._state()
        bots = json.loads(state["bot_states"])
        self.assertEqual(bots[str(bot)]["errors_last_hour"], 3)
        self.assertEqual(bots[str(bot)]["silent"], 1)

    def test_two_bot_errors_are_not_a_finding(self):
        bot = self._insert_bot(name="Luna")
        self._hold(bot, COIN, 100.0)
        feed = self._feed_with_tick(COIN, 0, price=1.0)
        for _ in range(2):
            self.db.execute(
                "INSERT INTO activity (user_id, kind, detail, "
                "created_at, mode) VALUES (?, 'silent_skip', ?, ?, '')",
                (self.user_id,
                 "Silent bot 'Luna': evaluation failed — boom.",
                 _now_iso()))
        self.db.commit()
        watchdog_mod.evaluate_watchdog(
            self.db, self.cfg, self.user_id, feed=feed, now=T0 + 5)
        self.assertEqual(self._watchdog_rows(), [])

    def test_stream_silence_is_finding_not_trip(self):
        bot = self._insert_bot()
        self._hold(bot, COIN, 100.0)
        feed = self._feed_with_tick(COIN, 0, price=1.0)
        result = watchdog_mod.evaluate_watchdog(
            self.db, self.cfg, self.user_id, feed=feed, now=T0 + 5,
            stream=FakeStream(silence_s=120.0))
        self.assertFalse(result["tripped"])
        self.assertEqual(self._bot_silent(bot), 1)
        rows = self._watchdog_rows()
        self.assertEqual(len(rows), 1)
        self.assertIn("stream silent 120s", rows[0]["detail"])


class TestWatchdogFailureModes(WatchdogBase):
    def test_broken_feed_degrades_never_raises(self):
        # A feed that fails on every read: each check degrades
        # on its own (no tick = no staleness verdict, no snapshot
        # = no comparison), the evaluation completes, nothing
        # trips, and the bot keeps trading under the loop's own
        # price gate.
        bot = self._insert_bot()
        self._hold(bot, COIN, 100.0)
        result = watchdog_mod.evaluate_watchdog(
            self.db, self.cfg, self.user_id, feed=RaisingFeed(),
            now=T0 + 5)
        self.assertFalse(result["skipped"])
        self.assertFalse(result["tripped"])
        self.assertEqual(self._bot_silent(bot), 1)

    def test_recovery_clears_state_but_never_reenables(self):
        # Stage 1 never turns silent back on: the user re-enables
        # each bot. A recovered feed only clears the tripped state.
        bot = self._insert_bot()
        self._hold(bot, COIN, 100.0)
        feed = self._feed_with_tick(COIN, 0, price=1.0)
        tripped = watchdog_mod.evaluate_watchdog(
            self.db, self.cfg, self.user_id, feed=feed, now=T0 + 120)
        self.assertTrue(tripped["tripped"])
        self.assertEqual(self._bot_silent(bot), 0)
        fresh = LiveFeed()
        assert fresh.ingest(COIN, 1.0, "test", now=T0 + 150)
        recovered = watchdog_mod.evaluate_watchdog(
            self.db, self.cfg, self.user_id, feed=fresh, now=T0 + 155)
        self.assertFalse(recovered["tripped"])
        self.assertEqual(self._state()["status"], "ok")
        self.assertEqual(self._bot_silent(bot), 0)


class TestWatchdogSettings(WatchdogBase):
    def test_settings_shows_watchdog_id(self):
        wid = watchdog_mod.get_watchdog_id(self.db, self.user_id)
        resp = self.client.get("/settings")
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        self.assertIn("Watchdog ID:", html)
        self.assertIn(wid, html)
        self.assertIn("Watchdog", html)


class TestWatchdogLoopHook(WatchdogBase):
    def test_run_once_skips_tripped_user_only(self):
        import time

        from tradingbot.silent_loop import run_once

        class _FakeRpc:
            def __init__(self, url, balance_lamports=0):
                self._balance = balance_lamports

            def get_balance_lamports(self, pubkey):
                return self._balance

        # Bob: a second user whose feed is fresh — his bot must
        # still evaluate while Alice's tripped bot is skipped.
        signup(self.client, "bob")
        bob_id = self.db.execute(
            "SELECT id FROM users WHERE username = 'bob'"
        ).fetchone()["id"]
        bob_bot = self.db.execute(
            "INSERT INTO bots (user_id, name, strategy, coins, "
            "buy_size_pct, stop_loss_pct, mode, silent, max_open_trades, "
            "api_token_hash) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (bob_id, "BobBot", "balanced", json.dumps(["AAA"]), 20, 7,
             "real", 1, 3, hashlib.sha256(b"tok").hexdigest()))
        self.db.commit()
        bob_bot = bob_bot.lastrowid
        self.db.execute(
            "INSERT INTO bot_positions (user_id, bot_id, coin_id, "
            "amount, avg_price, mode) VALUES (?, ?, ?, ?, ?, 'real')",
            (bob_id, bob_bot, COIN2, 50.0, 1.0))
        self.db.commit()

        alice_bot = self._insert_bot()
        self._hold(alice_bot, COIN, 100.0)

        now = time.time()
        feed = LiveFeed()
        assert feed.ingest(COIN, 1.0, "test", now=now - 120)
        assert feed.ingest(COIN2, 1.0, "test", now=now - 5)
        outcomes = run_once(
            self.db, self.cfg,
            price_fetcher=lambda: {"prices": {}, "source": "snapshot",
                                   "as_of": "test"},
            rpc_factory=lambda url: _FakeRpc(url, 0),
            real_executor=lambda *a, **k: {"status": "refused",
                                           "reason": "test"},
            feed=feed)
        seen = {o["bot_id"] for o in outcomes}
        self.assertNotIn(alice_bot, seen)
        self.assertIn(bob_bot, seen)
        self.assertEqual(self._bot_silent(alice_bot), 0)
        self.assertEqual(self.db.execute(
            "SELECT silent FROM bots WHERE id = ?",
            (bob_bot,)).fetchone()["silent"], 1)
        rows = self._watchdog_rows()
        self.assertEqual(len(rows), 1)
        self.assertIn("stale", rows[0]["detail"])


if __name__ == "__main__":
    unittest.main()
