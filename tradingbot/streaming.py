"""Helius live-price stream: the ONE price stream for the whole app.

Why: DexScreener has no public price/trade websocket — its API is
REST only, and the app's 5-second poll is already the fastest honest
use of it (see ~/workspace/mainnet-trading-research/REPORT.md §1).
For a held coin, the most accurate live price is not a third-party
quote at all: it is the bonding curve's own virtual reserves, read
from the chain. Helius's free-tier WebSocket lets the app subscribe
to a curve account and hear every state change (~1 per slot,
~400ms), then derive the price from the reserves — ground truth,
no intermediary price to be wrong. The same ground truth covers a
graduated coin: its pool's vault balances, subscribed the
same way (see _find_pool) — Raydium for the legacy path,
PumpSwap (pump.fun's own AMM, the graduation venue since
Mar 20, 2025) for everything since.

ONE STREAM (2026-11-25, "Do we need two streams?" — no): this is
the only price stream in the app. The DexScreener 5-second poll is
deleted — nothing reads DexScreener for prices any more — and every
price the app shows or decides on is a tick from this stream (or a
direct Helius RPC read of the same curve/pool account, same math,
for a coin the stream has not subscribed yet). A coin this stream
cannot tick (no curve, no known pool) has NO price: pages say
"no data" and the bot skips it.

Design (stream what you hold, pull what you discover):
- One daemon thread, one Helius connection. It subscribes (standard
  Solana `accountSubscribe`) to the bonding-curve accounts of HELD
  mints (bot positions + paper holdings) and browser-WATCHED mints
  only — never the full scanner set. Discovery candidates are
  priced on demand by the silent loop with direct Helius RPC reads
  of the same curve accounts (same math, same source).
- Every curve update is priced from the virtual reserves with the
  same math the executor's buy_quote reads
  (`pumpfun.curve_spot_price_sol` x the feed's live SOL price),
  then fed through the EXISTING `LiveFeed.ingest` validation — the
  50% single-tick jump guard, the 3-agreeing-tick re-base, the
  out-of-order guard. The stream never bypasses ingest, and it
  never decides or executes anything: it only supplies prices.
- Graduated coins: a curve update that parses as complete moves
  the mint to its pool — the stream finds the pool through
  Helius alone (getProgramAccounts on the AMM program,
  memcmp on the pool's baseMint; PumpSwap first, then Raydium),
  subscribes to the pool's base +
  quote vaults, and prices from the vault balances. A graduated
  coin with no discoverable pool has no price ("no data").
- Stale refresh (2026-11-25): a quiet coin with no trades stops
  ticking, and its last tick goes stale — stale reads as "no data".
  The stream re-reads a stale subscribed mint's curve (or pool
  vaults) straight from the chain on its own periodic wake, so
  "no data" is brief: the re-read carries the current reserves
  (unchanged when nothing traded) and the price is back. Bounded
  to one re-read per mint per STALE_REFRESH_SECONDS.
- Reconnect with jittered backoff + a heartbeat ping + a watchdog
  (45s of no data closes the socket and reconnects). On reconnect
  it resubscribes and backfills from direct chain reads, so no mint
  is left showing a stale price as live. The reconnect is
  self-healing, not just retrying: it connects FIRST with the
  known subscription set (the 30s refresh inside the recv loop
  adds new mints once the socket is live — and, since the refresh
  runs before the watchdog check, also while the socket is
  silent), so a degraded RPC can no longer wedge the thread in
  pre-connect work the watchdog cannot see; it fails a connection
  fast when its subscribes are never confirmed (10s confirm
  deadline — a connection that is connected but subscribed to
  nothing looks exactly like a quiet market to the 45s watchdog);
  and the refresh thread alarms when the stream thread itself
  has made no progress for 3 minutes.
  Every reconnect attempt and its outcome is logged, and the
  watchdog message counts CONFIRMED subscriptions, not desired
  ones — so "subscribed to nothing" is visible in the logs instead
  of hidden behind the desired count.

Helius endpoints (official docs):
- Mainnet: wss://mainnet.helius-rpc.com/?api-key=<api-key>
- Devnet:  wss://devnet.helius-rpc.com/?api-key=<api-key>
- Docs: https://www.helius.dev/docs/api-reference/rpc/websocket/accountsubscribe
  and https://www.helius.dev/docs/rpc/websocket/quickstart
  (accountSubscribe, encoding base64, commitment confirmed; the
  10-minute inactivity timer is why the 30s ping exists).

Config: HELIUS_API_KEY from env only, never hardcoded. Unset =
streaming OFF and the app behaves exactly as today (DexScreener
5s poll) — fail-closed, no breakage, a warning at startup. The
key itself is James's step (free Helius account). The stream is
started from run.py only — create_app never starts threads, so
tests never open sockets.
"""

from __future__ import annotations

import base64
import json
import logging
import math
import random
import threading
import time

import websocket

from .prices import get_sol_price_usd
from .provider_guard import get_guard, is_rate_limit_error
from .pumpfun import (bonding_curve_pda, curve_spot_price_sol,
                      parse_bonding_curve)
from .solana import RpcError, base58_encode, rpc_client_for_config

log = logging.getLogger("tradingbot.streaming")

# Helius WSS endpoints (official docs, see module docstring). The
# API key goes in the query string, exactly as Helius documents.
HELIUS_WSS_URLS = {
    "mainnet": "wss://mainnet.helius-rpc.com/?api-key=",
    "devnet": "wss://devnet.helius-rpc.com/?api-key=",
}
# Source label on every tick the stream ingests, so /api/live and
# the logs show where a price came from.
SOURCE = "helius-stream"
# accountSubscribe parameters: base64 is the reliable encoding for
# a pump.fun curve account (jsonParsed has no parser for it and
# falls back to binary anyway); confirmed is faster than finalized
# and still network-confirmed.
SUBSCRIBE_ENCODING = "base64"
SUBSCRIBE_COMMITMENT = "confirmed"

# Raydium AMM v4 program: the pool account for a graduated coin.
# The stream finds the pool through Helius alone (getProgramAccounts
# with a memcmp filter on the pool's baseMint) and then subscribes
# to the pool's base + quote vaults. Offsets are the AMM v4 state
# layout: 24 u64 fields (192 bytes), 4 u128 + 2 u64 swap fields (80
# bytes), then baseVault @272, quoteVault @304, baseMint @336,
# quoteMint @368 (each a 32-byte pubkey). The layout is NOT verified
# against a live pool in this build — a wrong offset fails safe: no
# pool is found and the coin shows "no data", never a wrong price.
# Vault balances are SPL token accounts: the amount is a u64 LE at
# offset 64.
RAYDIUM_AMM_PROGRAM = "675kPX9MHTjS2zt1qfr1NYHuzeLXfQM9H24wFSUt1Mp8"
RAYDIUM_POOL_BASE_VAULT_OFFSET = 272
RAYDIUM_POOL_QUOTE_VAULT_OFFSET = 304
RAYDIUM_POOL_BASE_MINT_OFFSET = 336
RAYDIUM_POOL_BASE_DECIMALS_OFFSET = 32
RAYDIUM_POOL_QUOTE_DECIMALS_OFFSET = 40
TOKEN_ACCOUNT_AMOUNT_OFFSET = 64
# Pump.fun graduations pair the token against wrapped SOL.
WSOL_MINT = "So11111111111111111111111111111111111111112"

# PumpSwap (pump.fun's own AMM, the graduation venue since Mar 20,
# 2025 — Raydium is now a rare legacy path). Pool accounts are
# Anchor-style: discriminator (8), pool_bump (1), index (2),
# creator (32), base_mint (32), quote_mint (32), lp_mint (32),
# pool_base_token_account (32), pool_quote_token_account (32),
# lp_supply (u64). Verified live 2026-12-09 against the public
# RPC for HJxaaQ/GeUnGP/9p3gyC: one 301-byte pool each,
# discriminator [241, 154, 109, 4, 17, 177, 109, 188] (the official
# PumpSwap IDL Pool discriminator), base_mint at 43, quote_mint at
# 75 == WSOL, vaults at 139/171 — and the vault balances price out
# (HJxaaQ 4.53e-09 SOL/token). PumpSwap pools do not store the
# mint decimals in the pool account, so find_pumpswap_pool reads
# them from the mint accounts (one batched read).
PUMPSWAP_AMM_PROGRAM = "pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA"
PUMPSWAP_POOL_DISCRIMINATOR = bytes(
    [241, 154, 109, 4, 17, 177, 109, 188])
PUMPSWAP_POOL_BASE_MINT_OFFSET = 43
PUMPSWAP_POOL_QUOTE_MINT_OFFSET = 75
PUMPSWAP_POOL_BASE_VAULT_OFFSET = 139
PUMPSWAP_POOL_QUOTE_VAULT_OFFSET = 171
PUMPSWAP_POOL_MIN_LEN = 211  # through lp_supply (u64 at 203)

# Pool-lookup backoff: a mint whose pool lookup fails (throttled
# RPC, or genuinely no pool yet — mid-migration) is not retried
# for this long. The 30s refresh re-ran the heavy getProgramAccounts
# scan for the same unaddable mints forever and Helius answered
# -32600/-32603 (Dec 9: 114 failures in 3 minutes). The cheap
# curve check still runs every refresh; only the expensive pool
# scan is backed off.
POOL_LOOKUP_RETRY_SECONDS = 300.0
# Account-data silence: a non-empty subscription set that produces
# no account data for this long means the FEED is dead even though
# the socket is alive (slot notifications reset the 45s socket
# watchdog on every frame — Dec 9: 50 minutes of silence, zero
# alarms). A subscribed mint gets a fresh ingest at least every
# ~30s from the stale refresh even when quiet, so 60s of nothing
# is a dead feed: fail the connection so _run reconnects,
# backfills and resubscribes. The grace runs from connect.
ACCOUNT_DATA_SILENCE_SECONDS = 60.0
# Empty-set alarm: while the stream has no subscriptions at all
# and desired mints are unpriceable, log this loudly at most once
# per interval (the 30s refresh would otherwise spam it).
EMPTY_SET_ALARM_SECONDS = 120.0
# Slot notifications arrive about every 400ms and are never
# logged per-slot (too noisy); an activity summary is logged at
# most this often so the next silence is diagnosable.
SLOT_ACTIVITY_LOG_SECONDS = 300.0

