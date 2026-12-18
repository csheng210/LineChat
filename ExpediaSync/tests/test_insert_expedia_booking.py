"""tests/test_insert_expedia_booking.py - insert_expedia_booking_to_mgr_system.py 的測試。

纯離線 (mock 空房查詢, 不打網路):
  .venv\Scripts\python.exe -m unittest discover -s tests -v
含一組可選的實際查詢測試 (需 MGR_TOKEN, 沒有就自動跳過):
  $env:MGR_TOKEN='...'; .venv\Scripts\python.exe -m unittest discover -s tests -v
"""
from __future__ import annotations

import io
import contextlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))

import mgr_query_room_state as mqr  # noqa: E402
import insert_expedia_booking_to_mgr_system as ins  # noqa: E402

EV = {
    "event": "new_booking", "source": "epc-watcher",
    "htid": "21192239", "property": "藍海天晴",
    "confirmation_number": "2625677105", "guest": "建聖 陳",
    "checkin": "2027-02-17", "checkout": "2027-02-19",
    "room": "Standard Double Room",
}


def _rows(spec: list[tuple], date: str = "", cpname: str = "藍海天晴") -> list[dict]:
    """spec: [(pdid, pdname, nowpd), ...] -> fetch_free_rooms 風格的列。"""
    return [
        {"CPID": 2, "CPName": cpname, "PDID": pdid, "PDName": pdname,
         "Date": date, "PdCount": 1, "NowPdCount": nowpd, "NowQueueCount": 0}
        for pdid, pdname, nowpd in spec
    ]


def _fake_fetch(table: dict, calls: list | None = None):
    """table: {date: rows}; 回傳 fake fetch_free_rooms。"""
    def _fetch(pdtypeid=1, inner=1, cpid="1", dtstart=None, *, token="", **kw):
        if calls is not None:
            calls.append((cpid, dtstart))
        if dtstart not in table:
            raise mqr.FreeRoomError(f"無 {dtstart} 資料")
        return table[dtstart]
    return _fetch


class TestNights(unittest.TestCase):
    def test_two_nights(self):
        self.assertEqual(ins._nights("2027-02-17", "2027-02-19"),
                         ["2027-02-17", "2027-02-18"])

    def test_one_night(self):
        self.assertEqual(ins._nights("2027-02-17", "2027-02-18"), ["2027-02-17"])

    def test_invalid_range(self):
        with self.assertRaises(SystemExit):
            ins._nights("2027-02-19", "2027-02-17")
        with self.assertRaises(SystemExit):
            ins._nights("2027-02-17", "2027-02-17")


class TestScopeRows(unittest.TestCase):
    ROWS = [
        {"CPID": 2, "CPName": "藍海天晴", "PDID": 51, "PDName": "海鷗陽台二人房"},
        {"CPID": 2, "CPName": "藍海天晴", "PDID": 55, "PDName": "風車陽台四人房"},
        {"CPID": 1, "CPName": "藍海風晴", "PDID": 1, "PDName": "馬公海景四人房"},
    ]

    def test_property_scopes(self):
        out = ins._scope_rows(self.ROWS, {"property": "藍海天晴"}, 0)
        self.assertEqual({r["PDID"] for r in out}, {51, 55})

    def test_property_fallback_all(self):
        out = ins._scope_rows(self.ROWS, {"property": "不存在民宿"}, 0)
        self.assertEqual(len(out), 3)

    def test_room_match_substring(self):
        out = ins._scope_rows(self.ROWS, {"property": "藍海天晴", "room": "風車"}, 1)
        self.assertEqual([r["PDID"] for r in out], [55])

    def test_room_no_match_fallback(self):
        # EPC 英文名比不到中文 PDName -> 退回民宿全部房型
        out = ins._scope_rows(self.ROWS, {"property": "藍海天晴", "room": "Standard Double Room"}, 1)
        self.assertEqual({r["PDID"] for r in out}, {51, 55})

    def test_room_match_off(self):
        out = ins._scope_rows(self.ROWS, {"property": "藍海天晴", "room": "風車"}, 0)
        self.assertEqual({r["PDID"] for r in out}, {51, 55})


