"""Per-bot trading rules: structured, validated, fail-closed.

A rule set is plain JSON stored on the bot row (bots.rules_json). The
silent loop only ever trades inside a bot's set limits — buy size %,
stop loss %, max open trades, balance — and those limits live ON THE
BOT, never in the rule set: any rule set that tries to carry a limit
field is rejected outright, so a rule can never widen a limit.

Rule sets come from two places: the in-app assistant's deterministic
parser (assistant.py) and built-in presets (TRENCHES_RULES below).
Both go through validate_ruleset() before anything is stored, and the
loop re-validates on every evaluation — an unparseable rule set means
NO trades, never a guess.

Schema (version 1):
    {
      "version": 1,
      "kind": "trenches" | "signals" | "scanner",
      "scan_sources": ["pump.fun", "pumpswap"],   # trenches/scanner only
      "scan_interval_seconds": 60,
      "buy": {"metric": "gain_5m_pct", "window_seconds": 300,
              "threshold_pct": 3.4, "pick": "strongest"},
      "sell_ladder": [{"pct_of_position": 10, "profit_pct": 3},
                      {"pct_of_position": 90, "profit_pct": 10}],
      "trailing_stop_pct": 7.0,
      "rug_sell": {"drop_pct": 15.0, "window_seconds": 60,
                   "drop_5m_pct": 25.0},
      "top10_rug": {"drop_pct": 10.0},
      "trending_ladder": [{"pct_of_position": 10, "profit_pct": 26}],
      "regime": {"volume_surge_x": 2.0, "require_buy_dominance": True,
                 "require_h1_gain": True},
      "max_new_positions_per_scan": 1,
    }

  * rug_sell is the fast-drop exit: sell ALL immediately when the
    price collapses — either a drop of drop_pct (default 15%) since
    the last recorded price mark, where the mark is at most
    window_seconds old (60 or 300), or a fall of drop_5m_pct
    (default 25%) in the feed's 5-minute change. It is checked
    FIRST in the position evaluation, before the stop loss, trailing
    stop and sell ladder, so it fires on the same scan that sees the
    collapse. It is PRICE-based: the feed (DexScreener) cannot see
    the token creator's wallet, so a dev selling shows up only as
    the price falling — the rule triggers on that fall, never on a
    faked "dev sold" signal.

  * kind "trenches": scan pump.fun / PumpSwap new tokens through the
    DexScreener feed (trenches.py). kind "signals": the bot's own coin
    list — pump.fun mint addresses, evaluated on the trenches feed's
    24h moves. kind "scanner": the
    ∆scanner∆ sniper — scan pump.fun / PumpSwap every 30 seconds for
    gainers, buy a coin gaining 5% in 3 minutes (strongest gainer
    wins), tracked from price marks the loop records itself
    (scanner.py), because the feed only provides 5-minute changes.
    Its sell_ladder is the SLOW-market ladder (25% at +5%, +10%,
    +25%, the rest at +50%) and trending_ladder is the
    TRENDING-market ladder (10% at +26%, +50%, +100%, +500%,
    +1000%, the rest at +10000%) — the regime (see below) picks
    which ladder a position follows on each scan. The 7% trailing
    stop from the peak stays as the runner's profit lock, and the
    stop loss (7% below the buy price, the bot's own limit) and the
    rug sell still fire regardless of cost — a bad coin is cut at a
    small loss. Its top10_rug watches the top 10 holders of every
    held coin through Solana RPC getTokenLargestAccounts: a 10%
    drop in their combined holdings from the peak since holding
    sells everything, proceeds in SOL.
  * regime (scanner only): what counts as a TRENDING market, judged
    from the DexScreener feed — the app has NO social-media feed.
    Trending needs the 5-minute volume at least volume_surge_x
    times the average 5-minute pace of the last hour, buys
    outnumbering sells in the last 5 minutes, and a positive
    1-hour change (each requirement can be switched off). Any
    missing data means SLOW — the slow ladder takes profits early
    rather than holding on a guess.
  * buy.metric must match buy.window_seconds: 60 -> gain_1m_pct
    (rex only, computed from recorded marks), 180 -> gain_3m_pct
    (scanner only, computed from recorded marks), 300 -> gain_5m_pct,
    3600 -> gain_1h_pct, 21600 -> gain_6h_pct, 86400 -> gain_24h_pct.
    Those are the windows the feeds actually provide, plus the
    1-minute and 3-minute windows the loop computes itself from
    its recorded price marks.
  * sell_ladder rungs are % of the ORIGINAL position amount, executed
    in order as profit rises; rung profit thresholds must strictly
    increase and the rung sizes must sum to <= 100. A scanner's
    sell_ladder is its slow-market ladder (up to 4 rungs) and
    trending_ladder its trending-market ladder (up to 6 rungs,
    profit targets up to +10000%); the loop tracks how much of the
    position is already sold and fires the next rung of whichever
    ladder the regime picks, so a regime flip mid-position never
    re-sells a slice or loses track.
  * trailing_stop_pct sells ALL when the price falls that far below
    the highest price since the position opened. The bot's own stop
    loss % is still enforced separately as a hard stop.
"""

from __future__ import annotations

import copy
import json

from .scanner import (BUY_FILTER_DEFAULT, BUY_FILTER_KEYS, REGIME_DEFAULT,
                      SLOW_LADDER, TRENDING_LADDER)

RULE_VERSION = 1
RULE_KINDS = ("trenches", "signals", "scanner", "gnat", "pit", "middy",
              "rex", "atom")
RULE_SOURCES = ("pump.fun", "pumpswap", "dexscreener")

# Windows the feeds provide, in seconds -> buy-metric name. The
# 1-minute window is Rex's own and the 3-minute window is the
# scanner's own: both are computed from price marks the loop
# records (scanner.py), not from the feed, which only provides
# 5-minute changes (DexScreener pairs carry m5/h1/h6/h24 — no
# 1-minute bucket exists anywhere in the feed).
WINDOW_METRICS = {
    60: "gain_1m_pct",
    180: "gain_3m_pct",
    300: "gain_5m_pct",
    3600: "gain_1h_pct",
    21600: "gain_6h_pct",
    86400: "gain_24h_pct",
}

# Fields that are limits and therefore live on the bot row, never in a
# rule set. Any rule set carrying one is rejected outright.
LIMIT_FIELDS = (
    "buy_size_pct", "max_open_trades", "stop_loss_pct", "balance_cap",
    "max_buy_usd", "buy_size_usd", "max_position_usd",
)

_TOP_LEVEL_KEYS = (
    "version", "kind", "scan_sources", "scan_interval_seconds", "buy",
    "sell_ladder", "trailing_stop_pct", "rug_sell", "top10_rug",
    "trending_ladder", "regime", "buy_filter",
    "max_new_positions_per_scan", "pit", "max_hold_seconds",
    "take_profit_pct",
)

# Rug-sell defaults (see the module docstring): sell everything on a
# 15% drop in about a minute, or a 25% fall in 5 minutes. The windows
# are the only ones the data supports: 60 seconds is one scan apart
# (the price-mark comparison) and 300 seconds is the feed's 5-minute
# change.
RUG_SELL_DEFAULT = {"drop_pct": 15.0, "window_seconds": 60,
                    "drop_5m_pct": 25.0}
RUG_SELL_KEYS = ("drop_pct", "window_seconds", "drop_5m_pct")
RUG_WINDOWS = (60, 300)

# Top-10 wallets rug sense (scanner and trenches — the memecoin
# kinds): sell everything when the top 10 holders' combined holdings
# drop this far from the peak since holding (default 10%, James's
# number); sell everything when their combined share of TOTAL token
# supply reaches concentration_pct (default 21%); sell
# slow_climb_sell_pct (default 50%) when that share keeps rising
# toward the concentration level over consecutive 15-second checks
# (the slow-climb early rug warning). The check runs every
# check_interval_seconds (default 15) per held coin.
TOP10_RUG_DEFAULT = {"drop_pct": 10.0, "concentration_pct": 21.0,
                     "slow_climb_sell_pct": 50.0,
                     "check_interval_seconds": 15.0}
TOP10_RUG_KEYS = ("drop_pct", "concentration_pct", "slow_climb_sell_pct",
                  "check_interval_seconds")

TRENCHES_CATEGORY = "Memecoin build"
TRENCHES_PRESET_NAME = "Trenches"

# James's spec, exactly: scan the trenches every minute; buy a coin
# gaining 3.4% in a 5-minute window (strongest gainer wins); sell 10%
# at +3% profit, the rest at +10%; sell all at 7% below the peak.
# Rug sell on by default: sell everything on a 15% drop in about a
# minute, or a 25% fall in 5 minutes — the fast-drop exit that gets
# out before a dev rug finishes. No market-cap filter: a trending
# coin qualifies at any market cap.
TRENCHES_RULES = {
    "version": 1,
    "kind": "trenches",
    "scan_sources": ["pump.fun", "pumpswap"],
    "scan_interval_seconds": 60,
    "buy": {"metric": "gain_5m_pct", "window_seconds": 300,
            "threshold_pct": 3.4, "pick": "strongest"},
    "sell_ladder": [{"pct_of_position": 10, "profit_pct": 3},
                    {"pct_of_position": 90, "profit_pct": 10}],
    "trailing_stop_pct": 7.0,
    "rug_sell": dict(RUG_SELL_DEFAULT),
    # Floor change 2026-12-08 (James: "lower it to $300"): the
    # 5-minute volume floor is $300 (was $1,000 via the shared
    # default) — more coins qualify. All six keys are stated:
    # validate_ruleset() fills any MISSING key from
    # BUY_FILTER_DEFAULT, so omitting min_volume_5m_usd would
    # silently reintroduce the $1,000 floor.
    "buy_filter": {"min_volume_5m_usd": 300.0,
                   "require_buy_dominance": True,
                   "min_signal_pct": 5.0,
                   "min_market_cap_usd": 0.0,
                   "max_market_cap_usd": 0.0,
                   # Turnover gate, 0.0 = off (Middy sets 0.01,
                   # 2026-11-26). The key is in every preset's
                   # filter so a preset validates to itself.
                   "min_turnover_ratio": 0.0},
    "max_new_positions_per_scan": 1,
}


def trenches_ruleset() -> dict:
    """A fresh copy of the Trenches preset."""
    return copy.deepcopy(TRENCHES_RULES)


# --- ∆scanner∆ sniper preset -------------------------------------------

SCANNER_CATEGORY = "scanner"
SCANNER_DISPLAY = "∆scanner∆"
SCANNER_PRESET_NAME = "Scanner"
SCANNER_SOURCES = ("pump.fun", "pumpswap")
SCANNER_INTERVAL_SECONDS = 30
SCANNER_BUY_GAIN_PCT = 5.0
SCANNER_BUY_WINDOW_SECONDS = 180
SCANNER_MAX_NEW_PER_SCAN = 1
SCANNER_TOP10_DROP_PCT = 10.0
# A scanner's profit ladders (James's spec): the slow-market ladder
# secures a profit early (25% at +5%, +10%, +25%, the rest at
# +50%); the trending-market ladder holds the runners (10% at
# +26%, +50%, +100%, +500%, +1000%, the rest at +10000% or on the
# trailing stop). The regime picks which ladder a position follows
# on each scan. The stop loss (7% below the buy price, the bot's
# own limit) and the rug sell still fire regardless of cost — a bad
# coin is cut at a small loss.
SCANNER_TRAILING_STOP_PCT = 7.0
REGIME_KEYS = ("volume_surge_x", "require_buy_dominance",
               "require_h1_gain")

# James's spec, exactly: buy any coin gaining 5% in 3 minutes; scan
# every 30 seconds for gainers and keep track of improving coins
# (the strongest 3-minute gainer wins); watch the top 10 wallets of
# every held coin closely and sell everything if their combined
# holdings drop 10% — the pump.fun sell pays out in SOL, so the
# proceeds stay in SOL. The 3-minute gain is computed from price
# marks the loop records itself (scanner.py) because the DexScreener
# feed only provides 5-minute changes. Profit: slow market — 25% at
# +5%, +10%, +25%, the rest at +50%; trending market — 10% at
# +26%, +50%, +100%, +500%, +1000%, the rest at +10000% or on the
# 7% trailing stop. A bad coin is cut at the 7% stop loss.
SCANNER_RULES = {
    "version": 1,
    "kind": "scanner",
    "scan_sources": list(SCANNER_SOURCES),
    "scan_interval_seconds": SCANNER_INTERVAL_SECONDS,
    "buy": {"metric": "gain_3m_pct",
            "window_seconds": SCANNER_BUY_WINDOW_SECONDS,
            "threshold_pct": SCANNER_BUY_GAIN_PCT,
            "pick": "strongest"},
    "sell_ladder": [dict(r) for r in SLOW_LADDER],
    "trailing_stop_pct": SCANNER_TRAILING_STOP_PCT,
    "rug_sell": dict(RUG_SELL_DEFAULT),
    "top10_rug": {"drop_pct": SCANNER_TOP10_DROP_PCT,
                  "concentration_pct": 21.0,
                  "slow_climb_sell_pct": 50.0,
                  "check_interval_seconds": 15.0},
    "trending_ladder": [dict(r) for r in TRENDING_LADDER],
    "regime": dict(REGIME_DEFAULT),
    # Tuning build 2026-11-15: the 5-minute volume floor is $5,000
    # (was $1,000) — thin coins are trash-filtered before any buy.
    # The default filter (BUY_FILTER_DEFAULT, $1,000) is untouched,
    # so the Trenches preset keeps its own floor.
    "buy_filter": {"min_volume_5m_usd": 5000.0,
                   "require_buy_dominance": True,
                   "min_signal_pct": SCANNER_BUY_GAIN_PCT,
                   "min_market_cap_usd": 0.0,
                   "max_market_cap_usd": 0.0,
                   # Turnover gate, 0.0 = off (Middy sets 0.01,
                   # 2026-11-26). The key is in every preset's
                   # filter so a preset validates to itself.
                   "min_turnover_ratio": 0.0},
    "max_new_positions_per_scan": SCANNER_MAX_NEW_PER_SCAN,
}


def scanner_ruleset() -> dict:
    """A fresh copy of the ∆scanner∆ preset."""
    return copy.deepcopy(SCANNER_RULES)


# --- Clyde preset ------------------------------------------------------

CLYDE_CATEGORY = "Clyde"
CLYDE_PRESET_NAME = "Clyde"
CLYDE_SCAN_INTERVAL_SECONDS = 30
CLYDE_BUY_THRESHOLD_PCT = 5.0
CLYDE_STOP_LOSS_PCT = 4.0
CLYDE_TOP10_CONCENTRATION_PCT = 12.0
CLYDE_MIN_MARKET_CAP = 45000.0
CLYDE_ZSCORE_STD = 2.5

