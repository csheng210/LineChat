r"""tests/test_flex_position_card.py - 位置輪播卡片(分類 5: 民宿介紹與民宿位置與交通停車與接駁服務)。

在 LineChatEventHandle 目錄執行:
  .venv\Scripts\python.exe -m unittest discover -s tests -v
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from formats.flex_position_card import build_flex, render  # noqa: E402

DOC = """# 澎湖民宿-藍海風晴 民宿位置

---

## 位置簡介

藍海風晴民宿位於馬公本島的澎南區, 近山水沙灘。

---
## 地址

民宿外觀圖片：
地址:澎湖縣馬公市山水里17-21號
google 位置: https://maps.app.goo.gl/FENGCHING

---

# 澎湖民宿-藍海天晴 民宿位置

---

## 位置簡介

藍海天晴為藍海風晴的二館, 步行約3~5分鐘可抵達山水沙灘。

---
## 地址

地址:澎湖縣馬公市山水里48-6號
google 位置: https://maps.app.goo.gl/TIANCHING

---

# 澎湖民宿-飛樂米 民宿位置

---

## 地址

地址:澎湖縣馬公市山水里182號
google 位置: https://maps.app.goo.gl/FAMILY

---

# 附近景點地圖編號

| 編號 | 景點 |
|------|------|
| 1 | 山水沙灘 |
"""
DOC = DOC.replace("\r\n", "\n")


def _nav_of(bubble):
    return bubble["footer"]["contents"][0]["action"]


class TestFlexPositionCard(unittest.TestCase):
    def test_carousel_three_pages_chat_hotel_first(self):
        msg = render(DOC, hotel_name="澎湖民宿藍海天晴")
        self.assertEqual(msg["type"], "flex")
        contents = msg["contents"]
        self.assertEqual(contents["type"], "carousel")
        bubbles = contents["contents"]
        self.assertEqual(len(bubbles), 3)
        # 第 1 頁 = 聊天的民宿(模糊比對 澎湖民宿藍海天晴 <-> 藍海天晴)
        self.assertIn("藍海天晴", bubbles[0]["header"]["contents"][0]["text"])
        self.assertEqual(_nav_of(bubbles[0])["uri"],
                         "https://maps.app.goo.gl/TIANCHING")
        # 其餘兩家維持文件順序
        self.assertIn("藍海風晴", bubbles[1]["header"]["contents"][0]["text"])
        self.assertIn("飛樂米", bubbles[2]["header"]["contents"][0]["text"])
        self.assertEqual(_nav_of(bubbles[2])["uri"],
                         "https://maps.app.goo.gl/FAMILY")

    def test_addr_and_intro_in_body(self):
        msg = render(DOC, hotel_name="澎湖民宿藍海風晴")
        b0 = msg["contents"]["contents"][0]
        body_texts = [c["text"] for c in b0["body"]["contents"]]
        self.assertTrue(any("山水里17-21號" in t for t in body_texts))
        self.assertTrue(any("山水沙灘" in t for t in body_texts))

    def test_hero_image_lookup(self):
        msg = render(DOC, hotel_name="澎湖民宿藍海天晴",
                     images={"藍海天晴": "https://x/a.jpg"})
        b0 = msg["contents"]["contents"][0]
        self.assertEqual(b0["hero"]["url"], "https://x/a.jpg")
        # 無對應圖的頁不該有 hero
        b1 = msg["contents"]["contents"][1]
        self.assertNotIn("hero", b1)

    def test_gmap_fallback_to_address_search(self):
        doc = DOC.replace("地址:澎湖縣馬公市山水里182號\ngoogle 位置: https://maps.app.goo.gl/FAMILY",
                          "地址:澎湖縣馬公市山水里182號")
        msg = render(doc, hotel_name="飛樂米|澎湖民宿")
        bubbles = msg["contents"]["contents"]
        self.assertEqual(len(bubbles), 3)
        self.assertIn("飛樂米", bubbles[0]["header"]["contents"][0]["text"])
        uri = _nav_of(bubbles[0])["uri"]
        self.assertIn("google.com/maps/search", uri)
        from urllib.parse import quote
        self.assertIn(quote("山水里182號"), uri)

    def test_intro_truncated(self):
        doc = DOC.replace("藍海風晴民宿位於馬公本島的澎南區, 近山水沙灘。",
                          "澎" * 200)
        flex = build_flex(doc, hotel_name="澎湖民宿藍海風晴")
        b0 = flex["contents"]["contents"][0]
        intro = [c["text"] for c in b0["body"]["contents"] if not c["text"].startswith("📍")][0]
        self.assertTrue(intro.endswith("…"))
        self.assertLessEqual(len(intro), 73)

    def test_section_without_nav_dropped(self):
        doc = DOC.replace(
            "# 澎湖民宿-飛樂米 民宿位置\n\n---\n\n## 地址\n\n地址:澎湖縣馬公市山水里182號\ngoogle 位置: https://maps.app.goo.gl/FAMILY",
            "# 澎湖民宿-飛樂米 民宿位置\n\n---\n\n## 地址\n\n尚無資訊")
        msg = render(doc, hotel_name="澎湖民宿藍海天晴")
        self.assertEqual(len(msg["contents"]["contents"]), 2)

    def test_unrecognized_or_empty_returns_none(self):
        self.assertIsNone(render("附近景點地圖編號\n山水沙灘"))
        self.assertIsNone(render(""))
        self.assertIsNone(render(None))

    def test_http_image_not_used_as_hero(self):
        """LINE Flex 圖片僅支援 https: 非 https 網址不用 hero(色塊標頭)。"""
        msg = render(DOC, hotel_name='澎湖民宿藍海天晴',
                     images={'藍海天晴': 'http://x/a.jpg',
                             '藍海風晴': 'https://x/b.jpg'})
        bubbles = msg['contents']['contents']
        # 第 1 頁 天晴 http -> 無 hero; 第 2 頁 風晴 https -> 有 hero
        self.assertNotIn('hero', bubbles[0])
        self.assertEqual(bubbles[1]['hero']['url'], 'https://x/b.jpg')

    def test_alt_text(self):
        msg = render(DOC, guest_name="王小明", hotel_name="澎湖民宿藍海天晴")
        self.assertIn("藍海天晴", msg["altText"])
        self.assertIn("王小明", msg["altText"])


    def test_heading_intro_variant_parsed(self):
        """md 段標題變體: 『民宿介紹與位置』(2026-12-25 改名後) 也要認得。"""
        doc = ("# 澎湖民宿-藍海風晴 民宿介紹與位置\n\n"
               "## 位置簡介\n\n"
               "藍海風晴民宿位於馬公本島的澎南區, 近山水沙灘。\n\n"
               "## 民宿介紹官網\n\nhttps://example.com\n\n"
               "## 地址\n\n地址:澎湖縣馬公市山水里17-21號\n"
               "google 位置: https://maps.app.goo.gl/FENGCHING\n")
        msg = render(doc, guest_name="王小明", hotel_name="澎湖民宿藍海天晴")
        self.assertIsNotNone(msg)
        bubbles = msg["contents"]["contents"]
        self.assertEqual(len(bubbles), 1)
        addr = bubbles[0]["body"]["contents"][0]["text"]
        self.assertIn("17-21號", addr)
        self.assertEqual(bubbles[0]["footer"]["contents"][0]["action"]["uri"],
                         "https://maps.app.goo.gl/FENGCHING")


if __name__ == "__main__":
    unittest.main()
