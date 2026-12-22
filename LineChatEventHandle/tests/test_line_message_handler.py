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

from handlers.line_message_handler import (  # noqa: E402
    _match_unread, _resolve_fallback_record, _scan_chat_records,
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
