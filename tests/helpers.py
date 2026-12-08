"""Shared test harness: temp DB, test secrets, csrf helpers."""

from __future__ import annotations

import os
import re

from tradingbot import create_app
from tradingbot.config import Config

TEST_SESSION_SECRET = "test-session-secret-" + "x" * 40
TEST_ENCRYPTION_KEY = "ab" * 32  # 64 hex chars -> 32 bytes
# Throwaway fee/donation recipient for tests ONLY: a valid base58
# 32-byte address with no real wallet behind it (the keypair was
# generated once to produce the address and discarded). Never a
# real address — no real wallet address ever appears in tests.
TEST_FEE_RECIPIENT = "4XWpRuKMH5uVGiXkvV5PSKSBi36dBQVSy9QJ59Kvda7Q"


def make_config(tmpdir: str) -> Config:
    env = {
        "SESSION_SECRET": TEST_SESSION_SECRET,
        "ENCRYPTION_KEY": TEST_ENCRYPTION_KEY,
        "NETWORK": "devnet",
        "DATABASE_PATH": os.path.join(tmpdir, "test.db"),
        "PAPER_START_CASH": "100",
        "FEE_RECIPIENT_PUBKEY": TEST_FEE_RECIPIENT,
    }
    return Config(env=env)


def make_client(tmpdir: str):
    app = create_app(make_config(tmpdir))
    app.testing = True
    return app, app.test_client()


def csrf(client, path: str) -> str:
    """Fetch a page and pull the csrf token out of its forms.

    Follows redirects: a helper that fetches a page for its token
    should land on the page, not on the redirect in front of it
    (the old /coins/<id> URL redirects to the coin detail page
    now, and the token lives in the detail page's forms)."""
    resp = client.get(path, follow_redirects=True)
    html = resp.get_data(as_text=True)
    m = re.search(r'name="csrf_token" value="([0-9a-f]+)"', html)
    assert m, f"no csrf token on {path}"
    return m.group(1)


def signup(client, username: str, password: str = "password123",
           email: str | None = None):
    """One-step signup: POST /signup creates the account directly
    and signs the user in (302 to /wallet on success, or the first
    response when the signup itself was refused). No email is
    collected any more (owner, 2026-11-20) — the `email` argument
    is accepted for call-site compatibility and ignored."""
    token = csrf(client, "/signup")
    return client.post("/signup", data={
        "csrf_token": token, "username": username, "password": password,
    }, follow_redirects=False)


def login(client, username: str, password: str = "password123"):
    token = csrf(client, "/login")
    return client.post("/login", data={
        "csrf_token": token, "username": username, "password": password,
    }, follow_redirects=False)


def grant_fuel(db, user_id: int, trades: int) -> int:
    """Credit package fuel directly (test shortcut for a completed
    $GATE package purchase): writes a completed purchase row for
    the matching bundle (or a custom row when no bundle matches)
    and returns the ledger-truth balance. $GATE held outside the
    app never becomes fuel — only this path creates credits."""
    from tradingbot import gate_fuel as gate_fuel_mod

    for bundle in gate_fuel_mod.bundles():
        if bundle["trades"] == trades:
            gate_fuel_mod.credit_purchase(
                db, user_id, bundle, 0, "test-buy", "test-purchase")
            return gate_fuel_mod.get_fuel(db, user_id)["trades_remaining"]
    db.execute(
        "INSERT INTO gate_fuel_purchases (user_id, bundle_id, coins, "
        "trades, sol_paid, send_signature, status) VALUES "
        "(?, 'test', ?, ?, 0, 'test-purchase', 'completed')",
        (user_id, trades * 10_000, trades))
    db.commit()
    return gate_fuel_mod.get_fuel(db, user_id)["trades_remaining"]
