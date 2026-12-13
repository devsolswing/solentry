"""Feed rate-limit resilience (2026-12-13 stall).

Live evidence: Helius HTTP 429 "max usage reached" from
2026-12-11, stream reconnect attempt 4696 by Dec 13 afternoon,
backup chain reads 429ing through the same quota; Jupiter free
tier 429 from ~15:04 with the SOL tick stale after. The retry
storm itself kept the quota exhausted.

These tests prove: 429 triggers exponential backoff (no immediate
retry), the circuit opens after repeated hits and admits exactly
one probe after cooldown, non-essential stream RPC pauses while
open, Jupiter backs off and sends JUPITER_API_KEY when set, and
stale still reads as no-data (never stale-as-live).
"""

import io
import json
import os
import unittest
import urllib.error
from unittest import mock

from tradingbot import prices as prices_mod
from tradingbot.config import Config
from tradingbot.livefeed import LiveFeed
from tradingbot.provider_guard import (ProviderGuard, get_guard,
                                      is_rate_limit_error,
                                      reset_guards,
                                      retry_after_seconds)
from tradingbot.solana import SolanaRpcClient
from tradingbot.streaming import HeliusStream

MINT = "3Tb3C76pfUrdTsbQZfwQv53acSq11shAnUQxGLiRpump"


class GuardTestBase(unittest.TestCase):
    def setUp(self):
        reset_guards()
        prices_mod.clear_sol_price_cache()
        self.clock = [1_000_000.0]

    def tearDown(self):
        reset_guards()
        prices_mod.clear_sol_price_cache()

    def guard(self, **kw):
        kw.setdefault("time_fn", lambda: self.clock[0])
        kw.setdefault("jitter_fn", lambda: 1.0)  # full delay
        return ProviderGuard("test", **kw)


class TestProviderGuard(GuardTestBase):
    def test_429_backoff_is_exponential_and_capped(self):
        g = self.guard(backoff_base=5.0, backoff_max=40.0,
                       open_threshold=99)
        delays = [g.record_rate_limited("429", now=self.clock[0])
                  for _ in range(5)]
        self.assertEqual(delays, [5.0, 10.0, 20.0, 40.0, 40.0])

    def test_retry_after_honored_but_capped(self):
        g = self.guard(backoff_base=5.0, backoff_max=300.0,
                       open_threshold=99)
        self.assertEqual(
            g.record_rate_limited("429", retry_after=120.0,
                                  now=self.clock[0]), 120.0)
        # A provider asking for an hour does not park us an hour.
        self.assertEqual(
            g.record_rate_limited("429", retry_after=3600.0,
                                  now=self.clock[0]), 300.0)

    def test_circuit_opens_then_single_probe_then_closes(self):
        g = self.guard(open_threshold=3, cooldown_base=120.0)
        for _ in range(3):
            g.record_rate_limited("max usage reached",
                                  now=self.clock[0])
        self.assertFalse(g.allow(now=self.clock[0]))
        self.assertGreater(
            g.seconds_until_allow(now=self.clock[0]), 0)
        # Cooldown over: exactly one probe.
        self.clock[0] += 121.0
        self.assertTrue(g.allow(now=self.clock[0]))
        self.assertFalse(g.allow(now=self.clock[0]),
                         "second concurrent probe allowed")
        # Probe succeeds: circuit closed, traffic flows.
        g.record_success(now=self.clock[0])
        self.assertTrue(g.allow(now=self.clock[0]))
        self.assertEqual(
            g.status(now=self.clock[0])["consecutive_rate_limits"],
            0)

    def test_failed_probe_reopens_with_longer_cooldown(self):
        g = self.guard(open_threshold=1, cooldown_base=100.0,
                       cooldown_max=900.0)
        g.record_rate_limited("429", now=self.clock[0])
        self.clock[0] += 101.0
        self.assertTrue(g.allow(now=self.clock[0]))  # probe
        g.record_rate_limited("429 again", now=self.clock[0])
        wait = g.seconds_until_allow(now=self.clock[0])
        self.assertGreaterEqual(wait, 200.0)  # doubled cooldown
        self.assertFalse(g.allow(now=self.clock[0]))

    def test_dead_probe_lease_expires(self):
        g = self.guard(open_threshold=1, cooldown_base=10.0)
        g.record_rate_limited("429", now=self.clock[0])
        self.clock[0] += 11.0
        self.assertTrue(g.allow(now=self.clock[0]))
        # Probe never reports (non-429 failure): after the lease a
        # new probe may go instead of wedging half-open forever.
        self.clock[0] += 61.0
        self.assertTrue(g.allow(now=self.clock[0]))

    def test_rate_limit_detection_is_narrow(self):
        self.assertTrue(is_rate_limit_error(
            "HTTP Error 429: Too Many Requests"))
        self.assertTrue(is_rate_limit_error(
            "-32429 max usage reached"))
        self.assertTrue(is_rate_limit_error(
            urllib.error.HTTPError("u", 429, "x", {}, None)))
        self.assertFalse(is_rate_limit_error(
            "-32601 Method not found"))
        self.assertFalse(is_rate_limit_error("connection reset"))
        self.assertFalse(is_rate_limit_error(None))

    def test_retry_after_header_parsing(self):
        self.assertEqual(
            retry_after_seconds({"Retry-After": "45"}), 45.0)
        self.assertIsNone(retry_after_seconds(
            {"Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT"}))
        self.assertIsNone(retry_after_seconds(None))


