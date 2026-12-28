r"""tests/test_epc_alert_handler.py - EpcAlertHandler 的純邏輯測試 (不打網路/LINE/mgr)。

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
from handlers.epc_alert_handler import (  # noqa: E402
    EpcAlertHandler, build_line_message, pending_slip_argv,
)

MANUAL_EV = {
    "event": "manual_action_required", "source": "insert_expedia_booking_to_mgr_system",
    "kind": "overbooking", "htid": "21192239", "property": "藍海天晴",
    "confirmation_number": "2625677105", "guest": "建聖 陳",
    "checkin": "2027-02-17", "checkout": "2027-02-19",
    "room": "Standard Double Room",
    "detail": ["2027-02-17: 客滿 (候選 2 種, 可訂 0 種)"],
}


class TestBuildLineMessage(unittest.TestCase):
    def test_manual_includes_key_fields(self):
        msg = build_line_message(MANUAL_EV, pending_slip=True)
        for s in ("超賣", "藍海天晴", "2625677105", "2027-02-17",
                  "Standard Double Room", "待處理單"):
            self.assertIn(s, msg)
        self.assertLessEqual(len(msg.splitlines()), 6)  # 精簡: 不超過 6 行

    def test_manual_no_slip_line_when_disabled(self):
        msg = build_line_message(MANUAL_EV, pending_slip=False)
        self.assertNotIn("待處理單", msg)

    def test_watch_status_message(self):
        ev = {"event": "session_expired", "source": "epc-watcher",
              "detail": "MFA required", "detected_at": "2026-12-19T08:00:00+08:00"}
        msg = build_line_message(ev)
        self.assertIn("session_expired", msg)
        self.assertIn("MFA required", msg)
        self.assertNotIn("待處理單", msg)

    def test_sync_report_passthrough(self):
        ev = {"event": "sync_report", "source": "sync-rooms-mgr-to-epc", "ok": True,
              "text": "[EPC 房況同步報告] 2026-12-29 04:00\n範圍: 2026-12-29 ~ 2027-09-30 (3 家)\n合計: 同步 589 項, 異常 0 項"}
        msg = build_line_message(ev)
        self.assertEqual(msg, ev["text"])
        self.assertNotIn("待處理單", msg)

    def test_sync_report_missing_text(self):
        msg = build_line_message({"event": "sync_report"})
        self.assertIn("房況同步", msg)


class TestPendingSlipArgv(unittest.TestCase):
    def test_argv(self):
        argv = pending_slip_argv(MANUAL_EV)
        assert argv is not None
        self.assertEqual(argv[argv.index("--property") + 1], "藍海天晴")
        self.assertEqual(argv[argv.index("--name") + 1], "建聖 陳")
        self.assertEqual(argv[argv.index("--tel") + 1], "EPC2625677105")
        self.assertIn("--no-rooms", argv)
        self.assertIn("2625677105", argv[argv.index("--memo") + 1])
        self.assertIn("EPC人工處理", argv[argv.index("--memo") + 1])

    def test_no_property_returns_none(self):
        ev = dict(MANUAL_EV)
        ev["property"] = ""
        self.assertIsNone(pending_slip_argv(ev))

    def test_guest_fallback(self):
        ev = dict(MANUAL_EV)
        ev["guest"] = ""
        argv = pending_slip_argv(ev)
        assert argv is not None
        self.assertIn("待處理", argv[argv.index("--name") + 1])


class TestHandlerDispatch(unittest.TestCase):
    def _handler(self) -> EpcAlertHandler:
        return EpcAlertHandler(producer=None,
                               topics=[config.TOPIC_EPC_ALERT, config.TOPIC_EPC_WATCH_STATUS])

    def test_topics(self):
        h = self._handler()
        self.assertEqual(h.topics, [config.TOPIC_EPC_ALERT, config.TOPIC_EPC_WATCH_STATUS])

    def test_process_line_and_slip(self):
        h = self._handler()
        lines, slips = [], []
        h._send_line = lambda text: lines.append(text)
        h._create_pending_slip = lambda ev: slips.append(ev)
        with mock.patch.multiple(config, ALERT_PENDING_SLIP=True, ALERT_LINE_RECIPIENT="管理者",
                                 TELEGRAM_BOT_TOKEN="", TELEGRAM_MANAGER_CHAT_ID="",
                                 SMTP_USER="", SMTP_APP_PASSWORD="", ALERT_EMAIL_RECIPIENT=""):
            h._process(MANUAL_EV)
        self.assertEqual(len(lines), 1)
        self.assertIn("2625677105", lines[0])
        self.assertEqual(len(slips), 1)
        self.assertEqual(slips[0]["event"], "manual_action_required")

    def test_process_watch_status_no_slip(self):
        h = self._handler()
        lines, slips = [], []
        h._send_line = lambda text: lines.append(text)
        h._create_pending_slip = lambda ev: slips.append(ev)
        with mock.patch.multiple(config, ALERT_LINE_RECIPIENT="管理者",
                                 TELEGRAM_BOT_TOKEN="", TELEGRAM_MANAGER_CHAT_ID="",
                                 SMTP_USER="", SMTP_APP_PASSWORD="", ALERT_EMAIL_RECIPIENT=""):
            h._process({"event": "watch_error", "source": "epc-watcher", "detail": "boom"})
        self.assertEqual(len(lines), 1)
        self.assertEqual(slips, [])

    def test_process_empty_recipient_skips_line_keeps_slip(self):
        h = self._handler()
        lines, slips = [], []
        h._send_line = lambda text: lines.append(text)
        h._create_pending_slip = lambda ev: slips.append(ev)
        with mock.patch.multiple(config, ALERT_PENDING_SLIP=True, ALERT_LINE_RECIPIENT="",
                                 TELEGRAM_BOT_TOKEN="", TELEGRAM_MANAGER_CHAT_ID="",
                                 SMTP_USER="", SMTP_APP_PASSWORD="", ALERT_EMAIL_RECIPIENT=""):
            h._process(MANUAL_EV)
        self.assertEqual(lines, [])       # 未設定收件人 -> 不發 LINE
        self.assertEqual(len(slips), 1)   # 待處理單仍建

    def test_ingest_decodes_bytes(self):
        h = self._handler()
        got = []
        h._process = lambda ev: got.append(ev)
        raw = json.dumps(MANUAL_EV, ensure_ascii=False).encode("utf-8")
        h.ingest(raw, config.TOPIC_EPC_ALERT)
        deadline = time.time() + 3
        while not got and time.time() < deadline:
            time.sleep(0.05)
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]["confirmation_number"], "2625677105")

    def test_ingest_bad_value_no_raise(self):
        h = self._handler()
        h.ingest(b"\xff\xfe not json", config.TOPIC_EPC_ALERT)


if __name__ == "__main__":
    unittest.main()
