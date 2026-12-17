"""Login photo popup (James, 2026-12-15).

As soon as the login page loads, a popup shows James's dogwifhat
photo ("We're not ready for public yet") fully inside it — never
cropped (object-fit: contain). An X in the corner closes it, as do
a tap on the dark overlay and the Escape key. It shows on every
login page load; the login page underneath is unchanged.
"""

import os
import tempfile
import unittest

from helpers import make_client


class TestLoginPopup(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app, self.client = make_client(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def _page(self, path="/login"):
        resp = self.client.get(path)
        self.assertEqual(resp.status_code, 200, path)
        return resp.get_data(as_text=True)

    def test_popup_markup_on_login_page(self):
        html = self._page()
        self.assertIn('id="login-popup"', html)
        self.assertIn('role="dialog"', html)
        self.assertIn("login-popup-dogwifhat.jpg", html)
        self.assertIn("not ready for public yet", html)
        # X close button in the corner, labelled for screen readers.
        self.assertIn('id="login-popup-close"', html)
        self.assertIn('aria-label="Close"', html)
        # Visible on load: the popup is not rendered hidden.
        self.assertNotIn('id="login-popup" hidden', html)
        # No-JS visitors are not locked out by an unclosable popup.
        self.assertIn("<noscript>", html)

    def test_close_handlers_wired(self):
        html = self._page()
        self.assertIn("login-popup-close", html)
        self.assertIn("closePopup", html)
        self.assertIn("popup.hidden = true", html)
        # Overlay tap and Escape both close.
        self.assertIn("event.target === popup", html)
        self.assertIn("event.key === 'Escape'", html)
        # Focus lands on the close button.
        self.assertIn("closeBtn.focus()", html)

    def test_photo_fully_inside_never_cropped(self):
        css = self.client.get("/static/style.css").get_data(as_text=True)
        self.assertIn(".login-popup-photo", css)
        self.assertIn("object-fit: contain", css)
        self.assertIn("max-width: 92vw", css)
        self.assertIn("max-height: 88dvh", css)
        # Same [hidden] override as the other popups, so closing works.
        self.assertIn(".login-popup[hidden] { display: none; }", css)
        # 44px tap target on the X.
        self.assertIn(".login-popup-close", css)
        self.assertIn("width: 44px; height: 44px", css)

    def test_photo_file_ships_with_the_app(self):
        here = os.path.dirname(os.path.abspath(__file__))
        path = os.path.join(here, "..", "tradingbot", "static",
                            "login-popup-dogwifhat.jpg")
        self.assertTrue(os.path.exists(path))
        with open(path, "rb") as f:
            self.assertEqual(f.read(3), b"\xff\xd8\xff")  # JPEG magic
        resp = self.client.get("/static/login-popup-dogwifhat.jpg")
        self.assertEqual(resp.status_code, 200)

    def test_popup_only_on_login_not_signup(self):
        html = self._page("/signup")
        self.assertNotIn('id="login-popup"', html)

    def test_login_page_unchanged_underneath(self):
        html = self._page()
        self.assertIn('name="username"', html)
        self.assertIn('name="password"', html)
        self.assertIn(">Login</button>", html)
        self.assertIn('href="/signup"', html)
        self.assertIn("fox-red-480.jpg", html)
        self.assertNotIn('id="fox-back"', html)


if __name__ == "__main__":
    unittest.main()
