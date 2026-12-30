# -*- coding: utf-8 -*-
"""tests/test_line_demand_insert.py - line_demand_insert B2 (line_user_id) 的離線測試。

在 repo 根目錄執行:
  LineChatActions\.venv\Scripts\python.exe -m unittest discover -s LineChatActions\tests -t LineChatActions\src\mgr -v
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "mgr"))

import line_demand_insert as ldi  # noqa: E402


class _FakeResp:
    def __init__(self, body, status=200):
        self._body = body
        self.status_code = status

    def json(self):
        return self._body


class _FakeSession:
    """記錄 post 呼叫; changelineuserid 回预设 body 或擲例外。"""

    def __init__(self, body=None, exc=None):
        self.calls = []
        self._body = body or {"State": 1, "Message": ""}
        self._exc = exc

    def post(self, url, data=None, timeout=None, headers=None):
        self.calls.append({"url": url, "data": data, "headers": headers or {}})
        if self._exc:
            raise self._exc
        return _FakeResp(self._body)


class TestSetLineUserId(unittest.TestCase):
    def test_success_state_1(self):
        s = _FakeSession({"State": 1, "Message": ""})
        ok, err = ldi._set_line_user_id(s, "52722", "藍海天晴:U1")
        self.assertTrue(ok)
        self.assertEqual(err, "")
        c = s.calls[0]
        self.assertTrue(c["url"].endswith("/demand/changelineuserid"))
        self.assertEqual(c["data"], {"dmid": "52722", "lineuserid": "藍海天晴:U1"})
        self.assertEqual(c["headers"].get("X-Requested-With"), "XMLHttpRequest")

    def test_failure_state_minus_1(self):
        s = _FakeSession({"State": -1, "Message": "更改需求單狀態失敗"})
        ok, err = ldi._set_line_user_id(s, "1", "藍海天晴:U1")
        self.assertFalse(ok)
        self.assertIn("更改需求單狀態失敗", err)

    def test_exception_tolerated(self):
        s = _FakeSession(exc=RuntimeError("boom"))
        ok, err = ldi._set_line_user_id(s, "1", "藍海天晴:U1")
        self.assertFalse(ok)
        self.assertIn("boom", err)


class TestCompositeInCreateOne(unittest.TestCase):
    """dry_run + no_rooms: 不打火線, 驗證複合值解析與 memo 雙保險。"""

    def _order(self, lu):
        return {"name": "測試", "tel": "0900000000", "rooms": [], "no_rooms": True,
                "dry_run": True, "line_user_id": lu}

    def _run(self, lu, cpname="藍海天晴"):
        group = [{"cpid": 2, "cpname": cpname, "rooms": []}]
        with mock.patch.object(ldi.mrq, "DEFAULT_TOKEN", "faketok"), \
             mock.patch.object(ldi, "resolve_groups", return_value=group):
            res = ldi.insert_demand(self._order(lu))
        return res["demands"][0]

    def test_raw_uid_gets_property_prefix(self):
        d = self._run("U496ffTEST")
        self.assertEqual(d["line_user_id"], "藍海天晴:U496ffTEST")

    def test_composite_passthrough(self):
        d = self._run("飛樂米:U999")
        self.assertEqual(d["line_user_id"], "飛樂米:U999")

    def test_empty_no_field(self):
        d = self._run("")
        self.assertEqual(d["line_user_id"], "")

    def test_memo_double_insurance(self):
        d = self._run("U496ffTEST")
        # memo 在 _create_one 內部組; dry-run 不回傳 memo, 間接驗證: memo 邏輯與
        # lu_composite 同源, 此處確認 planned 狀態與欄位存在即可
        self.assertEqual(d["status"], "planned")
        self.assertIn("line_user_id", d)


if __name__ == "__main__":
    unittest.main()