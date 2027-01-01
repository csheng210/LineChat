# -*- coding: utf-8 -*-
"""tests/test_collect_references_plan_card.py - collect_references: travel_agent 狀態1 plan_card 接線。

在 repo 根目錄執行:
  LineChatActions\.venv\Scripts\python.exe -m unittest discover -s LineChatActions\tests -v
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src" / "py"))

import chat_vllm_suggest as cvs  # noqa: E402

CAT = "10. 澎湖行程推薦與澎湖租車與代訂船票與代訂機票"
_URL = "http://127.0.0.1:8201/api/travel/consult"


def _run(adata, text="計畫書文字"):
    with mock.patch.object(cvs, "load_maps", return_value=({}, Path("."), {})), \
         mock.patch.object(cvs, "resolve_map_entry",
                           return_value={"agent": "travel_agent",
                                         "format": "flex_general_card.py"}), \
         mock.patch.object(cvs, "resolve_agent_url", return_value=_URL), \
         mock.patch.object(cvs, "build_agent_prompt", return_value="p"), \
         mock.patch.object(cvs, "call_agent_data", return_value=(text, None, adata)):
        return cvs.collect_references([{"category": CAT, "score": 90}],
                                      line_user_id="U6bc")


class TestCollectReferencesPlanCard(unittest.TestCase):
    def test_plan_card_switches_format(self):
        card = {"dmid": 52726, "days_count": 4, "days": [{"day": 1}]}
        refs = _run({"state": "1", "category": "plan", "mode": "", "resolve": "",
                     "reply": "計畫書文字", "plan_card": card})
        self.assertEqual(len(refs), 1)
        rec = refs[0]
        self.assertEqual(rec["origin"], "agent")
        self.assertEqual(rec["agent_state"], "1")
        self.assertEqual(rec["format"], "flex_travel_plan_card.py")
        self.assertEqual(rec["plan_card"], card)

    def test_no_plan_card_keeps_default_format(self):
        refs = _run({"state": "3", "category": "catalog", "mode": "catalog",
                     "resolve": "", "reply": "型錄清單"})
        rec = refs[0]
        self.assertEqual(rec["format"], "flex_general_card.py")
        self.assertNotIn("plan_card", rec)

    def test_malformed_plan_card_ignored(self):
        refs = _run({"state": "1", "reply": "x", "plan_card": "not a dict"})
        rec = refs[0]
        self.assertEqual(rec["format"], "flex_general_card.py")
        self.assertNotIn("plan_card", rec)


if __name__ == "__main__":
    unittest.main()