def _http_429(retry_after=None):
    headers = {}
    if retry_after is not None:
        headers["Retry-After"] = str(retry_after)
    return urllib.error.HTTPError(
        "https://lite-api.jup.ag/price/v3", 429,
        "Too Many Requests", headers, io.BytesIO(b"{}"))


class TestJupiterPriceBackoff(GuardTestBase):
    def test_429_backs_off_no_immediate_retry(self):
        calls = []

        def fake_urlopen(req, timeout=None):
            calls.append(req.full_url)
            raise _http_429(retry_after=90)

        with mock.patch.object(prices_mod.urllib.request,
                               "urlopen", fake_urlopen):
            self.assertIsNone(prices_mod.get_sol_price_usd())
            # Immediate retry must NOT hit Jupiter again.
            self.assertIsNone(prices_mod.get_sol_price_usd())
            self.assertEqual(len(calls), 1)
        guard = get_guard("jupiter")
        self.assertEqual(
            guard.status()["consecutive_rate_limits"], 1)

    def test_api_key_sent_on_keyed_host_when_set(self):
        seen = {}

        class Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return json.dumps({prices_mod.SOL_MINT: {
                    "usdPrice": 57.69,
                    "priceChange24h": 1.0}}).encode()

        def fake_urlopen(req, timeout=None):
            seen["url"] = req.full_url
            seen["key"] = req.headers.get("X-api-key")
            return Resp()

        with mock.patch.dict(os.environ,
                             {"JUPITER_API_KEY": "jup_test"}), \
                mock.patch.object(prices_mod.urllib.request,
                                  "urlopen", fake_urlopen):
            self.assertEqual(prices_mod.get_sol_price_usd(), 57.69)
        self.assertTrue(seen["url"].startswith(
            "https://api.jup.ag/price/v3"))
        self.assertEqual(seen["key"], "jup_test")

    def test_stale_sol_is_none_never_guessed(self):
        # 429 with an expired cache: None (callers label stale /
        # "no data"), never the old price presented as live.
        prices_mod._cache.update(
            {"at": 0.0, "price": 57.69, "change_24h": None,
             "next_attempt_at": 0.0})
        with mock.patch.object(
                prices_mod.urllib.request, "urlopen",
                side_effect=_http_429()):
            self.assertIsNone(prices_mod.get_sol_price_usd())
        result = prices_mod.get_prices()
        self.assertIsNone(result["prices"]["SOL"]["price"])
        self.assertEqual(result["source"], "unavailable")


