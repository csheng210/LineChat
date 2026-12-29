"""test_demand_billing.py -- 需求單消費明細 (demand_billing_api / productbk_agent) 測試.

離線測試: monkeypatch api 層的三個 fetch 函式, 不打 svc125 也不打模型。
執行 (在 LineChatAPI 目錄下):
  python -m unittest uPenghu_mgr.Tests.test_demand_billing -v
"""
from __future__ import annotations

import json
import unittest

from ..api_clients import demand_billing_api as db
from ..agent_tools import demand_billing_tools as dt
from ..agents import productbk_agent as pa


def _row(pdtypeid, pdname, price_name, price, cc, bkdate, contact="洪國軒A2", tel="0972726530", cpname="藍海風晴"):
    return {"PDTypeID": pdtypeid, "PDName": pdname, "PriceName": price_name,
            "Price": price, "PriceSpecial": price, "PriceNet": price,
            "ConfirmCount": cc, "BKDate": bkdate + "T00:00:00",
            "ContactName": contact, "ContactTel": tel, "CPName": cpname, "CPID": 1}


_ROWS = [
    _row(1, "吉貝四人房", "大旺季", 3000, 1, "2026-05-16"),
    _row(1, "吉貝四人房", "大旺季", 3000, 1, "2026-05-17"),
    _row(1, "吉貝四人房", "大旺季", 3000, 1, "2026-05-18"),
    _row(4, "夜釣小管", "全年", 500, 6, "2026-05-18"),
    _row(4, "雙人房續住優惠(每間)", "全年", -300, 4, "2026-05-16"),
    _row(2, "接送-遊澎湖", "", 0, 1, "2026-05-16"),
]
_FLOWS = [
    {"FName": "房間訂金", "FToMoney": 10000, "FToDate": "2026-03-30T00:00:00",
     "FFromAccName": "需求單帳號", "FToAccName": "藍海風晴郵局帳號"},
    {"FName": "房間訂金", "FToMoney": 8000, "FToDate": "2026-04-24T00:00:00",
     "FFromAccName": "需求單帳號", "FToAccName": "藍海風晴郵局帳號"},
]
_DEMAND = {"DMID": 52136, "Adult": 6, "Child": 0, "Baby": 1,
           "CompanyName": "藍海風晴", "CompanyID": 1,
           "ContactName": "洪國軒A2", "ContactTel": "0972726530",
           "TravelStart": "2026-05-16T00:00:00", "TravelEnd": "2026-05-19T00:00:00",
           "PayTotal": 15500, "PayIn": 18000, "StateName": "確認", "CRDate": "2025-12-01 21:42"}


def _install_fakes(case, *, productbk=None, payflow=None, demand=None, exc=None):
    case.addCleanup(setattr, db, "fetch_productbk", db.fetch_productbk)
    case.addCleanup(setattr, db, "fetch_payflow", db.fetch_payflow)
    case.addCleanup(setattr, db, "fetch_demand", db.fetch_demand)
    if exc is not None:
        def _boom(*a, **k):
            raise exc
        db.fetch_productbk = _boom
        return
    db.fetch_productbk = lambda dmid, **k: (productbk if productbk is not None else _ROWS)
    db.fetch_payflow = lambda dmid, **k: (payflow if payflow is not None else _FLOWS)
    db.fetch_demand = lambda dmid, contact="", **k: (demand if demand is not None else _DEMAND)


