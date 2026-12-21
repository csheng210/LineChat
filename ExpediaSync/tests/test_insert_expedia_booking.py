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

    def test_room_keyword_double_maps_two_person(self):
        # EPC 英文名比不到中文 PDName -> double 關鍵字對應 mgr 二人房
        out = ins._scope_rows(self.ROWS, {"property": "藍海天晴", "room": "Standard Double Room"}, 1)
        self.assertEqual({r["PDID"] for r in out}, {51})

    def test_room_keyword_quad_maps_four_person(self):
        out = ins._scope_rows(self.ROWS, {"property": "藍海天晴", "room": "豪華四人房, 多張床, 非吸煙房, 部分海景"}, 1)
        self.assertEqual({r["PDID"] for r in out}, {55})

    def test_room_no_keyword_falls_back_all(self):
        # 無关键字 (suite) -> 退回民宿全部房型 (原行為)
        out = ins._scope_rows(self.ROWS, {"property": "藍海天晴", "room": "Suite"}, 1)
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
        # EV room="Standard Double Room" -> double 關鍵字 -> 只以二人房 (51) 為候選;
        # 51 第二夜客滿 -> 無連續空房 -> 超賣人工處理 (不再退回誤接風車四人房)
        self.assertFalse(av["all_available"])
        # htid 21192239 -> 對照表 cpid=2
        self.assertEqual({c for c, _ in calls}, {"2"})

    def test_window_rows_date_filtered(self):
        # fetch 回傳 7 天窗口時, 各夜只計該日期的列 (不混入其他夜)
        ev2 = dict(EV, room="Suite", checkin="2027-02-17", checkout="2027-02-19")
        win = []
        for d in ("2027-02-17", "2027-02-18", "2027-02-19"):
            for pdid, nm in ((51, "海鷗陽台二人房"), (55, "風車陽台四人房")):
                win.append({"CPID": 2, "CPName": "藍海天晴", "PDID": pdid, "PDName": nm,
                            "Date": f"{d}T00:00:00", "PdCount": 1,
                            "NowPdCount": 0 if (pdid == 51 and d == "2027-02-18") else 1,
                            "NowQueueCount": 0})
        with mock.patch.object(mqr, "fetch_free_rooms", return_value=win):
            av = ins.check_availability(ev2, "auto", 1, 1)
        self.assertTrue(av["all_available"])
        # 51 在 02-18 客滿 -> 連續空房只剩 55 (若未筛日期會混入 02-19 的空房)
        self.assertEqual(set(av["common"]), {"55"})

    def test_keyword_scope_picks_consecutive_room(self):
        table = {
            "2027-02-17": _rows([(51, "海鷗陽台二人房", 1), (55, "風車陽台四人房", 1)]),
            "2027-02-18": _rows([(51, "海鷗陽台二人房", 1), (55, "風車陽台四人房", 1)]),
        }
        with mock.patch.object(mqr, "fetch_free_rooms", _fake_fetch(table)):
            av = ins.check_availability(dict(EV), "auto", 1, 1)
        self.assertTrue(av["all_available"])
        # Standard Double Room -> double 關鍵字 -> 只有二人房 (51) 為候選
        self.assertEqual(set(av["common"]), {"51"})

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


class TestAlertEmission(unittest.TestCase):
    """manual_action_required 告警 (events-epc-alert) 發送測試。"""

    def test_build_alert_payload_fields(self):
        pl = ins._build_alert_payload(EV, "overbooking", ["原因 X"])
        self.assertEqual(pl["event"], "manual_action_required")
        self.assertEqual(pl["kind"], "overbooking")
        self.assertEqual(pl["htid"], "21192239")
        self.assertEqual(pl["property"], "藍海天晴")
        self.assertEqual(pl["confirmation_number"], "2625677105")
        self.assertEqual(pl["detail"], ["原因 X"])
        self.assertIn("detected_at", pl)

    def _run_main(self, av, extra_argv=(), newbooking_rc=0):
        with mock.patch.object(ins, "check_availability", return_value=av), \
             mock.patch.object(ins, "mgr_insert_newbooking", return_value=newbooking_rc), \
             mock.patch.object(ins, "emit_manual_alert") as m_emit:
            rc = ins.main(["--event", json.dumps(EV, ensure_ascii=False), *extra_argv])
        return rc, m_emit

    def test_overbooking_path_emits_alert(self):
        av = {"cpid": "2", "all_available": False, "common": {}, "scope_notes": [],
              "nights_detail": [{"date": "2027-02-17", "rooms": 2, "available": 0},
                                {"date": "2027-02-18", "rooms": 2, "available": 1}]}
        rc, m_emit = self._run_main(av)
        self.assertEqual(rc, 0)
        m_emit.assert_called_once()
        self.assertEqual(m_emit.call_args[0][1], "overbooking")
        self.assertTrue(any("原因" in d for d in m_emit.call_args[0][2]))

    def test_room_type_unmatched_kind(self):
        av = {"cpid": "2", "all_available": False, "common": {},
              "scope_notes": ["房型比對: EPC 'X' -> '二人' 關鍵字, mgr 端無對應房型, 轉人工處理"],
              "nights_detail": [{"date": "2027-02-17", "rooms": 0, "available": 0}]}
        rc, m_emit = self._run_main(av)
        self.assertEqual(rc, 0)
        self.assertEqual(m_emit.call_args[0][1], "room_type_unmatched")

    def test_dry_run_no_alert(self):
        av = {"cpid": "2", "all_available": False, "common": {}, "scope_notes": [],
              "nights_detail": [{"date": "2027-02-17", "rooms": 2, "available": 0}]}
        rc, m_emit = self._run_main(av, extra_argv=("--dry-run",))
        self.assertEqual(rc, 0)
        m_emit.assert_not_called()

    def test_insert_failed_alert(self):
        av = {"cpid": "2", "all_available": True, "common": {"51": ("lbl", 1)},
              "scope_notes": [], "nights_detail": [{"date": "2027-02-17", "rooms": 2, "available": 2}]}
        rc, m_emit = self._run_main(av, newbooking_rc=2)
        self.assertEqual(rc, 2)
        self.assertEqual(m_emit.call_args[0][1], "insert_failed")

    def test_newbooking_success_no_alert(self):
        av = {"cpid": "2", "all_available": True, "common": {"51": ("lbl", 1)},
              "scope_notes": [], "nights_detail": [{"date": "2027-02-17", "rooms": 2, "available": 2}]}
        rc, m_emit = self._run_main(av, newbooking_rc=0)
        self.assertEqual(rc, 0)
        m_emit.assert_not_called()

    def test_emit_manual_alert_swallows_errors(self):
        # Kafka 不可用時只警告, 不拋例外 (best-effort)
        fake_kafka = mock.MagicMock()
        fake_kafka.KafkaProducer.side_effect = RuntimeError("no kafka")
        with mock.patch.dict(sys.modules, {"kafka": fake_kafka}):
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                ins.emit_manual_alert(EV, "overbooking")
        self.assertIn("告警發送失敗", err.getvalue())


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