# Clyde's spec, exactly as the owner gave it (2026-11-11): scan the
# pump.fun trenches every 30 seconds via DexScreener; hard minimum
# market cap $45,000 CAD before any capital deployment; the top ten
# holding wallets must command less than 12% of total circulating
# supply, instantly blacklisting any pool failing this; entry needs
# an exponential velocity shift in liquidity-pool injections plus a
# volume-weighted Z-score where buy pressure beats the trailing
# rolling average by at least 2.5 standard deviations; a hard 4%
# stop loss on every position; take profit 10% to 30% on standard
# baseline plays, 31% to 1000% on confirmed structural runners
# with extreme volume acceleration; systematically swap assets by
# evicting underperforming coins for higher-velocity trench runners,
# regardless of the position's current P&L.
#
# How each rule maps to the engine (kind "scanner" — the only kind
# with a 30-second scan and two profit ladders, baseline + runners):
#   * scan every 30s -> scan_interval_seconds 30.
#   * min market cap $45,000 CAD -> buy_filter min_market_cap_usd
#     45000. The engine's field is USD, so storing 45000 there is a
#     STRICTER bar than $45,000 CAD (about $33,000 USD) — a coin
#     under $45,000 CAD can never pass. The CAD origin is stated in
#     CLYDE_NOTES so the unit is never hidden.
#   * top-10 < 12% -> top10_rug concentration_pct 12.0: the engine
#     sells everything when a held coin's top-10 share reaches 12%,
#     and pre-screens the same bar before buying (tuning build
#     2026-11-15).
#   * 4% stop loss -> the bot row's stop_loss_pct (a limit, never in
#     the rule set) AND trailing_stop_pct 4.0.
#   * take profit baseline 10-30% -> sell_ladder (25% at +10%, 25%
#     at +20%, 50% at +30%); runners 31-1000% -> trending_ladder
#     (10% at +31%, +100%, +500%, 70% at +1000%).
#   * Z-score entry and velocity swap have NO engine field —
#     they are recorded in CLYDE_NOTES and shown on the preset
#     list, never pretended to be enforced. The engine's closest
#     available entry signal is the scanner's 5% gain in 3 minutes
#     (buy threshold 5.0, and the buy filter's min_signal_pct 5.0),
#     gated on the four-part momentum check and a second-scan
#     confirmation. The pre-buy top-10 blacklist IS enforced now
#     (tuning build 2026-11-15): the loop reads the top-10 share
#     through the mainnet RPC before buying and rejects any coin
#     at or over 12%, and rejects the buy outright when the RPC
#     cannot serve the mint.
CLYDE_RULES = {
    "version": 1,
    "kind": "scanner",
    "scan_sources": ["pump.fun", "pumpswap"],
    "scan_interval_seconds": CLYDE_SCAN_INTERVAL_SECONDS,
    "buy": {"metric": "gain_3m_pct",
            "window_seconds": SCANNER_BUY_WINDOW_SECONDS,
            "threshold_pct": CLYDE_BUY_THRESHOLD_PCT,
            "pick": "strongest"},
    "sell_ladder": [{"pct_of_position": 25, "profit_pct": 10},
                    {"pct_of_position": 25, "profit_pct": 20},
                    {"pct_of_position": 50, "profit_pct": 30}],
    "trailing_stop_pct": CLYDE_STOP_LOSS_PCT,
    "rug_sell": dict(RUG_SELL_DEFAULT),
    "top10_rug": {"drop_pct": 10.0,
                  "concentration_pct": CLYDE_TOP10_CONCENTRATION_PCT,
                  "slow_climb_sell_pct": 0.0,
                  "check_interval_seconds": 15.0},
    "trending_ladder": [{"pct_of_position": 10, "profit_pct": 31},
                        {"pct_of_position": 10, "profit_pct": 100},
                        {"pct_of_position": 10, "profit_pct": 500},
                        {"pct_of_position": 70, "profit_pct": 1000}],
    "regime": dict(REGIME_DEFAULT),
    # Tuning build 2026-11-15: the 5-minute volume floor is $5,000
    # (was $1,000) — thin coins are trash-filtered before any buy.
    "buy_filter": {"min_volume_5m_usd": 5000.0,
                   "require_buy_dominance": True,
                   "min_signal_pct": CLYDE_BUY_THRESHOLD_PCT,
                   "min_market_cap_usd": CLYDE_MIN_MARKET_CAP,
                   "max_market_cap_usd": 0.0,
                   "min_turnover_ratio": 0.0},
    "max_new_positions_per_scan": 1,
}


def clyde_ruleset() -> dict:
    """A fresh copy of the Clyde preset."""
    return copy.deepcopy(CLYDE_RULES)


# Rules Clyde states that the engine cannot enforce as written.
# Shown on the preset list, in plain words, next to the enforced
# rules — never dropped, never pretended to be enforced.
CLYDE_NOTES = [
    "Entry — Z-score: buy pressure must beat the trailing rolling "
    "average by at least 2.5 standard deviations (volume-weighted "
    "Z-score), with an exponential velocity shift in "
    "liquidity-pool injections. The engine has no Z-score field, "
    "so this is recorded here and the engine enforces the closest "
    "available signal instead: a coin gaining 5% in 3 minutes that "
    "also passes the four-part momentum gate (5-minute gain, "
    "rising volume, buyers outnumbering sellers, positive 1-hour "
    "trend) and confirms on a second scan.",
    "Market cap — $45,000 CAD minimum. The engine's market-cap "
    "field is in USD, so the preset stores $45,000 in that field — "
    "a stricter bar than $45,000 CAD, so a coin under $45,000 CAD "
    "can never pass.",
    "Top-10 — the top 10 wallets must hold less than 12% of "
    "supply. The engine enforces this twice: it pre-screens "
    "concentration before buying (a coin at or over 12% is never "
    "bought) and it sells everything when a held coin's top-10 "
    "share reaches 12%. A coin the RPC cannot serve is not bought "
    "at all — unverified is rejected, never guessed.",
    "Portfolio swap — evict underperforming coins for "
    "higher-velocity trench runners, regardless of the "
    "position's current P&L. The engine has no velocity-swap "
    "rule, so this is recorded here — the silent loop does not "
    "auto-swap positions. Underperformers exit only on the stop "
    "loss, trailing stop, rug sell, or the ladders.",
    "Runners — a position follows the runner ladder (31% to "
    "1000%) when the market regime is trending: 5-minute volume "
    "at least 2x the hourly pace, buys outnumbering sells, and a "
    "positive 1-hour change. That is the engine's closest proxy "
    "for 'extreme volume acceleration'.",
]


GNAT_CATEGORY = "Gnat"
GNAT_PRESET_NAME = "Gnat"
GNAT_SCAN_INTERVAL_SECONDS = 30
# James's spec values (2026-11-21) — REMY DEFAULTS awaiting his call.
# They are his suggested numbers, not verified rules: label them so
# everywhere they surface, and never present them as his final word.
GNAT_BUY_THRESHOLD_PCT = 5.0
GNAT_BUY_WINDOW_SECONDS = 180
GNAT_STOP_LOSS_PCT = 18.0
GNAT_BUY_SIZE_PCT = 18
# Fixed size: 0.25 SOL per trade (James's spec). The app's buy model
# is %-of-capital, so the loop converts 0.25 SOL at the live SOL
# price when it can, and falls back to GNAT_BUY_SIZE_PCT of the
# paper bankroll when no live SOL price exists (see silent_loop).
GNAT_BUY_SIZE_SOL = 0.25
GNAT_MAX_OPEN_TRADES = 3
# Curve band: buy only while the bonding curve is 12-65% filled.
GNAT_CURVE_MIN_PCT = 12.0
GNAT_CURVE_MAX_PCT = 65.0
# Buy-pressure gates (closest version — see GNAT_NOTES): the 5-minute
# DexScreener txn bucket stands in for the spec's 30-second window.
GNAT_MIN_BUYERS_5M = 15
GNAT_MIN_BUY_SELL_RATIO = 2.5
# Social links required at entry (spec left TRUE/FALSE open —
# default TRUE, James's call).
GNAT_REQUIRE_SOCIALS = True
# Take-profit tiers: Tier 1 +40% sell 35% (stop on the rest moves to
# breakeven +2%); Tier 2 +100% sell another 35% of the ORIGINAL
# position; the remaining 30% rides the trailing stop.
GNAT_TIER1_PROFIT_PCT = 40.0
GNAT_TIER1_SELL_PCT = 35.0
GNAT_BREAKEVEN_PLUS_PCT = 2.0
GNAT_TIER2_PROFIT_PCT = 100.0
GNAT_TIER2_SELL_PCT = 35.0
# Trailing stop on the moonbag: 18% while +100% to +250%, 12%
# above +250%.
GNAT_TRAIL_LOW_PCT = 18.0
GNAT_TRAIL_HIGH_PCT = 12.0
GNAT_TRAIL_TIGHTEN_AT_PCT = 250.0
# Momentum exhaustion (closest version): peak at least +25% and the
# 5-minute change at or below -5% exits the rest of the position.
GNAT_EXHAUST_MIN_PEAK_PCT = 25.0
GNAT_EXHAUST_DROP_5M_PCT = 5.0
# Time decay: not at least +15% within 90 seconds of entry → exit
# 100%.
GNAT_TIME_DECAY_SECONDS = 90
GNAT_TIME_DECAY_MIN_GAIN_PCT = 15.0
# Circuit breakers: halt all new entries for the rest of the day on
# 2.0 SOL of realized losses, or after 4 consecutive losing trades.
GNAT_MAX_DAILY_LOSS_SOL = 2.0
GNAT_MAX_CONSEC_LOSSES = 4

GNAT_RULES = {
    "version": 1,
    "kind": "gnat",
    "scan_sources": ["pump.fun", "pumpswap"],
    "scan_interval_seconds": GNAT_SCAN_INTERVAL_SECONDS,
    "buy": {"metric": "gain_3m_pct",
            "window_seconds": GNAT_BUY_WINDOW_SECONDS,
            "threshold_pct": GNAT_BUY_THRESHOLD_PCT,
            "pick": "strongest"},
    # TP tiers as a plain sell ladder: 35% at +40%, then 35% of the
    # ORIGINAL position at +100%. The loop sells ladder rungs as a
    # fraction of the original amount (not the remaining amount),
    # so these two rungs land exactly as specced; the remaining
    # 30% rides the trailing stop below.
    "sell_ladder": [{"pct_of_position": GNAT_TIER1_SELL_PCT,
                     "profit_pct": GNAT_TIER1_PROFIT_PCT},
                    {"pct_of_position": GNAT_TIER2_SELL_PCT,
                     "profit_pct": GNAT_TIER2_PROFIT_PCT}],
    "trailing_stop_pct": GNAT_TRAIL_LOW_PCT,
    "rug_sell": dict(RUG_SELL_DEFAULT),
    "top10_rug": {"drop_pct": 10.0,
                  "concentration_pct": 25.0,
                  "slow_climb_sell_pct": 0.0,
                  "check_interval_seconds": 15.0},
    "buy_filter": {"min_volume_5m_usd": 5000.0,
                   "require_buy_dominance": True,
                   "min_signal_pct": GNAT_BUY_THRESHOLD_PCT,
                   "min_market_cap_usd": 0.0,
                   "max_market_cap_usd": 0.0,
                   "min_turnover_ratio": 0.0},
    "max_new_positions_per_scan": 1,
}


def gnat_ruleset() -> dict:
    """A fresh copy of the Gnat preset."""
    return copy.deepcopy(GNAT_RULES)


# Rules Gnat states that the engine cannot enforce as written.
# Shown on the preset list, in plain words, next to the enforced
# rules — never dropped, never pretended to be enforced.
GNAT_NOTES = [
    "Entry — net SOL inflow: at least 5 SOL of net positive inflow "
    "across at least 15 unique buyers within 30 seconds. The app "
    "has no sub-5-minute flow data and no wallet identities, so "
    "the engine enforces the closest version instead: the coin "
    "must show at least $5,000 of 5-minute volume, at least 15 buy "
    "transactions in the 5-minute bucket, and a buy-to-sell "
    "transaction ratio of at least 2.5:1 — counts, not wallets, "
    "over 5 minutes, not 30 seconds.",
    "Entry — bonding curve: buy only while the curve is 12-65% "
    "filled, read straight from the on-chain bonding-curve "
    "account (virtual token reserves vs the 1,073,000,000,000,000 "
    "initial). A curve the RPC cannot read is never bought.",
    "Entry — metadata and socials: the coin must have a valid "
    "metadata URI (the on-chain Metaplex metadata account must "
    "carry a non-empty URI) and at least one published social or "
    "website link (counted from the DexScreener pair info). The "
    "app cannot check whether those links are live — presence "
    "only, never verified active. REQUIRE_SOCIALS defaults to "
    "TRUE; James decides whether it stays on.",
    "Anti-rug — creator: reject if the creator holds more than 5% "
    "or has a rapid-dump history. NOT ENFORCED — the app has no "
    "creator data source (no creator wallet, no launch history). "
    "Recorded here, never faked. The price-based rug sell and the "
    "top-10 watch are the live protection instead.",
    "Anti-rug — top-10: reject if the top 10 non-curve holders "
    "control more than 25%. ENFORCED twice: the pre-buy scam gate "
    "rejects a coin at or over 25% concentration, and the top-10 "
    "watch sells everything when a held coin's share reaches 25%.",
    "Momentum exhaustion: exit when the rolling 10-second net SOL "
    "flow flips negative by more than 4 SOL after being up at "
    "least +25%. The app has no 10-second flow data, so the "
    "engine enforces the closest version: when the peak is at "
    "least +25% and the 5-minute change is at or below -5%, the "
    "rest of the position exits in full.",
    "Emergency exits — creator sells any tokens, one sell removes "
    "more than 8% of the curve's virtual SOL, or buy velocity is "
    "zero for 20 seconds while in drawdown: NOT ENFORCED — the "
    "app has no wallet tracking and no per-second transaction "
    "stream. Covered by the price-based rug sell, the top-10 "
    "watch, the -18% hard stop and the 90-second time decay.",
    "Sizing: 0.25 SOL per trade. The app's buy model is "
    "%-of-capital, so the loop converts 0.25 SOL at the live SOL "
    "price when it can, and falls back to 18% of the paper "
    "bankroll when no live SOL price exists — the fallback is "
    "labelled in the log, never silent.",
    "Slippage stays at the app's 1% — the spec's 12%/20% is "
    "James's call, not built. Jito tips are not built (they cost "
    "SOL per trade) — also James's call.",
    "Stops are non-negotiable: the -18% hard stop, the breakeven "
    "+2% after +40%, the 18%/12% trailing tiers, the 90-second "
    "time decay and the circuit breakers are James's spec. The "
    "builderBot auto-tighten does NOT rewrite a Gnat bot's rules.",
]


