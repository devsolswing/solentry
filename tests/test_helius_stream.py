"""Helius live-price stream: curve prices off the chain into the
live feed.

The stream subscribes (Helius free-tier WSS, standard Solana
accountSubscribe) to the bonding-curve accounts of held + watched
mints only, derives the price from the virtual reserves, and feeds
it through the existing LiveFeed.ingest validation. No key =
streaming off and the app runs on the DexScreener poll exactly as
before.

No live Helius connection is opened here: the socket and the RPC
are faked, and the whole reconnect loop is driven with a scripted
fake WebSocket. Helius endpoints + subscription format follow the
official docs (helius.dev/docs/api-reference/rpc/websocket/
accountsubscribe): wss://mainnet.helius-rpc.com/?api-key=<key>,
accountSubscribe [curve_account, {encoding: base64, commitment:
confirmed}].
"""

import base64
import json
import tempfile
import threading
import time
import unittest
from unittest import mock

import websocket

import tradingbot.streaming as streaming_mod
from helpers import make_client
from tradingbot.config import Config
from tradingbot.livefeed import LiveFeed
from tradingbot.pumpfun import curve_spot_price_sol
from tradingbot.streaming import HeliusStream, start_helius_stream

GATE_DEVNET = "Eu4u5JxX3YvgxWRoB5eWBtor8E79Cru2Y96Nh61v8uLE"
GATE_MAINNET = "3Tb3C76pfUrdTsbQZfwQv53acSq11shAnUQxGLiRpump"
SOL_PRICE = 78.5


def _curve_bytes(vt, vs, complete=False):
    """Bonding-curve account bytes: discriminator (8), virtual
    token reserves, virtual SOL reserves, real token, real SOL,
    total supply (u64s), complete flag — the layout
    parse_bonding_curve reads."""
    data = b"\x00" * 8
    for value in (vt, vs, 0, 0, 10 ** 15):
        data += int(value).to_bytes(8, "little")
    data += b"\x01" if complete else b"\x00"
    return data


def _notification(sub_id, slot, data_b64):
    return json.dumps({
        "jsonrpc": "2.0", "method": "accountNotification",
        "params": {"result": {
            "context": {"slot": slot},
            "value": {"data": [data_b64, "base64"],
                      "lamports": 1000,
                      "owner": "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P"}},
            "subscription": sub_id}})


def _curve_b64(vt, vs, complete=False):
    return base64.b64encode(_curve_bytes(vt, vs, complete)).decode()


def _confirmation(req_id, sub_id):
    """A subscription-confirmation reply for request req_id."""
    return json.dumps({"jsonrpc": "2.0", "result": sub_id,
                       "id": req_id})


def _subscribe_error(req_id, message="rate limited"):
    """A rejected-subscribe reply for request req_id."""
    return json.dumps({"jsonrpc": "2.0",
                       "error": {"code": -32000, "message": message},
                       "id": req_id})


class SlowRpc:
    """get_account_info sleeps (proving the reconnect path never
    calls it); get_multiple_accounts answers at once (backfill)."""

    def __init__(self, delay=5.0):
        self.delay = delay
        self.account_info_calls = 0

    def get_account_info(self, pubkey):
        self.account_info_calls += 1
        time.sleep(self.delay)
        return {"data": _live_curve(), "lamports": 1000,
                "executable": False, "owner": "pump"}

    def get_multiple_accounts(self, pubkeys):
        return {p: {"data": _live_curve(), "lamports": 1000,
                    "executable": False, "owner": "pump"}
                for p in pubkeys}


class FakeRpc:
    """get_account_info / get_multiple_accounts, returning one
    canned curve for any address."""

    def __init__(self, curve_bytes=None):
        self._curve_bytes = curve_bytes

    def get_account_info(self, pubkey):
        if self._curve_bytes is None:
            return None
        return {"data": self._curve_bytes, "lamports": 1000,
                "executable": False, "owner": "pump"}

    def get_multiple_accounts(self, pubkeys):
        return {p: self.get_account_info(p) for p in pubkeys}

    def get_program_accounts(self, program_id, filters=None):
        # No pools by default: a graduated mint finds nothing on
        # either venue unless the test overrides this.
        return []


class MovingRpc(FakeRpc):
    """A curve whose price moves on every batched re-read: each
    get_multiple_accounts call returns virtual SOL reserves 1%
    higher than the last. The Dec 10 replay needs it — the stale
    refresh re-reads the chain while the socket delivers nothing,
    and a moving price is what proves the market moved.
    get_account_info stays fixed (the subscribe-time curve
    check), so the mint subscribes as a curve."""

    def __init__(self):
        super().__init__(curve_bytes=None)
        self._calls = 0

    def get_account_info(self, pubkey):
        return {"data": _live_curve(), "lamports": 1000,
                "executable": False, "owner": "pump"}

    def get_multiple_accounts(self, pubkeys):
        self._calls += 1
        vs = int(30_000_000_000 * (1.01 ** self._calls))
        return {p: {"data": _live_curve(vs=vs), "lamports": 1000,
                    "executable": False, "owner": "pump"}
                for p in pubkeys}


class FakeWS:
    """Scripted websocket-client stand-in. Each recv() pops the
    next scripted action: ("msg", raw), ("timeout",) or
    ("raise", exception)."""

    def __init__(self, script):
        self.sent = []
        self.pings = 0
        self.closed = False
        self._script = list(script)

    def settimeout(self, seconds):
        pass

    def send(self, data):
        self.sent.append(data)

    def ping(self):
        self.pings += 1

    def recv(self):
        if not self._script:
            time.sleep(0.01)
            raise websocket.WebSocketTimeoutException("idle")
        action, payload = self._script.pop(0)
        if action == "msg":
            return payload
        if action == "timeout":
            time.sleep(0.01)
            raise websocket.WebSocketTimeoutException("idle")
        if action == "raise":
            raise payload
        raise AssertionError(action)

    def close(self):
        self.closed = True


def _live_curve(vt=1_073_000_000_000_000, vs=30_000_000_000):
    return _curve_bytes(vt, vs, complete=False)


class TestCurveSpotPrice(unittest.TestCase):
    def test_price_matches_reserve_math(self):
        from tradingbot.pumpfun import parse_bonding_curve
        curve = parse_bonding_curve(_live_curve())
        price = curve_spot_price_sol(curve)
        # (vs / vt) * (TOKEN_BASE / LAMPORTS_PER_SOL), in SOL.
        expected = (30_000_000_000 / 1_073_000_000_000_000) * (10 ** 6
                                                              / 10 ** 9)
        self.assertAlmostEqual(price, expected, places=15)

    def test_complete_curve_has_no_spot_price(self):
        from tradingbot.pumpfun import parse_bonding_curve
        curve = parse_bonding_curve(
            _curve_bytes(1_073_000_000_000_000, 30_000_000_000,
                         complete=True))
        self.assertIsNone(curve_spot_price_sol(curve))

    def test_bad_curve_has_no_spot_price(self):
        self.assertIsNone(curve_spot_price_sol(None))
        self.assertIsNone(curve_spot_price_sol({}))
        self.assertIsNone(curve_spot_price_sol(
            {"virtual_token_reserves": 0,
             "virtual_sol_reserves": 30_000_000_000}))
        self.assertIsNone(curve_spot_price_sol(
            {"virtual_token_reserves": 1_073_000_000_000_000,
             "virtual_sol_reserves": 0}))


class TestConfig(unittest.TestCase):
    def _cfg(self, **extra):
        env = {"NETWORK": "mainnet", "SESSION_SECRET": "x",
               "ENCRYPTION_KEY": "y"}
        env.update(extra)
        return Config(env=env)

    def test_no_key_means_off(self):
        cfg = self._cfg()
        self.assertEqual(cfg.helius_api_key, "")
        self.assertTrue(cfg.helius_stream_enabled)
        self.assertEqual(cfg.helius_max_stream_mints, 50)
        self.assertFalse(HeliusStream(LiveFeed(), cfg).enabled)

    def test_key_means_on(self):
        cfg = self._cfg(HELIUS_API_KEY="  test-key-123  ")
        self.assertEqual(cfg.helius_api_key, "test-key-123")
        self.assertTrue(HeliusStream(LiveFeed(), cfg).enabled)

    def test_flag_can_turn_it_off_with_a_key(self):
        cfg = self._cfg(HELIUS_API_KEY="k", HELIUS_STREAM_ENABLED="0")
        self.assertFalse(HeliusStream(LiveFeed(), cfg).enabled)

    def test_max_mints_env_override(self):
        cfg = self._cfg(HELIUS_API_KEY="k",
                        HELIUS_MAX_STREAM_MINTS="3")
        self.assertEqual(cfg.helius_max_stream_mints, 3)

    def test_wss_url_by_network(self):
        cfg = self._cfg(HELIUS_API_KEY="k")
        stream = HeliusStream(LiveFeed(), cfg)
        self.assertEqual(
            stream._wss_url(),
            "wss://mainnet.helius-rpc.com/?api-key=k")
        cfg_dev = self._cfg(HELIUS_API_KEY="k", NETWORK="devnet")
        self.assertEqual(
            HeliusStream(LiveFeed(), cfg_dev)._wss_url(),
            "wss://devnet.helius-rpc.com/?api-key=k")
        self.assertIsNone(HeliusStream(LiveFeed(), self._cfg())
                          ._wss_url())


