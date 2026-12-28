"""test_promotion_tools.py -- 優惠方案套用(promotion_tools)測試(離線, 不打模型).

執行(在 LineChatAPI 目錄下):
  python -m unittest uPenghu_mgr.Tests.test_promotion_tools -v
"""
from __future__ import annotations

import json
import unittest

from ..agent_tools import promotion_tools as pt

_ROOMS_2N = [{"date": "2027-05-01", "room_names": ["海豚陽台二人房"]},
             {"date": "2027-05-02", "room_names": ["海豚陽台二人房"]}]
_PRICES_2N = [{"date": "2027-05-01", "room": "海豚陽台二人房", "price": "1700",
               "price_name": "淡季"},
              {"date": "2027-05-02", "room": "海豚陽台二人房", "price": "1700",
               "price_name": "淡季"}]


class _FakeLLM:
    """固定輸出內容的假 LLM(呼叫介面與 build_llm().invoke 一致)。"""

    def __init__(self, content=None, exc=None):
        self._content = content
        self._exc = exc
        self.calls = 0

    def invoke(self, msgs):
        self.calls += 1
        if self._exc:
            raise self._exc
        resp = type("R", (), {})()
        resp.content = self._content
        return resp


def _llm_json(**over):
    data = {"details": [{"room": "海豚陽台二人房",
                         "rule_id": "two_nights_minus_300",
                         "rule_name": "連續兩晚優惠", "nights": 2, "discount": 300}],
            "discount_total": 300, "note": ""}
    data.update(over)
    return json.dumps(data, ensure_ascii=False)


class TestLoadPromotions(unittest.TestCase):
    def test_rules(self):
        d = pt.load_promotions()
        self.assertEqual([r["id"] for r in d["rules"]],
                         ["two_nights_minus_300", "three_plus_nights_minus_300"])
        two = d["rules"][0]
        self.assertEqual((two["min_nights"], two["max_nights"]), (2, 2))
        self.assertTrue(two["skip_first_night"])
        three = d["rules"][1]
        self.assertEqual(three["min_nights"], 3)
        self.assertFalse(three["skip_first_night"])


class TestRoomNightDetails(unittest.TestCase):
    def test_two_consecutive_nights(self):
        d = pt.room_night_details(_ROOMS_2N, _PRICES_2N)
        self.assertEqual(len(d), 1)
        self.assertEqual(d[0]["nights_count"], 2)
        self.assertTrue(d[0]["consecutive"])
        self.assertEqual(d[0]["subtotal"], 3400)

    def test_no_price_skipped(self):
        rooms = [{"date": "2027-05-01", "room_names": ["A"]},
                 {"date": "2027-05-02", "room_names": ["A"]}]
        prices = [{"date": "2027-05-01", "room": "A", "price": "1700",
                   "price_name": "淡季"}]  # 5/2 無價格(空房查詢沒匹配到)
        d = pt.room_night_details(rooms, prices)
        self.assertEqual(d[0]["nights_count"], 1)
        self.assertFalse(d[0]["consecutive"])
        self.assertEqual(d[0]["subtotal"], 1700)


