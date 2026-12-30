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


# 空房前置檢查通過的 mock 結果(check_booking_availability 預設值)
_VAC_OK = {"checked": True, "ok": True, "error": "", "unavailable": [],
           "unknown": [], "suggestions": [], "prices": []}

# 優惠未套用(apply_promotions 預設 mock 結果)
_PROMO_OFF = {"applied": False, "base_total": 0, "discount_total": 0,
              "final_total": 0, "details": [], "note": "", "error": ""}

# line_demand_insert 全部建單成功的 mock 結果(狀態3 用)
_DEMAND_BOOKED = {"ok": True, "dry_run": False, "error": "",
                  "demands": [{"cpid": "2", "cpname": "藍海天晴", "dmid": "123",
                               "url": "http://mgr125/demand/item/123", "status": "booked",
                               "rooms": [], "adults": 2, "error": ""}]}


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
        with mock.patch.object(rba, "call_line_demand_insert",
                               return_value=_DEMAND_BOOKED):
            out = self._run_with({
                "guest_name": "陳建聖", "guest_phone": "0912345678",
                "rooms": [{"date": "2027-05-01", "room_names": ["海鷗陽台雙人房"]}],
                "last_customer_says": "確認",
            }, conversation=rba.CONFIRM_MARKER + "\n請確認您的訂購資訊\n\n客人: 確認")
        self.assertIn("訂位成功", out)
        self.assertIn("陳建聖", out)

    def test_confirm_when_complete_not_confirmed(self):
        # 空房前置檢查 mock 通過 -> 原本確認摘要流程
        with mock.patch.object(rba, "check_booking_availability",
                               return_value=_VAC_OK):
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
                "last_customer_says": "我要訂房 6/1"}), \
                mock.patch.object(rba, "check_booking_availability",
                                  return_value=_VAC_OK):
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
                "last_customer_says": "確認"}), \
                mock.patch.object(rba, "call_line_demand_insert",
                                  return_value=_DEMAND_BOOKED):
            d = rba.run_detail("確認", chat_text=conv)
        self.assertEqual(d["state"], "book")
        self.assertIn("訂位成功", d["report"])
        self.assertEqual(d["booking"]["demands"][0]["status"], "booked")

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


