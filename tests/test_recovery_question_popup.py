"""Recovery Question popup (James, 2026-12-10): the Recovery
question row in Settings opens a popup in the photo's format —
dark card, thin gold border, red fox in a gold-ringed circle,
"Recovery Question" title, then Question / Hint / Answer rows
with red-ringed gold icons and gold-bordered inputs, and the
SECURE • PRIVATE • TRUSTED footer. The photo's example values
("What is your favorite childhood pet?", "Think of the animal
you had when you were 8") never appear: the real stored
question and hint are pre-filled, and the answer field starts
empty because the stored answer is a one-way scrypt hash that
can never be displayed. Save is a yellow circular button
top-left, styled like the X close button top-right (James,
2026-12-10): tapping it saves and closes; X closes without
saving. A blank answer on save keeps the current answer; a
typed answer re-hashes it. The forgot-password page keeps
showing the (new) question + hint.
"""

import re
import sqlite3
import tempfile
import unittest

from helpers import csrf, make_client, signup
from tradingbot.security import verify_password


class TestRecoveryQuestionPopup(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app, self.client = make_client(self.tmp.name)
        signup(self.client, "alice")

    def tearDown(self):
        self.tmp.cleanup()

    def db(self):
        conn = self.app.config["DB"]
        conn.row_factory = sqlite3.Row
        return conn

    def set_question(self, username="alice", question="First pet?",
                     answer="fluffy", hint="the dog"):
        self.client.post("/settings/recovery-question", data={
            "csrf_token": csrf(self.client, "/settings"),
            "question": question, "answer": answer, "hint": hint},
            follow_redirects=False)

    def save_popup(self, question="First pet?", answer="",
                   hint="the dog"):
        return self.client.post("/settings/recovery-question", data={
            "csrf_token": csrf(self.client, "/settings"),
            "question": question, "answer": answer, "hint": hint},
            follow_redirects=True)

    def settings_html(self):
        return self.client.get("/settings").get_data(as_text=True)

    def popup_html(self):
        html = self.settings_html()
        start = html.find('id="recovery-question-popup"')
        self.assertNotEqual(start, -1, "popup missing from Settings")
        return html[start:]

    def test_popup_present_hidden_with_real_data(self):
        self.set_question()
        html = self.settings_html()
        popup = self.popup_html()
        # Hidden by default: the markup carries the hidden
        # attribute, so nothing opens on page load.
        self.assertIn('id="recovery-question-popup" class="account-popup" hidden',
                      html)
        self.assertIn("Recovery Question", popup)
        # The real stored question and hint are pre-filled.
        self.assertIn('value="First pet?"', popup)
        self.assertIn('value="the dog"', popup)
        # Row labels in the photo's format.
        self.assertIn("Question", popup)
        self.assertIn("Hint", popup)
        self.assertIn("Answer", popup)
        self.assertIn("SECURE", popup)
        self.assertIn("PRIVATE", popup)
        self.assertIn("TRUSTED", popup)
        # The fox is the repo's red fox, not a new image.
        self.assertIn("fox-red-480.jpg", popup)
        # The answer field is a masked password input and starts
        # empty — the stored answer is a one-way hash and can
        # never be displayed.
        answer = re.search(r'<input[^>]*name="answer"[^>]*>',
                           popup)
        self.assertIsNotNone(answer, "answer input missing")
        self.assertIn('type="password"', answer.group(0))
        self.assertNotIn("value=", answer.group(0))
        self.assertNotIn("fluffy", popup)

    def test_photo_example_values_never_appear(self):
        self.set_question()
        html = self.settings_html()
        for example in ("What is your favorite childhood pet?",
                        "Think of the animal you had when you were 8"):
            self.assertNotIn(example, html,
                             f"photo example leaked into page: {example}")

    def test_row_opens_the_popup(self):
        html = self.settings_html()
        self.assertIn("data-recovery-question-open", html)
        self.assertIn("data-recovery-question-close", html)
        # The row still links to #recovery-question as its no-JS
        # fallback (the inline section below).
        self.assertIn('href="#recovery-question"', html)
        self.assertIn('id="recovery-question"', html)

    def test_save_button_is_circular_top_left_like_the_x(self):
        popup = self.popup_html()
        # Save is the form's submit button, top-left, mirroring
        # the X close button top-right.
        save = re.search(
            r'<button[^>]*class="recovery-popup-save"[^>]*>',
            popup)
        self.assertIsNotNone(save, "circular Save button missing")
        self.assertIn('type="submit"', save.group(0))
        self.assertIn("✓", popup)
        css = self.client.get("/static/style.css").get_data(as_text=True)
        save_css = re.search(r"\.recovery-popup-save\s*\{[^}]*\}",
                             css)
        self.assertIsNotNone(save_css, "Save button CSS missing")
        self.assertIn("left: 12px", save_css.group(0))
        self.assertIn("border-radius: 50%", save_css.group(0))
        self.assertIn("width: 44px", save_css.group(0))
        # The X is still top-right and closes without saving.
        self.assertIn('data-recovery-question-close', popup)
        close_css = re.search(
            r"\.account-popup-close\s*\{[^}]*\}", css)
        self.assertIn("right: 12px", close_css.group(0))

    def test_blank_answer_keeps_current_answer(self):
        self.set_question()
        before = self.db().execute(
            "SELECT recovery_question, recovery_answer_hash, "
            "recovery_answer_salt, recovery_hint FROM users "
            "WHERE username = 'alice'").fetchone()
        resp = self.save_popup(question="New question?",
                               answer="", hint="new hint")
        self.assertIn("Recovery question saved",
                      resp.get_data(as_text=True))
        after = self.db().execute(
            "SELECT recovery_question, recovery_answer_hash, "
            "recovery_answer_salt, recovery_hint FROM users "
            "WHERE username = 'alice'").fetchone()
        self.assertEqual(after["recovery_question"], "New question?")
        self.assertEqual(after["recovery_hint"], "new hint")
        # Same hash and salt — the old answer still verifies.
        self.assertEqual(after["recovery_answer_hash"],
                         before["recovery_answer_hash"])
        self.assertEqual(after["recovery_answer_salt"],
                         before["recovery_answer_salt"])
        self.assertTrue(verify_password(
            "fluffy", after["recovery_answer_salt"],
            after["recovery_answer_hash"]))

    def test_new_answer_rehashes(self):
        self.set_question()
        self.save_popup(question="First pet?", answer="spot",
                        hint="the dog")
        row = self.db().execute(
            "SELECT recovery_answer_hash, recovery_answer_salt "
            "FROM users WHERE username = 'alice'").fetchone()
        self.assertFalse(verify_password(
            "fluffy", row["recovery_answer_salt"],
            row["recovery_answer_hash"]))
        self.assertTrue(verify_password(
            "spot", row["recovery_answer_salt"],
            row["recovery_answer_hash"]))

    def test_blank_answer_with_no_recovery_set_is_rejected(self):
        resp = self.save_popup(question="First pet?", answer="",
                               hint="the dog")
        self.assertIn("must not be empty",
                      resp.get_data(as_text=True))
        row = self.db().execute(
            "SELECT recovery_answer_hash FROM users "
            "WHERE username = 'alice'").fetchone()
        self.assertEqual(row["recovery_answer_hash"], "")

    def test_forgot_password_shows_new_question_and_hint(self):
        self.set_question()
        # Change question + hint through the popup route, blank
        # answer keeps the current one.
        self.save_popup(question="Changed question?", answer="",
                        hint="changed hint")
        self.client.get("/logout", follow_redirects=False)
        token = csrf(self.client, "/forgot-password")
        resp = self.client.post("/forgot-password", data={
            "csrf_token": token, "username": "alice"},
            follow_redirects=False)
        self.assertEqual(resp.status_code, 302)
        self.assertIn("/forgot-password/answer",
                      resp.headers["Location"])
        page = self.client.get("/forgot-password/answer")
        html = page.get_data(as_text=True)
        self.assertIn("Changed question?", html)
        self.assertIn("changed hint", html)
        self.assertNotIn("fluffy", html)
        # The old answer still unlocks it.
        token = csrf(self.client, "/forgot-password/answer")
        resp = self.client.post("/forgot-password/answer", data={
            "csrf_token": token, "answer": "fluffy"},
            follow_redirects=False)
        self.assertIn("/forgot-password/reset",
                      resp.headers["Location"])

    def test_settings_still_requires_login(self):
        other = self.app.test_client()
        resp = other.get("/settings", follow_redirects=False)
        self.assertEqual(resp.status_code, 302)


if __name__ == "__main__":
    unittest.main()
