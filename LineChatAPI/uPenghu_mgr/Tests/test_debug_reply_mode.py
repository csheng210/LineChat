"""test_debug_reply_mode.py -- lib.debug_reply_mode 開關檔讀寫的單元測試(離線)。

執行(在 LineChatAPI 目錄下):
  python -m unittest uPenghu_mgr.Tests.test_debug_reply_mode -v
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from lib import debug_reply_mode as drm  # noqa: E402


class TestDebugReplyMode(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.file = Path(self._tmp.name) / "debug_send_only.json"
        self.addCleanup(self._tmp.cleanup)

    def _patch_file(self):
        return mock.patch.object(drm, "DEBUG_FLAGS_FILE", self.file)

    def test_get_state_creates_file_with_default(self):
        with self._patch_file(), mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("DEBUG_SEND_ONLY_SPECIALUSER", None)
            state = drm.get_state()
        self.assertTrue(state["sendOnlySpecialUser"])  # 預設 ON
        self.assertTrue(self.file.exists())
        data = json.loads(self.file.read_text(encoding="utf-8"))
        self.assertTrue(data["sendOnlySpecialUser"])
        self.assertIn("updatedAt", data)

    def test_set_state_roundtrip(self):
        with self._patch_file():
            drm.set_state(False)
            state = drm.get_state()
        self.assertFalse(state["sendOnlySpecialUser"])
        self.assertTrue(state["updatedAt"])

    def test_invalid_file_falls_back_to_default(self):
        self.file.write_text("{ broken", encoding="utf-8")
        with self._patch_file(), mock.patch.dict(os.environ, {"DEBUG_SEND_ONLY_SPECIALUSER": "OFF"}):
            state = drm.get_state()
        self.assertFalse(state["sendOnlySpecialUser"])
        # 重建後的檔案內容也正確
        data = json.loads(self.file.read_text(encoding="utf-8"))
        self.assertFalse(data["sendOnlySpecialUser"])

    def test_state_includes_user_id_and_file(self):
        with self._patch_file(), mock.patch.object(drm, "DEBUG_SEND_ONLY_USER_ID", "U123"):
            state = drm.get_state()
        self.assertEqual(state["userId"], "U123")
        self.assertEqual(state["file"], str(self.file))


if __name__ == "__main__":
    unittest.main()
