# -*- coding: utf-8 -*-
r"""tests/test_cancel_expedia_booking.py - cancel_expedia_booking_to_mgr_system.py 的測試。

純離線 (mock 空房查詢, 不打網路):
  .venv\Scripts\python.exe -m unittest discover -s tests -v
"""
from __future__ import annotations

import contextlib
import io
import sys
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))

import mgr_query_room_state as mqr  # noqa: E402
import cancel_expedia_booking_to_mgr_system as cb  # noqa: E402

EV = {
    "event": "cancellation", "source": "epc-watcher",
    "htid": "21192239", "property": "藍海天晴",
    "confirmation_number": "2625677105", "guest": "建聖 陳",
    "checkin": "2027-02-17", "checkout": "2027-02-19",
    "room": "Standard Double Room",
}


def _rows(nowpd: int = 1, pd: int = 1, cpname: str = "藍海天晴") -> list[dict]:
    return [
        {"CPID": 2, "CPName": cpname, "PDID": 51, "PDName": "海鷗陽台二人房",
         "Date": "", "PdCount": pd, "NowPdCount": nowpd, "NowQueueCount": 0},
    ]


def _capture(fn, *a, **kw) -> str:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        fn(*a, **kw)
    return buf.getvalue()


class TestCheckCancelState(unittest.TestCase):
    def test_all_free(self):
        with mock.patch.object(mqr, "fetch_free_rooms", return_value=_rows(nowpd=1)):
            state = cb.check_cancel_state(EV, "auto", 1, 1)
        self.assertTrue(state["all_free"])
        self.assertFalse(state["any_occupied"])
        self.assertEqual(state["cpid"], "2")  # htid 21192239 -> 2
        self.assertEqual(len(state["nights_detail"]), 2)

    def test_occupied(self):
        with mock.patch.object(mqr, "fetch_free_rooms", return_value=_rows(nowpd=0)):
            state = cb.check_cancel_state(EV, "auto", 1, 1)
        self.assertTrue(state["any_occupied"])
        self.assertFalse(state["all_free"])

    def test_partial_nights(self):
        """第一夜空、第二夜被佔 -> any_occupied 且非 all_free。"""
        with mock.patch.object(mqr, "fetch_free_rooms",
                               side_effect=[_rows(nowpd=1), _rows(nowpd=0)]):
            state = cb.check_cancel_state(EV, "auto", 1, 1)
        self.assertTrue(state["any_occupied"])
        self.assertFalse(state["all_free"])

    def test_date_filter(self):
        """fetch 回傳 7 天資料時只算指定夜, 不混入其他日期。"""
        rows = []
        for d in ("2027-02-17", "2027-02-18"):
            for pdid in (51, 52):
                rows.append({"CPID": 2, "CPName": "藍海天晴", "PDID": pdid,
                             "PDName": f"房{pdid}二人房", "Date": f"{d}T00:00:00",
                             "PdCount": 1, "NowPdCount": 0, "NowQueueCount": 0})
        with mock.patch.object(mqr, "fetch_free_rooms", return_value=rows):
            state = cb.check_cancel_state(EV, "auto", 1, 1)
        # 每晚只有 2 種房型 (不是 7 天 x 2 = 14)
        self.assertTrue(all(n["rooms"] == 2 for n in state["nights_detail"]))
        self.assertTrue(state["any_occupied"])

    def test_missing_dates(self):
        ev = dict(EV, checkout="")
        with self.assertRaises(SystemExit):
            cb.check_cancel_state(ev, "auto", 1, 1)


class TestFunctions(unittest.TestCase):
    def test_cancel_booking_prints_keyword(self):
        state = {"nights_detail": [{"date": "2027-02-17", "rooms": 1, "occupied": 1, "free": 0}],
                 "any_occupied": True, "all_free": False}
        out = _capture(cb.mgr_cancel_booking_in_mgr_system, EV, state)
        self.assertIn("串接到系統取消處理", out)
        self.assertIn("2625677105", out)

    def test_already_free_prints_keyword(self):
        state = {"nights_detail": [{"date": "2027-02-17", "rooms": 1, "occupied": 0, "free": 1}],
                 "any_occupied": False, "all_free": True}
        out = _capture(cb.mgr_cancel_already_free_in_mgr_system, EV, state)
        self.assertIn("在系統中,房間已經釋出", out)


class TestMain(unittest.TestCase):
    def test_main_all_free_path(self):
        with mock.patch.object(mqr, "fetch_free_rooms", return_value=_rows(nowpd=1)):
            out = _capture(cb.main, ["--event", __import__("json").dumps(EV)])
        self.assertIn("在系統中,房間已經釋出", out)

    def test_main_occupied_path(self):
        with mock.patch.object(mqr, "fetch_free_rooms", return_value=_rows(nowpd=0)):
            out = _capture(cb.main, ["--event", __import__("json").dumps(EV)])
        self.assertIn("串接到系統取消處理", out)


if __name__ == "__main__":
    unittest.main()
