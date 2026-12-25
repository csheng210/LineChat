r"""tests/test_flex_room_card.py - room_agent Markdown 報告 -> Flex 卡片。

在 LineChatEventHandle 目錄執行:
  .venv\Scripts\python.exe -m unittest discover -s tests -v
"""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from formats.flex_room_card import (  # noqa: E402
    parse_room_report, build_flex, build_flex_from_report, render,
)

# room_agent(/api/room/report) 真實回報的 Markdown 樣板。
REPORT = """### ✅ 可連續入住

**飛樂米（全年價，每晚 NT$2,280）**

| 房型 | 5/6 | 5/7 | 每晚價 | 兩晚合計 |
|---|---|---|---|---|
| 標準雙人房 | ○ | ○ | 2,280 | 4,560 |
| 四人家庭房 | ○ | ○ | 3,100 | 6,200 |

**藍海天晴（大旺季）**

| 房型 | 5/6 | 5/7 | 每晚價 | 兩晚合計 |
| 海景二人房 | ○ | ○ | 3,200 | 6,400 |

### ⚠️ 部分晚數客滿

- **藍海風晴**：望安海景二人房（2,880）、員貝二人房（2,480）→ 僅 **5/6** 可訂

### 建議回覆客人

您好, 5/6-5/7 飛樂米與藍海天晴都可連住...
"""


