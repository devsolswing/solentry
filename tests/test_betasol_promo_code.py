"""betasol promo code tests (James, 2026-12-10).

betasol grants 30 trades, once per account, and expires at the
end of Sunday 2027-01-24 (45 days after it was ordered). It is
also one-per-device/IP (device_ip_once): a second account on the
same device (same device-token cookie) or the same network (same
client IP) is refused — so making a new account does not mint
more free trades. The rule is a deterrent, not a wall: clearing
the cookie makes a new device, and a shared household/mobile IP
can also block an innocent second person — the tests below pin
the intended behaviour, not bulletproofing.

BetaGate1994 and "Still on the gate" are untouched by the new
rule: no expiry, no device/IP check, same grants as before.
"""

import tempfile
import unittest

import tradingbot.gate_fuel as gate_fuel_mod
from helpers import csrf, make_client, signup


class BetasolBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app, self.client = make_client(self.tmp.name)
        signup(self.client, "alice")
        self.db = self.app.config["DB"]
        self.user_id = self.db.execute(
            "SELECT id FROM users WHERE username = 'alice'"
        ).fetchone()["id"]

    def tearDown(self):
        self.tmp.cleanup()

    def _redeem(self, code, client=None, environ=None):
        client = client or self.client
        token = csrf(client, "/settings")
        kwargs = {}
        if environ:
            kwargs["environ_base"] = environ
        return client.post("/settings/promo-code", data={
            "csrf_token": token, "code": code},
            follow_redirects=True, **kwargs)

    def _fuel(self, user_id=None):
        return gate_fuel_mod.get_fuel(
            self.db, user_id or self.user_id)["trades_remaining"]

    def _bob(self, remote_addr=None):
        _, client2 = make_client(self.tmp.name)
        signup(client2, "bob")
        bob_id = self.db.execute(
            "SELECT id FROM users WHERE username = 'bob'"
        ).fetchone()["id"]
        return client2, bob_id


class TestBetasolSeed(BetasolBase):
    def test_betasol_seeded_with_30_trades_expiry_and_device_rule(self):
        row = self.db.execute(
            "SELECT code, trades, scope, max_uses, uses, expires_at, "
            "device_ip_once FROM promo_codes "
            "WHERE code = 'betasol'").fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(row["trades"], 30)
        self.assertEqual(row["scope"], "per_account_once")
        self.assertIsNone(row["max_uses"])
        self.assertEqual(row["uses"], 0)
        self.assertEqual(row["expires_at"], "2027-01-24 23:59:59")
        self.assertEqual(row["device_ip_once"], 1)

    def test_old_codes_have_no_expiry_and_no_device_rule(self):
        for code in ("BetaGate1994", "Still on the gate"):
            row = self.db.execute(
                "SELECT expires_at, device_ip_once FROM promo_codes "
                "WHERE code = ?", (code,)).fetchone()
            self.assertIsNotNone(row)
            self.assertIsNone(row["expires_at"])
            self.assertEqual(row["device_ip_once"], 0)


