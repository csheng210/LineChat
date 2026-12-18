# -*- coding: utf-8 -*-
r"""tests/test_mgr_demand_delete_rooms.py - mgr_demand_delete_rooms.py 的測試。

纯離線 (parser/selection 函數, 不打網路):
  .venv\Scripts\python.exe -m unittest discover -s tests -v
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))

import mgr_demand_delete_rooms as mdr  # noqa: E402

KW_HTML = """
<tr class="odd" demandurl="/query/52687/0912000111" filename="x" contactname="&#x5EFA;&#x8056; &#x9673;">
  <td><a href="/demand/item/52687">&#x5EFA;&#x8056;</a><br /><a href="tel:0912000111">0912000111</a></td>
</tr>
<tr class="even" demandurl="/query/52690/0922223333" contactname="Wang">
  <td><a href="/demand/item/52690">W</a><br /><a href="tel:0922223333">0922223333</a></td>
</tr>
"""

ROOM_HTML = """
<table>
<tr class="pdroom productItem"> <td class="room_date" rowspan="1">2027-02-10</td>
 <td class="pdname"> <span class="cpname">&#x85CD;&#x6D77;&#x5929;&#x6674;</span>
 <span class="mainpdname">&#x6D77;&#x9DD7;&#x967D;&#x53F0;&#x4E8C;&#x4EBA;&#x623F;</span>
 <span class="confirmcount">1</span> </td>
 <td><span class="del_bk k-button" bkid="174818">&#x522A;&#x9664;</span></td> </tr>
<tr class="pdroom productItem"> <td class="room_date">2027-02-20</td>
 <td class="pdname"> <span class="cpname">&#x85CD;&#x6D77;&#x5929;&#x6674;</span>
 <span class="mainpdname">&#x86CB;&#x9D52;&#x967D;&#x53F0;&#x4E8C;&#x4EBA;&#x623F;</span>
 <span class="confirmcount">2</span> </td>
 <td><span class="del_bk k-button" bkid="174900">&#x522A;&#x9664;</span></td> </tr>
<tr class="pdroom productItem"> <td class="pdname"> <span class="cpname">X</span>
 <span class="mainpdname">Y</span> </td>
 <td><span class="del_bk k-button" bkid="174901"></span></td> </tr>