# --- defaults (Remy defaults, James's call — see MANIFEST) --------
# Ping every 30s: Helius's 10-minute inactivity timer is why the
# ping exists at all; 30s is the stricter of the two values in
# Helius's own docs (quickstart: 30s; method page: every minute).
HEARTBEAT_SECONDS = 30.0
# No data message for this long = the socket is dead or the feed
# is silent: close and reconnect. A quiet mint with no trades
# trips this too — a bounded reconnect + resubscribe + backfill,
# not an error — and the 5s poll covers the gap.
WATCHDOG_SILENCE_SECONDS = 45.0
# After (re)connect, the server must confirm every subscription
# within this long. A connection whose subscribes are never
# confirmed (rejected, rate-limited, or silently dropped) looks
# exactly like a quiet market to the 45s watchdog — the loop
# would spin for hours, connected but subscribed to nothing.
# The confirm deadline fails that connection fast instead of
# waiting out the watchdog. Measured from when the recv loop
# starts reading (after the backfill), so a slow backfill cannot
# trip it spuriously.
SUBSCRIBE_CONFIRM_SECONDS = 10.0
# The refresh thread's alarm for the stream thread: if the stream
# thread has made no progress for this long, the refresh thread
# (which runs on its own clock) logs an error. The stream thread
# updates its progress mark on every reconnect cycle and every
# recv-loop iteration, so a thread wedged in pre-connect RPC work
# — the one place the 45s watchdog cannot see — is loud instead
# of silent. The alarm only logs; it never restarts anything.
STREAM_THREAD_STALL_SECONDS = 180.0
# Reconnect backoff: start at 1s, double to a 60s cap, jittered so
# a fleet of restarts does not hammer Helius in lockstep. The
# backoff resets ONLY after a connection actually confirms its
# subscriptions — resetting after connect+backfill (the old code)
# meant a 429'd account looped connect -> unconfirmed -> ~1s ->
# reconnect forever (2026-12-13: attempt 4696, each attempt burning
# more of the exhausted quota). Rate-limit failures additionally
# feed the shared provider guard: after repeated 429/unconfirmed
# cycles the circuit opens and reconnects + non-essential RPC
# (pool lookups, batched curve reads) pause for a cooldown, then
# one probe reconnect tests the water (see provider_guard.py).
RECONNECT_BASE_SECONDS = 1.0
RECONNECT_MAX_SECONDS = 60.0
# How often the subscription set is re-derived (held + watched
# mints change as bots trade and browsers come and go). MUST stay
# below WATCHDOG_SILENCE_SECONDS: at 60s the refresh could never
# run — the 45s watchdog always fired first, so after a restart
# the stream watched its 1 startup mint forever and never added
# the Trenches coins (Dec 6 stall). At 30s a refresh is
# guaranteed at least once per watchdog cycle.
SUBSCRIPTION_REFRESH_SECONDS = 30.0
# Server-liveness signal: a slotSubscribe subscription, made
# once per connection (see _send_slot_subscribe). Slot
# notifications arrive ~every 400ms, and each is a data frame,
# so it resets the watchdog clock when the server is alive —
# which separates "server alive, accounts quiet" from "server
# dead" (the 30s ping cannot do this: websocket-client swallows
# pongs). Helius's WSS (LaserStream) serves subscriptions only:
# a getSlot request is answered -32601 "Method not found", and
# every such error frame ALSO resets the watchdog clock, so a
# getSlot probe masks a dead socket instead of proving liveness
# (Dec 9 stall: 141 -32601 lines, zero watchdog warnings, and a
# restart could not fix it). No timer is needed: notifications
# flow on their own once subscribed.
# Stale-tick refresh: a subscribed mint whose feed tick is stale
# (or missing) is re-read from the chain at most this often, so
# "no data" is brief without hammering the RPC.
STALE_REFRESH_SECONDS = 30.0
# The SOL reference for the USD conversion: SOL refreshes from
# Jupiter every 60s, so the feed's 30s staleness cut would drop
# half the stream's updates. SOL moves slowly — a tick up to 90s
# old bounds the conversion error to SOL's move over ~90s — and
# older than that the stream stops ingesting rather than guessing.
SOL_MAX_AGE_SECONDS = 90.0
WS_CONNECT_TIMEOUT = 10
WS_RECV_TIMEOUT = 5
# Fallback SOL fetch: when the feed's SOL tick is stale or missing,
# the chain-read fallback fetches SOL directly from Jupiter with
# this short timeout, so a down Jupiter cannot stall a poll (the
# prices.py fetch is cached 60s, so this fires at most once a
# minute per process).
SOL_FALLBACK_FETCH_TIMEOUT = 5.0
# Repeat "last-known-good SOL rate" warnings are throttled to one
# per interval per stream instance, so a long Jupiter outage does
# not flood the logs.
SOL_FALLBACK_LOG_INTERVAL = 60.0


def sol_rate_for_conversion(feed, now: float | None = None):
    """(price_usd, source, age_seconds) for converting a
    SOL-denominated chain price to USD, or None when no rate
    exists at all. The fallback's SOL rate is decoupled from the
    feed's SOL tick: a fresh feed tick (<= SOL_MAX_AGE_SECONDS)
    wins ("feed"); else one direct Jupiter fetch ("jupiter",
    cached 60s inside prices.py, 5s timeout); else the feed's
    last-known-good SOL tick at any age ("last-good", labeled with
    its age — a stale rate, never presented as fresh). Never
    raises; None only when there is no feed tick, the Jupiter
    fetch failed, and no last-known-good tick exists. Callers log
    the non-"feed" sources — a conversion at a stale rate must
    always be visible in the logs, never silent."""
    now = time.time() if now is None else now
    if feed is not None:
        try:
            age = feed.tick_age_seconds("SOL", now=now)
        except Exception:
            age = None
        if age is not None and age <= SOL_MAX_AGE_SECONDS:
            try:
                tick = feed.snapshot(["SOL"]).get("SOL")
                price = float(tick["price"]) if tick else None
            except Exception:
                price = None
            if price is not None and math.isfinite(price) \
                    and price > 0:
                return (price, "feed", age)
    try:
        price = get_sol_price_usd(timeout=SOL_FALLBACK_FETCH_TIMEOUT)
    except Exception:
        price = None
    if price is not None and math.isfinite(price) and price > 0:
        # Fetched (or cached within 60s) just now — a live rate.
        return (price, "jupiter", 0.0)
    if feed is not None:
        try:
            age = feed.tick_age_seconds("SOL", now=now)
            tick = feed.snapshot(["SOL"]).get("SOL")
            price = float(tick["price"]) if tick else None
        except Exception:
            age, price = None, None
        if age is not None and price is not None \
                and math.isfinite(price) and price > 0:
            return (price, "last-good", age)
    return None


def _token_account_amount(data: bytes) -> int | None:
    """The token balance (base units) of an SPL token account, or
    None when the data is too short to parse. The amount is a u64
    little-endian at offset 64 (mint 0-32, owner 32-64)."""
    if len(data) < TOKEN_ACCOUNT_AMOUNT_OFFSET + 8:
        return None
    try:
        return int.from_bytes(
            data[TOKEN_ACCOUNT_AMOUNT_OFFSET:
                 TOKEN_ACCOUNT_AMOUNT_OFFSET + 8], "little")
    except Exception:
        return None


def _parse_raydium_pool_accounts(accounts, mint: str) -> dict | None:
    """First wSOL-quoted Raydium pool for `mint` in a
    getProgramAccounts result, or None when no entry parses as
    one. Pure parsing — an RPC failure is the caller's problem,
    not this function's: callers that must tell "no pool" apart
    from "the read failed" keep the RPC call themselves."""
    for entry in accounts or []:
        data = (entry.get("account") or {}).get("data") or b""
        if len(data) < RAYDIUM_POOL_BASE_MINT_OFFSET + 64:
            continue
        try:
            base_mint = base58_encode(
                data[RAYDIUM_POOL_BASE_MINT_OFFSET:
                     RAYDIUM_POOL_BASE_MINT_OFFSET + 32])
            quote_mint = base58_encode(
                data[RAYDIUM_POOL_BASE_MINT_OFFSET + 32:
                     RAYDIUM_POOL_BASE_MINT_OFFSET + 64])
            base_vault = base58_encode(
                data[RAYDIUM_POOL_BASE_VAULT_OFFSET:
                     RAYDIUM_POOL_BASE_VAULT_OFFSET + 32])
            quote_vault = base58_encode(
                data[RAYDIUM_POOL_QUOTE_VAULT_OFFSET:
                     RAYDIUM_POOL_QUOTE_VAULT_OFFSET + 32])
            base_decimals = int.from_bytes(
                data[RAYDIUM_POOL_BASE_DECIMALS_OFFSET:
                     RAYDIUM_POOL_BASE_DECIMALS_OFFSET + 8],
                "little")
            quote_decimals = int.from_bytes(
                data[RAYDIUM_POOL_QUOTE_DECIMALS_OFFSET:
                     RAYDIUM_POOL_QUOTE_DECIMALS_OFFSET + 8],
                "little")
        except Exception:
            continue
        if base_mint != mint or quote_mint != WSOL_MINT:
            continue
        if not base_vault or not quote_vault:
            continue
        if not (0 <= base_decimals <= 18
                and 0 <= quote_decimals <= 18):
            continue
        return {"pool": (entry.get("pubkey") or ""),
                "base_vault": base_vault,
                "quote_vault": quote_vault,
                "base_decimals": base_decimals,
                "quote_decimals": quote_decimals}
    return None


class PoolLookupError(Exception):
    """A pool lookup's RPC read failed. Failure is not "no pool":
    callers that must tell the two apart (the dead-coin check,
    which must never call a coin dead on a failed read) catch
    this; callers that only need a price (find_pool) treat it as
    no pool and move on."""


def _program_accounts(client, program_id: str, offset: int,
                      mint: str) -> list:
    """Memcmp-filtered program scan, getProgramAccountsV2 first
    (Helius refuses v1 scans of programs this large: -32600 "Too
    many accounts requested ... Please use getProgramAccountsV2
    with pagination"), v1 only when the node answers -32601
    (method not implemented). Raises whatever the RPC raised."""
    filters = [{"memcmp": {"offset": offset, "bytes": mint}}]
    v2 = getattr(client, "get_program_accounts_v2", None)
    if v2 is None:
        return client.get_program_accounts(program_id, filters)
    try:
        return v2(program_id, filters, limit=100)
    except RpcError as exc:
        if "-32601" not in str(exc):
            raise
        return client.get_program_accounts(program_id, filters)


def find_raydium_pool(client, mint: str) -> dict | None:
    """A graduated mint's Raydium pool, through Helius alone:
    getProgramAccountsV2 on the AMM program with a memcmp filter
    on the pool's baseMint (v1 fallback only on -32601 — Helius
    rejects the v1 scan of a program this large, and that
    rejection used to block PumpSwap discovery entirely when
    Raydium was tried first, Dec 19). Returns {"pool",
    "base_vault", "quote_vault", "base_decimals",
    "quote_decimals"}, or None when no pool is found or the data
    does not parse. Raises PoolLookupError when the RPC read
    itself fails. None means "no data" for this coin — never a
    guessed pool.
    Takes the first pool quoted in wSOL (a pump.fun graduation
    creates one pool per mint); a mint with several pools prices
    from the first. The AMM v4 layout offsets are NOT verified
    against a live pool in this build — a wrong offset fails safe
    (no pool found, never a wrong price)."""
    try:
        accounts = _program_accounts(
            client, RAYDIUM_AMM_PROGRAM,
            RAYDIUM_POOL_BASE_MINT_OFFSET, mint)
    except Exception as exc:
        log.warning("[helius-stream] pool lookup failed for %s: %s",
                    mint, exc)
        raise PoolLookupError(str(exc))
    return _parse_raydium_pool_accounts(accounts, mint)


