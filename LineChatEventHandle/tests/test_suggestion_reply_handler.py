r"""tests/test_suggestion_reply_handler.py - SuggestionReplyHandler 的純邏輯測試 (不打網路/LINE)。

在 LineChatEventHandle 目錄執行:
  .venv\Scripts\python.exe -m unittest discover -s tests -v
"""
from __future__ import annotations

import json
import sys
import time
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

import config  # noqa: E402
from handlers.suggestion_reply_handler import (  # noqa: E402
    SuggestionReplyHandler, build_line_message, build_manual_line_message,
    build_line_message_parts, build_manual_line_message_parts,
    MANUAL_NOTICE_TEXT, _resolve_channel_token,
)
from handlers import email_notify, manager_notify, telegram_notify  # noqa: E402

SUG = {
    "hotelname": "藍海天晴", "name": "王小明",
    "content": "你好, 想問 2/17 還有房嗎?",
    "reply": "您好, 2/17 尚有空房, 歡迎線上訂。",
    "ok": True, "basis": [], "caveat": None,
    "chat_file": "藍海天晴-2027-02-16-王小明.json", "error": None,
    "reply_token": "rt-wang", "user_id": "U-wang",
    "classification": [{"category": "1. 線上訂房", "score": 75},
                       {"category": "2. 空房查詢與房間資訊價格", "score": 92}],
}
EVENT = {"source": "LineChatEventHandle", "at": "2027-01-01T10:00:00+08:00",
         "count": 1, "suggestions": [SUG]}


class TestBuildLineMessage(unittest.TestCase):
    def test_includes_required_fields(self):
        msg = build_line_message(SUG)
        for s in ("藍海天晴", "王小明", "2/17", "尚有空房"):
            self.assertIn(s, msg)
        self.assertIn("民宿名稱: 藍海天晴", msg)
        self.assertIn("客戶名稱: 王小明", msg)
        self.assertIn("客戶最新訊息: 你好, 想問 2/17 還有房嗎?", msg)
        self.assertIn("建議回覆: 您好, 2/17 尚有空房, 歡迎線上訂。", msg)

    def test_empty_content_and_reply_fallbacks(self):
        msg = build_line_message({"hotelname": "H", "name": "P",
                                  "content": "", "reply": "", "error": "boom"})
        self.assertIn("客戶最新訊息: (無)", msg)
        self.assertIn("(產出失敗: boom)", msg)

    def test_long_fields_truncated(self):
        sug = dict(SUG, content="x" * 500, reply="y" * 500)
        msg = build_line_message(sug)
        self.assertIn("x" * 300 + "...", msg)
        self.assertIn("y" * 300 + "...", msg)
        self.assertNotIn("x" * 301, msg)

    def test_missing_names_fallback(self):
        msg = build_line_message({"content": "hi", "reply": "yo"})
        self.assertIn("民宿名稱: ?", msg)
        self.assertIn("客戶名稱: ?", msg)

    def test_top_classification_line(self):
        # 得分最高的分類要出現在管理者訊息中(含分數)。
        msg = build_line_message(SUG)
        self.assertIn("最高分類: 2. 空房查詢與房間資訊價格 (92分)", msg)

    def test_top_classification_no_score(self):
        msg = build_line_message(dict(SUG, classification=[{"category": "9. 澎湖花火節活動資訊"}]))
        self.assertIn("最高分類: 9. 澎湖花火節活動資訊", msg)
        self.assertNotIn("None", msg)

    def test_top_classification_empty(self):
        msg = build_line_message({"content": "hi", "reply": "yo"})
        self.assertIn("最高分類: (無分類)", msg)




CAT10 = "10. 澎湖行程推薦與澎湖租車與代訂船票與代訂機票"

class TestTravelAgentStateLine(unittest.TestCase):
    """第 10 類 -> 管理者通知帶上 travel_agent 執行狀態."""

    def _sug(self, ref):
        return dict(SUG, classification=[{"category": CAT10, "score": 85}],
                    references=[ref])

    def test_state3_recommend(self):
        sug = self._sug({"origin": "agent", "agent": "travel_agent",
                         "agent_state": "3", "mode": "recommend"})
        msg = build_line_message(sug)
        self.assertIn("travel_agent: 狀態3 行程推薦(recommend)", msg)

    def test_state3_catalog(self):
        sug = self._sug({"origin": "agent", "agent": "travel_agent",
                         "agent_state": "3", "mode": "catalog"})
        self.assertIn("travel_agent: 狀態3 型錄(catalog)",
                      build_line_message(sug))

    def test_state1_2_4_5(self):
        for st, label in (("1", "狀態1 寫旅遊計畫書"),
                          ("2", "狀態2 行前通知"),
                          ("4", "狀態4 型錄(catalog)"),
                          ("5", "狀態5 人工處理"),
                          ("6", "狀態6 機票資訊"),
                          ("7", "狀態7 船票資訊"),
                          ("8", "狀態8 租車資訊")):
            sug = self._sug({"origin": "agent", "agent": "travel_agent",
                             "agent_state": st})
            self.assertIn("travel_agent: " + label, build_line_message(sug))

    def test_state3_recommend_label(self):
        sug = self._sug({"origin": "agent", "agent": "travel_agent",
                         "agent_state": "3"})
        self.assertIn("travel_agent: 狀態3 行程推薦(recommend)",
                      build_line_message(sug))

    def test_no_agent_state_info(self):
        sug = self._sug({"origin": "agent", "agent": "travel_agent"})
        self.assertIn("travel_agent: (無狀態資訊)", build_line_message(sug))
        sug = self._sug({"origin": "agent", "agent": "room_booking_agent",
                         "agent_state": "2"})
        self.assertIn("travel_agent: (無 agent 狀態資訊)", build_line_message(sug))

    def test_other_category_no_travel_line(self):
        msg = build_line_message(SUG)  # 最高分類第 2 類
        self.assertNotIn("travel_agent", msg)