class TestApplyPromotions(unittest.TestCase):
    def test_two_nights_discount(self):
        llm = _FakeLLM(_llm_json())
        out = pt.apply_promotions(_ROOMS_2N, _PRICES_2N, llm=llm)
        self.assertEqual(llm.calls, 1)
        self.assertTrue(out["applied"])
        self.assertEqual(out["base_total"], 3400)
        self.assertEqual(out["discount_total"], 300)
        self.assertEqual(out["final_total"], 3100)
        self.assertEqual(out["details"][0]["rule_id"], "two_nights_minus_300")

    def test_prompt_contains_rules_and_details(self):
        # 提示詞带明細與規則(用假 llm 攬訊息確認)
        seen = {}

        class _SpyLLM(_FakeLLM):
            def invoke(self, msgs):
                seen["msgs"] = msgs
                return _FakeLLM.invoke(self, msgs)

        llm = _SpyLLM(_llm_json())
        pt.apply_promotions(_ROOMS_2N, _PRICES_2N, llm=llm)
        user = str(seen["msgs"][-1][1])
        self.assertIn("海豚陽台二人房", user)
        self.assertIn("base_total", user)
        self.assertIn("two_nights_minus_300", user)

    def test_discount_clamped(self):
        llm = _FakeLLM(_llm_json(discount_total=999999))
        out = pt.apply_promotions(_ROOMS_2N, _PRICES_2N, llm=llm)
        self.assertEqual(out["discount_total"], 3400)  # 夾到不超過小計
        self.assertEqual(out["final_total"], 0)

    def test_llm_failure_fail_open(self):
        llm = _FakeLLM(exc=RuntimeError("timeout"))
        out = pt.apply_promotions(_ROOMS_2N, _PRICES_2N, llm=llm)
        self.assertFalse(out["applied"])
        self.assertIn("timeout", out["error"])
        self.assertEqual(out["final_total"], out["base_total"])

    def test_unparseable_output_fail_open(self):
        out = pt.apply_promotions(_ROOMS_2N, _PRICES_2N,
                                  llm=_FakeLLM("這不是 JSON"))
        self.assertFalse(out["applied"])
        self.assertIn("無法解析", out["error"])

    def test_no_prices_skips_llm(self):
        llm = _FakeLLM(exc=AssertionError("不該被呼叫"))
        out = pt.apply_promotions(_ROOMS_2N, [], llm=llm)
        self.assertFalse(out["applied"])
        self.assertEqual(llm.calls, 0)

    def test_fenced_output_parsed(self):
        fenced = "```json\n" + _llm_json() + "\n```"
        out = pt.apply_promotions(_ROOMS_2N, _PRICES_2N, llm=_FakeLLM(fenced))
        self.assertTrue(out["applied"])
        self.assertEqual(out["discount_total"], 300)


class TestRuleDiscounts(unittest.TestCase):
    """rule_discounts: 確定性折價列(無 LLM; LINE 建單過帳續住優惠用)。"""

    def test_two_nights(self):
        out = pt.rule_discounts(_ROOMS_2N, _PRICES_2N)
        self.assertEqual(len(out), 1)
        d = out[0]
        self.assertEqual(d["rule_id"], "two_nights_minus_300")
        self.assertEqual(d["qty"], 1)
        self.assertEqual(d["discount"], 300)          # 跳過第一晚: 300 x 1 晚 x 1 間
        self.assertEqual(d["per"], 300)
        self.assertEqual(d["nights"], 1)
        self.assertEqual(d["per"], 300)
        self.assertEqual(d["nights"], 1)
        self.assertEqual(d["bk_date"], "2027-05-02")  # 被折夜 = 第二晚

    def test_four_nights(self):
        rooms = [{"date": f"2027-05-0{i}", "room_names": ["海豚陽台二人房"]}
                 for i in range(1, 5)]
        prices = [{"date": f"2027-05-0{i}", "room": "海豚陽台二人房",
                   "price": "1700", "price_name": "淡季"} for i in range(1, 5)]
        out = pt.rule_discounts(rooms, prices)
        self.assertEqual(out[0]["rule_id"], "three_plus_nights_minus_300")
        self.assertEqual(out[0]["discount"], 1200)    # 300 x 4 晚 x 1 間
        self.assertEqual(out[0]["per"], 300)
        self.assertEqual(out[0]["nights"], 4)
        self.assertEqual(out[0]["per"], 300)
        self.assertEqual(out[0]["nights"], 4)
        self.assertEqual(out[0]["bk_date"], "2027-05-01")  # 不跳 -> 第一晚

    def test_two_rooms_qty(self):
        two = ["海豚陽台二人房", "海豚陽台二人房"]
        rooms = [{"date": "2027-05-01", "room_names": two},
                 {"date": "2027-05-02", "room_names": two}]
        out = pt.rule_discounts(rooms, _PRICES_2N)
        self.assertEqual(out[0]["qty"], 2)
        self.assertEqual(out[0]["discount"], 600)    # 300 x 1 晚 x 2 間

    def test_not_consecutive(self):
        rooms = [{"date": "2027-05-01", "room_names": ["海豚陽台二人房"]},
                 {"date": "2027-05-03", "room_names": ["海豚陽台二人房"]}]
        prices = [{"date": "2027-05-01", "room": "海豚陽台二人房",
                   "price": "1700", "price_name": "淡季"},
                  {"date": "2027-05-03", "room": "海豚陽台二人房",
                   "price": "1700", "price_name": "淡季"}]
        self.assertEqual(pt.rule_discounts(rooms, prices), [])

    def test_single_night(self):
        self.assertEqual(pt.rule_discounts(_ROOMS_2N[:1], _PRICES_2N[:1]), [])


if __name__ == "__main__":
    unittest.main()