"""test_room_query_info_agent.py -- 空房查詢與房間資訊 State Machine agent 的單元測試 (離線, 不打 LLM/外部網站).

執行(在 LineChatAPI 目錄下):
  python -m unittest uPenghu_mgr.Tests.test_room_query_info_agent -v
"""
from __future__ import annotations

import datetime as _dt
import unittest
from unittest import mock

from ..agent_tools import room_gallery_tools as rgt
from ..agents import room_query_info_agent as rqia

_TODAY = _dt.date(2026, 12, 27)

# 兩間房的迷你 Gallery fixture(結構與官網一致: subicon10.png 分隔)
_GALLERY_HTML = (
    '<div class="row"><img src="/images/SB-Rooms/subicon10.png">'
    '<a href="/product/item/?pdid=51" title="海鷗陽台雙人房">'
    '<span class="room_header"> 海鷗陽台雙人房</span></a>'
    '<a href="/product/item/?pdid=51"><img class="w-100 img-thumbnail p-2"'
    ' src="/Resources/藍海天晴_2/rooms/海鷗/D81_2440,w1200.jpg"></a>'
    '<span class="room_subtitle"><strong>旺季4/1~10/31：</strong>'
    '(平日<span class="room_subtitle2">2480</span>， 假日'
    '<span class="room_subtitle2">2880</span> ) <br></span>'
    '</div>'
    '<div class="row"><img src="/images/SB-Rooms/subicon10.png">'
    '<a href="/product/item/?pdid=52" title="海豚陽台雙人房">'
    '<span class="room_header"> 海豚陽台雙人房</span></a>'
    '<a href="/product/item/?pdid=52"><img class="w-100 img-thumbnail p-2"'
    ' src="/Resources/藍海天晴_2/rooms/海豚/D81_2588,w1200.jpg"></a>'
    '<span class="room_subtitle"><strong>旺季4/1~10/31：</strong>'
    '(平日<span class="room_subtitle2">2480</span>，假日'
    '<span class="room_subtitle2">2880</span> ) <br></span>'
    '</div>'
)


class TestNormalizeHotel(unittest.TestCase):
    def test_known(self):
        self.assertEqual(rgt.normalize_hotel("藍海風晴"), "藍海風晴")
        self.assertEqual(rgt.normalize_hotel("風晴馆"), "藍海風晴")
        self.assertEqual(rgt.normalize_hotel("天晴還有空房嗎"), "藍海天晴")
        self.assertEqual(rgt.normalize_hotel("飛樂米"), "飛樂米")
        self.assertEqual(rgt.normalize_hotel("飛樂"), "飛樂米")

    def test_prefix_collision(self):
        # 「藍海」前綴两家都有: 先比風晴/天晴才不會誤判
        self.assertEqual(rgt.normalize_hotel("藍海風晴的呢"), "藍海風晴")
        self.assertEqual(rgt.normalize_hotel("藍海天晴的呢"), "藍海天晴")

    def test_unknown(self):
        self.assertEqual(rgt.normalize_hotel("澎湖民宿"), "")
        self.assertEqual(rgt.normalize_hotel(""), "")
        self.assertEqual(rgt.normalize_hotel(None), "")


class TestGalleryParse(unittest.TestCase):
    def test_parse_rooms(self):
        rooms = rgt.parse_gallery_rooms(_GALLERY_HTML)
        self.assertEqual(len(rooms), 2)
        r = rooms[0]
        self.assertEqual(r["name"], "海鷗陽台雙人房")
        self.assertEqual(r["pdid"], "51")
        self.assertEqual(r["price_weekday"], "2480")
        self.assertEqual(r["price_holiday"], "2880")
        self.assertTrue(r["photo_url"].startswith("https://www.summer-blue.com/"))
        self.assertEqual(r["detail_url"],
                         "https://www.summer-blue.com/product/item/?pdid=51")

    def test_photo_url_cjk_and_comma(self):
        url = rgt.photo_absolute_url("/Resources/藍海天晴_2/rooms/海鷗/D81_2440,w1200.jpg")
        self.assertIn("%E8%97%8D", url)   # 藍 percent-encoded
        self.assertIn(",w1200.jpg", url)  # 逗號保留(URL 合法字元)

    def test_photo_url_absolute_passthrough(self):
        self.assertEqual(rgt.photo_absolute_url("https://x.com/a.jpg"),
                         "https://x.com/a.jpg")

    def test_gallery_url(self):
        self.assertEqual(rgt.gallery_url("藍海天晴"),
                         "https://www.summer-blue.com/Room.aspx/Gallery/2")
        self.assertEqual(rgt.gallery_url("不存在"), "")