class TestBuildManualLineMessage(unittest.TestCase):


    """人工處理管理者訊息(build_manual_line_message)。"""

    def test_fields_and_notice_ok(self):
        msg = build_manual_line_message(SUG, notice_ok=True)
        self.assertIn("[LINE 人工處理]", msg)
        self.assertIn("民宿名稱: 藍海天晴", msg)
        self.assertIn("客戶名稱: 王小明", msg)
        self.assertIn("客戶最新訊息:", msg)
        self.assertIn("最高分類: 2. 空房查詢與房間資訊價格 (92分)", msg)
        self.assertIn("客人已收到", msg)
        self.assertIn("請協助回覆客人", msg)
        self.assertIn("AI 建議(供參考):", msg)

    def test_notice_failure_line(self):
        msg = build_manual_line_message(SUG, notice_ok=False)
        self.assertIn("請尽速主動回覆", msg)
        self.assertNotIn("客人已收到", msg)

    def test_no_reply_omits_ai_suggestion(self):
        msg = build_manual_line_message(dict(SUG, reply=""), notice_ok=True)
        self.assertNotIn("AI 建議", msg)

    def test_missing_names_and_classification(self):
        msg = build_manual_line_message({"content": "hi"}, notice_ok=True)
        self.assertIn("民宿名稱: ?", msg)
        self.assertIn("客戶名稱: ?", msg)
        self.assertIn("最高分類: (無分類)", msg)


class TestManualHandoff(unittest.TestCase):
    """最高分類第 12 類/無分類 -> 人工處理: 通知客人轉人工 + 管理者協助回覆。"""

    def _handler(self) -> SuggestionReplyHandler:
        return SuggestionReplyHandler(producer=None, topics=[config.TOPIC_REPLY_OUT])

    def _run(self, classification, *, notice_ok=True, mgr_flag=True, recipient="管理者"):
        h = self._handler()
        sent = []
        h._send_line = lambda text: sent.append(text)
        with mock.patch.object(config, "DEBUG_SEND_ONLY_SPECIALUSER", True), \
             mock.patch.object(config, "DEBUG_SEND_ONLY_USER_ID", "U-special"), \
             mock.patch.object(config, "ALERT_REPLY_SUGGEST_MGR", mgr_flag), \
             mock.patch.object(config, "ALERT_LINE_RECIPIENT", recipient), \
             mock.patch.object(config, "TELEGRAM_BOT_TOKEN", ""), \
             mock.patch.object(config, "TELEGRAM_MANAGER_CHAT_ID", ""), \
             mock.patch.object(config, "SMTP_USER", ""), \
             mock.patch.object(config, "SMTP_APP_PASSWORD", ""), \
             mock.patch.object(config, "ALERT_EMAIL_RECIPIENT", ""), \
             mock.patch.object(h, "_reply_via_token", return_value=notice_ok) as rt:
            h._process([dict(SUG, user_id="U-special", classification=classification)])
        return rt, sent

    def test_category_12_notice_and_manager(self):
        rt, sent = self._run([{"category": "12. 其他不屬於上面11個分類", "score": 88},
                              {"category": "2. 空房查詢與房間資訊價格", "score": 40}])
        rt.assert_called_once()
        self.assertEqual(rt.call_args[0][1], MANUAL_NOTICE_TEXT)
        self.assertEqual(len(sent), 3)
        self.assertIn("[LINE 人工處理]", sent[0])
        self.assertIn("最高分類: 12. 其他不屬於上面11個分類 (88分)", sent[0])
        self.assertIn("客人已收到", sent[0])
        self.assertIn("請協助回覆客人", sent[0])
        self.assertIn("reply token", sent[2])

    def test_no_classification_notice_and_manager(self):
        rt, sent = self._run([])
        rt.assert_called_once()
        self.assertEqual(len(sent), 3)
        self.assertIn("最高分類: (無分類)", sent[0])
        self.assertIn("客人已收到", sent[0])

    def test_notice_failure_marked_for_manager(self):
        rt, sent = self._run([{"category": "12. 其他不屬於上面11個分類", "score": 88}],
                             notice_ok=False)
        rt.assert_called_once()
        self.assertIn("請尽速主動回覆", sent[2])

    def test_manual_ignores_mgr_alert_flag_off(self):
        # 人工處理通知是流程核心, 不受 ALERT_REPLY_SUGGEST_MGR 開關控制。
        rt, sent = self._run([{"category": "12. 其他不屬於上面11個分類", "score": 88}],
                             mgr_flag=False)
        rt.assert_called_once()
        self.assertEqual(len(sent), 3)

    def test_manual_skips_line_when_no_recipient(self):
        rt, sent = self._run([{"category": "12. 其他不屬於上面11個分類", "score": 88}],
                             recipient="")
        rt.assert_called_once()  # 客人轉通知仍送
        self.assertEqual(sent, [])

    def test_classified_still_direct_replies(self):
        rt, sent = self._run([{"category": "2. 空房查詢與房間資訊價格", "score": 90}])
        rt.assert_called_once()
        self.assertEqual(len(sent), 3)
        self.assertIn("已用 reply token 直接回覆客人", sent[2])
        self.assertNotIn("[LINE 人工處理]", sent[0])