class TestParseRoomReport(unittest.TestCase):
    def test_three_hotels_with_status_and_prices(self):
        blocks = parse_room_report(REPORT)
        self.assertEqual([b["hotel"] for b in blocks], ["飛樂米", "藍海天晴", "藍海風晴"])
        self.assertEqual([b["status"] for b in blocks], ["ok", "ok", "partial"])
        feilemi = blocks[0]
        self.assertEqual(feilemi["subtitle"], "（全年價，每晚 NT$2,280）")
        self.assertEqual(len(feilemi["rooms"]), 2)
        self.assertEqual(feilemi["rooms"][0]["name"], "標準雙人房")
        self.assertEqual(feilemi["rooms"][0]["per_night"], "2,280")
        self.assertEqual(feilemi["rooms"][0]["total"], "4,560")
        # ⚠️ 節的條列房型: 名稱+價格抽出, → 後作 note
        fengqing = blocks[2]
        self.assertEqual([(r["name"], r["per_night"]) for r in fengqing["rooms"]],
                         [("望安海景二人房", "2,880"), ("員貝二人房", "2,480")])
        self.assertIn("僅 **5/6** 可訂", fengqing["rooms"][-1]["note"])

    def test_suggest_section_skipped(self):
        # 「建議回覆客人」節不產卡片。
        blocks = parse_room_report(REPORT)
        self.assertNotIn("建議回覆客人", [b["hotel"] for b in blocks])

    def test_empty_and_garbage(self):
        self.assertEqual(parse_room_report(""), [])
        self.assertEqual(parse_room_report("沒有結構的文字"), [])

    def test_hash_layout_real_report(self):
        # 版型 B: room_agent 真實回報(## 🏠 民宿名 + | 房型 | 可訂 | 價格 | + ❌/👉 行)。
        report = (
            "已查到三家民宿的空房與價格。\n\n---\n\n"
            "## 🏠 藍海風晴(共 42 間房)\n"
            "**5/6 尚有空房(各可訂 1 間):**\n"
            "| 房型 | 可訂 | 價格 |\n"
            "|---|---|---|\n"
            "| 員貝二人房 | 1 | NT$2,480 |\n"
            "| 望安海景二人房 | 1 | NT$2,880 |\n"
            "❌ 客滿:馬公海景四人房\n"
            "👉 兩位大人推薦:**員貝二人房 $2,480**(最便宜)\n\n"
            "## 🏠 飛樂米(共 119 間房)\n"
            "| 房型 | 可訂 | 價格 |\n"
            "| 愛爾蘭海 雙人房 | 各 1 | NT$2,280 |\n\n"
            "### 💡 小結\n"
            "- **最省**:飛樂米 雙人房 $2,280\n"
        )
        blocks = parse_room_report(report)
        self.assertEqual([b["hotel"] for b in blocks], ["藍海風晴", "飛樂米"])
        # ❌ 客滿行 -> 該民宿降 partial + notes; 👉 推薦行 also 記入 notes
        fq = blocks[0]
        self.assertEqual(fq["status"], "partial")
        self.assertTrue(any("客滿" in n for n in fq["notes"]))
        self.assertTrue(any("員貝二人房 $2,480" in n for n in fq["notes"]))
        self.assertEqual(fq["rooms"][0]["per_night"], "NT$2,480")
        self.assertEqual(fq["rooms"][0]["total"], "")
        # 無 ❌ 行的民宿維持 ok; 小結節不產卡片
        self.assertEqual(blocks[1]["status"], "ok")
        flex = build_flex_from_report(report)
        self.assertEqual(len(flex["contents"]["contents"]), 2)

    def test_matrix_layout_with_bold_hash_header(self):
        # 版型 C: 粗體 **🏠 民宿名**(無分節) + 空房矩陣(| 房型 | 5/21(四) | ... |, ✅$價/❌客滿)。
        report = (
            "已查到三家民宿的即時房況:\n\n---\n\n"
            "**🏠 藍海風晴**(6 種房型，每日 6 間)\n"
            "| 房型 | 5/21(四) | 5/22(五) |\n"
            "|---|---|---|\n"
            "| 員貝二人房 | ✅ $1,880 | ❌客滿 |\n"
            "| 風櫃四人房 | ✅ $2,780 | ✅ $3,180 |\n\n"
            "## 🏠 飛樂米\n"
            "| 房型 | 5/21(四) | 5/22(五) |\n"
            "|---|---|---|\n"
            "| 愛爾蘭海二人房 | ❌ | ❌ |\n"
        )
        blocks = parse_room_report(report)
        self.assertEqual([b["hotel"] for b in blocks], ["藍海風晴", "飛樂米"])
        fq = blocks[0]
        self.assertEqual(fq["subtitle"], "(6 種房型，每日 6 間)")
        self.assertEqual(fq["status"], "partial")   # 有 ❌ -> partial
        self.assertEqual(fq["rooms"][0]["note"], "5/21 $1,880・5/22 客滿")
        self.assertEqual(fq["rooms"][1]["note"], "5/21 $2,780・5/22 $3,180")
        flex = build_flex_from_report(report)
        self.assertEqual(len(flex["contents"]["contents"]), 2)
        # 新 body 依日期分群: 日期標額 + 該日可訂房型/價格分列。
        body_texts = []
        for row in flex["contents"]["contents"][0]["body"]["contents"]:
            for c in row.get("contents", [row]):
                body_texts.append(c.get("text", ""))
        self.assertIn("5/21", body_texts)
        self.assertIn("$1,880", body_texts)
        i21 = body_texts.index("5/21")
        i22 = body_texts.index("5/22")
        # 5/21: 員貝可訂; 5/22: 員貝客滿不顯示, 風櫃可訂
        self.assertIn("\u54e1\u8c9d\u4e8c\u4eba\u623f", body_texts[i21 + 1:i22])
        self.assertNotIn("\u54e1\u8c9d\u4e8c\u4eba\u623f", body_texts[i22 + 1:])
        self.assertIn("\u98a8\u6ac3\u56db\u4eba\u623f", body_texts[i22 + 1:])

    def test_date_row_layout(self):
        # 日期列版: | 日期 | 尚有空房房型 | 淨價 |
        report = (
            "## 🏠 藍海風晴(共 42 間房)\n"
            "| 日期 | 尚有空房房型 | 淨價 |\n"
            "|---|---|---|\n"
            "| 5/20 | 七美海景四人房、員貝二人房 | 3,180 / 1,880 |\n"
            "| 5/21 | 員貝二人房 | 2,280 |\n"
        )
        blocks = parse_room_report(report)
        self.assertEqual(len(blocks), 1)
        rooms = blocks[0]["rooms"]
        self.assertEqual(rooms[0]["name"], "5/20")
        self.assertEqual(rooms[0]["note"], "七美海景四人房、員貝二人房")
        self.assertEqual(rooms[0]["per_night"], "3,180 / 1,880")
        self.assertEqual(rooms[1]["note"], "員貝二人房")
        self.assertEqual(rooms[1]["per_night"], "2,280")


