r"""test_notice_card.py -- travel_agent 狀態2 行前通知卡單元測試 (離線, 不打 LLM/網路).

執行(在 LineChatAPI 目錄下, 用 .venv):
  .venv\Scripts\python.exe -m unittest uPenghu_mgr.Tests.test_notice_card -v
"""
from __future__ import annotations

import json
import unittest
from datetime import date as _date
from unittest import mock

from ..agents import travel_agent as ta
from ..agent_tools import room_gallery_tools


class _FakeLLM:
    def __init__(self, content=""):
        self._content = content

    def invoke(self, msgs):
        return mock.Mock(content=self._content)


def _demand():
    """52726 縮影: 6/5 接機+海洋牧場, 6/6 南方四島."""
    return {
        "dmid": 52726, "count": 4,
        "demand_info": {"contact": "陳小鈞", "travel_start": "2027-06-05",
                        "travel_end": "2027-06-08"},
        "groups": {
            "住宿": [{"pdid": 52, "pdname": "海豚陽台二人房", "category": "住宿",
                      "cpname": "藍海天晴", "bk_date": "2027-06-05"}],
            "接送": [{"pdid": 13, "pdname": "遊澎湖免費接送", "category": "接送",
                      "cpname": "遊澎湖", "bk_date": "2027-06-05",
                      "start_time": "12:00",
                      "extend_value": json.dumps({
                          "ShuttleType": {"Name": "接"},
                          "StartPlace": {"Name": "馬公機場"},
                          "EndPlace": {"Name": "藍海天晴"}}, ensure_ascii=False)}],
            "交通": [],
            "行程": [{"pdid": 436, "pdname": "海洋牧場含半潛艇", "category": "行程",
                      "cpname": "和慶", "bk_date": "2027-06-05", "start_time": "15:00"},
                     {"pdid": 672, "pdname": "南方四島+七美", "category": "行程",
                      "cpname": "南海金八達", "bk_date": "2027-06-06",
                      "start_time": "08:00"}],
            "其他": [],
        },
    }