class TestManagerThreeMessages(unittest.TestCase):
    """管理者通知 LINE 三則分送: meta / 建議回覆內文 / reply token 紀錄(不走 Push API)。"""

    def _run(self, classification, *, reply_ok=True):
        h = SuggestionReplyHandler(producer=None, topics=[config.TOPIC_REPLY_OUT])
        sent = []
        h._send_line = lambda text: sent.append(text)
        with mock.patch.object(config, "DEBUG_SEND_ONLY_SPECIALUSER", True), \
             mock.patch.object(config, "DEBUG_SEND_ONLY_USER_ID", "U-special"), \
             mock.patch.object(config, "ALERT_REPLY_SUGGEST_MGR", True), \
             mock.patch.object(config, "ALERT_LINE_RECIPIENT", "管理者"), \
             mock.patch.object(config, "TELEGRAM_BOT_TOKEN", ""), \
             mock.patch.object(config, "TELEGRAM_MANAGER_CHAT_ID", ""), \
             mock.patch.object(config, "SMTP_USER", ""), \
             mock.patch.object(config, "SMTP_APP_PASSWORD", ""), \
             mock.patch.object(config, "ALERT_EMAIL_RECIPIENT", ""), \
             mock.patch.object(h, "_reply_via_token", return_value=reply_ok):
            h._process([dict(SUG, user_id="U-special", classification=classification)])
        return sent

    def test_parts_builders(self):
        meta, reply, extra = build_line_message_parts(SUG)
        self.assertIn("[LINE 回覆建議]", meta)
        self.assertIn("客戶最新訊息", meta)
        self.assertEqual(reply, SUG["reply"])
        self.assertEqual(extra, "")
        meta2, reply2, extra2 = build_manual_line_message_parts(SUG, True)
        self.assertIn("[LINE 人工處理]", meta2)
        self.assertIn("客人已收到", meta2)
        self.assertEqual(reply2, SUG["reply"])
        self.assertIn("reply token", extra2)

    def test_manual_three_messages(self):
        sent = self._run([{"category": "12. 其他不屬於上面11個分類", "score": 88}])
        self.assertEqual(len(sent), 3)
        self.assertIn("[LINE 人工處理]", sent[0])
        self.assertIn("請協助回覆客人", sent[0])
        self.assertEqual(sent[1], SUG["reply"])
        self.assertIn("reply token", sent[2])

    def test_manual_notice_failure_recorded(self):
        sent = self._run([{"category": "12. 其他不屬於上面11個分類", "score": 88}],
                         reply_ok=False)
        self.assertEqual(len(sent), 3)
        self.assertIn("請尽速主動回覆", sent[2])

    def test_classified_direct_three_messages(self):
        sent = self._run([{"category": "2. 空房查詢與房間資訊價格", "score": 90}])
        self.assertEqual(len(sent), 3)
        self.assertIn("[LINE 回覆建議]", sent[0])
        self.assertEqual(sent[1], SUG["reply"])
        self.assertIn("已用 reply token 直接回覆客人", sent[2])

    def test_classified_no_direct_skips_third(self):
        sent = self._run([{"category": "2. 空房查詢與房間資訊價格", "score": 90}], reply_ok=False)
        self.assertEqual(len(sent), 2)


class TestManagerAlertChannels(unittest.TestCase):
    """管理者通知固定順序 Telegram -> Gmail -> LINE(補位只在前面通道失敗時接手)。"""

    def _run(self, *, tg_ready=True, tg_ok=True, email_ready=True, email_ok=True,
             line_ready=True, line_rc=0):
        h = SuggestionReplyHandler(producer=None, topics=[config.TOPIC_REPLY_OUT])
        sent, tg_calls, email_calls = [], [], []
        h._send_line = lambda text: sent.append(text) or line_rc

        def fake_tg(text, *, token, chat_id, timeout_s):
            tg_calls.append(text)
            return tg_ok

        def fake_email(body, *, subject, user, password, to, host, port, timeout_s):
            email_calls.append((subject, body))
            return email_ok

        with mock.patch.multiple(config,
                                 ALERT_LINE_RECIPIENT="管理者" if line_ready else "",
                                 TELEGRAM_BOT_TOKEN="tok" if tg_ready else "",
                                 TELEGRAM_MANAGER_CHAT_ID="123" if tg_ready else "",
                                 TELEGRAM_TIMEOUT_S=5,
                                 SMTP_USER="u@gmail.com" if email_ready else "",
                                 SMTP_APP_PASSWORD="pw" if email_ready else "",
                                 ALERT_EMAIL_RECIPIENT="mgr@gmail.com" if email_ready else "",
                                 SMTP_HOST="smtp.gmail.com", SMTP_PORT=587, SMTP_TIMEOUT_S=5,
                                 DEBUG_SEND_ONLY_SPECIALUSER=True,
                                 DEBUG_SEND_ONLY_USER_ID="U-special"), \
             mock.patch.object(h, "_reply_via_token", return_value=True), \
             mock.patch.object(telegram_notify, "telegram_send", side_effect=fake_tg), \
             mock.patch.object(email_notify, "email_send", side_effect=fake_email):
            h._process([dict(SUG, user_id="U-special",
                             classification=[{"category": "12. 其他不屬於上面11個分類", "score": 88}])])
        return sent, tg_calls, email_calls

    def test_telegram_ok_others_idle(self):
        sent, tg, em = self._run()
        self.assertEqual(len(tg), 3)
        self.assertEqual(em, [])
        self.assertEqual(sent, [])

    def test_telegram_fail_gmail_backup(self):
        sent, tg, em = self._run(tg_ok=False)
        self.assertEqual(len(tg), 3)
        self.assertEqual(len(em), 1)
        self.assertIn("[人工處理]", em[0][0])
        self.assertEqual(sent, [])

    def test_telegram_gmail_fail_line_backup(self):
        sent, tg, em = self._run(tg_ok=False, email_ok=False)
        self.assertEqual(len(sent), 3)
        self.assertEqual(len(em), 1)

    def test_tg_unconfigured_gmail_ok(self):
        sent, tg, em = self._run(tg_ready=False)
        self.assertEqual(tg, [])
        self.assertEqual(len(em), 1)
        self.assertEqual(sent, [])

    def test_tg_gmail_unconfigured_line(self):
        sent, tg, em = self._run(tg_ready=False, email_ready=False)
        self.assertEqual(len(sent), 3)

    def test_all_unconfigured_skips(self):
        sent, tg, em = self._run(tg_ready=False, email_ready=False, line_ready=False)
        self.assertEqual((sent, tg, em), ([], [], []))

    def test_line_fail_returns_no_channel(self):
        sent, tg, em = self._run(tg_ok=False, email_ok=False, line_rc=7)
        self.assertEqual(len(sent), 3)  # 仍嘗試送 LINE, 但全失敗 -> 通知遺失(不報錯)


