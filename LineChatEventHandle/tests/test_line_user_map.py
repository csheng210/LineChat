r"""tests/test_line_user_map.py - line_user_map 累積器的純邏輯測試 + handler 掛入測試。

在 LineChatEventHandle 目錄執行:
  .venv\Scripts\python.exe -m unittest discover -s tests -v
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from unittest import mock

import config
from handlers.line_message_handler import LineMessageHandler, _parse_message  # noqa: E402
from line_user_map import LineUserMap  # noqa: E402

SAMPLE_EVENT = json.dumps({
    "event": "LINEUSER_SENEED_MESSAGE",
    "line_user": {"id": "U496ff42f29872b90dc8ffd912ccc124f",
                  "name": "陳玉芳", "hotelname": "藍海天晴"},
    "message": {"content": "天晴的位置", "reply_token": "rt1",
                "send_time": "2026-12-28 16:34"},
    "timestamp": "2026-12-28 16:34",
}, ensure_ascii=False)


class TestRecordSaveLoad(unittest.TestCase):
    def test_roundtrip(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "line_user_map.json"
            m = LineUserMap(p)
            self.assertTrue(m.record("U1", "陳玉芳", "藍海天晴", ts="2026-12-28T16:34:00+08:00"))
            self.assertTrue(m.save())
            m2 = LineUserMap.load(p)
            e = m2.get("U1")
            self.assertEqual(e["display_name"], "陳玉芳")
            self.assertEqual(e["hotelname"], "藍海天晴")
            self.assertEqual(e["first_seen"], "2026-12-28T16:34:00+08:00")
            self.assertEqual(e["message_count"], 1)

    def test_empty_uid_rejected(self):
        m = LineUserMap(Path("nonexistent.json"))
        self.assertFalse(m.record("", "某人", "某民宿"))
        self.assertFalse(m.record(None))

    def test_rename_keeps_previous_names(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "m.json"
            m = LineUserMap(p)
            m.record("U1", "小陳", "藍海天晴")
            m.record("U1", "陳小鈞", "藍海天晴")
            m.save()
            m2 = LineUserMap.load(p)
            e = m2.get("U1")
            self.assertEqual(e["display_name"], "陳小鈞")
            self.assertEqual(e["previous_names"], ["小陳"])
            self.assertEqual(e["message_count"], 2)
            # 舊名仍查得到
            hits = m2.find_by_person("藍海天晴", "小陳")
            self.assertEqual([h["user_id"] for h in hits], ["U1"])

    def test_save_skips_when_clean(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "m.json"
            m = LineUserMap(p)
            m.record("U1", "甲", "藍海天晴")
            self.assertTrue(m.save())
            self.assertFalse(m.save())  # 無變動不重写

    def test_corrupt_file_tolerated(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "m.json"
            p.write_text("{not json", "utf-8")
            m = LineUserMap.load(p)
            self.assertEqual(m.find_by_person("藍海天晴", "任何人"), [])


class TestFindByPerson(unittest.TestCase):
    def _map(self):
        m = LineUserMap(Path("unused.json"))
        m.record("U1", "陳玉芳", "藍海天晴")
        m.record("U2", "陳玉芳", "澎湖民宿藍海天晴")
        m.record("U3", "王小明", "飛樂米")
        m.record("U4", "雅君", "飛樂米_澎湖民宿")
        return m

    def test_substring_hotel_and_latest_first(self):
        hits = self._map().find_by_person("藍海天晴", "陳玉芳")
        self.assertEqual({h["user_id"] for h in hits}, {"U1", "U2"})

    def test_same_name_different_users_all_returned(self):
        """同名不同人: 全部回傳, 由呼叫端標 ambiguous。"""
        hits = self._map().find_by_person("藍海天晴", "陳玉芳")
        self.assertEqual(len(hits), 2)

    def test_person_substring(self):
        hits = self._map().find_by_person("飛樂米", "雅君b")
        self.assertEqual([h["user_id"] for h in hits], ["U4"])

    def test_empty_inputs(self):
        m = self._map()
        self.assertEqual(m.find_by_person("", "陳玉芳"), [])
        self.assertEqual(m.find_by_person("藍海天晴", ""), [])

    def test_no_cross_hotel(self):
        self.assertEqual(self._map().find_by_person("飛樂米", "陳玉芳"), [])


class TestComposite(unittest.TestCase):
    def test_format(self):
        self.assertEqual(LineUserMap.composite("藍海天晴", "U1"), "藍海天晴:U1")


class TestHandlerFlushAccumulates(unittest.TestCase):
    """_flush 會把每則事件的 line_user 記入 map 並落盤。"""

    def _run_flush(self, tmp: Path):
        cfg_patches = {
            "LINE_USER_MAP_FILE": tmp / "line_user_map" / "line_user_map.json",
            "CHAT_HISTORY_DIR": tmp / "chat_history",
            "CHAT_LINE_MESSAGE_UNREAD_DIR": tmp / "unread",
        }
        (tmp / "chat_history").mkdir(parents=True, exist_ok=True)
        import time as _time
        _ms = int(_time.time() * 1000)
        fake_sync_result = {
            "finished_at": _ms,          # _iso 吃 epoch millis
            "started_at": _ms - 60000,
            "duration_ms": 60000,
            "summary": {},
        }
        with mock.patch.multiple(config, **cfg_patches), \
             mock.patch("handlers.line_message_handler.trigger_sync_once",
                        return_value=fake_sync_result):
            producer = mock.MagicMock()
            h = LineMessageHandler(producer, ["events-line-message"])
            parsed = _parse_message(SAMPLE_EVENT)
            self.assertIsNotNone(parsed)
            h.on_ingest(SAMPLE_EVENT.encode("utf-8"), "events-line-message")
            h._flush()
            out = cfg_patches["LINE_USER_MAP_FILE"]
            self.assertTrue(out.exists(), "line_user_map.json 應已落盤")
            data = json.loads(out.read_text("utf-8"))
            e = data.get("U496ff42f29872b90dc8ffd912ccc124f")
            self.assertIsNotNone(e)
            self.assertEqual(e["display_name"], "陳玉芳")
            self.assertEqual(e["hotelname"], "藍海天晴")
            self.assertEqual(e["message_count"], 1)

    def test_flush_records_line_user(self):
        with tempfile.TemporaryDirectory() as d:
            self._run_flush(Path(d))


if __name__ == "__main__":
    unittest.main()