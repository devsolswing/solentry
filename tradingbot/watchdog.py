"""Watchdog (stage 1): per-account data monitor + breaker.

James, 2026-11-25: "make the watchdog". One Watchdog per user
account — a clone for every user, never one global watcher. He is
hidden from user sight; the only place he appears is his bot ID,
unique to the user, in Settings for tech support (same pattern as
the signing bot's Support ID).

Stage 1 scope ONLY — watcher + breaker. He watches, he switches
silent OFF, he logs. He never pushes code, never restores code,
never writes trading logic, never improvises a fix, and never
turns silent back on (auto re-enable is stage 2, gated on
detection proving itself).

What he checks, every silent-loop pass, for each user with a
silent bot on:

1. Feed-wide staleness (BREAKER). Every held coin's feed tick
   older than WATCHDOG_STALE_SECONDS means the data is untrusted:
   the Helius stream is silent AND its chain backup has not
   refreshed a tick. Silent goes off. A short stall alone never
   trips him — see the threshold note below.
2. Feed-vs-chain disagreement (BREAKER, 2 confirmations). Each
   held coin's live feed price is double-checked against one
   batched on-chain curve/pool read (the same pull twin the
   stream uses). A disagreement wider than the price gate's own
   tolerance, on two straight evaluations, means the feed is
   diverging from the chain: silent goes off. One disagreement
   can be a trade landing between the feed tick and the chain
   read, so a single one only counts, never trips.
3. Holdings reconciliation (MONITORING ONLY). The app's recorded
   amounts for each held coin are compared with a fresh on-chain
   balance read. A mismatch is logged as a finding; it never
   trips the breaker and never changes a balance. Throttled to
   one check per user per WATCHDOG_HOLDINGS_CHECK_SECONDS.
4. Silent-bot errors (MONITORING ONLY). Evaluation failures in
   the activity log, keyed to each bot's ID. A bot failing 3+
   times in an hour gets a finding logged; errors never trip
   the breaker in stage 1.
5. Stream silence (MONITORING ONLY). The Helius stream quiet for
   longer than its own 45s watchdog is logged as a finding. It
   never trips the breaker on its own — the chain backup covers
   prices while the stream reconnects, so a dead stream with
   fresh chain-backed ticks is still trusted data.

Thresholds — all Remy defaults, awaiting James's call:
- WATCHDOG_STALE_SECONDS = 90: the app's own staleness bound is
  30s (STALE_AFTER_SECONDS; a decision price older than 30s is
  stale). The stream's silence watchdog fires at 45s and
  reconnects with backoff up to 60s, and the logs show 45s gaps
  about 29 times an hour — a 45s gap is normal. 90s is 3x the
  app bound: a feed stale for 90s has survived a full stream
  gap, a reconnect cycle, AND the chain stale-refresh without
  producing one fresh tick. That is not a gap, that is a dead
  feed.
- Disagreement tolerance = the price gate's
  two_source_tolerance_pct (5% default): the same bound the
  buy path already uses for feed-vs-chain agreement, not a new
  number.
- Disagreement confirmations = 2 straight evaluations.
- Breaker scope = ALL of the user's silent bots, real AND
  paper (builder default — James can narrow it to real-only;
  paper is fake money, but paper results the user relies on
  should not come from untrusted data either).
- Detection latency = one loop pass (the loop runs every
  ~30s): the check itself is O(1) once the condition exists,
  but a dead stream produces no ticks to trigger on, so the
  loop's cadence is the detector. The tick-driven fast-exit
  thread is NOT gated by Watchdog in stage 1: exits are the
  safety mechanism and fire on the feed tick itself — a dead
  feed produces no ticks, so no fast exit can fire on stale
  data.

Failure mode: a Watchdog failure never breaks the loop and
never stops a user's bots. If the watcher itself errors, the
evaluation is skipped, the failure is printed to stdout, and
the bots evaluate normally — the loop's own price gate still
refuses buys on stale prices. A broken watcher must not
invent a trip and must not halt trading.

Per-bot tracking: every evaluation records a snapshot of each
of the user's bots (bot ID, name, mode, silent flag, evaluation
failures in the last hour) in watchdog_state.bot_states, so
support can see what the Watchdog saw, keyed to bot ID.
"""

from __future__ import annotations

import json
import logging
import math
import sqlite3
import time
from datetime import datetime, timedelta, timezone

from .livefeed import STALE_AFTER_SECONDS
from .signing_bot import generate_support_id, is_valid_support_id
from .streaming import SOL_MAX_AGE_SECONDS, chain_price_usd_for_mints

log = logging.getLogger("tradingbot.watchdog")

