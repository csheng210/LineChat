r"""test_travel_agent.py -- 旅遊顧問 State Machine agent 單元測試 (離線, 不打 LLM/網路).

執行(在 LineChatAPI 目錄下, 用 .venv):
  .venv\Scripts\python.exe -m unittest uPenghu_mgr.Tests.test_travel_agent -v
"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ..agents import travel_agent as ta
from ..api_clients import product_api

# 全型錄假資料 (flat 列, 供 group_products 分組)
_ROWS = [
    {"PDID": 52, "CPID": 2, "CPName": "藍海天晴", "PDName": "海豚陽台二人房",
     "PDTypeID": 1, "PDDesc": "海景陽台"},
    {"PDID": 900, "CPID": 9, "CPName": "XX體驗", "PDName": "吉貝半日游",
     "PDTypeID": 4, "PDDesc": ""},
]


def _cfg():
    return ta.load_travel_config()


class _FakeLLM:
    def __init__(self, content=""):
        self._content = content

    def invoke(self, msgs):
        return mock.Mock(content=self._content)


class TestConfig(unittest.TestCase):
    def test_load_and_validate(self):
        cfg = _cfg()
        ids = [c["id"] for c in cfg["categories"]]
        self.assertEqual(ids, ["plan", "notice", "recommend", "catalog",
                              "flight", "ferry", "rental", "manual"])
        self.assertEqual(cfg["default_category"], "manual")
        self.assertTrue(cfg["manual_reply"])
        self.assertTrue(cfg.get("need_dmid_reply"))
        self.assertIn("catalog_per_group", cfg["limits"])
        for k in ("plan", "notice", "catalog", "recommend", "transport"):
            self.assertTrue(cfg["prompts"].get(k))

    def test_prompt_text_list_and_str(self):
        cfg = {"prompts": {"plan": ["a", "b"], "notice": "s"}}
        self.assertEqual(ta._prompt_text(cfg, "plan", "d"), "a\nb")
        self.assertEqual(ta._prompt_text(cfg, "notice", "d"), "s")
        self.assertEqual(ta._prompt_text(cfg, "missing", "d"), "d")


class TestClassify(unittest.TestCase):
    def test_keywords(self):
        cfg = _cfg()
        self.assertEqual(ta.classify_by_keywords("幫我寫一份旅遊計畫書", cfg), "plan")
        self.assertEqual(ta.classify_by_keywords("行前通知怎麼寫", cfg), "notice")
        self.assertEqual(ta.classify_by_keywords("推薦套裝行程", cfg), "recommend")
        self.assertEqual(ta.classify_by_keywords("型錄給我看", cfg), "catalog")
        self.assertEqual(ta.classify_by_keywords("幫我訂機票", cfg), "flight")
        self.assertEqual(ta.classify_by_keywords("船班時刻", cfg), "ferry")
        self.assertEqual(ta.classify_by_keywords("租機車一天多少錢", cfg), "rental")
        self.assertEqual(ta.classify_by_keywords("今天天氣如何", cfg), "manual")

    def test_llm_classify_valid(self):
        cfg = _cfg()
        llm = _FakeLLM('{"category": "plan", "reason": "要規劃"}')
        with mock.patch.object(ta, "build_llm", return_value=llm):
            self.assertEqual(ta._llm_classify("幫我規劃行程", cfg), "plan")

    def test_llm_classify_invalid_returns_none(self):
        cfg = _cfg()
        llm = _FakeLLM('{"category": "xxx"}')
        with mock.patch.object(ta, "build_llm", return_value=llm):
            self.assertIsNone(ta._llm_classify("anything", cfg))

    def test_node_classify_llm_fail_uses_keywords(self):
        with mock.patch.object(ta, "build_llm", side_effect=RuntimeError("down")):
            state = ta.node_classify({"question": "推薦一下行程", "cfg": _cfg()})
        self.assertEqual(state["category"], "recommend")
        self.assertEqual(state["mode"], "recommend")

    def test_node_classify_force_fallback(self):
        state = ta.node_classify({"question": "有哪些行程型錄", "cfg": _cfg(),
                                  "force_fallback": True})
        self.assertEqual(state["category"], "catalog")
        self.assertEqual(state["mode"], "catalog")


class TestRoute(unittest.TestCase):
    def test_routes(self):
        self.assertEqual(ta.route_after_classify({"category": "plan"}), "plan")
        self.assertEqual(ta.route_after_classify({"category": "notice"}), "notice")
        self.assertEqual(ta.route_after_classify({"category": "recommend"}), "recommend")
        self.assertEqual(ta.route_after_classify({"category": "catalog"}), "catalog")
        self.assertEqual(ta.route_after_classify({"category": "flight"}), "transport")
        self.assertEqual(ta.route_after_classify({"category": "ferry"}), "transport")
        self.assertEqual(ta.route_after_classify({"category": "rental"}), "transport")
        self.assertEqual(ta.route_after_classify({"category": "manual"}), "manual")
        self.assertEqual(ta.route_after_classify({}), "manual")


class TestAttractions(unittest.TestCase):
    def test_empty_dir(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(ta.load_attraction_notes(d), [])

    def test_missing_dir(self):
        self.assertEqual(ta.load_attraction_notes("Z:\\no_such_dir_xyz"), [])

    def test_load_skip_empty_and_truncate(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "a.md").write_text("景點一\n" + "內" * 100, encoding="utf-8")
            Path(d, "b.txt").write_text("   \n", encoding="utf-8")
            notes = ta.load_attraction_notes(d, file_max=50, total_max=10000)
            self.assertEqual(len(notes), 1)
            self.assertEqual(notes[0]["file"], "a.md")
            self.assertLessEqual(len(notes[0]["text"]), 50)

    def test_total_budget(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "a.md").write_text("甲" * 60, encoding="utf-8")
            Path(d, "b.md").write_text("乙" * 60, encoding="utf-8")
            notes = ta.load_attraction_notes(d, file_max=100, total_max=100)
            self.assertEqual(len(notes), 2)
            self.assertEqual(len(notes[0]["text"]), 60)
            self.assertEqual(len(notes[1]["text"]), 40)


class TestTextRenderers(unittest.TestCase):
    def test_catalog_summary_cap(self):
        groups = {"住宿": [{"PDID": i, "CPName": "藍海天晴", "PDName": "房{}".format(i)}
                           for i in range(30)],
                  "接送": [], "交通": [], "行程": [], "其他": []}
        text = ta._catalog_summary(groups, {"catalog_per_group": 5, "desc_max_chars": 100})
        self.assertIn("共 30 筆", text)
        self.assertEqual(text.count("[4]"), 1)    # 第 5 筆在列
        self.assertNotIn("[9]", text)             # 上限外不列

    def test_prices_one_line(self):
        rows = [{"PriceName": "淡季", "PriceNormalSpecial": 1700, "PriceHolidaySpecial": 1700},
                {"PriceName": "小旺季", "PriceNormalSpecial": 2480, "PriceHolidaySpecial": 2880}]
        text = ta._prices_one_line(rows)
        self.assertIn("淡季 1700", text)
        self.assertIn("小旺季 平日2480/假日2880", text)

    def test_seasons_one_line(self):
        cat = {"price_from": 1700,
               "seasons": [{"label": "旺季", "holiday": 2880, "weekday": 2480}]}
        text = ta._seasons_one_line(cat)
        self.assertIn("每人起價 TWD 1,700", text)
        self.assertIn("旺季 假日2880/平日2480", text)

    def test_starting_price(self):
        rows = [{"PriceNormalSpecial": 2480, "PriceHolidaySpecial": 2880},
                {"PriceNormalSpecial": 1700, "PriceHolidaySpecial": 1700}]
        self.assertEqual(ta._starting_price(rows), 1700)
        self.assertIsNone(ta._starting_price([]))
        self.assertIsNone(ta._starting_price([{"PriceName": "淡季"}]))


class TestNodes(unittest.TestCase):
    def test_manual_node(self):
        state = ta.node_manual({"cfg": _cfg()})
        self.assertIn("店員", state["reply"])

    def test_catalog_node_deterministic(self):
        with mock.patch.object(product_api, "fetch_all_products", return_value=_ROWS), \
             mock.patch.object(product_api, "fetch_price_table_for_cpid", return_value={}), \
             mock.patch.object(product_api, "fetch_price_table", return_value=[]):
            state = ta.node_catalog({"cfg": _cfg(), "force_fallback": True})
        self.assertIn("海豚陽台二人房", state["reply"])
        self.assertIn("吉貝半日游", state["reply"])

    def test_catalog_node_starting_price(self):
        groups = {"住宿": [{"PDID": 52, "CPID": 2, "CPName": "藍海天晴",
                            "PDName": "海豚陽台二人房"}],
                  "接送": [], "交通": [], "行程": [], "其他": []}
        rows = [{"PriceName": "淡季", "PriceNormalSpecial": 1700, "PriceHolidaySpecial": 1700}]
        with mock.patch.object(product_api, "fetch_price_table_for_cpid",
                               return_value={52: rows}):
            text = ta._catalog_listing(groups, {"catalog_per_group": 20,
                                                "catalog_price_probe": 0})
        self.assertIn("每人起價 TWD 1,700", text)

    def test_plan_node_llm_fail_falls_to_outline(self):
        ctx = {"dmid": 0, "demand": None, "demand_error": "",
               "catalog": product_api.group_products(_ROWS),
               "catalog_error": "", "attractions": []}
        with mock.patch.object(ta, "collect_travel_context", return_value=ctx), \
             mock.patch.object(ta, "build_llm", side_effect=RuntimeError("down")):
            state = ta.node_plan({"question": "幫我規劃三天兩夜", "dmid": 52726,
                                  "cfg": _cfg()})
        self.assertIn("海豚陽台二人房", state["reply"])
        self.assertIn("系統整理", state["reply"])

    def test_plan_node_llm_ok(self):
        ctx = {"dmid": 0, "demand": None, "demand_error": "",
               "catalog": product_api.group_products(_ROWS),
               "catalog_error": "", "attractions": []}
        with mock.patch.object(ta, "collect_travel_context", return_value=ctx), \
             mock.patch.object(ta, "build_llm", return_value=_FakeLLM("計畫書內文")):
            state = ta.node_plan({"question": "幫我規劃三天兩夜", "dmid": 52726,
                                  "cfg": _cfg()})
        self.assertEqual(state["reply"], "計畫書內文")

    def test_notice_node_with_dmid(self):
        ctx = {"dmid": 52726,
               "demand": {"dmid": 52726, "count": 1,
                          "groups": {"住宿": [{"pdid": 52, "pdname": "海豚陽台二人房",
                                               "category": "住宿", "cpname": "藍海天晴"}],
                                     "接送": [], "交通": [], "行程": [], "其他": []}},
               "demand_error": "", "catalog": None, "catalog_error": "",
               "attractions": []}
        with mock.patch.object(ta, "collect_travel_context", return_value=ctx), \
             mock.patch.object(ta, "build_llm", return_value=_FakeLLM("通知訊息內文")):
            state = ta.node_notice({"question": "寫行前通知", "dmid": 52726, "cfg": _cfg()})
        self.assertEqual(state["reply"], "通知訊息內文")

    def test_recommend_node_llm_fail_fallback(self):
        ctx = {"dmid": 0, "demand": None, "demand_error": "",
               "catalog": product_api.group_products(_ROWS),
               "catalog_error": "", "attractions": []}
        with mock.patch.object(ta, "collect_travel_context", return_value=ctx), \
             mock.patch.object(ta, "build_llm", side_effect=RuntimeError("down")):
            state = ta.node_recommend({"question": "推薦行程", "cfg": _cfg()})
        self.assertIn("推薦摘要", state["reply"])
        self.assertIn("吉貝半日游", state["reply"])


class TestTransportNode(unittest.TestCase):
    """狀態6/7/8 機票/船票/租車: 知識檔 + LLM; 失敗 -> 分類轉人工話術."""

    def test_no_note_falls_to_transport_reply(self):
        with mock.patch.object(ta, "load_transport_note", return_value=""):
            state = ta.node_transport_info({"category": "flight",
                                             "question": "機票怎麼買", "cfg": _cfg()})
        self.assertIn("店員", state["reply"])

    def test_force_fallback_uses_reply(self):
        with mock.patch.object(ta, "load_transport_note", return_value="知識檔內容"):
            state = ta.node_transport_info({"category": "ferry", "question": "船班",
                                             "cfg": _cfg(), "force_fallback": True})
        self.assertIn("店員", state["reply"])

    def test_llm_ok(self):
        with mock.patch.object(ta, "load_transport_note", return_value="知識檔內容"), \
             mock.patch.object(ta, "build_llm", return_value=_FakeLLM("機票回覆")):
            state = ta.node_transport_info({"category": "flight",
                                             "question": "機票怎麼買", "cfg": _cfg()})
        self.assertEqual(state["reply"], "機票回覆")

    def test_rental_listing_with_prices(self):
        groups = {"交通": [{"PDID": 31, "PDName": "重型機車", "CPID": 1,
                            "DepPDName": ""}]}
        rows = [{"PriceName": "全年", "PriceNormalSpecial": 350}]
        with mock.patch.object(product_api, "fetch_price_table", return_value=rows):
            text = ta._rental_listing(groups, {"catalog_price_probe": 5})
        self.assertIn("重型機車", text)
        self.assertIn("350", text)

    def test_rental_listing_demand(self):
        dem = {"groups": {"交通": [{"pdname": "重型機車(3天)", "cpname": "某租車行"}]}}
        with mock.patch.object(product_api, "fetch_demand_products", return_value=dem):
            text = ta._rental_listing({"交通": []}, {}, dmid=52726)
        self.assertIn("重型機車(3天)", text)
        self.assertIn("52726", text)

    def test_rental_node_uses_products(self):
        dem = {"groups": {"交通": [{"pdname": "重型機車(3天)", "cpname": "某租車行"}]}}
        with mock.patch.object(product_api, "fetch_all_products", return_value=[]), \
             mock.patch.object(product_api, "group_products",
                               return_value={"交通": []}), \
             mock.patch.object(product_api, "fetch_demand_products", return_value=dem), \
             mock.patch.object(ta, "load_transport_note", return_value="租車知識"), \
             mock.patch.object(ta, "build_llm", return_value=_FakeLLM("租車回覆")):
            state = ta.node_transport_info({"category": "rental",
                                             "question": "租車怎麼租", "dmid": 52726,
                                             "cfg": _cfg()})
        self.assertEqual(state["reply"], "租車回覆")

    def test_run_detail_flight_state(self):
        with mock.patch.object(ta, "build_llm", side_effect=RuntimeError("down")), \
             mock.patch.object(ta, "load_transport_note", return_value=""):
            out = ta.run_detail("機票怎麼買", force_fallback=True)
        self.assertEqual(out["category"], "flight")
        self.assertEqual(out["state"], 6)
        self.assertIn("店員", out["reply"])


class TestDemandBlockDates(unittest.TestCase):
    """計畫書/通知的日期錨定: 需求單旅行日期 + 商品 BKDate/時間必須進 prompt."""

    def _demand(self):
        return {
            "dmid": 52726, "count": 4,
            "demand_info": {"contact": "陳小鈞", "travel_start": "2027-06-05",
                            "travel_end": "2027-06-08", "adult": 2, "child": 0, "baby": 0},
            "groups": {
                "住宿": [{"pdid": 52, "pdname": "海豚陽台二人房", "category": "住宿",
                          "cpname": "藍海天晴", "price": 2880,
                          "bk_date": "2027-06-05", "start_time": "14:00",
                          "end_time": "11:00"}],
                "接送": [],
                "交通": [],
                "行程": [{"pdid": 900, "pdname": "海洋牧場含半潛艇", "category": "行程",
                          "cpname": "XX體驗", "price": 1200,
                          "bk_date": "2027-06-05", "start_time": "15:00",
                          "end_time": "17:30"},
                         {"pdid": 901, "pdname": "BBQ吃到飽", "category": "行程",
                          "cpname": "XX體驗", "price": 500,
                          "bk_date": "2027-06-06", "start_time": "18:00",
                          "end_time": "10:00"}],
                "其他": [],
            },
        }

    def test_day_index(self):
        self.assertEqual(ta._day_index("2027-06-05", "2027-06-05"), 1)
        self.assertEqual(ta._day_index("2027-06-08", "2027-06-05"), 4)
        self.assertEqual(ta._day_index("2027-06-04", "2027-06-05"), 0)
        self.assertEqual(ta._day_index("", "2027-06-05"), 0)
        self.assertEqual(ta._day_index("bad", ""), 0)

    def test_when_text(self):
        self.assertEqual(ta._when_text({"bk_date": "2027-06-05", "start_time": "15:00",
                                        "end_time": "17:30"}, "2027-06-05"),
                         "2027-06-05(D1) 15:00~17:30")
        # 結束時間早於開始 (資料異常) -> 只列開始時間
        self.assertEqual(ta._when_text({"bk_date": "2027-06-06", "start_time": "18:00",
                                        "end_time": "10:00"}, "2027-06-05"),
                         "2027-06-06(D2) 18:00")
        self.assertEqual(ta._when_text({"bk_date": "", "start_time": "15:00"}, "2027-06-05"), "")

    def test_block_has_date_anchor_and_item_dates(self):
        text = ta._demand_block(self._demand(), {"desc_max_chars": 100})
        self.assertIn("旅行日期 2027-06-05 ~ 2027-06-08", text)
        self.assertIn("D1=2027-06-05", text)
        self.assertIn("成人 2", text)
        self.assertIn("2027-06-05(D1) 15:00~17:30", text)  # 海洋牧場 Day1 下午三點
        self.assertIn("2027-06-06(D2) 18:00", text)
        self.assertIn("不可移到其他天", text)

    def test_block_without_demand_info_still_renders(self):
        d = self._demand()
        d.pop("demand_info")
        text = ta._demand_block(d, {"desc_max_chars": 100})
        self.assertIn("海洋牧場含半潛艇", text)
        self.assertNotIn("D1=", text)  # 無旅行日期 -> 不算 Dn


class TestFetchDemandProductsDates(unittest.TestCase):
    """fetch_demand_products 應帶出 bk_date/start_time/end_time 與 demand_info."""

    def test_row_schedule_fields(self):
        rows = [{"PDID": 900, "PDTypeID": 4, "PDName": "海洋牧場含半潛艇",
                 "BKDate": "2027-06-05T00:00:00", "ActionSTime": "2027-06-05 15:00",
                 "ActionETime": "2027-06-05 17:30", "ConfirmCount": 2,
                 "ContactName": "陳小鈞"}]
        demand = {"DMID": 52726, "TravelStart": "2027-06-05", "TravelEnd": "2027-06-08",
                  "Adult": 2, "Child": 0, "Baby": 0, "ContactName": "陳小鈞"}
        with mock.patch.object(product_api, "fetch_all_products", return_value=[]), \
             mock.patch.object(product_api, "fetch_price_table_for_cpid", return_value={}), \
             mock.patch("uPenghu_mgr.api_clients.demand_billing_api.fetch_productbk",
                        return_value=rows), \
             mock.patch("uPenghu_mgr.api_clients.demand_billing_api.fetch_demand",
                        return_value=demand):
            res = product_api.fetch_demand_products(52726)
        item = res["groups"]["行程"][0]
        self.assertEqual(item["bk_date"], "2027-06-05")
        self.assertEqual(item["start_time"], "15:00")
        self.assertEqual(item["end_time"], "17:30")
        info = res["demand_info"]
        self.assertEqual(info["travel_start"], "2027-06-05")
        self.assertEqual(info["travel_end"], "2027-06-08")
        self.assertEqual(info["adult"], 2)

    def test_demand_info_falls_back_to_bkdates(self):
        rows = [{"PDID": 900, "PDTypeID": 4, "PDName": "X",
                 "BKDate": "2027-06-06T00:00:00", "ContactName": "陳"}]
        with mock.patch.object(product_api, "fetch_all_products", return_value=[]), \
             mock.patch.object(product_api, "fetch_price_table_for_cpid", return_value={}), \
             mock.patch("uPenghu_mgr.api_clients.demand_billing_api.fetch_productbk",
                        return_value=rows), \
             mock.patch("uPenghu_mgr.api_clients.demand_billing_api.fetch_demand",
                        side_effect=RuntimeError("down")):
            res = product_api.fetch_demand_products(1)
        self.assertEqual(res["demand_info"]["travel_start"], "2027-06-06")
        self.assertEqual(res["demand_info"]["travel_end"], "2027-06-06")


class TestRunDetail(unittest.TestCase):
    def test_run_detail_manual(self):
        with mock.patch.object(ta, "build_llm", side_effect=RuntimeError("down")):
            out = ta.run_detail("我要退款", force_fallback=True)
        self.assertEqual(out["category"], "manual")
        self.assertEqual(out["state"], 5)
        self.assertTrue(out["reply"])

    def test_run_detail_catalog_end_to_end(self):
        with mock.patch.object(ta, "build_llm", side_effect=RuntimeError("down")), \
             mock.patch.object(product_api, "fetch_all_products", return_value=_ROWS), \
             mock.patch.object(product_api, "fetch_price_table_for_cpid", return_value={}), \
             mock.patch.object(product_api, "fetch_price_table", return_value=[]):
            out = ta.run_detail("型錄給我看", force_fallback=True)
        self.assertEqual(out["category"], "catalog")
        self.assertEqual(out["state"], 4)
        self.assertEqual(out["mode"], "catalog")
        self.assertIn("海豚陽台二人房", out["reply"])

    def test_run_detail_empty_question_uses_chat_text(self):
        with mock.patch.object(ta, "build_llm", side_effect=RuntimeError("down")):
            out = ta.run_detail("", chat_text="推薦一下套裝行程", force_fallback=True)
        self.assertEqual(out["category"], "recommend")
        self.assertEqual(out["state"], 3)


class TestResolveDmid(unittest.TestCase):
    _ROWS = [
        {"dmid": 52726, "contact": "陳小鈞", "start": "2027-06-05", "end": "2027-06-08",
         "state": "建立"},
        {"dmid": 52727, "contact": "陳建聖", "start": "2027-08-01", "end": "2027-08-04",
         "state": "確認"},
        {"dmid": 52728, "contact": "陳建聖", "start": "2027-09-01", "end": "2027-09-02",
         "state": "取消"},
    ]

    def test_explicit_dmid_wins(self):
        with mock.patch.object(ta, "resolve_demands") as rd:
            dmid, note, info = ta._resolve_dmid("幫我規劃 #99999", 52726, "Uabc")
        self.assertEqual(dmid, 52726)
        self.assertEqual(info, "")
        rd.assert_not_called()

    def test_question_dmid(self):
        dmid, note, info = ta._resolve_dmid("幫我規劃 #52726 的行程", 0, "")
        self.assertEqual((dmid, info), (52726, "question"))

    def test_uid_nearest_future_skips_cancelled(self):
        with mock.patch.object(ta, "resolve_demands", return_value=self._ROWS):
            dmid, note, info = ta._resolve_dmid("幫我規劃三天兩夜", 0, "U6bc")
        self.assertEqual(dmid, 52726)
        self.assertTrue(info.startswith("uid-dated-future"))
        self.assertIn("#52727", note)
        self.assertNotIn("52728", note)

    def test_uid_no_demands(self):
        with mock.patch.object(ta, "resolve_demands", return_value=[]):
            dmid, note, info = ta._resolve_dmid("幫我規劃", 0, "U6bc")
        self.assertEqual((dmid, info), (0, "uid-none"))

    def test_uid_error_degrades(self):
        with mock.patch.object(ta, "resolve_demands", side_effect=RuntimeError("net")):
            dmid, note, info = ta._resolve_dmid("幫我規劃", 0, "U6bc")
        self.assertEqual(dmid, 0)
        self.assertIn("uid-error", info)

    def test_no_uid_no_lookup(self):
        with mock.patch.object(ta, "resolve_demands") as rd:
            dmid, note, info = ta._resolve_dmid("幫我規劃", 0, "")
        self.assertEqual(dmid, 0)
        rd.assert_not_called()

    def test_others_note_caps_and_dates(self):
        rows = [{"dmid": 100 + i, "contact": "客{}".format(i),
                 "start": "2027-0{:02d}-01".format(i + 1),
                 "end": "2027-0{:02d}-03".format(i + 1)} for i in range(5)]
        txt = ta._others_note_text(rows, limit=3, today="2026-12-31")
        self.assertIn("#100", txt)
        self.assertIn("還有 2 筆", txt)
        self.assertNotIn("#104", txt)

    def test_others_note_zero_date_name_only(self):
        txt = ta._others_note_text(
            [{"dmid": 7, "contact": "客", "start": "0001-01-01", "end": ""}])
        self.assertIn("#7 客", txt)
        self.assertNotIn("0001", txt)

    def test_others_note_future_only(self):
        # 只列未來未實現: 入住日 < 今天的單不提示
        rows = [{"dmid": 1, "contact": "A", "start": "2027-06-01", "end": "2027-06-03"},
                {"dmid": 2, "contact": "B", "start": "2026-12-01", "end": "2026-12-03"}]
        txt = ta._others_note_text(rows, today="2026-12-31")
        self.assertIn("#1", txt)
        self.assertNotIn("#2", txt)


class TestNeedDmid(unittest.TestCase):
    def test_plan_without_dmid_asks(self):
        with mock.patch.object(ta, "collect_travel_context") as ctc:
            state = ta.node_plan({"question": "幫我規劃三天兩夜", "cfg": _cfg()})
        self.assertEqual(state["category"], "manual")
        self.assertIn("訂單編號", state["reply"])
        ctc.assert_not_called()

    def test_notice_without_dmid_asks(self):
        state = ta.node_notice({"question": "寫行前通知", "cfg": _cfg()})
        self.assertEqual(state["category"], "manual")
        self.assertIn("訂單編號", state["reply"])

    def test_run_detail_uid_resolve_end_to_end(self):
        ctx = {"dmid": 52726, "demand": None, "demand_error": "",
               "catalog": product_api.group_products(_ROWS),
               "catalog_error": "", "attractions": [],
               "other_demands": "#52727 陳建聖 2027-08-01 ~ 2027-08-04"}
        with mock.patch.object(ta, "build_llm", side_effect=RuntimeError("down")), \
             mock.patch.object(ta, "resolve_demands", return_value=TestResolveDmid._ROWS), \
             mock.patch.object(ta, "collect_travel_context", return_value=ctx) as ctc:
            out = ta.run_detail("幫我規劃三天兩夜", line_user_id="U6bc",
                                force_fallback=True)
        self.assertEqual(out["resolve"], "uid-dated-future")
        self.assertEqual(ctc.call_args.args[1], 52726)
        self.assertIn("系統整理", out["reply"])



def _plan_ctx():
    """4天3夜需求單假資料 (住宿3晚/接送2/租車3天/行程4項含折價列)."""
    return {"dmid": 52726,
            "demand": {"dmid": 52726, "count": 11,
                       "groups": {
                           "住宿": [
                               {"pdid": 52, "pdname": "海豚陽台二人房", "category": "住宿",
                                "cpid": 2, "cpname": "藍海天晴", "price": 2000,
                                "price_name": "全年", "confirm_count": 1,
                                "extend_value": "", "bk_date": "2027-06-0{}".format(d),
                                "start_time": "14:00", "end_time": "11:00", "desc": "",
                                "web_catalog": {"ok": True, "checkin": "PM3:30",
                                                "checkout": "AM11:00"}, "prices": []}
                               for d in (5, 6, 7)],
                           "接送": [
                               {"pdid": 13, "pdname": "接送-遊澎湖", "category": "接送",
                                "cpid": 9, "cpname": "遊澎湖", "price": 300,
                                "confirm_count": 1,
                                "extend_value": json.dumps(
                                    {"Time": "2027-06-05T04:00:00.000Z",
                                     "ShuttleType": {"ID": 0, "Name": "接"},
                                     "StartPlace": {"ID": 5, "Name": "馬公機場"},
                                     "EndPlace": {"ID": 3, "Name": "藍海天晴"},
                                     "PeopleNum": "2大"}),
                                "bk_date": "2027-06-05", "start_time": "12:00",
                                "end_time": "13:00", "web_catalog": {"ok": False}},
                               {"pdid": 13, "pdname": "接送-遊澎湖", "category": "接送",
                                "cpid": 9, "cpname": "遊澎湖", "price": 300,
                                "confirm_count": 1,
                                "extend_value": json.dumps(
                                    {"ShuttleType": {"ID": 1, "Name": "送"},
                                     "StartPlace": {"ID": 3, "Name": "藍海天晴"},
                                     "EndPlace": {"ID": 5, "Name": "馬公機場"}}),
                                "bk_date": "2027-06-08", "start_time": "16:00",
                                "end_time": "17:00", "web_catalog": {"ok": False}}],
                           "交通": [
                               {"pdid": 724, "pdname": "重型機車(3天)", "category": "交通",
                                "cpid": 1, "cpname": "藍海風晴", "price": 350,
                                "extend_value": "3", "bk_date": "2027-06-05",
                                "start_time": "12:00", "end_time": "15:00",
                                "web_catalog": {"ok": False}}],
                           "行程": [
                               {"pdid": 702, "pdname": "續住優惠(每間)", "category": "行程",
                                "cpid": 2, "cpname": "藍海天晴", "price": -200,
                                "extend_value": "", "bk_date": "2027-06-05",
                                "start_time": "08:00", "web_catalog": {"ok": False}},
                               {"pdid": 436, "pdname": "海洋牧場含半潛艇", "category": "行程",
                                "cpid": 8, "cpname": "和慶", "price": 600,
                                "extend_value": "", "bk_date": "2027-06-05",
                                "start_time": "15:00", "web_catalog": {"ok": True}},
                               {"pdid": 2923, "pdname": "南方四島加七美(含機車)",
                                "category": "行程", "cpid": 7, "cpname": "南海金八達",
                                "price": 1800, "extend_value": "",
                                "bk_date": "2027-06-06", "start_time": "8:00",
                                "web_catalog": {"ok": False}},
                               {"pdid": 672, "pdname": "BBQ吃到飽", "category": "行程",
                                "cpid": 6, "cpname": "夏日燒烤", "price": 500,
                                "extend_value": "", "bk_date": "2027-06-06",
                                "start_time": "18:00", "web_catalog": {"ok": True}},
                               {"pdid": 777, "pdname": "吉貝水上活動(含機車)",
                                "category": "行程", "cpid": 5, "cpname": "旗豐快艇",
                                "price": 900, "extend_value": "",
                                "bk_date": "2027-06-07", "start_time": "8:00",
                                "web_catalog": {"ok": True}}],
                           "其他": []},
                       "demand_info": {"contact": "陳小鈞", "travel_start": "2027-06-05",
                                       "travel_end": "2027-06-08", "adult": 2}},
            "demand_error": "", "catalog": None, "catalog_error": "",
            "attractions": [], "other_demands": ""}


class TestPlanCard(unittest.TestCase):
    """狀態1 計畫書輪播卡: 骨架/照片/摘要/注意事項 + node_plan/run_detail 接線."""

    def test_hhmm_am_pm(self):
        self.assertEqual(ta._hhmm("PM3:30", "d"), "15:30")
        self.assertEqual(ta._hhmm("AM11:00", "d"), "11:00")
        self.assertEqual(ta._hhmm("15:00", "d"), "15:00")
        self.assertEqual(ta._hhmm("", "15:00"), "15:00")

    def test_md(self):
        self.assertEqual(ta._md("2027-06-05"), "6/5")
        self.assertEqual(ta._md("bad"), "")

    def test_is_discount_item(self):
        self.assertTrue(ta._is_discount_item({"pdname": "續住優惠(每間)", "price": -200}))
        self.assertTrue(ta._is_discount_item({"pdname": "x", "price": -1}))
        self.assertFalse(ta._is_discount_item({"pdname": "BBQ", "price": 500}))
        self.assertFalse(ta._is_discount_item({"pdname": "BBQ", "price": ""}))

    def test_skeleton_overview(self):
        card = ta._plan_card_skeleton(_plan_ctx(), {"max_days": 10})
        self.assertEqual((card["days_count"], card["nights"]), (4, 3))
        self.assertEqual(card["overview"]["stay"],
                         ["6/5 15:30 入住 藍海天晴 · 海豚陽台二人房 (3 晚)",
                          "6/8 11:00 退房"])
        self.assertEqual(card["overview"]["transfers"],
                         ["6/5 12:00 接 馬公機場 > 藍海天晴",
                          "6/8 16:00 送 藍海天晴 > 馬公機場"])
        self.assertEqual(card["overview"]["transport"], ["6/5~6/7 重型機車(3天)"])
        self.assertEqual((card["notes"]["checkin"], card["notes"]["checkout"]),
                         ("15:30", "11:00"))

    def test_skeleton_days_and_discount_filter(self):
        card = ta._plan_card_skeleton(_plan_ctx(), {})
        days = card["days"]
        self.assertEqual([d["day"] for d in days], [1, 2, 3, 4])
        self.assertEqual([d["date"] for d in days],
                         ["2027-06-05", "2027-06-06", "2027-06-07", "2027-06-08"])
        d1 = [i["name"] for i in days[0]["items"]]
        self.assertIn("接 馬公機場 > 藍海天晴", d1)
        self.assertIn("海洋牧場含半潛艇", d1)
        self.assertEqual([i["name"] for i in days[1]["items"]],
                         ["南方四島加七美(含機車)", "BBQ吃到飽"])
        self.assertEqual([i["name"] for i in days[2]["items"]], ["吉貝水上活動(含機車)"])
        self.assertEqual([i["name"] for i in days[3]["items"]],
                         ["送 藍海天晴 > 馬公機場"])
        all_names = [i["name"] for d in days for i in d["items"]]
        self.assertFalse(any("續住優惠" in n for n in all_names))

    def test_skeleton_limits_and_no_demand(self):
        self.assertIsNone(ta._plan_card_skeleton(_plan_ctx(), {"max_days": 3}))
        self.assertIsNone(ta._plan_card_skeleton({"demand": None}, {}))
        self.assertIsNone(ta._plan_card_skeleton({"demand": {"groups": {}}}, {}))

    def test_fill_photos_grid_and_failsoft(self):
        card = ta._plan_card_skeleton(_plan_ctx(), {})
        with mock.patch("uPenghu_mgr.agent_tools.room_gallery_tools."
                        "fetch_page_photos_and_place_id",
                        return_value=(["https://a/1.jpg", "https://a/2.jpg"], "ChIJabc",
                                      (23.5664648, 119.5725091), "集合地點說明A")):
            ta._plan_fill_photos(card, {"photo_max_items": 8})
        hit = [i for d in card["days"] for i in d["items"] if i.get("pdid") == 436]
        self.assertEqual(hit[0].get("photos"), ["https://a/1.jpg", "https://a/2.jpg"])
        self.assertTrue(hit[0].get("url", "").endswith("/product/item/?pdid=436"))
        self.assertEqual(hit[0].get("map_url"),
                         "https://www.google.com/maps/search/?api=1&query=23.5664648,119.5725091")
        self.assertEqual(hit[0].get("desc"), "集合地點說明A")
        # 超過 9 張 -> 取前 9 張
        card_many = ta._plan_card_skeleton(_plan_ctx(), {})
        with mock.patch("uPenghu_mgr.agent_tools.room_gallery_tools."
                        "fetch_page_photos_and_place_id",
                        return_value=(["https://a/{}.jpg".format(i) for i in range(12)],
                                      "", (0.0, 0.0), "")):
            ta._plan_fill_photos(card_many, {})
        hit_many = [i for d in card_many["days"] for i in d["items"]
                    if i.get("pdid") == 436]
        self.assertEqual(len(hit_many[0].get("photos") or []), 9)
        card2 = ta._plan_card_skeleton(_plan_ctx(), {})
        with mock.patch("uPenghu_mgr.agent_tools.room_gallery_tools."
                        "fetch_page_photos_and_place_id", side_effect=RuntimeError("500")):
            ta._plan_fill_photos(card2, {})
        self.assertTrue(all("photos" not in i for d in card2["days"] for i in d["items"]))
        # 無座標但有 place_id -> 退回 place_id 式連結
        card3 = ta._plan_card_skeleton(_plan_ctx(), {})
        with mock.patch("uPenghu_mgr.agent_tools.room_gallery_tools."
                        "fetch_page_photos_and_place_id",
                        return_value=(["https://a/1.jpg"], "ChIJfb", (0.0, 0.0), "")):
            ta._plan_fill_photos(card3, {})
        hit3 = [i for d in card3["days"] for i in d["items"] if i.get("pdid") == 436]
        self.assertEqual(hit3[0].get("map_url"),
                         "https://www.google.com/maps/search/?api=1&query_place_id=ChIJfb")

    def test_fill_deterministic(self):
        card = ta._plan_card_skeleton(_plan_ctx(), {})
        with mock.patch.object(ta, "_plan_notes_fulltext", return_value=""):
            ta._plan_fill_deterministic(card)
        self.assertIn("4 天 3 夜", card["intro"])
        self.assertNotIn("summary", card["days"][1])
        self.assertEqual(card["notes"]["lines"], [])

    def test_fill_llm_overrides_and_partial(self):
        card = ta._plan_card_skeleton(_plan_ctx(), {})
        ta._plan_fill_deterministic(card)
        payload = json.dumps({"intro": "您好, 4天3夜玩澎湖",
                              "days": {"2": "跳島加燒烤"},
                              "notes": ["早餐 7-9 點"]}, ensure_ascii=False)
        with mock.patch.object(ta, "build_llm", return_value=_FakeLLM(payload)), \
             mock.patch.object(ta, "_plan_notes_fulltext", return_value=""):
            ta._plan_fill_llm(card, _plan_ctx(), _cfg(), {})
        self.assertEqual(card["intro"], "您好, 4天3夜玩澎湖")
        self.assertNotIn("summary", card["days"][1])  # 逐日摘要已移除, LLM 給的也不收
        self.assertEqual(card["notes"]["lines"], ["早餐 7-9 點"])

    def test_fill_llm_bad_json_keeps_deterministic(self):
        card = ta._plan_card_skeleton(_plan_ctx(), {})
        ta._plan_fill_deterministic(card)
        intro0 = card["intro"]
        with mock.patch.object(ta, "build_llm", return_value=_FakeLLM("not json")), \
             mock.patch.object(ta, "_plan_notes_fulltext", return_value=""):
            ta._plan_fill_llm(card, _plan_ctx(), _cfg(), {})
        self.assertEqual(card["intro"], intro0)

    def test_build_plan_card_force_fallback(self):
        with mock.patch("uPenghu_mgr.agent_tools.room_gallery_tools."
                        "fetch_page_photos_and_place_id",
                        return_value=(["https://a/p.jpg"], "", (0.0, 0.0), "")), \
             mock.patch.object(ta, "_plan_notes_fulltext", return_value=""):
            card = ta.build_plan_card(_plan_ctx(), _cfg(), force_fallback=True)
        self.assertIsNotNone(card)
        self.assertEqual(card["days_count"], 4)
        self.assertTrue(card["intro"])
        self.assertTrue(card["days"][0]["items"][0].get("photos"))

    def test_node_plan_builds_card(self):
        with mock.patch.object(ta, "collect_travel_context", return_value=_plan_ctx()), \
             mock.patch.object(ta, "build_llm", side_effect=RuntimeError("down")), \
             mock.patch("uPenghu_mgr.agent_tools.room_gallery_tools."
                        "fetch_page_photos_and_place_id", side_effect=RuntimeError("net")), \
             mock.patch.object(ta, "_plan_notes_fulltext", return_value=""):
            state = ta.node_plan({"question": "幫我規劃四天三夜", "dmid": 52726,
                                  "cfg": _cfg(), "force_fallback": True})
        self.assertIsInstance(state.get("plan_card"), dict)
        self.assertEqual(state["plan_card"]["days_count"], 4)
        self.assertTrue(state["reply"])

    def test_run_detail_plan_with_card(self):
        with mock.patch.object(ta, "build_llm", side_effect=RuntimeError("down")), \
             mock.patch.object(ta, "collect_travel_context", return_value=_plan_ctx()), \
             mock.patch("uPenghu_mgr.agent_tools.room_gallery_tools."
                        "fetch_page_photos_and_place_id", side_effect=RuntimeError("net")), \
             mock.patch.object(ta, "_plan_notes_fulltext", return_value=""):
            out = ta.run_detail("幫我規劃四天三夜", dmid=52726, force_fallback=True)
        self.assertEqual(out["state"], 1)
        self.assertIsInstance(out.get("plan_card"), dict)

    def test_run_detail_notice_no_card(self):
        with mock.patch.object(ta, "build_llm", side_effect=RuntimeError("down")), \
             mock.patch.object(ta, "collect_travel_context", return_value=_plan_ctx()), \
             mock.patch.object(ta, "_plan_notes_fulltext", return_value=""):
            out = ta.run_detail("幫我寫行前通知", dmid=52726, force_fallback=True)
        self.assertEqual(out["state"], 2)
        self.assertIsNone(out.get("plan_card"))


if __name__ == "__main__":
    unittest.main()
