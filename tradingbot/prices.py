"""SOL price (unit of account ONLY) — pump.fun-only app.

The app trades pump.fun coins only. There is no major-coin price list
any more: no 36-coin COINS table, no Kraken feed, no CoinGecko
majors pricing, no baked snapshot. The one price this module still
provides is SOL in USD, because SOL is the base currency the app
values everything in (bonding-curve quotes, gas, balances) — never
a listed or buyable coin.

Source: Jupiter price v3, one mint (wrapped SOL), cached 60
seconds. Keyless on the lite host by default; when JUPITER_API_KEY
is set the keyed host (api.jup.ag) is used with the x-api-key
header for higher rate limits (2026-12-13: the free tier 429'd
and the SOL tick went stale). A fetch failure returns
None — the caller refuses plainly instead of converting at a guessed
rate. There is no fallback snapshot: the old baked CoinGecko
snapshot (2026-11-09) once served 4-day-old prices as if they were
live after a reload, and it is gone for good.

ONE SOL NUMBER (single-price source, 2026-11-25): Jupiter is the
only SOL source. The CoinGecko second source and the
Jupiter-vs-CoinGecko cross-check are gone — with one source there
is nothing to disagree with, and a disagreement between two SOL
prints was refusing real trades. Inside the app every price path
reads the live feed's SOL tick (fed by the same Jupiter price);
get_sol_price_usd() below is the same Jupiter fetch used only
where no feed exists (the price gate's last-resort fallback and
tests) — never a second live number beside the feed's tick.
"""

from __future__ import annotations

import json
import logging
import math
import os
import time
import urllib.error
import urllib.request

from .provider_guard import (get_guard, is_rate_limit_error,
                             retry_after_seconds)

log = logging.getLogger("tradingbot.prices")

SOL_MINT = "So11111111111111111111111111111111111111112"
JUPITER_PRICE_URL = "https://lite-api.jup.ag/price/v3?ids={}"
JUPITER_PRICE_KEYED_URL = "https://api.jup.ag/price/v3?ids={}"

_CACHE_TTL_SECONDS = 60
# "next_attempt_at": while the Jupiter circuit is open / backing
# off after a 429, fetches are skipped entirely and None is
# returned — stale stays labeled stale, never presented live, and
# the retry storm that keeps a free-tier key at max usage stops.
_cache: dict = {"at": 0.0, "price": None, "change_24h": None,
                "next_attempt_at": 0.0}


def _fetch_sol_price(timeout: float = 10) -> tuple[float | None, float | None]:
    """(SOL price in USD, 24h change %) from Jupiter price v3, or
    (None, None) when the feed does not answer. `timeout` bounds
    one fetch — the chain-read fallback passes 5s so a down
    Jupiter cannot stall a poll; other callers keep the 10s
    default."""
    key = (os.environ.get("JUPITER_API_KEY") or "").strip()
    url = (JUPITER_PRICE_KEYED_URL if key
           else JUPITER_PRICE_URL).format(SOL_MINT)
    headers = {"User-Agent": "trading-bot-app"}
    if key:
        headers["x-api-key"] = key
    guard = get_guard("jupiter")
    try:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if is_rate_limit_error(exc):
            delay = guard.record_rate_limited(
                "Jupiter price HTTP 429",
                retry_after=retry_after_seconds(exc.headers))
            _cache["next_attempt_at"] = time.time() + delay
            log.warning("[prices] Jupiter SOL price rate-limited "
                        "(HTTP 429); backing off %.0fs — SOL "
                        "tick stays stale-labeled, not guessed",
                        delay)
        return None, None
    except Exception:
        return None, None
    guard.record_success()
    # Jupiter price v3 returns a flat {mint: {...}} map — no "data"
    # wrapper (verified live 2026-11-16: {"So11...": {"usdPrice": ...}}).
    # Accept the wrapped shape too, so either response parses.
    entry = raw.get(SOL_MINT) or (raw.get("data") or {}).get(SOL_MINT) or {}
    try:
        price = float(entry.get("usdPrice"))
    except (TypeError, ValueError):
        return None, None
    if not math.isfinite(price) or price <= 0:
        return None, None
    try:
        change = float(entry.get("priceChange24h"))
        if not math.isfinite(change):
            change = None
    except (TypeError, ValueError):
        change = None
    return price, change


def clear_sol_price_cache() -> None:
    """Drop the cached SOL price so the next call re-fetches live.
    Used by the dashboard Refresh button."""
    _cache["at"] = 0.0
    _cache["price"] = None
    _cache["change_24h"] = None
    _cache["next_attempt_at"] = 0.0


def get_sol_price_usd(timeout: float = 10) -> float | None:
    """Current SOL price in USD from Jupiter, or None when the feed
    does not answer. Cached 60 seconds. Never guessed, never a
    snapshot. `timeout` bounds one fetch — the chain-read fallback
    passes 5s so a down Jupiter cannot stall a poll."""
    now = time.time()
    if _cache["price"] is not None \
            and now - _cache["at"] < _CACHE_TTL_SECONDS:
        return _cache["price"]
    if now < _cache.get("next_attempt_at", 0.0) \
            or not get_guard("jupiter").allow(now=now):
        # Backing off / circuit open after a 429: do not hammer
        # Jupiter. None, so callers label SOL stale ("no data")
        # instead of converting at a guessed or stale-as-live
        # rate. The guard allows one probe when cooldown ends.
        return None
    price, change = _fetch_sol_price(timeout=timeout)
    _cache["at"] = now
    _cache["price"] = price
    _cache["change_24h"] = change
    return price


def clear_price_cache() -> None:
    """Drop the cached price list so the next get_prices() call
    re-fetches live. Used by the dashboard Refresh button — the
    user asked for live numbers on demand, not up-to-60-second-old
    ones."""
    clear_sol_price_cache()


def get_prices() -> dict:
    """Return {prices, source, as_of} — the app's price list.

    Pump.fun only: the list has exactly one entry, SOL — the unit
    of account everything is valued in (bonding-curve quotes, gas,
    balances). There is no major-coin list any more, so there is
    nothing else to price here; pump.fun mints are priced by the
    trenches feed (DexScreener / bonding curve), never by this
    function. `source` is 'live' when Jupiter answered just now,
    'unavailable' when it did not — and then the SOL price is
    None, never a snapshot: the old baked CoinGecko snapshot
    (2026-11-09) once served 4-day-old prices as if they were
    live after a reload, and it is gone for good.
    """
    price = get_sol_price_usd()
    now = time.time()
    return {"prices": {"SOL": {"price": price,
                               "change_24h": _cache["change_24h"],
                               "change_1h": None}},
            "source": "live" if price is not None else "unavailable",
            "as_of": time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                   time.gmtime(now))}


def get_price(coin_id: str) -> tuple[float | None, str, str]:
    """(price, source, as_of) for one coin, or (None, source, as_of).
    Only SOL has a price here; anything else is (None, ...)."""
    data = get_prices()
    entry = data["prices"].get(coin_id)
    if entry is None:
        return None, data["source"], data["as_of"]
    return entry["price"], data["source"], data["as_of"]
