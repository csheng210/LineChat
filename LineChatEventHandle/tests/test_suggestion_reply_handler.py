r"""tests/test_suggestion_reply_handler.py - SuggestionReplyHandler 的純邏輯測試 (不打網路/LINE)。

在 LineChatEventHandle 目錄執行:
  .venv\Scripts\python.exe -m unittest discover -s tests -v
"""
from __future__ import annotations

import json
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

import config  # noqa: E402
from handlers.suggestion_reply_handler import (  # noqa: E402
    SuggestionReplyHandler, build_line_message,
)

SUG = {
    "hotelname": "藍海天晴", "name": "王小明",
    "content": "你好, 想問 2/17 还有房吗?",
    "reply": "您好, 2/17 尚有空房, 歡迎線上訂。",
    "ok": True, "basis": [], "caveat": None,
    "chat_file": "藍海天晴-2027-02-16-王小明.json", "error": None,
}
EVENT = {"source": "LineChatEventHandle", "at": "2027-01-01T10:00:00+08:00",
         "count": 1, "suggestions": [SUG]}


class TestBuildLineMessage(unittest.TestCase):
    def test_includes_required_fields(self):
        msg = build_line_message(SUG)
        for s in ("藍海天晴", "王小明", "2/17", "尚有空房"):
            self.assertIn(s, msg)
        self.assertIn("民宿名稱: 藍海天晴", msg)
        self.assertIn("客戶名稱: 王小明", msg)
        self.assertIn("客戶最新訊息: 你好, 想問 2/17 还有房吗?", msg)
        self.assertIn("建議回覆: 您好, 2/17 尚有空房, 歡迎線上訂。", msg)

    def test_empty_content_and_reply_fallbacks(self):
        msg = build_line_message({"hotelname": "H", "name": "P",
                                  "content": "", "reply": "", "error": "boom"})
        self.assertIn("客戶最新訊息: (無)", msg)
        self.assertIn("(產出失敗: boom)", msg)

    def test_long_fields_truncated(self):
        sug = dict(SUG, content="x" * 500, reply="y" * 500)
        msg = build_line_message(sug)
        self.assertIn("x" * 300 + "...", msg)
        self.assertIn("y" * 300 + "...", msg)
        self.assertNotIn("x" * 301, msg)

    def test_missing_names_fallback(self):
        msg = build_line_message({"content": "hi", "reply": "yo"})
        self.assertIn("民宿名稱: ?", msg)
        self.assertIn("客戶名稱: ?", msg)


class TestHandlerDispatch(unittest.TestCase):
    def _handler(self) -> SuggestionReplyHandler:
        return SuggestionReplyHandler(producer=None, topics=[config.TOPIC_REPLY_OUT])

    def test_topics(self):
        h = self._handler()
        self.assertEqual(h.topics, [config.TOPIC_REPLY_OUT])

    def test_process_sends_one_line_per_suggestion_in_order(self):
        h = self._handler()
        sent = []
        h._send_line = lambda text: sent.append(text)
        sug2 = dict(SUG, hotelname="藍海風晴", name="陳大")
        with mock.patch.object(config, "ALERT_LINE_RECIPIENT", "管理者"):
            h._process([SUG, sug2])
        self.assertEqual(len(sent), 2)
        self.assertIn("王小明", sent[0])
        self.assertIn("陳大", sent[1])

    def test_process_empty_recipient_skips(self):
        h = self._handler()
        h._send_line = mock.Mock()
        with mock.patch.object(config, "ALERT_LINE_RECIPIENT", ""):
            h._process([SUG])
        h._send_line.assert_not_called()

    def test_ingest_decodes_bytes_and_dispatches(self):
        h = self._handler()
        got = []
        h._process = lambda sugs: got.append(sugs)
        raw = json.dumps(EVENT, ensure_ascii=False).encode("utf-8")
        h.ingest(raw, config.TOPIC_REPLY_OUT)
        deadline = time.time() + 3
        while not got and time.time() < deadline:
            time.sleep(0.05)
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0][0]["name"], "王小明")

    def test_ingest_bad_value_no_raise(self):
        h = self._handler()
        h._process = mock.Mock()
        h.ingest(b"\xff\xfe not json", config.TOPIC_REPLY_OUT)
        time.sleep(0.1)
        h._process.assert_not_called()

    def test_ingest_empty_suggestions_skipped(self):
        h = self._handler()
        h._process = mock.Mock()
        h.ingest(json.dumps({"count": 0, "suggestions": []}), config.TOPIC_REPLY_OUT)
        time.sleep(0.1)
        h._process.assert_not_called()

    def test_flush_noop(self):
        h = self._handler()
        h.flush_due()
        h.flush_all()


if __name__ == "__main__":
    unittest.main()