class TestMatchRooms(unittest.TestCase):
    def _rooms(self):
        return [{"name": n} for n in
                ("海鷗陽台雙人房", "海豚陽台雙人房", "丁香陽台双人房",
                 "雲雀陽台双人房", "風車陽台四人房", "燈塔陽台四人房",
                 "珍珠陽台四人房", "珊瑚陽台四人房", "海鷗海景二人房",
                 "海豚海景二人房", "雲雀海景二人房")]

    def test_hit(self):
        hits, note = rgt.match_rooms(self._rooms(), "海鷗")
        self.assertEqual([r["name"] for r in hits],
                         ["海鷗陽台雙人房", "海鷗海景二人房"])  # 匹配到就全列
        self.assertEqual(note, "")

    def test_miss_falls_back_top9(self):
        hits, note = rgt.match_rooms(self._rooms(), "間不存在")
        self.assertEqual(len(hits), 9)  # 預設前九間
        self.assertIn("間不存在", note)

    def test_no_query_top9(self):
        hits, note = rgt.match_rooms(self._rooms(), "")
        self.assertEqual(len(hits), 9)  # 預設前九間
        self.assertEqual(note, "")


class TestRuleExtract(unittest.TestCase):
    def test_range(self):
        d = rqia._rule_extract("2027/5/1-5/3 的空房", _TODAY)
        self.assertEqual((d["date_from"], d["date_to"]), ("2027-05-01", "2027-05-03"))

    def test_single_date_default_3d2n(self):
        d = rqia._rule_extract("明年1/15 有空房嗎", _TODAY)
        # 無年 月/日 已過去算明年; 單一天 -> 三天兩夜(+2)
        self.assertEqual(d["date_from"], "2027-01-15")
        self.assertEqual(d["date_to"], "2027-01-17")

    def test_past_date_dropped(self):
        d = rqia._rule_extract("2026/12/20 有空房嗎", _TODAY)
        self.assertEqual(d["date_from"], "")
        self.assertEqual(d["date_to"], "")

    def test_hotel(self):
        d = rqia._rule_extract("飛樂米有什麼房間", _TODAY)
        self.assertEqual(d["hotel"], "飛樂米")
        self.assertEqual(d["room_name"], "")


class TestFinalizeDates(unittest.TestCase):
    def test_default_checkout(self):
        st = {"date_from": "2027-05-01", "date_to": ""}
        rqia._finalize_dates(st, _TODAY)
        self.assertEqual(st["date_to"], "2027-05-03")

    def test_cap_7_days(self):
        st = {"date_from": "2027-05-01", "date_to": "2027-05-12"}
        rqia._finalize_dates(st, _TODAY)
        self.assertEqual(st["date_to"], "2027-05-07")
        self.assertIn("7", st["note"])

    def test_swapped(self):
        st = {"date_from": "2027-05-03", "date_to": "2027-05-01"}
        rqia._finalize_dates(st, _TODAY)
        self.assertEqual((st["date_from"], st["date_to"]),
                         ("2027-05-01", "2027-05-03"))

    def test_past_dropped(self):
        st = {"date_from": "2026-12-01", "date_to": "2026-12-03"}
        rqia._finalize_dates(st, _TODAY)
        self.assertEqual((st["date_from"], st["date_to"]), ("", ""))


_ROWS = [
    {"CPName": "藍海天晴", "PDName": "海鷗陽台雙人房", "Date": "2027-05-01",
     "NowPdCount": 2, "PdCount": 3, "NowQueueCount": 0, "PriceNet": 2480},
    {"CPName": "藍海天晴", "PDName": "海豚陽台雙人房", "Date": "2027-05-02",
     "NowPdCount": 0, "PdCount": 3, "NowQueueCount": 1, "PriceNet": 2480},
    {"CPName": "藍海天晴", "PDName": "海鷗陽台雙人房", "Date": "2027-05-09",
     "NowPdCount": 1, "PdCount": 3, "NowQueueCount": 0, "PriceNet": 2480},
]