</table>
"""

ITEM_HTML = """
<input id="DMID" name="DMID" type="hidden" value="52687" />
<input id="CRUserID" name="CRUserID" type="hidden" value="114" />
<input id="CRUserName" name="CRUserName" type="hidden" value="&#x9673;&#x5EFA;&#x8056;" />
<input id="CRDate" name="CRDate" type="hidden" value="2026-12-18 16:17" />
<input id="UPTDate" name="UPTDate" type="hidden" value="2026-12-18 16:17:32" />
<input id="UPTUserID" name="UPTUserID" type="hidden" value="114" />
<input id="CompanyID" name="CompanyID" type="hidden" value="2" />
<input id="State" name="State" type="hidden" value="0" />
<input class="numberbox" name="Adult" type="text" value="2" />
<input class="numberbox" name="Child" type="text" value="0" />
<input class="numberbox" name="Baby" type="text" value="0" />
<textarea class="demand-memo" id="Memo" name="Memo">[&#x540C;&#x696D;&#x8A02;&#x8CFC;] Expedia EPC&#x78BA;&#x8A8D;&#x865F; 2625859275</textarea>
"""


class TestParsers(unittest.TestCase):
    def test_keyword_hits(self):
        hits = mdr.parse_keyword_hits(KW_HTML)
        self.assertEqual([h["dmid"] for h in hits], ["52687", "52690"])
        self.assertEqual(hits[0]["tel"], "0912000111")
        self.assertEqual(hits[0]["contactname"], "建聖 陳")

    def test_keyword_hits_itemlink_only(self):
        """listkeyword 列沒有 demandurl 屬性, 只有 /demand/item/ 連結。"""
        html = """
        <tr class="odd">
          <td><a href="/demand/item/52690">測試 客人</a><br /><a href="tel:EPC88880004">EPC88880004</a></td>
          <td>2027-02-17</td>
        </tr>
        """
        hits = mdr.parse_keyword_hits(html)
        self.assertEqual([h["dmid"] for h in hits], ["52690"])
        self.assertEqual(hits[0]["tel"], "EPC88880004")
        self.assertEqual(hits[0]["contactname"], "測試 客人")

    def test_keyword_hits_dedup(self):
        html = KW_HTML + KW_HTML
        self.assertEqual(len(mdr.parse_keyword_hits(html)), 2)

    def test_room_rows(self):
        import html as h
        rows = mdr.parse_room_rows(h.unescape(ROOM_HTML))
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0], {"date": "2027-02-10", "cpname": "藍海天晴",
                                   "pdname": "海鷗陽台二人房", "qty": 1, "bkid": "174818"})
        self.assertEqual(rows[1]["qty"], 2)
        # rowspan 續列 (無日期欄) -> 沿用前一列日期
        self.assertEqual(rows[2]["date"], "2027-02-20")
        self.assertEqual(rows[2]["bkid"], "174901")

    def test_room_rows_slash_date(self):
        """頁面日期可能是 2027/02/17 斜線格式, 要正規化成 ISO。"""
        import html as h
        html = ROOM_HTML.replace("2027-02-10", "2027/02/10").replace("2027-02-20", "2027/02/20")
        rows = mdr.parse_room_rows(h.unescape(html))
        self.assertEqual(rows[0]["date"], "2027-02-10")
        self.assertEqual(rows[1]["date"], "2027-02-20")

    def test_item_fields(self):
        import html as h
        f = mdr._item_fields(h.unescape(ITEM_HTML))
        self.assertEqual(f["DMID"], "52687")
        self.assertEqual(f["CompanyID"], "2")
        self.assertEqual(f["Adult"], "2")
        self.assertIn("EPC確認號 2625859275", f["Memo"])


class TestSelectTargets(unittest.TestCase):
    def _rows(self):
        return [
            {"date": "2027-02-10", "cpname": "藍海天晴", "pdname": "A", "qty": 1, "bkid": "1"},
            {"date": "2027-02-11", "cpname": "藍海天晴", "pdname": "A", "qty": 1, "bkid": "2"},
            {"date": "2027-02-20", "cpname": "藍海天晴", "pdname": "B", "qty": 2, "bkid": "3"},
        ]

    def test_picks_nights_only(self):
        targets, kept = mdr.select_targets(self._rows(), ["2027-02-10", "2027-02-11"], "藍海天晴")
        self.assertEqual([t["bkid"] for t in targets], ["1", "2"])
        self.assertEqual([k["bkid"] for k in kept], ["3"])

    def test_property_mismatch_excluded(self):
        targets, kept = mdr.select_targets(self._rows(), ["2027-02-10"], "飛樂米")
        self.assertEqual(targets, [])
        self.assertEqual(len(kept), 3)

    def test_no_nights_takes_all(self):
        targets, kept = mdr.select_targets(self._rows(), [], "")
        self.assertEqual(len(targets), 3)
        self.assertEqual(kept, [])


class TestMemo(unittest.TestCase):
    def test_append_keeps_old(self):
        targets = [{"date": "2027-02-10T00:00:00", "pdname": "海鷗陽台二人房",
                    "qty": 1, "bkid": "174818"}]
        memo = mdr.build_cancel_memo("[同業訂購] Expedia EPC確認號 2625859275", targets, "2625859275", "2026-12-18 17:00:00")
        self.assertIn("[同業訂購] Expedia EPC確認號 2625859275", memo)
        self.assertIn("[取消處理] 房間已釋出 (EPC#2625859275)", memo)
        self.assertIn("2027-02-10 海鷗陽台二人房 x1 (bkid=174818)", memo)

    def test_empty_old_memo(self):
        memo = mdr.build_cancel_memo("", [{"date": "2027-02-10", "pdname": "A", "qty": 1, "bkid": "9"}], "1", "T")
        self.assertTrue(memo.startswith("T [取消處理]"))


if __name__ == "__main__":
    unittest.main()
