r"""tests/test_config_bool.py - config._bool 的 ON/OFF 語意測試。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

import config  # noqa: E402


class TestBoolOffLiteral(unittest.TestCase):
    def test_off_lowercase_is_false(self):
        with mock.patch.dict("os.environ", {"T_BOOL": "off"}):
            self.assertFalse(config._bool("T_BOOL", True))

    def test_off_uppercase_is_false(self):
        with mock.patch.dict("os.environ", {"T_BOOL": "OFF"}):
            self.assertFalse(config._bool("T_BOOL", True))

    def test_on_is_true(self):
        with mock.patch.dict("os.environ", {"T_BOOL": "ON"}):
            self.assertTrue(config._bool("T_BOOL", False))

    def test_zero_false_no_still_false(self):
        for v in ("0", "false", "NO"):
            with mock.patch.dict("os.environ", {"T_BOOL": v}):
                self.assertFalse(config._bool("T_BOOL", True), v)

    def test_empty_uses_default(self):
        with mock.patch.dict("os.environ", {"T_BOOL": ""}):
            self.assertTrue(config._bool("T_BOOL", True))
            self.assertFalse(config._bool("T_BOOL", False))


if __name__ == "__main__":
    unittest.main()