class TestBookingAvailability(unittest.TestCase):
    """狀態2 前置空房檢查(check_booking_availability) + 無空房回覆。"""

    @staticmethod
    def _mk(cp, pd, date, now, total, price="2480"):
        return {"CPName": cp, "PDName": pd, "Date": date,
                "NowPdCount": now, "PdCount": total, "NowQueueCount": 0,
                "PriceNet": price, "PriceName": "旺季"}

    @classmethod
    def _rows(cls):
        return [
            cls._mk("藍海風晴", "海鷗陽台雙人房", "2027-05-01", 0, 3),
            cls._mk("藍海風晴", "海豚陽台雙人房", "2027-05-01", 2, 3),
            cls._mk("藍海風晴", "馬公海景四人房", "2027-05-01", 1, 2),
            cls._mk("藍海風晴", "海鷗陽台雙人房", "2027-05-02", 3, 3),
            cls._mk("藍海天晴", "海豚陽台雙人房", "2027-05-01", 1, 1),
        ]

    @staticmethod
    def _collect(rows):
        return lambda *a, **kw: (list(rows), [])

    def test_all_available_ok(self):
        rooms = [{"date": "2027-05-01", "room_names": ["海豚陽台雙人房"]}]
        out = rba.check_booking_availability(rooms, collect=self._collect(self._rows()))
        self.assertTrue(out["checked"])
        self.assertTrue(out["ok"])
        self.assertEqual(out["unavailable"], [])

    def test_full_unavailable_with_suggestions(self):
        rooms = [{"date": "2027-05-01", "room_names": ["海鷗陽台雙人房"]}]
        out = rba.check_booking_availability(rooms, collect=self._collect(self._rows()))
        self.assertTrue(out["checked"])
        self.assertFalse(out["ok"])
        self.assertEqual(out["unavailable"][0]["room"], "海鷗陽台雙人房")
        self.assertEqual(out["unavailable"][0]["available"], 0)
        # 建議限同家民宿同日期、可訂、非點名房型
        sug_rooms = {s["room"] for s in out["suggestions"]}
        self.assertEqual(sug_rooms, {"海豚陽台雙人房", "馬公海景四人房"})
        self.assertTrue(all(s["hotel"] == "藍海風晴" for s in out["suggestions"]))

    def test_unknown_room_name(self):
        rooms = [{"date": "2027-05-01", "room_names": ["獨角獸房型"]}]
        out = rba.check_booking_availability(rooms, collect=self._collect(self._rows()))
        self.assertFalse(out["ok"])
        self.assertEqual(out["unknown"], [{"date": "2027-05-01", "room": "獨角獸房型"}])
        self.assertEqual(out["unavailable"], [])

    def test_fuzzy_name_match(self):
        rooms = [{"date": "2027-05-01", "room_names": ["海鷗"]}]
        out = rba.check_booking_availability(rooms, collect=self._collect(self._rows()))
        self.assertFalse(out["ok"])  # 海鷗 模糊匹配到 海鷗陽台雙人房 -> 客滿
        self.assertEqual(out["unavailable"][0]["room"], "海鷗")

    def test_collect_error_fail_open(self):
        rooms = [{"date": "2027-05-01", "room_names": ["海鷗陽台雙人房"]}]
        out = rba.check_booking_availability(
            rooms, collect=lambda *a, **kw: ([], [{"cpid": "1", "error": "401"}]))
        self.assertFalse(out["checked"])
        self.assertTrue(out["ok"])  # fail-open: 查詢失敗不擋確認流程
        self.assertIn("401", out["error"])

    def test_insufficient_rooms(self):
        # 同日期同名點 2 間 -> 可訂 1 間不足
        rooms = [{"date": "2027-05-01", "room_names": ["馬公海景四人房", "馬公海景四人房"]}]
        out = rba.check_booking_availability(rooms, collect=self._collect(self._rows()))
        self.assertFalse(out["ok"])
        self.assertEqual(out["unavailable"][0]["available"], 1)

    def test_node_confirm_unavailable_reply(self):
        check = {"checked": True, "ok": False, "error": "",
                 "unavailable": [{"date": "2027-05-01", "room": "海鷗陽台雙人房",
                                  "available": 0, "limit": 3}],
                 "unknown": [],
                 "suggestions": [{"date": "2027-05-01", "hotel": "藍海風晴",
                                  "room": "海豚陽台雙人房", "available": 2,
                                  "price": "2480"}]}
        with mock.patch.object(rba, "check_booking_availability",
                               return_value=check):
            out = rba.node_confirm(_complete_state())
        reply = out["reply"]
        self.assertNotIn(rba.CONFIRM_MARKER, reply)  # 不帶標記 -> 下一輪不算已確認
        self.assertIn("已被訂走", reply)
        self.assertIn("海鷗陽台雙人房", reply)
        self.assertIn("其他可訂房間建議", reply)
        self.assertIn("海豚陽台雙人房(可訂 2, NT$2,480)", reply)
        self.assertFalse(out["vacancy_ok"])

    def test_node_confirm_fail_open_note(self):
        check = {"checked": False, "ok": True, "error": "HTTP 500",
                 "unavailable": [], "unknown": [], "suggestions": []}
        with mock.patch.object(rba, "check_booking_availability",
                               return_value=check):
            out = rba.node_confirm(_complete_state())
        self.assertTrue(out["reply"].startswith(rba.CONFIRM_MARKER))
        self.assertIn("空房系統暫時查詢異常", out["reply"])
        self.assertTrue(out["vacancy_ok"])

    def test_run_detail_unavailable_state(self):
        check = {"checked": True, "ok": False, "error": "",
                 "unavailable": [{"date": "2027-05-01", "room": "海鷗陽台雙人房",
                                  "available": 0, "limit": 3}],
                 "unknown": [], "suggestions": []}
        with mock.patch.object(rba, "_llm_extract", return_value={
                "guest_name": "陳建聖", "guest_phone": "0912345678",
                "rooms": [{"date": "2027-05-01", "room_names": ["海鷗陽台雙人房"]}],
                "last_customer_says": "我要訂房 5/1"}), \
                mock.patch.object(rba, "check_booking_availability",
                                  return_value=check):
            d = rba.run_detail("我要訂房 5/1")
        self.assertEqual(d["state"], "unavailable")
        self.assertIn("已被訂走", d["report"])
        self.assertEqual(d["vacancy"]["unavailable"][0]["room"], "海鷗陽台雙人房")


