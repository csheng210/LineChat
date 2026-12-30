# -*- coding: utf-8 -*-
"""test_demand_link_lib.py - C2 聊天檔 -> userId -> mgr 需求單 的邏輯測試。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock
from fastapi import HTTPException

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from lib import demand_link_lib as dll  # noqa: E402


class TestHotelVariants(unittest.TestCase):
    def test_basic(self):
        v = dll._hotel_variants("澎湖民宿藍海天晴")
        self.assertIn("澎湖民宿藍海天晴", v)
        self.assertIn("藍海天晴", v)

    def test_pipe_account(self):
        v = dll._hotel_variants("飛樂米|澎湖民宿")
        self.assertIn("飛樂米", v)
        self.assertIn("飛樂米|澎湖民宿", v)

    def test_no_duplicates(self):
        v = dll._hotel_variants("藍海天晴")
        self.assertEqual(v.count("藍海天晴"), 1)


class TestDemandsForChat(unittest.TestCase):
    def _fake_cvs(self, uid):
        class _Cvs:
            @staticmethod
            def resolve_line_user_id(path, chat_dir=None, map_file=None):
                return uid
        return _Cvs()

    def test_variant_fallback(self):
        rows = [{"dmid": 9, "contact": "郭紫潔", "company": "藍海天晴"}]
        calls = []

        def fake_fetch(composite, timeout=25.0):
            calls.append(composite)
            return rows if composite == "藍海天晴:U9" else []

        with mock.patch.object(dll.chat_lib, "_chat_path", return_value=Path("x.json")), \
             mock.patch.object(dll, "_resolve_actions_suggest",
                               return_value=self._fake_cvs("U9")), \
             mock.patch.object(dll, "_load_map", return_value={
                 "U9": {"hotelname": "澎湖民宿藍海天晴"}}), \
             mock.patch.object(dll, "_fetch_demands", side_effect=fake_fetch):
            r = dll.demands_for_chat("澎湖民宿藍海天晴-2026_12_28-郭紫潔.json")
        self.assertEqual(r["userId"], "U9")
        self.assertEqual(r["composite"], "藍海天晴:U9")
        self.assertEqual(r["demands"], rows)
        self.assertEqual(calls[0], "澎湖民宿藍海天晴:U9")  # 原值先試, 變體補上

    def test_no_uid(self):
        with mock.patch.object(dll.chat_lib, "_chat_path", return_value=Path("x.json")), \
             mock.patch.object(dll, "_resolve_actions_suggest",
                               return_value=self._fake_cvs("")):
            r = dll.demands_for_chat("x.json")
        self.assertEqual(r["userId"], "")
        self.assertEqual(r["demands"], [])
        self.assertTrue(r["note"])

    def test_uid_but_no_demands(self):
        with mock.patch.object(dll.chat_lib, "_chat_path", return_value=Path("x.json")), \
             mock.patch.object(dll, "_resolve_actions_suggest",
                               return_value=self._fake_cvs("U9")), \
             mock.patch.object(dll, "_load_map", return_value={
                 "U9": {"hotelname": "藍海天晴"}}), \
             mock.patch.object(dll, "_fetch_demands", return_value=[]):
            r = dll.demands_for_chat("x.json")
        self.assertEqual(r["userId"], "U9")
        self.assertEqual(r["demands"], [])
        self.assertTrue(r["note"])

    def test_no_cvs_module(self):
        with mock.patch.object(dll.chat_lib, "_chat_path", return_value=Path("x.json")), \
             mock.patch.object(dll, "_resolve_actions_suggest", return_value=None):
            r = dll.demands_for_chat("x.json")
        self.assertEqual(r["userId"], "")


class TestDemandBilling(unittest.TestCase):
    """C2+: demand_billing 確定性消費明細 (mock svc125 api 層)."""

    def test_ok(self):
        fake = {"dmid": 52728, "company": "藍海天晴", "contact": "陳建聖"}
        with mock.patch.object(dll.demand_billing_api, "build_billing_summary", return_value=fake), \
             mock.patch.object(dll.demand_billing_api, "format_report", return_value="明細文字"):
            r = dll.demand_billing(52728)
        self.assertEqual(r["dmid"], 52728)
        self.assertEqual(r["text"], "明細文字")
        self.assertEqual(r["company"], "藍海天晴")
        self.assertEqual(r["contact"], "陳建聖")

    def test_billing_error_502(self):
        with mock.patch.object(dll.demand_billing_api, "build_billing_summary",
                               side_effect=dll.demand_billing_api.DemandBillingError("svc down")):
            with self.assertRaises(HTTPException) as cm:
                dll.demand_billing(1)
        self.assertEqual(cm.exception.status_code, 502)
        self.assertIn("svc125", cm.exception.detail)

    def test_unexpected_error_502(self):
        with mock.patch.object(dll.demand_billing_api, "build_billing_summary",
                               side_effect=RuntimeError("boom")):
            with self.assertRaises(HTTPException) as cm:
                dll.demand_billing(1)
        self.assertEqual(cm.exception.status_code, 502)


if __name__ == "__main__":
    unittest.main()

class TestResolveComposite(unittest.TestCase):
    def test_composite(self):
        class _Cvs:
            @staticmethod
            def resolve_line_user_id(path, chat_dir=None, map_file=None):
                return "Ux"
        with mock.patch.object(dll, "_resolve_actions_suggest", return_value=_Cvs()), \
             mock.patch.object(dll, "_load_map", return_value={"Ux": {"hotelname": "藍海天晴"}}), \
             mock.patch.object(dll.chat_lib, "_chat_path", return_value=Path("x.json")):
            r = dll.resolve_composite("f.json")
        self.assertEqual(r["composite"], "藍海天晴:Ux")

    def test_no_uid(self):
        with mock.patch.object(dll, "_resolve_actions_suggest", return_value=None), \
             mock.patch.object(dll.chat_lib, "_chat_path", return_value=Path("x.json")):
            r = dll.resolve_composite("f.json")
        self.assertEqual(r["userId"], "")
        self.assertIn("note", r)


class TestLinkDemand(unittest.TestCase):
    def test_post_payload(self):
        resp = mock.Mock(status_code=200)
        resp.json.return_value = {"State": True}
        with mock.patch.object(dll, "resolve_composite",
                               return_value={"userId": "Ux", "composite": "藍海天晴:Ux"}), \
             mock.patch.object(dll, "_token", return_value="tok"), \
             mock.patch.object(dll.requests, "post", return_value=resp) as m:
            r = dll.link_demand_to_chat("f.json", 52728)
        self.assertTrue(r["ok"])
        _a, kwargs = m.call_args
        self.assertEqual(kwargs["data"]["dmid"], 52728)
        self.assertEqual(kwargs["data"]["lineuserid"], "藍海天晴:Ux")

    def test_no_uid_raises(self):
        with mock.patch.object(dll, "resolve_composite",
                               return_value={"userId": "", "note": "no map"}):
            with self.assertRaises(HTTPException):
                dll.link_demand_to_chat("f.json", 1)


class TestSearchDemandsUi(unittest.TestCase):
    def test_empty(self):
        r = dll.search_demands_ui("  ")
        self.assertEqual(r["rows"], [])

    def test_rows(self):
        with mock.patch.object(dll.demand_api, "search_demands", return_value=[{"dmid": 1}]):
            r = dll.search_demands_ui("陳")
        self.assertEqual(r["rows"], [{"dmid": 1}])