def _parse_pumpswap_pool_accounts(accounts, mint: str) -> dict | None:
    """First wSOL-quoted PumpSwap pool for `mint` in a
    getProgramAccounts result, or None when no entry parses as
    one. Layout (verified live 2026-12-09, see the PUMPSWAP_*
    constants): discriminator (8) — must equal the official
    PumpSwap IDL Pool discriminator — pool_bump (1), index (2),
    creator (32), base_mint (32), quote_mint (32), lp_mint (32),
    pool_base_token_account (32), pool_quote_token_account (32),
    lp_supply (u64). Decimals are NOT in the pool account; the
    caller (find_pumpswap_pool) reads them from the mint
    accounts. Pure parsing — an RPC failure is the caller's
    problem, not this function's."""
    for entry in accounts or []:
        data = (entry.get("account") or {}).get("data") or b""
        if len(data) < PUMPSWAP_POOL_MIN_LEN:
            continue
        if bytes(data[:8]) != PUMPSWAP_POOL_DISCRIMINATOR:
            continue
        try:
            base_mint = base58_encode(
                data[PUMPSWAP_POOL_BASE_MINT_OFFSET:
                     PUMPSWAP_POOL_BASE_MINT_OFFSET + 32])
            quote_mint = base58_encode(
                data[PUMPSWAP_POOL_QUOTE_MINT_OFFSET:
                     PUMPSWAP_POOL_QUOTE_MINT_OFFSET + 32])
            base_vault = base58_encode(
                data[PUMPSWAP_POOL_BASE_VAULT_OFFSET:
                     PUMPSWAP_POOL_BASE_VAULT_OFFSET + 32])
            quote_vault = base58_encode(
                data[PUMPSWAP_POOL_QUOTE_VAULT_OFFSET:
                     PUMPSWAP_POOL_QUOTE_VAULT_OFFSET + 32])
        except Exception:
            continue
        if base_mint != mint or quote_mint != WSOL_MINT:
            continue
        if not base_vault or not quote_vault:
            continue
        return {"pool": (entry.get("pubkey") or ""),
                "base_vault": base_vault,
                "quote_vault": quote_vault,
                "base_decimals": None,
                "quote_decimals": None}
    return None


# Negative cache for the pull path's pool discovery. The
# stream has its own per-mint backoff (_pool_lookup_next_retry);
# the pull path (chain_price_usd_for_mints, called by the silent
# loop every cycle and by /tick) had none, and re-attempting a
# failed PumpSwap discovery every ~50s for every unpriced mint
# was the engine of the Dec 10 retry storm (~1,390 rejections
# in 125 min). Entries expire after POOL_LOOKUP_RETRY_SECONDS,
# the same window as the stream backoff. Genuine no-pool results
# are cached too (a pool appearing within the window is picked
# up on the next attempt after expiry). chain_dead_coin_reason
# bypasses this cache by design: the fail-closed dead-coin
# check must read fresh at sell time.
_POOL_LOOKUP_NEGATIVE: dict = {}
_POOL_LOOKUP_NEGATIVE_LOCK = threading.Lock()
# Positive cache: a found pool's vaults do not move, but the
# pull path re-ran the heavy discovery scan for every graduated
# mint on every cycle — the per-method getProgramAccountsV2 429
# seen Dec 19 even with credits available. Cache a found pool
# for an hour; vault balances are still read fresh every price,
# so a drained pool prices as no-data, never stale. The
# dead-coin check bypasses this too (venue finders directly).
POOL_CACHE_TTL_SECONDS = 3600.0
_POOL_CACHE: dict = {}  # mint -> (expires_at, pool)


def _clear_pool_lookup_cache():
    """Forget every cached pool lookup (tests only)."""
    with _POOL_LOOKUP_NEGATIVE_LOCK:
        _POOL_LOOKUP_NEGATIVE.clear()
        _POOL_CACHE.clear()


def find_pumpswap_pool(client, mint: str) -> dict | None:
    """A graduated mint's PumpSwap pool, through Helius alone:
    getProgramAccountsV2 on the PumpSwap AMM program with a memcmp
    filter on the pool's baseMint (v2 with pagination is the only
    way Helius will scan a program this large — v1 answers
    -32600 "Too many accounts requested ... Please use
    getProgramAccountsV2 with pagination"; a node that does not
    implement v2 answers -32601 and the v1 call is used instead).
    Returns {"pool", "base_vault", "quote_vault",
    "base_decimals", "quote_decimals"}, or None when no pool is
    found or the data does not parse. Raises PoolLookupError
    when an RPC read itself fails. None means "no data" for this
    coin — never a guessed pool. A pump.fun graduation creates
    one pool per mint. The pool address cannot be derived from
    the mint alone: the PDA seeds are ["pool", index, creator,
    base_mint, quote_mint] and creator is the migration signer,
    a different address per coin, stored nowhere derivable from
    the mint — so the filtered scan is unavoidable.
    Decimals come from the mint accounts (one batched read) —
    the PumpSwap pool account does not store them."""
    try:
        accounts = _program_accounts(
            client, PUMPSWAP_AMM_PROGRAM,
            PUMPSWAP_POOL_BASE_MINT_OFFSET, mint)
    except Exception as exc:
        log.warning("[helius-stream] pumpswap pool lookup failed "
                    "for %s: %s", mint, exc)
        raise PoolLookupError(str(exc))
    pool = _parse_pumpswap_pool_accounts(accounts, mint)
    if pool is None:
        return None
    try:
        infos = client.get_multiple_accounts([mint, WSOL_MINT])
    except Exception as exc:
        log.warning("[helius-stream] pumpswap pool decimals read "
                    "failed for %s: %s", mint, exc)
        raise PoolLookupError(str(exc))
    try:
        decimals = []
        for m in (mint, WSOL_MINT):
            info = (infos or {}).get(m)
            data = (info or {}).get("data") or b""
            if len(data) < 45:
                return None
            dec = data[44]
            if not 0 <= dec <= 18:
                return None
            decimals.append(dec)
    except Exception:
        return None
    pool["base_decimals"] = decimals[0]
    pool["quote_decimals"] = decimals[1]
    return pool


def find_pool(client, mint: str) -> dict | None:
    """A graduated mint's pool, PumpSwap first then Raydium — the
    two venues a pump.fun graduation can land on (PumpSwap since
    Mar 20, 2025, so it is where graduations actually are;
    Raydium the legacy path). Returns the same {"pool",
    "base_vault", "quote_vault", "base_decimals",
    "quote_decimals"} shape either way, or None when neither
    venue has a pool for the mint. A mint migrates to exactly one
    venue. A FAILURE on one venue falls through to the other —
    it never returns None by itself (Dec 19: Raydium tried first,
    its rejected v1 scan returned None before PumpSwap was ever
    asked, and every graduated coin showed "no data" with quota
    available). Each failure is logged by the venue finder.
    Callers that must tell failure apart from no-pool — the
    dead-coin check — call the venue finders directly and catch
    PoolLookupError. A found pool is cached (POOL_CACHE_TTL)
    so repeat pricing does not re-run the heavy scan."""
    now = time.time()
    with _POOL_LOOKUP_NEGATIVE_LOCK:
        cached = _POOL_CACHE.get(mint)
        if cached is not None and cached[0] > now:
            return dict(cached[1])
    for finder in (find_pumpswap_pool, find_raydium_pool):
        try:
            pool = finder(client, mint)
        except PoolLookupError:
            continue  # logged by the finder; try the other venue
        if pool is not None:
            with _POOL_LOOKUP_NEGATIVE_LOCK:
                _POOL_CACHE[mint] = (
                    now + POOL_CACHE_TTL_SECONDS, dict(pool))
            return pool
    return None


def pool_price_sol(pool: dict, vault_amounts: dict) -> float | None:
    """SOL per whole token from a pool's vault balances, or None
    when either vault has not been seen yet or the balances are
    degenerate. Vault amounts are base units; the pool's own
    decimals scale them."""
    if pool is None:
        return None
    base = vault_amounts.get(pool["base_vault"])
    quote = vault_amounts.get(pool["quote_vault"])
    if base is None or quote is None:
        return None
    try:
        base_tokens = float(base) / (10 ** pool["base_decimals"])
        quote_sol = float(quote) / (10 ** pool["quote_decimals"])
    except (TypeError, ValueError, OverflowError):
        return None
    if base_tokens <= 0 or quote_sol <= 0:
        return None
    price = quote_sol / base_tokens
    if not math.isfinite(price) or price <= 0:
        return None
    return price


def chain_price_usd_for_mints(client, mints,
                              sol_price_usd) -> dict:
    """{mint: price_usd} for mints priced straight from the chain —
    the single source's pull twin of the Helius stream. Bonding
    curve first (one batched getMultipleAccounts for all curve
    PDAs); a mint whose curve is complete, missing or unreadable
    is tried against its pool (pool discovery + one
    batched vault read per such mint). Mints no source can price
    are absent from the result — never a stale, guessed or
    second-source number. sol_price_usd None (or unusable) means
    {}: no USD conversion without a live SOL rate."""
    out: dict = {}
    if not mints or sol_price_usd is None:
        return out
    try:
        sol_price_usd = float(sol_price_usd)
    except (TypeError, ValueError):
        return out
    if not (math.isfinite(sol_price_usd) and sol_price_usd > 0):
        return out
    mints = [m for m in dict.fromkeys(mints) if m]
    curve_addr: dict = {}
    addrs: list = []
    for mint in mints:
        try:
            addr, _ = bonding_curve_pda(mint)
        except Exception:
            continue
        curve_addr[mint] = addr
        addrs.append(addr)
    if not addrs:
        return out
    try:
        infos = client.get_multiple_accounts(addrs)
    except Exception as exc:
        log.warning("[helius-stream] batched curve read failed: %s",
                    exc)
        return out
    need_pool: list = []
    for mint, addr in curve_addr.items():
        info = infos.get(addr)
        if info is None:
            need_pool.append(mint)
            continue
        try:
            curve = parse_bonding_curve(info.get("data") or b"")
        except ValueError:
            need_pool.append(mint)
            continue
        if curve.get("complete"):
            need_pool.append(mint)
            continue
        price_sol = curve_spot_price_sol(curve)
        if price_sol is None:
            need_pool.append(mint)
            continue
        price = price_sol * sol_price_usd
        if math.isfinite(price) and price > 0:
            out[mint] = price
        else:
            need_pool.append(mint)
    # Graduated mints: pool discovery + one batched vault read each.
    # A failed discovery is cached for POOL_LOOKUP_RETRY_SECONDS
    # so the silent loop and /tick cannot re-attempt it every
    # cycle (the Dec 10 storm: ~1,390 rejected PumpSwap scans).
    now = time.time()
    for mint in need_pool:
        with _POOL_LOOKUP_NEGATIVE_LOCK:
            retry_at = _POOL_LOOKUP_NEGATIVE.get(mint, 0.0)
            if retry_at > now:
                continue
        pool = find_pool(client, mint)
        if pool is None:
            with _POOL_LOOKUP_NEGATIVE_LOCK:
                _POOL_LOOKUP_NEGATIVE[mint] = (
                    now + POOL_LOOKUP_RETRY_SECONDS)
            continue
        with _POOL_LOOKUP_NEGATIVE_LOCK:
            _POOL_LOOKUP_NEGATIVE.pop(mint, None)
        try:
            vault_infos = client.get_multiple_accounts(
                [pool["base_vault"], pool["quote_vault"]])
        except Exception:
            continue
        amounts: dict = {}
        for vault, info in (vault_infos or {}).items():
            if info is None:
                continue
            amount = _token_account_amount(info.get("data") or b"")
            if amount is not None:
                amounts[vault] = amount
        price_sol = pool_price_sol(pool, amounts)
        if price_sol is None:
            continue
        price = price_sol * sol_price_usd
        if math.isfinite(price) and price > 0:
            out[mint] = price
    return out


