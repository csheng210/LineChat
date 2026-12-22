r"""tests/test_display_text_clean.py - 顯示層文字清理: 字面 \n/\t escaping 符號 -> 真實換行。

在 LineChatEventHandle 目錄執行:
  .venv\Scripts\python.exe -m unittest discover -s tests -v
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

import config  # noqa: E402

_ACTIONS_PY = Path(str(config.ACTIONS_PY_DIR))
if str(_ACTIONS_PY) not in sys.path:
    sys.path.insert(0, str(_ACTIONS_PY))

import chat_vllm_suggest as sug  # noqa: E402
import formats  # noqa: E402
from formats.flex_general_card import render as general_render  # noqa: E402


class TestCleanDisplayText(unittest.TestCase):
    def test_literal_escapes_become_real_newlines(self):
        out = formats.clean_display_text("A\\n\\nB\\n\\n\\n\\nC\\n\\tD")
        self.assertNotIn("\\n", out)
        self.assertEqual(out, "A\n\nB\n\nC\n    D")

    def test_empty_and_plain(self):
        self.assertEqual(formats.clean_display_text(""), "")
        self.assertEqual(formats.clean_display_text("  純文字  "), "純文字")

    def test_real_newlines_preserved(self):
        self.assertEqual(formats.clean_display_text("A\nB"), "A\nB")


class TestNormalizeSuggestClean(unittest.TestCase):
    def test_double_escaped_reply_unescaped(self):
        raw = r'{"reply": "第一\\n\\n第二\\n\\n\\n\\n第三", "basis": [], "caveat": "注\\n意"}'
        out = sug.normalize_suggest(raw)
        self.assertTrue(out["parse_ok"])
        self.assertEqual(out["reply"], "第一\n\n第二\n\n第三")
        self.assertNotIn("\\n", out["reply"])
        self.assertEqual(out["caveat"], "注\n意")


class TestGeneralCardRenderClean(unittest.TestCase):
    def test_body_has_real_newlines_not_literal(self):
        msg = general_render("第一行\\n\\n第二段")
        self.assertIsNotNone(msg)
        body = msg["contents"]["body"]["contents"][0]["text"]
        self.assertIn("\n", body)
        self.assertNotIn("\\n", body)


if __name__ == "__main__":
    unittest.main()
