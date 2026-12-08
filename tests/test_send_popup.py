"""Send popup (2026-12-08, owner): the send page as a popup.

Home Send opens a popup instead of the send page; the coin page's
Send popup is restyled to match the owner's photo (asset dropdown
on the home popup only, destination, the funds-cannot-be-recovered
warning, amount starting empty, a live balance line, a USD line
that hides with no live price, slide to send). Sliding submits
step 1 — the confirm screen still follows (the two-step rule
survives). A bad destination/amount flashes on the page behind
the popup, not on the send page. The send page itself is NOT
deleted by this build (that is a separate later step, only once
the popup is live and confirmed on the owner's phone).

No SOL moves in these tests; the send RPC is a recording mock.
"""

import os
import re
import tempfile
import unittest
from unittest import mock

import tradingbot.routes as routes
from helpers import csrf, make_client, signup

DEST = "11111111111111111111111111111111"
# A real, valid Solana address (decodes to 32 bytes).
MINT = "So11111111111111111111111111111111111111112"
WARNING = ("Make sure the destination address is correct. Funds "
           "cannot be recovered if sent to the wrong address.")


class FakeRpc:
    instances = []

    def __init__(self, url, http_post=None, timeout=20):
        self.url = url
        self.send_calls = []
        FakeRpc.instances.append(self)

    def get_balance_lamports(self, pubkey):
        return 0

    def get_latest_blockhash(self):
        return "11111111111111111111111111111111"

    def send_transaction(self, signed_b64):
        self.send_calls.append(signed_b64)
        return "fakesig1111111111111111111111111111111111111111"

    def confirm_transaction(self, signature, attempts=5, delay_seconds=1.0):
        return True


class SendPopupBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app, self.client = make_client(self.tmp.name)
        self.rpc_patch = mock.patch.object(routes, "SolanaRpcClient", FakeRpc)
        self.rpc_patch.start()
        FakeRpc.instances.clear()
        self.prices_patch = mock.patch.object(
            routes, "_feed_sol_price_usd", return_value=10.0)
        self.prices_patch.start()
        self.chart_patch = mock.patch.object(
            routes, "fetch_market_chart",
            return_value={"points": [], "error": "no chart history"})
        self.chart_patch.start()
        self.flow_patch = mock.patch.object(
            routes, "fetch_trade_flow", return_value=None)
        self.flow_patch.start()
        self.trenches_patch = mock.patch.object(
            routes, "fetch_trenches_scan",
            return_value={"candidates": [], "prices": {},
                          "source": "dexscreener", "as_of": "test",
                          "error": None})
        self.trenches_patch.start()
        self.meta_patch = mock.patch.object(
            routes, "ensure_coin_meta", return_value=None)
        self.meta_patch.start()
        signup(self.client, "alice")
        resp = self.client.post("/choose-mode", data={
            "csrf_token": csrf(self.client, "/wallet"), "mode": "paper"})
        self.assertEqual(resp.status_code, 302)
        self.db = self.app.config["DB"]
        self.user_id = self.db.execute(
            "SELECT id FROM users WHERE username = 'alice'"
            ).fetchone()["id"]

    def tearDown(self):
        self.meta_patch.stop()
        self.trenches_patch.stop()
        self.flow_patch.stop()
        self.chart_patch.stop()
        self.prices_patch.stop()
        self.rpc_patch.stop()
        self.tmp.cleanup()

    def _html(self, path):
        resp = self.client.get(path)
        self.assertEqual(resp.status_code, 200, path)
        return resp.get_data(as_text=True)

    def _home_send_overlay(self, html):
        """The home Send popup's HTML, from its overlay to the first
        script tag (the overlay is the last content block)."""
        start = html.index('id="home-send-overlay"')
        end = html.find("<script", start)
        return html[start:end if end != -1 else len(html)]

    def _coin_send_overlay(self, html):
        """The coin Send popup's HTML, from its overlay to the line
        after the action windows include."""
        start = html.index('id="coin-send-overlay"')
        end = html.find("All amounts are in SOL", start)
        return html[start:end if end != -1 else len(html)]

    def _coin_detail_html(self):
        self.app.config["LIVE_FEED"].ingest(
            MINT, 0.002, "helius-stream")
        return self._html(f"/coins/{MINT}/detail")

    def _hold_paper(self, coin_id, amount, avg_price):
        self.db.execute(
            "INSERT INTO paper_holdings (user_id, coin_id, amount, "
            "avg_price) VALUES (?, ?, ?, ?)",
            (self.user_id, coin_id, amount, avg_price))
        self.db.commit()

    def _intent_count(self):
        return self.db.execute(
            "SELECT COUNT(*) c FROM send_intents").fetchone()["c"]


