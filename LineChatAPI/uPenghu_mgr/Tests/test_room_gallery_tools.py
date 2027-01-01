r"""tests/test_room_gallery_tools.py - 詳情頁照片/place_id/座標解析.

在 LineChatAPI 目錄執行:
  .venv\Scripts\python.exe -m unittest uPenghu_mgr.Tests.test_room_gallery_tools -v
"""
from __future__ import annotations

import sys
import unittest
from unittest import mock

REPO_ROOT = __import__("pathlib").Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO_ROOT))

from uPenghu_mgr.agent_tools import room_gallery_tools as g  # noqa: E402


class TestPlaceParse(unittest.TestCase):
    def test_extract_place_id(self):
        html = '<iframe src="...?key=AIzaSyKey&amp;q=place_id:ChIJabc"></iframe>'
        self.assertEqual(g.extract_place_id(html), "ChIJabc")
        self.assertEqual(g.extract_place_id("<html></html>"), "")

    def test_extract_embed_key(self):
        html = 'src="https://www.google.com/maps/embed/v1/place?key=AIzaSyK1&amp;q=x"'
        self.assertEqual(g.extract_embed_key(html), "AIzaSyK1")
        self.assertEqual(g.extract_embed_key("no key"), "")

    def test_extract_place_coords_skips_garbage(self):
        # embed 頁常見像素雜湊對(緯度>90)要跳過, 取第一組合法座標.
        html = "3657.054983547952, 119.5725091 ... 23.5664648, 119.5725091"
        self.assertEqual(g.extract_place_coords(html), (23.5664648, 119.5725091))
        self.assertEqual(g.extract_place_coords("nothing"), (0.0, 0.0))

    def test_fetch_coords_via_embed_failsoft(self):
        with mock.patch.object(g.requests, "get", side_effect=RuntimeError("net")):
            self.assertEqual(g.fetch_place_coords_via_embed("ChIJx", "K"), (0.0, 0.0))
        self.assertEqual(g.fetch_place_coords_via_embed("", "K"), (0.0, 0.0))
        self.assertEqual(g.fetch_place_coords_via_embed("ChIJx", ""), (0.0, 0.0))

    def test_fetch_coords_via_embed_ok(self):
        resp = mock.Mock(status_code=200)
        resp.text = "23.5664648, 119.5725091"
        with mock.patch.object(g.requests, "get", return_value=resp):
            self.assertEqual(g.fetch_place_coords_via_embed("ChIJx", "K"),
                             (23.5664648, 119.5725091))

    def test_extract_meeting_desc(self):
        html = ('<h3 class="info-title">集合地點</h3> <div class="board map-board">x</div> '
                '<div><p>騎車至北海遊客中心 -&gt; 旗豐 &amp; 預約</p></div>')
        self.assertEqual(g.extract_meeting_desc(html), "騎車至北海遊客中心 -> 旗豐 & 預約")
        self.assertEqual(g.extract_meeting_desc("<html>無</html>"), "")

    def test_fetch_page_resolves_coords_via_embed(self):
        """詳情頁只有 place_id -> 座標靠 embed 補抓; 集合地點說明一併取出."""
        detail = ('<img src="/Resources/x/catalog_a/1.jpg">'
                  '<iframe src="https://www.google.com/maps/embed/v1/place?key=AIzaSyK&amp;q=place_id:ChIJabc"></iframe>'
                  '<h3 class="info-title">集合地點</h3><div><p>抵達南海遊客中心報到</p></div>')
        embed = mock.Mock(status_code=200)
        embed.text = "23.5664648, 119.5725091"
        detail_resp = mock.Mock(status_code=200)
        detail_resp.text = detail
        calls = []

        def _get(url, **kw):
            calls.append(url)
            return embed if "embed/v1/place" in url else detail_resp

        with mock.patch.object(g.requests, "get", side_effect=_get):
            photos, pid, coords, desc = g.fetch_page_photos_and_place_id("https://x/y")
        self.assertEqual(pid, "ChIJabc")
        self.assertEqual(coords, (23.5664648, 119.5725091))
        self.assertEqual(desc, "抵達南海遊客中心報到")
        self.assertTrue(any("embed/v1/place" in u for u in calls))


if __name__ == "__main__":
    unittest.main()