class TestRunDetail(unittest.TestCase):
    def test_vacancy_with_hotel_and_dates(self):
        chat = "客人: 2027/5/1-5/3 天晴有空房嗎?\n"
        with mock.patch.object(rqia, "collect_room_rows",
                               return_value=([dict(r) for r in _ROWS], [])), \
                mock.patch.object(rgt, "fetch_gallery_rooms", return_value=[]):
            out = rqia.run_detail(chat, force_fallback=True)
        self.assertEqual(out["state"], "vacancy")
        self.assertEqual(out["hotel"], "藍海天晴")
        self.assertIn("2027-05-01 ~ 2027-05-03", out["report"])
        # 5/9 超出日期範圍 -> 不入摘要
        self.assertNotIn("2027-05-09", out["report"])

    def test_vacancy_carries_gallery_rooms(self):
        # 空房查詢(無日期, 有空房意圖)也帶 Gallery 房間資料(前九間),
        # 上游 chat_vllm_suggest 據此改用房間資訊輪播卡。
        rooms = [{"name": f"房{n}", "pdid": str(n), "photo_url": "u",
                  "price_weekday": "2480", "price_holiday": "2880",
                  "detail_url": "d"} for n in range(12)]
        with mock.patch.object(rqia, "collect_room_rows",
                               return_value=([dict(r) for r in _ROWS], [])), \
                mock.patch.object(rgt, "fetch_gallery_rooms", return_value=rooms):
            out = rqia.run_detail("查詢藍海天晴空房",
                                  question="查詢藍海天晴空房",
                                  force_fallback=True)
        self.assertEqual(out["state"], "vacancy")
        self.assertEqual(len(out["rooms"]), 9)  # 無房型名 -> 前九間
        self.assertEqual(out["gallery_url"],
                         "https://www.summer-blue.com/Room.aspx/Gallery/2")

    def test_vacancy_gallery_failure_keeps_summary(self):
        # Gallery 抓取失敗 -> rooms 空, 空房摘要照常(上游降級通用卡片)
        with mock.patch.object(rqia, "collect_room_rows",
                               return_value=([dict(r) for r in _ROWS], [])), \
                mock.patch.object(rgt, "fetch_gallery_rooms",
                                  side_effect=RuntimeError("HTTP 500")):
            out = rqia.run_detail("查詢藍海天晴空房",
                                  question="查詢藍海天晴空房",
                                  force_fallback=True)
        self.assertEqual(out["state"], "vacancy")
        self.assertEqual(out["rooms"], [])
        self.assertIn("空房查詢", out["report"])

    def test_rooms_with_hotel(self):
        chat = "客人: 天晴的房間資訊"
        rooms = [{"name": "海鷗陽台雙人房", "pdid": "51", "photo_url": "u1",
                  "price_weekday": "2480", "price_holiday": "2880",
                  "detail_url": "d1"}]
        with mock.patch.object(rgt, "fetch_gallery_rooms", return_value=rooms):
            out = rqia.run_detail(chat, force_fallback=True)
        self.assertEqual(out["state"], "rooms")
        self.assertEqual(out["rooms"], rooms)
        self.assertEqual(out["gallery_url"],
                         "https://www.summer-blue.com/Room.aspx/Gallery/2")
        self.assertIn("海鷗陽台雙人房", out["report"])

    def test_ask_hotel_without_hotel_vacancy(self):
        chat = "客人: 2027/6/1-6/3 有空房嗎"
        out = rqia.run_detail(chat, force_fallback=True)
        self.assertEqual(out["state"], "ask_hotel")
        self.assertEqual(out["ask_kind"], "vacancy")
        self.assertEqual(out["report"], rqia._ASK_HOTEL_TEXT)

    def test_ask_hotel_without_hotel_rooms(self):
        chat = "客人: 房間資訊看一下"
        out = rqia.run_detail(chat, force_fallback=True)
        self.assertEqual(out["state"], "ask_hotel")
        self.assertEqual(out["ask_kind"], "rooms")

    def test_run_returns_report(self):
        chat = "客人: 飛樂米有什麼房間"
        rooms = [{"name": "愛爾蘭海雙人房", "pdid": "803", "photo_url": "u",
                  "price_weekday": "2880", "price_holiday": "3180",
                  "detail_url": "d"}]
        with mock.patch.object(rgt, "fetch_gallery_rooms", return_value=rooms):
            txt = rqia.run(chat, force_fallback=True)
        self.assertIn("愛爾蘭海雙人房", txt)


if __name__ == "__main__":
    unittest.main()


