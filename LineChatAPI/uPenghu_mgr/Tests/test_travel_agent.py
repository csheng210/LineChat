r"""test_travel_agent.py -- 旅遊顧問 State Machine agent 單元測試 (離線, 不打 LLM/網路).

執行(在 LineChatAPI 目錄下, 用 .venv):
  .venv\Scripts\python.exe -m unittest uPenghu_mgr.Tests.test_travel_agent -v
"""
from __future__ import annotations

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
        self.assertEqual(ids, ["plan", "notice", "recommend", "catalog", "manual"])
        self.assertEqual(cfg["default_category"], "manual")
        self.assertTrue(cfg["manual_reply"])
        self.assertTrue(cfg.get("need_dmid_reply"))
        self.assertIn("catalog_per_group", cfg["limits"])
        for k in ("plan", "notice", "catalog", "recommend"):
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
        self.assertEqual(ta.route_after_classify({"category": "recommend"}), "catalog")
        self.assertEqual(ta.route_after_classify({"category": "catalog"}), "catalog")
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
            state = ta.node_catalog({"mode": "catalog", "cfg": _cfg(),
                                     "force_fallback": True})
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
            state = ta.node_catalog({"mode": "recommend", "question": "推薦行程",
                                     "cfg": _cfg()})
        self.assertIn("推薦摘要", state["reply"])
        self.assertIn("吉貝半日游", state["reply"])


class TestRunDetail(unittest.TestCase):
    def test_run_detail_manual(self):
        with mock.patch.object(ta, "build_llm", side_effect=RuntimeError("down")):
            out = ta.run_detail("我要退款", force_fallback=True)
        self.assertEqual(out["category"], "manual")
        self.assertEqual(out["state"], 4)
        self.assertTrue(out["reply"])

    def test_run_detail_catalog_end_to_end(self):
        with mock.patch.object(ta, "build_llm", side_effect=RuntimeError("down")), \
             mock.patch.object(product_api, "fetch_all_products", return_value=_ROWS), \
             mock.patch.object(product_api, "fetch_price_table_for_cpid", return_value={}), \
             mock.patch.object(product_api, "fetch_price_table", return_value=[]):
            out = ta.run_detail("型錄給我看", force_fallback=True)
        self.assertEqual(out["category"], "catalog")
        self.assertEqual(out["state"], 3)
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
        txt = ta._others_note_text(rows, limit=3)
        self.assertIn("#100", txt)
        self.assertIn("還有 2 筆", txt)
        self.assertNotIn("#104", txt)

    def test_others_note_zero_date_name_only(self):
        txt = ta._others_note_text(
            [{"dmid": 7, "contact": "客", "start": "0001-01-01", "end": ""}])
        self.assertIn("#7 客", txt)
        self.assertNotIn("0001", txt)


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


if __name__ == "__main__":
    unittest.main()