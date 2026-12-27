"""test_room_booking_agent.py -- 線上訂房 State Machine agent 的單元測試 (離線, 不打 LLM).

執行(在 LineChatAPI 目錄下):
  python -m unittest uPenghu_mgr.Tests.test_room_booking_agent -v
"""
from __future__ import annotations

import datetime as _dt
import unittest
from unittest import mock

from ..agents import room_booking_agent as rba


def _complete_state(**over):
    base = {
        "guest_name": "陳建聖", "guest_phone": "0912345678",
        "rooms": [{"date": "2027-05-01", "room_names": ["海鷗陽台雙人房"]}],
        "last_customer_says": "確認",
    }
    base.update(over)
    return base


class TestValidPhone(unittest.TestCase):
    def test_ok(self):
        self.assertTrue(rba.valid_phone("0912345678"))
        self.assertTrue(rba.valid_phone("091234567"))     # 9 碼
        self.assertTrue(rba.valid_phone(" 0912345678 "))  # 空白容忍

    def test_bad(self):
        self.assertFalse(rba.valid_phone("0912345"))      # 太短
        self.assertFalse(rba.valid_phone("0912345678901"))  # 太長
        self.assertFalse(rba.valid_phone("0812345678"))   # 非 09
        self.assertFalse(rba.valid_phone(""))
        self.assertFalse(rba.valid_phone(None))


class TestCheckCompleteness(unittest.TestCase):
    def test_complete(self):
        ok, missing = rba.check_completeness(_complete_state())
        self.assertTrue(ok)
        self.assertEqual(missing, [])

    def test_missing_name_phone_rooms(self):
        ok, missing = rba.check_completeness(_complete_state(
            guest_name="", guest_phone="0912345", rooms=[]))
        self.assertFalse(ok)
        self.assertIn("旅客大名", missing)
        self.assertTrue(any("手機" in m for m in missing))
        self.assertTrue(any("房間" in m or "日期" in m for m in missing))

    def test_span_within_7_days_ok(self):
        rooms = [{"date": f"2027-05-0{d}", "room_names": ["雙人房"]} for d in range(1, 8)]
        ok, missing = rba.check_completeness(_complete_state(rooms=rooms))
        self.assertTrue(ok, missing)

    def test_span_over_7_days_missing(self):
        rooms = [{"date": "2027-05-01", "room_names": ["A"]},
                 {"date": "2027-05-08", "room_names": ["B"]}]
        ok, missing = rba.check_completeness(_complete_state(rooms=rooms))
        self.assertFalse(ok)
        self.assertTrue(any("7 天" in m for m in missing), missing)

    def test_room_without_name(self):
        rooms = [{"date": "2027-05-01", "room_names": []}]
        ok, missing = rba.check_completeness(_complete_state(rooms=rooms))
        self.assertFalse(ok)


class TestIsConfirmed(unittest.TestCase):
    def test_marker_plus_affirmative(self):
        conv = "..." + rba.CONFIRM_MARKER + "\n請確認您的訂購資訊"
        self.assertTrue(rba.is_confirmed(conv, "確認"))
        self.assertTrue(rba.is_confirmed(conv, "好, 訂吧"))
        self.assertTrue(rba.is_confirmed(conv, "OK"))

    def test_no_marker(self):
        self.assertFalse(rba.is_confirmed("一般對話", "確認"))

    def test_negative_overrides(self):
        conv = rba.CONFIRM_MARKER + "\n請確認"
        self.assertFalse(rba.is_confirmed(conv, "改成 5/2 好嗎"))
        self.assertFalse(rba.is_confirmed(conv, "先不用, 我再想想"))

    def test_empty_last_says(self):
        self.assertFalse(rba.is_confirmed(rba.CONFIRM_MARKER, ""))


class TestRuleExtract(unittest.TestCase):
    def test_phone_and_dates(self):
        today = _dt.date(2026, 12, 27)
        text = "旅客大名: 陳建聖, 手機 0912345678, 明年5/1 海鷗陽台雙人房"
        data = rba._rule_extract(text, today)
        self.assertEqual(data["guest_phone"], "0912345678")
        self.assertEqual(data["guest_name"], "陳建聖")
        # 完整日期(無年 5/1)以今天換算 -> 2027-05-01
        self.assertIn("2027-05-01", [r["date"] for r in data["rooms"]])

    def test_full_date_parsed(self):
        today = _dt.date(2026, 12, 27)
        data = rba._rule_extract("2027-05-01 到 2027-05-03", today)
        self.assertEqual([r["date"] for r in data["rooms"]],
                         ["2027-05-01", "2027-05-03"])