class TestConfirmPrices(unittest.TestCase):
    """全部有空 -> 確認摘要/卡片資料附房間價格(空房檢查 prices 欄位)。"""

    @staticmethod
    def _rows():
        return [
            {"CPName": "藍海風晴", "PDName": "海豚陽台雙人房", "Date": "2027-05-01",
             "NowPdCount": 2, "PdCount": 3, "NowQueueCount": 0,
             "PriceNet": "2480", "PriceName": "旺季"},
            {"CPName": "藍海風晴", "PDName": "馬公海景四人房", "Date": "2027-05-01",
             "NowPdCount": 1, "PdCount": 2, "NowQueueCount": 0,
             "PriceNet": "3480", "PriceName": "旺季"},
        ]

    def test_check_returns_prices(self):
        rooms = [{"date": "2027-05-01",
                  "room_names": ["海豚陽台雙人房", "馬公海景四人房"]}]
        out = rba.check_booking_availability(
            rooms, collect=lambda *a, **kw: (self._rows(), []))
        self.assertTrue(out["ok"])
        self.assertEqual(out["prices"], [
            {"date": "2027-05-01", "room": "海豚陽台雙人房",
             "price": "2480", "price_name": "旺季"},
            {"date": "2027-05-01", "room": "馬公海景四人房",
             "price": "3480", "price_name": "旺季"}])

    def test_node_confirm_summary_with_prices(self):
        check = {"checked": True, "ok": True, "error": "", "unavailable": [],
                 "unknown": [], "suggestions": [],
                 "prices": [{"date": "2027-05-01", "room": "海鷗陽台雙人房",
                             "price": "2480", "price_name": "旺季"}]}
        with mock.patch.object(rba, "check_booking_availability",
                               return_value=check), \
                mock.patch.object(rba, "apply_promotions",
                                  return_value=_PROMO_OFF):
            out = rba.node_confirm(_complete_state())
        self.assertIn(rba.CONFIRM_MARKER, out["reply"])
        self.assertIn("海鷗陽台雙人房: NT$2,480", out["reply"])

    def test_run_detail_order_carries_prices(self):
        check = {"checked": True, "ok": True, "error": "", "unavailable": [],
                 "unknown": [], "suggestions": [],
                 "prices": [{"date": "2027-06-01", "room": "七美海景四人房",
                             "price": "2500", "price_name": "旺季"}]}
        with mock.patch.object(rba, "_llm_extract", return_value={
                "guest_name": "陳建聖", "guest_phone": "0912345678",
                "rooms": [{"date": "2027-06-01", "room_names": ["七美海景四人房"]}],
                "last_customer_says": "我要訂房 6/1"}), \
                mock.patch.object(rba, "check_booking_availability",
                                  return_value=check), \
                mock.patch.object(rba, "apply_promotions",
                                  return_value=_PROMO_OFF):
            d = rba.run_detail("我要訂房 6/1")
        self.assertEqual(d["state"], "confirm")
        self.assertIn("NT$2,500", d["report"])
        self.assertEqual(d["order"]["prices"], check["prices"])


class TestTraditionalDisplay(unittest.TestCase):
    """顯示內容簡轉繁 + 價格不帶 /晚(旺季/淡季)。"""

    def test_room_name_shown_traditional(self):
        check = {"checked": True, "ok": True, "error": "", "unavailable": [],
                 "unknown": [], "suggestions": [],
                 "prices": [{"date": "2027-05-01", "room": "海豚陽台双人房",
                             "price": "1700", "price_name": "淡季"}]}
        state = _complete_state(
            rooms=[{"date": "2027-05-01", "room_names": ["海豚陽台双人房"]}])
        with mock.patch.object(rba, "check_booking_availability",
                               return_value=check), \
                mock.patch.object(rba, "apply_promotions",
                                  return_value=_PROMO_OFF):
            out = rba.node_confirm(state)
        self.assertIn("海豚陽台雙人房: NT$1,700", out["reply"])
        self.assertNotIn("海豚陽台双人房", out["reply"])
        self.assertNotIn("/晚", out["reply"])
        self.assertNotIn("淡季", out["reply"])