class TestBuildBillingSummary(unittest.TestCase):
    def test_groups_and_totals(self):
        _install_fakes(self)
        s = db.build_billing_summary(52136)
        self.assertEqual(s["error"], "")
        gtypes = [g["type"] for g in s["groups"]]
        self.assertEqual(gtypes, ["住宿", "接送", "行程"])
        stay = s["groups"][0]
        self.assertEqual(stay["subtotal"], 9000)  # 3000 x 3 晚
        addon = s["groups"][2]
        # 夜釣 500x6=3000, 續住優惠 -300x4=-1200
        self.assertEqual(addon["subtotal"], 1800)
        self.assertEqual(s["total"], 10800)
        self.assertEqual(s["discount_total"], -1200)

    def test_payment_and_balance(self):
        _install_fakes(self)
        s = db.build_billing_summary(52136)
        self.assertEqual(s["paid"], 18000)
        self.assertEqual(s["refunded"], 0)
        # balance = total - paid = 10800 - 18000 = -7200 (超付)
        self.assertEqual(s["balance"], -7200)
        # sys_total 與 PayTotal 同口徑 (無租車列時應相等)
        self.assertEqual(s["sys_total"], s["total"])
        self.assertEqual(len(s["pay_flows"]), 2)

    def test_refund_direction(self):
        flows = _FLOWS + [{"FName": "退款", "FToMoney": 3000, "FToDate": "2026-05-01T00:00:00",
                           "FFromAccName": "藍海風晴郵局帳號", "FToAccName": "需求單帳號"}]
        _install_fakes(self, payflow=flows)
        s = db.build_billing_summary(52136)
        self.assertEqual(s["paid"], 18000)
        self.assertEqual(s["refunded"], 3000)

    def test_total_mismatch_flagged(self):
        _install_fakes(self)
        s = db.build_billing_summary(52136)
        # 明細合計 10800 != PayTotal 15500 -> 應標記不一致
        self.assertIn("不一致", s["total_mismatch"])

    def test_rental_days_multiplier(self):
        rows = _ROWS + [_row(3, "重型機車", "全年", 300, 2, "2026-05-16")]
        rows[-1]["ExtendValue"] = "3"
        # 接送列的 ExtendValue 是 JSON 物件, 天數應視為 1
        rows[-2]["ExtendValue"] = '{"Time":"2026-05-16T00:00:00Z"}'
        _install_fakes(self, productbk=rows)
        s = db.build_billing_summary(52136)
        rental = next(g for g in s["groups"] if g["type"] == "租車")
        item = rental["items"][0]
        self.assertEqual(item["days"], 3)
        self.assertEqual(item["subtotal"], 1800)       # 300 x 2台 x 3天
        self.assertEqual(item["subtotal_noday"], 600)  # mgr PayTotal 口徑
        self.assertEqual(s["total"], 10800 + 1800)
        self.assertEqual(s["sys_total"], 10800 + 600)
        self.assertIn("租車天數已計入", s["rental_days_note"])
        text = db.format_report(s)
        self.assertIn("2 x 300 x 3天 = 1800", text)

    def test_rental_json_extendvalue_is_one_day(self):
        rows = _ROWS + [_row(3, "重型機車", "全年", 300, 2, "2026-05-16")]
        rows[-1]["ExtendValue"] = "1"
        _install_fakes(self, productbk=rows)
        s = db.build_billing_summary(52136)
        rental = next(g for g in s["groups"] if g["type"] == "租車")
        self.assertEqual(rental["items"][0]["days"], 1)
        self.assertEqual(rental["items"][0]["subtotal"], 600)


    def test_mixed_price_rows_show_subtotal_only(self):
        # 同組內單價不一 (免費接送 + 350 接送): 顯示小計不顯示誤導的 qty x unit
        rows = _ROWS + [
            _row(2, "接送-藍海風晴", "", 0, 1, "2026-05-16"),
            _row(2, "接送-藍海風晴", "", 0, 1, "2026-05-17"),
            _row(2, "接送-藍海風晴", "", 350, 1, "2026-05-19"),
        ]
        _install_fakes(self, productbk=rows)
        s = db.build_billing_summary(52136)
        shuttle = next(g for g in s["groups"] if g["type"] == "接送")
        item = shuttle["items"][0]
        self.assertTrue(item["unit_varied"])
        self.assertEqual(item["subtotal"], 350)
        text = db.format_report(s)
        self.assertIn("3 筆, 小計 350 (單價不一)", text)

    def test_refund_net_balance_settled(self):
        # 收入 12620 + 退款 900, 應收 11720 -> 淨付 11720 -> 已結清
        flows = [
            {"FName": "行程費用", "FToMoney": 12620, "FToDate": "2017-04-20T00:00:00",
             "FFromAccName": "需求單帳號", "FToAccName": "藍海風晴櫃台"},
            {"FName": "行程退費", "FToMoney": 900, "FToDate": "2017-04-20T00:00:00",
             "FFromAccName": "藍海風晴櫃台", "FToAccName": "需求單帳號"},
        ]
        demand = dict(_DEMAND, PayTotal=11720, PayIn=13520)
        rows = [_row(1, "測試房型", "全年", 11720, 1, "2026-05-16")]
        _install_fakes(self, productbk=rows, payflow=flows, demand=demand)
        s = db.build_billing_summary(52136)
        self.assertEqual(s["paid"], 12620)
        self.assertEqual(s["refunded"], 900)
        self.assertEqual(s["net_paid"], 11720)
        self.assertEqual(s["balance"], 0)
        text = db.format_report(s)
        self.assertIn("退款: -900", text)
        self.assertIn("淨付: 11720", text)
        self.assertIn("已結清", text)
    def test_no_rows(self):
        _install_fakes(self, productbk=[])
        s = db.build_billing_summary(99999)
        self.assertIn("沒有 ProductBK 明細", s["error"])

    def test_api_error_propagates(self):
        _install_fakes(self, exc=db.DemandBillingError("boom"))
        with self.assertRaises(db.DemandBillingError):
            db.build_billing_summary(1)


class TestFormatReport(unittest.TestCase):
    def test_report_content(self):
        _install_fakes(self)
        text = db.format_report(db.build_billing_summary(52136))
        for frag in ("需求單 #52136", "藍海風晴", "洪國軒A2", "0972726530",
                     "2026-05-16", "3 晚", "吉貝四人房", "3 x 3000 = 9000",
                     "夜釣小管", "6 x 500 = 3000", "-1200", "總計: 10800",
                     "已付: 18000", "超付: 7200", "付款紀錄", "房間訂金 10000",
                     "含優惠折價: -1200"):
            self.assertIn(frag, text)

    def test_settled_state(self):
        _install_fakes(self)
        # 已付 = total (10800) -> balance 0 -> 已結清
        db.fetch_payflow = lambda dmid, **k: [
            {"FName": "房間訂金", "FToMoney": 10800, "FToDate": "2026-03-30T00:00:00",
             "FFromAccName": "需求單帳號", "FToAccName": "藍海風晴郵局帳號"}]
        text = db.format_report(db.build_billing_summary(52136))
        self.assertIn("已結清", text)


class TestToolAndAgent(unittest.TestCase):
    def test_tool_returns_json(self):
        _install_fakes(self)
        out = json.loads(dt.get_demand_billing.invoke({"dmid": "52136"}))
        self.assertEqual(out["total"], 10800)

    def test_tool_error_json(self):
        _install_fakes(self, exc=db.DemandBillingError("boom"))
        out = json.loads(dt.get_demand_billing.invoke({"dmid": "52136"}))
        self.assertIn("error", out)

    def test_agent_fallback(self):
        _install_fakes(self)
        text = pa.run(52136, force_fallback=True)
        self.assertIn("需求單 #52136", text)
        self.assertIn("總計: 10800", text)

    def test_agent_fallback_error(self):
        _install_fakes(self, exc=db.DemandBillingError("boom"))
        text = pa.run(52136, force_fallback=True)
        self.assertIn("查詢失敗", text)
        self.assertIn("boom", text)


if __name__ == "__main__":
    unittest.main()
