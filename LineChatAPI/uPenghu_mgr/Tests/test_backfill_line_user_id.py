# -*- coding: utf-8 -*-
"""test_backfill_line_user_id.py - C1 回填腳本的純邏輯測試 (mock 搜尋/取單)。"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from uPenghu_mgr.api_clients import backfill_line_user_id as bf  # noqa: E402


def _mk_map(path: Path, entries: dict) -> Path:
    path.write_text(json.dumps(entries, ensure_ascii=False), "utf-8")
    return path


def _row(dmid, contact, company):
    return {"dmid": dmid, "contact": contact, "company": company,
            "tel": "", "start": "", "end": "", "state": ""}


class TestPlanBackfill(unittest.TestCase):
    def _run(self, entries, rows_by_name, existing=None):
        existing = existing or {}
        with tempfile.TemporaryDirectory() as d:
            mp = _mk_map(Path(d) / "m.json", entries)
            def fake_search(keyword, token="", timeout=25.0):
                return rows_by_name.get(keyword, [])
            def fake_fetch(dmid, contact):
                lu = existing.get(dmid, "")
                return {"LineUserId": lu}
            with mock.patch.object(bf.demand_api, "search_demands", side_effect=fake_search):
                return bf.plan_backfill(mp, fetch_row=fake_fetch)

    def test_exact_match_fills_composite(self):
        plan = self._run(
            {"U9": {"user_id": "U9", "display_name": "郭紫潔",
                    "hotelname": "藍海天晴", "last_seen": "x"}},
            {"郭紫潔": [_row(52662, "郭紫潔", "藍海天晴")]})
        self.assertEqual(len(plan["matches"]), 1)
        self.assertEqual(plan["matches"][0]["composite"], "藍海天晴:U9")

    def test_fuzzy_contact_skipped(self):
        plan = self._run(
            {"U9": {"user_id": "U9", "display_name": "郭紫潔",
                    "hotelname": "藍海天晴", "last_seen": "x"}},
            {"郭紫潔": [_row(1, "郭紫潔芳", "藍海天晴")]})
        self.assertEqual(plan["matches"], [])

    def test_hotel_mismatch_skipped(self):
        plan = self._run(
            {"U9": {"user_id": "U9", "display_name": "陳建聖",
                    "hotelname": "藍海天晴", "last_seen": "x"}},
            {"陳建聖": [_row(2, "陳建聖", "藍海風晴")]})
        self.assertEqual(plan["matches"], [])

    def test_existing_lineuserid_skipped(self):
        plan = self._run(
            {"U9": {"user_id": "U9", "display_name": "郭紫潔",
                    "hotelname": "藍海天晴", "last_seen": "x"}},
            {"郭紫潔": [_row(52662, "郭紫潔", "藍海天晴")]},
            existing={52662: "藍海天晴:Uother"})
        self.assertEqual(plan["matches"], [])

    def test_previous_names_matched(self):
        plan = self._run(
            {"U9": {"user_id": "U9", "display_name": "新名",
                    "previous_names": ["舊名"], "hotelname": "藍海天晴",
                    "last_seen": "x"}},
            {"舊名": [_row(3, "舊名", "澎湖民宿藍海天晴")]})
        self.assertEqual(len(plan["matches"]), 1)

    def test_ambiguous_latest_wins(self):
        plan = self._run(
            {"Ua": {"user_id": "Ua", "display_name": "同名",
                    "hotelname": "藍海天晴", "last_seen": "2026-01-01"},
             "Ub": {"user_id": "Ub", "display_name": "同名",
                    "hotelname": "藍海天晴", "last_seen": "2026-06-01"}},
            {"同名": [_row(4, "同名", "藍海天晴")]})
        self.assertEqual(len(plan["matches"]), 1)
        self.assertEqual(plan["matches"][0]["userId"], "Ub")
        self.assertEqual(len(plan["ambiguous"]), 1)


if __name__ == "__main__":
    unittest.main()