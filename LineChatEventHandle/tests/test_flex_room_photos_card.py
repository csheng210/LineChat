"""test_flex_room_photos_card.py - 房間照片輪播卡片(flex_room_photos_card)測試。"""
from __future__ import annotations

import unittest

from formats import flex_room_photos_card as fc

_PHOTOS = ["https://www.summer-blue.com/catalog_r/D81_1.jpg",
           "https://www.summer-blue.com/catalog_r/D81_2.jpg",
           "https://www.summer-blue.com/catalog_r/D81_3.jpg"]
_DETAIL = "https://www.summer-blue.com/product/item/?pdid=1"


class TestFlexRoomPhotosCard(unittest.TestCase):
    def test_carousel_one_bubble_per_photo(self):
        msg = fc.render("房間照片", room_photos=_PHOTOS,
                        room_name="馬公海景四人房", detail_url=_DETAIL)
        self.assertEqual(msg["type"], "flex")
        contents = msg["contents"]
        self.assertEqual(contents["type"], "carousel")
        bubbles = contents["contents"]
        self.assertEqual(len(bubbles), 3)
        b0 = bubbles[0]
        img = b0["body"]["contents"][0]
        self.assertEqual(img["type"], "image")
        self.assertEqual(img["url"], _PHOTOS[0])
        self.assertEqual(img["aspectRatio"], "20:13")
        header_text = " ".join(str(c.get("text", "")) for c in b0["header"]["contents"])
        self.assertIn("馬公海景四人房", header_text)
        self.assertIn("1/3", header_text)
        # footer 兩顆按鈕: 我要訂這間(message) + 查看房間詳情(uri)
        footers = b0["footer"]["contents"]
        self.assertEqual(len(footers), 2)
        book = footers[0]["action"]
        self.assertEqual(book["type"], "message")
        self.assertEqual(book["text"], "我要線上訂房 馬公海景四人房")
        btn = footers[1]["action"]
        self.assertEqual(btn["type"], "uri")
        self.assertEqual(btn["label"], "查看房間詳情")
        self.assertEqual(btn["uri"], _DETAIL)

    def test_no_footer_without_detail_url(self):
        msg = fc.render("x", room_photos=_PHOTOS[:1])
        self.assertIsNone(msg["contents"]["contents"][0]["footer"])

    def test_booking_button_without_detail_url(self):
        # 有房名但無詳情頁網址 -> 只剩「我要訂這間」message 按鈕
        msg = fc.render("x", room_photos=_PHOTOS[:1], room_name="海景四人房")
        footers = msg["contents"]["contents"][0]["footer"]["contents"]
        self.assertEqual(len(footers), 1)
        self.assertEqual(footers[0]["action"]["type"], "message")
        self.assertEqual(footers[0]["action"]["text"], "我要線上訂房 海景四人房")

    def test_empty_photos_returns_none(self):
        self.assertIsNone(fc.render("x", room_photos=[], room_name="房"))
        self.assertIsNone(fc.render("x", room_photos=None))

    def test_non_https_photos_dropped(self):
        # 全部非 https -> None(LINE flex 圖需 https); 部分非 https -> 只留 https
        mixed = ["http://www.summer-blue.com/a.jpg"] + _PHOTOS[:2]
        self.assertIsNone(fc.render("x", room_photos=["http://a/b.jpg"]))
        msg = fc.render("x", room_photos=mixed)
        urls = [c["url"] for b in msg["contents"]["contents"]
                for c in b["body"]["contents"] if c.get("type") == "image"]
        self.assertEqual(urls, _PHOTOS[:2])

    def test_dedupe_and_cap_12(self):
        many = [f"https://x/{n}.jpg" for n in range(20)]
        msg = fc.render("x", room_photos=many + many[:5])
        self.assertEqual(len(msg["contents"]["contents"]), 12)

    def test_alt_text_with_guest_and_room(self):
        msg = fc.render("x", room_photos=_PHOTOS[:1], room_name="海景四人房",
                        guest_name="王小明")
        self.assertIn("王小明", msg["altText"])
        self.assertIn("海景四人房", msg["altText"])

    def test_room_name_empty_header(self):
        msg = fc.render("x", room_photos=_PHOTOS[:1])
        header_text = " ".join(str(c.get("text", ""))
                               for c in msg["contents"]["contents"][0]["header"]["contents"])
        self.assertIn("房間照片 1/1", header_text)


if __name__ == "__main__":
    unittest.main()