class TestRoomNameVariants(unittest.TestCase):
    """官網「双人房/雙人房」 vs mgr125「二人房」: 比對前兩側統一寫法。"""

    @staticmethod
    def _mk(cp, pd, date, now, total, price="2480"):
        return {"CPName": cp, "PDName": pd, "Date": date,
                "NowPdCount": now, "PdCount": total, "NowQueueCount": 0,
                "PriceNet": price, "PriceName": "旺季"}

    def test_shuangren_falls_back_to_erren_row(self):
        # 客人說「海豚陽台双人房」, 系統列名「海豚陽台二人房」(可訂 2) -> 匹配成功
        rows = [self._mk("藍海天晴", "海豚陽台二人房", "2027-05-01", 2, 3)]
        rooms = [{"date": "2027-05-01", "room_names": ["海豚陽台双人房"]}]
        out = rba.check_booking_availability(
            rooms, collect=lambda *a, **kw: (rows, []))
        self.assertTrue(out["ok"])
        self.assertEqual(out["prices"][0]["room"], "海豚陽台双人房")  # 保留點名寫法
        self.assertEqual(out["prices"][0]["price"], "2480")

    def test_erren_query_matches_erren_row(self):
        rows = [self._mk("藍海天晴", "海豚陽台二人房", "2027-05-01", 2, 3)]
        rooms = [{"date": "2027-05-01", "room_names": ["海豚陽台二人房"]}]
        out = rba.check_booking_availability(
            rooms, collect=lambda *a, **kw: (rows, []))
        self.assertTrue(out["ok"])

    def test_full_row_still_unavailable_after_variant(self):
        rows = [self._mk("藍海天晴", "海豚陽台二人房", "2027-05-01", 0, 3)]
        rooms = [{"date": "2027-05-01", "room_names": ["海豚陽台双人房"]}]
        out = rba.check_booking_availability(
            rooms, collect=lambda *a, **kw: (rows, []))
        self.assertFalse(out["ok"])
        self.assertEqual(out["unavailable"][0]["room"], "海豚陽台双人房")

    def test_variant_row_excluded_from_suggestions(self):
        # 點名房型客滿 -> 建議不得列出同一房型(变體統一後比對)的其他列
        rows = [self._mk("藍海天晴", "海豚陽台二人房", "2027-05-01", 0, 3),
                self._mk("藍海天晴", "海豚陽台二人房", "2027-05-01", 1, 3),
                self._mk("藍海天晴", "望安海景二人房", "2027-05-01", 1, 2)]
        rooms = [{"date": "2027-05-01", "room_names": ["海豚陽台双人房"]}]
        out = rba.check_booking_availability(
            rooms, collect=lambda *a, **kw: (rows, []))
        self.assertFalse(out["ok"])
        sug_rooms = {s["room"] for s in out["suggestions"]}
        self.assertNotIn("海豚陽台二人房", sug_rooms)
        self.assertIn("望安海景二人房", sug_rooms)

    def test_no_false_merge_one_char_diff(self):
        # 一字之差但不同房型: 海景四人房 vs 海豚陽台二人房 不可互配
        rows = [self._mk("藍海風晴", "馬公海景四人房", "2027-05-01", 1, 2)]
        rooms = [{"date": "2027-05-01", "room_names": ["海豚陽台双人房"]}]
        out = rba.check_booking_availability(
            rooms, collect=lambda *a, **kw: (rows, []))
        self.assertFalse(out["ok"])
        self.assertEqual(out["unknown"],
                         [{"date": "2027-05-01", "room": "海豚陽台双人房"}])


