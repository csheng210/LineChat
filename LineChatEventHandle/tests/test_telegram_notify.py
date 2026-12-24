r"""tests/test_telegram_notify.py - telegram_notify.telegram_send 純邏輯測試(mock urlopen)。

在 LineChatEventHandle 目錄執行:
  .venv\Scripts\python.exe -m unittest discover -s tests -v
"""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from handlers import telegram_notify  # noqa: E402


def _resp(payload: dict) -> mock.MagicMock:
    resp = mock.MagicMock()
    resp.read.return_value = json.dumps(payload).encode("utf-8")
    resp.__enter__.return_value = resp
    resp.__exit__.return_value = False
    return resp


class TestTelegramSend(unittest.TestCase):
    def test_missing_token_or_chat_id_returns_false(self):
        with mock.patch("urllib.request.urlopen") as u:
            self.assertFalse(telegram_notify.telegram_send("hi", token="", chat_id="1"))
            self.assertFalse(telegram_notify.telegram_send("hi", token="t", chat_id=""))
        u.assert_not_called()

    def test_empty_text_returns_true_without_call(self):
        with mock.patch("urllib.request.urlopen") as u:
            self.assertTrue(telegram_notify.telegram_send("   ", token="t", chat_id="1"))
        u.assert_not_called()

    def test_success_true(self):
        with mock.patch("urllib.request.urlopen", return_value=_resp({"ok": True})):
            self.assertTrue(telegram_notify.telegram_send("hi", token="t", chat_id="1"))

    def test_api_not_ok_returns_false(self):
        resp = _resp({"ok": False, "description": "Bad Request: wrong token"})
        with mock.patch("urllib.request.urlopen", return_value=resp):
            self.assertFalse(telegram_notify.telegram_send("hi", token="t", chat_id="1"))

    def test_network_error_returns_false(self):
        with mock.patch("urllib.request.urlopen", side_effect=OSError("boom")):
            self.assertFalse(telegram_notify.telegram_send("hi", token="t", chat_id="1"))

    def test_long_text_split_and_rejoined(self):
        seen = []

        def opener(req, timeout=None):
            body = json.loads(req.data.decode("utf-8"))
            seen.append(body["text"])
            return _resp({"ok": True})

        text = "\n".join(f"line-{i:04d} " + "x" * 20 for i in range(300))
        with mock.patch("urllib.request.urlopen", side_effect=opener):
            ok = telegram_notify.telegram_send(text, token="t", chat_id="1", timeout_s=5)
        self.assertTrue(ok)
        self.assertGreater(len(seen), 1)
        for part in seen:
            self.assertLessEqual(len(part), 4096)
        self.assertEqual("\n".join(seen), text)


if __name__ == "__main__":
    unittest.main()
