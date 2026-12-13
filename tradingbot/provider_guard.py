"""Provider rate-limit guard: 429-aware backoff + circuit breaker
for the external price providers (Helius, Jupiter).

Why (2026-12-13 feed stall): Helius answered HTTP 429 "max usage
reached" from 2026-12-11 onward. The stream reconnected in a tight
loop (attempt counter at 4696), every reconnect + resubscribe +
backfill + pool lookup burned more quota, and the backup chain
read went through the same exhausted Helius quota — so the retry
storm itself kept the account at max usage and nothing could
recover. Jupiter's free tier then 429'd too, with no backoff: the
60s SOL cache retried every minute forever.

What this module does, per provider:
- Records rate-limit hits (HTTP 429, "max usage reached", and the
  JSON-RPC shapes of the same) and computes an exponential
  backoff delay with jitter and a hard cap, honoring Retry-After
  when the provider sends one (also capped).
- After a run of consecutive rate-limit hits the circuit opens:
  callers that check `allow()` pause non-essential traffic
  (stream reconnects, pool lookups, batched curve reads, Jupiter
  SOL polls) for a cooldown window. When the window ends, exactly
  ONE probe request is allowed through (half-open); success closes
  the circuit, another 429 re-opens it with a longer cooldown.
- Logs state transitions (opened / probe / closed) with the
  reason, throttled so a long outage cannot flood the logs every
  30s. No silent failures, no log storm.

What it deliberately does NOT do: block essential reads/writes in
the RPC client itself (balances, sends). Those fail over to the
fallback RPC; this guard records the 429 so the non-essential
traffic that burns quota backs off. And it cannot fix an
exhausted quota — only the account plan can. It stops the app
from making the exhaustion worse and lets it recover on its own
once quota returns.

One guard per provider name, process-wide, so the stream, the RPC
client and the Jupiter price fetch share one view of "Helius is
rate-limiting us" instead of each retrying on its own clock.
Thread-safe; clock and jitter are injectable for tests.
"""

from __future__ import annotations

import logging
import random
import threading
import time

log = logging.getLogger("tradingbot.provider_guard")

# Backoff shape (Remy defaults, James's call — see MANIFEST):
# first 429 waits ~5s, doubling to a 300s hard cap. Retry-After is
# honored up to the same cap (a provider asking for an hour does
# not park the feed for an hour without a probe).
BACKOFF_BASE_SECONDS = 5.0
BACKOFF_MAX_SECONDS = 300.0
# Consecutive 429s that open the circuit. One or two can be a
# burst; three in a row is a quota wall.
CIRCUIT_OPEN_THRESHOLD = 3
# Cooldown while open, doubling on each failed probe to the cap.
COOLDOWN_BASE_SECONDS = 120.0
COOLDOWN_MAX_SECONDS = 900.0
# Repeat transition/reason logs at most this often per guard.
LOG_INTERVAL_SECONDS = 300.0
# A half-open probe that reports neither success nor 429 within
# this long is presumed dead and a new probe may go.
PROBE_LEASE_SECONDS = 60.0

_RATE_LIMIT_MARKERS = (
    "429",
    "too many requests",
    "max usage reached",
    "rate limit",
    "rate-limit",
    "rate_limit",
    "quota exceeded",
    "quota_exceeded",
)


def is_rate_limit_error(exc_or_text) -> bool:
    """True when an exception or message is a provider rate-limit
    answer: HTTP 429 (status/code attribute or in the text),
    Helius's "max usage reached", or the usual rate-limit wording.
    Deliberately narrow — a generic RPC error is not a 429 and
    must not trip the breaker."""
    if exc_or_text is None:
        return False
    for attr in ("code", "status", "status_code"):
        if getattr(exc_or_text, attr, None) == 429:
            return True
    text = str(exc_or_text).lower()
    return any(marker in text for marker in _RATE_LIMIT_MARKERS)


def retry_after_seconds(headers) -> float | None:
    """Retry-After header as seconds, or None. Accepts a mapping
    or an email.message-like object (HTTPError.headers). Only the
    delta-seconds form is honored; an HTTP-date is ignored rather
    than parsed wrong."""
    if headers is None:
        return None
    value = None
    try:
        value = headers.get("Retry-After") \
            or headers.get("retry-after")
    except Exception:
        value = None
    if value is None:
        return None
    try:
        seconds = float(str(value).strip())
    except (TypeError, ValueError):
        return None
    return seconds if seconds >= 0 else None