class TestHomeSendPopup(SendPopupBase):
    def test_home_send_is_a_popup_not_a_link(self):
        html = self._html("/wallet")
        self.assertIn('data-overlay-open="home-send-overlay"', html)
        self.assertIn('id="home-send-overlay"', html)
        # No link to the send page any more: Send opens the popup.
        self.assertNotIn('<a class="btn ghost send-receive-btn" '
                         'href="/wallet/send"', html)
        self.assertNotIn('href="/wallet/send"', html)

    def test_home_popup_has_dropdown_warning_slider_balance(self):
        overlay = self._home_send_overlay(self._html("/wallet"))
        self.assertIn('<select name="token" data-send-asset', overlay)
        self.assertIn('value="SOL" selected', overlay)
        self.assertIn("SOL — Solana", overlay)
        self.assertIn(WARNING, overlay)
        self.assertIn("Slide to send", overlay)
        self.assertIn('data-send-slider', overlay)
        self.assertIn("Balance:", overlay)
        # No motto on the Send popup (the motto is Receive-only).
        self.assertNotIn("HOME of the $GATE", overlay)
        # One X close, top-right — no second close in the popup.
        self.assertEqual(overlay.count("data-overlay-close"), 1)

    def test_home_popup_amount_starts_empty(self):
        overlay = self._home_send_overlay(self._html("/wallet"))
        m = re.search(r'<input[^>]*name="amount"[^>]*>', overlay)
        self.assertIsNotNone(m, "amount input missing")
        self.assertNotIn("value=", m.group(0))

    def test_home_popup_usd_data_present_with_price(self):
        overlay = self._home_send_overlay(self._html("/wallet"))
        self.assertIn('data-price-usd="10.0"', overlay)

    def test_home_popup_usd_data_absent_without_price(self):
        # Fail-closed: no live SOL price means no USD data anywhere
        # in the popup, so the USD line can never show a number.
        with mock.patch.object(routes, "_feed_sol_price_usd",
                               return_value=None):
            overlay = self._home_send_overlay(self._html("/wallet"))
        self.assertNotIn("≈ $", overlay)
        self.assertIn('data-price-usd=""', overlay)

    def test_home_dropdown_lists_held_coin(self):
        self._hold_paper(MINT, 5, 0.001)
        self.app.config["LIVE_FEED"].ingest(
            MINT, 0.002, "helius-stream")
        overlay = self._home_send_overlay(self._html("/wallet"))
        self.assertIn(f'value="{MINT}"', overlay)

    def test_home_popup_posts_home_return_to(self):
        overlay = self._home_send_overlay(self._html("/wallet"))
        self.assertIn('name="return_to" value="home"', overlay)


class TestCoinSendPopup(SendPopupBase):
    def test_coin_popup_slider_fixed_token_and_network(self):
        overlay = self._coin_send_overlay(self._coin_detail_html())
        self.assertIn("Slide to send", overlay)
        self.assertIn('data-send-slider', overlay)
        # The asset is fixed to this coin — no dropdown here.
        self.assertNotIn('<select name="token"', overlay)
        self.assertIn(f'name="token" value="{MINT}"', overlay)
        self.assertIn('name="return_to" value="coin:%s"' % MINT, overlay)
        # Standing safety rule: the network in plain words.
        self.assertIn("Solana (devnet)", overlay)
        self.assertIn(WARNING, overlay)
        self.assertIn("Balance:", overlay)
        self.assertNotIn("HOME of the $GATE", overlay)

    def test_coin_popup_amount_starts_empty(self):
        overlay = self._coin_send_overlay(self._coin_detail_html())
        m = re.search(r'<input[^>]*name="amount"[^>]*>', overlay)
        self.assertIsNotNone(m, "amount input missing")
        self.assertNotIn("value=", m.group(0))

    def test_non_solana_coin_send_refused_no_form(self):
        # The refusal branch: a coin with no known Solana network
        # shows the refusal and renders no send form at all.
        with mock.patch.object(
                routes.networks_mod, "coin_network",
                return_value={"network": None, "is_solana": False,
                              "multi_chain": False, "known": False}):
            with mock.patch.object(
                    routes.networks_mod, "send_refusal",
                    return_value="NOPE is not a Solana token."):
                overlay = self._coin_send_overlay(
                    self._coin_detail_html())
        self.assertIn("Can't send", overlay)
        self.assertNotIn("<form", overlay)
        self.assertNotIn("data-send-popup", overlay)