class TestHotelChoiceReset(unittest.TestCase):
    """「有哪些民宿可選」型提問: 重置歷史舊日期/民宿, 空房意圖進 ask_hotel。"""

    _HISTORY = ("民宿方: 建聖您好! 2027/5/1~5/3 藍海天晴空房充裕\n"
                "客人: 那飛樂米的空房狀況\n"
                "民宿方: 飛樂米 5/1~5/3 全部可訂\n")

    def test_choice_question_detected(self):
        self.assertTrue(rqia.is_hotel_choice_question("我想查詢空房狀況, 有哪些民宿可以選擇?"))
        self.assertTrue(rqia.is_hotel_choice_question("哪一家民宿有空房"))
        self.assertFalse(rqia.is_hotel_choice_question("查詢藍海天晴空房"))
        self.assertFalse(rqia.is_hotel_choice_question("天晴的房間資訊"))

    def test_wants_vacancy(self):
        self.assertTrue(rqia.wants_vacancy("我想查詢空房狀況"))
        self.assertTrue(rqia.wants_vacancy("房況如何"))
        self.assertFalse(rqia.wants_vacancy("天晴的房間資訊"))

    def test_extract_reset_with_question(self):
        # 歷史有舊民宿/舊日期, 最新提問是「有哪些民宿可選」-> 全部重置
        with mock.patch.object(rqia, "_llm_extract", return_value={
                "date_from": "2027-05-01", "date_to": "2027-05-03",
                "hotel": "藍海天晴", "room_name": ""}):
            st = rqia.node_extract({
                "conversation": self._HISTORY + "客人: 我想查詢空房狀況, 有哪些民宿可以選擇?\n",
                "question": "我想查詢空房狀況, 有哪些民宿可以選擇?"})
        self.assertEqual(st["hotel"], "")
        self.assertEqual(st["date_from"], "")
        self.assertTrue(st["want_vacancy"])  # 提問含「空房」

    def test_room_info_not_misled_by_history(self):
        # 歷史問過空房, 現在問房間資訊(無日期)-> 不應被導向 vacancy
        with mock.patch.object(rqia, "_llm_extract", return_value={
                "date_from": "", "date_to": "", "hotel": "藍海天晴", "room_name": ""}):
            st = rqia.node_extract({
                "conversation": self._HISTORY + "客人: 請問天晴的房間資訊\n",
                "question": "請問天晴的房間資訊"})
        self.assertFalse(st["want_vacancy"])
        self.assertEqual(rqia.route_after_extract(st), "rooms")

    def test_route_vacancy_by_intent_without_date(self):
        st = {"want_vacancy": True}
        self.assertEqual(rqia.route_after_extract(st), "vacancy")
        st = {"want_vacancy": False}
        self.assertEqual(rqia.route_after_extract(st), "rooms")

    def test_ask_hotel_vacancy_kind_for_choice_question(self):
        # 完整情境: 選擇題提問 -> ask_hotel, 按鈕文字是「查詢X空房」
        with mock.patch.object(rqia, "_llm_extract", return_value={
                "date_from": "2027-05-01", "date_to": "2027-05-03",
                "hotel": "藍海天晴", "room_name": ""}):
            out = rqia.run_detail(
                "有哪些民宿可選",
                question="我想查詢空房狀況, 有哪些民宿可以選擇?",
                chat_text=self._HISTORY + "客人: 我想查詢空房狀況, 有哪些民宿可以選擇?")
        self.assertEqual(out["state"], "ask_hotel")
        self.assertEqual(out["ask_kind"], "vacancy")

    def test_vacancy_without_date_defaults_today(self):
        # 點選「查詢藍海天晴空房」(無日期)-> 以今天起算查空房 + 註記
        today = _dt.date.today().isoformat()
        with mock.patch.object(rqia, "collect_room_rows") as m, \
                mock.patch.object(rgt, "fetch_gallery_rooms", return_value=[]):
            m.return_value = ([dict(r) for r in _ROWS], [])
            out = rqia.run_detail("查詢藍海天晴空房",
                                  question="查詢藍海天晴空房",
                                  force_fallback=True)
        self.assertEqual(out["state"], "vacancy")
        self.assertEqual(m.call_args[0][1], today)  # dtstart = 今天
        self.assertIn("未指定日期", out["report"])


# ---------- 詳情頁照片(狀態4 有房型名 -> carousel 照片卡) ----------