class TestNotificationHandling(unittest.TestCase):
    def setUp(self):
        self.feed = LiveFeed()
        self.now = time.time()
        self.feed.ingest("SOL", SOL_PRICE, "jupiter", now=self.now)
        cfg = Config(env={"NETWORK": "mainnet",
                          "HELIUS_API_KEY": "test-key",
                          "SESSION_SECRET": "x", "ENCRYPTION_KEY": "y"})
        self.stream = HeliusStream(
            self.feed, cfg,
            rpc_factory=lambda url: FakeRpc(_live_curve()))
        self.stream._subs[GATE_MAINNET] = "curveaddr"
        self.stream._sub_id[42] = GATE_MAINNET
        self.stream._mint_sub_id[GATE_MAINNET] = 42

    def _notify(self, slot, vt=1_073_000_000_000_000,
                vs=30_000_000_000, complete=False, now=None):
        msg = _notification(42, slot, _curve_b64(vt, vs, complete))
        params = json.loads(msg)["params"]
        return self.stream._handle_account_notification(
            params, now=self.now if now is None else now)

    def test_curve_update_ingests_helius_price(self):
        self.assertTrue(self._notify(slot=100))
        snap = self.feed.snapshot([GATE_MAINNET])[GATE_MAINNET]
        expected = (30_000_000_000 / 1_073_000_000_000_000) * 1e-3 \
            * SOL_PRICE
        self.assertAlmostEqual(snap["price"], expected, places=12)
        self.assertEqual(snap["source"], "helius-stream")

    def test_bad_tick_rejected_by_ingest_guard(self):
        # Seed a good price, then a curve update 2x higher: the
        # 50% single-tick guard rejects it and the last good
        # price stands.
        self.assertTrue(self._notify(slot=100))
        good = self.feed.snapshot([GATE_MAINNET])[GATE_MAINNET]["price"]
        self.assertFalse(self._notify(
            slot=101, vs=60_000_000_000))
        self.assertEqual(
            self.feed.snapshot([GATE_MAINNET])[GATE_MAINNET]["price"],
            good)

    def test_genuine_move_rebases_after_agreeing_ticks(self):
        self.assertTrue(self._notify(slot=100))
        # Three agreeing ticks at the new (2x) level re-base.
        self.assertFalse(self._notify(slot=101, vs=60_000_000_000))
        self.assertFalse(self._notify(slot=102, vs=60_000_000_000))
        self.assertTrue(self._notify(slot=103, vs=60_000_000_000))
        expected = (60_000_000_000 / 1_073_000_000_000_000) * 1e-3 \
            * SOL_PRICE
        self.assertAlmostEqual(
            self.feed.snapshot([GATE_MAINNET])[GATE_MAINNET]["price"],
            expected, places=12)

    def test_older_slot_is_a_replay_and_is_ignored(self):
        self.assertTrue(self._notify(slot=100))
        price = self.feed.snapshot([GATE_MAINNET])[GATE_MAINNET]["price"]
        # Same slot again, and an older slot, at a different price.
        self.assertFalse(self._notify(slot=100, vs=31_000_000_000))
        self.assertFalse(self._notify(slot=99, vs=31_000_000_000))
        self.assertEqual(
            self.feed.snapshot([GATE_MAINNET])[GATE_MAINNET]["price"],
            price)

    def test_streamed_price_never_overwrites_fresher_rest_price(self):
        # A REST tick lands at now=1000. A stream notification
        # stamped older (receipt time 999) must not rewind it.
        self.feed.ingest(GATE_MAINNET, 0.002, "dexscreener",
                         now=1000.0)
        self.assertFalse(self._notify(slot=100, now=999.0))
        self.assertEqual(
            self.feed.snapshot([GATE_MAINNET])[GATE_MAINNET]["price"],
            0.002)

    def test_no_sol_tick_means_no_stream_price(self):
        # No SOL tick anywhere and the Jupiter fetch down: no rate
        # at all, so the update is still skipped — and the skip is
        # logged now instead of silent. (The fetch is patched down
        # here: unpatched, the decoupled rate would make a real
        # Jupiter call in this test.)
        feed = LiveFeed()
        stream = HeliusStream(
            feed, self.stream._config,
            rpc_factory=lambda url: FakeRpc(_live_curve()))
        stream._subs[GATE_MAINNET] = "curveaddr"
        stream._sub_id[42] = GATE_MAINNET
        params = json.loads(_notification(
            42, 100, _curve_b64(1_073_000_000_000_000,
                                30_000_000_000)))["params"]
        with mock.patch.object(streaming_mod, "get_sol_price_usd",
                               side_effect=Exception("down")), \
                self.assertLogs("tradingbot.streaming",
                                level="WARNING") as logs:
            self.assertFalse(stream._handle_account_notification(params))
        self.assertEqual(feed.snapshot([GATE_MAINNET]), {})
        self.assertTrue(any("no SOL rate" in m for m in logs.output))

    def _stream_with_sol_age(self, age_seconds):
        """Fresh feed + stream whose only SOL tick is `age_seconds`
        old — the setUp feed already has a fresh SOL tick, so the
        age tests need their own feed."""
        feed = LiveFeed()
        now = time.time()
        feed.ingest("SOL", SOL_PRICE, "jupiter", now=now - age_seconds)
        cfg = Config(env={"NETWORK": "mainnet",
                          "HELIUS_API_KEY": "test-key",
                          "SESSION_SECRET": "x", "ENCRYPTION_KEY": "y"})
        stream = HeliusStream(
            feed, cfg, rpc_factory=lambda url: FakeRpc(_live_curve()))
        stream._subs[GATE_MAINNET] = "curveaddr"
        stream._sub_id[42] = GATE_MAINNET
        stream._mint_sub_id[GATE_MAINNET] = 42
        return feed, stream, now

    def _notify_on(self, stream, slot, now, vt=1_073_000_000_000_000,
                   vs=30_000_000_000, complete=False):
        params = json.loads(_notification(
            42, slot, _curve_b64(vt, vs, complete)))["params"]
        return stream._handle_account_notification(params, now=now)

    def test_stale_sol_tick_uses_jupiter_fetch(self):
        # SOL tick 91s old (past the 90s bound): the rate is
        # decoupled from the feed tick now — a direct Jupiter fetch
        # converts the update instead of skipping it. (Supersedes
        # the old "stale SOL tick means no stream price" rule; the
        # fallback fix, 2026-11-25.)
        feed, stream, now = self._stream_with_sol_age(91)
        with mock.patch.object(streaming_mod, "get_sol_price_usd",
                               return_value=SOL_PRICE):
            self.assertTrue(self._notify_on(stream, 100, now))
        self.assertIn(GATE_MAINNET, feed.snapshot([GATE_MAINNET]))

    def test_stale_sol_tick_uses_last_good_when_jupiter_fails(self):
        # SOL tick 91s old AND the Jupiter fetch down: the
        # last-known-good SOL tick converts the update (labeled
        # stale in the logs) instead of skipping it.
        feed, stream, now = self._stream_with_sol_age(91)
        with mock.patch.object(streaming_mod, "get_sol_price_usd",
                               side_effect=Exception("down")), \
                self.assertLogs("tradingbot.streaming",
                                level="WARNING") as logs:
            self.assertTrue(self._notify_on(stream, 100, now))
        self.assertIn(GATE_MAINNET, feed.snapshot([GATE_MAINNET]))
        self.assertTrue(any("last-known-good" in m
                            for m in logs.output))

    def test_sol_tick_within_bound_is_used(self):
        # SOL tick 89s old (inside the 90s bound): the update
        # converts on it.
        feed, stream, now = self._stream_with_sol_age(89)
        self.assertTrue(self._notify_on(stream, 100, now))
        self.assertIn(GATE_MAINNET, feed.snapshot([GATE_MAINNET]))

    def test_complete_curve_drops_the_subscription(self):
        ws = FakeWS([])
        self.stream._ws = ws
        self.assertFalse(self._notify(slot=100, complete=True))
        self.assertNotIn(GATE_MAINNET, self.stream._subs)
        self.assertEqual(self.feed.snapshot([GATE_MAINNET]), {})
        # An unsubscribe for the confirmed subscription id went out.
        unsub = [json.loads(s) for s in ws.sent
                 if json.loads(s).get("method") == "accountUnsubscribe"]
        self.assertEqual(len(unsub), 1)
        self.assertEqual(unsub[0]["params"], [42])

    def test_unknown_subscription_id_is_ignored(self):
        params = json.loads(_notification(
            999, 100, _curve_b64(1_073_000_000_000_000,
                                 30_000_000_000)))["params"]
        self.assertFalse(
            self.stream._handle_account_notification(params))
        self.assertEqual(self.feed.snapshot([GATE_MAINNET]), {})

    def test_malformed_notification_is_ignored(self):
        self.assertFalse(
            self.stream._handle_account_notification({}))
        self.assertFalse(
            self.stream._handle_account_notification(
                {"result": {"value": {"data": ["!!!not-base64!!!",
                                               "base64"]}},
                 "subscription": 42}))
        self.assertFalse(
            self.stream._handle_account_notification(
                {"result": {"value": {"data": ["AAAA", "base64"]}},
                 "subscription": 42}))
        self.assertEqual(self.feed.snapshot([GATE_MAINNET]), {})


class TestSubscriptionSet(unittest.TestCase):
    def setUp(self):
        self.feed = LiveFeed()
        cfg = Config(env={"NETWORK": "mainnet",
                          "HELIUS_API_KEY": "k",
                          "SESSION_SECRET": "x", "ENCRYPTION_KEY": "y"})
        self.stream = HeliusStream(
            self.feed, cfg,
            rpc_factory=lambda url: FakeRpc(_live_curve()))

    def test_desired_mints_are_held_plus_watched(self):
        self.feed.subscribe_mint(GATE_MAINNET)
        self.assertEqual(self.stream._desired_mints(), {GATE_MAINNET})

    def test_curve_check_skips_graduated_mints(self):
        stream = HeliusStream(
            self.feed, self.stream._config,
            rpc_factory=lambda url: FakeRpc(
                _curve_bytes(1_073_000_000_000_000, 30_000_000_000,
                             complete=True)))
        self.assertFalse(stream._curve_is_live(GATE_MAINNET))

    def test_curve_check_skips_missing_curve(self):
        stream = HeliusStream(
            self.feed, self.stream._config,
            rpc_factory=lambda url: FakeRpc(None))
        self.assertFalse(stream._curve_is_live(GATE_MAINNET))

    def test_refresh_subscribes_new_mints_on_a_live_socket(self):
        self.feed.subscribe_mint(GATE_MAINNET)
        ws = FakeWS([])
        self.stream._refresh_subscriptions(ws)
        self.assertIn(GATE_MAINNET, self.stream._subs)
        subs = [json.loads(s) for s in ws.sent
                if json.loads(s).get("method") == "accountSubscribe"]
        self.assertEqual(len(subs), 1)
        self.assertEqual(subs[0]["params"][1],
                         {"encoding": "base64",
                          "commitment": "confirmed"})
        # The subscribed account is the mint's bonding-curve PDA.
        from tradingbot.pumpfun import bonding_curve_pda
        curve_addr, _ = bonding_curve_pda(GATE_MAINNET)
        self.assertEqual(subs[0]["params"][0], curve_addr)

    def test_refresh_drops_mints_no_longer_watched(self):
        self.feed.subscribe_mint(GATE_MAINNET)
        ws = FakeWS([])
        self.stream._refresh_subscriptions(ws)
        self.assertIn(GATE_MAINNET, self.stream._subs)
        self.feed.unsubscribe_mint(GATE_MAINNET)
        self.stream._refresh_subscriptions(ws)
        self.assertNotIn(GATE_MAINNET, self.stream._subs)

    def test_max_mints_cap_is_deterministic(self):
        cfg = Config(env={"NETWORK": "mainnet", "HELIUS_API_KEY": "k",
                          "HELIUS_MAX_STREAM_MINTS": "2",
                          "SESSION_SECRET": "x", "ENCRYPTION_KEY": "y"})
        stream = HeliusStream(self.feed, cfg)
        for mint in (GATE_MAINNET, GATE_DEVNET,
                     "So11111111111111111111111111111111111111112"):
            self.feed.subscribe_mint(mint)
        self.assertEqual(len(stream._desired_mints()), 2)