class TestConfirmPromotionIntegration(unittest.TestCase):
    """狀態2 全部有空 -> 優惠方案套用(摘要/卡片資料)。"""

    _CHECK = {"checked": True, "ok": True, "error": "", "unavailable": [],
              "unknown": [], "suggestions": [],
              "prices": [{"date": "2027-05-01", "room": "海鷗陽台雙人房",
                          "price": "2480", "price_name": "旺季"},
                         {"date": "2027-05-02", "room": "海鷗陽台雙人房",
                          "price": "2480", "price_name": "旺季"}]}
    _PROMO = {"applied": True, "base_total": 4960, "discount_total": 300,
              "final_total": 4660,
              "details": [{"room": "海鷗陽台雙人房",
                           "rule_id": "two_nights_minus_300",
                           "rule_name": "連續兩晚優惠", "nights": 2,
                           "discount": 300}], "note": "", "error": ""}

    def test_summary_shows_totals(self):
        state = _complete_state(
            rooms=[{"date": "2027-05-01", "room_names": ["海鷗陽台雙人房"]},
                   {"date": "2027-05-02", "room_names": ["海鷗陽台雙人房"]}])
        with mock.patch.object(rba, "check_booking_availability",
                               return_value=self._CHECK), \
                mock.patch.object(rba, "apply_promotions",
                                  return_value=self._PROMO) as m:
            out = rba.node_confirm(state)
        # 明細帶的是空房查詢價格
        self.assertEqual(m.call_args[0][1], self._CHECK["prices"])
        self.assertIn("2027-05-01:", out["reply"])
        self.assertIn("2027-05-01:\n  海鷗陽台雙人房: NT$2,480", out["reply"])
        self.assertIn("合計: NT$4,960", out["reply"])
        self.assertIn("適用優惠方案: 連續兩晚優惠", out["reply"])
        self.assertIn("優惠減價: -NT$300", out["reply"])
        self.assertIn("最終價格: NT$4,660", out["reply"])
        self.assertEqual(out["promotion"], self._PROMO)

    def test_run_detail_order_carries_promotion(self):
        with mock.patch.object(rba, "_llm_extract", return_value={
                "guest_name": "陳建聖", "guest_phone": "0912345678",
                "rooms": [{"date": "2027-05-01", "room_names": ["海鷗陽台雙人房"]},
                          {"date": "2027-05-02", "room_names": ["海鷗陽台雙人房"]}],
                "last_customer_says": "我要訂房 5/1-5/2"}), \
                mock.patch.object(rba, "check_booking_availability",
                                  return_value=self._CHECK), \
                mock.patch.object(rba, "apply_promotions",
                                  return_value=self._PROMO):
            d = rba.run_detail("我要訂房 5/1-5/2")
        self.assertEqual(d["state"], "confirm")
        self.assertEqual(d["order"]["promotion"], self._PROMO)

    def test_no_discount_summary_unchanged(self):
        # 優惠未套用(applied=False) -> 摘要只有價格, 無小計/總價欄
        with mock.patch.object(rba, "check_booking_availability",
                               return_value=self._CHECK), \
                mock.patch.object(rba, "apply_promotions",
                                  return_value=_PROMO_OFF):
            out = rba.node_confirm(_complete_state())
        self.assertIn("海鷗陽台雙人房: NT$2,480", out["reply"])
        self.assertIn("合計: NT$4,960", out["reply"])
        self.assertNotIn("適用優惠方案", out["reply"])
        self.assertNotIn("優惠減價", out["reply"])
        self.assertNotIn("最終價格", out["reply"])


class TestExtractParty(unittest.TestCase):
    """狀態3 配套: 人規則式抽取(LLM 主路徑/規則備援)。"""

    def test_party_daxiaoying(self):
        self.assertEqual(rba._extract_party("我們2大1小"), (2, 1, 0))
        self.assertEqual(rba._extract_party("2大2小1嬰"), (2, 2, 1))

    def test_party_separate(self):
        self.assertEqual(rba._extract_party("3位大人、2個小孩"), (3, 2, 0))
        self.assertEqual(rba._extract_party("大人4位"), (4, 0, 0))

    def test_party_none(self):
        self.assertEqual(rba._extract_party("都沒有報"), (0, 0, 0))

    def test_as_int(self):
        self.assertEqual(rba._as_int("2"), 2)
        self.assertEqual(rba._as_int(""), 0)
        self.assertEqual(rba._as_int(None), 0)
        self.assertEqual(rba._as_int(-1), 0)
        self.assertEqual(rba._as_int("abc"), 0)

    def test_rule_extract_carries_party(self):
        data = rba._rule_extract("大名: 王小明 手機 0912345678 2大1小",
                                 _dt.date(2026, 12, 28))
        self.assertEqual((data["adults"], data["children"], data["babies"]), (2, 1, 0))


