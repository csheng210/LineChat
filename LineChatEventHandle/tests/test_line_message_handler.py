r"""tests/test_line_message_handler.py - 未讀比對與 webhook fallback 的純邏輯測試。

在 LineChatEventHandle 目錄執行:
  .venv\Scripts\python.exe -m unittest discover -s tests -v
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

import json
from unittest import mock

import config
from handlers.line_message_handler import (  # noqa: E402
    LineMessageHandler, _match_unread, _parse_message,
    _resolve_fallback_record, _scan_chat_records,
)


def _touch(chat_dir: Path, *names: str) -> None:
    for n in names:
        (chat_dir / n).write_text("{}", encoding="utf-8")


class TestScanChatRecords(unittest.TestCase):
    def test_parse_filename(self):
        with tempfile.TemporaryDirectory() as d:
            cd = Path(d)
            _touch(cd, "澎湖民宿藍海天晴-2026_12_21-陳建聖b.json", "notadate.json")
            recs = _scan_chat_records(cd)
            self.assertEqual(len(recs), 1)
            self.assertEqual(recs[0]["account"], "澎湖民宿藍海天晴")
            self.assertEqual(recs[0]["person"], "陳建聖b")
            self.assertEqual(recs[0]["date"], "2026_12_21")


class TestResolveFallbackRecord(unittest.TestCase):
    def test_substring_and_latest_date(self):
        """縮寫/顯示名差異 -> 互相包含命中, 多份取最新日期。"""
        with tempfile.TemporaryDirectory() as d:
            cd = Path(d)
            _touch(cd, "澎湖民宿藍海天晴-2026_10_17-陳建聖.json",
                   "澎湖民宿藍海天晴-2026_12_21-陳建聖b.json",
                   "澎湖民宿藍海風晴-2026_11_25-陳建聖.json")
            rec = _resolve_fallback_record(cd, "藍海天晴", "陳建聖")
            self.assertIsNotNone(rec)
            self.assertEqual(rec["fname"], "澎湖民宿藍海天晴-2026_12_21-陳建聖b.json")
            self.assertEqual(rec["person"], "陳建聖b")

    def test_full_names(self):
        with tempfile.TemporaryDirectory() as d:
            cd = Path(d)
            _touch(cd, "澎湖民宿藍海天晴-2026_12_21-陳建聖b.json")
            rec = _resolve_fallback_record(cd, "澎湖民宿藍海天晴", "陳建聖b")
            self.assertEqual(rec["fname"], "澎湖民宿藍海天晴-2026_12_21-陳建聖b.json")

    def test_empty_or_missing_returns_none(self):
        with tempfile.TemporaryDirectory() as d:
            cd = Path(d)
            _touch(cd, "澎湖民宿藍海天晴-2026_12_21-陳建聖b.json")
            self.assertIsNone(_resolve_fallback_record(cd, "", "陳建聖"))
            self.assertIsNone(_resolve_fallback_record(cd, "藍海天晴", ""))
            self.assertIsNone(_resolve_fallback_record(cd, "飛樂米", "吳建霖"))


class TestMatchUnread(unittest.TestCase):
    def _parsed(self, content, account="藍海天晴", person="陳建聖"):
        return {"content": content, "value": {}, "account": account, "person": person}

    def test_hit_by_content(self):
        unread = [{"account": "澎湖民宿藍海天晴", "person": "陳建聖b",
                   "last_content": "5/6-5/8", "fname": "x.json"}]
        hits, how = _match_unread(unread, self._parsed("5/6-5/8"))
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["person"], "陳建聖b")
        self.assertEqual(how, "")

    def test_miss_falls_back_to_history_file(self):
        """實例重演: 未讀紀錄對不上(對帳已翻已讀) -> 解析歷史檔往下走。"""
        with tempfile.TemporaryDirectory() as d:
            cd = Path(d)
            _touch(cd, "澎湖民宿藍海天晴-2026_12_21-陳建聖b.json")
            unread = [{"account": "澎湖民宿藍海天晴", "person": "陳建聖b",
                       "last_content": "5/6-5/8", "fname": "x.json"}]
            hits, how = _match_unread(unread, self._parsed("你指的是2026，還是2027年的狀況呢？"), cd)
            self.assertEqual(len(hits), 1)
            self.assertEqual(hits[0]["fname"], "澎湖民宿藍海天晴-2026_12_21-陳建聖b.json")
            self.assertIn("解析到歷史檔", how)

    def test_miss_no_file_uses_webhook_user(self):
        with tempfile.TemporaryDirectory() as d:
            hits, how = _match_unread([], self._parsed("hello"), Path(d))
            self.assertEqual(len(hits), 1)
            self.assertEqual(hits[0], {"account": "藍海天晴", "person": "陳建聖", "fname": ""})
            self.assertIn("webhook line_user", how)

    def test_miss_no_user_discarded(self):
        hits, how = _match_unread([], self._parsed("hello", account="", person=""))
        self.assertEqual(hits, [])
        self.assertEqual(how, "")


if __name__ == "__main__":
    unittest.main()


# ---- 貼圖/媒體事件(content 空 + reply_token): 不丟棄, 接進建議回覆流程 ----

_STICKER_EVENT = {
    "event": "LINEUSER_SENEED_MESSAGE",
    "line_user": {"id": "U1", "name": "陳建聖b", "hotelname": "澎湖民宿藍海天晴"},
    "message": {"content": "", "reply_token": "rt-stk", "send_time": "2026-12-23 08:21"},
    "timestamp": "2026-12-23 08:21",
}


class _FakeProducer:
    def __init__(self):
        self.sent = []

    def send(self, topic, key=None, value=None):
        self.sent.append((topic, value))

    def flush(self):
        pass


class TestParseMediaMessage(unittest.TestCase):
    def test_sticker_event_parsed_with_media_flag(self):
        p = _parse_message(_STICKER_EVENT)
        self.assertIsNotNone(p)
        self.assertEqual(p["content"], "")
        self.assertTrue(p["media"])

    def test_empty_without_reply_token_dropped(self):
        ev = json.loads(json.dumps(_STICKER_EVENT))
        ev["message"].pop("reply_token")
        self.assertIsNone(_parse_message(ev))

    def test_text_event_not_media(self):
        ev = json.loads(json.dumps(_STICKER_EVENT))
        ev["message"]["content"] = "你好"
        p = _parse_message(ev)
        self.assertFalse(p["media"])
        self.assertEqual(p["content"], "你好")


class TestStickerUnreadMatch(unittest.TestCase):
    def test_empty_content_matches_sticker_row(self):
        unread = [{"account": "澎湖民宿藍海天晴", "person": "陳建聖b",
                   "last_content": "", "fname": "澎湖民宿藍海天晴-2026_12_23-陳建聖b.json"}]
        parsed = _parse_message(_STICKER_EVENT)
        hits, how = _match_unread(unread, parsed)
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["last_content"], "")


class TestStickerFlushLabel(unittest.TestCase):
    """貼圖事件 _flush: 比對未讀命中 -> 寫入未讀檔 -> matches 帶標籤發布。"""

    def test_flush_publishes_label(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            cd = root / "chat_history"
            cd.mkdir()
            rec = {"account": "澎湖民宿藍海天晴", "person": "陳建聖b", "Unread": True,
                   "messages": [{"sender": "陳建聖b", "content": "", "type": "sticker",
                                 "date": "2026-12-23", "time": "8:21"}]}
            (cd / "澎湖民宿藍海天晴-2026_12_23-陳建聖b.json").write_text(
                json.dumps(rec, ensure_ascii=False), encoding="utf-8")
            unread_dir = root / "unread"
            prod = _FakeProducer()
            h = LineMessageHandler(prod, topics=[config.TOPIC_IN])
            h.ingest(_STICKER_EVENT, config.TOPIC_IN)
            with mock.patch.object(config, "CHAT_HISTORY_DIR", cd), \
                 mock.patch.object(config, "CHAT_LINE_MESSAGE_UNREAD_DIR", unread_dir), \
                 mock.patch("handlers.line_message_handler.trigger_sync_once",
                            return_value={"started_at": 1766700000000, "finished_at": 1766700001000,
                                          "duration_ms": 1000, "summary": {}}):
                h._flush()
            payloads = [json.loads(v) for t, v in prod.sent
                        if t == config.TOPIC_MESSAGE_OUT]
            self.assertEqual(len(payloads), 1)
            matches = payloads[0]["matches"]
            self.assertEqual(len(matches), 1)
            self.assertEqual(matches[0]["content"], config.MEDIA_PENDING_LABEL)
            self.assertEqual(matches[0]["reply_token"], "rt-stk")
            self.assertTrue((unread_dir / "澎湖民宿藍海天晴-陳建聖b.json").exists())


class TestAugmentMediaPending(unittest.TestCase):
    """貼圖/媒體 pending: 檔內已有媒體列時不附加文字列。"""

    def _write(self, root: Path, last_msg: dict):
        data = {"account": "澎湖民宿藍海天晴", "person": "陳建聖b",
                "messages": [{"sender": "澎湖民宿藍海天晴", "content": "您好", "type": "text"},
                             last_msg]}
        f = root / "澎湖民宿藍海天晴-2026_12_23-陳建聖b.json"
        f.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return f

    def test_sticker_row_present_not_augmented(self):
        import handlers.message_recevied_handler as mrh
        with tempfile.TemporaryDirectory() as d:
            f = self._write(Path(d), {"sender": "陳建聖b", "content": "",
                                      "type": "sticker", "sticker_info": "開心"})
            path, aug = mrh._augment_chat_with_pending(
                f, "陳建聖b", config.MEDIA_PENDING_LABEL)
            self.assertFalse(aug)
            self.assertEqual(path, f)

    def test_sticker_row_with_reply_after_augments(self):
        # 舊貼圖列後面已有我方回覆 -> 新貼圖 pending 未入檔, 應附加標籤列。
        import handlers.message_recevied_handler as mrh
        with tempfile.TemporaryDirectory() as d:
            data = {"account": "澎湖民宿藍海天晴", "person": "陳建聖b",
                    "messages": [{"sender": "澎湖民宿藍海天晴", "content": "您好", "type": "text"},
                                 {"sender": "陳建聖b", "content": "", "type": "sticker",
                                  "sticker_info": "開心"},
                                 {"sender": "澎湖民宿藍海天晴", "content": "已回覆", "type": "text"}]}
            f = Path(d) / "澎湖民宿藍海天晴-2026_12_23-陳建聖b.json"
            f.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            path, aug = mrh._augment_chat_with_pending(
                f, "陳建聖b", config.MEDIA_PENDING_LABEL)
            self.assertTrue(aug)
            data2 = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(data2["messages"][-1]["content"], config.MEDIA_PENDING_LABEL)
            f.unlink()

    def test_text_last_augments_label(self):
        import handlers.message_recevied_handler as mrh
        with tempfile.TemporaryDirectory() as d:
            f = self._write(Path(d), {"sender": "陳建聖b", "content": "上一則",
                                      "type": "text"})
            path, aug = mrh._augment_chat_with_pending(
                f, "陳建聖b", config.MEDIA_PENDING_LABEL)
            self.assertTrue(aug)
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(data["messages"][-1]["content"], config.MEDIA_PENDING_LABEL)
            f.unlink()