class TestConsecutiveCheck(unittest.TestCase):
    def test_common_room_available(self):
        na = [
            {"date": "d1", "available": {"1": ("A房", 2), "2": ("B房", 1)}},
            {"date": "d2", "available": {"1": ("A房", 2)}},
        ]
        r = ins.consecutive_check(na)
        self.assertTrue(r["all_available"])
        self.assertEqual(set(r["common"]), {"1"})

    def test_min_count_across_nights(self):
        na = [
            {"date": "d1", "available": {"1": ("A房", 3)}},
            {"date": "d2", "available": {"1": ("A房", 1)}},
        ]
        r = ins.consecutive_check(na)
        self.assertTrue(r["all_available"])
        self.assertEqual(r["common"]["1"][1], 1)

    def test_not_consecutive_is_overbooking(self):
        # A 房只有 d1 空, B 房只有 d2 空 -> 無同一間可連住
        na = [
            {"date": "d1", "available": {"1": ("A房", 1)}},
            {"date": "d2", "available": {"2": ("B房", 1)}},
        ]
        r = ins.consecutive_check(na)
        self.assertFalse(r["all_available"])
        self.assertEqual(r["common"], {})

    def test_one_night_full_is_overbooking(self):
        na = [
            {"date": "d1", "available": {"1": ("A房", 1)}},
            {"date": "d2", "available": {}},
        ]
        self.assertFalse(ins.consecutive_check(na)["all_available"])

    def test_empty_input(self):
        r = ins.consecutive_check([])
        self.assertFalse(r["all_available"])


class TestCheckAvailabilityMocked(unittest.TestCase):
    """mock fetch_free_rooms, 驗證 check_availability 端到端邏輯與 cpid 解析。"""

    def test_continuous_available_uses_htid_mapping(self):
        calls: list = []
        table = {
            "2027-02-17": _rows([(51, "海鷗陽台二人房", 1), (55, "風車陽台四人房", 1)]),
            "2027-02-18": _rows([(55, "風車陽台四人房", 1)]),  # 51 客滿
        }
        with mock.patch.object(mqr, "fetch_free_rooms", _fake_fetch(table, calls)):
            av = ins.check_availability(dict(EV), "auto", 1, 1)
        self.assertTrue(av["all_available"])
        self.assertEqual(set(av["common"]), {"55"})  # 只有 55 兩晚都空
        # htid 21192239 -> 對照表 cpid=2
        self.assertEqual({c for c, _ in calls}, {"2"})

    def test_not_consecutive_overbooking(self):
        table = {
            "2027-02-17": _rows([(51, "海鷗陽台二人房", 1)]),
            "2027-02-18": _rows([(55, "風車陽台四人房", 1)]),  # 不同房, 不連續
        }
        with mock.patch.object(mqr, "fetch_free_rooms", _fake_fetch(table)):
            av = ins.check_availability(dict(EV), "auto", 1, 1)
        self.assertFalse(av["all_available"])

    def test_explicit_cpid_wins(self):
        calls: list = []
        table = {"2027-02-17": _rows([(51, "海鷗陽台二人房", 1)]),
                 "2027-02-18": _rows([(51, "海鷗陽台二人房", 1)])}
        with mock.patch.object(mqr, "fetch_free_rooms", _fake_fetch(table, calls)):
            av = ins.check_availability(dict(EV), "7", 1, 1)
        self.assertTrue(av["all_available"])
        self.assertEqual({c for c, _ in calls}, {"7"})

    def test_unknown_htid_fallback_property_match(self):
        calls: list = []
        ev = dict(EV, htid="99999999")
        table = {"2027-02-17": _rows([(51, "海鷗陽台二人房", 1)]),
                 "2027-02-18": _rows([(51, "海鷗陽台二人房", 1)])}
        # 候选清单里的 cpid=1 查得到且 CPName=藍海天晴 命中; cpid=2 查無資料
        def _fetch(pdtypeid=1, inner=1, cpid="1", dtstart=None, *, token="", **kw):
            calls.append((cpid, dtstart))
            if cpid == "1" and dtstart in table:
                return table[dtstart]
            raise mqr.FreeRoomError("無資料")
        with mock.patch.object(mqr, "fetch_free_rooms", _fetch):
            av = ins.check_availability(ev, "auto", 1, 1)
        self.assertTrue(av["all_available"])
        # 有探測過其他候選 (MGR_CPIDS 預設 1,2,105)
        self.assertGreater(len(calls), 1)


