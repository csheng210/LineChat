r"""tests/test_expedia_handler.py - expedia_handler 成功通知文字測試。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from handlers import expedia_handler as eh  # noqa: E402
from handlers.expedia_handler import booking_notify_text  # noqa: E402

_EV = {"property": "藍海天晴", "confirmation_number": "2625677105", "guest": "王小明",
       "checkin": "2027-02-17", "checkout": "2027-02-19", "room": "Standard Double Room"}


class TestBookingNotifyText(unittest.TestCase):
    def test_insert_text(self):
        t = booking_notify_text(_EV, "insert")
        self.assertIn("[EPC 新訂單] 藍海天晴 #2625677105 王小明", t)
        self.assertIn("2027-02-17~2027-02-19 Standard Double Room", t)
        self.assertIn("mgr125 需求單已建立", t)

    def test_delete_text(self):
        t = booking_notify_text(_EV, "delete")
        self.assertIn("[EPC 訂單取消] 藍海天晴 #2625677105 王小明", t)
        self.assertIn("mgr125 房間已釋出", t)

    def test_missing_fields_no_crash(self):
        t = booking_notify_text({}, "insert")
        self.assertIn("[EPC 新訂單]", t)
        self.assertIn("#?", t)
        self.assertIn("mgr125 需求單已建立", t)



class TestBookingEventId(unittest.TestCase):
    def test_format(self):
        eid = eh.booking_event_id({"htid": "21192239", "event": "new_booking",
                                   "confirmation_number": "123"})
        self.assertEqual(eid, "21192239:new_booking:123")

    def test_missing_fields(self):
        self.assertEqual(eh.booking_event_id({}), "::")


class TestWriteAck(unittest.TestCase):
    def test_ack_roundtrip(self):
        import json
        import tempfile
        from pathlib import Path as _P
        with tempfile.TemporaryDirectory() as td:
            old = eh.ACK_FILE
            eh.ACK_FILE = str(_P(td) / "ack.json")
            try:
                eh._write_ack({"htid": "1", "event": "new_booking",
                               "confirmation_number": "9"}, "ok")
                data = json.loads(_P(eh.ACK_FILE).read_text(encoding="utf-8"))
                self.assertEqual(data["acked"]["1:new_booking:9"]["result"], "ok")
                # 第二筆: 累加不覆蓋
                eh._write_ack({"htid": "1", "event": "cancellation",
                               "confirmation_number": "9"}, "failed", "rc=1")
                data = json.loads(_P(eh.ACK_FILE).read_text(encoding="utf-8"))
                self.assertEqual(data["acked"]["1:cancellation:9"]["result"], "failed")
                self.assertEqual(data["acked"]["1:new_booking:9"]["result"], "ok")
            finally:
                eh.ACK_FILE = old

    def test_ack_corrupt_file_recovers(self):
        import json
        import tempfile
        from pathlib import Path as _P
        with tempfile.TemporaryDirectory() as td:
            old = eh.ACK_FILE
            eh.ACK_FILE = str(_P(td) / "ack.json")
            try:
                _P(eh.ACK_FILE).write_text("{bad json", encoding="utf-8")
                eh._write_ack({"htid": "1", "event": "new_booking",
                               "confirmation_number": "9"}, "ok")
                data = json.loads(_P(eh.ACK_FILE).read_text(encoding="utf-8"))
                self.assertEqual(data["acked"]["1:new_booking:9"]["result"], "ok")
            finally:
                eh.ACK_FILE = old


class TestArchiveNotification(unittest.TestCase):
    def test_archive_writes_file(self):
        import tempfile
        from pathlib import Path as _P
        with tempfile.TemporaryDirectory() as td:
            old = eh.NOTIF_DIR
            eh.NOTIF_DIR = td
            try:
                ev = {"htid": "21192239", "event": "new_booking",
                      "confirmation_number": "2625677105", "property": "藍海天晴"}
                path = eh._archive_notification(ev, "insert", "[EPC 新訂單] #2625677105")
                self.assertIsNotNone(path)
                self.assertTrue(path.endswith("_2625677105_insert.txt"))
                content = _P(path).read_text(encoding="utf-8")
                self.assertIn("[EPC 新訂單] #2625677105", content)
                self.assertIn("new_booking", content)
            finally:
                eh.NOTIF_DIR = old

    def test_archive_missing_conf_fallback(self):
        import tempfile
        from pathlib import Path as _P
        with tempfile.TemporaryDirectory() as td:
            old = eh.NOTIF_DIR
            eh.NOTIF_DIR = td
            try:
                path = eh._archive_notification({}, "delete", "text")
                self.assertIsNotNone(path)
                self.assertIn("_x_delete.txt", _P(path).name)
            finally:
                eh.NOTIF_DIR = old


if __name__ == "__main__":
    unittest.main()