class TestBetasolRedeem(BetasolBase):
    def test_redeem_grants_exactly_30_and_records_device_and_ip(self):
        resp = self._redeem("betasol")
        html = resp.get_data(as_text=True)
        self.assertIn("Promo code accepted", html)
        self.assertIn("30 trades added", html)
        self.assertIn("30 trades left", html)
        self.assertEqual(self._fuel(), 30)
        red = self.db.execute(
            "SELECT device_token, ip_address FROM promo_redemptions "
            "WHERE code = 'betasol'").fetchone()
        self.assertIsNotNone(red)
        # Device token: the 32-hex UUID cookie set on /settings.
        self.assertEqual(len(red["device_token"] or ""), 32)
        self.assertTrue(all(c in "0123456789abcdef"
                            for c in red["device_token"]))
        # Test client IP is 127.0.0.1 — recorded, not "unknown".
        self.assertEqual(red["ip_address"], "127.0.0.1")

    def test_same_account_cannot_redeem_twice(self):
        self._redeem("betasol")
        resp = self._redeem("betasol")
        html = resp.get_data(as_text=True)
        self.assertIn("Invalid or already used code.", html)
        self.assertNotIn("Promo code accepted", html)
        self.assertEqual(self._fuel(), 30)

    def test_second_account_same_device_is_refused(self):
        self._redeem("betasol")
        # Same test client = same device-cookie jar AND same IP:
        # sign a second account in on the SAME client and it gets
        # nothing.
        self.client.get("/logout", follow_redirects=True)
        signup(self.client, "bob")
        bob_id = self.db.execute(
            "SELECT id FROM users WHERE username = 'bob'"
        ).fetchone()["id"]
        resp = self._redeem("betasol")
        html = resp.get_data(as_text=True)
        self.assertIn("Invalid or already used code.", html)
        self.assertEqual(self._fuel(bob_id), 0)

    def test_second_account_same_ip_different_device_is_refused(self):
        self._redeem("betasol")
        # Fresh client = fresh device cookie, but the test rig's
        # IP is 127.0.0.1 for every client: the IP leg refuses.
        client2, bob_id = self._bob()
        resp = self._redeem("betasol", client=client2)
        html = resp.get_data(as_text=True)
        self.assertIn("Invalid or already used code.", html)
        self.assertEqual(self._fuel(bob_id), 0)

    def test_second_account_different_device_and_ip_succeeds(self):
        self._redeem("betasol")
        # Fresh device cookie + a different IP: a genuinely
        # different person on a different network can redeem.
        client2, bob_id = self._bob()
        resp = self._redeem("betasol", client=client2,
                            environ={"REMOTE_ADDR": "203.0.113.9"})
        html = resp.get_data(as_text=True)
        self.assertIn("Promo code accepted", html)
        self.assertIn("30 trades added", html)
        self.assertEqual(self._fuel(bob_id), 30)

    def test_code_match_is_exact_lowercase(self):
        for wrong in ("Betasol", "BETASOL", "betasol ", " betasol"):
            resp = self._redeem(wrong)
            html = resp.get_data(as_text=True)
            self.assertIn("Invalid or already used code.", html)
        self.assertEqual(self._fuel(), 0)


class TestBetasolDeviceIpMatrix(BetasolBase):
    """The device/IP legs, pinned at the redeem function level
    with explicit values (the HTTP rig shares 127.0.0.1, so the
    matrix is clearer here than through the route)."""

    def _direct(self, user_id, device, ip):
        return gate_fuel_mod.redeem_promo_code(
            self.db, user_id, "betasol",
            device_token=device, ip_address=ip)

    def test_same_device_different_ip_refused(self):
        self.assertIsNotNone(self._direct(
            self.user_id, "a" * 32, "203.0.113.1"))
        _, bob_id = self._bob()
        self.assertIsNone(self._direct(
            bob_id, "a" * 32, "203.0.113.2"))
        self.assertEqual(self._fuel(bob_id), 0)

    def test_different_device_same_ip_refused(self):
        self.assertIsNotNone(self._direct(
            self.user_id, "a" * 32, "203.0.113.1"))
        _, bob_id = self._bob()
        self.assertIsNone(self._direct(
            bob_id, "b" * 32, "203.0.113.1"))
        self.assertEqual(self._fuel(bob_id), 0)

    def test_different_device_and_ip_succeeds(self):
        self.assertIsNotNone(self._direct(
            self.user_id, "a" * 32, "203.0.113.1"))
        _, bob_id = self._bob()
        result = self._direct(bob_id, "b" * 32, "203.0.113.2")
        self.assertIsNotNone(result)
        self.assertEqual(result["trades"], 30)
        self.assertEqual(self._fuel(bob_id), 30)

    def test_no_device_token_ip_leg_still_blocks(self):
        self.assertIsNotNone(self._direct(
            self.user_id, "a" * 32, "203.0.113.1"))
        _, bob_id = self._bob()
        # No device token at all: the IP alone still refuses.
        self.assertIsNone(self._direct(bob_id, None, "203.0.113.1"))
        self.assertEqual(self._fuel(bob_id), 0)

    def test_neither_device_nor_ip_falls_back_to_per_account_guard(self):
        # Both values missing: the check cannot run, so the
        # redemption goes through on the per-account guard alone
        # (documented fail-open; the route always passes an IP).
        self.assertIsNotNone(self._direct(self.user_id, None, None))
        _, bob_id = self._bob()
        self.assertIsNotNone(self._direct(bob_id, None, None))
        self.assertEqual(self._fuel(bob_id), 30)
        # ...but the same account still cannot redeem twice.
        self.assertIsNone(self._direct(bob_id, None, None))

    def test_unknown_ip_sentinel_is_not_recorded_or_matched(self):
        self.assertIsNotNone(self._direct(
            self.user_id, "a" * 32, "unknown"))
        row = self.db.execute(
            "SELECT ip_address FROM promo_redemptions "
            "WHERE code = 'betasol'").fetchone()
        self.assertIsNone(row["ip_address"])
        _, bob_id = self._bob()
        # A second "unknown" must not clash with the first.
        self.assertIsNotNone(self._direct(
            bob_id, "b" * 32, "unknown"))


