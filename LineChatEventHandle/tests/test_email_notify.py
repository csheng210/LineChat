r"""tests/test_email_notify.py - email_notify.email_send 純邏輯測試 (mock smtplib)。

在 LineChatEventHandle 目錄執行:
  .venv\Scripts\python.exe -m unittest discover -s tests -v
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from handlers import email_notify  # noqa: E402


class TestEmailSend(unittest.TestCase):
    def test_missing_settings_returns_false(self):
        with mock.patch("smtplib.SMTP") as s:
            self.assertFalse(email_notify.email_send("body", subject="s", user="", password="p", to="a@b.c"))
            self.assertFalse(email_notify.email_send("body", subject="s", user="u", password="", to="a@b.c"))
            self.assertFalse(email_notify.email_send("body", subject="s", user="u", password="p", to=""))
        s.assert_not_called()

    def test_success_true(self):
        with mock.patch("smtplib.SMTP") as s:
            self.assertTrue(email_notify.email_send("body", subject="s",
                                                    user="u@gmail.com", password="pw", to="a@b.c"))
        smtp = s.return_value.__enter__.return_value
        smtp.starttls.assert_called_once()
        smtp.login.assert_called_once_with("u@gmail.com", "pw")

    def test_exception_returns_false(self):
        with mock.patch("smtplib.SMTP", side_effect=OSError("boom")):
            self.assertFalse(email_notify.email_send("body", subject="s",
                                                     user="u", password="p", to="a@b.c"))

    def test_empty_body_true_without_call(self):
        with mock.patch("smtplib.SMTP") as s:
            self.assertTrue(email_notify.email_send("  ", subject="s",
                                                    user="u", password="p", to="a@b.c"))
        s.assert_not_called()


if __name__ == "__main__":
    unittest.main()
