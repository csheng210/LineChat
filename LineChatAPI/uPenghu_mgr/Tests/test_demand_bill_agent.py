r"""test_demand_bill_agent.py -- 第 8 類訂單/消費明細 agent 離線測試.

mock mgr 反查 (_load_map/_fetch_demands) 與 svc125 明細 (build_billing_summary/
format_report), 不打火線。run with (LineChatAPI 目錄):
    .venv\Scripts\python.exe -m unittest uPenghu_mgr.Tests.test_demand_bill_agent -v
"""
from __future__ import annotations

import unittest
from unittest import mock

from lib import demand_link_lib
from uPenghu_mgr.agents import demand_bill_agent as dba
from uPenghu_mgr.api_clients import demand_billing_api

UID = "U6bc6f0978a82e677bd7acc527f7d5803"
TODAY = "2026-12-31"


def _row(dmid, start, end="2030-01-01", state="建立", company="藍海天晴"):
    return {"dmid": dmid, "start": start, "end": end, "state": state,
            "company": company, "contact": "測試旅客", "tel": "0912345678"}


ROWS_3 = [
    _row(52728, "2030-09-01", "2030-09-03"),
    _row(52727, "2030-08-01", "2030-08-03"),
    _row(52726, "2030-06-05", "2030-06-08"),
]


class Env:
    """共用環境: map 命中 + 反查列 + 明細文字 (全部 mock)。"""

    def __init__(self, rows, *, fetch_exc=None, billing_exc=None,
                 in_map=True, hotelname="藍海天晴"):
        self.rows = rows
        self.fetch_exc = fetch_exc
        self.billing_exc = billing_exc
        self.map = ({UID: {"user_id": UID, "hotelname": hotelname}}
                    if in_map else {})
        self.calls = []

    def fetch(self, composite, *, timeout=25.0):
        self.calls.append(composite)
        if self.fetch_exc:
            raise self.fetch_exc
        return list(self.rows)

    def build_billing(self, dmid, *, timeout=25.0):
        if self.billing_exc:
            raise self.billing_exc
        return {"dmid": dmid}

    def fmt(self, data, *, mode="detail"):
        if self.billing_exc:
            raise self.billing_exc
        return "需求單 #{} 藍海天晴\n總計: 100".format(data["dmid"])

    def patches(self):
        import contextlib
        stack = contextlib.ExitStack()
        stack.enter_context(
            mock.patch.object(demand_link_lib, "_load_map", return_value=self.map))
        stack.enter_context(
            mock.patch.object(demand_link_lib, "_fetch_demands",
                              side_effect=self.fetch))
        stack.enter_context(
            mock.patch.object(demand_billing_api, "build_billing_summary",
                              side_effect=self.build_billing))
        stack.enter_context(
            mock.patch.object(demand_billing_api, "format_report",
                              side_effect=self.fmt))
        return stack


class TestRoute(unittest.TestCase):
    def test_cancel_priority(self):
        self.assertEqual(dba._route("取消訂單"), ("manual", 0))
        self.assertEqual(dba._route("明細 #52726 取消"), ("manual", 0))

    def test_dmid_hash(self):
        self.assertEqual(dba._route("給我 #52726 的明細"), ("dmid", 52726))

    def test_dmid_plain(self):
        self.assertEqual(dba._route("需求單 52726 消費明細"), ("dmid", 52726))

    def test_default_bill(self):
        self.assertEqual(dba._route("給我消費明細"), ("bill", 0))


