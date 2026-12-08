"""Trade ledger: every trade (buy and sell, paper and real) is
recorded with a unique 8-digit trade ID and a timestamp, so a bot's
win/loss record can be reviewed and builderBot can adjust its rules
when it is losing.

One row per fill:
  trade_id    unique 8-digit ID (same pattern as the signing bot's
              support ID — random 10000000-99999999, UNIQUE, retries
              on collision)
  user_id     owner
  bot_id      the bot that traded (NULL for a manual buy/sell)
  coin        coin id or token mint
  side        'buy' or 'sell'
  amount      tokens bought/sold
  price       USD price at the time of the trade
  total_usd   amount * price (the USD value of the fill)
  pnl_usd     USD profit/loss on a sell (vs the position's average
              cost), NULL on a buy — a buy has no P&L yet
  win         1 when pnl_usd > 0, 0 when pnl_usd < 0, NULL otherwise
              (a buy, or a break-even sell, is neither a win nor a
              loss)
  exit_reason why the position exited (stop loss, trailing stop, sell
              ladder, rug sell, top-10 dump, manual sell, ...)
  mode        'paper' or 'real'
  created_at  UTC timestamp of the fill

For real trades the USD figures use the USD price the loop saw at
trade time; the on-chain SOL actually spent/received and the full
transaction signature are recorded here too (signature, sol_amount),
so round-trip friction can be measured from the ledger alone. Both
are NULL for paper trades and for rows recorded before the columns
existed.
"""

from __future__ import annotations

import sqlite3

from .signing_bot import generate_support_id


def record_trade(db: sqlite3.Connection, user_id: int,
                 bot_id: int | None, coin: str, side: str,
                 amount: float, price: float, total_usd: float,
                 pnl_usd: float | None = None, exit_reason: str | None = None,
                 mode: str = "paper", now: str | None = None,
                 signature: str | None = None,
                 sol_amount: float | None = None,
                 preset_version: str | None = None) -> str:
    """Insert one ledger row and return its 8-digit trade ID. Retries
    with a fresh ID on a (rare) collision. Never raises for a
    collision — a ledger write that fails would hide a trade, so the
    caller keeps its own error handling for anything else.

    `signature` is the full on-chain transaction signature (never a
    truncated prefix) and `sol_amount` the executed SOL — spent on a
    buy, received on a sell — both from the executor's confirmed
    transaction. Both are None for paper trades (no chain, no
    signature) and for rows recorded before the columns existed.

    `preset_version` is the preset version the trade ran under
    (Pit Sweeper name-tag number, e.g. '1.0') — the per-version win
    rate / P&L tag. When None and the bot has a version on its row,
    the bot's current version is read instead, so paper buys/sells
    recorded through paper.py (which never sees a version) are
    still tagged. None for manual trades and rows from before the
    column existed."""
    from datetime import datetime, timezone
    now = now or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    # The column is NOT NULL: a buy has no exit reason, so store ''.
    exit_reason = exit_reason or ""
    win = None
    if pnl_usd is not None:
        if pnl_usd > 0:
            win = 1
        elif pnl_usd < 0:
            win = 0
    if preset_version is None and bot_id is not None:
        try:
            row = db.execute(
                "SELECT preset_version FROM bots WHERE id = ?",
                (bot_id,)).fetchone()
            if row is not None and row["preset_version"]:
                preset_version = row["preset_version"]
        except Exception:
            preset_version = None
    for _attempt in range(5):
        trade_id = generate_support_id()
        try:
            db.execute(
                "INSERT INTO trade_ledger (trade_id, user_id, bot_id, "
                "coin, side, amount, price, total_usd, pnl_usd, win, "
                "exit_reason, mode, created_at, signature, sol_amount, "
                "preset_version) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (trade_id, user_id, bot_id, coin, side, amount, price,
                 total_usd, pnl_usd, win, exit_reason, mode, now,
                 signature, sol_amount, preset_version))
            db.commit()
            return trade_id
        except sqlite3.IntegrityError:
            continue
    raise RuntimeError("could not allocate a unique trade ID")