class TestSendManualNotice(unittest.TestCase):
    def test_missing_reply_token_fails(self):
        h = SuggestionReplyHandler(producer=None, topics=[config.TOPIC_REPLY_OUT])
        with mock.patch.object(h, "_reply_via_token") as rt:
            ok = h._send_manual_notice({"reply_token": "  ", "hotelname": "H", "name": "P"})
        self.assertFalse(ok)
        rt.assert_not_called()

    def test_success_uses_notice_text(self):
        h = SuggestionReplyHandler(producer=None, topics=[config.TOPIC_REPLY_OUT])
        with mock.patch.object(h, "_reply_via_token", return_value=True) as rt:
            ok = h._send_manual_notice({"reply_token": "rt-1", "hotelname": "藍海天晴", "name": "P"})
        self.assertTrue(ok)
        self.assertEqual(rt.call_args[0][1], MANUAL_NOTICE_TEXT)

    def test_notice_uses_flex_general_card(self):
        # SUGGEST_FLEX_CARD ON -> 轉人工通知以 flex_general_card.py 卡片送出。
        h = SuggestionReplyHandler(producer=None, topics=[config.TOPIC_REPLY_OUT])
        with mock.patch.object(h, "_reply_via_token", return_value=True) as rt, \
             mock.patch.object(config, "SUGGEST_FLEX_CARD", True):
            ok = h._send_manual_notice({"reply_token": "rt-1", "hotelname": "藍海天晴", "name": "P"})
        self.assertTrue(ok)
        flex = rt.call_args.kwargs.get("flex")
        self.assertIsNotNone(flex)
        self.assertEqual(flex.get("type"), "flex")
        self.assertIn(MANUAL_NOTICE_TEXT, json.dumps(flex, ensure_ascii=False))

    def test_notice_flex_off_plain_text(self):
        # SUGGEST_FLEX_CARD OFF -> 不帶 flex, 純文字通知。
        h = SuggestionReplyHandler(producer=None, topics=[config.TOPIC_REPLY_OUT])
        with mock.patch.object(h, "_reply_via_token", return_value=True) as rt, \
             mock.patch.object(config, "SUGGEST_FLEX_CARD", False):
            ok = h._send_manual_notice({"reply_token": "rt-1", "hotelname": "藍海天晴", "name": "P"})
        self.assertTrue(ok)
        self.assertNotIn("flex", rt.call_args.kwargs)


class TestHandlerDispatch(unittest.TestCase):
    def _handler(self) -> SuggestionReplyHandler:
        return SuggestionReplyHandler(producer=None, topics=[config.TOPIC_REPLY_OUT])

    def test_topics(self):
        h = self._handler()
        self.assertEqual(h.topics, [config.TOPIC_REPLY_OUT])

    def test_process_sends_one_line_per_suggestion_in_order(self):
        h = self._handler()
        sent = []
        h._send_line = lambda text: sent.append(text)
        sug2 = dict(SUG, hotelname="藍海風晴", name="陳大")
        with mock.patch.multiple(config, ALERT_LINE_RECIPIENT="管理者",
                                 TELEGRAM_BOT_TOKEN="", TELEGRAM_MANAGER_CHAT_ID="",
                                 SMTP_USER="", SMTP_APP_PASSWORD="", ALERT_EMAIL_RECIPIENT=""):
            h._process([SUG, sug2])
        self.assertEqual(len(sent), 4)   # 每組 meta+內文(直回失敗無第三則)
        self.assertIn("王小明", sent[0])
        self.assertIn("陳大", sent[2])

    def test_process_empty_recipient_skips(self):
        h = self._handler()
        h._send_line = mock.Mock()
        with mock.patch.multiple(config, ALERT_LINE_RECIPIENT="",
                                 TELEGRAM_BOT_TOKEN="", TELEGRAM_MANAGER_CHAT_ID="",
                                 SMTP_USER="", SMTP_APP_PASSWORD="", ALERT_EMAIL_RECIPIENT=""):
            h._process([SUG])
        h._send_line.assert_not_called()

    def test_ingest_decodes_bytes_and_dispatches(self):
        h = self._handler()
        got = []
        h._process = lambda sugs: got.append(sugs)
        raw = json.dumps(EVENT, ensure_ascii=False).encode("utf-8")
        h.ingest(raw, config.TOPIC_REPLY_OUT)
        deadline = time.time() + 3
        while not got and time.time() < deadline:
            time.sleep(0.05)
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0][0]["name"], "王小明")

    def test_ingest_bad_value_no_raise(self):
        h = self._handler()
        h._process = mock.Mock()
        h.ingest(b"\xff\xfe not json", config.TOPIC_REPLY_OUT)
        time.sleep(0.1)
        h._process.assert_not_called()

    def test_ingest_empty_suggestions_skipped(self):
        h = self._handler()
        h._process = mock.Mock()
        h.ingest(json.dumps({"count": 0, "suggestions": []}), config.TOPIC_REPLY_OUT)
        time.sleep(0.1)
        h._process.assert_not_called()

    def test_flush_noop(self):
        h = self._handler()
        h.flush_due()
        h.flush_all()