def chain_dead_coin_reason(client, mint: str) -> str | None:
    """Why `mint` is positively unpriceable from the chain, or
    None. A reason is returned ONLY when the reads SUCCEEDED and
    show the coin cannot be priced — a drained bonding curve, a
    graduated coin with no live pool, a missing or
    unreadable curve account with no pool behind it, or a pool
    whose vaults are empty. None means the coin prices fine OR
    any read failed (RPC error, bad response): None never
    authorises treating the coin as worth $0, so a transient
    blip can never zero out a live coin. Never raises. The
    paper $0 exit is the only caller — it re-checks the chain at
    sell time instead of trusting the earlier pricing attempt,
    which cannot tell a failed read from a dead coin."""
    try:
        addr, _ = bonding_curve_pda(mint)
    except Exception:
        return None
    try:
        infos = client.get_multiple_accounts([addr])
    except Exception as exc:
        log.warning("[helius-stream] dead-coin check: curve read "
                    "failed for %s: %s", mint, exc)
        return None
    try:
        info = (infos or {}).get(addr)
        if info is None:
            base = "curve-missing"
        else:
            try:
                curve = parse_bonding_curve(info.get("data") or b"")
            except ValueError:
                base = "curve-unreadable"
            else:
                if curve.get("complete"):
                    base = "graduated"
                elif curve_spot_price_sol(curve) is not None:
                    return None
                else:
                    base = "drained"
        # The venue finders directly, not find_pool: a failed
        # lookup must return None (unknown), never "no pool" —
        # find_pool collapses failure into None, which would
        # wrongly call a coin dead on a transient RPC failure
        # (Dec 9 fix: the two-venue fallback must not break the
        # fail-closed dead-coin check).
        # Both venues are tried even when one lookup FAILS: a
        # failed Raydium scan must not hide a live PumpSwap pool
        # (Dec 19). But if either venue failed and neither found
        # a pool, the answer is unknown (None), never "no pool" —
        # a transient failure must not call a coin dead.
        pool = None
        lookup_failed = False
        for finder in (find_pumpswap_pool, find_raydium_pool):
            try:
                pool = finder(client, mint)
            except PoolLookupError as exc:
                lookup_failed = True
                log.warning("[helius-stream] dead-coin check: pool "
                            "lookup failed for %s: %s", mint, exc)
                continue
            if pool is not None:
                break
        if pool is None and lookup_failed:
            return None
        if pool is None:
            if base == "graduated":
                return "graduated-no-pool"
            return base
        try:
            vault_infos = client.get_multiple_accounts(
                [pool["base_vault"], pool["quote_vault"]])
        except Exception as exc:
            log.warning("[helius-stream] dead-coin check: vault "
                        "read failed for %s: %s", mint, exc)
            return None
        amounts: dict = {}
        for vault, vault_info in (vault_infos or {}).items():
            if vault_info is None:
                continue
            amount = _token_account_amount(vault_info.get("data") or b"")
            if amount is not None:
                amounts[vault] = amount
        if pool_price_sol(pool, amounts) is not None:
            return None
        return "pool-drained"
    except Exception as exc:
        log.warning("[helius-stream] dead-coin check failed for %s: "
                    "%s", mint, exc)
        return None