FEILEMI_ROWS = [
    {"CPID": 105, "CPName": "飛樂米星空號", "PDID": 803, "PDName": "愛爾蘭海双人房"},
    {"CPID": 105, "CPName": "飛樂米星空號", "PDID": 805, "PDName": "愛琴海四人房"},
    {"CPID": 105, "CPName": "飛樂米星空號", "PDID": 809, "PDName": "印度洋双人房"},   # 保留房
    {"CPID": 105, "CPName": "飛樂米星空號", "PDID": 810, "PDName": "北冰洋四人房"},   # 保留房
    {"CPID": 105, "CPName": "飛樂米星空號", "PDID": 811, "PDName": "天空藍双人房"},   # 保留房
]


class TestRoomTypeKeyword(unittest.TestCase):
    def test_detect(self):
        self.assertEqual(ins._room_type_keyword("Standard Double Room"), "二人")
        self.assertEqual(ins._room_type_keyword("豪華双人房, 1 張特大双人床, 非吸煙房, 部分海景"), "二人")
        self.assertEqual(ins._room_type_keyword("豪華四人房, 多張床, 非吸煙房, 部分海景"), "四人")
        self.assertEqual(ins._room_type_keyword("Quad Room"), "四人")
        self.assertIsNone(ins._room_type_keyword("湯姆猴套房"))
        self.assertIsNone(ins._room_type_keyword(""))

    def test_canon_variants(self):
        # mgr/EPC 實測有 雙(96D9)/双(53CC) 混用 -> canon 統一後比對
        shuang_t = chr(0x96D9)
        shuang_s = chr(0x53CC)
        self.assertEqual(ins._room_type_keyword("豪華" + shuang_t + "人房, 1 張特大床"), "二人")
        self.assertTrue(ins._pd_matches_type("愛爾蘭海" + shuang_t + "人房", "二人"))
        self.assertTrue(ins._pd_matches_type("太平洋" + shuang_s + "人房", "二人"))

    def test_pd_matches(self):
        self.assertTrue(ins._pd_matches_type("愛爾蘭海双人房", "二人"))
        self.assertTrue(ins._pd_matches_type("北冰洋四人房", "四人"))
        self.assertTrue(ins._pd_matches_type("太平洋二人房", "二人"))
        self.assertFalse(ins._pd_matches_type("愛琴海四人房", "二人"))


class TestFeilemiScope(unittest.TestCase):
    def test_reserved_excluded(self):
        out = ins._scope_rows(FEILEMI_ROWS, {"property": "飛樂米"}, 0, "105")
        self.assertEqual({r["PDID"] for r in out}, {803, 805})

    def test_reserved_not_excluded_other_cpid(self):
        out = ins._scope_rows(FEILEMI_ROWS, {"property": "飛樂米"}, 0, "2")
        self.assertEqual(len(out), 5)

    def test_double_keyword_excludes_reserved(self):
        out = ins._scope_rows(FEILEMI_ROWS, {"property": "飛樂米", "room": "Standard Double Room"}, 1, "105")
        self.assertEqual({r["PDID"] for r in out}, {803})

    def test_quad_keyword_excludes_reserved(self):
        out = ins._scope_rows(FEILEMI_ROWS, {"property": "飛樂米", "room": "豪華四人房, 多張床, 非吸煙房, 部分海景"}, 1, "105")
        self.assertEqual({r["PDID"] for r in out}, {805})

    def test_keyword_no_candidate_empty_and_note(self):
        note: list = []
        rows = [r for r in FEILEMI_ROWS if r["PDID"] in (803, 809)]  # 只有二人房 (含保留)
        out = ins._scope_rows(rows, {"property": "飛樂米", "room": "Quad Room"}, 1, "105", note)
        self.assertEqual(out, [])
        self.assertTrue(any("人工處理" in n for n in note))

    def test_no_keyword_falls_back_all(self):
        out = ins._scope_rows(FEILEMI_ROWS, {"property": "飛樂米", "room": "Suite"}, 1, "105")
        self.assertEqual({r["PDID"] for r in out}, {803, 805})  # 保留房已排除


if __name__ == "__main__":
    unittest.main(verbosity=2)