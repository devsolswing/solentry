"""Entry point: python run.py (Railway start command)."""

import logging
import os

from tradingbot import create_app
from tradingbot.config import Config

if __name__ == "__main__":
    # Railway only shows WARNING and above without this — every
    # log.info line (connect attempts, subscription
    # confirmations, refreshes, liveness probes) was invisible,
    # which is why the Dec 6 stall was undiagnosable from the
    # logs. INFO here so the stream's own diagnostics reach
    # Railway.
    logging.basicConfig(level=logging.INFO)
    cfg = Config()
    cfg.require_secrets()
    app = create_app(cfg)
    if cfg.live_feed_enabled:
        from tradingbot.livefeed import start_feed

        start_feed(app)
        # Helius curve stream (free WSS): live prices for held +
        # watched mints straight off the chain. No key = off, and
        # the app runs on the DexScreener poll exactly as before.
        from tradingbot.streaming import start_helius_stream

        # Kept on the app so the silent loop's Watchdog can read
        # stream liveness (monitoring only — a quiet stream never
        # trips the breaker on its own; the chain backup covers
        # prices while it reconnects).
        app.config["HELIUS_STREAM"] = start_helius_stream(app)
    if cfg.silent_loop_enabled:
        from tradingbot.silent_loop import start_background_loop

        start_background_loop(app)
    # threaded=True: a WebSocket client holds its connection open, so
    # the server must serve other requests on other threads.
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "8000")),
            threaded=True)
