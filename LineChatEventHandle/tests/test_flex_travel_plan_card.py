r"""tests/test_flex_travel_plan_card.py - 旅遊計畫書輪播卡片(travel_agent 狀態1)。

在 LineChatEventHandle 目錄執行:
  .venv\Scripts\python.exe -m unittest discover -s tests -v
"""
from __future__ import annotations

import copy
import json
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from formats.flex_travel_plan_card import build_flex, render  # noqa: E402


def _card():
    """4天3夜計畫卡 (總覽+4天+注意事項 -> 6 bubble)。"""
    return {
        "dmid": 52726, "contact": "陳小鈞",
        "travel_start": "2027-06-05", "travel_end": "2027-06-08",
        "nights": 3, "days_count": 4,
        "intro": "陳小鈞 您好, 共 4 天 3 夜, 行程如下 (可再調整)",
        "overview": {
            "stay": ["6/5 15:30 入住 藍海天晴 · 海豚陽台二人房 (3 晚)",
                     "6/8 11:00 退房"],
            "transfers": ["6/5 12:00 接 馬公機場 > 藍海天晴",
                          "6/8 16:00 送 藍海天晴 > 馬公機場"],
            "transport": ["6/5~6/7 重型機車(3天)"],
        },
        "days": [
            {"day": 1, "date": "2027-06-05",
             "items": [
                 {"time": "12:00", "name": "接 馬公機場 > 藍海天晴",
                  "provider": "", "pdid": 13},
                 {"time": "15:00", "name": "海洋牧場含半潛艇", "provider": "和慶",
                  "pdid": 436, "url": "https://www.summer-blue.com/product/item/?pdid=436",
                  "photos": ["https://www.summer-blue.com/x/436a.jpg",
                             "https://www.summer-blue.com/x/436b.jpg"]}]},
            {"day": 2, "date": "2027-06-06",
             "items": [
                 {"time": "08:00", "name": "南方四島加七美(含機車)",
                  "provider": "南海金八達", "pdid": 2923},
                 {"time": "18:00", "name": "BBQ吃到飽", "provider": "夏日燒烤",
                  "pdid": 672}]},
            {"day": 3, "date": "2027-06-07",
             "items": [{"time": "08:00", "name": "吉貝水上活動(含機車)",
                        "provider": "旗豐快艇", "pdid": 777}]},
            {"day": 4, "date": "2027-06-08",
             "items": [{"time": "16:00", "name": "送 藍海天晴 > 馬公機場",
                        "provider": "", "pdid": 13}]},
        ],
        "notes": {"checkin": "15:30", "checkout": "11:00",
                  "lines": ["入住時間下午 15:00", "住宿包含早餐, 7~9 點"]},
    }


def _all_text(contents) -> str:
    """carousel/bubble 樹 -> 全部文字節點串接(斷言用)。"""
    parts = []

    def walk(node):
        if isinstance(node, dict):
            if node.get("type") == "text" and node.get("text"):
                parts.append(str(node["text"]))
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for x in node:
                walk(x)

    walk(contents)
    return " ".join(parts)