class TestRpc429Recording(GuardTestBase):
    def test_helius_429_records_and_fails_over(self):
        def post(url, payload):
            if "helius" in url:
                raise _http_429()
            return {"jsonrpc": "2.0", "id": 1,
                    "result": {"value": 123}}

        client = SolanaRpcClient(
            "https://mainnet.helius-rpc.com/?api-key=x",
            http_post=post,
            fallback_rpc_url="https://fallback.example")
        # Essential read still answered by the fallback...
        self.assertEqual(client.get_balance_lamports("abc"), 123)
        # ...and the 429 fed the shared Helius guard.
        self.assertEqual(
            get_guard("helius").status()
            ["consecutive_rate_limits"], 1)

    def test_jsonrpc_max_usage_records(self):
        def post(url, payload):
            return {"jsonrpc": "2.0", "id": 1, "error": {
                "code": -32429, "message": "max usage reached"}}

        client = SolanaRpcClient(
            "https://mainnet.helius-rpc.com/?api-key=x",
            http_post=post)
        with self.assertRaises(Exception):
            client.get_balance_lamports("abc")
        self.assertEqual(
            get_guard("helius").status()
            ["consecutive_rate_limits"], 1)


class _CountingRpc:
    def __init__(self):
        self.calls = 0

    def get_account_info(self, pubkey):
        self.calls += 1
        return None

    def get_multiple_accounts(self, pubkeys):
        self.calls += 1
        return {p: None for p in pubkeys}

    def get_program_accounts(self, program_id, filters=None):
        self.calls += 1
        return []


class TestStreamGuard(GuardTestBase):
    def _stream(self, rpc):
        cfg = Config(env={"NETWORK": "mainnet",
                          "HELIUS_API_KEY": "k",
                          "SESSION_SECRET": "x",
                          "ENCRYPTION_KEY": "y"})
        return HeliusStream(
            LiveFeed(), cfg, rpc_factory=lambda url: rpc,
            time_fn=lambda: self.clock[0])

    def test_open_circuit_pauses_nonessential_rpc(self):
        rpc = _CountingRpc()
        stream = self._stream(rpc)
        guard = get_guard("helius")
        for _ in range(3):
            guard.record_rate_limited("max usage reached",
                                      now=self.clock[0])
        stream._subs[MINT] = "curveaddr"
        stream._refresh_mints([MINT], now=self.clock[0],
                              force=True)
        self.assertIsNone(stream._find_pool(MINT))
        self.assertFalse(stream._curve_is_live(MINT))
        self.assertEqual(rpc.calls, 0,
                         "non-essential RPC ran while the "
                         "Helius circuit was open")

    def test_unaddable_mint_not_rechecked_every_refresh(self):
        rpc = _CountingRpc()
        stream = self._stream(rpc)
        stream._feed.subscribe_mint(MINT)
        stream._refresh_subscriptions()
        first = rpc.calls
        self.assertGreater(first, 0)
        # Immediate refresh: no new RPC for the same unaddable
        # mint (curve check backed off with the pool lookup).
        stream._refresh_subscriptions()
        self.assertEqual(rpc.calls, first)
        # After the window it retries.
        self.clock[0] += 301.0
        stream._refresh_subscriptions()
        self.assertGreater(rpc.calls, first)

    def test_stale_tick_still_no_data(self):
        feed = LiveFeed()
        now = self.clock[0]
        self.assertTrue(feed.ingest(MINT, 1.0, "helius-stream",
                                    now=now))
        self.assertIsNotNone(feed.live_tick(MINT, now=now + 5))
        # Past the staleness cut it is no price at all — the
        # rate-limit fix must not soften stale labeling.
        self.assertIsNone(feed.live_tick(MINT, now=now + 3600))


if __name__ == "__main__":
    unittest.main()
