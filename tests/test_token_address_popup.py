"""Token address popup (James, 2026-12-20): coin DETAIL page only.

At the top of the coin detail page the official token address shows
as its first four characters only, fox above it. Tapping the four
characters opens a popup exactly like the Recovery Question popup
(gold-bordered dark card, fox in gold ring, check top-left, X
top-right, SECURE • PRIVATE • TRUSTED footer) with the words changed
to token address information: title "Token Address", the whole
official mint address visible in a field, a clear COPY button next
to it, and the motto "Still on the $GATE?".

Official mint only: a coin without a real mint address shows no
digits and no popup — never invented characters.
"""

import re
import unittest

from test_candles import CandleBase, MINT

GATE = "3Tb3C76pfUrdTsbQZfwQv53acSq11shAnUQxGLiRpump"


class TestTokenAddressPopup(CandleBase):
    def test_first_four_only_at_top_with_fox_above(self):
        html = self._html(f"/coins/{GATE}/detail")
        # The trigger shows exactly the first four characters.
        m = re.search(
            r'data-token-address-open[^>]*>\s*'
            r'<img[^>]*fox[^>]*>\s*'
            r'<span class="token-address-first4">([^<]+)</span>',
            html)
        self.assertIsNotNone(m, "fox + first-four trigger missing")
        self.assertEqual(m.group(1).strip(), GATE[:4])
        # It sits at the top, above the coin title.
        self.assertLess(html.index("token-address-first4"),
                        html.index("coin-detail-title"))

    def test_popup_matches_recovery_shell_with_token_words(self):
        html = self._html(f"/coins/{GATE}/detail")
        self.assertIn('id="token-address-popup"', html)
        self.assertIn('class="account-popup"', html)
        self.assertIn("account-popup-card", html)
        self.assertIn("account-popup-fox", html)
        self.assertIn("Token Address", html)
        # Whole official address visible in a field.
        self.assertIn(f'value="{GATE}"', html)
        # Clear COPY button next to it, copying the full address
        # (copy.js flips the label to "Copied!" — the confirmation).
        self.assertRegex(
            html,
            r'<button[^>]*data-copy="' + GATE + r'"[^>]*>\s*COPY\s*</button>')
        self.assertIn("Still on the $GATE?", html)
        self.assertIn("SECURE", html)
        self.assertIn("PRIVATE", html)
        self.assertIn("TRUSTED", html)
        # Check circle top-left, X circle top-right, both close.
        self.assertIn("data-token-address-close", html)
        self.assertIn("✓", html)
        self.assertIn("✕", html)
        # Hidden until tapped.
        self.assertRegex(html, r'id="token-address-popup"[^>]*hidden')

    def test_no_popup_on_coins_list(self):
        html = self._html("/dashboard")
        self.assertNotIn("token-address-popup", html)
        self.assertNotIn("token-address-first4", html)

    def test_no_fake_digits_without_a_mint(self):
        # A non-mint coin id has no official address: show nothing.
        resp = self.client.get("/coins/not-a-coin/detail")
        html = resp.get_data(as_text=True)
        self.assertNotIn("token-address-first4", html)
        self.assertNotIn("token-address-popup", html)


if __name__ == "__main__":
    unittest.main()
