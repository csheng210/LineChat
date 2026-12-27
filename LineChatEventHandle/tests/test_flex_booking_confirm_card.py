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
        self.assertIn("2027-06-01:", body_text)
        self.assertIn("2027-06-01:\n  七美海景四人房", body_text)
        self.assertIn("2027-06-02:\n  七美海景四人房", body_text)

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


class TestBookingConfirmCardPrices(unittest.TestCase):
    """order.prices(空房前置檢查帶入) -> 房間列附價格。"""

    def test_price_shown_per_room(self):
        order = dict(_ORDER)
        order["prices"] = [
            {"date": "2027-06-01", "room": "七美海景四人房",
             "price": "2500", "price_name": "旺季"},
            {"date": "2027-06-02", "room": "七美海景四人房",
             "price": "n/a", "price_name": "平日"},  # 非數字價格 -> 不顯示
        ]
        msg = formats.render("flex_booking_confirm_card.py", "", order=order)
        body_text = "\n".join(c["text"] for c in msg["contents"]["body"]["contents"])
        self.assertIn("2027-06-01:\n  七美海景四人房: NT$2,500", body_text)
        self.assertNotIn("旺季", body_text)
        self.assertIn("2027-06-02:\n  七美海景四人房\n", body_text + "\n")  # 無價格: 純房名
        self.assertNotIn("NT$21,700", body_text)

    def test_no_prices_unchanged(self):
        msg = formats.render("flex_booking_confirm_card.py", "", order=_ORDER)
        body_text = "\n".join(c["text"] for c in msg["contents"]["body"]["contents"])
        self.assertIn("2027-06-01:", body_text)
        self.assertIn("  七美海景四人房", body_text)
        self.assertNotIn("NT$", body_text)


class TestBookingConfirmCardPromotion(unittest.TestCase):
    """order.promotion(apply_promotions 帶入) -> 小計/優惠/總價。"""

    _PROMO = {"applied": True, "base_total": 4960, "discount_total": 300,
              "final_total": 4660,
              "details": [{"room": "七美海景四人房", "rule_id": "two_nights_minus_300",
                           "rule_name": "連續兩晚優惠", "nights": 2, "discount": 300}],
              "note": "", "error": ""}

    def test_promotion_lines_rendered(self):
        order = dict(_ORDER)
        order["promotion"] = self._PROMO
        msg = formats.render("flex_booking_confirm_card.py", "", order=order)
        body_text = "\n".join(c["text"] for c in msg["contents"]["body"]["contents"])
        self.assertIn("合計: NT$4,960", body_text)
        self.assertIn("適用優惠方案: 連續兩晚優惠", body_text)
        self.assertIn("優惠減價: -NT$300", body_text)
        self.assertIn("最終價格: NT$4,660", body_text)

    def test_promotion_zero_discount_not_rendered(self):
        order = dict(_ORDER)
        promo = dict(self._PROMO)
        promo["discount_total"] = 0
        order["promotion"] = promo
        msg = formats.render("flex_booking_confirm_card.py", "", order=order)
        body_text = "\n".join(c["text"] for c in msg["contents"]["body"]["contents"])
        self.assertNotIn("合計", body_text)
        self.assertNotIn("最終價格", body_text)

    def test_no_promotion_unchanged(self):
        msg = formats.render("flex_booking_confirm_card.py", "", order=_ORDER)
        body_text = "\n".join(c["text"] for c in msg["contents"]["body"]["contents"])
        self.assertNotIn("合計", body_text)
        self.assertNotIn("適用優惠方案", body_text)
        self.assertNotIn("最終價格", body_text)


class TestBookingConfirmCardTraditional(unittest.TestCase):
    """顯示內容簡轉繁 + 價格只顯示數字。"""

    def test_simplified_room_name_converted(self):
        order = {"guest_name": "陳建聖", "guest_phone": "0912345678",
                 "rooms": [{"date": "2027-06-01",
                            "room_names": ["海豚陽台双人房"]}],
                 "prices": [{"date": "2027-06-01", "room": "海豚陽台双人房",
                             "price": "1700", "price_name": "淡季"}]}
        msg = formats.render("flex_booking_confirm_card.py", "", order=order)
        body_text = "\n".join(c["text"] for c in msg["contents"]["body"]["contents"])
        self.assertIn("海豚陽台雙人房: NT$1,700", body_text)
        self.assertNotIn("海豚陽台双人房", body_text)
        self.assertNotIn("/晚", body_text)
        self.assertNotIn("淡季", body_text)


if __name__ == "__main__":
    unittest.main()
