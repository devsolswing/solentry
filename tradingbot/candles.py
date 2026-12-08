"""Candlestick (OHLC) charts: building candles from price points and
rendering them as SVG.

One module serves both charts in the app:
  * the coin detail chart (Page 5) — candles from the live feed's
    recorded ticks for the mint;
  * the homepage portfolio chart (Page 3) — candles from the recorded
    portfolio snapshots only.

A candle is a real bucket of real points: open is the first price in
the bucket, close the last, high/low the extremes. A bucket with a
single point is a valid candle (open = high = low = close) — it is a
real recorded value, not an invented one. Empty input builds no
candles at all: the page says the candles are still building (or
there is no data yet) instead of drawing a made-up chart. A chart
needs at least two candles to draw; one candle is a dot, not a
chart.

The line ("regular") view is drawn from the SAME candles — a
polyline through the closes — so the two views can never disagree
about the price.
"""

from __future__ import annotations

import math
from datetime import datetime, timezone

# --- candle intervals -----------------------------------------------------
# Homepage portfolio chart: snapshots are recorded about once a
# minute, so the interval is chosen per range to give a readable
# number of candles (roughly 12-60). "all" uses 1-day candles unless
# the span is over a year, when it uses 1-week candles.
HOME_INTERVALS = {
    "1h": 300, "1d": 3600, "1w": 21600, "1mo": 86400, "1y": 604800,
    "all": 86400,
}
HOME_INTERVALS_LONG_SPAN = 604800
# Coin detail page, pump.fun mints: candles are built only from the
# live feed's recorded ticks, so short ranges get short candles (a
# 1-minute candle fills from the 5-second mint poll).
MINT_INTERVALS = {
    "24h": 60, "1d": 60, "1w": 900, "1m": 3600, "1y": 86400, "all": 86400,
}

_FMT = "%Y-%m-%dT%H:%M:%SZ"


def _parse_ts(value) -> float | None:
    if not value:
        return None
    try:
        return datetime.strptime(value, _FMT).replace(
            tzinfo=timezone.utc).timestamp()
    except (ValueError, TypeError):
        return None


def normalize_points(points: list) -> list:
    """Price points to {"ts": ms_since_epoch, "price": float},
    oldest first. Accepts CoinGecko-style {"ts", "price"} and
    snapshot-style {"created_at", "total_value_usd"} rows. A point
    with no usable time or price is dropped, never guessed; the
    result is sorted oldest first."""
    out = []
    for p in points or []:
        if not isinstance(p, dict):
            continue
        ts = p.get("ts")
        if ts is None:
            ts = _parse_ts(p.get("created_at"))
            if ts is not None:
                ts = int(ts * 1000)
        try:
            price = float(p.get("price", p.get("total_value_usd")))
            ts = int(ts)
        except (TypeError, ValueError):
            continue
        if ts is None or not math.isfinite(price):
            continue
        out.append({"ts": ts, "price": price})
    out.sort(key=lambda item: item["ts"])
    return out


def interval_for_home(range_key: str, span_seconds: float | None = None
                      ) -> int:
    """Candle interval (seconds) for the homepage portfolio chart."""
    if range_key == "all" and span_seconds is not None \
            and span_seconds > 365 * 86400:
        return HOME_INTERVALS_LONG_SPAN
    return HOME_INTERVALS.get(range_key, 86400)


def interval_for_mint(range_key: str) -> int:
    """Candle interval (seconds) for a mint's live-tick candles."""
    return MINT_INTERVALS.get(range_key, 60)