class ProviderGuard:
    """Backoff + circuit breaker for one provider."""

    def __init__(self, name: str, time_fn=None, jitter_fn=None,
                 backoff_base: float = BACKOFF_BASE_SECONDS,
                 backoff_max: float = BACKOFF_MAX_SECONDS,
                 open_threshold: int = CIRCUIT_OPEN_THRESHOLD,
                 cooldown_base: float = COOLDOWN_BASE_SECONDS,
                 cooldown_max: float = COOLDOWN_MAX_SECONDS,
                 log_interval: float = LOG_INTERVAL_SECONDS):
        self.name = name
        self._time = time_fn or time.time
        self._jitter = jitter_fn or random.random
        self._backoff_base = float(backoff_base)
        self._backoff_max = float(backoff_max)
        self._open_threshold = max(1, int(open_threshold))
        self._cooldown_base = float(cooldown_base)
        self._cooldown_max = float(cooldown_max)
        self._log_interval = float(log_interval)
        self._lock = threading.Lock()
        self._consecutive_hits = 0
        self._open_until = 0.0
        self._cooldown = float(cooldown_base)
        self._probe_in_flight = False
        self._probe_started_at = 0.0
        self._last_reason = ""
        self._last_log_at = 0.0

    # --- state queries -------------------------------------------------
    def allow(self, now: float | None = None) -> bool:
        """May non-essential traffic to this provider proceed?
        Closed circuit: yes. Open circuit inside the cooldown: no.
        Cooldown elapsed: exactly one probe is allowed (half-open)
        until it reports success or another 429."""
        now = self._time() if now is None else now
        with self._lock:
            if now < self._open_until:
                return False
            if self._open_until > 0.0:
                # Cooldown elapsed: half-open, one probe only.
                if self._probe_in_flight and \
                        now - self._probe_started_at < \
                        PROBE_LEASE_SECONDS:
                    return False
                # A probe that never reported back (non-429
                # failure, caller died) must not wedge the
                # circuit half-open forever: its lease expires.
                self._probe_in_flight = True
                self._probe_started_at = now
                self._log_locked(
                    now, "cooldown over — allowing one probe "
                    "request to %s", self.name)
            return True

    def seconds_until_allow(self,
                            now: float | None = None) -> float:
        """Seconds until allow() may return True (0 when traffic
        may proceed now or a probe slot is free)."""
        now = self._time() if now is None else now
        with self._lock:
            return max(0.0, self._open_until - now)

    def status(self, now: float | None = None) -> dict:
        now = self._time() if now is None else now
        with self._lock:
            return {
                "provider": self.name,
                "consecutive_rate_limits": self._consecutive_hits,
                "circuit_open": now < self._open_until,
                "open_for_seconds": max(0.0,
                                        self._open_until - now),
                "probe_in_flight": self._probe_in_flight,
                "last_reason": self._last_reason,
            }

    # --- recording -----------------------------------------------------
    def record_rate_limited(self, reason: str = "",
                            retry_after: float | None = None,
                            now: float | None = None) -> float:
        """Record one 429 and return how long the caller should
        back off before retrying (exponential, jittered, capped;
        Retry-After honored up to the cap). Opens the circuit
        after `open_threshold` consecutive hits — or immediately
        when a half-open probe 429s again."""
        now = self._time() if now is None else now
        with self._lock:
            was_probe = self._probe_in_flight
            self._probe_in_flight = False
            self._consecutive_hits += 1
            self._last_reason = str(reason or "rate limited")[:200]
            delay = min(
                self._backoff_max,
                self._backoff_base
                * (2 ** (self._consecutive_hits - 1)))
            # Full jitter in [delay/2, delay]: retries from
            # several threads do not land in lockstep.
            delay = delay * (0.5 + 0.5 * self._jitter())
            if retry_after is not None:
                delay = max(delay, min(float(retry_after),
                                       self._backoff_max))
            if was_probe or self._consecutive_hits >= \
                    self._open_threshold:
                if was_probe:
                    self._cooldown = min(self._cooldown * 2,
                                         self._cooldown_max)
                self._open_until = now + max(self._cooldown, delay)
                self._log_locked(
                    now, "%s rate-limited (%s) — circuit OPEN, "
                    "pausing non-essential traffic %.0fs, then "
                    "one probe", self.name, self._last_reason,
                    self._open_until - now, force=True)
            else:
                self._log_locked(
                    now, "%s rate-limited (%s) — backoff %.0fs "
                    "(%d consecutive)", self.name,
                    self._last_reason, delay,
                    self._consecutive_hits)
            return delay

    def record_success(self, now: float | None = None) -> None:
        """A request to the provider succeeded: close the circuit
        and reset backoff/cooldown to their bases."""
        now = self._time() if now is None else now
        with self._lock:
            was_open = self._open_until > 0.0 \
                or self._consecutive_hits > 0
            self._consecutive_hits = 0
            self._open_until = 0.0
            self._cooldown = self._cooldown_base
            self._probe_in_flight = False
            if was_open:
                self._log_locked(
                    now, "%s answering again — circuit closed, "
                    "backoff reset", self.name, force=True)

    def _log_locked(self, now: float, fmt: str, *args,
                    force: bool = False) -> None:
        """Transition logs, throttled: state changes that matter
        (open/close) always log; repeats at most once per
        LOG_INTERVAL_SECONDS so a days-long outage is visible in
        the logs without flooding them."""
        if not force and now - self._last_log_at < \
                self._log_interval:
            return
        self._last_log_at = now
        log.warning("[provider-guard] " + fmt, *args)


_guards: dict = {}
_guards_lock = threading.Lock()


def get_guard(name: str) -> ProviderGuard:
    """The process-wide guard for a provider ("helius",
    "jupiter"). Shared so every caller backs off on one clock."""
    with _guards_lock:
        guard = _guards.get(name)
        if guard is None:
            guard = ProviderGuard(name)
            _guards[name] = guard
        return guard


def reset_guards() -> None:
    """Drop all guards (tests; a fresh process starts clean)."""
    with _guards_lock:
        _guards.clear()
