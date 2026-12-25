r"""tests/test_manager_notify.py - send_manager_alert 固定順序派送測試。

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

import config  # noqa: E402
from handlers import manager_notify  # noqa: E402


class TestSendManagerAlert(unittest.TestCase):
    def _run(self, *, tg_ready=True, tg_ok=True, email_ready=True, email_ok=True,
             line_ready=True, line_rc=0):
        tg, em, line = [], [], []

        def fake_tg(text, *, token, chat_id, timeout_s):
            tg.append(text)
            return tg_ok

        def fake_email(body, *, subject, user, password, to, host, port, timeout_s):
            em.append((subject, body))
            return email_ok

        with mock.patch.multiple(config,
                                 TELEGRAM_BOT_TOKEN="tok" if tg_ready else "",
                                 TELEGRAM_MANAGER_CHAT_ID="1" if tg_ready else "",
                                 TELEGRAM_TIMEOUT_S=5,
                                 SMTP_USER="u" if email_ready else "",
                                 SMTP_APP_PASSWORD="p" if email_ready else "",
                                 ALERT_EMAIL_RECIPIENT="a@b.c" if email_ready else "",
                                 SMTP_HOST="smtp.gmail.com", SMTP_PORT=587, SMTP_TIMEOUT_S=5,
                                 ALERT_LINE_RECIPIENT="mgr" if line_ready else ""), \
             mock.patch.object(manager_notify.telegram_notify, "telegram_send", side_effect=fake_tg), \
             mock.patch.object(manager_notify.email_notify, "email_send", side_effect=fake_email):
            channel = manager_notify.send_manager_alert(
                ["meta", "", "reply"], subject="subj",
                line_sender=lambda t: line.append(t) or line_rc)
        return channel, tg, em, line

    def test_telegram_first(self):
        ch, tg, em, line = self._run()
        self.assertEqual(ch, "telegram")
        self.assertEqual(tg, ["meta", "reply"])  # 空 part 被濾掉
        self.assertEqual((em, line), ([], []))

    def test_gmail_backup_joins_parts(self):
        ch, tg, em, line = self._run(tg_ok=False)
        self.assertEqual(ch, "email")
        self.assertEqual(em[0][0], "subj")
        self.assertEqual(em[0][1], "meta\n\nreply")
        self.assertEqual(line, [])

    def test_line_last_backup(self):
        ch, tg, em, line = self._run(tg_ok=False, email_ok=False)
        self.assertEqual(ch, "line")
        self.assertEqual(line, ["meta", "reply"])

    def test_line_fail_returns_empty(self):
        ch, tg, em, line = self._run(tg_ok=False, email_ok=False, line_rc=1)
        self.assertEqual(ch, "")

    def test_all_unconfigured_returns_empty(self):
        ch, tg, em, line = self._run(tg_ready=False, email_ready=False, line_ready=False)
        self.assertEqual((ch, tg, em, line), ("", [], [], []))

    def test_ready_flags(self):
        with mock.patch.multiple(config, TELEGRAM_BOT_TOKEN="", TELEGRAM_MANAGER_CHAT_ID="",
                                 SMTP_USER="u", SMTP_APP_PASSWORD="p", ALERT_EMAIL_RECIPIENT="a@b.c",
                                 ALERT_LINE_RECIPIENT=""):
            self.assertTrue(manager_notify.any_channel_ready())
        with mock.patch.multiple(config, TELEGRAM_BOT_TOKEN="t", TELEGRAM_MANAGER_CHAT_ID="1",
                                 SMTP_USER="", SMTP_APP_PASSWORD="", ALERT_EMAIL_RECIPIENT="",
                                 ALERT_LINE_RECIPIENT=""):
            self.assertTrue(manager_notify.any_channel_ready())
        with mock.patch.multiple(config, TELEGRAM_BOT_TOKEN="", TELEGRAM_MANAGER_CHAT_ID="",
                                 SMTP_USER="", SMTP_APP_PASSWORD="", ALERT_EMAIL_RECIPIENT="",
                                 ALERT_LINE_RECIPIENT=""):
            self.assertFalse(manager_notify.any_channel_ready())


if __name__ == "__main__":
    unittest.main()