# 詳情頁 fixture: entity/反斜線 src、srcset 寬度殘留、縮圖變體、logo 混雜
_DETAIL_HTML = (
    '<img src="https://www.summer-blue.com/Resources\\&#x85CD;\\'
    'catalog_馬公海景四人房\\D81_4029-sea.jpg">'
    '<img src="https://www.summer-blue.com/Resources\\'
    'catalog_馬公海景四人房\\D81_4029-sea,w600.jpg 600w">'
    '<img src="/images/logo/logo_sb.png">'
    '<img src="/images/宇晴旅行社logo1.jpg">'
    '<img src="https://www.summer-blue.com/Resources/'
    'catalog_馬公海景四人房/D81_4030-sea.jpg">'
    '<img src="https://www.summer-blue.com/Resources/&#x85CD;/'
    'catalog_馬公海景四人房/D81_4029-sea.jpg">'
)


class TestParseRoomPagePhotos(unittest.TestCase):
    def test_filters_and_dedupes(self):
        urls = rgt.parse_room_page_photos(_DETAIL_HTML)
        self.assertEqual(len(urls), 2)  # 全解析度兩張(去重); 縮圖/logo 排除
        for u in urls:
            self.assertTrue(u.startswith("https://"))
            self.assertIn("catalog_", u)
            self.assertNotIn(",w600", u)
        # 第一張保留頁面順序, entity/反斜線已正規化
        self.assertIn("D81_4029-sea.jpg", urls[0])
        self.assertNotIn("\\", urls[0])

    def test_cap_ten(self):
        html = "".join(
            f'<img src="https://x/{n}/catalog_r/D{n}.jpg">' for n in range(15))
        self.assertEqual(len(rgt.parse_room_page_photos(html)), 10)

    def test_empty(self):
        self.assertEqual(rgt.parse_room_page_photos(""), [])
        self.assertEqual(rgt.parse_room_page_photos(None), [])


_ROOMS_4 = [
    {"name": "馬公海景四人房", "pdid": "1", "photo_url": "u1",
     "price_weekday": "4280", "price_holiday": "4880",
     "detail_url": "https://www.summer-blue.com/product/item/?pdid=1"},
]
_PHOTOS = ["https://www.summer-blue.com/p/1.jpg",
           "https://www.summer-blue.com/p/2.jpg"]


class TestNodeRoomsWithPhotos(unittest.TestCase):
    def _state(self, room_name="馬公海景四人房"):
        return {"conversation": f"{room_name}的照片", "question": f"{room_name}的照片",
                "hotel": "藍海風晴", "room_name": room_name}

    def test_fetches_detail_photos(self):
        with mock.patch.object(rgt, "fetch_gallery_rooms",
                               return_value=[dict(r) for r in _ROOMS_4]), \
                mock.patch.object(rgt, "fetch_room_page_photos",
                                  return_value=list(_PHOTOS)) as m:
            out = rqia.node_rooms(self._state())
        m.assert_called_once_with("https://www.summer-blue.com/product/item/?pdid=1")
        self.assertEqual(out["room_photos"], _PHOTOS)
        self.assertEqual(out["detail_url"],
                         "https://www.summer-blue.com/product/item/?pdid=1")
        res = rqia._result(out)
        self.assertEqual(res["state"], "rooms")
        self.assertEqual(res["room_photos"], _PHOTOS)
        self.assertEqual(res["room_name"], "馬公海景四人房")
        self.assertEqual(res["detail_url"],
                         "https://www.summer-blue.com/product/item/?pdid=1")

    def test_no_room_name_skips_fetch(self):
        with mock.patch.object(rgt, "fetch_gallery_rooms",
                               return_value=[dict(r) for r in _ROOMS_4]), \
                mock.patch.object(rgt, "fetch_room_page_photos") as m:
            out = rqia.node_rooms(self._state(room_name=""))
        m.assert_not_called()
        self.assertEqual(out["room_photos"], [])

    def test_fetch_failure_keeps_rooms_reply(self):
        with mock.patch.object(rgt, "fetch_gallery_rooms",
                               return_value=[dict(r) for r in _ROOMS_4]), \
                mock.patch.object(rgt, "fetch_room_page_photos",
                                  side_effect=RuntimeError("HTTP 500")):
            out = rqia.node_rooms(self._state())
        self.assertEqual(out["room_photos"], [])
        self.assertIn("馬公海景四人房", out["reply"])
        self.assertEqual(rqia._result(out)["room_photos"], [])
