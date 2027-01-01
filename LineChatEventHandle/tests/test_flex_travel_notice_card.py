r"""tests/test_flex_travel_notice_card.py - 行前通知卡(travel_agent 狀態2)。

在 LineChatEventHandle 目錄執行:
  .venv\Scripts\python.exe -m unittest discover -s tests -v
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from formats.flex_travel_notice_card import build_flex, render  # noqa: E402


def _card():
    """行前通知卡: D1 6/5, 接機 + 活動兩區塊 (活動有 map_url)。"""
    return {
        "dmid": 52726, "day": 1, "date": "2027-06-05", "title": "D1 6/5",
        "blocks": [
            {"kind": "transfer",
             "item": "接 6/5 12:00 馬公機場 》 藍海天晴",
             "note": "要麻煩你一下飛機馬上通知我們, 約在 3 號口見。",
             "place_label": "民宿位置", "place_text": "澎湖縣馬公市中正路 100 號",
             "map_url": "https://www.google.com/maps/search/?api=1&query=23.5,119.5"},
            {"kind": "activity",
             "item": "6/5 15:00 海洋牧場含半潛艇 (和慶)",
             "note": "建議 14:00 從民宿出發 (活動前 60 分鐘), 並在活動前 30 分鐘抵達集合地點與我們會合。",
             "place_label": "集合地點", "place_text": "南海遊客中心報到",
             "map_url": "https://www.google.com/maps/search/?api=1&query_place_id=ChIJabc"},
        ],
    }


def _all_text(contents) -> str:
    """bubble 樹 -> 全部文字節點串接(斷言用)。"""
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


def _n_buttons(contents) -> int:
    import json
    blob = json.dumps(contents, ensure_ascii=False)
    return blob.count('"type": "button"') + blob.count('"type":"button"')


class TestFlexTravelNoticeCard(unittest.TestCase):
    def test_render_ok_single_bubble(self):
        flex = build_flex("", notice_card=_card(), guest_name="陳小鈞",
                          hotel_name="澎湖民宿藍海天晴",
                          contact_urls={"default": "https://lin.ee/d"})
        self.assertIsNotNone(flex)
        contents = flex["contents"]
        self.assertEqual(contents["type"], "bubble")
        text = _all_text(contents)
        for expect in ("D1 6/5", "行前通知 · 需求單 #52726",
                       "接 6/5 12:00 馬公機場 》 藍海天晴",
                       "民宿位置：澎湖縣馬公市中正路 100 號",
                       "6/5 15:00 海洋牧場含半潛艇 (和慶)",
                       "集合地點：南海遊客中心報到",
                       "建議 14:00 從民宿出發 (活動前 60 分鐘)"):
            self.assertIn(expect, text)

    def test_buttons_nav_plus_footer(self):
        """兩區塊都有 map_url -> 2 個導航按鈕 + 1 個 footer 聯絡按鈕 = 3。"""
        flex = build_flex("", notice_card=_card(),
                          contact_urls={"default": "https://lin.ee/d"})
        self.assertEqual(_n_buttons(flex["contents"]), 3)
        import json
        blob = json.dumps(flex["contents"], ensure_ascii=False)
        self.assertIn("query=23.5,119.5", blob)
        self.assertIn("ChIJabc", blob)
        self.assertIn("separator", blob)  # 區塊間有區隔線

    def test_block_without_map_url_no_nav_button(self):
        card = _card()
        card["blocks"][1].pop("map_url")
        flex = build_flex("", notice_card=card,
                          contact_urls={"default": "https://lin.ee/d"})
        self.assertEqual(_n_buttons(flex["contents"]), 2)  # 1 導航 + footer

    def test_insecure_map_url_ignored(self):
        card = _card()
        card["blocks"][0]["map_url"] = "http://insecure/map"
        flex = build_flex("", notice_card=card)
        blob = str(flex["contents"])
        self.assertNotIn("insecure/map", blob)

    def test_missing_or_empty_card_returns_none(self):
        self.assertIsNone(build_flex("", notice_card=None))
        self.assertIsNone(build_flex("", notice_card={"title": "D1 6/5"}))
        self.assertIsNone(build_flex("", notice_card={"blocks": []}))
        self.assertIsNone(build_flex("", notice_card={"blocks": ["x"]}))

    def test_all_blocks_empty_contents_returns_none(self):
        card = _card()
        card["blocks"] = [{"item": "", "note": "", "place_text": ""},
                          {"item": "", "note": ""}]
        self.assertIsNone(build_flex("", notice_card=card))

    def test_oversize_json_returns_none(self):
        card = _card()
        card["blocks"][0]["note"] = "長" * 50000
        self.assertIsNone(build_flex("", notice_card=card))

    def test_render_interface(self):
        msg = render("行前通知", notice_card=_card(), guest_name="陳建聖b")
        self.assertEqual(msg["type"], "flex")
        self.assertEqual(msg["altText"], "陳建聖b D1 6/5 行前通知")
        self.assertEqual(msg["contents"]["type"], "bubble")
        self.assertIsNone(render("文字", notice_card=None))


if __name__ == "__main__":
    unittest.main()
