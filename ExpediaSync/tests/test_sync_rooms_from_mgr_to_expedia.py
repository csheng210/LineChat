"""test_sync_rooms_from_mgr_to_expedia.py - sync_rooms_from_mgr_to_expedia 的單元測試。

只測純邏輯 (名稱比對 / 連續夜分組 / 客滿判定), 不打網路、不開瀏覽器。
"""
import datetime
import json
import os
import sys
import tempfile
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


class TestIgnoredRooms(unittest.TestCase):
    """IGNORED_ROOMS: 榕樹二人房 不參與關房/開房決策 (EPC 榕樹四人房保持手動關房)。"""

    def _rows(self):
        return [
            {"Date": "2027-03-01", "CPName": "藍海天晴", "PDName": "榕樹二人房", "PDID": 9,
             "NowPdCount": 0, "PdCount": 2},   # 客滿 -> 關房方向也不能列
            {"Date": "2027-03-01", "CPName": "藍海天晴", "PDName": "榕樹二人房", "PDID": 9,
             "NowPdCount": 2, "PdCount": 2},
            {"Date": "2027-03-01", "CPName": "藍海天晴", "PDName": "丁香陽台二人房", "PDID": 8,
             "NowPdCount": 1, "PdCount": 2},   # 正常房型仍要進開房比對
            {"Date": "2027-03-01", "CPName": "藍海天晴", "PDName": "燈塔陽台四人房", "PDID": 7,
             "NowPdCount": 0, "PdCount": 1},   # 客滿 -> 關房方向仍要列
        ]

    def test_ignored_room_filtered_both_directions(self):
        import mgr_query_room_state as mqr
        orig = mqr.fetch_free_rooms
        mqr.fetch_free_rooms = lambda **kw: self._rows()
        try:
            states = s.collect_room_states("21192239", "2", ["2027-03-01"], "tok")
        finally:
            mqr.fetch_free_rooms = orig
        names = {r["pdname"] for r in states}
        self.assertNotIn("榕樹二人房", names)          # 忽略: 兩方向都不出現
        self.assertIn("丁香陽台二人房", names)          # 開房方向正常
        full = [r["pdname"] for r in states if r["full"]]
        self.assertIn("燈塔陽台四人房", full)           # 關房方向正常
        self.assertNotIn("榕樹二人房", full)


class TestDiffHelpers(unittest.TestCase):
    """close_diff_dates / qty_diff_dates / _date_range: diff 過濾純函式。"""

    def test_date_range(self):
        self.assertEqual(s._date_range("2027-01-01", "2027-01-03"),
                         ["2027-01-01", "2027-01-02", "2027-01-03"])

    def test_close_diff_only_open(self):
        cur = {("1", "2027-01-01"): {"open": True, "inv": 3},
               ("1", "2027-01-02"): {"open": False, "inv": 0}}
        self.assertEqual(s.close_diff_dates(cur, "1", ["2027-01-01", "2027-01-02"]),
                         ["2027-01-01"])

    def test_close_diff_all_closed_empty(self):
        cur = {("1", "2027-01-01"): {"open": False, "inv": 0}}
        self.assertEqual(s.close_diff_dates(cur, "1", ["2027-01-01"]), [])

    def test_close_diff_no_data_conservative(self):
        self.assertEqual(s.close_diff_dates({}, "1", ["2027-01-01"]), ["2027-01-01"])

    def test_qty_diff(self):
        cur = {("1", "2027-01-01"): {"open": True, "inv": 3},
               ("1", "2027-01-02"): {"open": True, "inv": 2}}
        self.assertEqual(s.qty_diff_dates(cur, "1", 3, ["2027-01-01", "2027-01-02"]),
                         ["2027-01-02"])

    def test_qty_diff_match_empty(self):
        cur = {("1", "2027-01-01"): {"open": True, "inv": 3}}
        self.assertEqual(s.qty_diff_dates(cur, "1", 3, ["2027-01-01"]), [])

    def test_qty_diff_no_data_conservative(self):
        self.assertEqual(s.qty_diff_dates({}, "1", 3, ["2027-01-01"]), ["2027-01-01"])


class TestReportText(unittest.TestCase):
    """format_report_text / build_report_event: 同步報告文字。"""

    def _rep(self):
        return {
            "21192239": {"closes": [("2027-05-15", "2027-05-17", ["燈塔四人房", "海豚陽台双人房"])],
                         "opens": [("2026-12-28", "2027-02-28", ["員貝双人房"])],
                         "qty": [], "unmatched": ["榕樹二人房"]},
            "21192356": {"closes": [], "opens": [], "qty": [], "unmatched": []},
            "35574540": {"closes": [], "opens": [],
                         "qty": [("2027-03-18", "2027-03-19", "二人", 0)], "unmatched": []},
        }

    def test_text_lists_actions_per_property(self):
        txt = s.format_report_text(self._rep(), "2026-12-28", "2027-09-30",
                                   ["21192239", "21192356", "35574540"],
                                   589, 0, started_at="2026-12-29 04:00")
        self.assertIn("[EPC 房況同步報告] 2026-12-29 04:00", txt)
        self.assertIn("範圍: 2026-12-28 ~ 2027-09-30 (3 家)", txt)
        self.assertIn("關房 5/15~5/17: 燈塔四人房、海豚陽台双人房", txt)
        self.assertIn("開房 12/28~2/28: 員貝双人房", txt)
        self.assertIn("二人房 3/18~3/19 庫存 0", txt)
        self.assertIn("比不到: 榕樹二人房", txt)
        self.assertNotIn("(無動作)", txt)
        self.assertNotIn("藍海風晴", txt)  # 無異動: 整段省略
        self.assertIn("3 家民宿: 2 家有異動", txt)
        self.assertIn("合計: 同步 589 項, 異常 0 項", txt)

    def test_noop_line(self):
        rep = self._rep()
        rep["_noop"] = 7
        txt = s.format_report_text(rep, "2026-12-28", "2027-09-30",
                                   ["21192239", "21192356", "35574540"],
                                   589, 0, started_at="2026-12-29 04:00")
        self.assertIn("(另 7 項與 EPC 現值相同, 未列入)", txt)

    def test_failed_report(self):
        txt = s.format_report_text({}, "2026-12-28", "2027-09-30", ["21192239"],
                                   0, 0, started_at="2026-12-29 04:00",
                                   failed=True, error="session 過期")
        self.assertIn("狀態: 失敗", txt)
        self.assertIn("原因: session 過期", txt)
        self.assertNotIn("合計", txt)

    def test_event_shape(self):
        ev = s.build_report_event(self._rep(), "2026-12-28", "2027-09-30",
                                  ["21192239", "21192356", "35574540"], 589, 2,
                                  started_at="2026-12-29 04:00")
        self.assertEqual(ev["event"], "sync_report")
        self.assertEqual(ev["source"], s.REPORT_SOURCE)
        self.assertFalse(ev["ok"])  # bad>0 -> ok False
        self.assertEqual(ev["summary"], {"synced": 589, "bad": 2})
        self.assertIn("合計", ev["text"])