class TestNoticeCardHelpers(unittest.TestCase):
    def test_transfer_ev_parts(self):
        it = {"extend_value": json.dumps({"ShuttleType": {"Name": "接"},
                                          "StartPlace": {"Name": "馬公機場"},
                                          "EndPlace": {"Name": "藍海天晴"}})}
        self.assertEqual(ta._transfer_ev_parts(it), ("接", "馬公機場", "藍海天晴"))
        self.assertEqual(ta._transfer_ev_parts({"extend_value": ""}), ("", "", ""))
        self.assertEqual(ta._transfer_ev_parts({"extend_value": "bad"}), ("", "", ""))

    def test_transfer_short_unchanged(self):
        it = {"extend_value": json.dumps({"ShuttleType": {"Name": "送"},
                                          "StartPlace": {"Name": "藍海天晴"},
                                          "EndPlace": {"Name": "馬公機場"}})}
        self.assertEqual(ta._transfer_short(it), "送 藍海天晴 > 馬公機場")

    def test_transfer_note_sections(self):
        notes = ta._transfer_note_sections()
        for key in ("接機", "送機", "接船", "送船"):
            self.assertIn(key, notes)
            self.assertTrue(notes[key].strip())

    def test_transfer_note_key(self):
        self.assertEqual(ta._transfer_note_key("接", "馬公機場", "藍海天晴", ""), "接機")
        self.assertEqual(ta._transfer_note_key("送", "藍海天晴", "馬公機場", ""), "送機")
        self.assertEqual(ta._transfer_note_key("接", "布袋港", "藍海天晴", ""), "接船")
        self.assertEqual(ta._transfer_note_key("接", "西嶼", "藍海天晴", "碼頭"), "接船")
        self.assertEqual(ta._transfer_note_key("接", "", "", ""), "接機")  # 預設機
        self.assertEqual(ta._transfer_note_key("", "", "", ""), "接機")    # 無型別預設接

    def test_hotel_locations(self):
        locs = ta._hotel_locations()
        for hotel in ("藍海風晴", "藍海天晴", "飛樂米"):
            self.assertIn(hotel, locs)
            self.assertTrue(locs[hotel]["addr"])
            self.assertTrue(locs[hotel]["map"].startswith("https://"))

    def test_nearest_notice_day(self):
        ds, pairs, tstart = ta._nearest_notice_day(_demand(), today=_date(2027, 1, 1))
        self.assertEqual(ds, "2027-06-05")
        self.assertEqual(tstart, "2027-06-05")
        self.assertEqual([g for g, _ in pairs], ["接送", "行程"])  # 12:00 < 15:00

    def test_nearest_notice_day_mid_trip(self):
        ds, _, _ = ta._nearest_notice_day(_demand(), today=_date(2027, 6, 6))
        self.assertEqual(ds, "2027-06-06")

    def test_nearest_notice_day_today_past_time_moves_next(self):
        ds, _, _ = ta._nearest_notice_day(_demand(), today=_date(2027, 6, 5),
                                          now_hm="16:00")
        self.assertEqual(ds, "2027-06-06")

    def test_nearest_notice_day_all_past(self):
        ds, pairs, _ = ta._nearest_notice_day(_demand(), today=_date(2027, 7, 1))
        self.assertEqual(ds, "")
        self.assertEqual(pairs, [])

    def test_notice_day_hint(self):
        self.assertEqual(ta.notice_day_hint("明天的行前通知"), {"offset": 1})
        self.assertEqual(ta.notice_day_hint("明日的行程通知"), {"offset": 1})
        self.assertEqual(ta.notice_day_hint("後天的行前通知"), {"offset": 2})
        self.assertEqual(ta.notice_day_hint("D2 的通知"), {"day_num": 2})
        self.assertEqual(ta.notice_day_hint("d3 行前通知"), {"day_num": 3})
        self.assertEqual(ta.notice_day_hint("給我行前通知"), {"offset": 0})
        self.assertEqual(ta.notice_day_hint(""), {"offset": 0})

    def test_notice_day_hint_md(self):
        self.assertEqual(ta.notice_day_hint("6/6 的行前通知"), {"md": (6, 6)})
        self.assertEqual(ta.notice_day_hint("6月6日行前通知"), {"md": (6, 6)})
        self.assertEqual(ta.notice_day_hint("6-6 行程通知"), {"md": (6, 6)})
        self.assertEqual(ta.notice_day_hint("12/25 通知"), {"md": (12, 25)})
        # 明確日期優先於 明天/D{n}
        self.assertEqual(ta.notice_day_hint("明天 6/6 的通知"), {"md": (6, 6)})
        # 電話/編號不誤抓
        self.assertEqual(ta.notice_day_hint("電話 0912345678"), {"offset": 0})
        self.assertEqual(ta.notice_day_hint("需求單 52726"), {"offset": 0})
        # 非法月日不算
        self.assertEqual(ta.notice_day_hint("13/45 通知"), {"offset": 0})

    def test_nearest_notice_day_offset_tomorrow(self):
        # 今天 6/5 -> 明天 = 6/6 (D2 南方四島)
        ds, pairs, _ = ta._nearest_notice_day(_demand(), today=_date(2027, 6, 5),
                                              offset=1)
        self.assertEqual(ds, "2027-06-06")
        self.assertEqual([g for g, _ in pairs], ["行程"])

    def test_nearest_notice_day_day_num(self):
        # D1 = 6/5, D2 = 6/6 (>= 今天的第 n 個有項目日)
        ds, _, _ = ta._nearest_notice_day(_demand(), today=_date(2027, 6, 5),
                                          day_num=2)
        self.assertEqual(ds, "2027-06-06")
        ds, _, _ = ta._nearest_notice_day(_demand(), today=_date(2027, 1, 1),
                                          day_num=1)
        self.assertEqual(ds, "2027-06-05")
        # D9 不存在 -> 空
        ds, pairs, _ = ta._nearest_notice_day(_demand(), today=_date(2027, 1, 1),
                                              day_num=9)
        self.assertEqual(ds, "")
        self.assertEqual(pairs, [])

    def test_nearest_notice_day_want_md(self):
        # 指定 6/6 -> 直接抓該日 (今天 6/5 也抓得到)
        ds, pairs, _ = ta._nearest_notice_day(_demand(), today=_date(2027, 6, 5),
                                              want_md=(6, 6))
        self.assertEqual(ds, "2027-06-06")
        self.assertEqual([g for g, _ in pairs], ["行程"])
        # 指定 6/5
        ds, _, _ = ta._nearest_notice_day(_demand(), today=_date(2027, 1, 1),
                                          want_md=(6, 5))
        self.assertEqual(ds, "2027-06-05")
        # 行程中沒有的日期 -> 回落最近一天邏輯
        ds, _, _ = ta._nearest_notice_day(_demand(), today=_date(2027, 1, 1),
                                          want_md=(7, 20))
        self.assertEqual(ds, "2027-06-05")

    def test_nearest_notice_day_offset_no_time_filter(self):
        # offset 時不做 now_hm 過濾 (整天天數通知)
        ds, _, _ = ta._nearest_notice_day(_demand(), today=_date(2027, 6, 5),
                                          now_hm="16:00", offset=0)
        self.assertEqual(ds, "2027-06-06")  # 今天已過時間 -> 隔天
        ds, _, _ = ta._nearest_notice_day(_demand(), today=_date(2027, 6, 5),
                                          now_hm="16:00", offset=1)
        self.assertEqual(ds, "2027-06-06")  # 明天 -> 直接 6/6

    def test_depart_note(self):
        note = ta._depart_note("15:00", 60, 30)
        self.assertIn("14:00", note)   # 出發: 活動前 60 分鐘
        self.assertIn("活動前 30 分鐘抵達", note)
        self.assertIn("00:00", ta._depart_note("01:00", 60, 30))  # 跨日
        self.assertIn("預留交通", ta._depart_note("", 60, 30))