class TestLoadEvent(unittest.TestCase):
    def test_from_file(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
            json.dump(EV, f, ensure_ascii=False)
            path = f.name
        args = mock.Mock(event=None, event_file=path)
        ev = ins.load_event(args)
        self.assertEqual(ev["confirmation_number"], "2625677105")
        os.unlink(path)

    def test_bad_json(self):
        args = mock.Mock(event="{not json", event_file=None)
        with mock.patch.object(sys, "stdin", mock.Mock(isatty=lambda: True)):
            with self.assertRaises(SystemExit):
                ins.load_event(args)

    def test_empty_input(self):
        args = mock.Mock(event=None, event_file=None)
        with mock.patch.object(sys, "stdin", mock.Mock(isatty=lambda: True)):
            with self.assertRaises(SystemExit):
                ins.load_event(args)


class TestOutput(unittest.TestCase):
    def _capture(self, fn, ev, av, **kw):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            fn(ev, av, **kw)
        return buf.getvalue()

    def test_newbooking_prints_keyword(self):
        av = {"cpid": "2", "nights_detail": [{"date": "2027-02-17", "rooms": 2, "available": 2}],
              "common": {"51": ("藍海天晴 海鷗陽台二人房 (PDID=51)", 1)}}
        with mock.patch("mgr_demand_insert.main", return_value=0) as m:
            out = self._capture(ins.mgr_insert_newbooking, EV, av)
        self.assertIn("串接到系統預定", out)
        self.assertIn("2625677105", out)
        argv = m.call_args[0][0]
        self.assertEqual(argv[argv.index("--cpid") + 1], "2")
        self.assertEqual(argv[argv.index("--pdid") + 1], "51")
        self.assertEqual(argv[argv.index("--date") + 1], "2027-02-17")
        self.assertEqual(argv[argv.index("--nights") + 1], "2")
        self.assertEqual(argv[argv.index("--name") + 1], "建聖 陳")
        self.assertIn("Expedia", argv)

    def test_newbooking_cpid_fallback_htid_map(self):
        """av 無 cpid 時退回 HTID_CPIDS 的 htid 對照表。"""
        av = {"nights_detail": [], "common": {"53": ("藍海天晴 雲雀陽台二人房 (PDID=53)", 2)}}
        with mock.patch("mgr_demand_insert.main", return_value=0) as m:
            self._capture(ins.mgr_insert_newbooking, EV, av)
        argv = m.call_args[0][0]
        self.assertEqual(argv[argv.index("--cpid") + 1], "2")  # 21192239 -> 2

    def test_newbooking_picks_best_room(self):
        """多間候選時挑每晚可訂數最多者。"""
        av = {"cpid": "2", "nights_detail": [],
              "common": {"51": ("A", 1), "53": ("B", 3), "55": ("C", 3)}}
        with mock.patch("mgr_demand_insert.main", return_value=0) as m:
            self._capture(ins.mgr_insert_newbooking, EV, av)
        argv = m.call_args[0][0]
        self.assertEqual(argv[argv.index("--pdid") + 1], "53")  # 同量 3 以 PDID 遞增取先

    def test_newbooking_tel_fallback(self):
        """事件無電話時用 EPC{確認號} 補上 (server 要求非空)。"""
        av = {"cpid": "2", "nights_detail": [], "common": {"51": ("A", 1)}}
        with mock.patch("mgr_demand_insert.main", return_value=0) as m:
            self._capture(ins.mgr_insert_newbooking, EV, av)
        argv = m.call_args[0][0]
        self.assertEqual(argv[argv.index("--tel") + 1], "EPC2625677105")

    def test_newbooking_tel_from_event(self):
        """事件有 tel 時直接用。"""
        ev = dict(EV, tel="0922111333")
        av = {"cpid": "2", "nights_detail": [], "common": {"51": ("A", 1)}}
        with mock.patch("mgr_demand_insert.main", return_value=0) as m:
            self._capture(ins.mgr_insert_newbooking, ev, av)
        argv = m.call_args[0][0]
        self.assertEqual(argv[argv.index("--tel") + 1], "0922111333")

    def test_newbooking_dry_run_passthrough(self):
        av = {"cpid": "2", "nights_detail": [], "common": {"51": ("A", 1)}}
        with mock.patch("mgr_demand_insert.main", return_value=0) as m:
            out = self._capture(ins.mgr_insert_newbooking, EV, av, dry_run=True)
        argv = m.call_args[0][0]
        self.assertIn("--dry-run", argv)
        self.assertIn("dry-run", out)

    def test_newbooking_no_cpid_returns_2(self):
        ev = dict(EV, htid="99999999")  # 不在對照表
        av = {"nights_detail": [], "common": {"51": ("A", 1)}}
        buf = io.StringIO()
        with mock.patch("sys.stderr", buf):
            rc = ins.mgr_insert_newbooking(ev, av)
        self.assertEqual(rc, 2)

    def test_newbooking_empty_common_returns_2(self):
        av = {"cpid": "2", "nights_detail": [], "common": {}}
        buf = io.StringIO()
        with mock.patch("sys.stderr", buf):
            rc = ins.mgr_insert_newbooking(EV, av)
        self.assertEqual(rc, 2)

    def test_newbooking_failure_rc_propagates(self):
        av = {"cpid": "2", "nights_detail": [], "common": {"51": ("A", 1)}}
        buf = io.StringIO()
        with mock.patch("mgr_demand_insert.main", return_value=2), mock.patch("sys.stderr", buf):
            rc = ins.mgr_insert_newbooking(EV, av)
        self.assertEqual(rc, 2)

    def test_overbooking_prints_keyword(self):
        av = {"nights_detail": [
                {"date": "2027-02-17", "rooms": 2, "available": 2},
                {"date": "2027-02-18", "rooms": 2, "available": 0}],
              "common": {}}
        out = self._capture(ins.mgr_insert_overbooking, EV, av)
        self.assertIn("系統已經沒有空房, 超賣, 需要人工處理", out)
        self.assertIn("客滿", out)

    def test_overbooking_reason_no_common_room(self):
        av = {"nights_detail": [
                {"date": "2027-02-17", "rooms": 2, "available": 1},
                {"date": "2027-02-18", "rooms": 2, "available": 1}],
              "common": {}}
        out = self._capture(ins.mgr_insert_overbooking, EV, av)
        self.assertIn("交集為空", out)


class TestHtidMapping(unittest.TestCase):
    def test_known_htids(self):
        self.assertEqual(ins.HTID_CPIDS.get("21192239"), "2")   # 藍海天晴
        self.assertEqual(ins.HTID_CPIDS.get("21192356"), "1")   # 藍海風晴
        self.assertEqual(ins.HTID_CPIDS.get("35574540"), "105")  # 飛樂米星空號


@unittest.skipUnless(os.environ.get("MGR_TOKEN"), "MGR_TOKEN 未設定, 跳過實際查詢測試")
class TestLiveQuery(unittest.TestCase):
    """實際打 mgr125 (需 MGR_TOKEN); 驗證 htid 對照表在真實資料上成立。"""

    def test_live_blue_sky(self):
        rows = mqr.fetch_free_rooms(cpid="2", dtstart="2027-02-17", token=mqr.DEFAULT_TOKEN)
        cps = {r.get("CPName") for r in rows}
        self.assertIn("藍海天晴", cps)


if __name__ == "__main__":
    unittest.main(verbosity=2)