class TestExecuteBooking(unittest.TestCase):
    """狀態3: execute_booking 呼叫 line_demand_insert(mock) -> 回覆話術。"""

    def setUp(self):
        # _demand_order 無 vacancy 價格時會現查空房(確定性優惠); mock 保持離線
        p = mock.patch.object(rba, "check_booking_availability",
                              return_value=_VAC_OK)
        p.start()
        self.addCleanup(p.stop)

    def _state(self, **over):
        base = {"conversation": "確認", "guest_name": "陳建聖", "guest_phone": "0912345678",
                "rooms": [{"date": "2027-05-01", "room_names": ["海鷗陽台二人房"]}],
                "adults": 0, "children": 0, "babies": 0}
        base.update(over)
        return base

    def test_all_booked(self):
        with mock.patch.object(rba, "call_line_demand_insert",
                               return_value=_DEMAND_BOOKED) as m:
            out = rba.execute_booking(self._state())
        self.assertIn("訂位成功", out["reply"])
        order = m.call_args[0][0]
        self.assertEqual(order["rooms"],
                         [{"date": "2027-05-01", "room_name": "海鷗陽台二人房", "qty": 1}])
        self.assertEqual(order["source"], "LINE")

    def test_manual_capacity(self):
        result = {"ok": True, "error": "", "demands": [
            {"status": "manual", "cpid": "2", "cpname": "藍海天晴", "dmid": "9", "error": ""}]}
        with mock.patch.object(rba, "call_line_demand_insert", return_value=result):
            out = rba.execute_booking(self._state(adults=6))
        self.assertIn("店員", out["reply"])
        self.assertNotIn("訂位成功", out["reply"])

    def test_partial_failed(self):
        result = {"ok": False, "error": "roombookingsub 失敗", "demands": [
            {"status": "booked", "cpid": "2", "dmid": "1", "error": ""},
            {"status": "failed", "cpid": "105", "dmid": "2", "error": "x"}]}
        with mock.patch.object(rba, "call_line_demand_insert", return_value=result):
            out = rba.execute_booking(self._state())
        self.assertIn("已為您記錄訂房需求", out["reply"])
        self.assertNotIn("🎉", out["reply"])

    def test_call_raises_falls_back_to_manual(self):
        with mock.patch.object(rba, "call_line_demand_insert",
                               side_effect=RuntimeError("timeout")):
            out = rba.execute_booking(self._state())
        self.assertNotIn("訂位成功", out["reply"])
        self.assertIn("店員", out["reply"])
        self.assertFalse(out["booking"]["ok"])

    def test_demand_order_carries_promotion(self):
        state = self._state(
            rooms=[{"date": "2027-05-01", "room_names": ["海豚陽台二人房"]},
                   {"date": "2027-05-02", "room_names": ["海豚陽台二人房"]}],
            vacancy={"prices": [
                {"date": "2027-05-01", "room": "海豚陽台二人房",
                 "price": "1700", "price_name": "淡季"},
                {"date": "2027-05-02", "room": "海豚陽台二人房",
                 "price": "1700", "price_name": "淡季"}]})
        order = rba._demand_order(state)
        ds = (order.get("promotion") or {}).get("discounts") or []
        self.assertEqual(len(ds), 1)
        self.assertEqual(ds[0]["discount"], 300)
        self.assertEqual(ds[0]["bk_date"], "2027-05-02")

    def test_demand_order_no_promotion_when_single_night(self):
        order = rba._demand_order(self._state())
        self.assertNotIn("promotion", order)

    def test_order_summary_shows_party(self):
        text = rba._order_summary(self._state(adults=2, children=1))
        self.assertIn("人數: 2大人、1小孩", text)

    def test_run_detail_order_carries_party(self):
        conv = "民宿: 【訂單確認】 旅客 陳建聖\n客人: 確認"
        with mock.patch.object(rba, "_llm_extract", return_value={
                "guest_name": "陳建聖", "guest_phone": "0912345678",
                "adults": 2, "children": 1, "babies": 0,
                "rooms": [{"date": "2027-06-01", "room_names": ["七美海景四人房"]}],
                "last_customer_says": "確認"}), \
                mock.patch.object(rba, "call_line_demand_insert",
                                  return_value=_DEMAND_BOOKED):
            d = rba.run_detail("確認", chat_text=conv)
        self.assertEqual(d["state"], "book")
        self.assertEqual(d["order"]["adults"], 2)
        self.assertEqual(d["order"]["children"], 1)


class TestPriceSpecial(unittest.TestCase):
    """顯示單價基準: PriceSpecial 優先, 0/空白退回 PriceNet。"""

    def test_price_special_preferred(self):
        row = {"PriceSpecial": "2500", "PriceNet": "2200"}
        self.assertEqual(rba._display_price(row), "2500")

    def test_fallback_when_zero_or_missing(self):
        self.assertEqual(rba._display_price({"PriceSpecial": 0, "PriceNet": "2200"}), "2200")
        self.assertEqual(rba._display_price({"PriceSpecial": "", "PriceNet": "2200"}), "2200")
        self.assertEqual(rba._display_price({"PriceNet": "2200"}), "2200")

    def test_availability_prices_use_price_special(self):
        rows = [{"CPName": "藍海天晴", "PDName": "海豚陽台二人房", "Date": "2027-05-01",
                 "NowPdCount": 2, "PdCount": 3, "NowQueueCount": 0,
                 "PriceSpecial": "1700", "PriceNet": "1500", "PriceName": "淡季"}]
        check = rba.check_booking_availability(
            [{"date": "2027-05-01", "room_names": ["海豚陽台二人房"]}],
            collect=lambda *a, **kw: (rows, []))
        self.assertEqual(check["prices"][0]["price"], "1700")