class TestDebugDirectReply(unittest.TestCase):
    def _handler(self) -> SuggestionReplyHandler:
        return SuggestionReplyHandler(producer=None, topics=[config.TOPIC_REPLY_OUT])

    def test_direct_reply_success_still_notifies_manager(self):
        h = self._handler()
        sent = []
        h._send_line = lambda text: sent.append(text)
        with mock.patch.object(config, "DEBUG_SEND_ONLY_SPECIALUSER", True), \
             mock.patch.object(config, "DEBUG_SEND_ONLY_USER_ID", "U-special"), \
             mock.patch.object(config, "ALERT_REPLY_SUGGEST_MGR", True), \
             mock.patch.object(config, "ALERT_LINE_RECIPIENT", "管理者"), \
             mock.patch.object(config, "TELEGRAM_BOT_TOKEN", ""), \
             mock.patch.object(config, "TELEGRAM_MANAGER_CHAT_ID", ""), \
             mock.patch.object(config, "SMTP_USER", ""), \
             mock.patch.object(config, "SMTP_APP_PASSWORD", ""), \
             mock.patch.object(config, "ALERT_EMAIL_RECIPIENT", ""), \
             mock.patch.object(h, "_reply_via_token", return_value=True) as rt:
            h._process([dict(SUG, user_id="U-special")])
        rt.assert_called_once_with("rt-wang", SUG["reply"], "藍海天晴", sug=mock.ANY)
        self.assertEqual(len(sent), 3)
        self.assertIn("王小明", sent[0])
        self.assertIn("已用 reply token 直接回覆客人", sent[2])

    def test_mgr_alert_flag_off_skips_manager(self):
        h = self._handler()
        h._send_line = mock.Mock()
        with mock.patch.object(config, "DEBUG_SEND_ONLY_SPECIALUSER", True), \
             mock.patch.object(config, "DEBUG_SEND_ONLY_USER_ID", "U-special"), \
             mock.patch.object(config, "ALERT_REPLY_SUGGEST_MGR", False), \
             mock.patch.object(h, "_reply_via_token", return_value=True) as rt:
            h._process([dict(SUG, user_id="U-special")])
        rt.assert_called_once()
        h._send_line.assert_not_called()

    def test_direct_reply_failure_falls_back_to_manager(self):
        h = self._handler()
        sent = []
        h._send_line = lambda text: sent.append(text)
        with mock.patch.object(config, "DEBUG_SEND_ONLY_SPECIALUSER", True), \
             mock.patch.object(config, "DEBUG_SEND_ONLY_USER_ID", "U-special"), \
             mock.patch.object(config, "ALERT_LINE_RECIPIENT", "管理者"), \
             mock.patch.object(config, "TELEGRAM_BOT_TOKEN", ""), \
             mock.patch.object(config, "TELEGRAM_MANAGER_CHAT_ID", ""), \
             mock.patch.object(config, "SMTP_USER", ""), \
             mock.patch.object(config, "SMTP_APP_PASSWORD", ""), \
             mock.patch.object(config, "ALERT_EMAIL_RECIPIENT", ""), \
             mock.patch.object(h, "_reply_via_token", return_value=False):
            h._process([dict(SUG, user_id="U-special")])
        self.assertEqual(len(sent), 2)
        self.assertIn("王小明", sent[0])

    def test_other_user_goes_to_manager(self):
        h = self._handler()
        sent = []
        h._send_line = lambda text: sent.append(text)
        with mock.patch.object(config, "DEBUG_SEND_ONLY_SPECIALUSER", True), \
             mock.patch.object(config, "DEBUG_SEND_ONLY_USER_ID", "U-special"), \
             mock.patch.object(config, "ALERT_LINE_RECIPIENT", "管理者"), \
             mock.patch.object(config, "TELEGRAM_BOT_TOKEN", ""), \
             mock.patch.object(config, "TELEGRAM_MANAGER_CHAT_ID", ""), \
             mock.patch.object(config, "SMTP_USER", ""), \
             mock.patch.object(config, "SMTP_APP_PASSWORD", ""), \
             mock.patch.object(config, "ALERT_EMAIL_RECIPIENT", ""), \
             mock.patch.object(h, "_reply_via_token") as rt:
            h._process([dict(SUG, user_id="U-other")])
        rt.assert_not_called()
        self.assertEqual(len(sent), 2)

    def test_flag_off_replies_any_user(self):
        # OFF = AI 回覆模式: 所有客人一律用 reply token 直接回覆(不限 user_id)。
        h = self._handler()
        sent = []
        h._send_line = lambda text: sent.append(text)
        with mock.patch.object(config, "DEBUG_SEND_ONLY_SPECIALUSER", False), \
             mock.patch.object(config, "ALERT_REPLY_SUGGEST_MGR", True), \
             mock.patch.object(config, "ALERT_LINE_RECIPIENT", "管理者"), \
             mock.patch.object(config, "TELEGRAM_BOT_TOKEN", ""), \
             mock.patch.object(config, "TELEGRAM_MANAGER_CHAT_ID", ""), \
             mock.patch.object(config, "SMTP_USER", ""), \
             mock.patch.object(config, "SMTP_APP_PASSWORD", ""), \
             mock.patch.object(config, "ALERT_EMAIL_RECIPIENT", ""), \
             mock.patch.object(h, "_reply_via_token", return_value=True) as rt:
            h._process([dict(SUG, user_id="U-anyone")])
        rt.assert_called_once()
        self.assertEqual(len(sent), 3)
        self.assertIn("已用 reply token 直接回覆客人", sent[2])

    def test_flag_off_replies_even_without_user_id(self):
        # OFF 且事件未帶 user_id: 仍以 reply token 直回(reply token 纔是回覆依據)。
        h = self._handler()
        h._send_line = mock.Mock()
        with mock.patch.object(config, "DEBUG_SEND_ONLY_SPECIALUSER", False), \
             mock.patch.object(config, "ALERT_REPLY_SUGGEST_MGR", False), \
             mock.patch.object(h, "_reply_via_token", return_value=True) as rt:
            h._process([dict(SUG, user_id="")])
        rt.assert_called_once()

    def test_reply_via_token_missing_token_or_text_fails(self):
        h = self._handler()
        with mock.patch.object(config, "LINE_CHANNEL_TOKENS", {}), \
             mock.patch.object(config, "LINE_CHANNEL_ACCESS_TOKEN", ""):
            self.assertFalse(h._reply_via_token("rt", "hi"))
        with mock.patch.object(config, "LINE_CHANNEL_TOKENS", {}), \
             mock.patch.object(config, "LINE_CHANNEL_ACCESS_TOKEN", "tok"):
            self.assertFalse(h._reply_via_token("", "hi"))


