r"""tests/test_expedia_handler.py - expedia_handler 成功通知文字測試。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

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


if __name__ == "__main__":
    unittest.main()
