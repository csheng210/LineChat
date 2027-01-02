r"""tests/test_reply_record.py - AI 回覆附加進聊天紀錄的純邏輯測試 (不打網路/LINE)。

在 LineChatEventHandle 目錄執行:
  .venv\Scripts\python.exe -m unittest discover -s tests -v
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

import config  # noqa: E402
import reply_record  # noqa: E402
from formats import flex_general_card  # noqa: E402
from formats import flex_travel_plan_card  # noqa: E402

SUG = {"hotelname": "澎湖民宿藍海天晴", "name": "陳建聖b",
       "chat_file": "澎湖民宿藍海天晴-2026_12_31-陳建聖b.json"}
FNAME = "澎湖民宿藍海天晴-2026_12_31-陳建聖b.json"


def _flex_msg(body: str, guest_name: str = "陳建聖b") -> dict:
    flex = flex_general_card.build_flex(body, guest_name=guest_name,
                                        hotel_name="藍海天晴",
                                        contact_urls={"default": "https://example.com"})
    return {"type": "flex", "altText": flex["altText"], "contents": flex["contents"]}


class FlexFlattenTests(unittest.TestCase):
    """展平格式 = LINE WEB 記錄: 文字節點依序空格相連, 換行轉空格。"""

    def test_general_card_matches_web_record_format(self):
        text = reply_record.flex_to_record_text(_flex_msg("第一行\n第二行\n第三行"))
        self.assertEqual(text, "AI客服回覆 陳建聖b 第一行 第二行 第三行 聯絡我們")

    def test_flatten_without_guest_name(self):
        text = reply_record.flex_to_record_text(_flex_msg("內文", guest_name=""))
        self.assertEqual(text, "AI客服回覆 內文 聯絡我們")

    def test_travel_plan_carousel_flattens_all_cards(self):
        card = {"days_count": 1, "travel_start": "2027-06-05",
                "travel_end": "2027-06-05", "intro": "共 1 天",
                "overview": {"stay": ["6/5 15:00 入住"], "transfers": [],
                             "transport": []},
                "days": [{"day": 1, "date": "2027-06-05", "summary": "自由活動",
                          "items": []}],
                "notes": {"checkin": "15:00", "checkout": "11:00",
                          "lines": ["早餐 7~9 點"]}}
        flex = flex_travel_plan_card.build_flex("", plan_card=card,
                                                guest_name="陳建聖b")
        msg = {"type": "flex", "altText": flex["altText"],
               "contents": flex["contents"]}
        text = reply_record.message_to_record_text(msg)
        self.assertIn("AI客服回覆", text)
        self.assertIn("6/5 15:00 入住", text)
        self.assertIn("自由活動 · 返程", text)
        self.assertIn("聯絡我們", text)

    def test_carousel_joins_bubbles_in_order(self):
        b1 = {"header": {"contents": [{"type": "text", "text": "卡一"}]},
              "body": {"contents": [{"type": "text", "text": "內文一"}]}}
        b2 = {"header": {"contents": [{"type": "text", "text": "卡二"}]},
              "body": {"contents": [{"type": "text", "text": "內文二"}]}}
        flex = {"type": "flex", "altText": "輪播",
                "contents": {"type": "carousel", "contents": [b1, b2]}}
        self.assertEqual(reply_record.flex_to_record_text(flex),
                         "卡一 內文一 卡二 內文二")

    def test_message_action_button_counts_label_once(self):
        # message action 按鈕 action.label 與 action.text 同值 -> 只計一次。
        flex = {"contents": {"footer": {"contents": [
            {"type": "button",
             "action": {"type": "message", "label": "聯絡我們", "text": "聯絡我們"}}]}}}
        self.assertEqual(reply_record.flex_to_record_text(flex), "聯絡我們")

    def test_non_dict_returns_empty(self):
        self.assertEqual(reply_record.flex_to_record_text(None), "")
        self.assertEqual(reply_record.flex_to_record_text("x"), "")


class RecordEntryTests(unittest.TestCase):
    def test_text_passthrough_and_flex_flatten(self):
        sent = [{"type": "text", "text": "純文字\n換行"},
                _flex_msg("卡片內文", guest_name="王小明"),
                {"type": "sticker", "stickerId": "1"}]
        entries = reply_record.build_record_entries(sent)
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0], "純文字 換行")
        self.assertTrue(entries[1].startswith("AI客服回覆 王小明"))

    def test_empty_messages(self):
        self.assertEqual(reply_record.build_record_entries([]), [])
        self.assertEqual(reply_record.build_record_entries(None), [])


class ResolveChatFileTests(unittest.TestCase):
    def _mk(self, d: Path, name: str, end_date: str = "") -> None:
        d.mkdir(parents=True, exist_ok=True)
        (d / name).write_text(json.dumps(
            {"account": name.rsplit("-", 2)[0], "endDate": end_date,
             "messages": []}, ensure_ascii=False), encoding="utf-8")

    def test_chat_file_path_used_when_exists(self):
        with tempfile.TemporaryDirectory() as td:
            self._mk(Path(td), FNAME)
            sug = dict(SUG, chat_file=str(Path(td) / FNAME))
            self.assertEqual(reply_record.resolve_chat_file(sug, chat_dir=td), FNAME)

    def test_fallback_latest_end_date_with_hotel_preference(self):
        with tempfile.TemporaryDirectory() as td:
            self._mk(Path(td), "澎湖民宿藍海天晴-2026_12_30-陳建聖b.json", "2026-12-30")
            self._mk(Path(td), "澎湖民宿藍海天晴-2026_12_31-陳建聖b.json", "2026-12-31")
            # 他館同名客人: endDate 更新, 但民宿名不符 -> 不優先。
            self._mk(Path(td), "澎湖民宿藍海風晴-2026_12_31-陳建聖b.json", "2027-01-05")
            sug = dict(SUG, chat_file="不存在.json")
            self.assertEqual(reply_record.resolve_chat_file(sug, chat_dir=td),
                             "澎湖民宿藍海天晴-2026_12_31-陳建聖b.json")

    def test_no_person_returns_none(self):
        with tempfile.TemporaryDirectory() as td:
            self.assertIsNone(
                reply_record.resolve_chat_file({"hotelname": "藍海天晴"}, chat_dir=td))

    def test_missing_dir_returns_none(self):
        sug = dict(SUG, chat_file="")
        self.assertIsNone(
            reply_record.resolve_chat_file(sug, chat_dir="Z:/__no_such_dir__"))


class AppendMessageTests(unittest.TestCase):
    def test_url_and_payload(self):
        with mock.patch.object(reply_record, "requests") as rq:
            rq.post.return_value = mock.Mock(status_code=200, text="{}")
            ok = reply_record.append_message(
                FNAME, {"content": "x", "date": "2026-12-31", "time": "19:59",
                        "type": "text"}, base="http://127.0.0.1:8201/")
            self.assertTrue(ok)
            url = rq.post.call_args[0][0]
            self.assertEqual(url, "http://127.0.0.1:8201/api/chats/"
                                  + urllib.parse.quote(FNAME) + "/append")
            payload = rq.post.call_args[1]["json"]
            self.assertEqual(payload["content"], "x")
            self.assertNotIn("sender", payload)

    def test_http_error_returns_false(self):
        with mock.patch.object(reply_record, "requests") as rq:
            rq.post.return_value = mock.Mock(status_code=422, text="JSON 解析失敗")
            self.assertFalse(reply_record.append_message("a.json", {"content": "x"}))

    def test_exception_returns_false(self):
        with mock.patch.object(reply_record, "requests") as rq:
            rq.post.side_effect = RuntimeError("connection refused")
            self.assertFalse(reply_record.append_message("a.json", {"content": "x"}))


class RecordSuggestionReplyTests(unittest.TestCase):
    def _dir(self, td: str) -> None:
        (Path(td) / FNAME).write_text(json.dumps(
            {"account": "澎湖民宿藍海天晴", "endDate": "2026-12-31",
             "messages": []}, ensure_ascii=False), encoding="utf-8")

    def test_appends_and_publishes_synced(self):
        with tempfile.TemporaryDirectory() as td:
            self._dir(td)
            producer = mock.Mock()
            sent = [{"type": "text", "text": "AI 回覆內容"}]
            with mock.patch.object(config, "AI_REPLY_RECORD", True), \
                 mock.patch.object(reply_record, "append_message", return_value=True) as ap:
                n = reply_record.record_suggestion_reply(
                    SUG, sent, producer=producer, chat_dir=td)
            self.assertEqual(n, 1)
            fname, payload = ap.call_args[0]
            self.assertEqual(fname, FNAME)
            self.assertEqual(payload["content"], "AI 回覆內容")
            self.assertEqual(payload["type"], "text")
            self.assertEqual(payload["src"], "reply_record")
            producer.send.assert_called_once()
            topic = producer.send.call_args[0][0]
            val = json.loads(producer.send.call_args[1]["value"])
            self.assertEqual(topic, config.TOPIC_OUT)
            self.assertEqual(val["source"], "AiReplyRecord")
            self.assertEqual(val["count"], 1)

    def test_booking_two_messages_two_appends(self):
        with tempfile.TemporaryDirectory() as td:
            self._dir(td)
            sent = [_flex_msg("訂房內容"), {"type": "text", "text": "訂金與匯款說明"}]
            with mock.patch.object(config, "AI_REPLY_RECORD", True), \
                 mock.patch.object(reply_record, "append_message", return_value=True) as ap:
                n = reply_record.record_suggestion_reply(SUG, sent, chat_dir=td)
            self.assertEqual(n, 2)
            self.assertEqual([c[0][1]["content"] for c in ap.call_args_list][0][:6],
                             "AI客服回覆")

    def test_disabled_returns_zero(self):
        with mock.patch.object(config, "AI_REPLY_RECORD", False), \
             mock.patch.object(reply_record, "append_message") as ap:
            self.assertEqual(
                reply_record.record_suggestion_reply(SUG, [{"type": "text", "text": "x"}]),
                0)
            ap.assert_not_called()

    def test_missing_file_returns_zero_no_publish(self):
        with tempfile.TemporaryDirectory() as td:
            producer = mock.Mock()
            with mock.patch.object(config, "AI_REPLY_RECORD", True), \
                 mock.patch.object(reply_record, "append_message") as ap:
                n = reply_record.record_suggestion_reply(
                    SUG, [{"type": "text", "text": "x"}],
                    producer=producer, chat_dir=td)
            self.assertEqual(n, 0)
            ap.assert_not_called()
            producer.send.assert_not_called()

    def test_publish_failure_still_returns_count(self):
        with tempfile.TemporaryDirectory() as td:
            self._dir(td)
            producer = mock.Mock()
            producer.send.side_effect = RuntimeError("kafka down")
            with mock.patch.object(config, "AI_REPLY_RECORD", True), \
                 mock.patch.object(reply_record, "append_message", return_value=True):
                n = reply_record.record_suggestion_reply(
                    SUG, [{"type": "text", "text": "x"}],
                    producer=producer, chat_dir=td)
            self.assertEqual(n, 1)


if __name__ == "__main__":
    unittest.main()