PIT_CATEGORY = "Pit Sweeper"
PIT_PRESET_NAME = "Pit Sweeper"
PIT_PRESET_VERSION_INITIAL = "1.0"
# Pit Sweeper (James's spec, 2026-11-23) — real-money top-mover
# sniper, paper-first. The values below are the v1.0 defaults:
# the stop loss (4.9%), take profit (sell all at +12%), pullback
# (-2% in 5 min), flat-dead rule, 6.3% trigger, 0.05 SOL size and
# 0.20 SOL bankroll are JAMES'S numbers; the rest are REMY
# DEFAULTS awaiting his call (top-10 cap 12% copied from Clyde,
# daily-loss breaker ~$5 CAD in SOL, flat threshold ±0.5%).
# A pit bot's thresholds live in its versioned rules_json (the
# "pit" block below) — the shared brain publishes a new version
# when the rules change, and every Pit bot adopts it. The module
# constants are only the v1.0 defaults used to seed that first
# version; the loop reads the rules dict, never these constants.
PIT_SCAN_INTERVAL_SECONDS = 10
PIT_BUY_THRESHOLD_PCT = 6.3
PIT_BUY_WINDOW_SECONDS = 300
PIT_STOP_LOSS_PCT = 4.9
# The 4.9% stop is a TRIGGER, not a guaranteed fill: exits allow
# up to 5% slippage, so a triggered stop can realize around -9.9%
# before fees. Never promise "never lose more than the stop."
PIT_BUY_SIZE_PCT = 25
PIT_BUY_SIZE_SOL = 0.05
PIT_BANKROLL_SOL = 0.20
PIT_MAX_OPEN_TRADES = 1
PIT_CURVE_MIN_PCT = 15.0
PIT_CURVE_MAX_PCT = 65.0
PIT_MIN_BUY_SELL_RATIO = 2.0
PIT_BREAKEVEN_PLUS_PCT = 6.0
PIT_TAKE_PROFIT_PCT = 12.0
PIT_PULLBACK_PCT = 2.0
PIT_FLAT_PCT = 0.5
PIT_MAX_HOLD_SECONDS = 600
# Daily-loss breaker: ~$5 CAD in SOL at the Nov-23 SOL price
# (~$145 USD, ~$200 CAD → 0.025 SOL). Re-fix when SOL moves
# materially; there is no CAD price source in the app.
PIT_MAX_DAILY_LOSS_SOL = 0.025
PIT_MIN_TOP5_AVG_BUYS_5M = 10
PIT_MCAP_MIN_USD = 9000.0
PIT_MCAP_MAX_USD = 25000.0
PIT_TOP10_CONCENTRATION_PCT = 12.0
# Auto-widening (James's explicit order, 2026-11-23): after this
# many missed coins above the mcap cap, the shared brain raises
# the cap. The audit's safety bar (10+ missed, canary, 24h soak,
# human approval) is recorded in the build MANIFEST as a flagged
# risk he accepted — it is NOT what ships.
PIT_MISSED_COINS_TO_WIDEN = 2
# A missed coin counts as rugged (negative evidence, logged in the
# changelog) when its 5-minute change falls this far after the
# miss was recorded.
PIT_MISSED_RUG_DROP_PCT = 25.0

# Keys of the "pit" block in a pit rule set, with their allowed
# ranges. The block is the versioned home of every pit threshold
# (stop trigger, curve band, size) — never in the module constants
# above (those are v1.0 defaults only; the loop reads the block).
# NOTE: the stop is named "stop_trigger_pct", NOT "stop_loss_pct" —
# the validator rejects "stop_loss_pct" anywhere in a rule set
# because it is a bot limit (LIMIT_FIELDS), and the pit stop must
# be versionable. The bot row still carries stop_loss_pct 4.9 as
# its limit; the loop's pit exits read the versioned trigger.
# — a new shared-brain version is a new rules_json, so a version
# change actually changes behaviour (unlike Gnat, whose hard exits
# read module constants).
PIT_BLOCK_KEYS = (
    "buy_ratio_min", "curve_min_pct", "curve_max_pct",
    "stop_trigger_pct", "breakeven_trigger_pct", "pullback_pct",
    "flat_pct", "max_hold_seconds", "daily_loss_sol",
    "min_top5_avg_buys_5m", "buy_size_sol", "bankroll_sol",
)
PIT_BLOCK_RANGES = {
    "buy_ratio_min": (1.0, 10.0),
    "curve_min_pct": (0.0, 100.0),
    "curve_max_pct": (0.0, 100.0),
    "stop_trigger_pct": (0.1, 50.0),
    "breakeven_trigger_pct": (0.1, 100.0),
    "pullback_pct": (0.1, 90.0),
    "flat_pct": (0.1, 5.0),
    "max_hold_seconds": (60, 3600),
    "daily_loss_sol": (0.001, 10.0),
    "min_top5_avg_buys_5m": (0, 1000),
    "buy_size_sol": (0.001, 10.0),
    "bankroll_sol": (0.01, 100.0),
}

PIT_RULES = {
    "version": 1,
    "kind": "pit",
    "scan_sources": ["pump.fun", "pumpswap"],
    "scan_interval_seconds": PIT_SCAN_INTERVAL_SECONDS,
    "buy": {"metric": "gain_5m_pct",
            "window_seconds": PIT_BUY_WINDOW_SECONDS,
            "threshold_pct": PIT_BUY_THRESHOLD_PCT,
            "pick": "strongest"},
    # Take profit is a single sell-all rung: 100% of the position
    # at +12%. The loop sells ladder rungs as a fraction of the
    # ORIGINAL position, so this rung closes the position in full.
    "sell_ladder": [{"pct_of_position": 100.0,
                     "profit_pct": PIT_TAKE_PROFIT_PCT}],
    # No trailing stop on Pit: the +12% rung closes the trade.
    # The trailing value is kept (and must stay inside the
    # validator's range) only so the shared summary/validation
    # paths have a number; the pit exits never read it.
    "trailing_stop_pct": PIT_STOP_LOSS_PCT,
    "rug_sell": dict(RUG_SELL_DEFAULT),
    "top10_rug": {"drop_pct": 10.0,
                  "concentration_pct": PIT_TOP10_CONCENTRATION_PCT,
                  "slow_climb_sell_pct": 0.0,
                  "check_interval_seconds": 15.0},
    "buy_filter": {"min_volume_5m_usd": 0.0,
                   "require_buy_dominance": True,
                   "min_signal_pct": PIT_BUY_THRESHOLD_PCT,
                   "min_market_cap_usd": PIT_MCAP_MIN_USD,
                   "max_market_cap_usd": PIT_MCAP_MAX_USD,
                   "min_turnover_ratio": 0.0},
    "max_new_positions_per_scan": 1,
    "pit": {
        "buy_ratio_min": PIT_MIN_BUY_SELL_RATIO,
        "curve_min_pct": PIT_CURVE_MIN_PCT,
        "curve_max_pct": PIT_CURVE_MAX_PCT,
        "stop_trigger_pct": PIT_STOP_LOSS_PCT,
        "breakeven_trigger_pct": PIT_BREAKEVEN_PLUS_PCT,
        "pullback_pct": PIT_PULLBACK_PCT,
        "flat_pct": PIT_FLAT_PCT,
        "max_hold_seconds": PIT_MAX_HOLD_SECONDS,
        "daily_loss_sol": PIT_MAX_DAILY_LOSS_SOL,
        "min_top5_avg_buys_5m": PIT_MIN_TOP5_AVG_BUYS_5M,
        "buy_size_sol": PIT_BUY_SIZE_SOL,
        "bankroll_sol": PIT_BANKROLL_SOL,
    },
}


def pit_ruleset() -> dict:
    """A fresh copy of the Pit Sweeper preset (v1.0 rules)."""
    return copy.deepcopy(PIT_RULES)


# Rules Pit Sweeper states that the engine cannot enforce as
# written. Shown on the preset list, in plain words, next to the
# enforced rules — never dropped, never pretended to be enforced.
PIT_NOTES = [
    "Entry — top 5 watch list: the bot watches the 5 strongest "
    "5-minute gainers; a coin gaining 6.3% or more in 5 minutes "
    "goes straight to the top of the list. Re-ranking happens "
    "once per loop tick (10 seconds) — 'instantly' means on the "
    "next tick, not between ticks.",
    "Entry — real signal only: buys outnumber sells by at least "
    "2:1 in the 5-minute bucket, and the 5-minute volume is at "
    "least 2x the hourly pace (the volume confirmation). The "
    "feed gives 5-minute buckets, not real-time ticks — the "
    "signal is measured on the bucket, never guessed.",
    "Entry — market cap $9,000-$25,000. A coin above $25,000 "
    "that gains 6.3% in 5 minutes is a MISSED coin: it is "
    "logged, and after 2 missed coins the shared brain raises "
    "the cap so the next one is caught earlier. That is James's "
    "explicit order — a widening change goes to every Pit bot "
    "at once, in real time. The audit's safety bar (10+ missed, "
    "canary user, 24-hour soak, human approval) is recorded in "
    "the build MANIFEST as a flagged risk he accepted.",
    "Entry — bonding curve 15-65% filled, read straight from "
    "the on-chain bonding-curve account. A curve the RPC cannot "
    "read is never bought.",
    "Entry — busy market only: the top 5 movers must average at "
    "least 10 buy transactions in 5 minutes, or the bot sits "
    "out. That buy-count proxy is the whole slow-time gate — "
    "the app has no Solana congestion feed and no time-of-day "
    "rug statistics, so 'slow blockchain times' and 'peak rug "
    "times' are NOT enforced as written.",
    "Exits — stop loss 4.9% in any time period, breakeven stop "
    "once the coin is up 6% (the stop moves to the entry price "
    "so a winner cannot turn into a loser), sell ALL at +12% "
    "gain immediately, sell ALL on a 2% or more decline in "
    "5 minutes, close the position when the price goes flat "
    "(under 0.5% movement in 5 minutes — the coin is dead), "
    "and close any trade that has not hit +12% or the stop "
    "within 10 minutes. The 4.9% stop is a TRIGGER, not a "
    "guaranteed fill — exits allow up to 5% slippage, so a "
    "triggered stop can realize around -9.9% before fees.",
    "Scan — 10 seconds is the live loop floor; James asked for a "
    "5-second scan, which the loop cannot do. NOT enforced as "
    "written — the closest version is the 10-second cadence.",
    "Resistance / dead — closest version: the watch list scrap and "
    "the pullback/flat exits run on the feed's 5-minute bucket, not "
    "on live ticks (the fast-exit thread adds a tick-level pullback "
    "against the last loop mark). A coin is scrapped after 2 "
    "consecutive resistance votes, never on one tick.",
    "Sizing — 0.05 SOL per trade, from a 0.20 SOL bankroll cap "
    "(25%). The loop never sizes from the whole wallet balance. "
    "Paper trades convert 0.05 SOL at the live SOL price, "
    "falling back to 25% of the paper bankroll with no live "
    "price — the fallback is labelled in the log, never silent.",
    "Daily-loss breaker — down 0.025 SOL in a day (about $5 "
    "CAD at the Nov-23 SOL price) stops new buys until "
    "tomorrow. Exits still run. With no live SOL price the "
    "breaker cannot be evaluated and does NOT trip — the loss "
    "is still logged, never hidden.",
    "Fuel — every confirmed real trade costs 1 trade credit "
    "from a $GATE package bought in the app (1M $GATE = 100 "
    "trades, 5M = 550, 10M = 1450). $GATE bought outside the "
    "app can never be fuel. A Pit bot trades real ONLY while "
    "its owner holds package credits — a bot with no fuel is "
    "blocked from real buys with a plain message, never "
    "silently free.",
    "Versions — the bot's name tag shows its version, starting "
    "at v1.0, then v1.1, v1.2, and so on after every update. "
    "Every change is logged with a number in the preset "
    "changelog, in order, so any change can be pinpointed — and "
    "any whole update can be scrapped to downgrade to a previous "
    "version. Win rate and P&L are tracked per version, so v1.1 "
    "can be compared against v1.0 on real results.",
    "Anti-rug — top-10: reject if the top 10 non-curve holders "
    "control 12% or more. ENFORCED twice: the pre-buy scam gate "
    "rejects a coin at or over 12% concentration, and the top-10 "
    "watch sells everything when a held coin's share reaches "
    "12%. The rug sell (sell everything on a 15% drop in about "
    "a minute, or 25% in 5 minutes) runs first on every price "
    "update.",
    "Advanced top-trader tactics and 'which coin will make a "
    "quick buck': NOT ENFORCED — the engine can only rank by "
    "measured signals, never predict. Recorded here, never "
    "faked.",
]


