r"""tests/test_flex_carousel_card.py - 多塊回覆 -> Flex carousel 卡片。

在 LineChatEventHandle 目錄執行:
  .venv\Scripts\python.exe -m unittest discover -s tests -v
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from formats.flex_carousel_card import build_flex, render  # noqa: E402


class TestFlexCarouselCard(unittest.TestCase):
    def test_multi_section_carousel(self):
        text = ("## 藍海天晴\n5/21-5/23 尚有空房。\n## 藍海風晴\n5/22 客滿。\n"
                "## 飛樂米\n5/21 可訂。\n## 小結\n歡迎利用線上訂房。")
        msg = render(text, guest_name="王小明", hotel_name="藍海天晴",
                     contact_urls={"藍海天晴": "https://lin.ee/x"})
        self.assertEqual(msg["contents"]["type"], "carousel")
        bubbles = msg["contents"]["contents"]
        self.assertEqual(len(bubbles), 4)
        self.assertEqual(bubbles[0]["header"]["contents"][0]["text"], "藍海天晴")
        self.assertEqual(bubbles[0]["header"]["contents"][1]["text"], "AI客服回覆")
        self.assertEqual(bubbles[0]["footer"]["contents"][0]["action"]["label"], "聯絡我們")
        self.assertIn("王小明", msg["altText"])

    def test_carousel_link_buttons_per_card(self):
        text = "## A\n說明 https://example.com/a\n## B\nhttps://example.com/b"
        msg = render(text)
        bubbles = msg["contents"]["contents"]
        self.assertEqual(len(bubbles), 2)
        btn = bubbles[0]["footer"]["contents"][0]["action"]
        self.assertEqual(btn["type"], "uri")
        self.assertEqual(btn["uri"], "https://example.com/a")

    def test_carousel_preamble_becomes_first_card(self):
        msg = render("前言提示\n## 空房\n5/21 可訂。")
        bubbles = msg["contents"]["contents"]
        self.assertEqual(len(bubbles), 2)
        self.assertEqual(bubbles[0]["header"]["contents"][0]["text"], "AI客服回覆")

    def test_too_many_sections_fallback_general(self):
        text = "\n\n".join("## 區" + str(i) + "\n內容" + str(i) for i in range(6))
        msg = render(text)
        self.assertEqual(msg["contents"]["type"], "bubble")

    def test_single_section_falls_back_to_general(self):
        msg = render("## 空房\n5/21 可訂。", hotel_name="藍海天晴",
                     contact_urls={"藍海天晴": "https://lin.ee/x"})
        self.assertEqual(msg["contents"]["type"], "bubble")
        self.assertEqual(msg["contents"]["footer"]["contents"][0]["action"]["label"], "聯絡我們")

    def test_no_heading_link_card_fallback(self):
        msg = render("訂房請見 https://example.com/book")
        btns = msg["contents"]["footer"]["contents"]
        self.assertEqual(msg["contents"]["type"], "bubble")
        self.assertEqual(btns[0]["action"]["label"], "訂房請見")

    def test_empty_returns_none(self):
        self.assertIsNone(build_flex(""))


if __name__ == "__main__":
    unittest.main()
