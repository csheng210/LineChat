"""test_flex_hotel_choice_card.py - 民宿選擇題卡片(flex_hotel_choice_card)測試。"""
from __future__ import annotations

import unittest

from formats import flex_hotel_choice_card as fc


class TestFlexHotelChoiceCard(unittest.TestCase):
    def _buttons(self, msg):
        bubbles = msg["contents"]["contents"]
        return [c["action"] for b in bubbles for c in b["footer"]["contents"]]

    def _btn_widgets(self, msg):
        bubbles = msg["contents"]["contents"]
        return [c for b in bubbles for c in b["footer"]["contents"]]

    def test_vacancy_kind(self):
        msg = fc.render("請問你想查詢哪一家民宿呢?", ask_kind="vacancy")
        acts = self._buttons(msg)
        self.assertEqual([a["label"] for a in acts],
                         ["查詢藍海風晴空房", "查詢藍海天晴空房", "查詢飛樂米空房"])
        self.assertEqual([a["text"] for a in acts],
                         ["查詢藍海風晴空房", "查詢藍海天晴空房", "查詢飛樂米空房"])
        self.assertTrue(all(a["type"] == "message" for a in acts))

    def test_rooms_kind(self):
        msg = fc.render("x", ask_kind="rooms")
        self.assertEqual([a["label"] for a in self._buttons(msg)],
                         ["看藍海風晴房間資訊", "看藍海天晴房間資訊", "看飛樂米房間資訊"])

    def test_default_vacancy(self):
        msg = fc.render("x")
        self.assertEqual(self._buttons(msg)[0]["label"], "查詢藍海風晴空房")

    def test_carousel_three_bubbles(self):
        msg = fc.render("x", ask_kind="vacancy")
        self.assertEqual(msg["contents"]["type"], "carousel")
        self.assertEqual(len(msg["contents"]["contents"]), 3)

    def test_hero_image_when_https(self):
        msg = fc.render("x", ask_kind="vacancy",
                        images={"藍海風晴": "https://example.com/a.jpg",
                                "飛樂米": "http://example.com/b.jpg"})
        bubbles = msg["contents"]["contents"]
        self.assertEqual(bubbles[0]["hero"]["url"], "https://example.com/a.jpg")
        # 飛樂米 https 才當 hero; http 用色塊標頭代替
        self.assertNotIn("hero", bubbles[2])

    def test_no_hero_without_images(self):
        msg = fc.render("x", ask_kind="vacancy")
        for b in msg["contents"]["contents"]:
            self.assertNotIn("hero", b)

    def test_distinct_button_colors(self):
        msg = fc.render("x", ask_kind="vacancy")
        btns = self._btn_widgets(msg)
        # LINE Flex button 不支援 backgroundColor(会被 reply API 判 400),
        # 三家各一色改放在 button 的 color(文字色)。
        colors = [b.get("color") for b in btns]
        self.assertEqual(len(set(colors)), 3)  # 三家各一色(每頁一顆)
        self.assertTrue(all(b.get("backgroundColor") is None for b in btns))
        self.assertTrue(all(b.get("style") == "secondary" for b in btns))

    def test_rooms_kind_bubbles(self):
        msg = fc.render("x", ask_kind="rooms")
        bubbles = msg["contents"]["contents"]
        labels = [b["footer"]["contents"][0]["action"]["label"] for b in bubbles]
        self.assertEqual(labels, ["看藍海風晴房間資訊", "看藍海天晴房間資訊", "看飛樂米房間資訊"])


if __name__ == "__main__":
    unittest.main()