class TestChannelTokenResolution(unittest.TestCase):
    """依民宿名取用 channel access token: 精確 -> 互相包含 -> 單一键。"""

    TOKENS = {"澎湖民宿藍海天晴": "t-lanhai", "澎湖民宿藍海風晴": "t-fengqing",
              "飛樂米_澎湖民宿": "t-feilemi"}

    def test_exact_substring_and_fallback(self):
        with mock.patch.object(config, "LINE_CHANNEL_TOKENS", self.TOKENS), \
             mock.patch.object(config, "LINE_CHANNEL_ACCESS_TOKEN", "t-default"):
            self.assertEqual(_resolve_channel_token("澎湖民宿藍海天晴"), "t-lanhai")
            self.assertEqual(_resolve_channel_token("藍海天晴"), "t-lanhai")
            self.assertEqual(_resolve_channel_token("澎湖民宿藍海天晴民宿"), "t-lanhai")
            self.assertEqual(_resolve_channel_token("飛樂米"), "t-feilemi")
            self.assertEqual(_resolve_channel_token("藍海風晴"), "t-fengqing")
            self.assertEqual(_resolve_channel_token("未知民宿"), "t-default")
            self.assertEqual(_resolve_channel_token(""), "t-default")

    def test_empty_values_skipped(self):
        tokens = {"澎湖民宿藍海天晴": "", "藍海天晴": "t-real"}
        with mock.patch.object(config, "LINE_CHANNEL_TOKENS", tokens), \
             mock.patch.object(config, "LINE_CHANNEL_ACCESS_TOKEN", ""):
            self.assertEqual(_resolve_channel_token("澎湖民宿藍海天晴"), "t-real")

    def test_per_hotel_token_used_in_reply(self):
        h = SuggestionReplyHandler(producer=None, topics=[config.TOPIC_REPLY_OUT])
        captured = {}

        def fake_urlopen(req, timeout=None):
            captured["auth"] = req.get_header("Authorization")
            raise RuntimeError("stop here")  # 不打真網路

        with mock.patch.object(config, "LINE_CHANNEL_TOKENS",
                               {"澎湖民宿藍海天晴": "t-lanhai", "飛樂米_澎湖民宿": "t-fly"}), \
             mock.patch.object(config, "LINE_CHANNEL_ACCESS_TOKEN", "t-default"), \
             mock.patch("handlers.suggestion_reply_handler.urllib.request.urlopen",
                        side_effect=fake_urlopen):
            h._reply_via_token("rt-1", "hi", "澎湖民宿藍海天晴")
        self.assertEqual(captured.get("auth"), "Bearer t-lanhai")


class TestFlexDirectReply(unittest.TestCase):
    """flex(上游產的 Flex 訊息)存在且 SUGGEST_FLEX_CARD ON: 直回改送 Flex, 失敗退純文字。"""

    FLEX = {"altText": "王小明 房型房況與價格",
            "contents": {"type": "carousel",
                         "contents": [{"type": "bubble", "size": "micro"}]}}

    def _handler(self) -> SuggestionReplyHandler:
        return SuggestionReplyHandler(producer=None, topics=[config.TOPIC_REPLY_OUT])

    class _Resp:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def test_flex_sent_when_available(self):
        h = self._handler()
        payloads = []

        def fake_urlopen(req, timeout=None):
            payloads.append(json.loads(req.data.decode("utf-8")))
            return self._Resp()

        with mock.patch.object(config, "LINE_CHANNEL_TOKENS", {"藍海天晴": "t-lanhai"}), \
             mock.patch.object(config, "SUGGEST_FLEX_CARD", True), \
             mock.patch("handlers.suggestion_reply_handler.urllib.request.urlopen",
                        side_effect=fake_urlopen):
            ok = h._reply_via_token("rt-1", "文字回覆", "藍海天晴", flex=self.FLEX)
        self.assertTrue(ok)
        self.assertEqual(len(payloads), 1)
        msg = payloads[0]["messages"][0]
        self.assertEqual(msg["type"], "flex")
        self.assertEqual(msg["contents"]["type"], "carousel")

    def test_flex_failure_falls_back_to_text(self):
        h = self._handler()
        payloads = []
        err = urllib.error.HTTPError("https://api.line.me", 400, "bad", {}, None)

        def fake_urlopen(req, timeout=None):
            payloads.append(json.loads(req.data.decode("utf-8")))
            if len(payloads) == 1:
                raise err
            return self._Resp()

        with mock.patch.object(config, "LINE_CHANNEL_TOKENS", {"藍海天晴": "t-lanhai"}), \
             mock.patch.object(config, "SUGGEST_FLEX_CARD", True), \
             mock.patch("handlers.suggestion_reply_handler.urllib.request.urlopen",
                        side_effect=fake_urlopen):
            ok = h._reply_via_token("rt-1", "文字回覆", "藍海天晴", flex=self.FLEX)
        self.assertTrue(ok)
        self.assertEqual(len(payloads), 2)
        self.assertEqual(payloads[0]["messages"][0]["type"], "flex")
        self.assertEqual(payloads[1]["messages"][0], {"type": "text", "text": "文字回覆"})

    def test_flex_flag_off_sends_text_only(self):
        h = self._handler()
        payloads = []

        def fake_urlopen(req, timeout=None):
            payloads.append(json.loads(req.data.decode("utf-8")))
            return self._Resp()

        with mock.patch.object(config, "LINE_CHANNEL_TOKENS", {"藍海天晴": "t-lanhai"}), \
             mock.patch.object(config, "SUGGEST_FLEX_CARD", False), \
             mock.patch("handlers.suggestion_reply_handler.urllib.request.urlopen",
                        side_effect=fake_urlopen):
            ok = h._reply_via_token("rt-1", "文字回覆", "藍海天晴", flex=self.FLEX)
        self.assertTrue(ok)
        self.assertEqual(len(payloads), 1)
        self.assertEqual(payloads[0]["messages"][0]["type"], "text")

    def test_try_direct_reply_passes_flex(self):
        h = self._handler()
        with mock.patch.object(config, "DEBUG_SEND_ONLY_SPECIALUSER", True), \
             mock.patch.object(config, "DEBUG_SEND_ONLY_USER_ID", "U-special"), \
             mock.patch.object(h, "_reply_via_token", return_value=True) as rt:
            direct = h._try_direct_reply(dict(SUG, user_id="U-special", flex=self.FLEX))
        self.assertTrue(direct)
        rt.assert_called_once_with("rt-wang", SUG["reply"], "藍海天晴",
                                   flex=self.FLEX, sug=mock.ANY)

    def test_try_direct_reply_without_flex_keeps_positional_args(self):
        h = self._handler()
        with mock.patch.object(config, "DEBUG_SEND_ONLY_SPECIALUSER", True), \
             mock.patch.object(config, "DEBUG_SEND_ONLY_USER_ID", "U-special"), \
             mock.patch.object(h, "_reply_via_token", return_value=True) as rt:
            direct = h._try_direct_reply(dict(SUG, user_id="U-special"))
        self.assertTrue(direct)
        rt.assert_called_once_with("rt-wang", SUG["reply"], "藍海天晴", sug=mock.ANY)