class TestNodesAndGraph(unittest.TestCase):
    def _run_with(self, extracted: dict, conversation: str = "對話") -> str:
        with mock.patch.object(rba, "_extract", return_value=extracted):
            return rba.run(conversation)

    def test_book_when_complete_and_confirmed(self):
        out = self._run_with({
            "guest_name": "陳建聖", "guest_phone": "0912345678",
            "rooms": [{"date": "2027-05-01", "room_names": ["海鷗陽台雙人房"]}],
            "last_customer_says": "確認",
        }, conversation=rba.CONFIRM_MARKER + "\n請確認您的訂購資訊\n\n客人: 確認")
        self.assertIn("訂位成功", out)
        self.assertIn("陳建聖", out)

    def test_confirm_when_complete_not_confirmed(self):
        out = self._run_with({
            "guest_name": "陳建聖", "guest_phone": "0912345678",
            "rooms": [{"date": "2027-05-01", "room_names": ["海鷗陽台雙人房"]}],
            "last_customer_says": "好",
        }, conversation="沒有確認摘要的對話")
        self.assertTrue(out.startswith(rba.CONFIRM_MARKER), out[:40])
        self.assertIn("海鷗陽台雙人房", out)

    def test_missing_when_incomplete(self):
        out = self._run_with({
            "guest_name": "", "guest_phone": "0912345",
            "rooms": [], "last_customer_says": "",
        })
        self.assertIn("還缺", out)
        self.assertIn("旅客大名", out)

    def test_rooms_merged_by_date(self):
        with mock.patch.object(rba, "_extract", return_value={
                "guest_name": "王小明", "guest_phone": "0912345678",
                "rooms": [{"date": "2027-05-01", "room_names": ["A"]},
                          {"date": "2027-05-01", "room_names": ["A", "B"]}],
                "last_customer_says": ""}):
            state = {"conversation": "x"}
            rba.node_extract(state)
        self.assertEqual(len(state["rooms"]), 1)
        self.assertEqual(state["rooms"][0]["room_names"], ["A", "B"])

    def test_run_force_fallback_no_llm(self):
        # force_fallback: 規則式抽欄位(無 LLM), 缺房間 -> 狀態1
        out = rba.run("大名: 陳建聖 手機 0912345678", force_fallback=True)
        self.assertIn("還缺", out)


if __name__ == "__main__":
    unittest.main()


class TestNarrowToLatestRequest(unittest.TestCase):
    """多筆歷史訂單時, 只保留最新一次訂房請求的日期簇。"""

    _ROOMS = [
        {"date": "2027-05-01", "room_names": ["馬公海景四人房"]},
        {"date": "2027-05-02", "room_names": ["馬公海景四人房"]},
        {"date": "2027-05-14", "room_names": ["望安海景二人房"]},
        {"date": "2027-06-01", "room_names": ["七美海景四人房"]},
        {"date": "2027-06-02", "room_names": ["七美海景四人房"]},
    ]

    def test_picks_cluster_with_mentioned_date(self):
        today = _dt.date(2026, 12, 27)
        got = rba._narrow_to_latest_request(
            self._ROOMS, "6/1，6/2 這兩晚的七美海景四人房", "", today)
        self.assertEqual([r["date"] for r in got], ["2027-06-01", "2027-06-02"])

    def test_keeps_all_when_last_says_has_no_date(self):
        today = _dt.date(2026, 12, 27)
        got = rba._narrow_to_latest_request(self._ROOMS, "確認, 没问题", "", today)
        self.assertEqual(got, self._ROOMS)

    def test_keeps_all_when_mentioned_date_not_matched(self):
        today = _dt.date(2026, 12, 27)
        got = rba._narrow_to_latest_request(self._ROOMS, "7/15 可以嗎?", "", today)
        self.assertEqual(got, self._ROOMS)

    def test_single_room_untouched(self):
        today = _dt.date(2026, 12, 27)
        rooms = [{"date": "2027-06-01", "room_names": ["七美海景四人房"]}]
        got = rba._narrow_to_latest_request(rooms, "6/1 入住", "", today)
        self.assertEqual(got, rooms)


    def test_fallback_scan_conversation_when_last_says_no_date(self):
        """最後一句是純確認時, 從對話尾端找含日期的列(訂單確認摘要)。"""
        today = _dt.date(2026, 12, 27)
        conv = ("陳建聖b: 我要訂 5/1 馬公海景四人房\n"
                "民宿: 訂單確認 旅客 陳建聖\n"
                "  2027/6/1  七美海景四人房\n"
                "  2027/6/2  七美海景四人房\n"
                "陳建聖b: 確定")
        got = rba._narrow_to_latest_request(self._ROOMS, "確定", conv, today)
        self.assertEqual([r["date"] for r in got], ["2027-06-01", "2027-06-02"])