MIDDY_CATEGORY = "Middy"
MIDDY_PRESET_NAME = "Middy"
# Middy (James's spec, 2026-11-24, retuned 2026-11-25, filters
# retuned 2026-11-26) — the mid-exposure preset, paper-first.
# His numbers: buys just beat sells (any positive edge),
# turnover (5-minute volume / market cap) at least 0.01, only
# coins under 10 minutes old and under 75% of the bonding
# curve, buy 20% of balance per trade, max 2 coins open, take
# profit sells ALL — small TP at +17% on coins Middy is done
# with; higher window 25%-37% only while buys beat sells — at
# 37% secure the profit immediately and move on), trailing stop
# -8% from the peak, HARD stop 5.5% from entry, slow coins out
# after 120 seconds, daily-loss breaker 20% of the starting
# balance, 5-minute re-buy cooldown after a losing close, and
# NO BLIND TRADES — every entry confirms on a second scan first.
# Paper first: the preset creates a paper bot, silent off, and the
# $20 of real money James set aside stays put until paper results
# verify actual profit (his order, 2026-11-24 ~11:34 MST).
MIDDY_SCAN_INTERVAL_SECONDS = 10
# Buys just beat sells — any positive edge (James, 2026-11-25
# ~21:07 MST, "Buys just beat sells"). The old 1.35x bar is gone:
# a tie (buys == sells) does NOT beat sells and fails closed.
MIDDY_BUY_DOMINANCE_RATIO = 1.0
# The coin must actually be moving: a 1% 5-minute gain floor.
# REMY DEFAULT — James gave no gain threshold; the momentum gate
# also requires a positive 5-minute gain.
MIDDY_MIN_GAIN_5M_PCT = 1.0
# Turnover gate (James, 2026-11-26 ~13:24 MST, "The new filters"):
# 5-minute volume / current market cap must clear M >= 0.01.
# REPLACES the old flat floors — min volume $250 CAD over 7
# minutes (enforced as $175 USD on the 5-minute bucket) and min
# mcap $17,000 CAD (enforced as $12,000 USD). Both floors are
# GONE: a small coin with real flow now passes where the floors
# blocked it, and a big coin with thin flow now fails where the
# floors passed it. 0.01 is a REMY DEFAULT awaiting James's call:
# at his old floors the boundary was ~0.015 ($175 / $12,000), so
# 0.01 is slightly looser than the old pair. The volume and mcap
# figures are the same ones the old floors used (the feed's
# 5-minute volume bucket and market cap) — only the comparison
# changed, from two absolute floors to one ratio.
MIDDY_MIN_TURNOVER_RATIO = 0.01
# Lifecycle window (James, 2026-11-26, "The new filters"): only
# coins under 10 minutes old AND under 75% bonding-curve
# completion. Age is the pair's creation time from the scan feed
# (DexScreener pairCreatedAt); the curve read is the same
# on-chain read Gnat's curve band uses.
MIDDY_MAX_AGE_MINUTES = 10
MIDDY_CURVE_MAX_PCT = 75.0
MIDDY_BUY_SIZE_PCT = 20
MIDDY_MAX_OPEN_TRADES = 2
MIDDY_STOP_LOSS_PCT = 5.5
MIDDY_TRAILING_STOP_PCT = 8.0
# Two-tier take profit, mid level is the HARD CEILING (James,
# 2026-11-24 ~12:35): a small take profit on coins Middy is done
# with, and a mid level to secure MORE profit — never hold past
# the mid level, no exceptions, no chasing higher. Rationale, his
# words: going higher exposes Middy to rugs and to others securing
# their profit. The percentages are JAMES'S NUMBERS: small is
# +17% (retuned 2026-11-25 ~21:10 MST from +5% — "Sell all at
# 17% profit"), the higher window is 25% to no more than 37%,
# and at 37% the profit is secured immediately and Middy moves
# on. The earlier higher holds (+26-55% momentum hold, past-+55%
# "bitcoin Jr." hold) are REMOVED — superseded by this ceiling.
# (Remy's earlier +10%/+25% proposal is superseded by James's
# numbers.)
MIDDY_TP_SMALL_PCT = 17.0
MIDDY_TP_MID_PCT = 25.0
MIDDY_TP_CEILING_PCT = 37.0
# Mid-level hold test: hold for the mid level ONLY while buys
# beat sells — any positive edge (James, 2026-11-25 ~21:08 MST,
# "Both", and ~21:09 MST, "That one too"). The old 75/25 (3:1)
# ratio is gone AND the still-gaining condition is REMOVED
# entirely — the hold test is buys > sells only. The 2026-11-24
# numbers (75/25 + still gaining) are superseded by these.
MIDDY_MID_HOLD_BUY_RATIO = 1.0
# Slow coins: 120 seconds of slowness sells all. "Slow" is a flat
# coin — the 5-minute change within +/-0.5%, the same flat band
# as Pit. REMY DEFAULT for the band; James gave the 120 seconds.
MIDDY_SLOW_SECONDS = 120
MIDDY_SLOW_FLAT_PCT = 0.5
# Daily-loss breaker: 20% of the starting balance (the day-start
# capital — the user's total balance at the start of the UTC day).
MIDDY_DAILY_LOSS_BREAKER_PCT = 20.0
# Re-buy cooldown after a losing close on the same coin.
MIDDY_COOLDOWN_SECONDS = 300
# Buy pace: at most 6 coins bought in any rolling 60 minutes —
# JAMES'S EXACT NUMBER (2026-11-24 ~12:22 MST, superseding the
# 3/hour builder default): "Too many trades in a short period is
# bad design let's say 6 coins per hr only". The bot does NOT
# have to hold all six — the cap is on BUYS per hour, and the
# maximum held at once is 2 (MIDDY_MAX_OPEN_TRADES). A cap,
# never a quota: nothing is ever bought to fill it. Rationale,
# his words: "If we slow down the amount of trades per hr it
# will reduce loss in theory" + "If we slow down it will give
# more room for rewards."
MIDDY_MAX_BUYS_PER_HOUR = 6
# Buy minimum: at least 1 coin bought per hour — JAMES'S NUMBER,
# CONFIRMED 2026-11-24 ~12:43 MST ("Keep the 1-an-hour minimum").
# A TARGET, never a quota: it is met only from coins that pass
# the safety gates and entry confirmation — NO BLIND TRADES is
# still the hard rule, so a buy is never forced to meet it. When
# nothing qualified in an hour, the miss is LOGGED (once an
# hour, in the silent loop), never forced.
MIDDY_MIN_BUYS_PER_HOUR = 1
# Top-10 concentration cap: the engine's standard default (same as
# Scanner, 21%). REMY DEFAULT — James gave no number for Middy.
MIDDY_TOP10_CONCENTRATION_PCT = 21.0
MIDDY_MAX_NEW_PER_SCAN = 1

MIDDY_RULES = {
    "version": 1,
    "kind": "middy",
    "scan_sources": ["pump.fun", "pumpswap"],
    "scan_interval_seconds": MIDDY_SCAN_INTERVAL_SECONDS,
    "buy": {"metric": "gain_5m_pct",
            "window_seconds": 300,
            "threshold_pct": MIDDY_MIN_GAIN_5M_PCT,
            "pick": "strongest"},
    # Take profit is momentum-gated (the custom exit in the loop),
    # NOT the ladder: at +10% or more the position sells ALL unless
    # the momentum test holds it. The single rung below is the
    # validator's required backstop — it only fires at +1000%,
    # long after the take-profit / slow / stop exits have closed
    # any real position.
    "sell_ladder": [{"pct_of_position": 100.0, "profit_pct": 1000.0}],
    "trailing_stop_pct": MIDDY_TRAILING_STOP_PCT,
    "rug_sell": dict(RUG_SELL_DEFAULT),
    "top10_rug": {"drop_pct": 10.0,
                  "concentration_pct": MIDDY_TOP10_CONCENTRATION_PCT,
                  "slow_climb_sell_pct": 0.0,
                  "check_interval_seconds": 15.0},
    # The flat floors are GONE (2026-11-26): min_volume_5m_usd
    # and min_market_cap_usd are 0.0 (off) and the turnover ratio
    # below is the size gate. The keys stay in the dict at 0.0
    # on purpose — the validator fills any missing key from the
    # shared default ($1,000 volume), so omitting them would
    # silently reintroduce a floor.
    "buy_filter": {"min_volume_5m_usd": 0.0,
                   "require_buy_dominance": True,
                   "min_signal_pct": MIDDY_MIN_GAIN_5M_PCT,
                   "min_market_cap_usd": 0.0,
                   "max_market_cap_usd": 0.0,
                   "min_turnover_ratio": MIDDY_MIN_TURNOVER_RATIO},
    "max_new_positions_per_scan": MIDDY_MAX_NEW_PER_SCAN,
}


def middy_ruleset() -> dict:
    """A fresh copy of the Middy preset."""
    return copy.deepcopy(MIDDY_RULES)


# Rules Middy states that the engine cannot enforce as written.
# Shown on the preset list, in plain words, next to the enforced
# rules — never dropped, never pretended to be enforced.
MIDDY_NOTES = [
    "Entry — buys just beat sells in the 5-minute bucket "
    "(any positive edge — a tie does not beat sells). Closest "
    "version: the feed gives 5-minute transaction buckets, not "
    "real-time ticks — the ratio is measured on the bucket, "
    "never guessed.",
    "Entry — NO BLIND TRADES: the signal must still be passing "
    "on a second scan before any buy — a one-scan spike never "
    "buys. The buy filter, the four-part momentum gate, the "
    "dominance gate and the scam gate are all re-checked on the "
    "confirming scan.",
    "Entry — turnover: 5-minute volume divided by market cap "
    "must be at least 0.01. REPLACES the old flat floors (James, "
    "2026-11-26, 'The new filters'): the $250 CAD volume floor "
    "and the $17,000 CAD market-cap floor are GONE — a small coin "
    "with real flow now passes where the floors blocked it, and "
    "a big coin with thin flow now fails where the floors passed "
    "it. 0.01 is a REMY DEFAULT awaiting James's call: at his "
    "old floors the boundary was about 0.015 ($175 / $12,000), "
    "so 0.01 is slightly looser. The volume and market-cap "
    "figures are the same ones the old floors used.",
    "Entry — lifecycle window: only coins under 10 minutes old "
    "AND under 75% bonding-curve completion (James, 2026-11-26, "
    "'The new filters'). Age is the pair's creation time from "
    "the scan feed; the curve read is the same on-chain read "
    "Gnat's curve band uses. A coin with no creation time, or a "
    "curve the RPC cannot read, is never bought — fail-closed. "
    "Note the interaction: the 5-minute gain gate needs about 5 "
    "minutes of the loop's own price marks before it can fire, "
    "so the effective entry window is roughly minutes 5 to 10 "
    "of a coin's life.",
    "Entry — skip bundled launches (multiple buys in the exact "
    "same block as creation, Block 0): NOT enforced — no feed "
    "in the app carries block-level trade data. DexScreener "
    "pairs carry no block numbers and the Helius stream carries "
    "price ticks only; finding the creation block would need "
    "paging the mint's full transaction history and parsing "
    "every transaction in that block, several RPC calls per "
    "candidate per scan. Closest protection already enforced: "
    "the top-10 gate (21%) — a dev who loaded up at creation "
    "shows up there — plus the mint/freeze and metadata scam "
    "gate.",
    "Entry — minimum 5-minute gain 1%. The 1% gain floor is a "
    "REMY DEFAULT — James gave no gain floor; the momentum gate "
    "also requires a positive 5-minute gain and rising volume.",
    "Entry — standard safety gates: the pre-buy scam gate rejects "
    "a coin when the top 10 holders own 21% or more (the "
    "engine's standard default, same as Scanner — James gave no "
    "number), when the mint or freeze authority is still "
    "enabled, or when the coin has no usable metadata (no name "
    "or symbol). The top-10 watch sells everything when a held "
    "coin's top-10 share drops 10% from its peak.",
    "Exits — take profit sells ALL, in two tiers with a HARD "
    "CEILING: a small take profit at +17% on coins Middy is done "
    "with (take the profit, exit, forget the coin — never "
    "rebuy); a higher window (25% to no more than 37%) to secure "
    "MORE profit, held ONLY while buys beat sells (any positive "
    "edge — no 75/25 ratio, no still-gaining check). The +37% cap "
    "is the ceiling — "
    "Middy NEVER holds past it, no exceptions, no chasing higher "
    "(James, 2026-11-24 ~12:35: going higher exposes Middy to "
    "rugs and to others securing their profit). The percentages "
    "are JAMES'S NUMBERS: small is +17% (retuned 2026-11-25 "
    "~21:10 MST from +5%), "
    "the higher window is 25% to no more than 37%, and at 37% "
    "the profit is secured "
    "immediately and Middy moves on. The earlier higher holds "
    "(+26-55% momentum hold, past-+55% 'bitcoin Jr.' hold) are "
    "REMOVED. When a tier is reached the position sells in full, "
    "never in part.",
    "Exits — trailing stop -8% from the highest price since "
    "holding, hard stop -5.5% from entry (a trigger, not a "
    "guaranteed fill — exits allow up to 5% slippage, so a "
    "triggered stop can realize around -10.5% before fees). "
    "Slow coins: a flat coin (5-minute change within +/-0.5% — "
    "Remy's default band, same as Pit) sells all after 120 "
    "seconds; the hard stop fires first if it is hit.",
    "Speed — decide + send within 1 second of the live tick. "
    "NOT enforced as written: the loop runs on a 10-second "
    "floor and entries need a second confirming scan, so an "
    "entry decision lands on a loop tick, not on the tick. "
    "Closest version: the hard exits (stop, trailing, rug sell) "
    "also run on the tick-driven fast-exit thread, which wakes "
    "on a live-feed tick (or every 5 seconds) — a stop fires "
    "within seconds of the tick, and the loop is the backstop. "
    "On-chain confirmation still takes ~1-2 seconds — chain "
    "time, never guaranteed under 1 second.",
    "Daily-loss breaker — down 20% of the starting balance "
    "(the user's total balance at the start of the UTC day) in "
    "realized losses stops new buys until tomorrow. Exits still "
    "run. When the day-start capital cannot be determined the "
    "breaker cannot be evaluated and does NOT trip — the loss "
    "is still logged, never hidden.",
    "Cooldown — after a losing close, the same coin cannot be "
    "re-bought for 5 minutes. Paper first: the preset creates "
    "a paper bot, silent off, and the $20 of real money James "
    "set aside stays put until paper results verify actual "
    "profit. Paper results are paper — never presented as real "
    "profit.",
    "Buy pace — only a few coins an hour, at most 6 coins bought "
    "in any rolling 60 minutes (JAMES'S EXACT NUMBER, 2026-11-24 "
    "~12:22 MST — '6 coins per hr only'), and at least 1 an hour "
    "as a target (JAMES'S NUMBER, CONFIRMED 2026-11-24 ~12:43 MST "
    "— 'Keep the 1-an-hour minimum'). The bot does NOT have "
    "to hold all six: the cap is on buys per hour, and the "
    "maximum held at once is 2. The pace is a CAP, never a quota: "
    "nothing is ever bought to fill it — no buy unless every "
    "entry check confirms. The minimum is a TARGET, never a "
    "quota either: it is met only from coins that pass the safety "
    "gates and entry confirmation, and a missed hour is LOGGED, "
    "never forced with a blind buy. Exits still run while the "
    "pace is hit. Rationale, his words: slowing down reduces "
    "loss in theory and gives more room for rewards.",
    "Never rebuy — the bot NEVER buys the same coin twice, per "
    "bot copy, even if a previous buy of that coin profited. Once "
    "traded, that coin is done — move on. Reason, his words: "
    "repeat buys would be deemed a scam and avoided. ENFORCED: "
    "the loop checks the trade ledger for a past buy of (bot, "
    "coin) before any buy, paper and real alike.",
    "The profit aim — try to aim for $10-300 a day, and do "
    "everything possible to keep that window as the proof Middy "
    "can make a profit. $20 a day inside that window is enough "
    "to be well off and happy. The window is the paper-proof bar: "
    "paper must show Middy can make $10-300 a day before real "
    "money goes in. It is NOT a cap: Middy never stops trading "
    "when it hits $20 profit in a day, and there is no cap above "
    "$300 a day either — if it can make more, it makes more. NO "
    "daily profit cap exists anywhere in this build, and none is "
    "ever added without his word.",
    "Selectivity — each buy must be the right coin, the one the "
    "market is going crazy for. ENFORCED by composition: the loop "
    "ranks by the strongest 5-minute gain and buys at most one "
    "coin per scan — the strongest gainer that passes the buy "
    "filter, the four-part momentum gate (rising volume, buyers "
    "over sellers, positive 1-hour trend), the buys-beat-sells "
    "gate, the scam gate and the 2-scan confirmation. A coin the "
    "market is not going crazy for never passes those gates — a "
    "big price spike with weak buys is filtered, never bought.",
    "Proof on card — the Middy card shows its verified paper "
    "results (wins, losses, win rate, net P&L) from the trade "
    "ledger, and the bot details page shows the site-wide "
    "aggregate across all Middy copies. Counts only — no other "
    "user's individual results are ever shown.",
    "Fuel — every confirmed real trade costs 1 trade credit "
    "from a $GATE package bought in the app (1M $GATE = 100 "
    "trades, 5M = 550, 10M = 1450). $GATE bought outside the "
    "app can never be fuel. A Middy bot trades real ONLY while "
    "its owner holds package credits.",
    "The 80% goal — James wants 80% of overall trades to flow "
    "through Middy. NOT enforced: it cannot be forced, it has "
    "to be earned by results. Nothing in the engine steers "
    "other bots' trades to Middy.",
]


