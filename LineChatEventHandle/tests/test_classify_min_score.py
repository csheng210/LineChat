r"""tests/test_classify_min_score.py - 分類規則: 1~11 類全部低於門檻 -> 第 12 類拉頂。

在 LineChatEventHandle 目錄執行:
  .venv\Scripts\python.exe -m unittest discover -s tests -v
"""
from __future__ import annotations

import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

import config  # noqa: E402

# chat_vllm_anlaysis 在 LineChatActions/src/py(僅標準函式庫, 可直接 import)。
_ACTIONS_PY = Path(str(config.ACTIONS_PY_DIR))
if str(_ACTIONS_PY) not in sys.path:
    sys.path.insert(0, str(_ACTIONS_PY))

try:
    import chat_vllm_anlaysis as anl  # noqa: E402
    HAS_ANL = True
except Exception:  # pragma: no cover
    anl = None
    HAS_ANL = False


@unittest.skipUnless(HAS_ANL, "chat_vllm_anlaysis 無法 import")
class TestApplyMinScoreRule(unittest.TestCase):
    def test_all_below_threshold_promotes_12(self):
        cls = [{"category": "6. 房間設施與房間備品與洗衣服務與打掃服務", "score": 65},
               {"category": "2. 房間價格與優惠方案", "score": 40},
               {"category": "12. 其他不屬於上面11個分類", "score": 10}]
        out = anl.apply_min_score_rule(cls, min_score=70)
        self.assertEqual(out[0]["category"], "12. 其他不屬於上面11個分類")
        self.assertEqual(out[0]["score"], 65)  # max(自身 10, 1~11 最高 65)
        self.assertEqual(len(out), 3)

    def test_sticker_11_above_threshold_kept(self):
        cls = [{"category": "6. 房間設施與房間備品與洗衣服務與打掃服務", "score": 30},
               {"category": "11. 聊天貼圖回覆", "score": 75}]
        out = anl.apply_min_score_rule(cls, min_score=70)
        # 11 類已達門檻 -> 規則不改動, 最高分為 11 類
        top = max(out, key=lambda x: anl._to_score(x.get("score")))
        self.assertEqual(top["category"], "11. 聊天貼圖回覆")

    def test_sticker_11_below_threshold_promotes_12(self):
        cls = [{"category": "6. 房間設施與房間備品與洗衣服務與打掃服務", "score": 40},
               {"category": "11. 聊天貼圖回覆", "score": 50}]
        out = anl.apply_min_score_rule(cls, min_score=70)
        self.assertEqual(out[0]["category"], "12. 其他不屬於上面11個分類")
        self.assertEqual(out[0]["score"], 50)  # max(自身 50, 1~11 最高 50)

    def test_top_above_threshold_kept(self):
        cls = [{"category": "1. 線上訂房與空房查詢與房間資訊", "score": 80},
               {"category": "12. 其他不屬於上面11個分類", "score": 30}]
        out = anl.apply_min_score_rule(cls, min_score=70)
        self.assertEqual(out[0]["category"], "1. 線上訂房與空房查詢與房間資訊")

    def test_boundary_equal_threshold_kept(self):
        cls = [{"category": "1. 線上訂房與空房查詢與房間資訊", "score": 70},
               {"category": "12. 其他不屬於上面11個分類", "score": 30}]
        out = anl.apply_min_score_rule(cls, min_score=70)
        self.assertEqual(out[0]["category"], "1. 線上訂房與空房查詢與房間資訊")

    def test_missing_12_appends(self):
        cls = [{"category": "6. 房間設施與房間備品與洗衣服務與打掃服務", "score": 55}]
        out = anl.apply_min_score_rule(cls, min_score=70)
        self.assertEqual(out[0]["category"], "12. 其他不屬於上面11個分類")
        self.assertEqual(out[0]["score"], 55)
        self.assertEqual(len(out), 2)

    def test_zero_disables_rule(self):
        cls = [{"category": "6. 房間設施與房間備品與洗衣服務與打掃服務", "score": 10}]
        out = anl.apply_min_score_rule(cls, min_score=0)
        self.assertEqual(out[0]["category"], "6. 房間設施與房間備品與洗衣服務與打掃服務")

    def test_empty_and_no_10_categories(self):
        self.assertEqual(anl.apply_min_score_rule([], min_score=70), [])
        cls = [{"category": "其他", "score": 90}]
        self.assertEqual(anl.apply_min_score_rule(cls, min_score=70), cls)

    def test_normalize_top_category_is_12(self):
        raw = json.dumps({
            "final_status": "等待回覆", "summary": "s", "pending_question": "q",
            "classification": [{"category": "6. 房間設施與房間備品與洗衣服務與打掃服務", "score": 60},
                               {"category": "12. 其他不屬於上面11個分類", "score": 20}]})
        cats = ["6. 房間設施與房間備品與洗衣服務與打掃服務", "12. 其他不屬於上面11個分類"]
        res = anl.normalize(raw, cats)
        self.assertTrue(res["parse_ok"])
        self.assertTrue(str(res["top_category"]["category"]).startswith("12"))

    def test_env_int_default_and_bad_value(self):
        with mock.patch.dict(os.environ, {"CLASSIFY_MIN_SCORE": "55"}):
            self.assertEqual(anl._env_int("CLASSIFY_MIN_SCORE", 70), 55)
        with mock.patch.dict(os.environ, {"CLASSIFY_MIN_SCORE": "abc"}):
            self.assertEqual(anl._env_int("CLASSIFY_MIN_SCORE", 70), 70)
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(anl._env_int("CLASSIFY_MIN_SCORE", 70), 70)


if __name__ == "__main__":
    unittest.main()