def build_candles(points: list, interval_seconds: int) -> list:
    """OHLC candles from price points: [{"ts", "open", "high",
    "low", "close"}], oldest first. `points` is
    {"ts": ms, "price": float} (or snapshot rows — see
    normalize_points). `interval_seconds` buckets the points by
    their timestamp; a point exactly on a bucket edge starts the new
    bucket. A bucket with one point is a real candle
    (open = high = low = close). Empty input returns []."""
    interval_seconds = int(interval_seconds)
    if interval_seconds <= 0:
        raise ValueError("interval_seconds must be positive")
    ticks = normalize_points(points)
    if not ticks:
        return []
    interval_ms = interval_seconds * 1000
    candles = []
    current = None
    for tick in ticks:
        bucket = (tick["ts"] // interval_ms) * interval_ms
        if current is None or current["ts"] != bucket:
            current = {"ts": bucket, "open": tick["price"],
                       "high": tick["price"], "low": tick["price"],
                       "close": tick["price"]}
            candles.append(current)
        else:
            current["high"] = max(current["high"], tick["price"])
            current["low"] = min(current["low"], tick["price"])
            current["close"] = tick["price"]
    return candles


def interval_label(interval_seconds: int) -> str:
    """Plain-words label for a candle interval ("1 minute",
    "30 minutes", "4 hours", "4 days")."""
    seconds = int(interval_seconds)
    if seconds < 60:
        return f"{seconds} seconds"
    if seconds < 3600:
        minutes = seconds // 60
        return f"{minutes} minute" + ("s" if minutes != 1 else "")
    if seconds < 86400:
        hours = seconds // 3600
        return f"{hours} hour" + ("s" if hours != 1 else "")
    days = seconds // 86400
    return f"{days} day" + ("s" if days != 1 else "")


# --- SVG rendering --------------------------------------------------------
# Same frame as pnl.chart_svg (640x200, black, gold border) so the
# candle and line views sit in the same box. Up candles are the
# app's green, down candles its red — data colours only.

def _fmt_axis_price(value: float) -> str:
    """Significant-figure price for a chart axis label: 3 significant
    figures, the same rule as the live price readout (live.js
    fmtPrice) — a $0.00000205 coin reads $0.00000205 on the axis,
    never $0.00. Non-numbers read "—", never a guess."""
    try:
        v = float(value)
    except (TypeError, ValueError):
        return "—"
    if not math.isfinite(v):
        return "—"
    if v == 0:
        return "$0"
    decimals = math.floor(-math.log10(abs(v))) + 3
    decimals = max(2, min(12, decimals))
    return f"${v:,.{decimals}f}"


def _fmt_time_label(ts_ms: int, span_seconds: float) -> str:
    """One time-axis label for a candle bucket: the hour ("4 AM")
    when the chart spans two days or less, the date ("Dec 08")
    for longer spans. UTC, like every timestamp in this app."""
    dt = datetime.fromtimestamp(ts_ms / 1000.0, tz=timezone.utc)
    if span_seconds <= 2 * 86400:
        return dt.strftime("%I %p").lstrip("0")
    return dt.strftime("%b %d")


# --- SVG rendering --------------------------------------------------------
# Same frame as pnl.chart_svg (640x200, black, gold border) so the
# candle and line views sit in the same box. Up candles are the
# app's green, down candles its red — data colours only.

def _frame(candles: list, width: int, height: int, unit: str,
           axes: bool = False):
    """(t0, t1, v0, v1, pad_x, pad_y, plot_w, plot_h, slot_w, span_t,
    span_v, pad_right, pad_bottom) for the shared candle/line
    geometry, or None when there is nothing to draw (fewer than two
    candles). With axes=True the plot leaves a right gutter for
    price labels and a bottom gutter for time labels; otherwise the
    gutters equal the left/top padding and the geometry is exactly
    as before."""
    if len(candles) < 2:
        return None
    t0 = candles[0]["ts"]
    t1 = candles[-1]["ts"]
    values = []
    for c in candles:
        values.extend((c["high"], c["low"]))
    v0, v1 = min(values), max(values)
    span_t = (t1 - t0) or 1
    span_v = (v1 - v0) or (abs(v1) * 0.001 or 1.0)
    pad_x, pad_y = 8, 12
    pad_right = 78 if axes else pad_x
    pad_bottom = 22 if axes else pad_y
    plot_w = width - pad_x - pad_right
    plot_h = height - pad_y - pad_bottom
    slot_w = plot_w / len(candles)
    return (t0, t1, v0, v1, pad_x, pad_y, plot_w, plot_h, slot_w,
            span_t, span_v, pad_right, pad_bottom)


def candles_svg(candles: list, width: int = 640, height: int = 200,
                unit: str = "$", axes: bool = False) -> str:
    """A candlestick SVG from OHLC candles, oldest first. Empty
    string when there are fewer than two candles — the page says so
    instead of drawing a one-candle chart. With axes=True (coin
    detail page) the SVG also draws a right price axis (6 levels,
    significant-figure labels, light gridlines) and a bottom time
    axis (up to 6 labels) — all from the same candles, so the axes
    can never disagree with the chart. Without axes the two corner
    labels are drawn exactly as before."""
    frame = _frame(candles, width, height, unit, axes=axes)
    if frame is None:
        return ""
    (t0, t1, v0, v1, pad_x, pad_y, plot_w, plot_h, slot_w,
     span_t, span_v, pad_right, _pad_bottom) = frame

    def _y(v):
        return pad_y + (1 - (v - v0) / span_v) * plot_h

    body_w = max(2.0, slot_w * 0.6)
    parts = []
    if axes:
        # Price gridlines + right-side labels first, so the
        # candles draw over them.
        for j in range(6):
            v = v0 + (v1 - v0) * j / 5
            y = _y(v)
            parts.append(
                f'<line x1="{pad_x}" y1="{y:.1f}" '
                f'x2="{pad_x + plot_w:.1f}" y2="{y:.1f}" '
                f'stroke="#262626" stroke-width="1"/>')
    for i, c in enumerate(candles):
        cx = pad_x + (i + 0.5) * slot_w
        up = c["close"] >= c["open"]
        colour = "#4ade80" if up else "#f87171"
        y_high = _y(c["high"])
        y_low = _y(c["low"])
        y_open = _y(c["open"])
        y_close = _y(c["close"])
        top = min(y_open, y_close)
        bottom = max(y_open, y_close)
        if bottom - top < 1.0:
            bottom = top + 1.0  # a flat candle still draws a body
        parts.append(
            f'<line x1="{cx:.1f}" y1="{y_high:.1f}" x2="{cx:.1f}" '
            f'y2="{y_low:.1f}" stroke="{colour}" stroke-width="1.5"/>'
            f'<rect x="{cx - body_w / 2:.1f}" y="{top:.1f}" '
            f'width="{body_w:.1f}" height="{bottom - top:.1f}" '
            f'fill="{colour}"/>')
    if axes:
        # Right price axis labels, then the bottom time axis.
        for j in range(6):
            v = v0 + (v1 - v0) * j / 5
            y = _y(v)
            parts.append(
                f'<text x="{width - 4}" y="{y + 4:.1f}" fill="#aaa" '
                f'font-size="11" text-anchor="end">'
                f'{_fmt_axis_price(v)}</text>')
        span_seconds = (t1 - t0) / 1000.0
        n = len(candles)
        idxs = sorted({round(j * (n - 1) / 5) for j in range(6)})
        prev_label = None
        for i in idxs:
            cx = pad_x + (i + 0.5) * slot_w
            # Keep the centred label inside the plot (a label on
            # the first or last candle would otherwise clip).
            lx = min(max(cx, 24), width - pad_right - 24)
            label = _fmt_time_label(candles[i]["ts"], span_seconds)
            if label == prev_label:
                # A short span can put every tick in one hour —
                # repeating the same label six times is noise.
                continue
            prev_label = label
            parts.append(
                f'<text x="{lx:.1f}" y="{height - 6}" fill="#aaa" '
                f'font-size="11" text-anchor="middle">{label}</text>')
        labels = ""
    else:
        labels = (
            f'<text x="{pad_x}" y="{pad_y - 2}" fill="#aaa" '
            f'font-size="11">{unit}{v1:,.2f}</text>'
            f'<text x="{pad_x}" y="{height - 2}" fill="#aaa" '
            f'font-size="11">{unit}{v0:,.2f}</text>')
    return (
        f'<svg viewBox="0 0 {width} {height}" width="100%" '
        f'role="img" aria-label="Candlestick chart" '
        f'style="background:#000;border:1px solid #ffb300;'
        f'border-radius:8px">'
        + "".join(parts) + labels +
        f'</svg>')


def overlay_svg(candles: list, width: int = 640, height: int = 260,
                unit: str = "SOL ", decimals: int = 4) -> str:
    """Candlesticks with the closing-price line drawn OVER them in
    one SVG: the candle bodies show each bucket's range, the gold
    line joins the closes, so the two can never disagree — both
    are drawn from the SAME candles, same frame, same scale.
    Empty string when there are fewer than two candles, exactly
    like the separate views. Axis labels are the highest/lowest
    value in the candles shown, in `unit` with `decimals` places
    (SOL balances need 4 decimals; a 2-decimal SOL axis would
    round a 0.0250 SOL wallet to 0.03)."""
    frame = _frame(candles, width, height, unit)
    if frame is None:
        return ""
    (t0, _t1, v0, v1, pad_x, pad_y, _plot_w, plot_h, slot_w,
     span_t, span_v, _pad_right, _pad_bottom) = frame

    def _y(v):
        return pad_y + (1 - (v - v0) / span_v) * plot_h

    def _xy(i, v):
        x = pad_x + (i + 0.5) * slot_w
        return f"{x:.1f},{_y(v):.1f}"

    body_w = max(2.0, slot_w * 0.6)
    parts = []
    for i, c in enumerate(candles):
        cx = pad_x + (i + 0.5) * slot_w
        up = c["close"] >= c["open"]
        colour = "#4ade80" if up else "#f87171"
        y_high = _y(c["high"])
        y_low = _y(c["low"])
        y_open = _y(c["open"])
        y_close = _y(c["close"])
        top = min(y_open, y_close)
        bottom = max(y_open, y_close)
        if bottom - top < 1.0:
            bottom = top + 1.0  # a flat candle still draws a body
        parts.append(
            f'<line x1="{cx:.1f}" y1="{y_high:.1f}" x2="{cx:.1f}" '
            f'y2="{y_low:.1f}" stroke="{colour}" stroke-width="1.5"/>'
            f'<rect x="{cx - body_w / 2:.1f}" y="{top:.1f}" '
            f'width="{body_w:.1f}" height="{bottom - top:.1f}" '
            f'fill="{colour}"/>')
    closes = [c["close"] for c in candles]
    line = " ".join(_xy(i, v) for i, v in enumerate(closes))
    return (
        f'<svg viewBox="0 0 {width} {height}" width="100%" '
        f'role="img" aria-label="Candlestick chart with closing-price line" '
        f'style="background:#000;border:none;border-radius:8px">'
        + "".join(parts) +
        f'<polyline points="{line}" fill="none" stroke="#ffd700" '
        f'stroke-width="2"/>'
        f'<text x="{pad_x}" y="{pad_y - 2}" fill="#aaa" font-size="11">'
        f'{unit}{v1:,.{decimals}f}</text>'
        f'<text x="{pad_x}" y="{height - 2}" fill="#aaa" font-size="11">'
        f'{unit}{v0:,.{decimals}f}</text>'
        f'</svg>')

def line_svg(candles: list, width: int = 640, height: int = 200,
             unit: str = "$") -> str:
    """The "regular" line chart from the SAME candles — a polyline
    through the closes. Empty string when there are fewer than two
    candles, exactly like the candle view."""
    frame = _frame(candles, width, height, unit)
    if frame is None:
        return ""
    (t0, _t1, v0, v1, pad_x, pad_y, _plot_w, plot_h, slot_w,
     span_t, span_v, _pad_right, _pad_bottom) = frame

    def _xy(i, v):
        x = pad_x + (i + 0.5) * slot_w
        y = pad_y + (1 - (v - v0) / span_v) * plot_h
        return f"{x:.1f},{y:.1f}"

    closes = [c["close"] for c in candles]
    line = " ".join(_xy(i, v) for i, v in enumerate(closes))
    first = _xy(0, closes[0])
    last = _xy(len(closes) - 1, closes[-1])
    return (
        f'<svg viewBox="0 0 {width} {height}" width="100%" '
        f'role="img" aria-label="Price chart" '
        f'style="background:#000;border:1px solid #ffb300;'
        f'border-radius:8px">'
        f'<polyline points="{line}" fill="none" stroke="#ffd700" '
        f'stroke-width="2"/>'
        f'<circle cx="{first.split(",")[0]}" cy="{first.split(",")[1]}" '
        f'r="3" fill="#ffd700"/>'
        f'<circle cx="{last.split(",")[0]}" cy="{last.split(",")[1]}" '
        f'r="3" fill="#ffd700"/>'
        f'<text x="{pad_x}" y="{pad_y - 2}" fill="#aaa" font-size="11">'
        f'{unit}{v1:,.2f}</text>'
        f'<text x="{pad_x}" y="{height - 2}" fill="#aaa" font-size="11">'
        f'{unit}{v0:,.2f}</text>'
        f'</svg>')