# --- Rex preset (2026-12-03): James's spec, honest-mapped ----------
# "A bot that's able to position himself before massive gains and
# get out fast — in one minute and out the next while gaining."
# Entry (James, 2026-12-03 ~11:31 MST): buy a coin up 5% in
# 1 minute (strongest gainer wins). Exit (James, same day): sell
# about 1 minute later — in one minute, out the next.
# Every number below that James did not give is a REMY DEFAULT
# awaiting his call — labelled so in the MANIFEST and in
# rules.REX_NOTES. James gave the entry (5% in 1 minute), the
# exits (sell on any decline from the peak, sell ALL at +13%,
# stop loss 1%) and the 60-second time cap. The 1-minute window
# is measured from price marks the loop records itself
# (scanner.gain_1m_pct): the feed carries no 1-minute change,
# and a coin the loop has watched for less than a minute has no
# 1-minute gain yet — fail-closed.
REX_CATEGORY = "Memecoin build"
REX_PRESET_NAME = "Rex"
REX_SCAN_INTERVAL_SECONDS = 30
REX_BUY_GAIN_PCT = 5.0
REX_BUY_WINDOW_SECONDS = 60
REX_MAX_HOLD_SECONDS = 60
REX_MAX_NEW_PER_SCAN = 1
REX_BUY_SIZE_PCT = 20
REX_MAX_OPEN_TRADES = 2
REX_STOP_LOSS_PCT = 1.0
REX_TRAILING_STOP_PCT = 7.0
REX_TAKE_PROFIT_PCT = 13.0

REX_RULES = {
    "version": 1,
    "kind": "rex",
    "scan_sources": ["pump.fun", "pumpswap"],
    "scan_interval_seconds": REX_SCAN_INTERVAL_SECONDS,
    "buy": {"metric": "gain_1m_pct",
            "window_seconds": REX_BUY_WINDOW_SECONDS,
            "threshold_pct": REX_BUY_GAIN_PCT,
            "pick": "strongest"},
    # The exit is the 60-second time cap (the loop's Rex exit),
    # NOT the ladder: the single rung below is the validator's
    # required backstop — it only fires at +1000%, long after
    # the time exit / stop / rug sell have closed any real
    # position. Same shape as Middy's backstop rung.
    "sell_ladder": [{"pct_of_position": 100.0, "profit_pct": 1000.0}],
    "trailing_stop_pct": REX_TRAILING_STOP_PCT,
    # Take-profit (James, 2026-12-03): sell ALL at +13% from the
    # buy price. Enforced in the loop beside the peak-decline exit
    # — whichever fires first sells the whole position.
    "take_profit_pct": REX_TAKE_PROFIT_PCT,
    "rug_sell": dict(RUG_SELL_DEFAULT),
    "buy_filter": dict(BUY_FILTER_DEFAULT),
    "max_new_positions_per_scan": REX_MAX_NEW_PER_SCAN,
    "max_hold_seconds": REX_MAX_HOLD_SECONDS,
}


def rex_ruleset() -> dict:
    """A fresh copy of the Rex preset."""
    return copy.deepcopy(REX_RULES)


# Rules Rex states that the engine cannot enforce as written.
# Shown on the preset list, in plain words, next to the enforced
# rules — never dropped, never pretended to be enforced.
REX_NOTES = [
    "Entry — buy a coin up 5% in 1 minute, strongest gainer "
    "wins (James, 2026-12-03). ENFORCED from the loop's own "
    "recorded price marks: the 1-minute gain is the price now "
    "against the latest mark at least 60 seconds old "
    "(scanner.gain_1m_pct). The feed carries NO 1-minute "
    "change — DexScreener pairs give m5/h1/h6/h24 only — so the "
    "loop's marks are the only source, never a feed figure. "
    "Closest version, stated plainly: a coin the loop has "
    "watched for less than a minute has no 1-minute gain yet "
    "and is never bought, and a Helius stream stall leaves no "
    "fresh marks, so the window cannot be measured and no buy "
    "fires — fail-closed, never a guess.",
    "Entry — NO BLIND TRADES: the signal must still be passing "
    "on a second scan before any buy — a one-scan spike never "
    "buys. The buy filter and the scam gate are re-checked on "
    "the confirming scan. With 30-second scans the buy lands "
    "about 30 seconds after the spike is first seen — still "
    "inside the minute James described.",
    "Entry — the four-part momentum gate is NOT applied to Rex: "
    "it requires a positive 5-minute gain, rising 5-minute "
    "volume and a positive 1-hour trend, and a coin spiking 5% "
    "in the last minute is routinely flat or down on those "
    "longer windows — the gate would block the very entries Rex "
    "exists to catch. Closest version already enforced: the "
    "buy filter still requires $1,000 of 5-minute volume and "
    "buys outnumbering sells in the 5-minute bucket, so a spike "
    "with no flow behind it is still rejected. The volume and "
    "buyer checks are 5-minute buckets — the feed has no "
    "1-minute activity buckets, so they cannot be measured on "
    "the 1-minute window.",
    "Entry — standard safety gates: the pre-buy scam gate "
    "rejects a coin when the top 10 holders own 21% or more "
    "(the engine's standard default, same as Scanner — James "
    "gave no number), when the mint or freeze authority is "
    "still enabled, or when the coin has no usable metadata "
    "(no name or symbol). The top-10 WATCH (sell everything "
    "when a held coin's top-10 share drops 10% from its peak) "
    "is NOT enforced for Rex: a 60-second hold leaves no time "
    "for the watch to baseline and track, and the rug sell "
    "below is the fast exit instead.",
    "Exits — sell ALL about 1 minute after the buy (James, "
    "2026-12-03: 'in one minute and out the next'). ENFORCED "
    "as a time cap: a position older than 60 seconds sells at "
    "market on the next loop pass, whatever the price — gain, "
    "loss or flat. Closest version, stated plainly: the loop "
    "ticks about every 30 seconds, so the exit lands 60-90 "
    "seconds after the buy, not at exactly 60 seconds. The "
    "time cap now only ever fires at a gain or flat: any decline "
    "below the peak exits first on the peak-decline rule below, "
    "so a position that ever fell is already gone by 60 seconds. "
    "The rug sell (-15% in about a minute, -25% in 5 minutes) "
    "sells ALL before any of them.",
    "Exits — sell ALL the moment the price declines from its peak "
    "since the buy, however small the pullback (James, "
    "2026-12-03: 'if it declines at all, sell immediately', "
    "peak picked 2026-12-03). ENFORCED as written: on each loop "
    "pass the peak is the highest repriced price since the "
    "position opened (the buy mark at open, ratcheted up on "
    "every tick), and a fresh price below it sells ALL at "
    "market on that pass. No fresh price means no exit decision "
    "— hold, never sell blind. Honest consequence, stated "
    "plainly: this fires on normal tick jitter, so most trades "
    "exit within seconds, usually at a small loss after fees "
    "(the round-trip toll is about 2.55%) — that is James's "
    "rule, enforced as he gave it, not softened.",
    "Exits — sell ALL at +13% profit from the buy price (James, "
    "2026-12-03). ENFORCED: a held position at or above +13% "
    "sells ALL at market on the next loop pass. Whichever fires "
    "first — peak decline, take-profit, or the 60-second time "
    "cap — sells the whole position.",
    "Exits — stop loss 1% from the buy price (James, 2026-12-03, "
    "replacing the 7% default). ENFORCED in code: the shared "
    "hard-exit helper sells ALL at -1%, on the loop and on the "
    "tick-driven fast-exit thread. Honest limit, stated plainly: "
    "it almost never fires first — the peak is never below the "
    "buy price, so any price below the buy is also below the "
    "peak, and the peak-decline exit fires on the same pass; "
    "the 1% stop owns the reason only because the hard exits "
    "run before the peak-decline check. The old 7% trailing "
    "stop is still in the code but can never fire first either: "
    "a 7% pullback from the peak is a pullback, so the "
    "peak-decline exit fires on the first tick below the peak.",
    "Exits — the sell ladder is a backstop only: one rung, "
    "sell 100% at +1000%. It never fires first — the time cap "
    "closes every position within about 90 seconds.",
    "Speed — decide + send within the minute. NOT enforced as "
    "written: the loop runs on a 30-second floor and entries "
    "need a second confirming scan, so a buy lands about 30 "
    "seconds after the spike is first seen, and the exit lands "
    "60-90 seconds after the buy. Closest version: the hard "
    "exits (stop, trailing, rug sell) also run on the "
    "tick-driven fast-exit thread, which wakes on a live-feed "
    "tick (or every 5 seconds). On-chain confirmation still "
    "takes ~1-2 seconds — chain time, never guaranteed.",
    "Paper first: the preset creates a paper bot, silent off — "
    "Rex cannot be created in real mode from the preset card. "
    "Real money follows paper proof, like every other preset. "
    "Paper results are paper — never presented as real profit.",
    "Defaults awaiting James's call (Remy's, not his): buy "
    "20% of balance per trade, max 2 coins open, trailing stop "
    "7% (in the code but never fires first — any pullback from "
    "the peak exits on the peak-decline rule), max 1 new buy per "
    "scan, 30-second scan cadence (30 seconds, not 60, so the "
    "60-second window always has marks to read — a 60-second "
    "cadence would make the window marginal on any slow tick). "
    "The stop loss is NOT a default: 1% is James's rule "
    "(2026-12-03), as is the +13% take-profit. No daily-loss "
    "breaker and no never-rebuy rule are set: a coin closed at "
    "a loss cannot be re-bought for 30 minutes (the standard "
    "loss cooldown), but a daily-loss breaker is NOT enforced "
    "— paper bounds the risk, and the breaker is an open call "
    "for James.",
]


# --- Atom Agent preset (2026-12-11): James's spec, honest-mapped --
# "Super all knowing bot that buys coins at launch and sells at a
# take profit of 25%... aiming for a coin that will graduate and
# not dump... never buy a dead coin or one about to rug" (James,
# 2026-12-11 16:47 MST), then settled by him the same evening:
# stop loss 10%, take profit 39% sell ALL (no ladder), enter only
# once a coin is verified by filters, deep checks on only a few
# coins, position size 15% of balance, max 3 coins open, and the
# breaker — 3 losses in a row and the agent stops until the user
# switches it back on. Paper first (his "Yes" to paper-first,
# 2026-12-11 17:12 MST): the preset creates a paper bot, silent
# off, and cannot be created in real mode from the preset card.
# Remy's rulebook (proposed 2026-12-11, not objected to) is the
# two-stage verification below. Every number James did not give
# is a REMY DEFAULT awaiting his call — labelled so in the
# MANIFEST and in rules.ATOM_NOTES. No bot is all-knowing: the
# honest map in ATOM_NOTES states which of his asks the data can
# enforce and which it cannot (dev history, bundled launches,
# socials real-vs-fake, hype/news) — closest versions enforced,
# never faked.
ATOM_CATEGORY = "Atom Agent"
ATOM_PRESET_NAME = "Atom Agent"
ATOM_SCAN_INTERVAL_SECONDS = 30
# Entry is verification-led, not gain-chasing: the 5-minute gain
# floor only proves the coin is alive and moving while the
# filters verify it. REMY DEFAULT — James gave no gain floor.
ATOM_BUY_GAIN_PCT = 1.0
ATOM_BUY_WINDOW_SECONDS = 300
ATOM_BUY_SIZE_PCT = 15
ATOM_MAX_OPEN_TRADES = 3
ATOM_STOP_LOSS_PCT = 10.0
ATOM_TAKE_PROFIT_PCT = 39.0
ATOM_MAX_NEW_PER_SCAN = 1
# Stage 1 fast-filter defaults (all REMY DEFAULTS): at least one
# published social/website link; at least 25 buy transactions in
# the 5-minute bucket (the feed has no unique-buyer count — txn
# count is the closest version); buys at least 1.5x sells; pair
# at most 30 minutes old (early, with room to run — the gain
# floor needs ~5 minutes of the loop's own marks, so the
# effective window is roughly minutes 5 to 30).
ATOM_MIN_SOCIAL_LINKS = 1
ATOM_MIN_BUYS_5M = 25
ATOM_MIN_BUY_SELL_RATIO = 1.5
ATOM_MAX_AGE_MINUTES = 30
# Stage 2 deep-check defaults (REMY DEFAULTS): bonding curve
# 10-70% filled (proven but early — past 70% the room to +39%
# before graduation is thin and the never-chase rule bites);
# top-10 concentration cap 15% (stricter than the engine's 21%
# standard, looser than Clyde's 12%).
ATOM_CURVE_MIN_PCT = 10.0
ATOM_CURVE_MAX_PCT = 70.0
ATOM_TOP10_CONCENTRATION_PCT = 15.0
# Time stop (REMY DEFAULTS): held 30 minutes without reaching
# +5% means the coin went nowhere — sell all, dead money out.
ATOM_TIME_STOP_SECONDS = 1800
ATOM_TIME_STOP_MAX_GAIN_PCT = 5.0
# Trailing protection (REMY DEFAULTS, conservative): arms only
# once the peak reaches +25% (near the +39% take-profit), then
# sells all on an 8% pullback from the peak — a run toward +39%
# that dumps still pays something. Below +25% there is no
# trailing exit; the -10% stop and rug sell own the downside.
ATOM_TRAIL_ARM_PCT = 25.0
ATOM_TRAIL_PCT = 8.0
# Breaker (James, 2026-12-11): 3 losses in a row stops the
# agent until the user switches it back on.
ATOM_LOSS_STREAK_LIMIT = 3

ATOM_RULES = {
    "version": 1,
    "kind": "atom",
    "scan_sources": ["pump.fun", "pumpswap"],
    "scan_interval_seconds": ATOM_SCAN_INTERVAL_SECONDS,
    "buy": {"metric": "gain_5m_pct",
            "window_seconds": ATOM_BUY_WINDOW_SECONDS,
            "threshold_pct": ATOM_BUY_GAIN_PCT,
            "pick": "strongest"},
    # The exit is the +39% take-profit (sell ALL, no ladder —
    # James's rule), NOT the ladder: the single rung below is
    # the validator's required backstop — it only fires at
    # +1000%, long after the take-profit / stop / rug sell /
    # time stop have closed any real position. Same shape as
    # Middy's and Rex's backstop rungs.
    "sell_ladder": [{"pct_of_position": 100.0, "profit_pct": 1000.0}],
    "trailing_stop_pct": ATOM_TRAIL_PCT,
    # Take-profit (James, 2026-12-11): sell ALL at +39% from the
    # buy price. No ladder.
    "take_profit_pct": ATOM_TAKE_PROFIT_PCT,
    "rug_sell": dict(RUG_SELL_DEFAULT),
    "top10_rug": {"drop_pct": 10.0,
                  "concentration_pct": ATOM_TOP10_CONCENTRATION_PCT,
                  "slow_climb_sell_pct": 0.0,
                  "check_interval_seconds": 15.0},
    # Buy filter (REMY DEFAULTS): $1,000 of 5-minute volume,
    # buys outnumbering sells, signal at least 1%, and Middy's
    # turnover gate (5-minute volume / market cap at least
    # 0.01) so a big coin with thin flow fails. All six keys
    # are stated: the validator fills any missing key from the
    # shared default, so omitting one would silently change
    # the gate.
    "buy_filter": {"min_volume_5m_usd": 1000.0,
                   "require_buy_dominance": True,
                   "min_signal_pct": ATOM_BUY_GAIN_PCT,
                   "min_market_cap_usd": 0.0,
                   "max_market_cap_usd": 0.0,
                   "min_turnover_ratio": 0.01},
    "max_new_positions_per_scan": ATOM_MAX_NEW_PER_SCAN,
    "max_hold_seconds": ATOM_TIME_STOP_SECONDS,
}


