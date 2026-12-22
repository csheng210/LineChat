r"""tests/test_flex_general_card.py - 通用 Flex 卡片(AI客服回覆 + 聯絡我們)。

在 LineChatEventHandle 目錄執行:
  .venv\Scripts\python.exe -m unittest discover -s tests -v
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from formats.flex_general_card import build_flex, render  # noqa: E402


class TestFlexGeneralCard(unittest.TestCase):
    def test_basic_layout(self):
        msg = render("您好, 6/1 尚有空房。", guest_name="王小明",
                     hotel_name="飛樂米",
                     contact_urls={"飛樂米": "https://lin.ee/x",
                                   "default": "https://lin.ee/d"})
        self.assertEqual(msg["type"], "flex")
        bubble = msg["contents"]
        self.assertEqual(bubble["type"], "bubble")
        self.assertEqual(bubble["header"]["contents"][0]["text"], "AI客服回覆")
        self.assertEqual(bubble["header"]["contents"][1]["text"], "王小明")
        self.assertEqual(bubble["body"]["contents"][0]["text"], "您好, 6/1 尚有空房。")
        btn = bubble["footer"]["contents"][0]
        self.assertEqual(btn["action"]["type"], "uri")
        self.assertEqual(btn["action"]["label"], "聯絡我們")
        self.assertEqual(btn["action"]["uri"], "https://lin.ee/x")

    def test_lookup_default_and_fallback(self):
        # 民宿無對應 -> default
        msg = render("內容", hotel_name="未知民宿",
                     contact_urls={"default": "https://lin.ee/d"})
        self.assertEqual(msg["contents"]["footer"]["contents"][0]["action"]["uri"],
                         "https://lin.ee/d")
        # 互相包含(澎湖民宿藍海天晴 <-> 藍海天晴)
        msg2 = render("內容", hotel_name="澎湖民宿藍海天晴",
                      contact_urls={"藍海天晴": "https://lin.ee/b"})
        self.assertEqual(msg2["contents"]["footer"]["contents"][0]["action"]["uri"],
                         "https://lin.ee/b")
        # 完全無設定 -> message action
        msg3 = render("內容")
        a = msg3["contents"]["footer"]["contents"][0]["action"]
        self.assertEqual(a["type"], "message")
        self.assertEqual(a["label"], "聯絡我們")

    def test_booking_button_added(self):
        """有訂房網址 -> footer 加「線上訂房」uri 按鈕(帶日期)置前, 聯絡我們轉 secondary。"""
        flex = build_flex("您好, 5/21-5/23 可訂。", hotel_name="藍海天晴",
                          contact_urls={"藍海天晴": "https://lin.ee/x"},
                          booking_urls={"藍海天晴": "http://x/book/?no=105"},
                          checkin="2027-05-21", checkout="2027-05-23")
        btns = flex["contents"]["footer"]["contents"]
        self.assertEqual(len(btns), 2)
        self.assertEqual(btns[0]["action"]["label"], "線上訂房")
        self.assertEqual(btns[0]["action"]["uri"],
                         "http://x/book/?no=105&from=2027-05-21&to=2027-05-23")
        self.assertEqual(btns[1]["action"]["label"], "聯絡我們")
        self.assertEqual(btns[1]["style"], "secondary")

    def test_no_booking_urls_single_contact_button(self):
        flex = build_flex("您好", hotel_name="藍海天晴",
                          contact_urls={"藍海天晴": "https://lin.ee/x"})
        btns = flex["contents"]["footer"]["contents"]
        self.assertEqual(len(btns), 1)
        self.assertEqual(btns[0]["action"]["label"], "聯絡我們")
        self.assertEqual(btns[0]["style"], "primary")

    def test_empty_text_returns_none(self):
        self.assertIsNone(render("   "))
        self.assertIsNone(build_flex(""))


if __name__ == "__main__":
    unittest.main()