class TestPushFallback(unittest.TestCase):
    """reply token 失效/未帶 -> push 補送同一組訊息给客人(2026-12-28 訂房成功實測)。"""

    DEP = {"base_total": 3400, "discount_total": 300, "final_total": 3100,
           "deposit": 900, "deadline": "2027-06-08"}

    class _Resp:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def _handler(self):
        return SuggestionReplyHandler(producer=None, topics=[config.TOPIC_REPLY_OUT])

    def test_direct_reply_push_fallback(self):
        """訂房成功雙訊息(卡片+純文字): reply token 失敗 -> push 補送同一組 messages。"""
        h = self._handler()
        payloads = []

        def fake_urlopen(req, timeout=None):
            payloads.append((req.full_url, json.loads(req.data.decode("utf-8"))))
            return self._Resp()

        sug = dict(SUG, booking={"ok": True}, deposit=self.DEP,
                   report2="訂金與匯款資訊說明")
        with mock.patch.object(config, "DEBUG_SEND_ONLY_SPECIALUSER", False), \
             mock.patch.object(config, "LINE_CHANNEL_TOKENS", {"藍海天晴": "t"}), \
             mock.patch.object(config, "SUGGEST_FLEX_CARD", True), \
             mock.patch.object(h, "_reply_via_token", return_value=False), \
             mock.patch("handlers.suggestion_reply_handler.urllib.request.urlopen",
                        side_effect=fake_urlopen):
            ok = h._try_direct_reply(sug)
        self.assertTrue(ok)
        self.assertEqual(h._direct_via, "push")
        self.assertEqual(len(payloads), 1)
        url, body = payloads[0]
        self.assertTrue(url.endswith("/message/push"), url)
        self.assertEqual(body["to"], "U-wang")
        self.assertEqual(len(body["messages"]), 2)

    def test_manual_notice_push_when_reply_token_missing(self):
        """轉人工通知: 無 reply_token 但有 user_id -> push 補送。"""
        h = self._handler()
        payloads = []

        def fake_urlopen(req, timeout=None):
            payloads.append((req.full_url, json.loads(req.data.decode("utf-8"))))
            return self._Resp()

        sug = dict(SUG, reply_token="", user_id="U-push")
        with mock.patch.object(config, "LINE_CHANNEL_TOKENS", {"藍海天晴": "t"}), \
             mock.patch.object(config, "SUGGEST_FLEX_CARD", False), \
             mock.patch("handlers.suggestion_reply_handler.urllib.request.urlopen",
                        side_effect=fake_urlopen):
            ok = h._send_manual_notice(sug)
        self.assertTrue(ok)
        self.assertEqual(len(payloads), 1)
        url, body = payloads[0]
        self.assertTrue(url.endswith("/message/push"), url)
        self.assertEqual(body["to"], "U-push")
        self.assertEqual(body["messages"][0]["text"], MANUAL_NOTICE_TEXT)



if __name__ == "__main__":
    unittest.main()


class TestBookingSuccessDepositReply(unittest.TestCase):
    """狀態3 訂房成功: 直回客人 = [訂房內容卡片, 訂金與匯款純文字] 兩則訊息。"""

    DEP = {"base_total": 3400, "discount_total": 300, "final_total": 3100,
           "deposit": 900, "deadline": "2027-06-08"}

    def _handler(self) -> SuggestionReplyHandler:
        return SuggestionReplyHandler(producer=None, topics=[config.TOPIC_REPLY_OUT])

    class _Resp:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def _run(self, sug, *, flex_card=True):
        h = self._handler()
        payloads = []

        def fake_urlopen(req, timeout=None):
            payloads.append(json.loads(req.data.decode("utf-8")))
            return self._Resp()

        with mock.patch.object(config, "DEBUG_SEND_ONLY_SPECIALUSER", False), \
             mock.patch.object(config, "LINE_CHANNEL_TOKENS", {"藍海天晴": "t"}), \
             mock.patch.object(config, "SUGGEST_FLEX_CARD", flex_card), \
             mock.patch("handlers.suggestion_reply_handler.urllib.request.urlopen",
                        side_effect=fake_urlopen):
            ok = h._try_direct_reply(sug)
        return ok, payloads

    def test_booking_success_sends_card_and_deposit(self):
        sug = dict(SUG, booking={"ok": True}, deposit=self.DEP,
                   report2="訂金與匯款資訊說明")
        ok, payloads = self._run(sug)
        self.assertTrue(ok)
        self.assertEqual(len(payloads), 1)
        msgs = payloads[0]["messages"]
        self.assertEqual(len(msgs), 2)
        # 第一則: 訂房內容 -> flex_general_card 卡片(body=agent 定稿文字)
        self.assertEqual(msgs[0]["type"], "flex")
        body = msgs[0]["contents"]["body"]["contents"][0]["text"]
        self.assertIn(SUG["reply"][:20], body)
        # 第二則: 訂金與匯款純文字(帳號可長按複製)
        self.assertEqual(msgs[1]["type"], "text")
        self.assertIn("訂金與匯款資訊說明", msgs[1]["text"])

    def test_flex_card_off_booking_and_deposit_text(self):
        # SUGGEST_FLEX_CARD=OFF: 第一則降純文字; 第二則本來就是純文字。
        sug = dict(SUG, booking={"ok": True}, deposit=self.DEP,
                   report2="訂金與匯款資訊說明\n訂金: NT$900")
        ok, payloads = self._run(sug, flex_card=False)
        self.assertTrue(ok)
        msgs = payloads[0]["messages"]
        self.assertEqual(len(msgs), 2)
        self.assertEqual(msgs[0]["type"], "text")
        self.assertEqual(msgs[1]["type"], "text")
        self.assertIn("訂金: NT$900", msgs[1]["text"])

    def test_no_booking_sends_single_text(self):
        ok, payloads = self._run(dict(SUG, deposit=self.DEP))
        self.assertTrue(ok)
        msgs = payloads[0]["messages"]
        self.assertEqual(len(msgs), 1)
        self.assertEqual(msgs[0]["type"], "text")

    def test_booking_ok_but_no_card_data_still_single(self):
        # booking.ok 但 deposit/report2 皆空 -> 只送一則文字(不擋主回覆)
        sug = dict(SUG, booking={"ok": True})
        ok, payloads = self._run(sug)
        self.assertTrue(ok)
        self.assertEqual(len(payloads[0]["messages"]), 1)


