r"""tests/test_extract_links.py - formats.extract_links 連結/標籤抽取。

在 LineChatEventHandle 目錄執行:
  .venv\Scripts\python.exe -m unittest discover -s tests -v
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from formats import extract_links, link_button_label  # noqa: E402


class TestExtractLinks(unittest.TestCase):
    def test_markdown_link_label(self):
        cleaned, links = extract_links(
            "[藍海天晴位置](https://maps.app.goo.gl/x) 其他文字")
        self.assertEqual(links, [{"url": "https://maps.app.goo.gl/x",
                                  "label": "藍海天晴位置"}])
        self.assertNotIn("maps.app.goo.gl", cleaned)
        self.assertIn("其他文字", cleaned)

    def test_bare_url_takes_preceding_text(self):
        cleaned, links = extract_links("藍海天晴位置: https://maps.app.goo.gl/a")
        self.assertEqual(links[0]["label"], "藍海天晴位置")
        self.assertNotIn("https://", cleaned)

    def test_bare_url_no_label(self):
        _, links = extract_links("請查看 https://e.com/x")
        self.assertEqual(links[0]["label"], "請查看")
        _, links2 = extract_links("see https://e.com/x")
        self.assertEqual(links2[0]["label"], "")

    def test_limit_and_dedup(self):
        text = " ".join("https://e" + str(i) + ".com/" for i in range(5))
        _, links = extract_links(text)
        self.assertEqual(len(links), 3)
        _, links2 = extract_links("a https://x.com/1 b https://x.com/1 c")
        self.assertEqual(len(links2), 1)

    def test_link_button_label_default(self):
        self.assertEqual(link_button_label({"label": "藍海天晴位置"}, 1, 3),
                         "藍海天晴位置")
        self.assertEqual(link_button_label({"label": ""}, 2, 3), "查看連結 2")
        self.assertEqual(link_button_label({}, 1, 1), "查看連結")


if __name__ == "__main__":
    unittest.main()
