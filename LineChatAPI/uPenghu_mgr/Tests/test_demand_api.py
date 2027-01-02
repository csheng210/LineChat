"""test_demand_api.py -- 需求單關鍵字查詢 (parse_keyword_results) 離線測試.

Fixture: Tests/fixtures/listkeyword_sample.html
  (mgr125 /demand/listkeyword?keyword=洪國軒 的真實結果頁切片, 2026-12-29 擷取)

執行 (在 LineChatAPI 目錄下):
  python -m unittest uPenghu_mgr.Tests.test_demand_api -v
"""
from __future__ import annotations

import pathlib
import unittest

from ..api_clients import demand_api as da

_FIXTURE = pathlib.Path(__file__).resolve().parent / "fixtures" / "listkeyword_sample.html"


class TestParseKeywordResults(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = da.parse_keyword_results(_FIXTURE.read_text(encoding="utf-8"))

    def test_first_row_fields(self):
        self.assertTrue(self.rows, "fixture 應至少解析出一列")
        r = self.rows[0]
        self.assertEqual(r["dmid"], 52136)
        self.assertEqual(r["contact"], "洪國軒A2")
        self.assertEqual(r["tel"], "0972726530")
        self.assertEqual(r["start"], "2026-05-16")  # / 已正規化成 -
        self.assertEqual(r["end"], "2026-05-19")
        self.assertEqual(r["company"], "藍海風晴")
        self.assertEqual(r["paid"], 25850)
        self.assertEqual(r["pay_total"], 24650)
        self.assertEqual(r["state"], "確認")
        self.assertEqual(r["cr_user"], "陳建聖")

    def test_lineuserid_from_td_attribute(self):
        # mgr 在第一格 td 加 lineuserid 屬性(複合值); 有就 parse 進欄位。
        html = (
            '<table><tr><th>聯絡資訊</th><th>執行期間</th><th>所屬公司</th>'
            '<th>建立資訊</th><th>已付(應付)</th><th>天數(狀態)</th><th>動作</th></tr>'
            '<tr><td lineuserid="藍海天晴:U6abc"><a href="/demand/item/52136">王小明</a>'
            '<br /><a href="tel:0912345678">0912345678</a></td>'
            '<td>2026-05-16<br />2026-05-19</td><td>藍海天晴</td>'
            '<td>管理員<br />2026-05-01 10:00</td><td>0<br />(0)</td>'
            '<td>3<br />(確認)</td>'
            '<td><span dmid="52136" class="demand-del k-button">刪除</span></td></tr></table>'
        )
        rows = da.parse_keyword_results(html)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["lineuserid"], "藍海天晴:U6abc")

    def test_lineuserid_empty_on_old_page(self):
        # fixture 是 mgr 加屬性前擷取的 -> 全部空字串(向後相容)。
        for r in self.rows:
            self.assertEqual(r.get("lineuserid", ""), "")

    def test_all_rows_have_dmid(self):
        self.assertGreater(len(self.rows), 1)
        for r in self.rows:
            self.assertIsInstance(r["dmid"], int)
            self.assertTrue(r["contact"])

    def test_page_order_and_count(self):
        # 頁面照執行期間由新到舊 (非 dmid 順序); 共 19 筆洪國軒相關需求單
        dmids = [r["dmid"] for r in self.rows]
        self.assertEqual(len(dmids), 19)
        self.assertEqual(dmids[0], 52136)
        self.assertIn(42325, dmids)

    def test_empty_input(self):
        self.assertEqual(da.parse_keyword_results(""), [])
        self.assertEqual(da.parse_keyword_results(None), [])

    def test_no_data_rows(self):
        html = "<table><tr><th>聯絡資訊</th></tr></table>"
        self.assertEqual(da.parse_keyword_results(html), [])


class TestFormatKeywordReport(unittest.TestCase):
    def test_report_content(self):
        rows = da.parse_keyword_results(_FIXTURE.read_text(encoding="utf-8"))
        text = da.format_keyword_report("洪國軒", rows)
        self.assertIn(f"{len(rows)} 筆", text)
        self.assertIn("#52136", text)
        self.assertIn("洪國軒A2", text)
        self.assertIn("25850", text)

    def test_empty_report(self):
        self.assertIn("没有符合", da.format_keyword_report("ABC", []))



class TestSearchByNameAndTel(unittest.TestCase):
    """雙條件搜尋: monkeypatch search_demands 驗交集邏輯, 不打站."""

    def _row(self, dmid, tel="0972726530", contact="洪國軒"):
        return {"dmid": dmid, "contact": contact, "tel": tel, "start": "2026-05-16",
                "end": "2026-05-19", "company": "藍海風晴", "cr_user": "", "cr_date": "",
                "paid": 1, "pay_total": 1, "cr_days": 1, "state": "確認"}

    def _install(self, name_rows, tel_rows):
        calls = []

        def fake_search(keyword, *, token="", timeout=0):
            calls.append(keyword)
            # 第一轮 = 姓名搜尋, 第二轮 = 電話搜尋 (依呼叫順序分支)
            return name_rows if len(calls) == 1 else tel_rows

        self.addCleanup(setattr, da, "search_demands", da.search_demands)
        da.search_demands = fake_search
        return calls

    def test_intersection(self):
        calls = self._install([self._row(52136), self._row(50302)],
                              [self._row(50302), self._row(42325)])
        rows = da.search_demands_by_name_and_tel("洪國軒", "0972726530")
        self.assertEqual([r["dmid"] for r in rows], [50302])  # 只有交集
        self.assertEqual(sorted(calls), ["0972726530", "洪國軒"])  # 兩轮都搜

    def test_no_overlap(self):
        self._install([self._row(1)], [self._row(2)])
        self.assertEqual(da.search_demands_by_name_and_tel("A", "B"), [])

    def test_empty_required(self):
        with self.assertRaises(da.DemandError):
            da.search_demands_by_name_and_tel("", "0972726530")
        with self.assertRaises(da.DemandError):
            da.search_demands_by_name_and_tel("洪國軒", "  ")

    def test_name_row_preferred(self):
        # 交集列以姓名搜尋的列優先
        self._install([self._row(50302, contact="洪國軒(A1)")],
                      [self._row(50302, contact="別名")])
        rows = da.search_demands_by_name_and_tel("洪國軒", "0972726530")
        self.assertEqual(rows[0]["contact"], "洪國軒(A1)")


if __name__ == "__main__":
    unittest.main()