class TestSendPopupErrors(SendPopupBase):
    def _post(self, **extra):
        data = {"csrf_token": csrf(self.client, "/wallet/send"),
                "destination": DEST, "amount": "0.5", "token": "SOL"}
        data.update(extra)
        return self.client.post("/wallet/send", data=data,
                                follow_redirects=False)

    def test_bad_destination_flashes_on_home_page(self):
        before = self._intent_count()
        resp = self._post(destination="not-an-address",
                          return_to="home")
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp.headers["Location"], "/wallet")
        self.assertEqual(self._intent_count(), before)
        html = self.client.get("/wallet").get_data(as_text=True)
        self.assertIn("That destination address is not valid.", html)

    def test_bad_destination_flashes_on_coin_page(self):
        self.app.config["LIVE_FEED"].ingest(
            MINT, 0.002, "helius-stream")
        before = self._intent_count()
        resp = self._post(destination="not-an-address",
                          return_to=f"coin:{MINT}")
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp.headers["Location"],
                         f"/coins/{MINT}/detail")
        self.assertEqual(self._intent_count(), before)
        html = self._html(f"/coins/{MINT}/detail")
        self.assertIn("That destination address is not valid.", html)

    def test_bad_destination_still_goes_to_send_page_without_return_to(self):
        # The send page itself posts with no return_to: the old
        # target is unchanged (the page still exists in this build).
        resp = self._post(destination="not-an-address")
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp.headers["Location"], "/wallet/send")

    def test_slide_submits_step1_confirm_still_reached(self):
        # The slider is only the submit gesture: sliding posts step
        # 1 and the confirm screen still follows — nothing is sent
        # by the slide itself.
        resp = self._post(return_to="home")
        self.assertEqual(resp.status_code, 302)
        self.assertRegex(resp.headers["Location"],
                         r"^/wallet/send/\d+/confirm$")
        intent = self.db.execute(
            "SELECT * FROM send_intents ORDER BY id DESC LIMIT 1"
            ).fetchone()
        self.assertEqual(intent["status"], "pending")
        self.assertIsNone(intent["signature"])
        self.assertEqual(sum(len(i.send_calls)
                             for i in FakeRpc.instances), 0)
        html = self._html(
            f"/wallet/send/{intent['id']}/confirm")
        self.assertIn("Yes, send it", html)


class TestSendSliderJs(unittest.TestCase):
    def test_slider_guards_double_submit(self):
        # One slide, one intent: the lock is set in the form's
        # submit event (so a slide that fails validation does NOT
        # lock the slider), and the submit goes through
        # requestSubmit so native validation still runs.
        path = os.path.join(os.path.dirname(__file__), "..",
                            "tradingbot", "static", "send_slider.js")
        js = open(path).read()
        self.assertIn("requestSubmit", js)
        self.assertIn('addEventListener("submit"', js)
        self.assertIn("submitted = true", js)
        self.assertIn("if (submitted) return;", js)
        # Without JavaScript the plain button still submits.
        self.assertIn("send-popup-fallback-submit", js)
        self.assertIn('classList.add("hidden")', js)

    def test_send_page_still_exists(self):
        # NOT deleted by this build: the send page goes only once
        # the popup is live AND confirmed on the owner's phone.
        tmp = tempfile.TemporaryDirectory()
        app, client = make_client(tmp.name)
        signup(client, "alice")
        resp = client.get("/wallet/send")
        self.assertEqual(resp.status_code, 200)
        tmp.cleanup()


if __name__ == "__main__":
    unittest.main()