class TestBuildFlex(unittest.TestCase):
    def test_carousel_shape(self):
        flex = build_flex_from_report(REPORT)
        self.assertIsNotNone(flex)
        self.assertIn("房型房況與價格", flex["altText"])
        contents = flex["contents"]
        self.assertEqual(contents["type"], "carousel")
        self.assertEqual(len(contents["contents"]), 3)  # 每民宿一個 bubble
        b0 = contents["contents"][0]
        self.assertEqual(b0["type"], "bubble")
        # footer 有「確認空房」message action 按鈕
        btn = b0["footer"]["contents"][0]
        self.assertEqual(btn["action"]["type"], "message")
        self.assertEqual(btn["action"]["label"], "確認空房")
        self.assertEqual(btn["action"]["text"], "我想確認空房與價格")
        # 未給頭圖時無 hero(色塊標頭)
        self.assertNotIn("hero", b0)

    def test_guest_name_and_confirm_text_and_images(self):
        flex = build_flex_from_report(
            REPORT, guest_name="王小明", confirm_text="想確認 5/6 空房",
            images={"飛樂米": "https://example.com/f.jpg"})
        self.assertIn("王小明", flex["altText"])
        b0, _b1, b2 = flex["contents"]["contents"]
        self.assertEqual(b0["footer"]["contents"][0]["action"]["text"], "想確認 5/6 空房")
        self.assertEqual(b0["hero"]["url"], "https://example.com/f.jpg")
        self.assertNotIn("hero", b2)

    def test_unparseable_report_returns_none(self):
        self.assertIsNone(build_flex_from_report("完全不是報告"))
        self.assertIsNone(build_flex([]))

    def test_render_interface(self):
        # formats/ 統一介面: render() 回完整 LINE flex 訊息 dict。
        msg = render(REPORT, guest_name="王小明")
        self.assertEqual(msg["type"], "flex")
        self.assertEqual(msg["contents"]["type"], "carousel")
        self.assertIn("王小明", msg["altText"])
        self.assertIsNone(render("完全不是報告"))

    def test_booking_url_button(self):
        # booking_urls 有設定的民宿 -> uri action「線上訂房」; 無設定 -> message action。
        flex = build_flex_from_report(
            REPORT, booking_urls={"飛樂米": "https://book.example.com/f",
                                  "澎湖民宿藍海天晴": "https://book.example.com/l"})
        bubbles = flex["contents"]["contents"]
        by_hotel = {}
        for b in bubbles:
            title = b["header"]["contents"][0]["text"]
            by_hotel[title] = b["footer"]["contents"][0]["action"]
        # 精確比對
        self.assertEqual(by_hotel["飛樂米"],
                         {"type": "uri", "label": "線上訂房", "uri": "https://book.example.com/f"})
        # 互相包含(澎湖民宿藍海天晴 <-> 藍海天晴)
        self.assertEqual(by_hotel["藍海天晴"]["type"], "uri")
        self.assertEqual(by_hotel["藍海天晴"]["uri"], "https://book.example.com/l")
        # 無設定 -> 退回 message action
        self.assertEqual(by_hotel["藍海風晴"]["type"], "message")
        self.assertEqual(by_hotel["藍海風晴"]["label"], "確認空房")

    def test_no_booking_urls_keeps_message_action(self):
        flex = build_flex_from_report(REPORT)
        btn = flex["contents"]["contents"][0]["footer"]["contents"][0]
        self.assertEqual(btn["action"]["type"], "message")

    def test_matrix_with_price_column(self):
        report = (
            "### \u2705 \u53ef\u9023\u7e8c\u5165\u4f4f\n\n**\u54e1\u8c9d\u6c11\u5bbf**\n\n"
            "| \u623f\u578b | 5/21 | 5/22 | 5/23 | \u50f9\u683c |\n"
            "|---|---|---|---|---|\n"
            "| \u54e1\u8c9d\u4e8c\u4eba\u623f | \u2705 NT$1,880 | \u2705 NT$2,280 | \u274c \u5ba2\u6eff | NT$1,880~2,280 |\n"
        )
        blocks = parse_room_report(report)
        self.assertEqual(len(blocks), 1)
        room = blocks[0]["rooms"][0]
        self.assertEqual(room["name"], "\u54e1\u8c9d\u4e8c\u4eba\u623f")
        self.assertEqual(room["per_night"], "NT$1,880~2,280")
        self.assertEqual(room["note"], "5/21 NT$1,880\u30fb5/22 NT$2,280\u30fb5/23 \u5ba2\u6eff")
        self.assertEqual(blocks[0]["status"], "partial")

    def test_availability_column_note(self):
        report = (
            "## \U0001f3e0 \u85cd\u6d77\u98a8\u6674\n\n"
            "| \u623f\u578b | \u53ef\u8a02 | \u50f9\u683c |\n"
            "|---|---|---|\n"
            "| \u98a8\u8eca\u967d\u81fa\u56db\u4eba\u623f | 3 \u665a(5/21\u30015/22\u30015/23) | NT$3,180~3,580 |\n"
            "| \u6d77\u8c5a\u967d\u81fa\u4e8c\u4eba\u623f | 1 \u665a(5/23) | NT$2,680 |\n"
        )
        blocks = parse_room_report(report)
        self.assertEqual(len(blocks), 1)
        rooms = blocks[0]["rooms"]
        self.assertEqual(rooms[0]["name"], "\u98a8\u8eca\u967d\u81fa\u56db\u4eba\u623f")
        self.assertEqual(rooms[0]["note"], "3 \u665a(5/21\u30015/22\u30015/23)")
        self.assertEqual(rooms[0]["per_night"], "NT$3,180~3,580")
        self.assertEqual(rooms[1]["note"], "1 \u665a(5/23)")

    def test_date_column_marks_note(self):
        report = (
            "### \u2705 \u53ef\u9023\u7e8c\u5165\u4f4f\n\n**\u98db\u6a02\u7c73**\n\n"
            "| \u623f\u578b | 5/6 | 5/7 | \u6bcf\u665a\u50f9 | \u5169\u665a\u5408\u8a08 |\n"
            "|---|---|---|---|---|\n"
            "| \u6a19\u6e96\u96d9\u4eba\u623f | \u25cb | \u25cb | 2,280 | 4,560 |\n"
        )
        blocks = parse_room_report(report)
        room = blocks[0]["rooms"][0]
        self.assertEqual(room["note"], "5/6: \u25cb\u30015/7: \u25cb")
        self.assertEqual(room["per_night"], "2,280")
        self.assertEqual(room["total"], "4,560")

    def test_matrix_body_grouped_by_date(self):
        report = (
            "## \U0001f3e0 \u6e2c\u8a66\u6c11\u5bbf\n\n"
            "| \u623f\u578b | 5/15 | 5/16 | \u50f9\u683c |\n"
            "|---|---|---|---|\n"
            "| \u5409\u8c9d\u56db\u4eba\u623f | \u2705 2,880 | \u2705 2,880 | 2,880 |\n"
            "| \u6d77\u8c5a\u967d\u81fa\u4e8c\u4eba\u623f | \u274c \u5ba2\u6eff | \u2705 2,880 | 2,880 |\n"
        )
        flex = build_flex_from_report(report)
        body = flex["contents"]["contents"][0]["body"]["contents"]
        texts = []
        for row in body:
            for c in row.get("contents", [row]):
                texts.append(c.get("text", ""))
        self.assertIn("5/15", texts)
        self.assertIn("5/16", texts)
        i, j = texts.index("5/15"), texts.index("5/16")
        seg15, seg16 = texts[i + 1:j], texts[j + 1:]
        # 5/15: 吉貝可訂, 海豚客滿(不顯示)
        self.assertIn("\u5409\u8c9d\u56db\u4eba\u623f", seg15)
        self.assertNotIn("\u6d77\u8c5a\u967d\u81fa\u4e8c\u4eba\u623f", seg15)
        # 5/16: 兩间都可訂
        self.assertIn("\u5409\u8c9d\u56db\u4eba\u623f", seg16)
        self.assertIn("\u6d77\u8c5a\u967d\u81fa\u4e8c\u4eba\u623f", seg16)

    def test_matrix_adjacent_same_days_merged(self):
        # 摘要: 相鄰日期且可訂房型+價格相同 -> 合併成區間, 不逐日重复。
        report = (
            "## \U0001f3e0 \u6e2c\u8a66\u6c11\u5bbf\n\n"
            "| \u623f\u578b | 5/21 | 5/22 | 5/23 | 5/24 | \u50f9\u683c |\n"
            "|---|---|---|---|---|---|\n"
            "| \u5409\u8c9d\u56db\u4eba\u623f | \u2705 2,880 | \u2705 2,880 | \u2705 2,880 | \u274c | 2,880 |\n"
            "| \u6d77\u8c5a\u967d\u81fa\u4e8c\u4eba\u623f | \u2705 1,880 | \u2705 1,880 | \u2705 1,880 | \u274c | 1,880 |\n"
        )
        flex = build_flex_from_report(report)
        body = flex["contents"]["contents"][0]["body"]["contents"]
        texts = []
        for row in body:
            for c in row.get("contents", [row]):
                texts.append(c.get("text", ""))
        # 5/21-5/23 同組合併為區間; 5/24 全客滿單獨一列
        self.assertIn("5/21\u20135/23", texts)
        self.assertNotIn("5/22", texts)
        self.assertNotIn("5/23", texts)
        self.assertIn("5/24", texts)
        i = texts.index("5/21\u20135/23")
        j = texts.index("5/24")
        seg = texts[i + 1:j]
        self.assertEqual(seg.count("\u5409\u8c9d\u56db\u4eba\u623f"), 1)
        self.assertIn("\u5168\u90e8\u5ba2\u6eff", texts[j + 1:])



    def test_booking_url_with_stay_dates(self):
        report = (
            "## \U0001f3e0 \u98db\u6a02\u7c73\n\n"
            "| \u623f\u578b | \u53ef\u8a02 | \u50f9\u683c |\n"
            "|---|---|---|\n"
            "| \u6a19\u6e96\u96d9\u4eba\u623f | 2 \u665a | 2,280 |\n"
        )
        flex = build_flex_from_report(
            report, booking_urls={"\u98db\u6a02\u7c73": "http://x/book/?no=105"},
            checkin="2027-06-01", checkout="2027-06-03")
        btn = flex["contents"]["contents"][0]["footer"]["contents"][0]
        self.assertEqual(btn["action"]["label"], "\u7dda\u4e0a\u8a02\u623f")
        self.assertEqual(btn["action"]["uri"],
                         "http://x/book/?no=105&from=2027-06-01&to=2027-06-03")

    def test_extract_stay_dates(self):
        from datetime import date as _d
        from formats.flex_room_card import extract_stay_dates
        today = _d(2026, 12, 22)
        # \u660e\u5e74 + \u5340\u9593
        self.assertEqual(extract_stay_dates("\u660e\u5e746/1-6/3\u7684\u623f\u6cc1?", today),
                         ("2027-06-01", "2027-06-03"))
        # \u53ea\u6709\u5165\u4f4f\u65e5 -> \u96e2\u958b +2 \u665a(\u65e5\u671f\u5df2\u904e -> \u8996\u540c\u5e74)
        self.assertEqual(extract_stay_dates("6/15\u5165\u4f4f", today),
                         ("2027-06-15", "2027-06-17"))
        # \u7121\u5e74\u4efd\u4e14\u65e5\u671f\u672a\u904e -> \u4eca\u5e74
        self.assertEqual(extract_stay_dates("12/25\u523012/27", today),
                         ("2026-12-25", "2026-12-27"))
        # \u660e\u78ba\u897f\u5143\u5e74\u4efd
        self.assertEqual(extract_stay_dates("2027/5/15 ~ 2027/5/17", today),
                         ("2027-05-15", "2027-05-17"))
        # \u7121\u65e5\u671f
        self.assertEqual(extract_stay_dates("\u9084\u6709\u623f\u55ce?", today), ("", ""))


    def test_report_links_become_buttons_skip_booking(self):
        report = REPORT + "\n\n詳細說明: https://example.com/rooms"
        msg = build_flex_from_report(
            report, booking_urls={"飛纔米": "http://x/book"})
        bubble = msg["contents"]["contents"][0]
        btns = bubble["footer"]["contents"]
        self.assertEqual(len(btns), 1)
        self.assertEqual(btns[0]["action"]["type"], "uri")
        self.assertEqual(btns[0]["action"]["label"], "查看連結")
        self.assertEqual(btns[0]["action"]["uri"], "https://example.com/rooms")
if __name__ == "__main__":
    unittest.main()