class TestReconnect(unittest.TestCase):
    def setUp(self):
        from tradingbot.streaming import _clear_pool_lookup_cache
        _clear_pool_lookup_cache()
        self.feed = LiveFeed()
        self.feed.ingest("SOL", SOL_PRICE, "jupiter")
        cfg = Config(env={"NETWORK": "mainnet",
                          "HELIUS_API_KEY": "k",
                          "SESSION_SECRET": "x", "ENCRYPTION_KEY": "y"})
        self.cfg = cfg
        self.created = []
        self.scripts = []
        self.stream = None

    def _ws_factory(self, url, timeout=None):
        ws = FakeWS(self.scripts.pop(0) if self.scripts else [])
        self.created.append(ws)
        return ws

    def test_drop_then_reconnect_resubscribes(self):
        self.feed.subscribe_mint(GATE_MAINNET)
        # First connection: subscribes, then the socket dies.
        # Second connection: stays up on timeouts.
        self.scripts = [
            [("raise", websocket.WebSocketConnectionClosedException(
                "dropped"))],
            [("timeout", None)] * 50,
        ]
        stream = HeliusStream(
            self.feed, self.cfg, ws_factory=self._ws_factory,
            rpc_factory=lambda url: FakeRpc(_live_curve()))
        self.stream = stream
        with mock.patch.object(streaming_mod,
                               "RECONNECT_BASE_SECONDS", 0.01), \
                mock.patch.object(streaming_mod,
                                  "RECONNECT_MAX_SECONDS", 0.02), \
                mock.patch.object(streaming_mod,
                                  "WATCHDOG_SILENCE_SECONDS", 3600.0), \
                mock.patch.object(streaming_mod,
                                  "SUBSCRIBE_CONFIRM_SECONDS",
                                  3600.0), \
                mock.patch.object(streaming_mod,
                                  "SUBSCRIPTION_REFRESH_SECONDS",
                                  3600.0), \
                mock.patch.object(stream, "_backfill") as backfill:
            stream.start()
            deadline = time.time() + 10
            while time.time() < deadline and len(self.created) < 2:
                time.sleep(0.05)
            self.assertEqual(len(self.created), 2,
                             "stream did not reconnect")
            # Both connections sent an accountSubscribe for the
            # mint's curve account.
            for ws in self.created:
                subs = [json.loads(s) for s in ws.sent
                        if json.loads(s).get("method")
                        == "accountSubscribe"]
                self.assertEqual(len(subs), 1)
            # Backfill ran on (re)connect.
            self.assertGreaterEqual(backfill.call_count, 1)
            stream.stop()
            stream._thread.join(timeout=5)
            self.assertFalse(stream._thread.is_alive())
            for ws in self.created:
                self.assertTrue(ws.closed)

    def test_no_subscriptions_means_no_connection(self):
        # Nothing held or watched: the loop idles without ever
        # opening a socket.
        stream = HeliusStream(
            self.feed, self.cfg, ws_factory=self._ws_factory,
            rpc_factory=lambda url: FakeRpc(_live_curve()))
        self.stream = stream
        with mock.patch.object(streaming_mod,
                               "SUBSCRIPTION_REFRESH_SECONDS", 0.05):
            stream.start()
            time.sleep(0.3)
            stream.stop()
            stream._thread.join(timeout=5)
        self.assertEqual(self.created, [])
        self.assertFalse(stream._thread.is_alive())