class AiReplyRecordTests(unittest.TestCase):
    """回覆成功後把實際送出的訊息附加進聊天紀錄(fail-soft, 不影響回覆)。"""

    def _handler(self):
        return SuggestionReplyHandler(producer=mock.Mock(),
                                      topics="events-line-reply-suggest")

    def test_reply_via_token_records_sent_text(self):
        h = self._handler()
        with mock.patch.object(h, "_post_reply", return_value=True), \
             mock.patch("handlers.suggestion_reply_handler.reply_record") as rr, \
             mock.patch.object(config, "AI_REPLY_RECORD", True):
            ok = h._reply_via_token("rt-1", "回覆文字", "藍海天晴", sug=dict(SUG))
        self.assertTrue(ok)
        rr.record_suggestion_reply.assert_called_once()
        args = rr.record_suggestion_reply.call_args[0]
        self.assertEqual(args[1], [{"type": "text", "text": "回覆文字"}])
        self.assertEqual(args[0]["name"], "王小明")

    def test_flex_success_records_flex_message(self):
        h = self._handler()
        flex = {"altText": "卡片", "contents": {"body": {"contents": [
            {"type": "text", "text": "卡"}]}}}
        with mock.patch.object(h, "_post_reply", return_value=True), \
             mock.patch("handlers.suggestion_reply_handler.reply_record") as rr, \
             mock.patch.object(config, "SUGGEST_FLEX_CARD", True), \
             mock.patch.object(config, "AI_REPLY_RECORD", True):
            ok = h._reply_via_token("rt-1", "純文字", "藍海天晴",
                                    flex=flex, sug=dict(SUG))
        self.assertTrue(ok)
        sent = rr.record_suggestion_reply.call_args[0][1]
        self.assertEqual(sent, [{"type": "flex", "altText": "卡片",
                                 "contents": flex["contents"]}])

    def test_flex_fallback_records_text_actually_sent(self):
        # Flex 卡片送出失敗 -> 降級純文字: 記錄的必須是實際送出的純文字。
        h = self._handler()
        flex = {"altText": "卡片", "contents": {"body": {"contents": [
            {"type": "text", "text": "卡"}]}}}
        with mock.patch.object(h, "_post_reply", side_effect=[False, True]), \
             mock.patch("handlers.suggestion_reply_handler.reply_record") as rr, \
             mock.patch.object(config, "SUGGEST_FLEX_CARD", True), \
             mock.patch.object(config, "AI_REPLY_RECORD", True):
            ok = h._reply_via_token("rt-1", "純文字", "藍海天晴",
                                    flex=flex, sug=dict(SUG))
        self.assertTrue(ok)
        sent = rr.record_suggestion_reply.call_args[0][1]
        self.assertEqual(sent, [{"type": "text", "text": "純文字"}])

    def test_post_push_records(self):
        h = self._handler()
        resp = mock.MagicMock()
        resp.__enter__.return_value = mock.Mock(status=200)
        with mock.patch("urllib.request.urlopen", return_value=resp), \
             mock.patch("handlers.suggestion_reply_handler.reply_record") as rr, \
             mock.patch.object(config, "AI_REPLY_RECORD", True):
            ok = h._post_push("tok", "U-x", [{"type": "text", "text": "m"}],
                              sug=dict(SUG))
        self.assertTrue(ok)
        self.assertEqual(rr.record_suggestion_reply.call_args[0][1],
                         [{"type": "text", "text": "m"}])

    def test_try_direct_reply_booking_records_both_messages(self):
        # 訂房成功兩則(訂房內容 flex + 訂金匯款純文字) -> 記錄兩筆。
        h = self._handler()
        sug = dict(SUG, reply="訂房內容文字", booking={"ok": True},
                   report2="訂金與匯款說明")
        with mock.patch("handlers.suggestion_reply_handler._resolve_channel_token",
                        return_value="tok"), \
             mock.patch.object(h, "_post_reply", return_value=True), \
             mock.patch("handlers.suggestion_reply_handler.reply_record") as rr, \
             mock.patch.object(config, "DEBUG_SEND_ONLY_SPECIALUSER", False), \
             mock.patch.object(config, "SUGGEST_FLEX_CARD", True), \
             mock.patch.object(config, "AI_REPLY_RECORD", True):
            direct = h._try_direct_reply(sug)
        self.assertTrue(direct)
        rr.record_suggestion_reply.assert_called_once()
        sent = rr.record_suggestion_reply.call_args[0][1]
        self.assertEqual(len(sent), 2)
        self.assertEqual(sent[0]["type"], "flex")
        self.assertEqual(sent[1], {"type": "text", "text": "訂金與匯款說明"})

    def test_manual_notice_records(self):
        h = self._handler()
        with mock.patch("handlers.suggestion_reply_handler._resolve_channel_token",
                        return_value="tok"), \
             mock.patch.object(h, "_post_reply", return_value=True), \
             mock.patch("handlers.suggestion_reply_handler.reply_record") as rr, \
             mock.patch.object(config, "SUGGEST_FLEX_CARD", True), \
             mock.patch.object(config, "AI_REPLY_RECORD", True):
            ok = h._send_manual_notice(dict(SUG, reply_token="rt-1"))
        self.assertTrue(ok)
        rr.record_suggestion_reply.assert_called_once()
        sent = rr.record_suggestion_reply.call_args[0][1]
        self.assertEqual(len(sent), 1)

    def test_record_exception_does_not_break_reply(self):
        h = self._handler()
        with mock.patch.object(h, "_post_reply", return_value=True), \
             mock.patch("handlers.suggestion_reply_handler.reply_record") as rr, \
             mock.patch.object(config, "AI_REPLY_RECORD", True):
            rr.record_suggestion_reply.side_effect = RuntimeError("boom")
            ok = h._reply_via_token("rt-1", "hi", "藍海天晴", sug=dict(SUG))
        self.assertTrue(ok)

    def test_no_sug_no_record(self):
        h = self._handler()
        with mock.patch.object(h, "_post_reply", return_value=True), \
             mock.patch("handlers.suggestion_reply_handler.reply_record") as rr, \
             mock.patch.object(config, "AI_REPLY_RECORD", True):
            ok = h._reply_via_token("rt-1", "hi", "藍海天晴")
        self.assertTrue(ok)
        rr.record_suggestion_reply.assert_not_called()