class TestGateWatchFresh(unittest.TestCase):
    def _now(self):
        return datetime.datetime.now().astimezone()

    def test_fresh_ok(self):
        st = {"last_run": (self._now() - datetime.timedelta(minutes=5)).isoformat(timespec="seconds")}
        ok, reason = s.gate_watch_fresh(st, self._now())
        self.assertTrue(ok, reason)

    def test_stale(self):
        st = {"last_run": (self._now() - datetime.timedelta(minutes=30)).isoformat(timespec="seconds")}
        ok, reason = s.gate_watch_fresh(st, self._now())
        self.assertFalse(ok)
        self.assertIn("watcher", reason)

    def test_missing_last_run(self):
        ok, reason = s.gate_watch_fresh({}, self._now())
        self.assertFalse(ok)
        self.assertIn("last_run", reason)

    def test_bad_format(self):
        ok, reason = s.gate_watch_fresh({"last_run": "not-a-date"}, self._now())
        self.assertFalse(ok)


class TestGateAck(unittest.TestCase):
    def test_no_pending_passes(self):
        ok, _ = s.gate_ack_done({}, {})
        self.assertTrue(ok)

    def test_missing_blocks(self):
        st = {"last_published": {"ids": ["21192239:new_booking:123"]}}
        ok, reason = s.gate_ack_done(st, {"acked": {}})
        self.assertFalse(ok)
        self.assertIn("pending", reason)

    def test_ok_passes(self):
        st = {"last_published": {"ids": ["21192239:new_booking:123"]}}
        ack = {"acked": {"21192239:new_booking:123": {"result": "ok"}}}
        ok, _ = s.gate_ack_done(st, ack)
        self.assertTrue(ok)

    def test_noop_passes(self):
        st = {"last_published": {"ids": ["a:b:c"]}}
        ack = {"acked": {"a:b:c": {"result": "noop"}}}
        ok, _ = s.gate_ack_done(st, ack)
        self.assertTrue(ok)

    def test_failed_blocks(self):
        st = {"last_published": {"ids": ["a:b:c"]}}
        ack = {"acked": {"a:b:c": {"result": "failed"}}}
        ok, reason = s.gate_ack_done(st, ack)
        self.assertFalse(ok)
        self.assertIn("失敗", reason)

    def test_mixed(self):
        st = {"last_published": {"ids": ["a:b:1", "a:b:2"]}}
        ack = {"acked": {"a:b:1": {"result": "ok"}}}
        ok, reason = s.gate_ack_done(st, ack)
        self.assertFalse(ok)
        self.assertIn("1 筆 pending", reason)


class TestLockHelpers(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self._old_dir, self._old_lock = s.STATE_DIR, s.LOCK_FILE
        s.STATE_DIR = self._td.name
        s.LOCK_FILE = os.path.join(self._td.name, "booking-watch.lock")

    def tearDown(self):
        self._td.cleanup()
        s.STATE_DIR, s.LOCK_FILE = self._old_dir, self._old_lock

    def test_acquire_release(self):
        self.assertTrue(s._acquire_lock("sync-rooms", wait_min=0, poll_sec=1))
        data = json.loads(Path(s.LOCK_FILE).read_text(encoding="utf-8"))
        self.assertEqual(data["holder"], "sync-rooms")
        s._release_lock()
        self.assertFalse(os.path.exists(s.LOCK_FILE))

    def test_held_blocks(self):
        self.assertTrue(s._acquire_lock("watcher", wait_min=0, poll_sec=1))
        self.assertFalse(s._acquire_lock("sync-rooms", wait_min=0, poll_sec=1))
        s._release_lock()

    def test_stale_takeover(self):
        Path(s.LOCK_FILE).write_text("999", encoding="utf-8")
        old_ts = datetime.datetime.now().timestamp() - 30 * 60
        os.utime(s.LOCK_FILE, (old_ts, old_ts))
        self.assertTrue(s._acquire_lock("sync-rooms", wait_min=0, poll_sec=1))
        data = json.loads(Path(s.LOCK_FILE).read_text(encoding="utf-8"))
        self.assertEqual(data["holder"], "sync-rooms")
        s._release_lock()


if __name__ == "__main__":
    unittest.main()