def atom_ruleset() -> dict:
    """A fresh copy of the Atom Agent preset."""
    return copy.deepcopy(ATOM_RULES)


# Rules Atom Agent states that the engine cannot enforce as
# written. Shown on the preset list, in plain words, next to the
# enforced rules — never dropped, never pretended to be enforced.
ATOM_NOTES = [
    "Entry — only once a coin is verified by filters, deep "
    "checks on only a few coins (James, 2026-12-11). ENFORCED "
    "as two stages: stage 1 fast filters screen every fresh "
    "launch on feed data (socials published, buy pressure, "
    "age, copycat check, volume/turnover/dominance buy filter, "
    "1% 5-minute gain floor); only stage-1 survivors are "
    "recorded, and on a later scan the few recorded survivors "
    "get the stage 2 deep check (stage 1 re-verified, bonding "
    "curve 10-70% filled read on-chain, metadata URI present) "
    "plus the pre-buy scam gate (top-10 under 15%, mint/freeze "
    "authority revoked, usable metadata). A coin that fails "
    "any check, or whose data cannot be read, is never bought "
    "— fail-closed. If the coin pumped past the curve band "
    "while verification ran, it is skipped — never chase.",
    "Entry — dev wallet history (has this creator rugged "
    "before, how fast did he sell): NOT enforced — no data "
    "source in the app carries the creator. The DexScreener "
    "feed has no creator field, the bonding-curve parse reads "
    "reserves only, and the pump.fun API is Cloudflare-blocked "
    "server-side. Closest protection enforced: the top-10 "
    "concentration cap (15% — a dev who loaded up at creation "
    "shows up there), the mint/freeze scam gate, and the "
    "top-10 dump watch on held coins. A dev-history blacklist "
    "is never faked.",
    "Entry — no bundled launch (one actor sniping through many "
    "wallets in the creation block): NOT enforced — no feed "
    "carries block-level trade data (the Middy lesson). "
    "Closest protection enforced: the 15% top-10 cap plus the "
    "buy-pressure gates — a bundle that owns the coin shows "
    "up as concentration, and a bundle with no real buyers "
    "behind it fails the buy-count and ratio gates.",
    "Entry — socials real vs fake (account age, followers, "
    "engagement): NOT enforced — that needs social APIs the "
    "app does not have. Closest version enforced: at least "
    "one published social/website link in the pair metadata "
    "and a non-empty on-chain metadata URI. Presence only — "
    "whether a link is live or an account is real is never "
    "claimed.",
    "Entry — hype, trend and news (surf the web, see what is "
    "about to gain): NOT enforced as written — the app has no "
    "news or social feed and no per-coin web research in the "
    "loop. Closest version enforced: measured flow — buy "
    "transactions, buy/sell ratio, 5-minute volume and "
    "turnover — which is what hype looks like in the only "
    "data the app actually has. A coin gaining with no flow "
    "behind it is filtered, never bought.",
    "Entry — unique buyers arriving: closest version — the "
    "feed gives 5-minute buy/sell transaction counts, not "
    "unique wallets. Atom Agent requires at least 25 buy "
    "transactions and buys at least 1.5x sells in the bucket "
    "(REMY DEFAULTS). One wallet buying 25 times would pass "
    "the count; the ratio, volume, turnover and top-10 gates "
    "are the counterweight, and the limit is stated, not "
    "hidden.",
    "Entry — copycat check: closest version — a coin whose "
    "symbol matches another coin in the same scan that is "
    "older or bigger is rejected as the copy. The scan only "
    "sees the freshest listings, so a copycat of a coin that "
    "pumped yesterday is NOT caught by this check — the other "
    "filters still apply to it.",
    "Exits — sell ALL at +39% profit (James, 2026-12-11). No "
    "ladder. ENFORCED: a held position at or above +39% sells "
    "ALL at market on the next loop pass. The sell ladder is "
    "a backstop only (100% at +1000%) and never fires first. "
    "Honest math, stated plainly: +39% / -10% needs to win "
    "about 1 in 4 trades after fees to break even — paper "
    "trading is where the filters prove whether they can.",
    "Exits — stop loss 10% from the buy price (James, "
    "2026-12-11), on the bot row. ENFORCED in the loop and on "
    "the tick-driven fast-exit thread. Honest limit: a rug "
    "can gap straight through the stop to near zero in one "
    "block — the stop is a trigger, not a guaranteed fill. "
    "Position size (15%, max 3 open) is the real protection.",
    "Exits — rug sell overrides take-profit and stop: sell "
    "ALL on a 15% drop in about a minute or a 25% fall in "
    "5 minutes, checked first on every price update; the "
    "top-10 watch also sells ALL when the top holders' "
    "combined holdings drop 10% from their peak, or their "
    "share of supply reaches 15%. Price- and holder-based — "
    "the feed cannot see the dev's wallet, so a dev dump "
    "shows up as the price and the top-10 total falling.",
    "Exits — time stop and trailing protection (REMY "
    "DEFAULTS): held 30 minutes without reaching +5% sells "
    "ALL (a coin that went nowhere is dead money); once the "
    "peak reaches +25%, an 8% pullback from the peak sells "
    "ALL, so a run toward +39% that dumps still pays "
    "something. Below +25% there is no trailing exit.",
    "Breaker — 3 losses in a row stops the agent until the "
    "user switches it back on (James, 2026-12-11). ENFORCED: "
    "a loss is a closed sell with negative P&L in the trade "
    "ledger; a winning close resets the streak; a breakeven "
    "or unknown-P&L close neither counts nor resets. On the "
    "third straight loss, new buys stop at once, open "
    "positions keep their exits (a stopped bot never strands "
    "a position without its stop loss), and the bot switches "
    "itself OFF as soon as it is flat. It stays off until "
    "the user turns silent trading back on — that switch-on "
    "is the acknowledgement, and one more loss after it "
    "stops the agent again.",
    "Speed — really fast trades: closest version — entries "
    "run on the 30-second scan with verification across two "
    "scans, so a buy lands about 30 seconds after a coin "
    "first passes stage 1, never in the launch block. The "
    "hard exits (stop, rug sell, trailing) also run on the "
    "tick-driven fast-exit thread. Sub-second sniping is NOT "
    "enforced and is not what this bot is: James picked "
    "verified entry over first-seconds entry.",
    "Paper first: the preset creates a paper bot, silent "
    "off — Atom Agent cannot be created in real mode from "
    "the preset card. Paper fills at live prices, but paper "
    "results do not prove real-money results: real slippage "
    "and rug gap-through differ, and a paper win rate is "
    "never presented as real profit.",
    "Defaults awaiting James's call (Remy's, not his): "
    "30-second scan, max 1 new buy per scan, 1% 5-minute "
    "gain floor, $1,000 5-minute volume floor, turnover at "
    "least 0.01, at least 25 buy transactions and buys at "
    "least 1.5x sells in 5 minutes, pair at most 30 minutes "
    "old, curve band 10-70%, top-10 cap 15%, time stop "
    "30 minutes under +5%, trailing arms at +25% with an 8% "
    "pullback, 30-minute re-buy cooldown after a losing "
    "close. James's numbers are NOT defaults: 15% size, "
    "max 3 open, -10% stop, +39% sell-all take-profit, "
    "3-loss breaker, verified entry, deep checks on a few.",
]


def preset_bots() -> list:
    """The preset bots, in list order — Clyde first, then the
    existing presets. Each entry carries a fresh copy of its rule
    set, its plain-words notes, and the Flask endpoint that
    creates it. The list is data, so a new preset is one more
    entry here plus its create route."""
    return [
        {"key": "clyde",
         "name": CLYDE_PRESET_NAME,
         "tagline": "Trench sniper — 30-second scans, strict 12% "
                    "top-10 cap, 4% stop loss.",
         "category": CLYDE_CATEGORY,
         "rules": clyde_ruleset(),
         "notes": list(CLYDE_NOTES),
         "endpoint": "bot_preset_clyde"},
        {"key": "trenches",
         "name": TRENCHES_PRESET_NAME,
         "tagline": "Memecoin build — scan the trenches every "
                    "minute, buy the strongest 5-minute gainer.",
         "category": TRENCHES_CATEGORY,
         "rules": trenches_ruleset(),
         "notes": [],
         "endpoint": "bot_preset_trenches"},
        {"key": "scanner",
         "name": SCANNER_PRESET_NAME,
         "tagline": "∆scanner∆ sniper — buy any coin gaining 5% in "
                    "3 minutes.",
         "category": SCANNER_CATEGORY,
         "rules": scanner_ruleset(),
         "notes": [],
         "endpoint": "bot_preset_scanner"},
        {"key": "gnat",
         "name": GNAT_PRESET_NAME,
         "tagline": "Curve + buy-pressure sniper — 12-65% curve, "
                    "0.25 SOL a trade, tiered take-profit.",
         "category": GNAT_CATEGORY,
         "rules": gnat_ruleset(),
         "notes": list(GNAT_NOTES),
         "endpoint": "bot_preset_gnat"},
        {"key": "pit",
         "name": PIT_PRESET_NAME,
         "tagline": "Top-mover sniper — 6.3% in 5 minutes, 0.05 SOL "
                    "a trade, sell all at +12%.",
         "category": PIT_CATEGORY,
         "rules": pit_ruleset(),
         "notes": list(PIT_NOTES),
         "endpoint": "bot_preset_pit"},
        {"key": "middy",
         "name": MIDDY_PRESET_NAME,
         "tagline": "Mid-exposure sniper — buys beat sells, "
                    "20% a trade, sell all at +17%, 5.5% stop.",
         "category": MIDDY_CATEGORY,
         "rules": middy_ruleset(),
         "notes": list(MIDDY_NOTES),
         "endpoint": "bot_preset_middy"},
        {"key": "rex",
         "name": REX_PRESET_NAME,
         "tagline": "1-minute scalper — buy a coin up 5% in a "
                    "minute, sell it about a minute later.",
         "category": REX_CATEGORY,
         "rules": rex_ruleset(),
         "notes": list(REX_NOTES),
         "endpoint": "bot_preset_rex"},
        {"key": "atom",
         "name": ATOM_PRESET_NAME,
         "tagline": "Verified-entry hunter — filters first, "
                    "deep check, sell all at +39%, 10% stop.",
         "category": ATOM_CATEGORY,
         "rules": atom_ruleset(),
         "notes": list(ATOM_NOTES),
         "endpoint": "bot_preset_atom"},
    ]


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _fail(message: str):
    return None, message


def _validate_ladder(ladder, label: str, max_rungs: int,
                     max_profit: float):
    """Validate one sell ladder. Returns (cleaned, None) or
    (None, error). Rungs are % of the original position, profit
    targets strictly increasing, sizes summing to at most 100."""
    if not isinstance(ladder, list) or not 1 <= len(ladder) <= max_rungs:
        return None, (f"A {label} ladder needs 1 to {max_rungs} "
                      f"step{'s' if max_rungs > 1 else ''}.")
    total_pct = 0
    prev_profit = None
    clean = []
    for rung in ladder:
        if not isinstance(rung, dict) \
                or set(rung) != {"pct_of_position", "profit_pct"}:
            return None, ("Each sell step needs exactly a % of the "
                          "position and a % profit.")
        pct = rung["pct_of_position"]
        profit = rung["profit_pct"]
        if not _is_number(pct) or not 1 <= float(pct) <= 100:
            return None, ("Each sell step must sell between 1% and 100% "
                          "of the position.")
        if not _is_number(profit) or not 0.1 <= float(profit) <= max_profit:
            return None, (f"Each sell step's profit target must be "
                          f"between 0.1% and {max_profit:.0f}%.")
        if prev_profit is not None and float(profit) <= prev_profit:
            return None, ("Sell steps must rise in profit — a later step "
                          "cannot trigger at a lower profit than an "
                          "earlier one.")
        prev_profit = float(profit)
        total_pct += float(pct)
        clean.append({"pct_of_position": float(pct),
                      "profit_pct": float(profit)})
    if total_pct > 100:
        return None, ("Sell steps add up to more than 100% of the "
                      "position — they cannot sell more than you hold.")
    return clean, None