class HeliusStream:
    """One Helius WebSocket connection streaming bonding-curve
    prices for held + watched mints into a LiveFeed."""

    def __init__(self, feed, config, ws_factory=None,
                 rpc_factory=None, sleep=None, time_fn=None):
        self._feed = feed
        self._config = config
        self._api_key = (getattr(config, "helius_api_key", "")
                         or "").strip()
        self._stream_flag = getattr(config, "helius_stream_enabled",
                                    True)
        self._network = (getattr(config, "network", "devnet")
                         or "devnet").lower()
        self._max_mints = max(
            1, int(getattr(config, "helius_max_stream_mints", 50)))
        # Injectable seams: the tests drive the whole loop with a
        # fake socket and a fake RPC, never a real connection.
        self._ws_factory = ws_factory or websocket.create_connection
        self._rpc_factory = rpc_factory
        self._sleep = sleep or time.sleep
        self._time = time_fn or time.time
        self._stop = threading.Event()
        self._started = False
        self._thread = None
        # Timer thread for the server-driven stale refresh (fix 4):
        # _refresh_stale_mints runs on its own clock, independent
        # of the websocket recv loop.
        self._refresh_thread = None
        self._ws = None
        # mint -> curve account address: the desired subscription
        # set (held + watched mints with a live, incomplete curve).
        self._subs: dict = {}
        # mint -> pool info for graduated mints: {"pool", "base_vault",
        # "quote_vault", "base_decimals", "quote_decimals"}.
        self._pools: dict = {}
        # vault address -> (amount in base units, decimals): the last
        # seen balance per pool vault, so a price can be recomputed
        # when either vault updates.
        self._vault_amounts: dict = {}
        # subscription id -> (mint, vault address) for pool-vault
        # subscriptions (curve subscriptions live in _sub_id).
        self._vault_sub_id: dict = {}
        # mint -> {vault address: subscription id}, for pool vaults.
        self._mint_vault_sub_id: dict = {}
        # mint -> last stale-refresh epoch (bounds re-reads).
        self._last_stale_refresh: dict = {}
        # Last "last-known-good SOL rate" warning epoch, per source
        # (see _log_last_good_sol): bounds repeat warnings to one
        # per SOL_FALLBACK_LOG_INTERVAL.
        self._last_sol_fallback_log: dict = {}
        # Per-connection state, reset on every (re)connect.
        self._pending_req: dict = {}  # jsonrpc id -> ("curve", mint)
        # or ("vault", mint, vault address)
        self._sub_id: dict = {}  # subscription id -> mint
        self._mint_sub_id: dict = {}  # mint -> subscription id
        self._last_slot: dict = {}  # mint -> last processed slot
        self._last_message_at = 0.0
        self._next_req_id = 1
        # (Re)connect bookkeeping for the self-healing reconnect
        # (see _run / _recv_loop): when the current connection
        # started being read, how many (re)connect attempts have
        # run, and when the stream thread last made progress. The
        # refresh thread reads _last_progress_at to alarm on a
        # wedged stream thread. _confirm_logged is per connection.
        self._connected_at = 0.0
        self._connect_attempt = 0
        self._last_progress_at = 0.0
        self._last_stall_alarm_at = 0.0
        self._confirm_logged = False
        # When the subscription set was last re-derived (see
        # _refresh_subscriptions): _run re-derives before a
        # reconnect when this is stale, so a stall cannot freeze
        # the set at its startup mints. Stamped at construction
        # so the first (re)connect never runs curve checks first
        # (the Dec 4 fix: connect first, derive after).
        self._last_derive_at = self._time()
        # JSON-RPC id of the slotSubscribe liveness subscription
        # sent on the live socket (see _send_slot_subscribe), and
        # the subscription id Helius confirmed for it. Both are
        # per-connection state, reset in _connect. _slot_sub_req_id
        # is None when no slot subscription is outstanding;
        # _slot_sub_id is None until Helius confirms it.
        self._slot_sub_req_id = None
        self._slot_sub_id = None
        # mint -> last subscribe error (see _handle_message): a
        # subscribe the server rejected stays visible here instead
        # of sitting silently unconfirmed.
        self._subscribe_errors: dict = {}
        # Account-data freshness (see ACCOUNT_DATA_SILENCE_SECONDS):
        # the last time the FEED produced data — an account
        # notification for a known subscription, or a successful
        # price ingest (notification, backfill, stale refresh).
        # Slot notifications do NOT touch this: they prove the
        # server is alive, not that the feed is alive. Stamped
        # to the connect time in _recv_loop so a fresh socket
        # gets its full grace period.
        self._last_account_data_at = 0.0
        # Last price the stale refresh re-read per mint, and when
        # a re-read last showed a price that moved. The watchdog
        # raises only when the stream is silent AND the chain has
        # moved since the last stream data — a quiet market never
        # false-fires. (The refresh re-reads prices, so the move
        # clock is recorded in _refresh_mints, not in
        # _ingest_sol_price.)
        self._last_seen_price_sol: dict = {}
        self._last_chain_move_at = 0.0
        # Slot notifications: counted, never logged per-slot
        # (they arrive ~every 400ms); a summary is logged at most
        # every SLOT_ACTIVITY_LOG_SECONDS.
        self._slot_notification_count = 0
        self._last_slot_number = None
        self._last_slot_log_at = 0.0
        # Last empty-set alarm epoch (see _maybe_alarm_empty_set).
        self._last_empty_set_alarm_at = 0.0
        # Last derive's counts (see _refresh_subscriptions): how
        # many mints were wanted, and how many of them ended the
        # derive still unsubscribed (no live curve, no pool).
        self._last_desired_count = 0
        self._last_unaddable_count = 0
        # Whether the last _desired_mints() derive read the held
        # mints successfully (see _refresh_subscriptions): a
        # failed held read must never drop held subscriptions.
        self._desired_held_ok = True
        # mint -> earliest epoch its pool lookup may run again
        # (see POOL_LOOKUP_RETRY_SECONDS): a failed lookup is
        # backed off instead of re-scanning Helius's index every
        # 30 s. Cleared when the mint is added; kept when the
        # mint is dropped (a rotating candidate must not reset
        # its backoff by leaving and re-entering the set).
        self._pool_lookup_next_retry: dict = {}
        # mint -> earliest epoch an unaddable mint (no live curve,
        # no pool) may be re-checked at all. The pool scan was
        # already backed off, but the curve check still ran every
        # 30s refresh per unaddable mint — baseline quota burn for
        # a coin that cannot be priced either way (2026-12-13
        # audit). Same window as the pool lookup; the mint shows
        # "no data" meanwhile, never a stale-as-live price.
        self._unaddable_next_retry: dict = {}
        # Shared Helius rate-limit guard (provider_guard.py): the
        # RPC client records 429s into the same guard, so stream
        # reconnects and backup chain reads back off on one clock
        # instead of each retrying into the exhausted quota.
        self._guard = get_guard("helius")
        # True once the current connection confirms every
        # subscription: only then may reconnect backoff reset.
        self._connection_healthy = False
        self._last_guard_log_at = 0.0

    # --- lifecycle ------------------------------------------------------
    @property
    def enabled(self) -> bool:
        """Streaming is on only when a key is set and the flag
        allows it. No key = off, and nothing else changes."""
        return bool(self._api_key) and bool(self._stream_flag)

    def status(self) -> dict:
        """Live stream health for logs/diagnostics: desired vs
        confirmed subscriptions, pending confirmations, and the
        last message / last progress timestamps. A healthy stream
        has confirmed == desired and a recent last_message_at; a
        connection that never confirms shows pending > 0, and a
        wedged thread shows a stale last_progress_at."""
        return {
            "enabled": self.enabled,
            "connected": self._ws is not None,
            "connect_attempt": self._connect_attempt,
            "desired_curve": len(self._subs),
            "desired_pool": len(self._pools),
            "confirmed_curve": self._confirmed_curve_count(),
            "confirmed_pool": self._confirmed_pool_count(),
            "pending": len(self._pending_req),
            "subscribe_errors": dict(self._subscribe_errors),
            "last_message_at": self._last_message_at,
            "last_progress_at": self._last_progress_at,
            "last_account_data_at": self._last_account_data_at,
            "last_chain_move_at": self._last_chain_move_at,
            "slot_notifications": self._slot_notification_count,
            "last_slot": self._last_slot_number,
            "desired": self._last_desired_count,
            "unaddable": self._last_unaddable_count,
            "provider_guard": self._guard.status(),
        }

    def _confirmed_curve_count(self) -> int:
        """Curve subscriptions the server has confirmed (a sub id
        recorded for the mint)."""
        return len(self._mint_sub_id)

    def _confirmed_pool_count(self) -> int:
        """Pool subscriptions the server has confirmed — a pool
        mint counts only when BOTH vaults confirmed."""
        return len([m for m in self._pools
                    if len(self._mint_vault_sub_id.get(m, {})) == 2])

    def _awaiting_confirmation(self, mint: str) -> bool:
        """True when a subscribe request for the mint is still
        unanswered (curve or pool vault)."""
        for kind in self._pending_req.values():
            if kind[1] == mint:
                return True
        return False

    def seconds_since_last_message(self, now: float | None = None):
        """Seconds since the last WebSocket message arrived, or
        None when no message has ever arrived. The Watchdog reads
        this (monitoring only) — a stream that has gone quiet is a
        finding, never a trip on its own, because the chain backup
        covers prices while the stream reconnects."""
        if not self._last_message_at:
            return None
        return (time.time() if now is None else now) \
            - self._last_message_at

    def start(self) -> None:
        if self._started or not self.enabled:
            return
        self._started = True
        self._stop.clear()
        self._last_progress_at = self._time()
        self._thread = threading.Thread(target=self._run, daemon=True,
                                        name="helius-stream")
        self._thread.start()
        # Server-driven stale refresh (fix 4): its own timer
        # thread, so a dead websocket can no longer put the
        # refresh to sleep with it.
        self._refresh_thread = threading.Thread(
            target=self._refresh_loop, daemon=True,
            name="helius-refresh")
        self._refresh_thread.start()
        log.info("[helius-stream] started (Helius %s WSS, "
                 "held + watched mints)", self._network)

    def _refresh_loop(self) -> None:
        """Server-driven stale refresh, on its own timer: every
        STALE_REFRESH_SECONDS re-read subscribed mints whose feed
        tick is stale or missing, straight from the chain —
        independent of the websocket recv loop, so a 45s watchdog
        kill + up-to-60s reconnect backoff can no longer leave
        the refresh asleep for half the stall. The refresh needs
        only the RPC client and the feed, never a live socket:
        when the socket is down, _refresh_mints drops/pools
        graduated mints locally and the next (re)connect
        subscribes them. Never kills the thread; a failed pass
        is logged and the next tick retries."""
        while not self._stop.is_set():
            self._stop.wait(STALE_REFRESH_SECONDS)
            if self._stop.is_set():
                break
            self._check_stream_thread_progress()
            try:
                self._refresh_stale_mints()
            except Exception as exc:  # never kill the refresh thread
                log.warning("[helius-stream] timer refresh failed: "
                            "%s", exc)

    def _check_stream_thread_progress(
            self, now: float | None = None) -> bool:
        """Alarm (logged, throttled) when the stream thread has
        made no progress for STREAM_THREAD_STALL_SECONDS. The
        refresh thread runs on its own clock, so it is the one
        witness when the stream thread wedges somewhere the 45s
        watchdog cannot see (pre-connect RPC work, a slow
        backfill) — without this, the wedge is silent: the last
        log line is a "connection error" warning and then nothing,
        exactly the Dec 4 stall (last warning 08:18, feed dead
        until a manual restart at 09:00). Returns True when an
        alarm was logged. Never raises; the alarm only logs, it
        never restarts anything."""
        if not self._started:
            return False
        thread = self._thread
        if thread is None or not thread.is_alive():
            return False
        now = self._time() if now is None else now
        last = self._last_progress_at
        if not last or now - last < STREAM_THREAD_STALL_SECONDS:
            return False
        if now - self._last_stall_alarm_at < \
                STREAM_THREAD_STALL_SECONDS:
            return False
        self._last_stall_alarm_at = now
        log.error("[helius-stream] stream thread stalled: no "
                  "progress for %.0fs (last message %.0fs ago, "
                  "%d curve + %d pool desired, %d confirmed, "
                  "%d pending) — the socket watchdog cannot see "
                  "this; restart the service if it does not "
                  "recover",
                  now - last,
                  now - self._last_message_at
                  if self._last_message_at else -1,
                  len(self._subs), len(self._pools),
                  self._confirmed_curve_count()
                  + self._confirmed_pool_count(),
                  len(self._pending_req))
        return True

    def stop(self) -> None:
        self._stop.set()
        self._started = False
        ws = self._ws
        if ws is not None:
            try:
                ws.close()
            except Exception:
                pass

    # --- subscription set ----------------------------------------------
    def _wss_url(self) -> str | None:
        if not self._api_key:
            return None
        base = HELIUS_WSS_URLS.get(self._network)
        if base is None:
            return None
        return base + self._api_key

    def _desired_mints(self) -> set:
        """Held mints (bot positions + paper holdings) first, then
        browser-watched mints, then the server-watched trenches
        candidates — the stream-what-you-hold set, plus the coins
        on the Trenches page. Capped, deterministically, so a
        pathological set cannot open unbounded subscriptions. The
        cap cuts the lowest-priority tier first: held mints are
        never crowded out by the candidate set (the old code cut
        alphabetically, so a churn of fresh coins could drop a
        held coin's subscription). Before the server-watched tier
        existed, the stream watched held + browser-watched only —
        with no browser on the page and quiet holdings it
        delivered nothing for an hour (2026-11-26: 39x "no stream
        data for 45s") while the fresh coins the page shows were
        never subscribed at all.
        """
        try:
            held = set(self._feed._held_mints_from_db())
            self._desired_held_ok = True
        except Exception as exc:
            log.warning("[helius-stream] held-mints read failed: %s",
                        exc)
            held = set()
            # A failed held read is a partial derive, not an empty
            # portfolio: _refresh_subscriptions must not drop held
            # subscriptions on the strength of it (see there).
            self._desired_held_ok = False
        watched = set(self._feed.watched_mints())
        server = set()
        getter = getattr(self._feed, "server_watched_mints", None)
        if callable(getter):
            try:
                server = set(getter())
            except Exception:
                server = set()
        ordered = sorted(held)
        ordered += sorted(watched - held)
        ordered += sorted(server - held - watched)
        if len(ordered) > self._max_mints:
            log.warning("[helius-stream] %d mints wanted, capping "
                        "stream subscriptions at %d (held %d, "
                        "watched %d, server %d)",
                        len(ordered), self._max_mints, len(held),
                        len(watched - held),
                        len(server - held - watched))
            ordered = ordered[:self._max_mints]
        return set(ordered)

    def _rpc_client(self):
        if self._rpc_factory is not None:
            return self._rpc_factory(self._config.rpc_url)
        # Same client the rest of the app uses: primary RPC with
        # the configured fallback (publicnode on mainnet), so
        # backfill, curve checks, pool lookups and the stale
        # refresh survive a down Helius HTTP endpoint instead of
        # dying with it. The bare SolanaRpcClient(url) this used
        # to build had no fallback at all.
        return rpc_client_for_config(self._config)

    def _curve_is_live(self, mint: str) -> bool:
        """True only when the mint's bonding curve exists, parses,
        and is incomplete. A graduated coin (complete) or an
        unreadable curve is never subscribed — the pool is watched
        instead, or the coin has no price ("no data"). One REST
        read per new mint, on subscribe."""
        if self._guard_blocks_rpc("curve check"):
            return False
        try:
            curve_addr, _ = bonding_curve_pda(mint)
            client = self._rpc_client()
            info = client.get_account_info(curve_addr)
        except Exception as exc:
            log.warning("[helius-stream] curve check failed for %s: "
                        "%s", mint, exc)
            return False
        if not info or not info.get("data"):
            return False
        try:
            curve = parse_bonding_curve(info["data"])
        except ValueError:
            return False
        return not curve.get("complete")

    def _refresh_subscriptions(self, ws=None) -> None:
        """Re-derive the subscription set from held + watched
        mints. New mints get a curve check first; a mint whose
        curve is complete (graduated) gets its pool instead
        (PumpSwap, then Raydium); a mint with neither has no price
        ("no data"). A failed pool lookup is backed off per mint
        (POOL_LOOKUP_RETRY_SECONDS) instead of re-scanning
        Helius's index every 30 s. Mints that are no longer held
        or watched are unsubscribed — EXCEPT when the held-mints
        read failed: a partial derive must never drop held
        subscriptions, so the drop pass is skipped and the current
        set stands until the next good derive."""
        now = self._time()
        desired = self._desired_mints()
        # Prune expired backoff entries for mints no longer
        # desired: a drop no longer clears the backoff (see
        # _drop_mint), so expired entries are reaped here
        # instead of accumulating.
        for m in [m for m, t in self._pool_lookup_next_retry.items()
                  if t <= now and m not in desired]:
            del self._pool_lookup_next_retry[m]
        current = set(self._subs) | set(self._pools)
        for mint in sorted(desired - current):
            if self._unaddable_next_retry.get(mint, 0.0) > now:
                continue
            if self._curve_is_live(mint):
                curve_addr, _ = bonding_curve_pda(mint)
                self._subs[mint] = curve_addr
                self._pool_lookup_next_retry.pop(mint, None)
                self._unaddable_next_retry.pop(mint, None)
                if ws is not None:
                    try:
                        self._send_subscribe(ws, mint)
                    except Exception as exc:
                        log.warning("[helius-stream] subscribe failed "
                                    "for %s: %s", mint, exc)
                        self._subs.pop(mint, None)
            elif self._pool_lookup_next_retry.get(mint, 0.0) > now:
                # Pool lookup backed off: the last attempt failed
                # (throttled RPC or no pool yet) — retry when the
                # backoff expires instead of hammering the index.
                self._unaddable_next_retry[mint] = \
                    self._pool_lookup_next_retry[mint]
                continue
            elif self._ensure_pool(mint, ws=ws):
                self._pool_lookup_next_retry.pop(mint, None)
                self._unaddable_next_retry.pop(mint, None)
            else:
                self._pool_lookup_next_retry[mint] = (
                    now + POOL_LOOKUP_RETRY_SECONDS)
                if self._guard.seconds_until_allow(now=now) <= 0:
                    # Genuinely unaddable: back the whole check
                    # off. When the guard blocked the reads, the
                    # mint may be fine — retry as soon as the
                    # circuit allows, not 5 minutes later.
                    self._unaddable_next_retry[mint] = (
                        now + POOL_LOOKUP_RETRY_SECONDS)
                log.info("[helius-stream] %s has no live curve and "
                         "no discoverable pool — no price", mint)
        if self._desired_held_ok:
            for mint in sorted(current - desired):
                self._drop_mint(mint, "no longer held/watched", ws=ws)
        else:
            log.warning("[helius-stream] skipping drop pass: "
                        "held-mints read failed, keeping %d current "
                        "subscription(s) until the next good derive",
                        len(current))
        if ws is not None:
            self._resubscribe_unconfirmed(ws)
        # The set was just re-derived (from wherever this was
        # called): _run's bounded pre-reconnect re-derive keys off
        # this stamp.
        self._last_derive_at = self._time()
        self._last_desired_count = len(desired)
        self._last_unaddable_count = len(
            desired - (set(self._subs) | set(self._pools)))

    def _resubscribe_unconfirmed(self, ws) -> None:
        """Re-send subscribes for desired mints that are neither
        confirmed nor awaiting confirmation — a subscribe the
        server rejected (or never answered) is retried on the live
        socket instead of waiting for the next reconnect. Called
        from the subscription refresh when a socket is live."""
        for mint in sorted(self._subs):
            if mint in self._mint_sub_id:
                continue
            if self._awaiting_confirmation(mint):
                continue
            try:
                self._send_subscribe(ws, mint)
                log.info("[helius-stream] re-subscribing unconfirmed "
                         "%s", mint)
            except Exception as exc:
                log.warning("[helius-stream] re-subscribe failed for "
                            "%s: %s", mint, exc)
        for mint in sorted(self._pools):
            confirmed = self._mint_vault_sub_id.get(mint, {})
            pool = self._pools[mint]
            for vault in (pool["base_vault"], pool["quote_vault"]):
                if vault in confirmed:
                    continue
                if any(kind[0] == "vault" and kind[2] == vault
                       for kind in self._pending_req.values()):
                    continue
                try:
                    self._send_subscribe_vault(ws, mint, vault)
                    log.info("[helius-stream] re-subscribing "
                             "unconfirmed vault %s (%s)", vault, mint)
                except Exception as exc:
                    log.warning("[helius-stream] vault re-subscribe "
                                "failed for %s: %s", mint, exc)

    def _find_pool(self, mint: str) -> dict | None:
        """Find a graduated mint's pool through Helius alone
        (see find_pool: PumpSwap first, then Raydium). None means
        "no data" for this coin — never a guessed pool."""
        if self._guard_blocks_rpc("pool lookup"):
            return None
        try:
            client = self._rpc_client()
        except Exception as exc:
            log.warning("[helius-stream] pool lookup failed for %s: "
                        "%s", mint, exc)
            return None
        return find_pool(client, mint)

    def _ensure_pool(self, mint: str, ws=None) -> bool:
        """Subscribe a graduated mint to its pool vaults.
        Returns True when the mint is now pool-subscribed."""
        if mint in self._pools:
            return True
        pool = self._find_pool(mint)
        if pool is None:
            return False
        self._pools[mint] = pool
        if ws is not None:
            try:
                self._send_subscribe_pool(ws, mint)
            except Exception as exc:
                log.warning("[helius-stream] pool subscribe failed "
                            "for %s: %s", mint, exc)
                self._pools.pop(mint, None)
                return False
        return True

    def _send_subscribe_vault(self, ws, mint: str, vault: str) -> None:
        """Subscribe to one pool-vault account."""
        req_id = self._next_req_id
        self._next_req_id += 1
        ws.send(json.dumps(
            {"jsonrpc": "2.0", "id": req_id,
             "method": "accountSubscribe",
             "params": [vault,
                        {"encoding": SUBSCRIBE_ENCODING,
                         "commitment": SUBSCRIBE_COMMITMENT}]}))
        self._pending_req[req_id] = ("vault", mint, vault)

    def _send_subscribe_pool(self, ws, mint: str) -> None:
        """Subscribe to a pool's base + quote vault accounts."""
        pool = self._pools[mint]
        for vault in (pool["base_vault"], pool["quote_vault"]):
            self._send_subscribe_vault(ws, mint, vault)

    def _drop_mint(self, mint: str, reason: str, ws=None) -> None:
        """Stop streaming a mint: unsubscribe when connected and
        forget it, so a later refresh can re-add it if it is held
        or watched again. Drops the curve subscription and the
        pool-vault subscriptions alike."""
        self._subs.pop(mint, None)
        self._last_slot.pop(mint, None)
        self._last_stale_refresh.pop(mint, None)
        self._last_seen_price_sol.pop(mint, None)
        # The pool-lookup backoff is deliberately NOT cleared
        # here: a rotating candidate that leaves and re-enters
        # the desired set must wait out its 300 s, not retry
        # its failed lookup at once (see _refresh_subscriptions,
        # which reaps expired entries for mints no longer
        # desired).
        sub_id = self._mint_sub_id.pop(mint, None)
        if sub_id is not None:
            self._sub_id.pop(sub_id, None)
        if ws is not None and sub_id is not None:
            req_id = self._next_req_id
            self._next_req_id += 1
            try:
                ws.send(json.dumps(
                    {"jsonrpc": "2.0", "id": req_id,
                     "method": "accountUnsubscribe",
                     "params": [sub_id]}))
            except Exception as exc:
                log.warning("[helius-stream] unsubscribe failed for "
                            "%s: %s", mint, exc)
        pool = self._pools.pop(mint, None)
        if pool is not None:
            vault_subs = self._mint_vault_sub_id.pop(mint, {})
            for vault in (pool["base_vault"], pool["quote_vault"]):
                self._vault_amounts.pop(vault, None)
                self._last_slot.pop(vault, None)
                vault_sub = vault_subs.pop(vault, None)
                if vault_sub is not None:
                    self._vault_sub_id.pop(vault_sub, None)
                    if ws is not None:
                        req_id = self._next_req_id
                        self._next_req_id += 1
                        try:
                            ws.send(json.dumps(
                                {"jsonrpc": "2.0", "id": req_id,
                                 "method": "accountUnsubscribe",
                                 "params": [vault_sub]}))
                        except Exception as exc:
                            log.warning(
                                "[helius-stream] vault unsubscribe "
                                "failed for %s: %s", mint, exc)
        log.info("[helius-stream] dropped %s (%s)", mint, reason)

    # --- connection ------------------------------------------------------
    def _send_subscribe(self, ws, mint: str) -> None:
        curve_addr = self._subs[mint]
        req_id = self._next_req_id
        self._next_req_id += 1
        ws.send(json.dumps(
            {"jsonrpc": "2.0", "id": req_id,
             "method": "accountSubscribe",
             "params": [curve_addr,
                        {"encoding": SUBSCRIBE_ENCODING,
                         "commitment": SUBSCRIBE_COMMITMENT}]}))
        self._pending_req[req_id] = ("curve", mint)

    def _send_slot_subscribe(self, ws) -> None:
        """Subscribe to slot notifications on the live socket —
        the liveness signal. Each slotNotification is a data
        frame, so it resets _last_message_at when the server is
        alive, separating "server alive, accounts quiet" from
        "server dead" (the 30s ping cannot do this:
        websocket-client swallows pongs). Helius's WSS serves
        subscriptions only, so slotSubscribe is used instead of
        a getSlot request, which Helius answers -32601 "Method
        not found" (Dec 9 stall). No params: slotSubscribe takes
        none."""
        req_id = self._next_req_id
        self._next_req_id += 1
        self._slot_sub_req_id = req_id
        ws.send(json.dumps(
            {"jsonrpc": "2.0", "id": req_id,
             "method": "slotSubscribe"}))

    def _desired_mints_summary(self) -> str:
        """Compact desired-mint list for the watchdog warning:
        first few mint prefixes plus how many more — counts alone
        cannot tell "quiet holdings" from "server silence"."""
        mints = sorted(set(self._subs) | set(self._pools))
        shown = [m[:8] for m in mints[:5]]
        if len(mints) > 5:
            shown.append("+%d more" % (len(mints) - 5))
        return ",".join(shown) if shown else "none"

    def _connect(self):
        url = self._wss_url()
        if url is None:
            raise RuntimeError("no Helius API key or unknown network")
        ws = self._ws_factory(url, timeout=WS_CONNECT_TIMEOUT)
        self._ws = ws
        self._pending_req = {}
        self._sub_id = {}
        self._mint_sub_id = {}
        self._vault_sub_id = {}
        self._mint_vault_sub_id = {}
        self._confirm_logged = False
        self._connection_healthy = False
        self._slot_sub_req_id = None
        self._slot_sub_id = None
        for mint in sorted(self._subs):
            self._send_subscribe(ws, mint)
        for mint in sorted(self._pools):
            self._send_subscribe_pool(ws, mint)
        # Liveness signal, once per connection (see
        # _send_slot_subscribe): sent even when there are no
        # account subscribes — a socket with nothing to watch
        # still needs a liveness signal, or a quiet empty socket
        # trips the watchdog every 45s and churns reconnects.
        self._send_slot_subscribe(ws)
        self._last_message_at = self._time()
        log.info("[helius-stream] connected (%d curve + %d pool "
                 "subscriptions)",
                 len(self._subs), len(self._pools))
        return ws

    def _backfill(self) -> None:
        """After (re)connect, refresh the streamed mints from
        direct chain reads so no mint is left showing a stale price
        as live while the stream catches up. Never kills the
        thread."""
        mints = sorted(set(self._subs) | set(self._pools))
        if not mints:
            return
        try:
            self._refresh_mints(mints, force=True)
        except Exception as exc:
            log.warning("[helius-stream] backfill failed: %s", exc)

    def _log_last_good_sol(self, mint: str, sol_price: float,
                           age: float, now: float) -> None:
        """Throttled warning (one per SOL_FALLBACK_LOG_INTERVAL)
        when a price converts at the last-known-good SOL rate:
        the feed's SOL tick is stale and the Jupiter fetch failed,
        so the conversion carries SOL's whole move since that
        tick. The label is the point — a stale rate must be
        visible in the logs, never silent."""
        last = self._last_sol_fallback_log.get("last-good", 0.0)
        if now - last < SOL_FALLBACK_LOG_INTERVAL:
            return
        self._last_sol_fallback_log["last-good"] = now
        log.warning("[helius-stream] converting %s at "
                    "last-known-good SOL rate $%.2f, %.0fs old "
                    "(feed SOL tick stale, Jupiter fetch failed)",
                    mint, sol_price, age)

    def _ingest_sol_price(self, mint: str, price_sol: float,
                          now: float) -> bool:
        """Convert a SOL-denominated price and ingest it. Returns
        True when a tick was ingested. The SOL rate is decoupled
        from the feed's SOL tick (see sol_rate_for_conversion): a
        fresh feed tick wins; else a direct Jupiter fetch; else
        the last-known-good tick, labeled stale in the logs. Only
        when no rate exists at all is the update skipped — and
        that skip is logged, never silent. Never guessed: a
        missing rate is no price, not a converted one."""
        rate = sol_rate_for_conversion(self._feed, now=now)
        if rate is None:
            log.warning("[helius-stream] skipping %s: no SOL rate "
                        "for conversion (feed SOL tick missing/"
                        "stale, Jupiter fetch failed, no "
                        "last-known-good)", mint)
            return False
        sol_price, source, age = rate
        if source == "last-good":
            self._log_last_good_sol(mint, sol_price, age, now)
        price_usd = price_sol * sol_price
        if not math.isfinite(price_usd) or price_usd <= 0:
            return False
        if self._feed.ingest(mint, price_usd, SOURCE, now=now):
            # Deliberately NOT stamping _last_account_data_at
            # here: this path is shared by notifications, the
            # backfill AND the stale refresh, and a re-read from
            # the chain is not stream data. Stamping it let the
            # stale refresh (every 30 s) hold the 60 s watchdog
            # open forever while the socket delivered nothing
            # (Dec 10). The clock is stamped at connect and in
            # _handle_account_notification instead — both are
            # websocket-only events.
            return True
        return False

    def _pool_price_sol(self, mint: str) -> float | None:
        """SOL per whole token from a graduated mint's pool vault
        balances, or None when either vault has not been seen yet
        or the balances are degenerate (see pool_price_sol)."""
        pool = self._pools.get(mint)
        if pool is None:
            return None
        return pool_price_sol(pool, self._vault_amounts)

    def _ingest_pool_price(self, mint: str, now: float) -> bool:
        """Ingest a graduated mint's current pool price. Returns
        True when a tick was ingested, False when the price cannot
        be computed yet (a vault not seen) — the coin stays
        unpriced rather than showing a partial price."""
        price_sol = self._pool_price_sol(mint)
        if price_sol is None:
            return False
        return self._ingest_sol_price(mint, price_sol, now)

    def _refresh_mints(self, mints, now: float | None = None,
                       force: bool = False) -> None:
        """Re-read the given subscribed mints straight from the
        chain (bonding curves via one batched read, pool vaults
        the same way) and ingest the current price. Used after
        (re)connect (backfill, force=True) and for mints whose
        feed tick is stale or missing (force=False, bounded to one
        re-read per mint per STALE_REFRESH_SECONDS). A quiet coin's
        reserves do not move, so the re-read carries the same price
        with a fresh timestamp — "no data" is brief, never stuck.
        Never kills the thread."""
        now = self._time() if now is None else now
        todo = []
        for mint in sorted(mints):
            if not force:
                last = self._last_stale_refresh.get(mint, 0.0)
                if now - last < STALE_REFRESH_SECONDS:
                    continue
                if self._feed.live_tick(mint, now=now) is not None:
                    continue  # fresh already — nothing to refresh
            todo.append(mint)
        if not todo:
            return
        for mint in todo:
            self._last_stale_refresh[mint] = now
        addrs: list = []
        addr_kind: dict = {}
        for mint in todo:
            if mint in self._subs:
                addr = self._subs[mint]
                addrs.append(addr)
                addr_kind[addr] = ("curve", mint)
            pool = self._pools.get(mint)
            if pool is not None:
                for vault in (pool["base_vault"],
                              pool["quote_vault"]):
                    addrs.append(vault)
                    addr_kind[vault] = ("vault", mint)
        if not addrs:
            return
        if self._guard_blocks_rpc("batched curve read"):
            return
        try:
            client = self._rpc_client()
            infos = client.get_multiple_accounts(addrs)
        except Exception as exc:
            log.warning("[helius-stream] stale refresh read failed: "
                        "%s", exc)
            return
        # Prices re-read on this pass, for chain-move detection
        # (see the note after the loop).
        new_prices: dict = {}
        for addr, info in infos.items():
            kind = addr_kind.get(addr)
            if info is None or kind is None:
                continue
            data = info.get("data") or b""
            if kind[0] == "curve":
                try:
                    curve = parse_bonding_curve(data)
                except ValueError:
                    continue
                if curve.get("complete"):
                    # Graduated between passes — move to the pool.
                    self._drop_mint(kind[1], "graduated",
                                    ws=self._ws)
                    if self._ensure_pool(kind[1], ws=self._ws):
                        log.info("[helius-stream] %s graduated — "
                                 "watching pool", kind[1])
                    continue
                price_sol = curve_spot_price_sol(curve)
                if price_sol is None:
                    continue
                new_prices[kind[1]] = price_sol
                self._ingest_sol_price(kind[1], price_sol, now)
            else:
                amount = _token_account_amount(data)
                if amount is None:
                    continue
                self._vault_amounts[addr] = amount
                price_sol = self._pool_price_sol(kind[1])
                if price_sol is not None:
                    # The last vault write wins: both vaults are
                    # processed before this loop ends, so the
                    # recorded price is post-both-updates.
                    new_prices[kind[1]] = price_sol
                self._ingest_pool_price(kind[1], now)
        # Chain-move detection (the watchdog's gate): a re-read
        # price that differs from the last re-read price proves
        # the market moved. Recorded only on non-force passes —
        # the backfill (force=True) sets the baseline, it is not
        # evidence of a move.
        for mint, price_sol in new_prices.items():
            prev = self._last_seen_price_sol.get(mint)
            self._last_seen_price_sol[mint] = price_sol
            if (not force and prev is not None
                    and abs(price_sol - prev) > max(
                        1e-18, abs(prev) * 1e-9)):
                self._last_chain_move_at = now

    def _refresh_stale_mints(self, now: float | None = None) -> None:
        """Re-read every subscribed mint whose feed tick is stale
        or missing (bounded per mint — see _refresh_mints). Called
        on the stream's periodic wake, so a removed price is
        replaced by a fresh tick as soon as one can be read. Never
        kills the thread."""
        now = self._time() if now is None else now
        mints = sorted(set(self._subs) | set(self._pools))
        if not mints:
            return
        try:
            self._refresh_mints(mints, now=now)
        except Exception as exc:
            log.warning("[helius-stream] stale refresh failed: %s",
                        exc)

    def _check_feed_watchdogs(self, now: float) -> None:
        """Feed-level watchdogs, checked on every recv-loop
        iteration (message or timeout): the 45s socket watchdog
        only proves the server is alive, these prove the FEED is
        alive. Raises ConnectionError when a non-empty
        subscription set has produced no account data for
        ACCOUNT_DATA_SILENCE_SECONDS AND the chain has moved
        since the last stream data — the stale refresh re-reads
        prices straight from the chain every ~30s, so a move it
        observes while the stream says nothing is a dead feed,
        not a quiet market. The chain-move gate matters because
        the refresh no longer stamps the data clock (Dec 10:
        stamping it let the refresh hold the watchdog open
        forever); without the gate a quiet market would
        reconnect every 60s for nothing. So _run reconnects,
        backfills and resubscribes instead of sitting
        subscribed-to-silence forever (Dec 9: 50 minutes, zero
        alarms; Dec 10: ~4 hours). Also fires the throttled
        empty-set alarm when nothing is subscribed at all. Must
        run on the message path too: slot notifications arrive
        ~every 400ms, so a socket that only notifies slots never
        takes the timeout branch."""
        if (self._subs or self._pools) and now - \
                self._last_account_data_at > \
                ACCOUNT_DATA_SILENCE_SECONDS and \
                self._last_chain_move_at > \
                self._last_account_data_at:
            raise ConnectionError(
                "no account data for %.0fs "
                "(%d/%d curve + %d/%d pool subscriptions "
                "confirmed; desired: %s; chain last moved "
                "%.0fs ago)"
                % (ACCOUNT_DATA_SILENCE_SECONDS,
                   self._confirmed_curve_count(),
                   len(self._subs),
                   self._confirmed_pool_count(),
                   len(self._pools),
                   self._desired_mints_summary(),
                   now - self._last_chain_move_at))
        self._maybe_alarm_empty_set(now)

    def _maybe_alarm_empty_set(self, now: float | None = None) -> bool:
        """Loud, throttled alarm when the stream has NO
        subscriptions at all while the last derive still wanted
        mints it could not add (no live curve, no discoverable
        pool). A socket with nothing subscribed is the Dec 9 dead
        state: slot notifications keep it "alive" forever, so
        without this alarm the feed is silent for hours and the
        only symptom is the 30 s "no live curve" retry. The alarm
        only logs — the 30 s refresh keeps retrying the derive,
        so a mint that becomes addable (pool appears, backoff
        expires) is picked up without a restart. Returns True
        when an alarm was logged."""
        if self._subs or self._pools:
            return False
        if not self._last_unaddable_count:
            return False
        now = self._time() if now is None else now
        if now - self._last_empty_set_alarm_at < \
                EMPTY_SET_ALARM_SECONDS:
            return False
        self._last_empty_set_alarm_at = now
        log.error("[helius-stream] no subscriptions: %d desired "
                  "mint(s) unpriceable (no live curve, no "
                  "discoverable pool) — the feed has no prices "
                  "until one becomes addable",
                  self._last_unaddable_count)
        return True

    def _guard_blocks_rpc(self, what: str) -> bool:
        """True when the Helius circuit is open and non-essential
        RPC (pool lookups, batched curve reads, curve checks)
        must pause: those reads go through the same exhausted
        quota and only keep it exhausted (2026-12-13 backup-read
        429s). Logged throttled — visible, not silent, not spam.
        Essential reads elsewhere are not gated here."""
        wait = self._guard.seconds_until_allow(now=self._time())
        if wait <= 0:
            return False
        now = self._time()
        if now - self._last_guard_log_at >= 300.0:
            self._last_guard_log_at = now
            log.warning("[helius-stream] %s paused: Helius "
                        "rate-limit circuit open, %.0fs of "
                        "cooldown left (prices stay stale-labeled "
                        "\u2014 no data, never stale-as-live)",
                        what, wait)
        return True

    def _run(self) -> None:
        backoff = RECONNECT_BASE_SECONDS
        while not self._stop.is_set():
            ws = None
            guard_delay = 0.0
            try:
                self._last_progress_at = self._time()
                # Circuit-breaker gate: while Helius is
                # rate-limiting us, reconnect attempts themselves
                # burn quota. Pause for the cooldown (in bounded
                # sleeps so stop stays responsive), then allow()
                # admits exactly one probe reconnect.
                wait = self._guard.seconds_until_allow(
                    now=self._time())
                if wait > 0:
                    if self._time() - self._last_guard_log_at \
                            >= 300.0:
                        self._last_guard_log_at = self._time()
                        log.warning(
                            "[helius-stream] reconnect paused: "
                            "Helius rate-limit circuit open, "
                            "%.0fs of cooldown left", wait)
                    self._sleep(min(wait, 30.0))
                    continue
                self._guard.allow(now=self._time())
                self._connect_attempt += 1
                log.info("[helius-stream] (re)connect attempt %d "
                         "(desired: %d curve + %d pool)",
                         self._connect_attempt, len(self._subs),
                         len(self._pools))
                if not self._subs and not self._pools:
                    # Nothing to stream yet: discover the set first
                    # (curve checks + pool lookups), then idle when
                    # there is still nothing to watch. The refresh
                    # happens ONLY here — once the set is known the
                    # loop connects first and lets the 30s refresh
                    # inside _recv_loop add new mints, so a
                    # degraded RPC can no longer wedge the
                    # reconnect between the watchdog firing and the
                    # next connect (the Dec 4 stall: warnings
                    # stopped at 08:18 with the feed dead until a
                    # manual restart, because the thread was stuck
                    # in pre-connect work the watchdog cannot see).
                    self._refresh_subscriptions()
                    if not self._subs and not self._pools:
                        # Nothing to stream: idle until the set changes.
                        # Loud about it (throttled) instead of
                        # idling silently: an empty subscription set
                        # with unpriceable desired mints is the
                        # Dec 9 dead state.
                        self._maybe_alarm_empty_set()
                        self._sleep(SUBSCRIPTION_REFRESH_SECONDS)
                        continue
                if self._time() - self._last_derive_at > 60.0:
                    # Bounded re-derive before reconnecting: the
                    # in-loop refresh covers a live-but-silent
                    # socket, but a socket that dies before its
                    # first refresh would otherwise never pick up
                    # mints that joined while it was down.
                    # Throttled to once a minute and curve-checking
                    # NEW mints only, so a degraded RPC cannot
                    # wedge the reconnect (every RPC here is
                    # bounded by the 10s client timeout).
                    self._refresh_subscriptions()
                ws = self._connect()
                self._last_progress_at = self._time()
                self._backfill()
                self._last_progress_at = self._time()
                # NOTE: backoff deliberately NOT reset here. A
                # socket that connects but never confirms its
                # subscriptions (429/quota) used to reset the
                # backoff every cycle and reconnect ~every 11s
                # forever (attempt 4696 on 2026-12-13). It resets
                # below, only after a healthy connection.
                self._recv_loop(ws)
            except Exception as exc:
                log.warning("[helius-stream] connection error: %s",
                            exc)
                if is_rate_limit_error(exc):
                    guard_delay = self._guard.record_rate_limited(
                        "Helius stream: %s" % (exc,))
                elif "subscriptions unconfirmed" in str(exc):
                    # Connected but subscribed to nothing is the
                    # 429/quota signature (Dec 11-13). Count it
                    # toward the circuit; the doubling reconnect
                    # backoff (no longer reset) spaces attempts
                    # until the circuit opens and pauses them.
                    self._guard.record_rate_limited(
                        "Helius subscriptions unconfirmed "
                        "(possible 429/quota): %s" % (exc,))
            finally:
                self._ws = None
                if ws is not None:
                    try:
                        ws.close()
                    except Exception:
                        pass
            if self._connection_healthy:
                backoff = RECONNECT_BASE_SECONDS
                self._connection_healthy = False
            if self._stop.is_set():
                break
            delay = backoff * (0.5 + random.random())
            if guard_delay > delay and \
                    self._guard.seconds_until_allow(
                        now=self._time()) <= 0:
                # Explicit 429 below the circuit threshold: honor
                # the guard's exponential/Retry-After delay. When
                # the circuit IS open, the gate at the top of the
                # loop waits out the cooldown instead of stacking
                # both waits.
                delay = guard_delay
            self._sleep(delay)
            backoff = min(backoff * 2, RECONNECT_MAX_SECONDS)

    def _recv_loop(self, ws) -> None:
        """Read messages until the socket dies, the watchdog fires,
        or the stream stops. A dead socket raises into _run, which
        reconnects with backoff."""
        try:
            ws.settimeout(WS_RECV_TIMEOUT)
        except Exception:
            pass
        now = self._time()
        # The confirm deadline runs from here — after the backfill,
        # so a slow backfill cannot trip it spuriously.
        self._connected_at = now
        # Account-data grace runs from connect: a fresh socket
        # gets the full silence window before the feed watchdog
        # can fire (the backfill usually stamps this sooner).
        self._last_account_data_at = now
        next_ping_at = now + HEARTBEAT_SECONDS
        next_refresh_at = now + SUBSCRIPTION_REFRESH_SECONDS
        while not self._stop.is_set():
            try:
                raw = ws.recv()
            except websocket.WebSocketTimeoutException:
                now = self._time()
                self._last_progress_at = now
                if now >= next_ping_at:
                    try:
                        ws.ping()
                    except Exception as exc:
                        raise ConnectionError(
                            "ping failed: %s" % exc)
                    next_ping_at = now + HEARTBEAT_SECONDS
                if self._pending_req and now - self._connected_at > \
                        SUBSCRIBE_CONFIRM_SECONDS:
                    # Connected but subscribed to nothing: the
                    # server never confirmed the subscribes
                    # (rejected, rate-limited, or silently
                    # dropped). Fail fast instead of waiting out
                    # the 45s watchdog on a dead subscription set.
                    raise ConnectionError(
                        "subscriptions unconfirmed after %.0fs "
                        "(%d pending, %d curve + %d pool confirmed)"
                        % (SUBSCRIBE_CONFIRM_SECONDS,
                           len(self._pending_req),
                           self._confirmed_curve_count(),
                           self._confirmed_pool_count()))
                if now >= next_refresh_at:
                    # BEFORE the watchdog: at 30s this refresh is
                    # guaranteed at least once per 45s watchdog
                    # cycle, so a mint that joins the watched set
                    # mid-stall gets subscribed on THIS socket
                    # instead of waiting for a reconnect that never
                    # adds it (Dec 6 stall: the 60s refresh sat
                    # below the watchdog raise and could never run
                    # while the socket was silent).
                    self._refresh_subscriptions(ws)
                    next_refresh_at = now + SUBSCRIPTION_REFRESH_SECONDS
                if now - self._last_message_at > \
                        WATCHDOG_SILENCE_SECONDS:
                    raise ConnectionError(
                        "no stream data for %.0fs "
                        "(%d/%d curve + %d/%d pool subscriptions "
                        "confirmed; desired: %s)"
                        % (WATCHDOG_SILENCE_SECONDS,
                           self._confirmed_curve_count(),
                           len(self._subs),
                           self._confirmed_pool_count(),
                           len(self._pools),
                           self._desired_mints_summary()))
                self._check_feed_watchdogs(now)
                continue
            except websocket.WebSocketConnectionClosedException as exc:
                raise ConnectionError("socket closed: %s" % exc)
            now = self._time()
            self._last_message_at = now
            self._last_progress_at = now
            if isinstance(raw, bytes):
                raw = raw.decode("utf-8", "replace")
            self._handle_message(raw, now=now)
            if now >= next_refresh_at:
                self._refresh_subscriptions(ws)
                next_refresh_at = now + SUBSCRIPTION_REFRESH_SECONDS
            # Feed watchdogs run on the message path too: slot
            # notifications arrive ~every 400ms, so a socket
            # that only notifies slots never takes the timeout
            # branch above — checking only there would leave the
            # exact Dec 9 dead state unwatched.
            self._check_feed_watchdogs(now)

    # --- messages ---------------------------------------------------------
    def _handle_message(self, raw, now: float | None = None) -> None:
        try:
            msg = json.loads(raw)
        except (TypeError, ValueError):
            log.warning("[helius-stream] unparseable message")
            return
        if not isinstance(msg, dict):
            return
        if msg.get("method") == "accountNotification":
            self._handle_account_notification(
                msg.get("params") or {}, now=now)
            return
        if msg.get("method") == "slotNotification":
            # Liveness signal (see _send_slot_subscribe): the
            # frame already reset the watchdog clock in
            # _recv_loop. The slot itself carries no price —
            # ignore it. Counted and summarised (throttled) so
            # the next silence is diagnosable: on Dec 10 the
            # logs carried zero slot lines for the whole
            # deployment, and the code never logged them, so
            # nobody could tell whether slots were flowing.
            self._slot_notification_count += 1
            params = msg.get("params") or {}
            result = params.get("result") or {}
            slot = result.get("slot")
            if isinstance(slot, int):
                self._last_slot_number = slot
            if now - self._last_slot_log_at >= \
                    SLOT_ACTIVITY_LOG_SECONDS:
                self._last_slot_log_at = now
                log.info("[helius-stream] slot notifications "
                         "flowing (last slot %s, %d since "
                         "connect)", self._last_slot_number,
                         self._slot_notification_count)
            return
        result = msg.get("result")
        if isinstance(result, int):
            if msg.get("id") == self._slot_sub_req_id:
                # Slot-subscription confirmation: the liveness
                # signal is live on this socket.
                self._slot_sub_id = result
                self._slot_sub_req_id = None
                log.info("[helius-stream] slot subscription "
                         "confirmed (%d)", result)
                return
            # Subscription confirmation: record which mint (and
            # which vault, for pool subscriptions) this id belongs
            # to.
            pending = self._pending_req.pop(msg.get("id"), None)
            if pending is None:
                return
            if pending[0] == "curve":
                mint = pending[1]
                self._sub_id[result] = mint
                self._mint_sub_id[mint] = result
                self._subscribe_errors.pop(mint, None)
            elif pending[0] == "vault":
                _kind, mint, vault = pending
                self._vault_sub_id[result] = (mint, vault)
                self._mint_vault_sub_id.setdefault(
                    mint, {})[vault] = result
                self._subscribe_errors.pop(mint, None)
            if not self._pending_req and not self._confirm_logged:
                # Every subscribe on this connection is confirmed:
                # the socket is actually subscribed, not just
                # connected. Without this line the logs cannot tell
                # "subscribed, quiet market" from "connected but
                # subscribed to nothing".
                self._confirm_logged = True
                self._connection_healthy = True
                self._guard.record_success()
                log.info("[helius-stream] subscriptions confirmed "
                         "(%d curve + %d pool)",
                         self._confirmed_curve_count(),
                         self._confirmed_pool_count())
            return
        if "error" in msg:
            err = msg.get("error")
            pending = self._pending_req.pop(msg.get("id"), None)
            if pending is not None:
                # A subscribe the server rejected: say which mint
                # and why. The mint stays desired but unconfirmed,
                # so the 30s refresh re-sends it (see
                # _resubscribe_unconfirmed) and the confirm
                # deadline fails the connection fast when nothing
                # confirms at all — instead of sitting silently
                # subscribed-to-nothing until the 45s watchdog.
                mint = pending[1]
                self._subscribe_errors[mint] = str(err)
                if is_rate_limit_error(err):
                    self._guard.record_rate_limited(
                        "Helius subscribe rejected: %s" % (err,))
                log.warning("[helius-stream] subscribe rejected for "
                            "%s: %s", mint, err)
            elif msg.get("id") == self._slot_sub_req_id:
                # The liveness slot subscription was rejected:
                # this socket has no liveness signal — the
                # watchdog will fire on silence and _run
                # reconnects (and re-sends the subscribe). Log it
                # distinctly, never as a bare error.
                self._slot_sub_req_id = None
                log.warning("[helius-stream] slot subscribe "
                            "rejected: %s", err)
            else:
                log.warning("[helius-stream] error message: %s", err)

    def _handle_account_notification(self, params: dict,
                                     now: float | None = None) -> bool:
        """One account update -> one validated price. Returns True
        when a tick was ingested. Every failure path returns False
        and leaves the last good price standing — never a guess,
        never a partial price."""
        now = self._time() if now is None else now
        sub = params.get("subscription")
        mint = self._sub_id.get(sub)
        if mint is not None:
            # Account data arrived for a known subscription: the
            # feed is alive, even if this notification does not
            # itself ingest (e.g. a graduation notice).
            self._last_account_data_at = now
            return self._handle_curve_notification(mint, params,
                                                   now=now)
        vault = self._vault_sub_id.get(sub)
        if vault is not None:
            self._last_account_data_at = now
            return self._handle_vault_notification(vault[0], vault[1],
                                                   params, now=now)
        return False

    def _handle_curve_notification(self, mint: str, params: dict,
                                   now: float) -> bool:
        """One bonding-curve account update -> one validated price."""
        result = params.get("result") or {}
        slot = (result.get("context") or {}).get("slot")
        if isinstance(slot, int):
            last_slot = self._last_slot.get(mint)
            if last_slot is not None and slot <= last_slot:
                # Replay or out-of-order delivery: the newer slot
                # already set the price — never rewind it.
                return False
            self._last_slot[mint] = slot
        value = result.get("value") or {}
        data = value.get("data") or []
        raw = data[0] if data else None
        if not isinstance(raw, str):
            return False
        try:
            account_bytes = base64.b64decode(raw, validate=True)
        except Exception:
            return False
        try:
            curve = parse_bonding_curve(account_bytes)
        except ValueError:
            return False
        if curve.get("complete"):
            # Graduated: the curve no longer prices the coin — move
            # to its pool. No pool found = no price
            # ("no data"), never a second-source number.
            self._drop_mint(mint, "graduated", ws=self._ws)
            if self._ensure_pool(mint, ws=self._ws):
                log.info("[helius-stream] %s graduated — watching "
                         "pool", mint)
            return False
        price_sol = curve_spot_price_sol(curve)
        if price_sol is None:
            return False
        return self._ingest_sol_price(mint, price_sol, now)

    def _handle_vault_notification(self, mint: str, vault: str,
                                   params: dict, now: float) -> bool:
        """One pool-vault update -> one validated price for
        a graduated mint. The price recomputes from BOTH vaults'
        last seen balances; a vault never seen yet means no price
        (never a partial price from one vault alone)."""
        result = params.get("result") or {}
        slot = (result.get("context") or {}).get("slot")
        if isinstance(slot, int):
            last_slot = self._last_slot.get(vault)
            if last_slot is not None and slot <= last_slot:
                return False
            self._last_slot[vault] = slot
        value = result.get("value") or {}
        data = value.get("data") or []
        raw = data[0] if data else None
        if not isinstance(raw, str):
            return False
        try:
            account_bytes = base64.b64decode(raw, validate=True)
        except Exception:
            return False
        amount = _token_account_amount(account_bytes)
        if amount is None:
            return False
        self._vault_amounts[vault] = amount
        return self._ingest_pool_price(mint, now)


def start_helius_stream(app):
    """Start the Helius stream for the app's live feed. Called
    from run.py only — create_app never starts threads, so tests
    never open sockets. Returns the HeliusStream, or None when
    streaming is off (no HELIUS_API_KEY): the app then has NO coin
    prices at all — pages show "no data" and the bot skips — until
    a key is set. That is the fail-closed single-source rule: no
    key, no second source to fall back to, never a stale number
    presented as live."""
    cfg = app.config["TRADINGBOT_CONFIG"]
    feed = app.config["LIVE_FEED"]
    stream = HeliusStream(feed, cfg)
    if not stream.enabled:
        log.warning("[helius-stream] HELIUS_API_KEY is not set — "
                    "live price streaming is OFF; the app has no "
                    "coin prices until a key is set (free Helius "
                    "account). Pages show 'no data' and the bot "
                    "skips — never a stale or second-source price.")
        return None
    stream.start()
    return stream
