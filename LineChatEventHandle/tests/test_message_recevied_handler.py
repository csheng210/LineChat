r"""tests/test_message_recevied_handler.py - MessageReceviedHandler 的純邏輯測試 (不打網路/vLLM)。

在 LineChatEventHandle 目錄執行:
  .venv\Scripts\python.exe -m unittest discover -s tests -v
"""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

import config  # noqa: E402
import handlers.message_recevied_handler as mrh  # noqa: E402
from handlers.message_recevied_handler import (  # noqa: E402
    MessageReceviedHandler, _parse_pairs,
)

EVENT = {
    "source": "LineChatEventHandle",
    "topics": ["events-line-message"],
    "ok": True,
    "unreadFiles": ["藍海天晴-王小明.json", "藍海風晴-陳大.json"],
    "matches": [
        {"hotelname": "藍海天晴", "name": "王小明", "content": "第一則", "chat_file": "a.json"},
        {"hotelname": "藍海天晴", "name": "王小明", "content": "最新的一則", "chat_file": "a.json"},
    ],
}


class TestParsePairs(unittest.TestCase):
    def test_content_from_matches_last_wins(self):
        pairs = _parse_pairs(EVENT)
        self.assertEqual([(p["hotelname"], p["name"]) for p in pairs],
                         [("藍海天晴", "王小明"), ("藍海風晴", "陳大")])
        self.assertEqual(pairs[0]["content"], "最新的一則")
        self.assertEqual(pairs[1]["content"], "")

    def test_dedup_preserves_order(self):
        ev = dict(EVENT, unreadFiles=["藍海天晴-王小明.json", "藍海風晴-陳大.json",
                                      "藍海天晴-王小明.json"])
        pairs = _parse_pairs(ev)
        self.assertEqual([(p["hotelname"], p["name"]) for p in pairs],
                         [("藍海天晴", "王小明"), ("藍海風晴", "陳大")])

    def test_line_user_fallback(self):
        ev = {"unreadFiles": [], "line_user": {"hotelname": "藍海風晴", "name": "陳大"}}
        pairs = _parse_pairs(ev)
        self.assertEqual(pairs, [{"hotelname": "藍海風晴", "name": "陳大", "content": ""}])

    def test_bad_value_returns_empty(self):
        self.assertEqual(_parse_pairs(b"\xff\xfe bad"), [])
        self.assertEqual(_parse_pairs(None), [])

    def test_bytes_input(self):
        pairs = _parse_pairs(json.dumps(EVENT, ensure_ascii=False).encode("utf-8"))
        self.assertEqual(pairs[0]["content"], "最新的一則")


class FakeProducer:
    def __init__(self):
        self.sent = []

    def send(self, topic, key=None, value=None):
        self.sent.append((topic, value))

    def flush(self):
        pass


class FakeSuggest:
    def __init__(self, exc=None):
        self.exc = exc
        self.calls = []

    def suggest_reply_by_person(self, hotelname, name, **kwargs):
        self.calls.append((hotelname, name))
        if self.exc:
            raise self.exc
        return ({"ok": True, "parse_ok": True, "reply": f"回覆給{name}",
                 "basis": ["history"], "chat_file": f"{hotelname}-{name}.json"}, "", {})


class TestFlush(unittest.TestCase):
    def _handler(self, suggest) -> MessageReceviedHandler:
        prod = FakeProducer()
        h = MessageReceviedHandler(producer=prod, topics=[config.TOPIC_MESSAGE_OUT])
        h._prod = prod
        with mock.patch.object(mrh, "_load_suggest", return_value=suggest):
            h.ingest(EVENT, config.TOPIC_MESSAGE_OUT)
            h._due_at = 0
            h.flush_due()
        return h

    def test_publish_includes_content_and_reply(self):
        h = self._handler(FakeSuggest())
        self.assertEqual(len(h._prod.sent), 1)
        topic, value = h._prod.sent[0]
        self.assertEqual(topic, config.TOPIC_REPLY_OUT)
        payload = json.loads(value)
        self.assertEqual(payload["count"], 2)
        s0 = payload["suggestions"][0]
        self.assertEqual(s0["hotelname"], "藍海天晴")
        self.assertEqual(s0["name"], "王小明")
        self.assertEqual(s0["content"], "最新的一則")
        self.assertEqual(s0["reply"], "回覆給王小明")
        self.assertTrue(s0["ok"])

    def test_suggest_exception_recorded_not_raised(self):
        h = self._handler(FakeSuggest(exc=RuntimeError("vLLM 掛了")))
        payload = json.loads(h._prod.sent[0][1])
        s0 = payload["suggestions"][0]
        self.assertFalse(s0["ok"])
        self.assertIn("vLLM 掛了", s0["error"])
        self.assertEqual(s0["content"], "最新的一則")

    def test_load_suggest_failure_skips_batch(self):
        prod = FakeProducer()
        h = MessageReceviedHandler(producer=prod, topics=[config.TOPIC_MESSAGE_OUT])
        with mock.patch.object(mrh, "_load_suggest", return_value=None):
            h.ingest(EVENT, config.TOPIC_MESSAGE_OUT)
            h._due_at = 0
            h.flush_due()
        self.assertEqual(prod.sent, [])


if __name__ == "__main__":
    unittest.main()