class TestConfirmMarkerTolerance(unittest.TestCase):
    """【訂單確認】標記被改寫成無圍欄『訂單確認』時, 確認性判定仍成立。"""

    def test_plain_marker_accepted(self):
        conv = "民宿: ## 訂單確認\n旅客: 陳建聖\n2027/6/1 七美海景四人房\n陳建聖b: 確定"
        self.assertTrue(rba.is_confirmed(conv, "確定"))

    def test_no_marker_rejected(self):
        conv = "民宿: 整理如下\n陳建聖b: 確定"
        self.assertFalse(rba.is_confirmed(conv, "確定"))


class TestMissingReplyAndRunDetail(unittest.TestCase):
    """狀態1 簡化輸出(已填+還缺) + run_detail 的 state/order。"""

    def test_missing_lists_known_and_missing(self):
        state = {"guest_name": "陳建聖", "guest_phone": "",
                 "rooms": [{"date": "2027-06-01", "room_names": ["七美海景四人房"]}],
                 "missing": ["手機號碼(09 開頭、共 8~10 碼)"]}
        out = rba.node_missing(state)
        self.assertIn("已提供的訂房資訊", out["reply"])
        self.assertIn("旅客: 陳建聖", out["reply"])
        self.assertIn("2027-06-01  七美海景四人房", out["reply"])
        self.assertIn("還缺以下資訊", out["reply"])
        self.assertIn("手機號碼", out["reply"])

    def test_missing_without_known(self):
        out = rba.node_missing({"missing": ["旅客大名"]})
        self.assertIn("目前尚無可辨識的訂房資訊", out["reply"])

    def test_run_detail_missing(self):
        with mock.patch.object(rba, "_llm_extract", return_value={
                "guest_name": "", "guest_phone": "", "rooms": [],
                "last_customer_says": "我要訂房"}):
            d = rba.run_detail("我要訂房")
        self.assertEqual(d["state"], "missing")
        self.assertIn("還缺以下資訊", d["report"])

    def test_run_detail_confirm(self):
        with mock.patch.object(rba, "_llm_extract", return_value={
                "guest_name": "陳建聖", "guest_phone": "0912345678",
                "rooms": [{"date": "2027-06-01", "room_names": ["七美海景四人房"]}],
                "last_customer_says": "我要訂房 6/1"}):
            d = rba.run_detail("我要訂房 6/1")
        self.assertEqual(d["state"], "confirm")
        self.assertIn("訂單確認", d["report"])
        self.assertEqual(d["order"]["guest_name"], "陳建聖")
        self.assertEqual(d["order"]["rooms"][0]["date"], "2027-06-01")

    def test_run_detail_book(self):
        conv = "民宿: 【訂單確認】 旅客 陳建聖\n客人: 確認"
        with mock.patch.object(rba, "_llm_extract", return_value={
                "guest_name": "陳建聖", "guest_phone": "0912345678",
                "rooms": [{"date": "2027-06-01", "room_names": ["七美海景四人房"]}],
                "last_customer_says": "確認"}):
            d = rba.run_detail("確認", chat_text=conv)
        self.assertEqual(d["state"], "book")
        self.assertIn("訂位成功", d["report"])

    def test_run_compat_returns_text(self):
        with mock.patch.object(rba, "_llm_extract", return_value={
                "guest_name": "", "guest_phone": "", "rooms": [],
                "last_customer_says": ""}):
            self.assertIsInstance(rba.run("我要訂房"), str)


class TestDeferState(unittest.TestCase):
    """狀態4: 訂房資訊完整但客人「我在想想」/先取消 -> 緩打不下訂。"""

    def test_is_deferring(self):
        self.assertTrue(rba.is_deferring("線上訂房, 先取消, 我在想想"))
        self.assertTrue(rba.is_deferring("我在想想"))
        self.assertFalse(rba.is_deferring("確認"))
        self.assertFalse(rba.is_deferring("請問有什麼問題"))  # 提問不是延後

    def test_route_defer(self):
        state = {"complete": True, "confirmed": False, "deferring": True}
        self.assertEqual(rba.route_after_extract(state), "defer")

    def test_route_confirm_when_not_deferring(self):
        state = {"complete": True, "confirmed": False, "deferring": False}
        self.assertEqual(rba.route_after_extract(state), "confirm")

    def test_run_detail_defer(self):
        with mock.patch.object(rba, "_llm_extract", return_value={
                "guest_name": "陳建聖", "guest_phone": "0912345678",
                "rooms": [{"date": "2027-06-01", "room_names": ["七美海景四人房"]}],
                "last_customer_says": "線上訂房, 先取消, 我在想想"}):
            d = rba.run_detail("線上訂房, 先取消, 我在想想")
        self.assertEqual(d["state"], "defer")
        self.assertIn("我先不安排訂購", d["report"])
        self.assertIn("等你確認再跟我們說囉", d["report"])