class TestSuccessReportAndDeposit(unittest.TestCase):
    """狀態3 全部成功: 訂房內容定稿(優惠列/合計) + 訂金資訊(30% 捨去至百位)。"""

    def setUp(self):
        p = mock.patch.object(rba, "check_booking_availability",
                              return_value=_VAC_OK)
        p.start()
        self.addCleanup(p.stop)

    def _state(self, **over):
        base = {"conversation": "確認", "guest_name": "陳建聖", "guest_phone": "0912345678",
                "adults": 2, "children": 0, "babies": 0,
                "rooms": [{"date": "2027-06-01", "room_names": ["海豚陽台二人房"]},
                          {"date": "2027-06-02", "room_names": ["海豚陽台二人房"]},
                          {"date": "2027-06-03", "room_names": ["海豚陽台二人房"]}],
                "vacancy": {"prices": [
                    {"date": f"2027-06-0{i}", "room": "海豚陽台二人房",
                     "price": "1700", "price_name": "淡季"} for i in (1, 2, 3)]}}
        base.update(over)
        return base

    def test_report_format(self):
        state = self._state()
        order = rba._demand_order(state)
        result = {"ok": True, "demands": [
            {"status": "booked", "cpid": "2", "cpname": "藍海天晴", "dmid": "1",
             "rooms": [{"date": "2027-06-01", "pdid": "5", "pdname": "海豚陽台二人房", "qty": 1},
                       {"date": "2027-06-02", "pdid": "5", "pdname": "海豚陽台二人房", "qty": 1},
                       {"date": "2027-06-03", "pdid": "5", "pdname": "海豚陽台二人房", "qty": 1}]}]}
        with mock.patch.object(rba, "call_line_demand_insert", return_value=result):
            out = rba.execute_booking(state)
        rep = out["reply"]
        self.assertIn("🎉 訂位成功", rep)
        self.assertIn("訂房內容:", rep)
        self.assertIn("海豚陽台二人房: NT$1,700", rep)
        self.assertIn("優惠: 連續三晚以上優惠", rep)
        self.assertIn("-300 × 3 = -900", rep)   # 折價夜數 x 間數
        self.assertIn("---", rep)
        self.assertIn("合計: NT$4,200", rep)     # 5100 - 900
        # 訂金: 4200 x 30% = 1260 -> 捨去至百位 1200
        self.assertEqual(out["deposit"]["final_total"], 4200)
        self.assertEqual(out["deposit"]["deposit"], 1200)
        self.assertIn("訂金: NT$1,200", out["report2"])
        self.assertIn("匯款期限:", out["report2"])
        self.assertIn("0241006-1376988", out["report2"])
        self.assertIn("匯款後也記得通知我們匯款資訊喔~ 謝謝", out["report2"])

    def test_floor_hundred(self):
        self.assertEqual(rba._floor_hundred(1234), 1200)
        self.assertEqual(rba._floor_hundred(1299), 1200)
        self.assertEqual(rba._floor_hundred(1200), 1200)
        self.assertEqual(rba._floor_hundred(99), 0)

    def test_no_promotion_total_only(self):
        state = self._state(rooms=[{"date": "2027-06-01",
                                    "room_names": ["海豚陽台二人房"]}])
        result = {"ok": True, "demands": [
            {"status": "booked", "cpid": "2", "cpname": "藍海天晴", "dmid": "1", "rooms": []}]}
        with mock.patch.object(rba, "call_line_demand_insert", return_value=result):
            out = rba.execute_booking(state)
        self.assertIn("合計: NT$1,700", out["reply"])
        self.assertNotIn("優惠:", out["reply"])
        self.assertEqual(out["deposit"]["deposit"], 500)   # 1700*0.3=510 -> 500

    def test_multi_hotel_labels_names(self):
        state = self._state()
        state["rooms"] = [
            {"date": "2027-06-01", "room_names": ["海豚陽台二人房", "海鷗陽台二人房"]},
            {"date": "2027-06-02", "room_names": ["海豚陽台二人房", "海鷗陽台二人房"]}]
        state["vacancy"]["prices"] = [
            {"date": "2027-06-01", "room": "海豚陽台二人房", "price": "1700", "price_name": "淡季"},
            {"date": "2027-06-02", "room": "海豚陽台二人房", "price": "1700", "price_name": "淡季"},
            {"date": "2027-06-01", "room": "海鷗陽台二人房", "price": "1500", "price_name": "淡季"},
            {"date": "2027-06-02", "room": "海鷗陽台二人房", "price": "1500", "price_name": "淡季"}]
        result = {"ok": True, "demands": [
            {"status": "booked", "cpid": "2", "cpname": "藍海天晴", "dmid": "1",
             "rooms": [{"date": "2027-06-01", "pdid": "5", "pdname": "海豚陽台二人房", "qty": 1},
                       {"date": "2027-06-02", "pdid": "5", "pdname": "海豚陽台二人房", "qty": 1}]},
            {"status": "booked", "cpid": "1", "cpname": "藍海風晴", "dmid": "2",
             "rooms": [{"date": "2027-06-01", "pdid": "9", "pdname": "海鷗陽台二人房", "qty": 1},
                       {"date": "2027-06-02", "pdid": "9", "pdname": "海鷗陽台二人房", "qty": 1}]}]}
        with mock.patch.object(rba, "call_line_demand_insert", return_value=result):
            out = rba.execute_booking(state)
        rep = out["reply"]
        self.assertIn("藍海天晴 海豚陽台二人房", rep)
        self.assertIn("藍海風晴 海鷗陽台二人房", rep)

    def test_run_detail_carries_report2_and_deposit(self):
        conv = "民宿: 【訂單確認】 旅客 陳建聖\n客人: 確認"
        with mock.patch.object(rba, "_llm_extract", return_value={
                "guest_name": "陳建聖", "guest_phone": "0912345678",
                "rooms": [{"date": "2027-06-01", "room_names": ["七美海景四人房"]}],
                "last_customer_says": "確認"}), \
                mock.patch.object(rba, "call_line_demand_insert",
                                  return_value=_DEMAND_BOOKED):
            d = rba.run_detail("確認", chat_text=conv)
        self.assertEqual(d["state"], "book")
        self.assertIn("訂金與匯款資訊說明", d["report2"])
        self.assertIn("deposit", d)
        self.assertTrue(d["booking"]["ok"])

    def test_partial_success_no_deposit(self):
        result = {"ok": False, "error": "x", "demands": [
            {"status": "booked", "cpid": "2", "cpname": "藍海天晴", "dmid": "1", "rooms": []},
            {"status": "failed", "cpid": "105", "dmid": "2", "error": "y"}]}
        with mock.patch.object(rba, "call_line_demand_insert", return_value=result):
            out = rba.execute_booking(self._state())
        self.assertEqual(out.get("deposit"), {})
        self.assertEqual(out.get("report2", ""), "")


