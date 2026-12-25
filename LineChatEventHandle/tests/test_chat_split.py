r"""tests/test_chat_split.py - 已結案/未結案切段: open_start_index 正規化 + split_chat_open_closed。

在 LineChatEventHandle 目錄執行:
  .venv\Scripts\python.exe -m unittest discover -s tests -v
"""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

import config  # noqa: E402

# chat_vllm_anlaysis 在 LineChatActions/src/py(僅標準函式庫, 可直接 import)。
_ACTIONS_PY = Path(str(config.ACTIONS_PY_DIR))
if str(_ACTIONS_PY) not in sys.path:
    sys.path.insert(0, str(_ACTIONS_PY))

import chat_vllm_anlaysis as anl  # noqa: E402

_CATS = ["1. 線上訂房與空房查詢與房間資訊", "5. 民宿介紹與民宿位置與交通停車與接駁服務"]
_MSGS = [{"text": f"m{i}", "from": "客人"} for i in range(1, 6)]
_CHAT = json.dumps({"messages": _MSGS}, ensure_ascii=False)


class TestNormalizeOpenStartIndex(unittest.TestCase):
    def _raw(self, idx, status="等待回覆"):
        return json.dumps({"summary": "", "final_status": status,
                           "pending_question": "q" if status == "等待回覆" else None,
                           "classification": [], "open_start_index": idx},
                          ensure_ascii=False)

    def test_valid_index(self):
        r = anl.normalize(self._raw(3), _CATS)
        self.assertEqual(r["open_start_index"], 3)

    def test_missing_defaults_to_1(self):
        r = anl.normalize(self._raw(None), _CATS)
        self.assertEqual(r["open_start_index"], 1)

    def test_invalid_defaults_to_1(self):
        r = anl.normalize(self._raw("abc"), _CATS)
        self.assertEqual(r["open_start_index"], 1)

    def test_closed_is_none(self):
        r = anl.normalize(self._raw(3, status="已結案"), _CATS)
        self.assertIsNone(r["open_start_index"])


class TestSplitChatOpenClosed(unittest.TestCase):
    def test_split_by_index(self):
        closed, open_, info = anl.split_chat_open_closed(_CHAT, 4)
        self.assertEqual(info["closed"], 3)
        self.assertEqual(info["open"], 2)
        self.assertEqual(json.loads(open_)[0]["text"], "m4")
        self.assertEqual(json.loads(closed)[-1]["text"], "m3")

    def test_none_means_all_closed(self):
        closed, open_, info = anl.split_chat_open_closed(_CHAT, None)
        self.assertEqual(info["closed"], 5)
        self.assertEqual(info["open"], 0)

    def test_invalid_index_falls_back_to_all_open(self):
        closed, open_, info = anl.split_chat_open_closed(_CHAT, 99)
        self.assertEqual(info["closed"], 0)
        self.assertEqual(info["open"], 5)

    def test_non_messages_raises(self):
        with self.assertRaises(anl.VllmAnalysisError):
            anl.split_chat_open_closed("not json", 2)


if __name__ == "__main__":
    unittest.main()
