"""test_sync_rooms_from_mgr_to_expedia.py - sync_rooms_from_mgr_to_expedia 的單元測試。

只測純邏輯 (名稱比對 / 連續夜分組 / 客滿判定), 不打網路、不開瀏覽器。
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import sync_rooms_from_mgr_to_expedia as s  # noqa: E402

CATALOG_LANTIAN = {
    "202326180": "丁香陽台双人房",
    "202324330": "榕樹四人房",
    "202326173": "海豚陽台双人房",
    "202324324": "海鷗陽台双人房",
    "202326158": "燈塔四人房",
    "202326161": "珊瑚陽台四人房",
    "202326165": "珍珠陽台四人房",
    "202324327": "雲雀陽台双人房",
    "202324317": "風車陽台四人房",
}


class TestCanon(unittest.TestCase):
    def test_synonym(self):
        self.assertEqual(s._canon("海鷗陽台二人房"), "海鷗双人房")
        self.assertEqual(s._canon("海鷗陽台双人房"), "海鷗双人房")

    def test_case_space(self):
        self.assertEqual(s._canon(" A B "), "ab")


class TestMatchRoom(unittest.TestCase):
    def test_exact_norm(self):
        self.assertEqual(s._match_room("海鷗陽台双人房", CATALOG_LANTIAN), "202324324")

    def test_mgr_name_vs_epc_name(self):
        # mgr 用「二人房」, EPC 用「双人房」; 陽台字樣可省略
        self.assertEqual(s._match_room("海鷗陽台二人房", CATALOG_LANTIAN), "202324324")
        self.assertEqual(s._match_room("燈塔陽台四人房", CATALOG_LANTIAN), "202326158")

    def test_no_match(self):
        self.assertIsNone(s._match_room("豪華套房", CATALOG_LANTIAN))
        self.assertIsNone(s._match_room("", CATALOG_LANTIAN))


class TestGroupRuns(unittest.TestCase):
    def test_consecutive_merge(self):
        full = [
            {"date": "2027-01-10", "pdname": "A"},
            {"date": "2027-01-11", "pdname": "A"},
            {"date": "2027-01-13", "pdname": "A"},
            {"date": "2027-01-10", "pdname": "B"},
        ]
        runs = s.group_runs(full)
        by_span = {(r["start"], r["end"]): sorted(r["rooms"]) for r in runs}
        self.assertIn(("2027-01-10", "2027-01-11"), by_span)
        # B 只有 01-10 一夜, 與 A 的 01-10~01-11 區間不同, 分屬兩個 run
        self.assertEqual(by_span[("2027-01-10", "2027-01-11")], ["A"])
        self.assertEqual(by_span[("2027-01-10", "2027-01-10")], ["B"])
        self.assertIn(("2027-01-13", "2027-01-13"), by_span)

    def test_single_day(self):
        runs = s.group_runs([{"date": "2027-01-10", "pdname": "A"}])
        self.assertEqual(runs, [{"start": "2027-01-10", "end": "2027-01-10", "rooms": ["A"]}])


class TestPropMatch(unittest.TestCase):
    def test_substring_both_ways(self):
        self.assertTrue(s._prop_match("藍海天晴", "藍海天晴民宿"))
        self.assertTrue(s._prop_match("藍海天晴民宿", "藍海天晴"))
        self.assertFalse(s._prop_match("藍海天晴", "藍海風晴"))

    def test_empty(self):
        self.assertTrue(s._prop_match("", "anything"))


class TestCollectFullRooms(unittest.TestCase):
    def test_full_detection_and_date_filter(self):
        import mgr_query_room_state as mqr
        rows_window = [
            {"Date": "2027-01-10", "CPName": "藍海天晴", "PDName": "A", "PDID": 1,
             "NowPdCount": 0, "PdCount": 2},
            {"Date": "2027-01-10", "CPName": "藍海天晴", "PDName": "B", "PDID": 2,
             "NowPdCount": 1, "PdCount": 2},
            {"Date": "2027-01-11", "CPName": "藍海天晴", "PDName": "C", "PDID": 3,
             "NowPdCount": 0, "PdCount": 1},
        ]
        orig = mqr.fetch_free_rooms
        mqr.fetch_free_rooms = lambda **kw: rows_window  # 每日照樣回 7 天窗口
        try:
            full = s.collect_full_rooms("21192239", "2", ["2027-01-10", "2027-01-11"], "tok")
        finally:
            mqr.fetch_free_rooms = orig
        self.assertEqual([(f["date"], f["pdname"]) for f in full],
                         [("2027-01-10", "A"), ("2027-01-11", "C")])



FEILEMI_CATALOG = {
    "218147830": "豪華四人房, 多張床, 非吸煙房, 部分海景",
    "218147786": "豪華雙人房, 1 張特大雙人床, 非吸煙房, 部分海景",
}


class TestFeilemiType(unittest.TestCase):
    def test_keyword(self):
        self.assertEqual(s._feilemi_type("印度洋二人房"), "二人")
        self.assertEqual(s._feilemi_type("北冰洋四人房"), "四人")
        self.assertEqual(s._feilemi_type("天空藍二人房"), "二人")
        self.assertIsNone(s._feilemi_type("湯姆猴套房"))


class TestFeilemiRids(unittest.TestCase):
    def test_match_by_keyword(self):
        rids = s._match_feilemi_rids(FEILEMI_CATALOG)
        self.assertEqual(rids.get("四人"), "218147830")
        self.assertEqual(rids.get("二人"), "218147786")


class TestFeilemiTargets(unittest.TestCase):
    def test_cap_and_passthrough(self):
        counts = {
            "2027-01-10": {"二人": 5, "四人": 9},   # 全開 -> 上限 3/4
            "2027-01-11": {"二人": 2, "四人": 4},   # 二人 < 3 -> 2; 四人 = 4 -> 4
            "2027-01-12": {"二人": 0, "四人": 1},   # -> 0/1
        }
        tg = s.feilemi_targets(counts)
        self.assertEqual(tg["2027-01-10"], {"二人": 3, "四人": 4})
        self.assertEqual(tg["2027-01-11"], {"二人": 2, "四人": 4})
        self.assertEqual(tg["2027-01-12"], {"二人": 0, "四人": 1})


class TestFeilemiRuns(unittest.TestCase):
    def test_same_target_consecutive_merge(self):
        counts = {
            "2027-01-10": {"二人": 5, "四人": 9},
            "2027-01-11": {"二人": 5, "四人": 9},
            "2027-01-12": {"二人": 2, "四人": 9},   # 二人可販 2 < 3 -> 目標 2 (與前面不同, 斷開)
        }
        tg = s.feilemi_targets(counts)
        runs = s.feilemi_runs(tg)
        by = {(r["type"], r["start"], r["end"]): r["qty"] for r in runs}
        self.assertEqual(by[("二人", "2027-01-10", "2027-01-11")], 3)
        self.assertEqual(by[("二人", "2027-01-12", "2027-01-12")], 2)
        self.assertEqual(by[("四人", "2027-01-10", "2027-01-12")], 4)


class TestFeilemiCounts(unittest.TestCase):
    def test_reserved_excluded_and_full_not_counted(self):
        import mgr_query_room_state as mqr
        rows = [
            {"Date": "2027-01-10", "CPName": "飛樂米星空號", "PDName": "印度洋二人房",
             "PDID": 1, "NowPdCount": 0, "PdCount": 1},   # 保留房 (即使空也不計)
            {"Date": "2027-01-10", "CPName": "飛樂米星空號", "PDName": "天空藍二人房",
             "PDID": 2, "NowPdCount": 1, "PdCount": 1},   # 保留房
            {"Date": "2027-01-10", "CPName": "飛樂米星空號", "PDName": "太平洋双人房",
             "PDID": 3, "NowPdCount": 1, "PdCount": 1},   # 可販, 空
            {"Date": "2027-01-10", "CPName": "飛樂米星空號", "PDName": "大西洋双人房",
             "PDID": 4, "NowPdCount": 0, "PdCount": 1},   # 可販, 客滿 -> 不計
            {"Date": "2027-01-10", "CPName": "飛樂米星空號", "PDName": "北冰洋四人房",
             "PDID": 5, "NowPdCount": 1, "PdCount": 1},   # 保留房
            {"Date": "2027-01-10", "CPName": "飛樂米星空號", "PDName": "印度洋四人房",
             "PDID": 6, "NowPdCount": 2, "PdCount": 2},   # 可販, 空
        ]
        orig = mqr.fetch_free_rooms
        mqr.fetch_free_rooms = lambda **kw: rows
        try:
            counts = s.collect_feilemi_counts("105", ["2027-01-10"], "tok")
        finally:
            mqr.fetch_free_rooms = orig
        self.assertEqual(counts["2027-01-10"], {"二人": 1, "四人": 1})


class TestRunsOfDates(unittest.TestCase):
    def test_consecutive(self):
        self.assertEqual(
            s._runs_of_dates(["2027-01-11", "2027-01-10", "2027-01-13"]),
            [("2027-01-10", "2027-01-11"), ("2027-01-13", "2027-01-13")])

    def test_empty(self):
        self.assertEqual(s._runs_of_dates([]), [])


class TestCollectRoomStates(unittest.TestCase):
    def test_full_flag_and_avail(self):
        import mgr_query_room_state as mqr
        rows = [
            {"Date": "2027-01-10", "CPName": "藍海天晴", "PDName": "A", "PDID": 1,
             "NowPdCount": 0, "PdCount": 1},
            {"Date": "2027-01-10", "CPName": "藍海天晴", "PDName": "B", "PDID": 2,
             "NowPdCount": 1, "PdCount": 1},
            {"Date": "2027-01-11", "CPName": "藍海天晴", "PDName": "B", "PDID": 2,
             "NowPdCount": 2, "PdCount": 2},
        ]
        orig = mqr.fetch_free_rooms
        mqr.fetch_free_rooms = lambda **kw: rows
        try:
            states = s.collect_room_states("21192239", "2",
                                           ["2027-01-10", "2027-01-11"], "tok")
        finally:
            mqr.fetch_free_rooms = orig
        self.assertEqual([(r["date"], r["pdname"], r["full"]) for r in states],
                         [("2027-01-10", "A", True), ("2027-01-10", "B", False),
                          ("2027-01-11", "B", False)])
        self.assertEqual(s.avail_rooms_by_name(states),
                         {"B": ["2027-01-10", "2027-01-11"]})


if __name__ == "__main__":
    unittest.main()
