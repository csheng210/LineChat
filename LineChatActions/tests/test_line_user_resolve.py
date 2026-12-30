# -*- coding: utf-8 -*-
"""tests/test_line_user_resolve.py - B4: chat檔 -> line_user_map -> userId 解析與传递。

在 repo 根目錄執行:
  LineChatActions\.venv\Scripts\python.exe -m unittest discover -s LineChatActions\tests -v
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src" / "py"))

import chat_vllm_suggest as cvs  # noqa: E402


def _mk_map(path: Path, entries: dict) -> Path:
    path.write_text(json.dumps(entries, ensure_ascii=False), "utf-8")
    return path


def _mk_chat(path: Path, account="澎湖民宿藍海天晴", person="陳玉芳") -> Path:
    path.write_text(json.dumps({"account": account, "person": person},
                               ensure_ascii=False), "utf-8")
    return path


class TestResolveLineUserId(unittest.TestCase):
    def test_exact_match(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            mp = _mk_map(d / "m.json", {"U1": {"user_id": "U1", "display_name": "陳玉芳",
                                               "hotelname": "藍海天晴", "last_seen": "2026-12-28"}})
            chat = _mk_chat(d / "澎湖民宿藍海天晴-2026_12_28-陳玉芳.json")
            self.assertEqual(cvs.resolve_line_user_id(chat, map_file=mp), "U1")

    def test_substring_hotel(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            mp = _mk_map(d / "m.json", {"U1": {"user_id": "U1", "display_name": "陳玉芳",
                                               "hotelname": "飛樂米", "last_seen": "2026-12-28"}})
            chat = _mk_chat(d / "x.json", account="飛樂米|澎湖民宿", person="陳玉芳b")
            self.assertEqual(cvs.resolve_line_user_id(chat, map_file=mp), "U1")

    def test_previous_names(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            mp = _mk_map(d / "m.json", {"U1": {"user_id": "U1", "display_name": "陳小鈞",
                                               "previous_names": ["小陳"],
                                               "hotelname": "藍海天晴", "last_seen": "x"}})
            chat = _mk_chat(d / "x.json", person="小陳")
            self.assertEqual(cvs.resolve_line_user_id(chat, map_file=mp), "U1")

    def test_multi_hits_latest_wins(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            mp = _mk_map(d / "m.json", {
                "U1": {"user_id": "U1", "display_name": "雅君", "hotelname": "飛樂米",
                       "last_seen": "2026-01-01"},
                "U2": {"user_id": "U2", "display_name": "雅君", "hotelname": "飛樂米",
                       "last_seen": "2026-12-01"}})
            chat = _mk_chat(d / "x.json", account="飛樂米", person="雅君")
            self.assertEqual(cvs.resolve_line_user_id(chat, map_file=mp), "U2")

    def test_no_map_or_no_hit(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            chat = _mk_chat(d / "x.json")
            self.assertEqual(cvs.resolve_line_user_id(chat, map_file=d / "none.json"), "")
            mp = _mk_map(d / "m.json", {"U1": {"user_id": "U1", "display_name": "别人",
                                               "hotelname": "藍海天晴", "last_seen": "x"}})
            self.assertEqual(cvs.resolve_line_user_id(chat, map_file=mp), "")

    def test_filename_fallback(self):
        """chat JSON 讀不到 account/person 時用檔名解析。"""
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            mp = _mk_map(d / "m.json", {"U1": {"user_id": "U1", "display_name": "陳玉芳",
                                               "hotelname": "藍海天晴", "last_seen": "x"}})
            chat = d / "澎湖民宿藍海天晴-2026_12_28-陳玉芳.json"
            chat.write_text("not json", "utf-8")
            self.assertEqual(cvs.resolve_line_user_id(chat, map_file=mp), "U1")

    def test_unread_event_list_direct_id(self):
        """未讀事件檔(list): line_user.id 直接取用, 不需 map。"""
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            events = [
                {"event": "LINEUSER_SENEED_MESSAGE",
                 "line_user": {"id": "Uabc", "name": "陳建聖", "hotelname": "藍海天晴"},
                 "message": {"content": "hi"}, "timestamp": "2026-12-30 14:13"},
            ]
            chat = d / "澎湖民宿藍海天晴-陳建聖b.json"
            chat.write_text(json.dumps(events, ensure_ascii=False), "utf-8")
            # map 不存在也應取到 id
            self.assertEqual(
                cvs.resolve_line_user_id(chat, map_file=d / "none.json"), "Uabc")

    def test_unread_event_list_no_id_map_fallback(self):
        """未讀事件檔無 id 時, 用 line_user.name/hotelname 查 map。"""
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            mp = _mk_map(d / "m.json", {"U9": {"user_id": "U9", "display_name": "陳建聖",
                                               "hotelname": "藍海天晴", "last_seen": "x"}})
            events = [{"event": "E", "line_user": {"id": "", "name": "陳建聖",
                                                   "hotelname": "藍海天晴"}}]
            chat = d / "澎湖民宿藍海天晴-陳建聖.json"
            chat.write_text(json.dumps(events, ensure_ascii=False), "utf-8")
            self.assertEqual(cvs.resolve_line_user_id(chat, map_file=mp), "U9")


class TestCollectReferencesPassthrough(unittest.TestCase):
    def test_line_user_id_passed_to_agent(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            rag = d / "rag"
            rag.mkdir()
            (rag / "maps.json").write_text(json.dumps(
                {"測試分類": {"agent": "room_booking_agent"}}), "utf-8")
            (rag / "agents.json").write_text(json.dumps(
                {"room_booking_agent": "http://127.0.0.1:9/api/room/booking"}), "utf-8")
            with mock.patch.object(cvs, "call_agent_data",
                                   return_value=("ref text", "", {"state": "confirm"})) as m:
                refs = cvs.collect_references(
                    [{"category": "測試分類", "score": 90}], rag_dir=rag,
                    line_user_id="U496fTEST")
            self.assertTrue(refs)
            self.assertEqual(m.call_args.kwargs.get("line_user_id"), "U496fTEST")

    def test_call_agent_data_body(self):
        captured = {}

        class _Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return b'{"report": "x"}'

        def fake_urlopen(req, timeout=None):
            captured["body"] = json.loads(req.data.decode("utf-8"))
            return _Resp()

        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            cvs.call_agent_data("http://x/api", "p", line_user_id="U1")
        self.assertEqual(captured["body"].get("line_user_id"), "U1")


if __name__ == "__main__":
    unittest.main()