class TestBuildNoticeCard(unittest.TestCase):
    def test_card_blocks(self):
        with mock.patch.object(ta, "_notice_fill_web") as fw:
            card = ta.build_notice_card({"demand": _demand()},
                                        {"depart_before_min": 60, "arrive_before_min": 30},
                                        today=_date(2027, 1, 1))
        fw.assert_called_once()
        self.assertEqual(card["title"], "D1 6/5")
        self.assertEqual(card["dmid"], 52726)
        blocks = card["blocks"]
        self.assertEqual(len(blocks), 2)
        tr, act = blocks
        self.assertEqual(tr["item"], "接 6/5 12:00 馬公機場 》 藍海天晴")
        self.assertTrue(tr["note"].strip())
        self.assertIn("3 號口", tr["note"])
        self.assertEqual(tr["place_label"], "民宿位置")
        self.assertIn("藍海天晴", tr["place_text"])
        self.assertIn("山水里", tr["place_text"])
        self.assertTrue(tr["map_url"].startswith("https://maps.app.goo.gl/"))
        self.assertIn("海洋牧場含半潛艇 (和慶)", act["item"])
        self.assertIn("14:00", act["note"])
        self.assertIn("活動前 30 分鐘抵達", act["note"])
        self.assertEqual(act["place_label"], "集合地點")

    def test_card_with_md(self):
        with mock.patch.object(ta, "_notice_fill_web") as fw:
            card = ta.build_notice_card({"demand": _demand()},
                                        {"depart_before_min": 60,
                                         "arrive_before_min": 30},
                                        today=_date(2027, 6, 5), md=(6, 6))
        fw.assert_called_once()
        self.assertEqual(card["title"], "D2 6/6")
        self.assertEqual(card["date"], "2027-06-06")

    def test_card_none_when_no_future_items(self):
        with mock.patch.object(ta, "_notice_fill_web") as fw:
            card = ta.build_notice_card({"demand": _demand()}, {},
                                        today=_date(2027, 7, 1))
        self.assertIsNone(card)
        fw.assert_not_called()

    def test_card_none_without_demand(self):
        self.assertIsNone(ta.build_notice_card({"demand": None}, {}))

    def test_notice_fill_web_sets_desc_and_map(self):
        blk = {"place_text": "", "map_url": ""}
        with mock.patch.object(room_gallery_tools,
                               "fetch_page_photos_and_place_id",
                               return_value=(["p"], "", (23.5664, 119.5725),
                                             "南海遊客中心報到")):
            ta._notice_fill_web([({"pdid": 436}, blk)], {})
        self.assertEqual(blk["place_text"], "南海遊客中心報到")
        self.assertIn("query=23.5664", blk["map_url"])

    def test_notice_fill_web_place_id_fallback(self):
        blk = {"place_text": "", "map_url": ""}
        with mock.patch.object(room_gallery_tools,
                               "fetch_page_photos_and_place_id",
                               return_value=([], "ChIJx", (0.0, 0.0), "")):
            ta._notice_fill_web([({"pdid": 13}, blk)], {})
        self.assertIn("query_place_id=ChIJx", blk["map_url"])

    def test_notice_fill_web_fail_soft(self):
        blk = {"place_text": "", "map_url": ""}
        with mock.patch.object(room_gallery_tools,
                               "fetch_page_photos_and_place_id",
                               side_effect=RuntimeError("500")):
            ta._notice_fill_web([({"pdid": 2923}, blk)], {})
        self.assertEqual(blk["place_text"], "")
        self.assertEqual(blk["map_url"], "")

    def test_node_notice_sets_card(self):
        ctx = {"dmid": 52726, "demand": _demand(), "demand_error": "",
               "catalog": None, "catalog_error": "", "attractions": []}
        with mock.patch.object(ta, "collect_travel_context", return_value=ctx), \
             mock.patch.object(ta, "build_llm", return_value=_FakeLLM("通知文字")), \
             mock.patch.object(ta, "_notice_fill_web"):
            state = ta.node_notice({"question": "寫行前通知", "dmid": 52726,
                                    "cfg": ta.load_travel_config()})
        self.assertEqual(state["reply"], "通知文字")
        self.assertEqual(state["notice_card"]["title"], "D1 6/5")

    def test_node_notice_without_dmid_no_card(self):
        with mock.patch.object(ta, "collect_travel_context",
                               return_value={"dmid": 0, "demand": None}):
            state = ta.node_notice({"question": "寫行前通知", "cfg": ta.load_travel_config()})
        self.assertNotIn("notice_card", state)


class TestRunDetailNoticeCard(unittest.TestCase):
    def test_run_detail_returns_notice_card(self):
        out = ta.run_detail("寫行前通知", dmid=52726, force_fallback=True,
                            line_user_id="")
        # force_fallback -> 分類走關鍵字; 有 dmid -> notice 狀態 + 通知卡
        self.assertIn(out["state"], (2, 4))
        if out["state"] == 2:
            card = out.get("notice_card")
            self.assertIsInstance(card, dict)
            self.assertEqual(card["title"], "D1 6/5")
        else:
            self.assertIsNone(out.get("notice_card"))


if __name__ == "__main__":
    unittest.main()