class TestPick(unittest.TestCase):
    def test_future_nearest(self):
        row, kind = dba.pick_candidate(ROWS_3, today=TODAY)
        self.assertEqual((row["dmid"], kind), (52726, "dated-future"))

    def test_tie_larger_dmid(self):
        rows = [_row(100, "2030-06-01"), _row(200, "2030-06-01")]
        row, _kind = dba.pick_candidate(rows, today=TODAY)
        self.assertEqual(row["dmid"], 200)

    def test_past_when_no_future(self):
        rows = [_row(10, "2015-07-18"), _row(20, "2013-11-15")]
        row, kind = dba.pick_candidate(rows, today=TODAY)
        self.assertEqual((row["dmid"], kind), (10, "dated-past"))

    def test_nodate_largest_dmid(self):
        rows = [_row(5, "0001-01-01"), _row(9, "0001-01-01", state="詢問")]
        row, kind = dba.pick_candidate(rows, today=TODAY)
        self.assertEqual((row["dmid"], kind), (9, "nodate"))

    def test_empty(self):
        row, kind = dba.pick_candidate([], today=TODAY)
        self.assertIsNone(row)
        self.assertEqual(kind, "none")

    def test_valid_dated_excludes_zero(self):
        rows = [_row(1, "0001-01-01"), _row(2, "2030-01-01")]
        self.assertEqual(len(dba._valid_dated(rows)), 1)