def bot_wl_summary(db: sqlite3.Connection, bot_id: int) -> dict:
    """Wins, losses, win rate and net P&L for one bot, from its
    closed sells. A break-even sell counts as neither. Win rate is
    wins / (wins + losses); a bot with no closed sells has no rate."""
    rows = db.execute(
        "SELECT pnl_usd, win FROM trade_ledger "
        "WHERE bot_id = ? AND side = 'sell' AND pnl_usd IS NOT NULL",
        (bot_id,)).fetchall()
    wins = sum(1 for r in rows if r["win"] == 1)
    losses = sum(1 for r in rows if r["win"] == 0)
    net = sum(float(r["pnl_usd"]) for r in rows)
    decided = wins + losses
    return {
        "trades": len(rows),
        "wins": wins,
        "losses": losses,
        "win_rate": (wins / decided) if decided else None,
        "net_pnl_usd": net,
    }


def bot_24h_pnl(db: sqlite3.Connection, bot_id: int,
                sol_price_usd: float | None) -> dict:
    """Realized 24h P&L for one bot, in SOL, from its closed sells.

    The P&L itself is the ledger's pnl_usd — on real sells that
    figure is computed from the EXECUTED on-chain SOL amounts
    (proceeds minus executed cost basis; see silent_loop), never
    from a mark price; paper rows are simulated ledger math
    (paper has no chain). It is converted to SOL at the live SOL
    price only for display. Returns {"sol": float|None, "trades":
    int}: "trades" is the closed sells in the last 24h; "sol" is
    None when there are none, or when no live SOL price exists —
    a stale price is "no data", never a converted guess."""
    from datetime import datetime, timedelta, timezone
    since = (datetime.now(timezone.utc) - timedelta(hours=24)).strftime(
        "%Y-%m-%dT%H:%M:%SZ")
    rows = db.execute(
        "SELECT pnl_usd FROM trade_ledger WHERE bot_id = ? "
        "AND side = 'sell' AND pnl_usd IS NOT NULL "
        "AND created_at >= ?", (bot_id, since)).fetchall()
    trades = len(rows)
    if trades == 0:
        return {"sol": None, "trades": 0}
    if sol_price_usd is None or sol_price_usd <= 0:
        return {"sol": None, "trades": trades}
    net_usd = sum(float(r["pnl_usd"]) for r in rows)
    return {"sol": net_usd / sol_price_usd, "trades": trades}


def kind_wl_summary(db: sqlite3.Connection, category: str,
                    mode: str | None = None) -> dict:
    """Site-wide wins, losses, win rate and net P&L for one preset
    kind — every copy of that preset, all users summed. Counts
    only: no user ids, no per-user rows, no keys, no personal
    data — the aggregate can never be traced back to one user's
    bot. `mode` narrows to 'paper' or 'real' when given (the
    Middy card shows paper only — verified paper results, never
    presented as real profit). A win/loss counts when a position
    closes: the ledger row for a real sell carries the signer
    bot's executed-transaction record (the on-chain signature and
    the SOL actually spent/received), so the counts come from the
    signer bot's executed transactions, not from any preset bot's
    own bookkeeping. Paper rows are ledger math (no chain, no
    signature). A break-even sell counts as neither."""
    query = (
        "SELECT t.pnl_usd, t.win, t.bot_id FROM trade_ledger t "
        "JOIN bots b ON b.id = t.bot_id "
        "WHERE b.category = ? AND t.side = 'sell' "
        "AND t.pnl_usd IS NOT NULL")
    params: list = [category]
    if mode is not None:
        query += " AND t.mode = ?"
        params.append(mode)
    rows = db.execute(query, params).fetchall()
    wins = sum(1 for r in rows if r["win"] == 1)
    losses = sum(1 for r in rows if r["win"] == 0)
    net = sum(float(r["pnl_usd"]) for r in rows)
    decided = wins + losses
    return {
        "trades": len(rows),
        "wins": wins,
        "losses": losses,
        "win_rate": (wins / decided) if decided else None,
        "net_pnl_usd": net,
        "bots": len({r["bot_id"] for r in rows}),
    }