def validate_ruleset(raw, bot=None):
    """Validate a parsed rule set. Returns (cleaned, None) or (None, err).

    `bot` is the bot row the rules would apply to (a sqlite Row or a
    dict); it is only used to fill the trailing-stop default from the
    bot's own stop loss. The cleaned dict is a normalized copy with
    defaults filled in. Nothing is written here.
    """
    if not isinstance(raw, dict):
        return _fail("Rules must be a set of named settings, not a list "
                     "or a single value.")
    for key in raw:
        if key in LIMIT_FIELDS:
            return _fail(f"'{key}' is a bot limit, not a rule — limits "
                         "live on the bot and a rule set cannot change "
                         "them. Set it on the bot itself.")
        if key not in _TOP_LEVEL_KEYS:
            return _fail(f"Unknown rule '{key}' — I don't know what that "
                         "means, so I changed nothing.")
    if raw.get("version") != RULE_VERSION:
        return _fail("Rules must be version 1.")
    kind = raw.get("kind")
    if kind not in RULE_KINDS:
        return _fail("The rule kind must be 'trenches' (scan pump.fun "
                     "and PumpSwap), 'scanner' (snipe gainers in "
                     "3 minutes), 'gnat' (curve + buy-pressure sniper), "
                     "'pit' (top-mover sniper), 'middy' (mid-exposure "
                     "sniper), 'rex' (1-minute scalper), 'atom' "
                     "(verified-entry hunter) "
                     "or 'signals' (your own coin list).")
    interval = raw.get("scan_interval_seconds")
    if not isinstance(interval, int) or isinstance(interval, bool) \
            or not 10 <= interval <= 3600:
        return _fail("Scan interval must be between 10 and 3600 seconds.")
    sources = raw.get("scan_sources", [])
    if kind in ("trenches", "scanner", "gnat", "pit", "middy",
                    "rex", "atom"):
        if not isinstance(sources, list) or not sources:
            return _fail("A trenches, scanner, gnat, pit, middy, rex "
                         "or atom rule set needs at least one scan "
                         "source (pump.fun or pumpswap).")
        for s in sources:
            if s not in RULE_SOURCES:
                return _fail(f"Unknown scan source '{s}'.")
    else:
        if sources:
            return _fail("A signals rule set does not scan sources — "
                         "it watches your own coin list.")
    buy = raw.get("buy")
    if not isinstance(buy, dict):
        return _fail("A buy signal is required (for example: buy when a "
                     "coin gains 5% in 5 minutes).")
    for key in buy:
        if key in LIMIT_FIELDS:
            return _fail(f"'{key}' is a bot limit, not a rule.")
        if key not in ("metric", "window_seconds", "threshold_pct", "pick"):
            return _fail(f"Unknown buy setting '{key}'.")
    window = buy.get("window_seconds")
    if window not in WINDOW_METRICS:
        return _fail("Buy window must be 1 minute (rex only), "
                     "3 minutes (scanner and gnat only), 5 minutes, "
                     "1 hour, 6 hours, or 24 hours — those are the "
                     "windows the price feed provides, plus the "
                     "1-minute and 3-minute windows the loop tracks "
                     "itself from recorded prices.")
    if kind in ("scanner", "gnat") \
            and window != SCANNER_BUY_WINDOW_SECONDS:
        return _fail("A scanner or gnat buys on a 3-minute gain — "
                     "that is the only window the scanner tracks.")
    if kind == "rex" and window != REX_BUY_WINDOW_SECONDS:
        return _fail("A rex buys on a 1-minute gain — that is the "
                     "only window Rex tracks.")
    if buy.get("metric") != WINDOW_METRICS[window]:
        return _fail("Buy metric does not match its window.")
    threshold = buy.get("threshold_pct")
    if not _is_number(threshold) or not 0.1 <= float(threshold) <= 100:
        return _fail("Buy threshold must be between 0.1% and 100%.")
    if buy.get("pick", "strongest") != "strongest":
        return _fail("Only 'strongest gainer wins' is supported for "
                     "picking between coins.")
    ladder = raw.get("sell_ladder")
    if kind == "scanner" and (ladder is None or ladder == []):
        # A scanner with no slow ladder gets the default one — the
        # slow ladder is the scanner's profit-taking, not an
        # optional extra. (Stored rules from before the ladders
        # existed load as the new defaults on the next evaluation.)
        clean_ladder = [dict(r) for r in SLOW_LADDER]
    else:
        max_rungs = 4 if kind == "scanner" else 3
        clean_ladder, ladder_err = _validate_ladder(
            ladder, "sell", max_rungs, 1000.0)
        if ladder_err is not None:
            return _fail(ladder_err)
    trending = raw.get("trending_ladder")
    clean_trending = None
    if trending is not None:
        if kind != "scanner":
            return _fail("The trending profit ladder is a scanner rule — "
                         "it only applies to scanner bots.")
        clean_trending, trend_err = _validate_ladder(
            trending, "trending", 6, 10000.0)
        if trend_err is not None:
            return _fail(trend_err)
    if kind == "scanner" and clean_trending is None:
        clean_trending = [dict(r) for r in TRENDING_LADDER]
    regime = raw.get("regime")
    clean_regime = None
    if regime is not None:
        if kind != "scanner":
            return _fail("The market regime is a scanner rule — it only "
                         "applies to scanner bots.")
        if not isinstance(regime, dict):
            return _fail("The market regime must be a set of settings "
                         "(volume surge, buy dominance, 1-hour gain).")
        for key in regime:
            if key in LIMIT_FIELDS:
                return _fail(f"'{key}' is a bot limit, not a rule.")
            if key not in REGIME_KEYS:
                return _fail(f"Unknown market regime setting '{key}'.")
        surge = regime.get("volume_surge_x",
                           REGIME_DEFAULT["volume_surge_x"])
        if not _is_number(surge) or not 1.0 <= float(surge) <= 10.0:
            return _fail("The volume surge must be between 1x and 10x "
                         "the average 5-minute pace of the last hour.")
        for flag in ("require_buy_dominance", "require_h1_gain"):
            if not isinstance(regime.get(flag, True), bool):
                return _fail(f"'{flag}' must be true or false.")
        clean_regime = {
            "volume_surge_x": float(surge),
            "require_buy_dominance": bool(
                regime.get("require_buy_dominance", True)),
            "require_h1_gain": bool(
                regime.get("require_h1_gain", True)),
        }
    if kind == "scanner" and clean_regime is None:
        clean_regime = dict(REGIME_DEFAULT)
    trailing = raw.get("trailing_stop_pct")
    if trailing is None:
        trailing = float(bot["stop_loss_pct"]) if bot is not None else 7.0
    if not _is_number(trailing) or not 0.5 <= float(trailing) <= 50:
        return _fail("Trailing stop must be between 0.5% and 50% below "
                     "the highest price since holding.")
    rug = raw.get("rug_sell")
    clean_rug = None
    if rug is not None:
        if not isinstance(rug, dict):
            return _fail("The rug sell rule must be a set of settings "
                         "(drop %, window, 5-minute drop %).")
        for key in rug:
            if key in LIMIT_FIELDS:
                return _fail(f"'{key}' is a bot limit, not a rule.")
            if key not in RUG_SELL_KEYS:
                return _fail(f"Unknown rug sell setting '{key}'.")
        drop = rug.get("drop_pct", RUG_SELL_DEFAULT["drop_pct"])
        if not _is_number(drop) or not 1 <= float(drop) <= 90:
            return _fail("The rug sell drop must be between 1% and 90%.")
        rug_window = rug.get("window_seconds",
                             RUG_SELL_DEFAULT["window_seconds"])
        if not isinstance(rug_window, int) \
                or isinstance(rug_window, bool) \
                or rug_window not in RUG_WINDOWS:
            return _fail("The rug sell window must be 1 minute or "
                         "5 minutes — those are the windows the price "
                         "data supports.")
        drop_5m = rug.get("drop_5m_pct", RUG_SELL_DEFAULT["drop_5m_pct"])
        if not _is_number(drop_5m) or not 1 <= float(drop_5m) <= 90:
            return _fail("The rug sell 5-minute drop must be between "
                         "1% and 90%.")
        clean_rug = {"drop_pct": float(drop), "window_seconds": rug_window,
                     "drop_5m_pct": float(drop_5m)}
    top10 = raw.get("top10_rug")
    clean_top10 = None
    if top10 is not None:
        if kind not in ("scanner", "trenches", "gnat", "pit", "middy",
                        "atom"):
            return _fail("The top-10 wallets watch is a memecoin rule — "
                         "it only applies to scanner, trenches, gnat, "
                         "pit, middy and atom bots.")
        if not isinstance(top10, dict):
            return _fail("The top-10 wallets watch must be a set of "
                         "settings (drop %).")
        for key in top10:
            if key in LIMIT_FIELDS:
                return _fail(f"'{key}' is a bot limit, not a rule.")
            if key not in TOP10_RUG_KEYS:
                return _fail(f"Unknown top-10 wallets setting '{key}'.")
        top_drop = top10.get("drop_pct", TOP10_RUG_DEFAULT["drop_pct"])
        if not _is_number(top_drop) or not 1 <= float(top_drop) <= 90:
            return _fail("The top-10 wallets drop must be between 1% "
                         "and 90%.")
        concentration = top10.get(
            "concentration_pct", TOP10_RUG_DEFAULT["concentration_pct"])
        if not _is_number(concentration) \
                or not 1 <= float(concentration) <= 100:
            return _fail("The top-10 concentration level must be "
                         "between 1% and 100% of supply.")
        slow_climb = top10.get(
            "slow_climb_sell_pct",
            TOP10_RUG_DEFAULT["slow_climb_sell_pct"])
        if not _is_number(slow_climb) or not 0 <= float(slow_climb) <= 100:
            return _fail("The top-10 slow-climb sell must be between "
                         "0% (off) and 100% of the position.")
        check_interval = top10.get(
            "check_interval_seconds",
            TOP10_RUG_DEFAULT["check_interval_seconds"])
        if not _is_number(check_interval) \
                or not 10 <= float(check_interval) <= 300:
            return _fail("The top-10 check interval must be between "
                         "10 and 300 seconds.")
        clean_top10 = {"drop_pct": float(top_drop),
                       "concentration_pct": float(concentration),
                       "slow_climb_sell_pct": float(slow_climb),
                       "check_interval_seconds": float(check_interval)}
    buy_filter = raw.get("buy_filter")
    clean_filter = None
    if buy_filter is not None:
        if kind not in ("trenches", "scanner", "gnat", "pit", "middy",
                        "rex", "atom"):
            return _fail("The buy filter is a trenches/scanner/gnat/pit/"
                         "middy/rex/atom rule — it only applies to bots "
                         "that scan the feed.")
        if not isinstance(buy_filter, dict):
            return _fail("The buy filter must be a set of settings "
                         "(minimum 5-minute volume, buy dominance, "
                         "minimum signal %).")
        for key in buy_filter:
            if key in LIMIT_FIELDS:
                return _fail(f"'{key}' is a bot limit, not a rule.")
            if key not in BUY_FILTER_KEYS:
                return _fail(f"Unknown buy filter setting '{key}'.")
        min_vol = buy_filter.get(
            "min_volume_5m_usd",
            BUY_FILTER_DEFAULT["min_volume_5m_usd"])
        if not _is_number(min_vol) or not 0 <= float(min_vol) <= 1000000:
            return _fail("The buy filter's minimum 5-minute volume must "
                         "be between $0 and $1,000,000.")
        if not isinstance(buy_filter.get("require_buy_dominance", True),
                          bool):
            return _fail("'require_buy_dominance' must be true or false.")
        min_signal = buy_filter.get(
            "min_signal_pct", BUY_FILTER_DEFAULT["min_signal_pct"])
        if not _is_number(min_signal) or not 0.1 <= float(min_signal) <= 100:
            return _fail("The buy filter's minimum signal must be "
                         "between 0.1% and 100%.")
        min_mcap = buy_filter.get(
            "min_market_cap_usd", BUY_FILTER_DEFAULT["min_market_cap_usd"])
        if not _is_number(min_mcap) \
                or not 0 <= float(min_mcap) <= 1000000000000:
            return _fail("The buy filter's minimum market cap must be "
                         "between $0 and $1,000,000,000,000.")
        max_mcap = buy_filter.get(
            "max_market_cap_usd",
            BUY_FILTER_DEFAULT["max_market_cap_usd"])
        if not _is_number(max_mcap) \
                or not 0 <= float(max_mcap) <= 1000000000000:
            return _fail("The buy filter's maximum market cap must be "
                         "between $0 (no cap) and $1,000,000,000,000.")
        if float(max_mcap) > 0 and float(max_mcap) < float(min_mcap):
            return _fail("The buy filter's maximum market cap cannot be "
                         "below its minimum.")
        min_turnover = buy_filter.get(
            "min_turnover_ratio",
            BUY_FILTER_DEFAULT["min_turnover_ratio"])
        if not _is_number(min_turnover) \
                or not 0 <= float(min_turnover) <= 10:
            return _fail("The buy filter's minimum turnover must be "
                         "between 0 (no gate) and 10.")
        clean_filter = {
            "min_volume_5m_usd": float(min_vol),
            "require_buy_dominance": bool(
                buy_filter.get("require_buy_dominance", True)),
            "min_signal_pct": float(min_signal),
            "min_market_cap_usd": float(min_mcap),
            "max_market_cap_usd": float(max_mcap),
            "min_turnover_ratio": float(min_turnover),
        }
    if kind in ("trenches", "scanner", "gnat", "pit", "middy",
                    "rex", "atom") \
            and clean_filter is None:
        # Stored rules from before the filter existed load as the new
        # defaults on the next evaluation — the filter applies to the
        # Scanner, Trenches and Gnat bots already running.
        clean_filter = dict(BUY_FILTER_DEFAULT)
    max_new = raw.get("max_new_positions_per_scan", 1)
    if not isinstance(max_new, int) or isinstance(max_new, bool) \
            or not 1 <= max_new <= 5:
        return _fail("New positions per scan must be between 1 and 5.")
    # Pit settings (pit kind only): the versioned home of every
    # Pit threshold. A shared-brain version IS a new rules_json,
    # so these numbers are what a version change actually changes.
    pit_block = raw.get("pit")
    clean_pit = None
    if pit_block is not None:
        if kind != "pit":
            return _fail("The 'pit' settings only apply to pit bots.")
        if not isinstance(pit_block, dict):
            return _fail("The 'pit' settings must be a set of "
                         "settings (stop loss, curve band, size).")
        for key in pit_block:
            if key in LIMIT_FIELDS:
                return _fail(f"'{key}' is a bot limit, not a rule.")
            if key not in PIT_BLOCK_KEYS:
                return _fail(f"Unknown 'pit' setting '{key}'.")
        clean_pit = {}
        for key in PIT_BLOCK_KEYS:
            if key not in pit_block:
                return _fail(f"A pit rule set needs '{key}' — every "
                             f"pit threshold must be stated, never "
                             f"guessed.")
            value = pit_block[key]
            lo, hi = PIT_BLOCK_RANGES[key]
            if not _is_number(value) or not lo <= float(value) <= hi:
                return _fail(f"'{key}' must be between {lo} and {hi}.")
            clean_pit[key] = float(value)
        if clean_pit["curve_min_pct"] >= clean_pit["curve_max_pct"]:
            return _fail("The curve band's minimum must be below its "
                         "maximum.")
        if clean_pit["buy_size_sol"] > clean_pit["bankroll_sol"]:
            return _fail("The buy size cannot exceed the bankroll.")
    if kind == "pit" and clean_pit is None:
        return _fail("A pit rule set needs its 'pit' settings — every "
                     "pit threshold must be stated, never guessed.")
    # Max hold (rex and atom): Rex's 1-minute exit is the trade;
    # Atom Agent's time stop is its dead-coin exit. Both rule
    # sets state it, never leave it to a default.
    max_hold = raw.get("max_hold_seconds")
    if max_hold is not None:
        if not isinstance(max_hold, int) or isinstance(max_hold, bool) \
                or not 60 <= max_hold <= 3600:
            return _fail("Max hold time must be between 60 and 3600 "
                         "seconds.")
    if kind == "rex" and max_hold is None:
        return _fail("A rex rule set needs its max hold time — the "
                     "1-minute exit is the trade, never a guess.")
    if kind == "atom" and max_hold is None:
        return _fail("An atom rule set needs its max hold time — "
                     "the time stop is the dead-coin exit, never "
                     "a guess.")
    # Take-profit (rex and atom): sell ALL at the target from
    # the buy price (Rex +13%, James 2026-12-03; Atom Agent
    # +39%, James 2026-12-11). Both rule sets state it, never
    # leave it to a default.
    take_profit = raw.get("take_profit_pct")
    if take_profit is not None:
        if not _is_number(take_profit) or not 1 <= float(take_profit) <= 100:
            return _fail("Take-profit target must be between 1% and "
                         "100%.")
    if kind == "rex" and take_profit is None:
        return _fail("A rex rule set needs its take-profit target — "
                     "sell ALL at +13% from the buy, never a guess.")
    if kind == "atom" and take_profit is None:
        return _fail("An atom rule set needs its take-profit "
                     "target — sell ALL at +39% from the buy, "
                     "never a guess.")
    cleaned = {
        "version": RULE_VERSION,
        "kind": kind,
        "scan_sources": list(sources)
        if kind in ("trenches", "scanner", "gnat", "pit", "middy",
                    "rex", "atom")
        else [],
        "scan_interval_seconds": interval,
        "buy": {"metric": WINDOW_METRICS[window],
                "window_seconds": window,
                "threshold_pct": float(threshold),
                "pick": "strongest"},
        "sell_ladder": clean_ladder,
        "trailing_stop_pct": float(trailing),
        "rug_sell": clean_rug,
        "max_new_positions_per_scan": max_new,
    }
    if kind == "scanner" or clean_top10 is not None:
        cleaned["top10_rug"] = clean_top10
    if kind in ("trenches", "scanner", "gnat", "pit", "middy",
                    "rex", "atom"):
        cleaned["buy_filter"] = clean_filter
    if kind == "pit":
        cleaned["pit"] = clean_pit
    if kind == "scanner":
        cleaned["trending_ladder"] = clean_trending
        cleaned["regime"] = clean_regime
    if max_hold is not None:
        cleaned["max_hold_seconds"] = max_hold
    if take_profit is not None:
        cleaned["take_profit_pct"] = float(take_profit)
    return cleaned, None


