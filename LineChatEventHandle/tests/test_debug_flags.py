r"""tests/test_debug_flags.py - DEBUG_SEND_ONLY_SPECIALUSER 執行期開關檔覆寫測試。

重點:
  1) 開關檔不存在 -> 沿用模組屬性(測試 patch 屬性的寫法仍然生效);
  2) 開關檔存在 -> 檔案覆寫優先於模組屬性;
  3) 檔案被移除 -> 回到模組屬性;
  4) 檔案內容無效 -> 不套用覆寫。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

import config  # noqa: E402


class TestDebugFlags(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.file = Path(self._tmp.name) / "debug_send_only.json"
        self.addCleanup(self._tmp.cleanup)

    def _patch(self):
        return mock.patch.multiple(
            config,
            DEBUG_FLAGS_FILE=self.file,
            _debug_flags_override=None,
            _debug_flags_mtime=None,
        )

    def test_no_file_uses_attribute(self):
        with self._patch():
            with mock.patch.object(config, "DEBUG_SEND_ONLY_SPECIALUSER", True):
                config.reload_debug_flags()
                self.assertTrue(config.debug_send_only_enabled())
            with mock.patch.object(config, "DEBUG_SEND_ONLY_SPECIALUSER", False):
                config.reload_debug_flags()
                self.assertFalse(config.debug_send_only_enabled())

    def test_file_overrides_attribute(self):
        self.file.write_text(
            json.dumps({"sendOnlySpecialUser": False, "updatedAt": "2026-12-28T00:00:00"}),
            encoding="utf-8",
        )
        with self._patch():
            with mock.patch.object(config, "DEBUG_SEND_ONLY_SPECIALUSER", True):
                config.reload_debug_flags()
                self.assertFalse(config.debug_send_only_enabled())
        # 檔內容為 true 時覆寫為 True(即使屬性是 False)
        self.file.write_text(json.dumps({"sendOnlySpecialUser": True}), encoding="utf-8")
        with self._patch():
            with mock.patch.object(config, "DEBUG_SEND_ONLY_SPECIALUSER", False):
                config.reload_debug_flags()
                self.assertTrue(config.debug_send_only_enabled())

    def test_file_removed_falls_back_to_attribute(self):
        self.file.write_text(json.dumps({"sendOnlySpecialUser": False}), encoding="utf-8")
        with self._patch():
            config.reload_debug_flags()
            self.assertFalse(config.debug_send_only_enabled())
            os.remove(self.file)
            config.reload_debug_flags()
            self.assertTrue(config.debug_send_only_enabled())

    def test_invalid_file_keeps_attribute(self):
        self.file.write_text("{ not json", encoding="utf-8")
        with self._patch():
            with mock.patch.object(config, "DEBUG_SEND_ONLY_SPECIALUSER", True):
                config.reload_debug_flags()
                self.assertTrue(config.debug_send_only_enabled())
        self.file.write_text(json.dumps({"sendOnlySpecialUser": "yes"}), encoding="utf-8")
        with self._patch():
            with mock.patch.object(config, "DEBUG_SEND_ONLY_SPECIALUSER", False):
                config.reload_debug_flags()
                self.assertFalse(config.debug_send_only_enabled())

    def test_default_is_true(self):
        # 程式預設(無 env 時)為 ON: AI 直回只限特殊使用者。
        self.assertTrue(config._bool("T_NONEXISTENT_KEY_XYZ", True))


if __name__ == "__main__":
    unittest.main()