class TestFlexTravelPlanCard(unittest.TestCase):
    def test_six_bubbles_golden(self):
        flex = build_flex("", plan_card=_card(), guest_name="陳小鈞",
                          hotel_name="澎湖民宿藍海天晴",
                          contact_urls={"default": "https://lin.ee/d"})
        self.assertIsNotNone(flex)
        contents = flex["contents"]
        self.assertEqual(contents["type"], "carousel")
        bubbles = contents["contents"]
        self.assertEqual(len(bubbles), 6)  # 總覽 + 4 天 + 注意事項
        self.assertEqual(flex["altText"], "陳小鈞 旅遊計畫書")
        text = _all_text(contents)
        for expect in ("6/5 15:30 入住 藍海天晴 · 海豚陽台二人房 (3 晚)",
                       "6/8 11:00 退房", "6/5 12:00 接 馬公機場 > 藍海天晴",
                       "6/5~6/7 重型機車(3天)", "D1 6/5", "D2 6/6", "D4 6/8",
                       "15:00 海洋牧場含半潛艇 (和慶)", "南方四島加七美(含機車)",
                       "Check in 15:30 · Check out 11:00", "住宿包含早餐, 7~9 點"):
            self.assertIn(expect, text)

    def test_day4_empty_shows_free_day(self):
        card = _card()
        card["days"][3]["items"] = []
        flex = build_flex("", plan_card=card)
        text = _all_text(flex["contents"])
        self.assertIn("自由活動 · 返程", text)

    def test_photo_only_https(self):
        card = _card()
        card["days"][0]["items"][1]["photos"] = ["http://insecure/x.jpg"]
        flex = build_flex("", plan_card=card)
        self.assertNotIn("insecure/x.jpg",
                         json.dumps(flex["contents"], ensure_ascii=False))

    def test_photo_grid_per_item(self):
        """逐項目九宮格: 4 張 -> 取 3 張(1列); 2 張 -> 取 1 張(整幅單圖)."""
        card = _card()
        card["days"][0]["items"][0]["photos"] = [
            "https://www.summer-blue.com/x/1{}.jpg".format(i) for i in range(4)]
        flex = build_flex("", plan_card=card)
        blob = json.dumps(flex["contents"], ensure_ascii=False)
        self.assertIn("https://www.summer-blue.com/x/10.jpg", blob)
        self.assertIn("https://www.summer-blue.com/x/11.jpg", blob)
        self.assertIn("https://www.summer-blue.com/x/12.jpg", blob)
        self.assertNotIn("x/13.jpg", blob)  # 4 張 -> 取 3
        self.assertIn("https://www.summer-blue.com/x/436a.jpg", blob)
        self.assertNotIn("436b.jpg", blob)  # 2 張 -> 取 1
        n_img = blob.count('"type": "image"') + blob.count('"type":"image"')
        self.assertEqual(n_img, 4)  # 3 + 1

    def test_grid_multiple_of_three(self):
        """8 張 -> 取 6; 5 張 -> 取 3 (張數無條件捨去至 3 的倍數)."""
        card = _card()
        card["days"][0]["items"][1]["photos"] = [
            "https://www.summer-blue.com/x/{}.jpg".format(i) for i in range(8)]
        flex = build_flex("", plan_card=card)
        blob = json.dumps(flex["contents"], ensure_ascii=False)
        self.assertIn("x/5.jpg", blob)
        self.assertNotIn("x/6.jpg", blob)
        n_img = blob.count('"type": "image"') + blob.count('"type":"image"')
        self.assertEqual(n_img, 6)
        card["days"][0]["items"][1]["photos"] = [
            "https://www.summer-blue.com/x/y{}.jpg".format(i) for i in range(5)]
        flex = build_flex("", plan_card=card)
        blob = json.dumps(flex["contents"], ensure_ascii=False)
        self.assertIn("y2.jpg", blob)
        self.assertNotIn("y3.jpg", blob)

    def test_fewer_than_three_takes_one(self):
        """不足 3 張 -> 取 1 張整幅單圖."""
        card = _card()
        card["days"][0]["items"][1]["photos"] = [
            "https://www.summer-blue.com/x/only.jpg",
            "https://www.summer-blue.com/x/second.jpg"]
        flex = build_flex("", plan_card=card)
        blob = json.dumps(flex["contents"], ensure_ascii=False)
        self.assertIn("x/only.jpg", blob)
        self.assertNotIn("second.jpg", blob)
        self.assertIn("20:13", blob)  # 整幅單圖

    def test_grid_caps_at_nine(self):
        """超過 9 張省略, 恰好留前 9 張."""
        card = _card()
        card["days"][0]["items"][1]["photos"] = [
            "https://www.summer-blue.com/x/{}.jpg".format(i) for i in range(12)]
        flex = build_flex("", plan_card=card)
        blob = json.dumps(flex["contents"], ensure_ascii=False)
        n_img = blob.count('"type": "image"') + blob.count('"type":"image"')
        self.assertEqual(n_img, 9)
        self.assertIn("x/8.jpg", blob)
        self.assertNotIn("x/9.jpg", blob)

    def test_item_text_link_to_product(self):
        """項目文字帶 url -> text+action 商品頁連結(靠左、底線); 沒有 url 不產連結."""
        card = _card()
        flex = build_flex("", plan_card=card)
        blob = json.dumps(flex["contents"], ensure_ascii=False)
        self.assertIn("https://www.summer-blue.com/product/item/?pdid=436", blob)
        self.assertIn("underline", blob)
        self.assertNotIn("product/item/?pdid=13", blob)  # 接送項目 fixture 無 url

    def test_legacy_single_photo_still_renders(self):
        """舊資料單張 photo (無 photos) 仍渲染單圖."""
        card = _card()
        card["days"][1]["items"][0]["photo"] = "https://www.summer-blue.com/x/old.jpg"
        flex = build_flex("", plan_card=card)
        blob = json.dumps(flex["contents"], ensure_ascii=False)
        self.assertIn("https://www.summer-blue.com/x/old.jpg", blob)

    def test_day_headers_without_ai_title(self):
        """第二張起 header 不再带「AI客服回覆」; 第一張總覽保留."""
        card = _card()
        flex = build_flex("", plan_card=card)
        bubbles = flex["contents"]["contents"]

        def header_text(b):
            return "".join(t.get("text", "")
                           for t in (b.get("header") or {}).get("contents") or [])

        self.assertIn("AI客服回覆", header_text(bubbles[0]))
        for b in bubbles[1:]:
            self.assertNotIn("AI客服回覆", header_text(b))
            self.assertTrue(header_text(b).strip())

    def test_desc_between_photo_and_nav_with_separator(self):
        """區塊順序: 照片 -> 集合地點說明 -> 導航按鈕; 項目間有 separator."""
        card = _card()
        it = card["days"][0]["items"][1]
        it["map_url"] = "https://www.google.com/maps/search/?api=1&query=1,1"
        it["desc"] = "抵達南海遊客中心報到"
        flex = build_flex("", plan_card=card)
        bubble = flex["contents"]["contents"][1]
        blob = json.dumps(bubble["body"], ensure_ascii=False)
        pos_img = blob.find("436a.jpg")
        pos_desc = blob.find("南海遊客中心")
        pos_btn = blob.find("query=1,1")
        self.assertGreater(pos_img, 0)
        self.assertGreater(pos_desc, pos_img)
        self.assertGreater(pos_btn, pos_desc)
        self.assertIn("separator", blob)

    def test_bottom_summary_removed(self):
        """底部摘要已移除: 即使 day 資料帶 summary 欄位也不渲染."""
        card = _card()
        card["days"][1]["summary"] = "跳島加燒烤"
        card["days"][1]["summary_from"] = "llm"
        flex = build_flex("", plan_card=card)
        self.assertNotIn("跳島加燒烤", _all_text(flex["contents"]))

    def test_nav_button_per_item(self):
        """有 map_url 的項目 -> 該項目下方有導航按鈕(uri); 沒有則不產."""
        card = _card()
        card["days"][0]["items"][0]["map_url"] = \
            "https://www.google.com/maps/search/?api=1&query_place_id=ChIJx"
        card["days"][1]["items"][1]["map_url"] = \
            "https://www.google.com/maps/search/?api=1&query_place_id=ChIJy"
        flex = build_flex("", plan_card=card)
        blob = json.dumps(flex["contents"], ensure_ascii=False)
        self.assertIn("ChIJx", blob)
        self.assertIn("ChIJy", blob)
        self.assertNotIn("ChIJz", blob)
        self.assertIn("underline", blob)  # 商品頁文字連結有底線
        # 按鈕 = 2 個導航按鈕 + 注意事項卡 footer 聯絡按鈕 = 3
        self.assertEqual(blob.count('"type": "button"')
                         + blob.count('"type":"button"'), 3)

    def test_nav_button_https_only(self):
        card = _card()
        card["days"][0]["items"][0]["map_url"] = "http://insecure/map"
        flex = build_flex("", plan_card=card)
        blob = json.dumps(flex["contents"], ensure_ascii=False)
        self.assertNotIn("insecure/map", blob)

    def test_over_limit_days_returns_none(self):
        card = _card()
        card["days"] = [{"day": i, "date": "2027-07-0{}".format(i % 9 + 1),
                         "items": []} for i in range(1, 12)]
        card["days_count"] = 11
        self.assertIsNone(build_flex("", plan_card=card))  # 11+2 > 12

    def test_malformed_plan_card_returns_none(self):
        self.assertIsNone(build_flex("", plan_card=None))
        self.assertIsNone(build_flex("", plan_card={"days": []}))
        self.assertIsNone(build_flex("", plan_card={"days": "x"}))

    def test_oversize_json_returns_none(self):
        card = _card()
        card["intro"] = "長" * 50000
        self.assertIsNone(build_flex("", plan_card=card))

    def test_render_interface(self):
        msg = render("文字計畫書", plan_card=_card(), guest_name="陳建聖b")
        self.assertEqual(msg["type"], "flex")
        self.assertEqual(msg["altText"], "陳建聖b 旅遊計畫書")
        self.assertEqual(msg["contents"]["type"], "carousel")
        self.assertIsNone(render("文字", plan_card=None))


if __name__ == "__main__":
    unittest.main()