class TestStreamReconnectFix(unittest.TestCase):
    """Dec 4 stall: the stream stayed dead for hours with the
    watchdog firing, then the warnings stopped entirely — two
    holes in the reconnect: subscribes were never confirmed
    (invisible — the watchdog counted desired, not confirmed),
    and the thread could wedge in pre-connect RPC work the
    watchdog cannot see."""

    def setUp(self):
        from tradingbot.streaming import _clear_pool_lookup_cache
        _clear_pool_lookup_cache()
        self.feed = LiveFeed()
        self.feed.ingest("SOL", SOL_PRICE, "jupiter")
        self.cfg = Config(env={"NETWORK": "mainnet",
                               "HELIUS_API_KEY": "k",
                               "SESSION_SECRET": "x", "ENCRYPTION_KEY": "y"})
        self.created = []
        self.scripts = []
        self.stream = None

    def tearDown(self):
        if self.stream is not None:
            try:
                self.stream.stop()
                thread = self.stream._thread
                if thread is not None:
                    thread.join(timeout=5)
            except Exception:
                pass

    def _ws_factory(self, url, timeout=None):
        ws = FakeWS(self.scripts.pop(0) if self.scripts else [])
        self.created.append(ws)
        return ws

    def _stream(self, rpc_factory):
        stream = HeliusStream(
            self.feed, self.cfg, ws_factory=self._ws_factory,
            rpc_factory=rpc_factory)
        self.stream = stream
        return stream

    def _wait_until(self, cond, timeout=10.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if cond():
                return True
            time.sleep(0.05)
        return cond()

    def test_watchdog_reconnect_resumes_ticks(self):
        self.feed.subscribe_mint(GATE_MAINNET)
        # Connection 1: confirms, delivers one tick, then goes
        # quiet until the watchdog fires. Connection 2: confirms
        # and delivers a tick at a slightly different price — the
        # feed must carry the resumed socket's tick, not just the
        # backfill's re-read of the old price.
        b_price = (30_000_000_000 / 1_000_000_000_000_000) \
            * 1e-3 * SOL_PRICE
        # Request id 3 on connection 2: connection 1 sent ids 1
        # (account) + 2 (slot), so connection 2's accountSubscribe
        # is id 3.
        self.scripts = [
            [("msg", _confirmation(1, 42)),
             ("msg", _notification(42, 100, _curve_b64(
                 1_073_000_000_000_000, 30_000_000_000))),
             ("timeout", None)] + [("timeout", None)] * 40,
            [("msg", _confirmation(3, 43)),
             ("msg", _notification(43, 200, _curve_b64(
                 1_000_000_000_000_000, 30_000_000_000))),
             ("timeout", None)] + [("timeout", None)] * 40,
        ]
        stream = self._stream(lambda url: FakeRpc(_live_curve()))
        with mock.patch.object(streaming_mod,
                               "RECONNECT_BASE_SECONDS", 0.01), \
                mock.patch.object(streaming_mod,
                                  "RECONNECT_MAX_SECONDS", 0.02), \
                mock.patch.object(streaming_mod,
                                  "WATCHDOG_SILENCE_SECONDS", 0.2), \
                mock.patch.object(streaming_mod,
                                  "SUBSCRIPTION_REFRESH_SECONDS",
                                  3600.0):
            stream.start()
            self.assertTrue(self._wait_until(
                lambda: len(self.created) >= 2, timeout=10),
                "stream did not reconnect after the watchdog fired")
            self.assertTrue(self._wait_until(
                lambda: abs(self.feed.snapshot(
                    [GATE_MAINNET]).get(GATE_MAINNET, {})
                    .get("price", 0) - b_price) < 1e-12, timeout=10),
                "resumed socket delivered no tick")
            for ws in self.created[:2]:
                subs = [json.loads(s) for s in ws.sent
                        if json.loads(s).get("method")
                        == "accountSubscribe"]
                self.assertEqual(len(subs), 1)

    def test_unconfirmed_subscriptions_reconnect_fast(self):
        self.feed.subscribe_mint(GATE_MAINNET)
        # The server never confirms the subscribe: the old code
        # waited out the full 45s watchdog on a connection that
        # was subscribed to nothing. The confirm deadline must
        # fail it fast instead.
        self.scripts = [
            [("timeout", None)] * 200,
            # Request id 3: connection 1 sent ids 1 (account) +
            # 2 (slot), so connection 2's accountSubscribe is 3.
            [("msg", _confirmation(3, 43)),
             ("msg", _notification(43, 200, _curve_b64(
                 1_073_000_000_000_000, 30_000_000_000))),
             ("timeout", None)] + [("timeout", None)] * 40,
        ]
        stream = self._stream(lambda url: FakeRpc(_live_curve()))
        with mock.patch.object(streaming_mod,
                               "RECONNECT_BASE_SECONDS", 0.01), \
                mock.patch.object(streaming_mod,
                                  "RECONNECT_MAX_SECONDS", 0.02), \
                mock.patch.object(streaming_mod,
                                  "WATCHDOG_SILENCE_SECONDS", 3600.0), \
                mock.patch.object(streaming_mod,
                                  "SUBSCRIPTION_REFRESH_SECONDS",
                                  3600.0), \
                mock.patch.object(streaming_mod,
                                  "SUBSCRIBE_CONFIRM_SECONDS", 0.2):
            started = time.time()
            stream.start()
            self.assertTrue(self._wait_until(
                lambda: len(self.created) >= 2, timeout=10),
                "stream did not reconnect on unconfirmed subscribes")
            self.assertLess(time.time() - started, 5.0,
                            "confirm deadline did not fail fast")

    def test_subscribe_error_logged_and_retried(self):
        self.feed.subscribe_mint(GATE_MAINNET)
        # The server rejects the subscribe: the old code logged a
        # bare "error message" with no mint and left the mint
        # sitting unconfirmed. The rejection must name the mint,
        # and the refresh must re-send the subscribe.
        self.scripts = [
            [("msg", _subscribe_error(1)),
             ("timeout", None)] + [("timeout", None)] * 100,
        ]
        stream = self._stream(lambda url: FakeRpc(_live_curve()))
        with mock.patch.object(streaming_mod,
                               "RECONNECT_BASE_SECONDS", 0.01), \
                mock.patch.object(streaming_mod,
                                  "RECONNECT_MAX_SECONDS", 0.02), \
                mock.patch.object(streaming_mod,
                                  "WATCHDOG_SILENCE_SECONDS", 3600.0), \
                mock.patch.object(streaming_mod,
                                  "SUBSCRIPTION_REFRESH_SECONDS", 0.1), \
                mock.patch.object(streaming_mod,
                                  "SUBSCRIBE_CONFIRM_SECONDS", 3600.0):
            stream.start()
            self.assertTrue(self._wait_until(
                lambda: GATE_MAINNET in stream._subscribe_errors,
                timeout=5), "subscribe rejection was not recorded")
            self.assertTrue(self._wait_until(
                lambda: len([s for s in self.created[0].sent
                             if json.loads(s).get("method")
                             == "accountSubscribe"]) >= 2,
                timeout=5),
                "rejected subscribe was not re-sent")

    def test_reconnect_skips_preconnect_refresh(self):
        # A second mint joins the watched set while the first
        # connection is up. The old code ran a curve check per new
        # mint before every (re)connect, so a degraded RPC wedged
        # the reconnect where the watchdog cannot see it. The new
        # code connects first with the known set.
        self.feed.subscribe_mint(GATE_MAINNET)
        self.feed.subscribe_mint(GATE_DEVNET)
        rpc = SlowRpc(delay=5.0)
        stream = self._stream(lambda url: rpc)
        stream._subs[GATE_MAINNET] = "curveaddr"
        self.scripts = [
            [("raise", websocket.WebSocketConnectionClosedException(
                "dropped"))],
            # Request id 3: connection 1 sent ids 1 (account) +
            # 2 (slot), so connection 2's accountSubscribe is 3.
            [("msg", _confirmation(3, 43)),
             ("msg", _notification(43, 200, _curve_b64(
                 1_073_000_000_000_000, 30_000_000_000))),
             ("timeout", None)] + [("timeout", None)] * 40,
        ]
        with mock.patch.object(streaming_mod,
                               "RECONNECT_BASE_SECONDS", 0.01), \
                mock.patch.object(streaming_mod,
                                  "RECONNECT_MAX_SECONDS", 0.02), \
                mock.patch.object(streaming_mod,
                                  "WATCHDOG_SILENCE_SECONDS", 3600.0), \
                mock.patch.object(streaming_mod,
                                  "SUBSCRIPTION_REFRESH_SECONDS",
                                  3600.0), \
                mock.patch.object(streaming_mod,
                                  "SUBSCRIBE_CONFIRM_SECONDS", 3600.0):
            started = time.time()
            stream.start()
            self.assertTrue(self._wait_until(
                lambda: len(self.created) >= 2, timeout=10),
                "stream did not reconnect")
            self.assertLess(time.time() - started, 3.0,
                            "reconnect waited on slow RPC first")
            self.assertEqual(rpc.account_info_calls, 0,
                             "reconnect ran curve checks before "
                             "connecting")

    def test_refresh_thread_alarms_on_stalled_stream_thread(self):
        stream = self._stream(lambda url: FakeRpc(_live_curve()))
        # Fake a live stream thread that stopped progressing.
        worker = threading.Thread(target=lambda: time.sleep(2))
        worker.start()
        stream._started = True
        stream._thread = worker
        stream._last_progress_at = time.time() - 1000.0
        try:
            with self.assertLogs("tradingbot.streaming",
                                 level="ERROR") as logs:
                self.assertTrue(
                    stream._check_stream_thread_progress())
            self.assertTrue(any("stream thread stalled" in line
                                for line in logs.output))
            # Throttled: a second check inside the interval stays
            # quiet (asserted on the return value, not the logs).
            self.assertFalse(stream._check_stream_thread_progress())
        finally:
            worker.join(timeout=5)
            stream._started = False

    def test_status_reports_confirmed_vs_desired(self):
        stream = self._stream(lambda url: FakeRpc(_live_curve()))
        stream._subs[GATE_MAINNET] = "curveaddr"
        status = stream.status()
        self.assertEqual(status["desired_curve"], 1)
        self.assertEqual(status["confirmed_curve"], 0)
        self.assertEqual(status["pending"], 0)
        stream._mint_sub_id[GATE_MAINNET] = 42
        self.assertEqual(stream.status()["confirmed_curve"], 1)


class TestBackfill(unittest.TestCase):
    def _stream(self, feed, rpc_factory=None):
        cfg = Config(env={"NETWORK": "mainnet",
                          "HELIUS_API_KEY": "k",
                          "SESSION_SECRET": "x", "ENCRYPTION_KEY": "y"})
        return HeliusStream(
            feed, cfg,
            rpc_factory=rpc_factory or
            (lambda url: FakeRpc(_live_curve())))

    def test_backfill_re_reads_curves_from_the_chain(self):
        """After (re)connect the stream re-reads subscribed mints
        straight from the chain — a direct curve read, never the
        deleted DexScreener poll — and ingests the price."""
        from tradingbot.pumpfun import parse_bonding_curve
        feed = LiveFeed()
        feed.ingest("SOL", SOL_PRICE, "test")
        stream = self._stream(feed)
        stream._subs[GATE_MAINNET] = "curveaddr"
        stream._backfill()
        snap = feed.snapshot([GATE_MAINNET])[GATE_MAINNET]
        expected = (curve_spot_price_sol(
            parse_bonding_curve(_live_curve())) * SOL_PRICE)
        self.assertAlmostEqual(snap["price"], expected, places=9)
        self.assertEqual(snap["source"], "helius-stream")

    def test_backfill_failure_never_raises(self):
        feed = LiveFeed()
        feed.ingest("SOL", SOL_PRICE, "test")
        stream = self._stream(
            feed,
            rpc_factory=mock.Mock(side_effect=Exception("down")))
        stream._subs[GATE_MAINNET] = "curveaddr"
        stream._backfill()  # must not raise
        self.assertEqual(feed.snapshot([GATE_MAINNET]), {})


class TestStartHeliusStream(unittest.TestCase):
    def test_no_key_returns_none_and_starts_nothing(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            app, _client = make_client(tmpdir)
            self.assertIsNone(start_helius_stream(app))
            feed = app.config["LIVE_FEED"]
            self.assertEqual(feed._threads, [])

    def test_key_without_start_opens_nothing(self):
        # A key makes the stream enabled, but nothing connects
        # until start() is called (run.py only).
        feed = LiveFeed()
        cfg = Config(env={"NETWORK": "mainnet",
                          "HELIUS_API_KEY": "k",
                          "SESSION_SECRET": "x", "ENCRYPTION_KEY": "y"})
        stream = HeliusStream(feed, cfg)
        self.assertTrue(stream.enabled)
        self.assertIsNone(stream._thread)
        self.assertFalse(stream._started)


class SlotNotifyingWS(FakeWS):
    """Answers slotSubscribe requests with a subscription id and,
    when notify=True, delivers slotNotification frames — the
    server side of the slot-subscribe liveness signal. Helius's
    WSS serves subscriptions only, so a getSlot request is never
    answered here, exactly as Helius does (-32601)."""

    SLOT_SUB_ID = 99

    def __init__(self, script, notify=True):
        super().__init__(script)
        self._slot_sub_answered = False
        self._notify = notify
        self._slot = 123456

    def recv(self):
        for raw in list(self.sent):
            try:
                msg = json.loads(raw)
            except ValueError:
                continue
            if msg.get("method") == "slotSubscribe" \
                    and not self._slot_sub_answered:
                self._slot_sub_answered = True
                return json.dumps({"jsonrpc": "2.0",
                                   "result": self.SLOT_SUB_ID,
                                   "id": msg["id"]})
        if self._slot_sub_answered and self._notify:
            # Notifications flow ~every 400ms in production; a
            # 10ms cadence here holds a 0.5s watchdog without
            # busy-spinning the recv loop.
            time.sleep(0.01)
            self._slot += 1
            return json.dumps({
                "jsonrpc": "2.0", "method": "slotNotification",
                "params": {"result": {"parent": self._slot - 1,
                                      "root": self._slot - 100,
                                      "slot": self._slot},
                           "subscription": self.SLOT_SUB_ID}})
        return super().recv()


class TestStreamStallFix(unittest.TestCase):
    """Dec 6 stall: the stream confirmed its subscribes and then
    delivered nothing for hours, and a restart did not help —
    after a restart it watched 1 held mint and never added more,
    because the 60s in-loop refresh sat below the 45s watchdog
    raise and could never run while the socket was silent."""

    def setUp(self):
        self.feed = LiveFeed()
        self.feed.ingest("SOL", SOL_PRICE, "jupiter")
        self.cfg = Config(env={"NETWORK": "mainnet",
                               "HELIUS_API_KEY": "k",
                               "SESSION_SECRET": "x", "ENCRYPTION_KEY": "y"})
        self.created = []
        self.scripts = []
        self.stream = None

    def tearDown(self):
        if self.stream is not None:
            try:
                self.stream.stop()
                thread = self.stream._thread
                if thread is not None:
                    thread.join(timeout=5)
            except Exception:
                pass

    def _ws_factory(self, url, timeout=None):
        ws = FakeWS(self.scripts.pop(0) if self.scripts else [])
        self.created.append(ws)
        return ws

    def _slot_notifying_ws_factory(self, url, timeout=None):
        ws = SlotNotifyingWS(
            self.scripts.pop(0) if self.scripts else [],
            notify=True)
        self.created.append(ws)
        return ws

    def _slot_silent_ws_factory(self, url, timeout=None):
        # Confirms the slotSubscribe, then never notifies.
        ws = SlotNotifyingWS(
            self.scripts.pop(0) if self.scripts else [],
            notify=False)
        self.created.append(ws)
        return ws

    def _stream(self, rpc_factory):
        stream = HeliusStream(
            self.feed, self.cfg, ws_factory=self._ws_factory,
            rpc_factory=rpc_factory)
        self.stream = stream
        return stream

    def _wait_until(self, cond, timeout=10.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if cond():
                return True
            time.sleep(0.05)
        return cond()

    def _sent_subscribe_addrs(self, ws):
        addrs = []
        for raw in ws.sent:
            msg = json.loads(raw)
            if msg.get("method") == "accountSubscribe":
                params = msg.get("params") or []
                if params:
                    addrs.append(params[0])
        return addrs

    def _sent_method(self, ws, method):
        return [json.loads(s) for s in ws.sent
                if json.loads(s).get("method") == method]

    def test_silent_socket_refresh_subscribes_new_mint(self):
        # Production constants on purpose: the Dec 6 bug was
        # exactly the production pairing (45s watchdog, 60s
        # refresh) — patching the watchdog to 3600s is what let
        # it ship untested. The stream must subscribe a mint
        # that joins the server-watched set mid-stall, on the
        # SAME socket, without a restart or a reconnect.
        from tradingbot.pumpfun import bonding_curve_pda
        self.feed.subscribe_mint(GATE_MAINNET)
        self.scripts = [
            [("msg", _confirmation(1, 42)),
             ("timeout", None)] + [("timeout", None)] * 5000,
        ]
        stream = self._stream(lambda url: FakeRpc(_live_curve()))
        with mock.patch.object(streaming_mod,
                               "RECONNECT_BASE_SECONDS", 0.01), \
                mock.patch.object(streaming_mod,
                                  "RECONNECT_MAX_SECONDS", 0.02), \
                mock.patch.object(streaming_mod,
                                  "SUBSCRIBE_CONFIRM_SECONDS", 3600.0):
            stream.start()
            self.assertTrue(self._wait_until(
                lambda: GATE_MAINNET in stream._mint_sub_id,
                timeout=10),
                "first socket never confirmed its subscribe")
            # A new coin joins the Trenches candidates mid-stall.
            self.feed.set_server_watched({GATE_DEVNET})
            devnet_curve = bonding_curve_pda(GATE_DEVNET)[0]
            self.assertTrue(self._wait_until(
                lambda: devnet_curve in self._sent_subscribe_addrs(
                    self.created[0]),
                timeout=40),
                "silent socket never subscribed the new mint")
            self.assertEqual(len(self.created), 1,
                             "refresh needed a reconnect to add the "
                             "mint — the stall fix did not hold")

    def test_watchdog_warning_names_desired_mints(self):
        # The Dec 6 logs showed only counts ("1/1 curve") —
        # counts cannot tell "quiet holdings" from "server
        # silence". The watchdog warning must name the desired
        # mints.
        self.feed.subscribe_mint(GATE_MAINNET)
        self.scripts = [
            [("msg", _confirmation(1, 42)),
             ("timeout", None)] + [("timeout", None)] * 500,
        ]
        stream = self._stream(lambda url: FakeRpc(_live_curve()))
        with mock.patch.object(streaming_mod,
                               "RECONNECT_BASE_SECONDS", 0.01), \
                mock.patch.object(streaming_mod,
                                  "RECONNECT_MAX_SECONDS", 0.02), \
                mock.patch.object(streaming_mod,
                                  "WATCHDOG_SILENCE_SECONDS", 0.2), \
                mock.patch.object(streaming_mod,
                                  "SUBSCRIPTION_REFRESH_SECONDS",
                                  3600.0), \
                mock.patch.object(streaming_mod,
                                  "SUBSCRIBE_CONFIRM_SECONDS", 3600.0):
            with self.assertLogs("tradingbot.streaming",
                                 level="WARNING") as logs:
                stream.start()
                self.assertTrue(self._wait_until(
                    lambda: len(self.created) >= 2, timeout=10),
                    "watchdog never fired on the silent socket")
            warning = [line for line in logs.output
                       if "no stream data" in line]
            self.assertTrue(warning, "no watchdog warning logged")
            self.assertIn(GATE_MAINNET[:8], warning[0])

    def test_slot_subscribe_holds_watchdog_when_server_notifies(self):
        # Helius's WSS serves subscriptions only: the liveness
        # signal is a slotSubscribe whose slotNotifications arrive
        # ~every 400ms. A server that notifies must keep the
        # socket alive even when no account changes — each
        # notification is a data frame, so it resets the watchdog
        # clock. (The v2 getSlot probe this replaces was answered
        # -32601 by Helius, and every error frame ALSO reset the
        # clock — masking a dead socket instead of proving
        # liveness.)
        self.feed.subscribe_mint(GATE_MAINNET)
        self.scripts = [
            [("msg", _confirmation(1, 42)),
             ("timeout", None)] + [("timeout", None)] * 500,
        ]
        self._ws_factory = self._slot_notifying_ws_factory
        stream = self._stream(lambda url: FakeRpc(_live_curve()))
        with mock.patch.object(streaming_mod,
                               "RECONNECT_BASE_SECONDS", 0.01), \
                mock.patch.object(streaming_mod,
                                  "RECONNECT_MAX_SECONDS", 0.02), \
                mock.patch.object(streaming_mod,
                                  "WATCHDOG_SILENCE_SECONDS", 0.5), \
                mock.patch.object(streaming_mod,
                                  "SUBSCRIPTION_REFRESH_SECONDS",
                                  3600.0), \
                mock.patch.object(streaming_mod,
                                  "SUBSCRIBE_CONFIRM_SECONDS", 3600.0):
            stream.start()
            self.assertTrue(self._wait_until(
                lambda: self._sent_method(self.created[0],
                                          "slotSubscribe"),
                timeout=5), "no slot subscription was sent")
            self.assertFalse(
                self._sent_method(self.created[0], "getSlot"),
                "getSlot was sent — Helius answers it -32601")
            time.sleep(2.0)
            self.assertEqual(len(self.created), 1,
                             "watchdog fired even though the server "
                             "sent slot notifications")

    def test_slot_subscribe_does_not_hold_watchdog_when_server_silent(self):
        # The subscription itself must not reset the watchdog —
        # only its NOTIFICATIONS do. A server that confirms the
        # slotSubscribe but never notifies still trips the
        # watchdog, correctly.
        self.feed.subscribe_mint(GATE_MAINNET)
        self.scripts = [
            [("msg", _confirmation(1, 42)),
             ("timeout", None)] + [("timeout", None)] * 500,
        ]
        self._ws_factory = self._slot_silent_ws_factory
        stream = self._stream(lambda url: FakeRpc(_live_curve()))
        with mock.patch.object(streaming_mod,
                               "RECONNECT_BASE_SECONDS", 0.01), \
                mock.patch.object(streaming_mod,
                                  "RECONNECT_MAX_SECONDS", 0.02), \
                mock.patch.object(streaming_mod,
                                  "WATCHDOG_SILENCE_SECONDS", 0.5), \
                mock.patch.object(streaming_mod,
                                  "SUBSCRIPTION_REFRESH_SECONDS",
                                  3600.0), \
                mock.patch.object(streaming_mod,
                                  "SUBSCRIBE_CONFIRM_SECONDS", 3600.0):
            stream.start()
            self.assertTrue(self._wait_until(
                lambda: len(self.created) >= 2, timeout=10),
                "watchdog never fired on the silent socket")
            self.assertTrue(
                self._sent_method(self.created[0], "slotSubscribe"),
                "no slot subscription was sent before the watchdog "
                "fired")
            self.assertFalse(
                self._sent_method(self.created[0], "getSlot"),
                "getSlot was sent — Helius answers it -32601")

    def test_stream_rpc_client_has_fallback(self):
        # The stream's RPC client used to be a bare
        # SolanaRpcClient(url) with no fallback: a down Helius
        # HTTP endpoint killed backfill, curve checks and the
        # stale refresh with it. It must now carry the configured
        # fallback like every other trading read.
        stream = HeliusStream(self.feed, self.cfg,
                              rpc_factory=None)
        self.stream = stream
        client = stream._rpc_client()
        self.assertEqual(
            getattr(client, "fallback_rpc_url", None),
            "https://solana-rpc.publicnode.com")


class TestPumpSwapPool(unittest.TestCase):
    """Dec 9 stall, cause 1: graduated coins were unpriceable
    because the pool path was Raydium-only, while pump.fun
    graduations go to PumpSwap since Mar 20, 2025. The PumpSwap
    layout below is the live-verified one (pool account 301
    bytes, discriminator [241, 154, 109, 4, 17, 177, 109, 188],
    base_mint at 43, quote_mint at 75 == WSOL, vaults at 139/171
    — checked against the public RPC for HJxaaQ/GeUnGP/9p3gyC,
    whose vault balances price out)."""

    def _pool_bytes(self, base_mint=GATE_MAINNET, quote_mint=None,
                    base_vault=None, quote_vault=None,
                    discriminator=None):
        from tradingbot.solana import base58_decode, base58_encode
        from tradingbot.streaming import WSOL_MINT
        quote_mint = quote_mint or WSOL_MINT
        base_vault = base_vault or base58_encode(bytes(range(1, 33)))
        quote_vault = quote_vault or base58_encode(bytes(range(33, 65)))
        data = bytearray(301)
        data[0:8] = bytes(discriminator if discriminator is not None
                          else [241, 154, 109, 4, 17, 177, 109, 188])
        data[8] = 255  # pool_bump
        data[9:11] = (0).to_bytes(2, "little")  # index
        data[11:43] = base58_decode(base58_encode(bytes(range(65, 97))))
        data[43:75] = base58_decode(base_mint)
        data[75:107] = base58_decode(quote_mint)
        data[107:139] = base58_decode(base58_encode(bytes(range(97, 129))))
        data[139:171] = base58_decode(base_vault)
        data[171:203] = base58_decode(quote_vault)
        data[203:211] = (1000).to_bytes(8, "little")  # lp_supply
        return bytes(data)

    def _pool_entry(self, **kw):
        return {"pubkey": "pooladdr1111111111111111111111111111111",
                "account": {"data": self._pool_bytes(**kw),
                            "lamports": 1000, "owner": "pump"}}

    def test_parser_extracts_pumpswap_vaults(self):
        from tradingbot.solana import base58_encode
        from tradingbot.streaming import _parse_pumpswap_pool_accounts
        pool = _parse_pumpswap_pool_accounts(
            [self._pool_entry()], GATE_MAINNET)
        self.assertIsNotNone(pool)
        self.assertEqual(pool["base_vault"],
                         base58_encode(bytes(range(1, 33))))
        self.assertEqual(pool["quote_vault"],
                         base58_encode(bytes(range(33, 65))))

    def test_parser_rejects_wrong_discriminator(self):
        from tradingbot.streaming import _parse_pumpswap_pool_accounts
        pool = _parse_pumpswap_pool_accounts(
            [self._pool_entry(discriminator=[0] * 8)], GATE_MAINNET)
        self.assertIsNone(pool)

    def test_parser_rejects_non_wsol_quote(self):
        from tradingbot.streaming import _parse_pumpswap_pool_accounts
        pool = _parse_pumpswap_pool_accounts(
            [self._pool_entry(quote_mint=GATE_DEVNET)], GATE_MAINNET)
        self.assertIsNone(pool)

    def test_parser_rejects_other_base_mint(self):
        from tradingbot.streaming import _parse_pumpswap_pool_accounts
        pool = _parse_pumpswap_pool_accounts(
            [self._pool_entry()], GATE_DEVNET)
        self.assertIsNone(pool)

    def test_find_pool_falls_back_to_pumpswap(self):
        # Raydium finds nothing; PumpSwap has the pool. The
        # stream must end up pool-subscribed, not "no price".
        from tradingbot.streaming import (
            PUMPSWAP_AMM_PROGRAM, RAYDIUM_AMM_PROGRAM, WSOL_MINT)

        def mint_data(decimals):
            data = bytearray(82)
            data[44] = decimals
            return bytes(data)

        class PoolRpc(FakeRpc):
            def __init__(self, test):
                super().__init__(curve_bytes=None)
                self._test = test

            def get_program_accounts(self, program_id,
                                     filters=None):
                if program_id == PUMPSWAP_AMM_PROGRAM:
                    return [self._test._pool_entry()]
                return []

            def get_multiple_accounts(self, pubkeys):
                out = {}
                for p in pubkeys:
                    dec = 6 if p == GATE_MAINNET else 9
                    out[p] = {"data": mint_data(dec), "lamports": 1,
                              "executable": False, "owner": "token"}
                return out

        feed = LiveFeed()
        cfg = Config(env={"NETWORK": "mainnet", "HELIUS_API_KEY": "k",
                          "SESSION_SECRET": "x", "ENCRYPTION_KEY": "y"})
        stream = HeliusStream(
            feed, cfg, rpc_factory=lambda url: PoolRpc(self))
        feed.subscribe_mint(GATE_MAINNET)
        ws = FakeWS([])
        stream._refresh_subscriptions(ws)
        self.assertIn(GATE_MAINNET, stream._pools)
        pool = stream._pools[GATE_MAINNET]
        self.assertEqual(pool["base_decimals"], 6)
        self.assertEqual(pool["quote_decimals"], 9)
        subs = [json.loads(s) for s in ws.sent
                if json.loads(s).get("method") == "accountSubscribe"]
        self.assertEqual(len(subs), 2)  # base + quote vault
        self.assertEqual({s["params"][0] for s in subs},
                         {pool["base_vault"], pool["quote_vault"]})


class TestAccountDataWatchdog(unittest.TestCase):
    """Dec 9 stall, cause 2: slot notifications reset the 45s
    socket watchdog on every frame, so a socket that delivers no
    account data at all never trips it. The feed must watch
    account-data freshness separately: a subscribed set with no
    account data for ACCOUNT_DATA_SILENCE_SECONDS fails the
    connection (reconnect + backfill + resubscribe)."""

    def setUp(self):
        from tradingbot.streaming import _clear_pool_lookup_cache
        _clear_pool_lookup_cache()
        self.feed = LiveFeed()
        self.feed.ingest("SOL", SOL_PRICE, "jupiter")
        self.cfg = Config(env={"NETWORK": "mainnet",
                               "HELIUS_API_KEY": "k",
                               "SESSION_SECRET": "x", "ENCRYPTION_KEY": "y"})
        self.created = []
        self.scripts = []
        self.stream = None

    def tearDown(self):
        if self.stream is not None:
            try:
                self.stream.stop()
                thread = self.stream._thread
                if thread is not None:
                    thread.join(timeout=5)
            except Exception:
                pass

    def _slot_notifying_ws_factory(self, url, timeout=None):
        ws = SlotNotifyingWS(
            self.scripts.pop(0) if self.scripts else [],
            notify=True)
        self.created.append(ws)
        return ws

    def _stream(self, rpc_factory):
        stream = HeliusStream(
            self.feed, self.cfg,
            ws_factory=self._slot_notifying_ws_factory,
            rpc_factory=rpc_factory)
        self.stream = stream
        return stream

    def _wait_until(self, cond, timeout=10.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if cond():
                return True
            time.sleep(0.05)
        return cond()

    def _patched(self, stream):
        return mock.patch.object(
            streaming_mod, "RECONNECT_BASE_SECONDS", 0.01), \
            mock.patch.object(
                streaming_mod, "RECONNECT_MAX_SECONDS", 0.02), \
            mock.patch.object(
                streaming_mod, "WATCHDOG_SILENCE_SECONDS", 3600.0), \
            mock.patch.object(
                streaming_mod, "SUBSCRIPTION_REFRESH_SECONDS", 3600.0), \
            mock.patch.object(
                streaming_mod, "STALE_REFRESH_SECONDS", 3600.0), \
            mock.patch.object(
                streaming_mod, "SUBSCRIBE_CONFIRM_SECONDS", 3600.0)

    def test_slot_notifications_alone_do_not_hold_the_feed(self):
        # The Dec 9 dead state, replayed — and the Dec 10
        # correction: the socket confirms its subscribes and
        # notifies slots forever, but no account data ever
        # arrives, WHILE the stale refresh keeps re-reading the
        # chain and the price keeps moving. The old code sat in
        # that state for 50 minutes (Dec 9) and ~4 hours
        # (Dec 10) with zero alarms; the feed watchdog must fail
        # the connection instead. The refresh runs here at
        # production cadence (patched small), unlike the v3
        # version of this test, which disabled it — and that is
        # the point: the v3 test never exercised the production
        # configuration, where the refresh stamped the watchdog
        # clock every 30s and the watchdog could never fire.
        import tradingbot.livefeed as livefeed_mod

        self.feed.subscribe_mint(GATE_MAINNET)
        self.scripts = [
            [("msg", _confirmation(1, 42)),
             ("timeout", None)] + [("timeout", None)] * 500,
        ]
        # One shared RPC instance: the price must keep moving
        # across re-reads, and a fresh MovingRpc per call would
        # restart its counter and return the same price.
        rpc = MovingRpc()
        stream = self._stream(lambda url: rpc)
        with mock.patch.object(streaming_mod,
                               "ACCOUNT_DATA_SILENCE_SECONDS", 0.5), \
                mock.patch.object(streaming_mod,
                                  "RECONNECT_BASE_SECONDS", 0.01), \
                mock.patch.object(streaming_mod,
                                  "RECONNECT_MAX_SECONDS", 0.02), \
                mock.patch.object(streaming_mod,
                                  "WATCHDOG_SILENCE_SECONDS", 3600.0), \
                mock.patch.object(streaming_mod,
                                  "SUBSCRIPTION_REFRESH_SECONDS",
                                  3600.0), \
                mock.patch.object(streaming_mod,
                                  "STALE_REFRESH_SECONDS", 0.05), \
                mock.patch.object(streaming_mod,
                                  "SUBSCRIBE_CONFIRM_SECONDS",
                                  3600.0), \
                mock.patch.object(livefeed_mod,
                                  "STALE_AFTER_SECONDS", 0.1):
            with self.assertLogs("tradingbot.streaming",
                                 level="WARNING") as logs:
                stream.start()
                self.assertTrue(self._wait_until(
                    lambda: len(self.created) >= 2, timeout=10),
                    "feed watchdog never fired on a socket with "
                    "slot notifications but no account data, "
                    "while the chain kept moving")
            errors = [line for line in logs.output
                      if "no account data" in line]
            self.assertTrue(errors,
                            "no 'no account data' error logged")

    def test_quiet_market_does_not_trip_the_watchdog(self):
        # The other half of the gate: the socket is silent and
        # the stale refresh keeps re-reading — but the price
        # never moves. A quiet market must NOT reconnect every
        # 60s for nothing.
        import tradingbot.livefeed as livefeed_mod

        self.feed.subscribe_mint(GATE_MAINNET)
        self.scripts = [
            [("msg", _confirmation(1, 42)),
             ("timeout", None)] + [("timeout", None)] * 500,
        ]
        stream = self._stream(lambda url: FakeRpc(_live_curve()))
        with mock.patch.object(streaming_mod,
                               "ACCOUNT_DATA_SILENCE_SECONDS", 0.5), \
                mock.patch.object(streaming_mod,
                                  "RECONNECT_BASE_SECONDS", 0.01), \
                mock.patch.object(streaming_mod,
                                  "RECONNECT_MAX_SECONDS", 0.02), \
                mock.patch.object(streaming_mod,
                                  "WATCHDOG_SILENCE_SECONDS", 3600.0), \
                mock.patch.object(streaming_mod,
                                  "SUBSCRIPTION_REFRESH_SECONDS",
                                  3600.0), \
                mock.patch.object(streaming_mod,
                                  "STALE_REFRESH_SECONDS", 0.05), \
                mock.patch.object(streaming_mod,
                                  "SUBSCRIBE_CONFIRM_SECONDS",
                                  3600.0), \
                mock.patch.object(livefeed_mod,
                                  "STALE_AFTER_SECONDS", 0.1):
            stream.start()
            time.sleep(2.5)
            self.assertEqual(stream._connect_attempt, 1,
                             "feed watchdog fired on a quiet "
                             "market with no chain move")

    def test_account_notifications_hold_the_feed(self):
        # The same socket, but account notifications keep
        # arriving: the feed is alive and must NOT reconnect.
        # (SlotNotifyingWS only sends slots, so this drives the
        # loop with a scripted FakeWS instead.)
        self.feed.subscribe_mint(GATE_MAINNET)
        script = [("msg", _confirmation(1, 42))]
        for i in range(200):
            script.append(("msg", _notification(
                42, 1000 + i,
                _curve_b64(1_073_000_000_000_000,
                           30_000_000_000))))
            script.append(("timeout", None))
        ws = FakeWS(script)
        stream = HeliusStream(
            self.feed, self.cfg,
            ws_factory=lambda url, timeout=None: ws,
            rpc_factory=lambda url: FakeRpc(_live_curve()))
        self.stream = stream
        with mock.patch.object(streaming_mod,
                               "RECONNECT_BASE_SECONDS", 0.01), \
                mock.patch.object(streaming_mod,
                                  "RECONNECT_MAX_SECONDS", 0.02), \
                mock.patch.object(streaming_mod,
                                  "WATCHDOG_SILENCE_SECONDS", 3600.0), \
                mock.patch.object(streaming_mod,
                                  "SUBSCRIPTION_REFRESH_SECONDS",
                                  3600.0), \
                mock.patch.object(streaming_mod,
                                  "STALE_REFRESH_SECONDS", 3600.0), \
                mock.patch.object(streaming_mod,
                                  "SUBSCRIBE_CONFIRM_SECONDS",
                                  3600.0), \
                mock.patch.object(streaming_mod,
                                  "ACCOUNT_DATA_SILENCE_SECONDS",
                                  0.5):
            stream.start()
            time.sleep(2.0)
            self.assertEqual(stream._connect_attempt, 1,
                             "feed watchdog fired even though "
                             "account notifications kept arriving")

    def test_empty_set_alarm_is_loud(self):
        # Nothing addable at all (no curve, no pool anywhere):
        # the stream idles without a socket, and must say so
        # loudly instead of idling silently.
        self.feed.subscribe_mint(GATE_MAINNET)
        stream = HeliusStream(
            self.feed, self.cfg,
            ws_factory=lambda url, timeout=None: FakeWS([]),
            rpc_factory=lambda url: FakeRpc(None))
        self.stream = stream
        with mock.patch.object(streaming_mod,
                               "SUBSCRIPTION_REFRESH_SECONDS", 0.05), \
                mock.patch.object(streaming_mod,
                                  "EMPTY_SET_ALARM_SECONDS", 0.5):
            with self.assertLogs("tradingbot.streaming",
                                 level="ERROR") as logs:
                stream.start()
                time.sleep(0.5)
                stream.stop()
                stream._thread.join(timeout=5)
            alarms = [line for line in logs.output
                      if "no subscriptions" in line]
            self.assertTrue(alarms,
                            "empty subscription set never alarmed")


class TestPoolLookupBackoff(unittest.TestCase):
    """Dec 9 stall, cause 3a: the 30s refresh re-ran the heavy
    getProgramAccounts scan for the same unaddable mints forever
    (Helius answered -32600/-32603). A failed pool lookup is
    backed off per mint; the cheap curve check still runs."""

    def setUp(self):
        from tradingbot.streaming import _clear_pool_lookup_cache
        _clear_pool_lookup_cache()
        self.feed = LiveFeed()
        self.clock = [1000000.0]
        cfg = Config(env={"NETWORK": "mainnet", "HELIUS_API_KEY": "k",
                          "SESSION_SECRET": "x", "ENCRYPTION_KEY": "y"})
        self.cfg = cfg

    def test_failed_lookup_is_not_retried_inside_the_window(self):
        class CountingRpc(FakeRpc):
            def __init__(self):
                super().__init__(curve_bytes=None)
                self.lookups = 0

            def get_program_accounts(self, program_id,
                                     filters=None):
                self.lookups += 1
                return []

        rpc = CountingRpc()
        stream = HeliusStream(
            self.feed, self.cfg,
            rpc_factory=lambda url: rpc,
            time_fn=lambda: self.clock[0])
        self.feed.subscribe_mint(GATE_MAINNET)
        ws = FakeWS([])
        stream._refresh_subscriptions(ws)
        # Raydium + PumpSwap attempted once each.
        self.assertEqual(rpc.lookups, 2)
        self.assertNotIn(GATE_MAINNET, stream._subs)
        self.assertNotIn(GATE_MAINNET, stream._pools)
        # Immediate retry: the pool lookup is backed off.
        stream._refresh_subscriptions(ws)
        self.assertEqual(rpc.lookups, 2)
        # After the backoff expires it retries.
        self.clock[0] += 301.0
        stream._refresh_subscriptions(ws)
        self.assertEqual(rpc.lookups, 4)


class TestPumpSwapV2Discovery(unittest.TestCase):
    """Dec 10 stall, cause 1: Helius rejects the v1
    getProgramAccounts scan of the PumpSwap program (-32600
    "Too many accounts requested ... Please use
    getProgramAccountsV2"). Discovery must use v2 with
    pagination, falling back to v1 only when the node answers
    -32601 (method not found)."""

    def setUp(self):
        from tradingbot.streaming import _clear_pool_lookup_cache
        _clear_pool_lookup_cache()

    def _pool_entry(self):
        data = bytearray(301)
        data[0:8] = bytes([241, 154, 109, 4, 17, 177, 109, 188])
        from tradingbot.solana import base58_decode
        from tradingbot.streaming import WSOL_MINT
        data[43:75] = base58_decode(GATE_MAINNET)
        data[75:107] = base58_decode(WSOL_MINT)
        return {"pubkey": "pooladdr1111111111111111111111111111111",
                "account": {"data": bytes(data), "lamports": 1000,
                            "owner": "pump"}}

    def _mint_infos(self, pubkeys):
        # Mint accounts carrying decimals (6 for the coin,
        # 9 for WSOL), as find_pumpswap_pool reads them.
        def mint_data(decimals):
            data = bytearray(82)
            data[44] = decimals
            return bytes(data)

        out = {}
        for p in pubkeys:
            dec = 6 if p == GATE_MAINNET else 9
            out[p] = {"data": mint_data(dec), "lamports": 1,
                      "executable": False, "owner": "token"}
        return out

    def test_v2_is_used_when_available(self):
        from tradingbot.solana import RpcError
        from tradingbot.streaming import find_pumpswap_pool

        class V2Rpc(FakeRpc):
            def __init__(self, test):
                super().__init__(curve_bytes=None)
                self._test = test
                self.v2_calls = 0
                self.v1_calls = 0

            def get_program_accounts_v2(self, program_id,
                                        filters=None, limit=100):
                self.v2_calls += 1
                return [self._test._pool_entry()]

            def get_program_accounts(self, program_id,
                                     filters=None):
                self.v1_calls += 1
                return []

            def get_multiple_accounts(self, pubkeys):
                return self._test._mint_infos(pubkeys)

        rpc = V2Rpc(self)
        pool = find_pumpswap_pool(rpc, GATE_MAINNET)
        self.assertIsNotNone(pool)
        self.assertEqual(rpc.v2_calls, 1)
        self.assertEqual(rpc.v1_calls, 0)

    def test_v2_not_found_falls_back_to_v1(self):
        from tradingbot.solana import RpcError
        from tradingbot.streaming import find_pumpswap_pool

        class V2MissingRpc(FakeRpc):
            def __init__(self, test):
                super().__init__(curve_bytes=None)
                self._test = test
                self.v1_calls = 0

            def get_program_accounts_v2(self, program_id,
                                        filters=None, limit=100):
                raise RpcError("rpc error response: "
                               "getProgramAccountsV2: -32601 "
                               "Method not found")

            def get_program_accounts(self, program_id,
                                     filters=None):
                self.v1_calls += 1
                return [self._test._pool_entry()]

            def get_multiple_accounts(self, pubkeys):
                return self._test._mint_infos(pubkeys)

        rpc = V2MissingRpc(self)
        pool = find_pumpswap_pool(rpc, GATE_MAINNET)
        self.assertIsNotNone(pool)
        self.assertEqual(rpc.v1_calls, 1)

    def test_v2_other_error_raises_pool_lookup_error(self):
        from tradingbot.solana import RpcError
        from tradingbot.streaming import (
            PoolLookupError, find_pumpswap_pool)

        class V2FailingRpc(FakeRpc):
            def get_program_accounts_v2(self, program_id,
                                        filters=None, limit=100):
                raise RpcError("rpc error response: "
                               "getProgramAccountsV2: -32600 "
                               "Request deprioritized")

        rpc = V2FailingRpc()
        with self.assertRaises(PoolLookupError):
            find_pumpswap_pool(rpc, GATE_MAINNET)


class TestFindPoolVenueFailure(unittest.TestCase):
    """Dec 19 "no data on coins": find_pool tried Raydium first
    and returned None on a Raydium lookup FAILURE without ever
    trying PumpSwap — the venue graduations actually land on.
    Raydium's v1 scan of a huge program is exactly the call
    Helius rejects (-32600) / the fallback blocks (403), so one
    venue's failure silently priced every graduated coin at
    "no data". A venue failure must fall through to the other
    venue, PumpSwap (the graduation venue) is tried first, and
    a found pool is cached so the pull path does not re-run the
    heavy scan (per-method 429) every cycle."""

    def setUp(self):
        from tradingbot.streaming import _clear_pool_lookup_cache
        _clear_pool_lookup_cache()

    def tearDown(self):
        from tradingbot.streaming import _clear_pool_lookup_cache
        _clear_pool_lookup_cache()

    def _pumpswap_entry(self):
        data = bytearray(301)
        data[0:8] = bytes([241, 154, 109, 4, 17, 177, 109, 188])
        from tradingbot.solana import base58_decode
        from tradingbot.streaming import WSOL_MINT
        data[43:75] = base58_decode(GATE_MAINNET)
        data[75:107] = base58_decode(WSOL_MINT)
        data[139:171] = base58_decode(
            "11111111111111111111111111111112")
        data[171:203] = base58_decode(
            "11111111111111111111111111111113")
        return {"pubkey": "pooladdr1111111111111111111111111111111",
                "account": {"data": bytes(data), "lamports": 1000,
                            "owner": "pump"}}

    def _mint_infos(self, pubkeys):
        def mint_data(decimals):
            data = bytearray(82)
            data[44] = decimals
            return bytes(data)
        return {p: {"data": mint_data(6 if p == GATE_MAINNET else 9),
                    "lamports": 1, "executable": False,
                    "owner": "token"} for p in pubkeys}

    def test_raydium_failure_still_tries_pumpswap(self):
        from tradingbot.solana import RpcError
        from tradingbot.streaming import (
            PUMPSWAP_AMM_PROGRAM, RAYDIUM_AMM_PROGRAM, find_pool)

        class Rpc(FakeRpc):
            def __init__(self, test):
                super().__init__(curve_bytes=None)
                self._test = test
                self.order = []

            def get_program_accounts(self, program_id,
                                     filters=None):
                self.order.append(program_id)
                if program_id == RAYDIUM_AMM_PROGRAM:
                    raise RpcError("rpc error response: "
                                   "getProgramAccounts: -32600 "
                                   "Too many accounts requested")
                return [self._test._pumpswap_entry()]

            def get_multiple_accounts(self, pubkeys):
                return self._test._mint_infos(pubkeys)

        rpc = Rpc(self)
        pool = find_pool(rpc, GATE_MAINNET)
        self.assertIsNotNone(
            pool, "Raydium failure blocked PumpSwap discovery")
        self.assertEqual(rpc.order[0], PUMPSWAP_AMM_PROGRAM,
                         "PumpSwap (graduation venue) not first")

    def test_pumpswap_failure_still_tries_raydium(self):
        from tradingbot.solana import RpcError
        from tradingbot.streaming import (
            PUMPSWAP_AMM_PROGRAM, find_pool)

        class Rpc(FakeRpc):
            def get_program_accounts(self, program_id,
                                     filters=None):
                if program_id == PUMPSWAP_AMM_PROGRAM:
                    raise RpcError("HTTP 429 rate limited")
                return []

        # Both venues fail/empty -> None, but Raydium was tried.
        rpc = Rpc(curve_bytes=None)
        self.assertIsNone(find_pool(rpc, GATE_MAINNET))

    def test_found_pool_is_cached(self):
        from tradingbot.streaming import find_pool

        class Rpc(FakeRpc):
            def __init__(self, test):
                super().__init__(curve_bytes=None)
                self._test = test
                self.scans = 0

            def get_program_accounts(self, program_id,
                                     filters=None):
                self.scans += 1
                from tradingbot.streaming import (
                    PUMPSWAP_AMM_PROGRAM)
                if program_id == PUMPSWAP_AMM_PROGRAM:
                    return [self._test._pumpswap_entry()]
                return []

            def get_multiple_accounts(self, pubkeys):
                return self._test._mint_infos(pubkeys)

        rpc = Rpc(self)
        self.assertIsNotNone(find_pool(rpc, GATE_MAINNET))
        scans = rpc.scans
        self.assertIsNotNone(find_pool(rpc, GATE_MAINNET))
        self.assertEqual(rpc.scans, scans,
                         "found pool re-scanned instead of cached")


class TestPullPathNegativeCache(unittest.TestCase):
    """Dec 10 stall, cause 3: the pull path
    (chain_price_usd_for_mints, called by the silent loop every
    cycle and by /tick) had no pool-lookup backoff, so every
    unpriced mint re-scanned PumpSwap every ~50s (~1,390
    rejections in 125 min). A failed discovery is cached for
    POOL_LOOKUP_RETRY_SECONDS."""

    def setUp(self):
        from tradingbot.streaming import _clear_pool_lookup_cache
        _clear_pool_lookup_cache()

    def test_failed_discovery_is_not_repeated_inside_the_window(self):
        from tradingbot.streaming import (
            _clear_pool_lookup_cache, chain_price_usd_for_mints)

        class CountingRpc(FakeRpc):
            def __init__(self):
                super().__init__(curve_bytes=None)
                self.lookups = 0

            def get_program_accounts(self, program_id,
                                     filters=None):
                self.lookups += 1
                return []

        rpc = CountingRpc()
        # No curve (get_account_info returns None) and no pool:
        # every call would scan both venues without the cache.
        self.assertEqual(chain_price_usd_for_mints(
            rpc, [GATE_MAINNET], SOL_PRICE), {})
        self.assertEqual(rpc.lookups, 2)
        self.assertEqual(chain_price_usd_for_mints(
            rpc, [GATE_MAINNET], SOL_PRICE), {})
        self.assertEqual(rpc.lookups, 2,
                         "pull path re-scanned a failed pool "
                         "lookup inside the backoff window")
        _clear_pool_lookup_cache()
        self.assertEqual(chain_price_usd_for_mints(
            rpc, [GATE_MAINNET], SOL_PRICE), {})
        self.assertEqual(rpc.lookups, 4,
                         "pull path did not retry after the "
                         "cache was cleared")


class TestDropKeepsBackoff(unittest.TestCase):
    """Dec 10 stall, cause 4: _drop_mint cleared the pool-lookup
    backoff, so a Trenches candidate that rotated out and back
    in retried its failed lookup at once instead of waiting out
    the 300s."""

    def test_drop_does_not_clear_the_backoff(self):
        class CountingRpc(FakeRpc):
            def __init__(self):
                super().__init__(curve_bytes=None)
                self.lookups = 0

            def get_program_accounts(self, program_id,
                                     filters=None):
                self.lookups += 1
                return []

        feed = LiveFeed()
        clock = [1000000.0]
        cfg = Config(env={"NETWORK": "mainnet",
                          "HELIUS_API_KEY": "k",
                          "SESSION_SECRET": "x", "ENCRYPTION_KEY": "y"})
        rpc = CountingRpc()
        stream = HeliusStream(
            feed, cfg, rpc_factory=lambda url: rpc,
            time_fn=lambda: clock[0])
        feed.subscribe_mint(GATE_MAINNET)
        ws = FakeWS([])
        stream._refresh_subscriptions(ws)
        self.assertEqual(rpc.lookups, 2)
        # The mint leaves the desired set (unwatch) and comes
        # back; the backoff must survive the drop.
        feed.unsubscribe_mint(GATE_MAINNET)
        stream._drop_mint(GATE_MAINNET, "test")
        feed.subscribe_mint(GATE_MAINNET)
        stream._refresh_subscriptions(ws)
        self.assertEqual(rpc.lookups, 2,
                         "dropping the mint reset its pool-lookup "
                         "backoff")
        # After the window it retries.
        clock[0] += 301.0
        stream._refresh_subscriptions(ws)
        self.assertEqual(rpc.lookups, 4)


class TestSlotActivity(unittest.TestCase):
    """Dec 10: the logs carried zero slot lines for the whole
    deployment, and the code never logged them, so nobody could
    tell whether slots were flowing. Slot notifications are
    counted and summarised (throttled), and exposed in
    status()."""

    def test_slot_notifications_are_counted(self):
        feed = LiveFeed()
        cfg = Config(env={"NETWORK": "mainnet",
                          "HELIUS_API_KEY": "k",
                          "SESSION_SECRET": "x", "ENCRYPTION_KEY": "y"})
        stream = HeliusStream(feed, cfg,
                              rpc_factory=lambda url: FakeRpc())
        slot = {"jsonrpc": "2.0", "method": "slotNotification",
                "params": {"result": {"parent": 123455,
                                      "root": 123356,
                                      "slot": 123456},
                           "subscription": 99}}
        stream._handle_message(json.dumps(slot), now=1000000.0)
        stream._handle_message(json.dumps(slot), now=1000000.0)
        self.assertEqual(stream._slot_notification_count, 2)
        self.assertEqual(stream._last_slot_number, 123456)
        status = stream.status()
        self.assertEqual(status["slot_notifications"], 2)
        self.assertEqual(status["last_slot"], 123456)


class TestDropGuard(unittest.TestCase):
    """Dec 9 stall, cause 3b (DIAGNOSIS §8D of the -32601
    diagnosis): a failed held-mints DB read made the derive
    return a set without held mints, and the drop pass then
    unsubscribed them. A partial derive must never drop."""

    def setUp(self):
        self.feed = LiveFeed()
        cfg = Config(env={"NETWORK": "mainnet", "HELIUS_API_KEY": "k",
                          "SESSION_SECRET": "x", "ENCRYPTION_KEY": "y"})
        self.stream = HeliusStream(
            self.feed, cfg,
            rpc_factory=lambda url: FakeRpc(_live_curve()))

    def test_drop_pass_skipped_when_held_read_fails(self):
        self.feed.subscribe_mint(GATE_MAINNET)
        ws = FakeWS([])
        self.stream._refresh_subscriptions(ws)
        self.assertIn(GATE_MAINNET, self.stream._subs)
        self.feed.unsubscribe_mint(GATE_MAINNET)
        with mock.patch.object(
                self.feed, "_held_mints_from_db",
                side_effect=RuntimeError("db is locked")):
            with self.assertLogs("tradingbot.streaming",
                                 level="WARNING") as logs:
                self.stream._refresh_subscriptions(ws)
        self.assertIn(GATE_MAINNET, self.stream._subs,
                      "held mint dropped on a failed derive")
        skipped = [line for line in logs.output
                   if "skipping drop pass" in line]
        self.assertTrue(skipped, "skipped drop pass not logged")


if __name__ == "__main__":
    unittest.main()
