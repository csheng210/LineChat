"""test_flex_room_info_card.py - 房間資訊輪播卡片(flex_room_info_card)測試。"""
from __future__ import annotations

import unittest

from formats import flex_room_info_card as fc

_ROOMS = [
    {"name": "海鷗陽台雙人房", "pdid": "51",
     "photo_url": "https://www.summer-blue.com/x.jpg",
     "price_weekday": "2480", "price_holiday": "2880",
     "detail_url": "https://www.summer-blue.com/product/item/?pdid=51"},
    {"name": "海豚陽台雙人房", "pdid": "52", "photo_url": "",
     "price_weekday": "", "price_holiday": "", "detail_url": ""},
]


class TestFlexRoomInfoCard(unittest.TestCase):
    def test_carousel_with_more_card(self):
        msg = fc.render("房間資訊", rooms=_ROOMS,
                        gallery_url="https://www.summer-blue.com/Room.aspx/Gallery/2")
        self.assertEqual(msg["type"], "flex")
        contents = msg["contents"]
        self.assertEqual(contents["type"], "carousel")
        bubbles = contents["contents"]
        self.assertEqual(len(bubbles), 3)  # 2 房 + 1 更多房間資訊
        # 第一張: 照片 + 房名 + 價格 + 詳情頁按鈕
        b0 = bubbles[0]
        body_text = " ".join(str(c.get("text", "")) for c in b0["body"]["contents"])
        self.assertIn("海鷗陽台雙人房", body_text)
        self.assertIn("NT$2,480", body_text)
        self.assertIn("NT$2,880", body_text)
        img = b0["body"]["contents"][0]
        self.assertEqual(img["type"], "image")
        # footer 兩顆按鈕: 我要訂這間(message) + 更多房間資訊(uri)
        footers = b0["footer"]["contents"]
        self.assertEqual(len(footers), 2)
        book = footers[0]["action"]
        self.assertEqual(book["type"], "message")
        self.assertEqual(book["label"], "我要訂這間")
        self.assertEqual(book["text"], "我要線上訂房 海鷗陽台雙人房")
        btn = footers[1]["action"]
        self.assertEqual(btn["type"], "uri")
        self.assertEqual(btn["label"], "更多房間資訊")
        self.assertIn("pdid=51", btn["uri"])
        # 最後一張: 更多房間資訊卡 -> Gallery 首頁
        last = bubbles[-1]
        lb = last["footer"]["contents"][0]["action"]
        self.assertEqual(lb["uri"],
                         "https://www.summer-blue.com/Room.aspx/Gallery/2")

    def test_no_more_card_without_gallery_url(self):
        msg = fc.render("x", rooms=_ROOMS[:1], gallery_url="")
        self.assertEqual(len(msg["contents"]["contents"]), 1)

    def test_note_shown_on_more_card(self):
        msg = fc.render("x", rooms=_ROOMS[:1], gallery_url="https://g",
                        note="找不到這個房型")
        last = msg["contents"]["contents"][-1]
        texts = " ".join(str(c.get("text", "")) for c in last["body"]["contents"])
        self.assertIn("找不到這個房型", texts)

    def test_missing_price_line(self):
        msg = fc.render("x", rooms=[_ROOMS[1]], gallery_url="")
        body_text = " ".join(str(c.get("text", ""))
                             for c in msg["contents"]["contents"][0]["body"]["contents"])
        self.assertIn("價格請來電", body_text)

    def test_empty_rooms_returns_none(self):
        self.assertIsNone(fc.render("x", rooms=[]))
        self.assertIsNone(fc.render("x"))
        self.assertIsNone(fc.render("x", rooms=[{"name": ""}]))


if __name__ == "__main__":
    unittest.main()
