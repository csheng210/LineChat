r"""tests/test_flex_booking_confirm_card.py - 訂單確認卡片(確認/取消按鈕)測試。

在 LineChatEventHandle 目錄執行:
  .venv\Scripts\python.exe -m unittest discover -s tests -v
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

import formats  # noqa: E402

_ORDER = {"guest_name": "陳建聖", "guest_phone": "0912345678",
          "rooms": [{"date": "2027-06-01", "room_names": ["七美海景四人房"]},
                    {"date": "2027-06-02", "room_names": ["七美海景四人房"]}]}


class TestBookingConfirmCard(unittest.TestCase):
    def test_render_basic(self):
        msg = formats.render("flex_booking_confirm_card.py", "", order=_ORDER,
                             guest_name="陳建聖b")
        self.assertIsNotNone(msg)
        self.assertEqual(msg["type"], "flex")
        self.assertIn("訂單確認", msg["altText"])
        bubble = msg["contents"]
        body_text = "\n".join(c["text"] for c in bubble["body"]["contents"])
        self.assertIn("旅客: 陳建聖", body_text)
        self.assertIn("手機: 0912345678", body_text)
        self.assertIn("2027-06-01  七美海景四人房", body_text)
        self.assertIn("2027-06-02  七美海景四人房", body_text)

    def test_footer_buttons_message_action(self):
        msg = formats.render("flex_booking_confirm_card.py", "", order=_ORDER)
        buttons = msg["contents"]["footer"]["contents"]
        self.assertEqual([b["action"]["label"] for b in buttons], ["確認訂單", "我在想想"])
        self.assertEqual([b["action"]["type"] for b in buttons], ["message", "message"])
        self.assertEqual([b["action"]["text"] for b in buttons],
                        ["線上訂房, 我確認訂購", "線上訂房, 先取消, 我在想想"])

    def test_no_order_returns_none(self):
        self.assertIsNone(formats.render("flex_booking_confirm_card.py", "文字"))
        self.assertIsNone(formats.render("flex_booking_confirm_card.py", "", order={}))


if __name__ == "__main__":
    unittest.main()