def load_rules(bot):
    """Load a bot's rule set. Returns (rules, error).

    (None, None) means the bot has no custom rules — the loop uses the
    standard v1 signals. (None, error) means the stored rules are
    broken: the loop must make NO trades for that bot.
    """
    raw = None
    try:
        raw = bot["rules_json"]
    except (KeyError, TypeError, IndexError):
        raw = None
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None, None
    try:
        parsed = json.loads(raw)
    except (ValueError, TypeError):
        return None, "stored rules are not valid JSON"
    return validate_ruleset(parsed, bot=bot)


def _window_words(window_seconds: int) -> str:
    return {60: "1 minute", 180: "3 minutes", 300: "5 minutes",
            3600: "1 hour", 21600: "6 hours",
            86400: "24 hours"}.get(
                window_seconds, f"{window_seconds} seconds")


def summarize_rules(rules) -> str:
    """Plain-words summary of a rule set, for the UI and the agent."""
    if not rules:
        return "No custom rules — standard signals apply."
    buy = rules["buy"]
    lines = []
    if rules["kind"] == "trenches":
        sources = " and ".join(rules["scan_sources"])
        lines.append(
            f"Scan {sources} every {rules['scan_interval_seconds']} "
            f"seconds for new tokens.")
    elif rules["kind"] == "scanner":
        sources = " and ".join(rules["scan_sources"])
        lines.append(
            f"Scan {sources} every {rules['scan_interval_seconds']} "
            f"seconds for gainers, tracking improving coins.")
    elif rules["kind"] == "gnat":
        sources = " and ".join(rules["scan_sources"])
        lines.append(
            f"Scan {sources} every {rules['scan_interval_seconds']} "
            f"seconds for new tokens, checking the bonding curve "
            f"and buy pressure.")
    elif rules["kind"] == "pit":
        sources = " and ".join(rules["scan_sources"])
        lines.append(
            f"Scan {sources} every {rules['scan_interval_seconds']} "
            f"seconds for the top 5 movers, checking the bonding "
            f"curve and buy pressure.")
    elif rules["kind"] == "middy":
        sources = " and ".join(rules["scan_sources"])
        lines.append(
            f"Scan {sources} every {rules['scan_interval_seconds']} "
            f"seconds for gainers whose buys beat sells, "
            f"checking the safety gates.")
    elif rules["kind"] == "rex":
        sources = " and ".join(rules["scan_sources"])
        lines.append(
            f"Scan {sources} every {rules['scan_interval_seconds']} "
            f"seconds for coins spiking 5% in a minute.")
    elif rules["kind"] == "atom":
        sources = " and ".join(rules["scan_sources"])
        lines.append(
            f"Scan {sources} every {rules['scan_interval_seconds']} "
            f"seconds for fresh coins, verifying each one through "
            f"fast filters first and a deep check on the few "
            f"survivors — no coin is bought unverified.")
    else:
        lines.append(
            f"Watch your own coin list every "
            f"{rules['scan_interval_seconds']} seconds.")
    lines.append(
        f"Buy when a coin gains {buy['threshold_pct']}% in "
        f"{_window_words(buy['window_seconds'])}"
        f"{' (strongest gainer wins)' if rules['kind'] in ('trenches', 'scanner', 'gnat', 'pit', 'middy', 'rex', 'atom') else ''}"
        f"{' — the 3-minute gain is tracked from recorded prices, because the feed only gives 5-minute changes' if rules['kind'] in ('scanner', 'gnat') else ''}"
        f"{' — the 1-minute gain is tracked from recorded prices, because the feed only gives 5-minute changes' if rules['kind'] == 'rex' else ''}.")
    if rules["kind"] == "scanner":
        slow = "; ".join(
            f"sell {r['pct_of_position']:.0f}% at +{r['profit_pct']:.0f}% profit"
            for r in rules["sell_ladder"])
        lines.append(f"Slow market — sell ladder: {slow}.")
        trending = rules.get("trending_ladder") or []
        if trending:
            runner = "; ".join(
                f"sell {r['pct_of_position']:.0f}% at "
                f"+{r['profit_pct']:.0f}% profit"
                for r in trending)
            lines.append(
                f"Trending market — hold the runners: {runner}.")
        regime = rules.get("regime")
        if regime:
            lines.append(
                f"Market regime: trending when the 5-minute volume is "
                f"{regime['volume_surge_x']:.0f}x the average 5-minute "
                f"pace of the last hour, buys outnumber sells in the "
                f"last 5 minutes, and the 1-hour change is positive — "
                f"otherwise slow. (There is no social-media feed: "
                f"trending is judged from the price feed's volume and "
                f"buyers, never guessed.)")
    elif rules["kind"] == "middy":
        # The +1000% rung is the validator's required backstop, not
        # the take-profit — the momentum-gated exit below is the
        # real TP. Say so plainly instead of printing the rung as
        # if it were the profit plan.
        lines.append(
            "Sell ladder: none in effect — take profit is the "
            "momentum-gated exit below; the +1000% rung is a "
            "backstop that never fires first.")
    elif rules["kind"] in ("rex", "atom"):
        # Rex and Atom Agent print their own ladder note below
        # (the +1000% rung is a backstop, never the exit) — the
        # generic line would present the backstop as the
        # profit plan.
        pass
    elif rules["sell_ladder"]:
        ladder = "; ".join(
            f"sell {r['pct_of_position']:.0f}% at +{r['profit_pct']:.0f}% profit"
            for r in rules["sell_ladder"])
        lines.append(f"Sell ladder: {ladder}.")
    else:
        lines.append(
            "Sell ladder: none — exits on the rug sense, trailing "
            "stop and stop loss only.")
    if rules["kind"] not in ("pit", "atom"):
        # Pit has no trailing stop: its stop is measured from the
        # entry price, not from the peak — the pit lines below say
        # so instead. Atom Agent's trailing protection arms only
        # near take-profit — the atom lines below say so instead
        # of the generic always-on trailing line.
        lines.append(
            f"Sell everything if the price falls "
            f"{rules['trailing_stop_pct']}% below the highest price since "
            f"holding.")
    if rules["kind"] == "pit":
        pit = rules["pit"]
        lines.append(
            f"Pit exits, in order: stop loss {pit['stop_trigger_pct']:.1f}% "
            f"(a trigger, not a guaranteed fill — with 5% exit "
            f"slippage it can realize around "
            f"-{pit['stop_trigger_pct'] + 5.0:.1f}%), then breakeven "
            f"once the coin is up {pit['breakeven_trigger_pct']:.0f}% "
            f"(the stop moves to the entry price), then sell all on "
            f"a {pit['pullback_pct']:.0f}% or worse decline in "
            f"5 minutes, then the +12% take-profit above, then "
            f"close a flat coin (under {pit['flat_pct']:.1f}% "
            f"movement in 5 minutes — dead), then close any trade "
            f"older than {pit['max_hold_seconds'] // 60} minutes "
            f"that never hit +12% or the stop.")
        lines.append(
            f"Pit sizing: {pit['buy_size_sol']:.2f} SOL per trade "
            f"from a {pit['bankroll_sol']:.2f} SOL bankroll cap, "
            f"one coin open at a time. Daily-loss breaker: down "
            f"{pit['daily_loss_sol']:.3f} SOL in a day (about $5 "
            f"CAD) stops new buys until tomorrow.")
        lines.append(
            f"Pit entry: buys outnumber sells by at least "
            f"{pit['buy_ratio_min']:.0f}:1, 5-minute volume at "
            f"least 2x the hourly pace, bonding curve "
            f"{pit['curve_min_pct']:.0f}-"
            f"{pit['curve_max_pct']:.0f}% filled, and the top 5 "
            f"movers averaging at least "
            f"{pit['min_top5_avg_buys_5m']:.0f} buys in 5 minutes "
            f"or the bot sits out.")
    if rules["kind"] == "gnat":
        lines.append(
            "Take profit in tiers: sell 35% at +40% profit and move "
            "the stop on the rest to breakeven +2%; sell another 35% "
            "of the original position at +100% (2x); the remaining "
            "30% rides a trailing stop of 18% up to +250%, then 12% "
            "above +250%.")
        lines.append(
            "Time decay: if the coin is not at least +15% within "
            "90 seconds of buying, sell everything. Circuit "
            "breakers: no new buys for the rest of the day after "
            "2.0 SOL of realized losses, or after 4 losing trades "
            "in a row.")
    if rules["kind"] == "middy":
        lines.append(
            "Take profit sells ALL, in two tiers with a hard "
            "ceiling: a small take profit at +17% on coins Middy "
            "is done with; a higher window (25% to no more than "
            "37%) to secure more profit, held only while buys "
            "beat sells (any positive edge — no 75/25 ratio, no "
            "still-gaining check). "
            "At 37% the profit is secured immediately and Middy "
            "moves on — the ceiling, never hold past it, no "
            "exceptions: going higher exposes Middy to rugs and "
            "to others securing their profit.")
        lines.append(
            "Slow coins: a flat coin (5-minute change within +/-0.5%) "
            "sells all after 120 seconds; the hard stop fires first "
            "if it is hit. Daily-loss breaker: down 20% of the "
            "starting balance in realized losses stops new buys "
            "until tomorrow. Cooldown: after a losing close, the "
            "same coin cannot be re-bought for 5 minutes. Buy "
            "pace: at most 6 coins bought in any rolling hour — a "
            "cap, never a quota. Never rebuy: a coin this bot "
            "already bought once is never bought again, even if "
            "the last trade profited.")
    if rules["kind"] == "rex":
        # The +1000% rung is the validator's required backstop, not
        # the exit — the 60-second time cap below is the real exit.
        # Say so plainly instead of printing the rung as if it were
        # the profit plan.
        lines.append(
            "Sell ladder: none in effect — the exit is the 60-second "
            "time cap below; the +1000% rung is a backstop that "
            "never fires first.")
        lines.append(
            "Exit: sell ALL about 1 minute after the buy (60-second "
            "time cap — the loop ticks about every 30 seconds, so "
            "the exit lands 60-90 seconds after the buy), whatever "
            "the price — or sooner: sell ALL the moment the price "
            "declines from its peak since the buy, however small "
            "the pullback, or at +13% profit from the buy. The "
            "hard stop is 1% from entry; the 7% trailing stop "
            "never fires first, because any pullback from the "
            "peak exits on the peak-decline rule. Cooldown: after "
            "a losing close, the same coin cannot be re-bought "
            "for 30 minutes.")
    if rules["kind"] == "atom":
        # The +1000% rung is the validator's required backstop,
        # not the exit — the +39% sell-all below is the real
        # take-profit. Say so plainly.
        lines.append(
            "Sell ladder: none in effect — sell ALL at +39% "
            "profit (no ladder); the +1000% rung is a backstop "
            "that never fires first.")
        lines.append(
            "Entry verification: stage 1 fast filters (socials "
            "published, at least 25 buy transactions and buys at "
            "least 1.5x sells in 5 minutes, pair at most "
            "30 minutes old, not a copycat of an older or bigger "
            "coin in the same scan), then a deep check on the "
            "few survivors (filters re-verified, bonding curve "
            "10-70% filled, metadata present, top-10 holders "
            "under 15%). Anything unverifiable is never bought.")
        lines.append(
            "Exits: sell ALL at +39%, stop loss 10% from entry "
            "(a trigger, not a guaranteed fill — a rug can gap "
            "through it), time stop after 30 minutes without "
            "reaching +5%, and trailing protection that arms "
            "only once the peak reaches +25% (sell all on an 8% "
            "pullback from the peak). Breaker: 3 losses in a "
            "row stops the agent until you switch it back on.")
    rug = rules.get("rug_sell")
    if rug:
        window_words = _window_words(rug["window_seconds"])
        lines.append(
            f"Rug sell: sell everything if the price drops "
            f"{rug['drop_pct']:.0f}% in {window_words}, or falls "
            f"{rug['drop_5m_pct']:.0f}% in 5 minutes. This is "
            f"price-based — the feed cannot see the dev's wallet, so "
            f"it triggers on the price falling, not on the dev "
            f"selling.")
    top10 = rules.get("top10_rug")
    if top10:
        slow = top10.get("slow_climb_sell_pct", 50)
        concentration = top10.get("concentration_pct", 21)
        check_every = top10.get("check_interval_seconds", 15)
        slow_word = ""
        if slow:
            slow_word = (
                f" If that share keeps climbing slowly toward "
                f"{concentration:.0f}% (rising for 3 checks in a row), "
                f"sell {slow:.0f}% to lock profit as an early rug "
                f"warning.")
        lines.append(
            f"Top-10 wallets, checked every {check_every:.0f} seconds: "
            f"sell everything if the top 10 holders' combined holdings "
            f"drop {top10['drop_pct']:.0f}% from the peak since holding "
            f"— the big holders dumping — or if their share of all "
            f"tokens reaches {concentration:.0f}%.{slow_word} "
            f"The proceeds stay in SOL.")
    buy_filter = rules.get("buy_filter")
    if buy_filter and rules["kind"] in ("trenches", "scanner", "gnat",
                                        "pit", "middy", "atom"):
        mcap = buy_filter.get("min_market_cap_usd", 0.0)
        max_mcap = buy_filter.get("max_market_cap_usd", 0.0)
        turnover = buy_filter.get("min_turnover_ratio", 0.0) or 0.0
        if rules["kind"] == "middy" and turnover:
            # The flat floors are gone (2026-11-26): turnover
            # replaces them — state the ratio, never a $ volume
            # or mcap floor that no longer applies.
            lines.append(
                f"Buy filter — only buy a real signal: a 5-minute "
                f"turnover (volume / market cap) of at least "
                f"{float(turnover):.2f}"
                f"{', buys outnumbering sells in the last 5 minutes' if buy_filter['require_buy_dominance'] else ''}, "
                f"and a signal of at least {buy_filter['min_signal_pct']:.1f}%. "
                f"A coin missing any of that is skipped, never bought on a guess.")
        else:
            mcap_clause = (f", and a market cap of at least ${mcap:,.0f}"
                           if mcap else "")
            lines.append(
                f"Buy filter — only buy a real signal: at least "
                f"${buy_filter['min_volume_5m_usd']:,.0f} of volume in the "
                f"last 5 minutes"
                f"{', buys outnumbering sells in the last 5 minutes' if buy_filter['require_buy_dominance'] else ''}, "
                f"and a signal of at least {buy_filter['min_signal_pct']:.1f}%"
                f"{mcap_clause}"
                f"{f', and at most ${max_mcap:,.0f}' if max_mcap else ''}. "
                f"A coin missing any of that is skipped, never bought on a guess.")
    lines.append(
        f"At most {rules['max_new_positions_per_scan']} new position(s) "
        f"per scan.")
    return "\n".join(lines)