# --- thresholds (Remy defaults — see module docstring) -------------------
# Feed-wide staleness trip: all held coins' ticks older than this.
WATCHDOG_STALE_SECONDS = 90.0
# Stream silence worth a monitoring note (the stream's own watchdog).
WATCHDOG_STREAM_SILENCE_SECONDS = 45.0
# Feed-vs-chain disagreement must persist this many straight
# evaluations before it trips.
WATCHDOG_DISAGREE_CONFIRMATIONS = 2
# Holdings reconciliation cadence per user (monitoring only).
WATCHDOG_HOLDINGS_CHECK_SECONDS = 600.0
# Bot-error window + count for a monitoring finding.
WATCHDOG_ERROR_WINDOW_SECONDS = 3600.0
WATCHDOG_ERROR_FINDING_COUNT = 3
# Holdings mismatch tolerance: relative difference above this, and
# above a dust floor, is a finding (not a trip).
WATCHDOG_HOLDINGS_REL_TOLERANCE = 0.01
WATCHDOG_HOLDINGS_DUST = 0.001

_MAX_ID_ATTEMPTS = 12


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _iso_minus_seconds(seconds: float) -> str:
    return (datetime.now(timezone.utc)
            - timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")


# --- identity: one Watchdog per account ----------------------------------
def get_watchdog(db, user_id: int) -> dict | None:
    row = db.execute(
        "SELECT user_id, watchdog_id, created_at FROM watchdogs "
        "WHERE user_id = ?", (user_id,)).fetchone()
    return dict(row) if row else None


def ensure_watchdog(db, user_id: int) -> dict:
    """Return the account's Watchdog, creating it (with a fresh
    8-digit ID) when it does not exist yet. Idempotent. The ID is
    unique across BOTH the signing bots and the Watchdogs, so a
    number quoted to tech support names exactly one bot."""
    existing = get_watchdog(db, user_id)
    if existing is not None:
        return existing
    for _ in range(_MAX_ID_ATTEMPTS):
        watchdog_id = generate_support_id()
        try:
            clash = db.execute(
                "SELECT 1 FROM signing_bots WHERE support_id = ? "
                "UNION ALL SELECT 1 FROM watchdogs "
                "WHERE watchdog_id = ?",
                (watchdog_id, watchdog_id)).fetchone()
            if clash is not None:
                continue
            db.execute(
                "INSERT INTO watchdogs (user_id, watchdog_id, "
                "created_at) VALUES (?, ?, datetime('now'))",
                (user_id, watchdog_id))
            db.commit()
        except sqlite3.IntegrityError:
            db.rollback()
            existing = get_watchdog(db, user_id)
            if existing is not None:
                return existing
            continue
        created = get_watchdog(db, user_id)
        if created is not None:
            return created
    raise RuntimeError("could not allocate a Watchdog ID")


def get_watchdog_id(db, user_id: int) -> str:
    """The account's Watchdog ID (8 digits), creating the Watchdog
    when it does not exist yet. Same ensure-on-read pattern as the
    signing bot's support ID."""
    return ensure_watchdog(db, user_id)["watchdog_id"]


# --- state ----------------------------------------------------------------
def _default_state(user_id: int) -> dict:
    return {"user_id": user_id, "status": "ok", "trip_reason": "",
            "tripped_at": None, "last_check_at": None,
            "consecutive_disagreements": 0,
            "last_holdings_check_at": None, "bot_states": {},
            "last_finding": ""}


def _load_state(db, user_id: int) -> dict:
    row = db.execute(
        "SELECT user_id, status, trip_reason, tripped_at, "
        "last_check_at, consecutive_disagreements, "
        "last_holdings_check_at, bot_states, last_finding "
        "FROM watchdog_state WHERE user_id = ?",
        (user_id,)).fetchone()
    if row is None:
        return _default_state(user_id)
    state = dict(row)
    try:
        state["bot_states"] = json.loads(state.get("bot_states") or "{}")
    except (TypeError, ValueError):
        state["bot_states"] = {}
    return state


def _save_state(db, state: dict) -> None:
    db.execute(
        "INSERT INTO watchdog_state (user_id, status, trip_reason, "
        "tripped_at, last_check_at, consecutive_disagreements, "
        "last_holdings_check_at, bot_states, last_finding) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(user_id) DO UPDATE SET status = excluded.status, "
        "trip_reason = excluded.trip_reason, "
        "tripped_at = excluded.tripped_at, "
        "last_check_at = excluded.last_check_at, "
        "consecutive_disagreements = "
        "excluded.consecutive_disagreements, "
        "last_holdings_check_at = excluded.last_holdings_check_at, "
        "bot_states = excluded.bot_states, "
        "last_finding = excluded.last_finding",
        (state["user_id"], state["status"], state["trip_reason"],
         state["tripped_at"], state["last_check_at"],
         state["consecutive_disagreements"],
         state["last_holdings_check_at"],
         json.dumps(state.get("bot_states") or {}),
         state["last_finding"]))
    db.commit()


# --- small helpers ---------------------------------------------------------
def _log_finding(db, user_id: int, detail: str) -> None:
    """One brief, professional activity row (kind 'watchdog').
    Account-level (mode '') so it shows in both modes' logs."""
    db.execute(
        "INSERT INTO activity (user_id, kind, detail, created_at, "
        "mode) VALUES (?, 'watchdog', ?, ?, '')",
        (user_id, detail, _now_iso()))
    db.commit()


def _held_mints(db, user_id: int) -> list:
    """Every mint the user holds, from every position table."""
    rows = db.execute(
        "SELECT DISTINCT coin_id FROM bot_positions WHERE user_id = ? "
        "UNION SELECT DISTINCT coin_id FROM real_holdings "
        "WHERE user_id = ? UNION SELECT DISTINCT coin_id FROM "
        "paper_holdings WHERE user_id = ?",
        (user_id, user_id, user_id)).fetchall()
    return [r[0] for r in rows if r and r[0]]


def _db_amounts(db, user_id: int) -> dict:
    """{mint: total whole-token amount} the app records for the
    user, summed across bot positions + manual real holdings +
    paper holdings."""
    out: dict = {}
    for table in ("bot_positions", "real_holdings", "paper_holdings"):
        for row in db.execute(
                f"SELECT coin_id, amount FROM {table} WHERE user_id = ?",
                (user_id,)).fetchall():
            try:
                amount = float(row["amount"])
            except (TypeError, ValueError):
                continue
            if row["coin_id"]:
                out[row["coin_id"]] = out.get(row["coin_id"], 0.0) + amount
    return out


def _user_bots(db, user_id: int) -> list:
    return [dict(r) for r in db.execute(
        "SELECT id, name, mode, silent FROM bots WHERE user_id = ? "
        "ORDER BY id", (user_id,)).fetchall()]


def _switch_silent_off(db, user_id: int) -> list:
    """Turn silent OFF for every bot of the user that has it on.
    Returns the bots that actually transitioned 1 -> 0, so the
    finding can name the count and a re-run stays quiet."""
    turning_off = db.execute(
        "SELECT id, name FROM bots WHERE user_id = ? AND silent = 1",
        (user_id,)).fetchall()
    if turning_off:
        db.execute(
            "UPDATE bots SET silent = 0, updated_at = ? "
            "WHERE user_id = ? AND silent = 1",
            (_now_iso(), user_id))
        db.commit()
    return [dict(r) for r in turning_off]


def _live_sol_price_usd(feed):
    """The live SOL price in USD from the feed's own SOL tick, or
    None. Same bound as the loop: a SOL tick up to
    SOL_MAX_AGE_SECONDS old (90s, the stream's own bound)."""
    if feed is None:
        return None
    try:
        age = feed.tick_age_seconds("SOL")
    except Exception:
        return None
    if age is None or age > SOL_MAX_AGE_SECONDS:
        return None
    try:
        tick = feed.snapshot(["SOL"]).get("SOL")
    except Exception:
        return None
    if tick is None:
        return None
    try:
        price = float(tick["price"])
    except (TypeError, ValueError):
        return None
    return price if price and price > 0 else None


def _evaluation_failures(db, user_id: int, bot_name: str,
                         since_iso: str) -> int:
    """Evaluation failures for one bot in the window, counted from
    the activity log. The loop logs failures as "Silent bot
    '<name>': evaluation failed ..."."""
    rows = db.execute(
        "SELECT detail FROM activity WHERE user_id = ? "
        "AND kind = 'silent_skip' AND created_at >= ?",
        (user_id, since_iso)).fetchall()
    needle = f"Silent bot '{bot_name}': evaluation failed"
    return sum(1 for r in rows if needle in (r["detail"] or ""))


# --- the evaluation ---------------------------------------------------------
def evaluate_watchdog(db, cfg, user_id: int, feed=None,
                      rpc_factory=None, stream=None, now=None,
                      chain_prices=None, chain_balances=None) -> dict:
    """One Watchdog pass for one user. Returns a result dict:
    {user_id, checked_at, tripped, reason, findings, status,
    bots_switched_off}.

    `chain_prices` ({mint: price_usd}) and `chain_balances`
    (([{mint, ui_amount}], ok, complete)) are test seams: when
    given, the batched on-chain reads are skipped and the supplied
    values are used. Never set them in production.

    Never raises: a watcher failure is printed to stdout and the
    result reports skipped=True, so the caller can let the bots
    evaluate normally."""
    now = time.time() if now is None else now
    result = {"user_id": user_id, "checked_at": now, "tripped": False,
              "reason": None, "findings": [], "status": "ok",
              "bots_switched_off": [], "skipped": False}
    try:
        return _evaluate(db, cfg, user_id, feed, rpc_factory, stream,
                         now, chain_prices, chain_balances, result)
    except Exception as exc:  # the watcher never breaks the loop
        print(f"[watchdog] evaluation failed for user {user_id}: "
              f"{exc}", flush=True)
        result["skipped"] = True
        return result


def _evaluate(db, cfg, user_id, feed, rpc_factory, stream, now,
              chain_prices, chain_balances, result) -> dict:
    state = _load_state(db, user_id)
    state["last_check_at"] = _now_iso()
    findings = result["findings"]
    held = _held_mints(db, user_id)
    bots = _user_bots(db, user_id)

    # --- per-bot tracking: state, errors, activity, keyed to bot ID ---
    since_iso = _iso_minus_seconds(WATCHDOG_ERROR_WINDOW_SECONDS)
    bot_states = {}
    for bot in bots:
        errors = _evaluation_failures(db, user_id, bot["name"],
                                      since_iso)
        bot_states[str(bot["id"])] = {
            "bot_id": bot["id"], "name": bot["name"],
            "mode": bot["mode"], "silent": int(bot["silent"]),
            "errors_last_hour": errors}
        if errors >= WATCHDOG_ERROR_FINDING_COUNT:
            findings.append(
                f"Bot '{bot['name']}' (ID {bot['id']}) failed "
                f"evaluation {errors}x in the last hour.")
    state["bot_states"] = bot_states

    # --- stream silence: monitoring only, never a trip -----------------
    if stream is not None:
        try:
            silence = stream.seconds_since_last_message(now)
        except Exception:
            silence = None
        if silence is not None and silence > \
                WATCHDOG_STREAM_SILENCE_SECONDS:
            findings.append(
                f"Helius stream silent {silence:.0f}s — chain backup "
                f"covering prices.")

    tripped = False
    reason = None

    # --- feed-wide staleness: breaker ----------------------------------
    # A tick older than the app's 30s bound is stale; the breaker
    # needs ALL held coins stale past 90s — one fresh tick proves
    # the feed is alive. No tick at all (fresh deploy, stream not
    # started) never trips: the loop already skips unpriced coins.
    if feed is not None and held and not tripped:
        ages = {}
        for mint in held:
            try:
                ages[mint] = feed.tick_age_seconds(mint, now)
            except Exception:
                ages[mint] = None
        existing = {m: a for m, a in ages.items() if a is not None}
        if existing and all(a > WATCHDOG_STALE_SECONDS
                            for a in existing.values()):
            oldest = max(existing.values())
            tripped = True
            reason = (f"feed stale {oldest:.0f}s for all held coins")

    # --- feed-vs-chain disagreement: breaker, 2 confirmations ---------
    if feed is not None and held and not tripped:
        tolerance = 5.0
        try:
            tolerance = float(
                getattr(cfg, "two_source_tolerance_pct", 5.0))
        except (TypeError, ValueError):
            tolerance = 5.0
        try:
            ticks = feed.snapshot(held, now)
        except Exception:
            ticks = {}
        fresh = []
        feed_prices = {}
        for mint in held:
            tick = (ticks or {}).get(mint)
            if tick is None or tick.get("stale"):
                continue
            try:
                price = float(tick["price"])
            except (TypeError, ValueError):
                continue
            if price and price > 0:
                fresh.append(mint)
                feed_prices[mint] = price
        if fresh:
            chained = None
            if chain_prices is not None:
                chained = dict(chain_prices)
            else:
                sol_price = _live_sol_price_usd(feed)
                if sol_price is not None and rpc_factory is not None:
                    try:
                        client = rpc_factory(cfg.rpc_url)
                        chained = chain_price_usd_for_mints(
                            client, fresh, sol_price) or {}
                    except Exception:
                        chained = None
            if chained:
                worst = None
                worst_diff = 0.0
                for mint in fresh:
                    chain_price = chained.get(mint)
                    if chain_price is None:
                        continue
                    try:
                        chain_price = float(chain_price)
                    except (TypeError, ValueError):
                        continue
                    if chain_price <= 0:
                        continue
                    diff = abs(feed_prices[mint] - chain_price) \
                        / chain_price * 100.0
                    if diff > tolerance and diff > worst_diff:
                        worst = mint
                        worst_diff = diff
                if worst is not None:
                    state["consecutive_disagreements"] += 1
                    if state["consecutive_disagreements"] >= \
                            WATCHDOG_DISAGREE_CONFIRMATIONS:
                        tripped = True
                        reason = (
                            f"feed price disagrees with the chain by "
                            f"{worst_diff:.1f}% on {worst} "
                            f"({state['consecutive_disagreements']} "
                            f"straight checks)")
                else:
                    state["consecutive_disagreements"] = 0

    # --- holdings reconciliation: monitoring only, throttled -----------
    last_holdings = state.get("last_holdings_check_at")
    holdings_due = True
    if last_holdings:
        try:
            last_ts = datetime.strptime(
                last_holdings, "%Y-%m-%dT%H:%M:%SZ").replace(
                    tzinfo=timezone.utc).timestamp()
            holdings_due = (now - last_ts) >= \
                WATCHDOG_HOLDINGS_CHECK_SECONDS
        except (TypeError, ValueError):
            holdings_due = True
    if holdings_due and held:
        balances = None
        ok = False
        complete = False
        if chain_balances is not None:
            balances, ok, complete = chain_balances
        else:
            wallet = db.execute(
                "SELECT pubkey FROM wallets WHERE user_id = ?",
                (user_id,)).fetchone()
            if wallet and wallet["pubkey"] and rpc_factory is not None:
                try:
                    from .home_holdings import \
                        fetch_chain_token_balances
                    client = rpc_factory(cfg.rpc_url)
                    balances, ok, complete = \
                        fetch_chain_token_balances(
                            client, wallet["pubkey"])
                except Exception:
                    balances, ok, complete = [], False, False
        # The check was attempted either way: throttle the next
        # one even when the chain did not answer, so an outage
        # does not hammer the RPC every loop pass.
        state["last_holdings_check_at"] = _now_iso()
        if ok and balances is not None:
            chain_amounts = {}
            for entry in balances:
                try:
                    chain_amounts[entry["mint"]] = float(
                        entry.get("ui_amount"))
                except (KeyError, TypeError, ValueError):
                    continue
            db_amounts = _db_amounts(db, user_id)
            for mint, db_amount in sorted(db_amounts.items()):
                if mint not in chain_amounts:
                    if complete:
                        findings.append(
                            f"Holdings mismatch: {mint} recorded in "
                            f"the app but 0 on-chain.")
                    continue
                chain_amount = chain_amounts[mint]
                diff = abs(db_amount - chain_amount)
                floor = max(WATCHDOG_HOLDINGS_DUST,
                            WATCHDOG_HOLDINGS_REL_TOLERANCE
                            * max(chain_amount, 0.0))
                if diff > floor:
                    findings.append(
                        f"Holdings mismatch: {mint} app "
                        f"{db_amount:.4g} vs chain "
                        f"{chain_amount:.4g}.")

    # --- apply the breaker ------------------------------------------------
    result["tripped"] = tripped
    result["reason"] = reason
    if tripped:
        switched = _switch_silent_off(db, user_id)
        result["bots_switched_off"] = switched
        if state["status"] != "tripped":
            state["tripped_at"] = _now_iso()
            count = len(switched)
            noun = "bot" if count == 1 else "bots"
            _log_finding(
                db, user_id,
                f"Watchdog: data untrusted — {reason}. {count} "
                f"{noun} switched off. Silent trading stays off "
                f"until data is trusted again.")
        state["status"] = "tripped"
        state["trip_reason"] = reason
    else:
        # Data is trusted again. The tripped state clears, but
        # stage 1 NEVER turns silent back on — the user
        # re-enables each bot. (Auto re-enable is stage 2.)
        state["status"] = "ok"
        state["trip_reason"] = ""
        # consecutive_disagreements is managed only by the
        # disagreement branch above: +1 on a disagreement, 0 when
        # fresh prices agree, unchanged when the check could not
        # run (no fresh ticks / no live SOL rate).
    # Monitoring findings are brief and professional, one row per
    # pass at most — and only when there is something to say.
    # The trip row above is the trip itself; these are the rest.
    monitoring = [f for f in findings]
    if monitoring and not tripped:
        state["last_finding"] = monitoring[0]
        _log_finding(db, user_id,
                     "Watchdog: " + "; ".join(monitoring))
    elif monitoring and tripped:
        state["last_finding"] = monitoring[0]
    result["status"] = state["status"]
    _save_state(db, state)
    return result
