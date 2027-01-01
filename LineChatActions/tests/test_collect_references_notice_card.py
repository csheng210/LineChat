# -*- coding: utf-8 -*-
"""tests/test_collect_references_notice_card.py - collect_references: travel_agent 狀態2 notice_card 接線。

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


def _run(adata, text="通知訊息文字"):
    with mock.patch.object(cvs, "load_maps", return_value=({}, Path("."), {})), \
         mock.patch.object(cvs, "resolve_map_entry",
                           return_value={"agent": "travel_agent",
                                         "format": "flex_general_card.py"}), \
         mock.patch.object(cvs, "resolve_agent_url", return_value=_URL), \
         mock.patch.object(cvs, "build_agent_prompt", return_value="p"), \
         mock.patch.object(cvs, "call_agent_data", return_value=(text, None, adata)):
        return cvs.collect_references([{"category": CAT, "score": 90}],
                                      line_user_id="U6bc")


class TestCollectReferencesNoticeCard(unittest.TestCase):
    def test_notice_card_switches_format(self):
        card = {"dmid": 52726, "day": 1, "date": "2027-06-05",
                "title": "D1 6/5", "blocks": [{"item": "x"}]}
        refs = _run({"state": "2", "category": "notice", "mode": "", "resolve": "",
                     "reply": "通知訊息文字", "notice_card": card})
        self.assertEqual(len(refs), 1)
        rec = refs[0]
        self.assertEqual(rec["origin"], "agent")
        self.assertEqual(rec["agent_state"], "2")
        self.assertEqual(rec["format"], "flex_travel_notice_card.py")
        self.assertEqual(rec["notice_card"], card)

    def test_no_notice_card_keeps_default_format(self):
        refs = _run({"state": "3", "category": "catalog", "mode": "catalog",
                     "resolve": "", "reply": "型錄清單"})
        rec = refs[0]
        self.assertEqual(rec["format"], "flex_general_card.py")
        self.assertNotIn("notice_card", rec)

    def test_malformed_notice_card_ignored(self):
        refs = _run({"state": "2", "reply": "x", "notice_card": "not a dict"})
        rec = refs[0]
        self.assertEqual(rec["format"], "flex_general_card.py")
        self.assertNotIn("notice_card", rec)


if __name__ == "__main__":
    unittest.main()