class TestLineUserIdPassthrough(unittest.TestCase):
    """B3: line_user_id 從 state -> _demand_order -> call_line_demand_insert CLI。"""

    def _state(self, **over):
        base = {"conversation": "確認", "guest_name": "陳建聖", "guest_phone": "0912345678",
                "rooms": [{"date": "2027-05-01", "room_names": ["海鷗陽台二人房"]}],
                "adults": 0, "children": 0, "babies": 0}
        base.update(over)
        return base

    def test_demand_order_carries_line_user_id(self):
        order = rba._demand_order(self._state(line_user_id="U496fTEST"))
        self.assertEqual(order["line_user_id"], "U496fTEST")

    def test_demand_order_empty_when_absent(self):
        order = rba._demand_order(self._state())
        self.assertEqual(order["line_user_id"], "")

    def test_execute_booking_passes_through(self):
        with mock.patch.object(rba, "call_line_demand_insert",
                               return_value=_DEMAND_BOOKED) as m:
            rba.execute_booking(self._state(line_user_id="藍海天晴:U496fTEST"))
        order = m.call_args[0][0]
        self.assertEqual(order["line_user_id"], "藍海天晴:U496fTEST")

    def test_call_cli_includes_flag(self):
        captured = {}

        class _P:
            stdout = b'{"ok": true, "demands": []}'
            returncode = 0
            stderr = b""

        def fake_run(cmd, **kw):
            captured["cmd"] = cmd
            return _P()

        with mock.patch("subprocess.run", side_effect=fake_run):
            rba.call_line_demand_insert(
                {"name": "a", "tel": "b", "rooms": [],
                 "line_user_id": "藍海天晴:U1"})
        cmd = captured["cmd"]
        self.assertIn("--line-user-id", cmd)
        self.assertIn("藍海天晴:U1", cmd)

    def test_call_cli_omits_flag_when_empty(self):
        captured = {}

        class _P:
            stdout = b'{"ok": true, "demands": []}'
            returncode = 0
            stderr = b""

        def fake_run(cmd, **kw):
            captured["cmd"] = cmd
            return _P()

        with mock.patch("subprocess.run", side_effect=fake_run):
            rba.call_line_demand_insert({"name": "a", "tel": "b", "rooms": []})
        self.assertNotIn("--line-user-id", captured["cmd"])