class TestRunDetail(unittest.TestCase):
    def test_no_uid_notfound(self):
        out = dba.run_detail("", question="給我消費明細")
        self.assertEqual(out["state"], "notfound")
        self.assertIn("查詢不到訂單", out["reply"])

    def test_manual_cancel(self):
        out = dba.run_detail(UID, question="我想取消訂房")
        self.assertEqual(out["state"], "manual")
        self.assertEqual(out["route"], "manual")

    def test_bill_nearest_and_others_note(self):
        env = Env(ROWS_3)
        with env.patches():
            out = dba.run_detail(UID, question="給我消費明細")
        self.assertEqual(out["state"], "bill")
        self.assertEqual(out["dmid"], 52726)
        self.assertIn("您的訂單消費明細如下", out["reply"])
        self.assertIn("您的訂單消費明細如下:\n\n需求單 #52726", out["reply"])
        self.assertIn("需求單 #52726", out["reply"])
        self.assertIn("其他訂單", out["reply"])
        self.assertIn("#52727", out["reply"])
        self.assertEqual(env.calls[0], "藍海天晴:" + UID)

    def test_others_note_future_only(self):
        # 其他訂單只列未來未實現的單 (入住日 >= 今天)
        rows = [_row(52726, "2030-06-05", "2030-06-08"),
                _row(52727, "2030-08-01", "2030-08-03"),
                _row(52710, "2020-01-01", "2020-01-02")]
        env = Env(rows)
        with env.patches():
            out = dba.run_detail(UID, question="給我消費明細")
        self.assertEqual(out["state"], "bill")
        self.assertIn("#52727", out["reply"])
        self.assertNotIn("#52710", out["reply"])

    def test_date_range_picks_matching_bill(self):
        # 問句含日期範圍 -> 前置比對命中 #52727 (8/1~8/3), 不再取最近一筆
        env = Env(ROWS_3)
        with env.patches():
            out = dba.run_detail(UID, question="我的8/1-8/3 消費明細")
        self.assertEqual(out["state"], "bill")
        self.assertEqual(out["dmid"], 52727)
        self.assertIn("需求單 #52727", out["reply"])

    def test_date_single_overlap_picks_bill(self):
        env = Env(ROWS_3)
        with env.patches():
            out = dba.run_detail(UID, question="8/2 消費明細")
        self.assertEqual(out["dmid"], 52727)

    def test_date_cn_format_picks_bill(self):
        env = Env(ROWS_3)
        with env.patches():
            out = dba.run_detail(UID, question="8月1日到8月3日消費明細")
        self.assertEqual(out["dmid"], 52727)

    def test_date_no_match_falls_back_with_note(self):
        env = Env(ROWS_3)
        with env.patches():
            out = dba.run_detail(UID, question="12/25-12/27 消費明細")
        self.assertEqual(out["state"], "bill")
        self.assertEqual(out["dmid"], 52726)  # 降級: 最近未來一筆
        self.assertIn("找不到 12/25~12/27", out["reply"])

    def test_date_matched_cancelled_shows_status(self):
        rows = [_row(52726, "2030-06-05", "2030-06-08"),
                _row(52727, "2030-08-01", "2030-08-03", state="取消")]
        env = Env(rows)
        with env.patches():
            out = dba.run_detail(UID, question="我的8/1-8/3 消費明細")
        self.assertEqual(out["state"], "bill")
        self.assertEqual(out["dmid"], 52727)
        self.assertIn("訂單 #52727", out["reply"])
        self.assertIn("取消", out["reply"])

    def test_dmid_priority_over_date(self):
        env = Env(ROWS_3)
        with env.patches():
            out = dba.run_detail(UID, question="明細 #52728 8/1-8/3")
        self.assertEqual(out["dmid"], 52728)

    def test_cancelled_selected_manual(self):
        rows = [_row(52726, "2030-06-05", state="移除"),
                _row(52727, "2030-08-01")]
        env = Env(rows)
        with env.patches():
            out = dba.run_detail(UID, question="給我消費明細")
        self.assertEqual(out["state"], "manual")
        self.assertEqual(out["dmid"], 52726)
        self.assertIn("取消/作廢", out["reply"])

    def test_past_intro(self):
        rows = [_row(10, "2015-07-18", "2015-07-19", state="確認")]
        env = Env(rows)
        with env.patches():
            out = dba.run_detail(UID, question="給我消費明細")
        self.assertEqual(out["state"], "bill")
        self.assertIn("已入住", out["reply"])

    def test_nodate_intro(self):
        rows = [_row(9, "0001-01-01", "0001-01-01", state="詢問")]
        env = Env(rows)
        with env.patches():
            out = dba.run_detail(UID, question="給我消費明細")
        self.assertEqual(out["state"], "bill")
        self.assertIn("需求單消費明細", out["reply"])

    def test_fetch_error(self):
        env = Env([], fetch_exc=RuntimeError("mgr down"))
        with env.patches():
            out = dba.run_detail(UID, question="給我消費明細")
        self.assertEqual(out["state"], "error")
        self.assertIn("系統暫時查詢不到", out["reply"])

    def test_billing_error(self):
        env = Env(ROWS_3, billing_exc=demand_billing_api.DemandBillingError("svc down"))
        with env.patches():
            out = dba.run_detail(UID, question="給我消費明細")
        self.assertEqual(out["state"], "error")
        self.assertEqual(out["dmid"], 52726)

    def test_no_rows_notfound(self):
        env = Env([])
        with env.patches():
            out = dba.run_detail(UID, question="給我消費明細")
        self.assertEqual(out["state"], "notfound")

    def test_explicit_dmid(self):
        env = Env(ROWS_3)
        with env.patches():
            out = dba.run_detail(UID, question="明細 #52728")
        self.assertEqual(out["state"], "bill")
        self.assertEqual(out["dmid"], 52728)
        self.assertEqual(out["route"], "dmid")

    def test_explicit_dmid_not_in_rows(self):
        env = Env(ROWS_3)
        with env.patches():
            out = dba.run_detail(UID, question="明細 #99999")
        self.assertEqual(out["state"], "notfound")

    def test_explicit_dmid_cancelled(self):
        rows = [_row(52728, "2030-09-01", state="移除")]
        env = Env(rows)
        with env.patches():
            out = dba.run_detail(UID, question="明細 #52728")
        self.assertEqual(out["state"], "manual")

    def test_composite_uid_direct(self):
        env = Env(ROWS_3)
        with env.patches():
            out = dba.run_detail("藍海天晴:" + UID, question="給我消費明細")
        self.assertEqual(out["state"], "bill")
        self.assertEqual(env.calls, ["藍海天晴:" + UID])

    def test_map_miss_default_hotels(self):
        env = Env(ROWS_3, in_map=False)
        with env.patches():
            out = dba.run_detail(UID, question="給我消費明細")
        self.assertEqual(out["state"], "bill")
        self.assertEqual(env.calls[0], "藍海天晴:" + UID)

    def test_run_returns_string(self):
        env = Env(ROWS_3)
        with env.patches():
            s = dba.run(UID, question="給我消費明細")
        self.assertIsInstance(s, str)
        self.assertIn("消費明細", s)


if __name__ == "__main__":
    unittest.main()