def user_preset_wl_summary(db: sqlite3.Connection, user_id: int,
                           category: str, kind: str) -> dict:
    """Wins, losses, win rate and net P&L for ONE preset kind, for
    ONE user only — the signed-in user's own bots of that preset,
    paper + real combined (no mode filter: James, 2026-12-08).
    A preset is identified by its bots.category plus the
    rules_json kind: the two 'Memecoin build' presets share a
    category, so category alone would lump Trenches and Rex
    together — the kind ('trenches' vs 'rex') splits them. Clyde
    and Scanner share the kind 'scanner' but differ in category,
    so the pair is unique for every preset. Only the signed-in
    user's own trades are counted — never site-wide:
    kind_wl_summary sums all users and must NOT be used for a
    user's own stats. Same counting convention as
    bot_wl_summary: a closed sell counts, win=1 is a win, win=0
    is a loss, a break-even sell counts as neither; win rate is
    wins / (wins + losses), None when nothing is decided."""
    rows = db.execute(
        "SELECT t.pnl_usd, t.win FROM trade_ledger t "
        "JOIN bots b ON b.id = t.bot_id "
        "WHERE t.user_id = ? AND b.user_id = ? AND b.category = ? "
        "AND b.rules_json LIKE ? AND t.side = 'sell' "
        "AND t.pnl_usd IS NOT NULL",
        (user_id, user_id, category, '%"kind": "' + kind + '"%')
        ).fetchall()
    wins = sum(1 for r in rows if r["win"] == 1)
    losses = sum(1 for r in rows if r["win"] == 0)
    net = sum(float(r["pnl_usd"]) for r in rows)
    decided = wins + losses
    return {
        "trades": len(rows),
        "wins": wins,
        "losses": losses,
        "win_rate": (wins / decided) if decided else None,
        "net_pnl_usd": net,
    }


def version_wl_summary(db: sqlite3.Connection, bot_id: int) -> list:
    """Win rate and net P&L per preset version for one bot, from
    its closed sells — so v1.1 can be compared against v1.0 on
    real results. One row per version that has closed sells,
    oldest version first (by first trade, not by the version
    string — '1.10' must not sort before '1.2'). Rows with no
    version (trades from before versions existed) group under
    'unversioned'. Each row is the bot_wl_summary shape plus the
    version string."""
    rows = db.execute(
        "SELECT COALESCE(NULLIF(preset_version, ''), 'unversioned') "
        "AS version, pnl_usd, win, id FROM trade_ledger "
        "WHERE bot_id = ? AND side = 'sell' AND pnl_usd IS NOT NULL",
        (bot_id,)).fetchall()
    by_version: dict = {}
    for r in rows:
        entry = by_version.setdefault(r["version"], {
            "version": r["version"], "trades": 0, "wins": 0,
            "losses": 0, "net_pnl_usd": 0.0, "first_id": r["id"]})
        entry["trades"] += 1
        if r["win"] == 1:
            entry["wins"] += 1
        elif r["win"] == 0:
            entry["losses"] += 1
        entry["net_pnl_usd"] += float(r["pnl_usd"])
        entry["first_id"] = min(entry["first_id"], r["id"])
    out = []
    for entry in sorted(by_version.values(),
                        key=lambda e: e["first_id"]):
        decided = entry["wins"] + entry["losses"]
        entry["win_rate"] = (entry["wins"] / decided) if decided else None
        del entry["first_id"]
        out.append(entry)
    return out


def recent_trades(db: sqlite3.Connection, bot_id: int,
                  limit: int = 20) -> list:
    """Most recent ledger rows for one bot, newest first."""
    return db.execute(
        "SELECT * FROM trade_ledger WHERE bot_id = ? "
        "ORDER BY id DESC LIMIT ?", (bot_id, limit)).fetchall()


def user_recent_trades(db: sqlite3.Connection, user_id: int,
                       limit: int = 20) -> list:
    """Most recent ledger rows for one user, newest first."""
    return db.execute(
        "SELECT * FROM trade_ledger WHERE user_id = ? "
        "ORDER BY id DESC LIMIT ?", (user_id, limit)).fetchall()