class TestBetasolExpiry(BetasolBase):
    def test_expired_code_refuses_with_generic_error(self):
        # Backdate the seeded expiry (2027-01-24 23:59:59) into
        # the past and redeem: it must refuse like an unknown code.
        self.db.execute(
            "UPDATE promo_codes SET expires_at = '2026-12-10 00:00:00' "
            "WHERE code = 'betasol'")
        self.db.commit()
        resp = self._redeem("betasol")
        html = resp.get_data(as_text=True)
        self.assertIn("Invalid or already used code.", html)
        self.assertNotIn("Promo code accepted", html)
        self.assertEqual(self._fuel(), 0)
        reds = self.db.execute(
            "SELECT COUNT(*) AS n FROM promo_redemptions "
            "WHERE code = 'betasol'").fetchone()["n"]
        self.assertEqual(reds, 0)

    def test_unexpired_code_still_redeems(self):
        # Seeded expiry (2027-01-24) is in the future: happy path.
        resp = self._redeem("betasol")
        self.assertIn("Promo code accepted",
                      resp.get_data(as_text=True))
        self.assertEqual(self._fuel(), 30)


class TestOldCodesUntouched(BetasolBase):
    """BetaGate1994 and "Still on the gate" behave exactly as
    before: no expiry, no device/IP block."""

    def test_beta_gate_still_global_once_1000(self):
        resp = self._redeem("BetaGate1994")
        self.assertIn("1000 trades added",
                      resp.get_data(as_text=True))
        self.assertEqual(self._fuel(), 1000)
        # Second account, same device and IP: still dead, because
        # the code is global-once — not because of any new rule.
        self.client.get("/logout", follow_redirects=True)
        signup(self.client, "bob")
        resp = self._redeem("BetaGate1994")
        self.assertIn("Invalid or already used code.",
                      resp.get_data(as_text=True))

    def test_signup_code_still_per_account_50_no_device_block(self):
        self._redeem("Still on the gate")
        self.assertEqual(self._fuel(), 50)
        # A second account on the SAME device and IP can still
        # redeem it — the device/IP rule is betasol-only.
        client2, bob_id = self._bob()
        resp = self._redeem("Still on the gate", client=client2)
        html = resp.get_data(as_text=True)
        self.assertIn("Promo code accepted", html)
        self.assertIn("50 trades added", html)
        self.assertEqual(self._fuel(bob_id), 50)


if __name__ == "__main__":
    unittest.main()
