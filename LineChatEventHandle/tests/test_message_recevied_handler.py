r"""tests/test_message_recevied_handler.py - MessageReceviedHandler 的純邏輯測試 (不打網路/vLLM)。

在 LineChatEventHandle 目錄執行:
  .venv\Scripts\python.exe -m unittest discover -s tests -v
"""
from __future__ import annotations

import json
from datetime import datetime
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

import config  # noqa: E402
import handlers.message_recevied_handler as mrh  # noqa: E402

# chat_vllm_anlaysis 在 LineChatActions/src/py(FakeAnalysis 的切段函式共用)。
_ACTIONS_PY = Path(str(config.ACTIONS_PY_DIR))
if str(_ACTIONS_PY) not in sys.path:
    sys.path.insert(0, str(_ACTIONS_PY))
import chat_vllm_anlaysis as anl  # noqa: E402
import handlers.message_recevied_handler as mrh  # noqa: E402
from handlers.message_recevied_handler import (  # noqa: E402
    MessageReceviedHandler, _parse_pairs,
)

EVENT = {
    "source": "LineChatEventHandle",
    "topics": ["events-line-message"],
    "ok": True,
    "unreadFiles": ["藍海天晴-王小明.json", "藍海風晴-陳大.json"],
    "matches": [
        {"hotelname": "藍海天晴", "name": "王小明", "content": "第一則", "chat_file": "a.json",
         "reply_token": "rt-1"},
        {"hotelname": "藍海天晴", "name": "王小明", "content": "最新的一則", "chat_file": "a.json",
         "reply_token": "rt-2", "user_id": "U-wang"},
    ],
}


class TestParsePairs(unittest.TestCase):
    def test_content_from_matches_last_wins(self):
        pairs = _parse_pairs(EVENT)
        self.assertEqual([(p["hotelname"], p["name"]) for p in pairs],
                         [("藍海天晴", "王小明"), ("藍海風晴", "陳大")])
        self.assertEqual(pairs[0]["content"], "最新的一則")
        self.assertEqual(pairs[1]["content"], "")
        self.assertEqual(pairs[0]["reply_token"], "rt-2")

    def test_dedup_preserves_order(self):
        ev = dict(EVENT, unreadFiles=["藍海天晴-王小明.json", "藍海風晴-陳大.json",
                                      "藍海天晴-王小明.json"])
        pairs = _parse_pairs(ev)
        self.assertEqual([(p["hotelname"], p["name"]) for p in pairs],
                         [("藍海天晴", "王小明"), ("藍海風晴", "陳大")])

    def test_line_user_fallback(self):
        ev = {"unreadFiles": [], "line_user": {"hotelname": "藍海風晴", "name": "陳大"}}
        pairs = _parse_pairs(ev)
        self.assertEqual(pairs, [{"hotelname": "藍海風晴", "name": "陳大", "content": "",
                                  "reply_token": "", "user_id": ""}])

    def test_line_user_fallback_reply_token_from_top_message(self):
        ev = {"unreadFiles": [],
              "line_user": {"hotelname": "藍海天晴", "name": "王小明", "id": "U-top"},
              "message": {"reply_token": "rt-top"}}
        pairs = _parse_pairs(ev)
        self.assertEqual(pairs[0]["reply_token"], "rt-top")
        self.assertEqual(pairs[0]["user_id"], "U-top")

    def test_bad_value_returns_empty(self):
        self.assertEqual(_parse_pairs(b"\xff\xfe bad"), [])
        self.assertEqual(_parse_pairs(None), [])

    def test_bytes_input(self):
        pairs = _parse_pairs(json.dumps(EVENT, ensure_ascii=False).encode("utf-8"))
        self.assertEqual(pairs[0]["content"], "最新的一則")


class TestFormatFitCheck(unittest.TestCase):
    """_build_flex 格式適配檢查: 非通用 format 問 format_agent; 不適配/檢查失敗 -> 通用卡片(策略 B)。"""

    def _run(self, fmt, fit, *, room_summary=False):
        refs = [{"category": "5. 民宿介紹與民宿位置與交通停車與接駁服務", "origin": "doc",
                 "format": fmt, "text": "位置參考內容"}]
        calls = []

        def fake_render(f, *a, **k):
            calls.append(f)
            return {"type": "flex", "contents": {"type": "bubble"}}

        with mock.patch.object(config, "SUGGEST_FLEX_CARD", True), \
             mock.patch.object(config, "FLEX_ROOM_SUMMARY", room_summary), \
             mock.patch.object(mrh.format_fit_agent, "format_fits",
                               return_value=fit) as ff, \
             mock.patch.object(mrh.formats, "render", side_effect=fake_render):
            mrh._build_flex(refs, "王小明", pending="有接送嗎?",
                            hotel="藍海天晴", reply="您好, 有付費接送服務喔~")
        return calls, ff

    def test_position_unfit_downgrades_to_general(self):
        calls, _ = self._run("flex_position_card.py", (False, "主體是接送服務"))
        self.assertEqual(calls, ["flex_general_card.py"])

    def test_position_check_failed_downgrades_to_general(self):
        calls, _ = self._run("flex_position_card.py", (None, "呼叫失敗"))
        self.assertEqual(calls, ["flex_general_card.py"])

    def test_position_fit_keeps_position_card(self):
        calls, _ = self._run("flex_position_card.py", (True, "純位置"))
        self.assertEqual(calls, ["flex_position_card.py"])

    def test_room_unfit_downgrades_to_general(self):
        calls, _ = self._run("flex_room_card.py", (False, "主體是規定"))
        self.assertEqual(calls, ["flex_general_card.py"])

    def test_general_card_skips_check(self):
        calls, ff = self._run("flex_general_card.py", (True, ""))
        self.assertEqual(calls, ["flex_general_card.py"])
        ff.assert_not_called()


class FakeProducer:
    def __init__(self):
        self.sent = []

    def send(self, topic, key=None, value=None):
        self.sent.append((topic, value))

    def flush(self):
        pass


class FakeSuggest:
    """假 chat_vllm_suggest: 兩回流程的第二回介面(resolve/collect/suggest_reply)。"""

    def __init__(self, exc=None):
        self.exc = exc
        self.calls = []
        self.last_kwargs = {}

    def resolve_chat_path_by_person(self, hotelname, name, chat_dir=None):
        return Path("Z:/fake") / f"{hotelname}-{name}.json"

    def collect_references(self, classification, **kwargs):
        return [{"category": c.get("category"), "origin": "doc", "text": "參考內容"}
                for c in (classification or [])]

    def suggest_reply(self, chat_arg, *, classification=None, refs=None,
                      pending_question=None, **kwargs):
        self.calls.append((str(chat_arg), classification, pending_question, refs))
        self.last_kwargs = kwargs
        if self.exc:
            raise self.exc
        person = Path(chat_arg).stem.split("-")[-1]
        return ({"ok": True, "parse_ok": True, "reply": f"回覆給{person}",
                 "basis": ["history"], "source": Path(chat_arg).name}, "", {})


class FakeAnalysis:
    """假 chat_vllm_anlaysis: 第一回問題分類。"""

    split_chat_open_closed = staticmethod(anl.split_chat_open_closed)

    def analyze_chat_file(self, chat_arg, classification_path=None, **kwargs):
        return ({"ok": True, "parse_ok": True,
                 "classification": [{"category": "5. 民宿介紹與民宿位置與交通停車與接駁服務", "score": 85}],
                 "pending_question": "怎麼過去?",
                 "final_status": "待回覆", "summary": "摘要",
                 "open_start_index": 4,
                 "chat_text_used": json.dumps({"messages": [
                     {"text": "m1 舊問題", "from": "客人"},
                     {"text": "m2 已回覆", "from": "我方"},
                     {"text": "m3 舊問題二", "from": "客人"},
                     {"text": "怎麼過去?", "from": "客人"},
                     {"text": "m5 追問", "from": "客人"}]}, ensure_ascii=False)}, "", {})


class TestClosedOpenWeightedChat(unittest.TestCase):
    """_two_round_suggest: 第二回 chat_text = 已結案/未結案切段 + 權重標註。"""

    def _suggest(self, *, ignore):
        suggest = FakeSuggest()
        prod = FakeProducer()
        h = MessageReceviedHandler(producer=prod, topics=[config.TOPIC_MESSAGE_OUT])
        h._prod = prod
        with mock.patch.object(mrh, "_load_suggest", return_value=suggest), \
             mock.patch.object(mrh, "_load_analysis", return_value=FakeAnalysis()), \
             mock.patch.object(config, "IGNORE_CLOSED_CHAT", ignore), \
             mock.patch.object(config, "CHAT_WEIGHT_CLOSED", 0.1), \
             mock.patch.object(config, "CHAT_WEIGHT_OPEN", 0.9):
            h.ingest(EVENT, config.TOPIC_MESSAGE_OUT)
            h._due_at = 0
            h.flush_due()
        return suggest.last_kwargs.get("chat_text")

    def test_ignore_false_sends_both_weighted(self):
        text = self._suggest(ignore=False)
        self.assertIn("已結案段落", text)
        self.assertIn("重要性權重 0.1", text)
        self.assertIn("未結案段落", text)
        self.assertIn("重要性權重 0.9", text)
        # 已結案段在前(含舊訊息), 未結案段在後(含待答問題)
        self.assertLess(text.index("m1 舊問題"), text.index("未結案段落"))
        self.assertIn("怎麼過去?", text.split("未結案段落", 1)[1])

    def test_ignore_true_sends_open_only(self):
        text = self._suggest(ignore=True)
        self.assertNotIn("已結案段落", text)
        self.assertIn("未結案段落", text)
        self.assertIn("怎麼過去?", text)
        self.assertNotIn("m1 舊問題", text)


class TestFlush(unittest.TestCase):
    _DEFAULT = object()

    def _handler(self, suggest, analysis=_DEFAULT) -> MessageReceviedHandler:
        prod = FakeProducer()
        h = MessageReceviedHandler(producer=prod, topics=[config.TOPIC_MESSAGE_OUT])
        h._prod = prod
        if analysis is self._DEFAULT:
            analysis = FakeAnalysis()
        with mock.patch.object(mrh, "_load_suggest", return_value=suggest), \
             mock.patch.object(mrh, "_load_analysis", return_value=analysis):
            h.ingest(EVENT, config.TOPIC_MESSAGE_OUT)
            h._due_at = 0
            h.flush_due()
        return h

    def test_publish_includes_content_and_reply(self):
        suggest = FakeSuggest()
        h = self._handler(suggest)
        self.assertEqual(len(h._prod.sent), 1)
        topic, value = h._prod.sent[0]
        self.assertEqual(topic, config.TOPIC_REPLY_OUT)
        payload = json.loads(value)
        self.assertEqual(payload["count"], 2)
        s0 = payload["suggestions"][0]
        self.assertEqual(s0["hotelname"], "藍海天晴")
        self.assertEqual(s0["name"], "王小明")
        self.assertEqual(s0["content"], "最新的一則")
        self.assertEqual(s0["reply"], "回覆給王小明")
        self.assertTrue(s0["ok"])
        # reply_token 透传: 同客人以最後一則為準
        self.assertEqual(s0["reply_token"], "rt-2")
        self.assertEqual(payload["suggestions"][1]["reply_token"], "")
        self.assertEqual(s0["user_id"], "U-wang")
        self.assertEqual(payload["suggestions"][1]["user_id"], "")
        # 兩回流程: 分類來自第一回, pending_question 優先用事件帶入的最新訊息
        self.assertEqual(s0["classification"], [{"category": "5. 民宿介紹與民宿位置與交通停車與接駁服務", "score": 85}])
        self.assertEqual(s0["pending_question"], "最新的一則")
        # 事件 content 為空的客人: pending_question 退回第一回分析結果
        s1 = payload["suggestions"][1]
        self.assertEqual(s1["pending_question"], "怎麼過去?")
        # 第二回確實收到分類 + 參考內容 + pending_question
        chat_arg, cls, pending, refs = suggest.calls[0]
        self.assertEqual(cls, [{"category": "5. 民宿介紹與民宿位置與交通停車與接駁服務", "score": 85}])
        self.assertEqual(pending, "最新的一則")
        self.assertEqual([r["category"] for r in refs], ["5. 民宿介紹與民宿位置與交通停車與接駁服務"])

    def test_agent_ref_produces_flex_card(self):
        """第二回參考含 room_agent 報告(origin=agent) -> suggestions[].flex 為 Flex carousel。"""
        report = ("### ✅ 可連續入住\n\n**藍海天晴（大旺季）**\n\n"
                  "| 房型 | 5/6 | 每晚價 | 兩晚合計 |\n"
                  "| 海景二人房 | ○ | 3,200 | 6,400 |\n")

        class AgentSuggest(FakeSuggest):
            def collect_references(self, classification, **kwargs):
                refs = super().collect_references(classification, **kwargs)
                refs.append({"category": "1. 線上訂房與空房查詢與房間資訊", "origin": "agent",
                             "format": "flex_room_card.py", "text": report})
                return refs

        with mock.patch.object(config, "SUGGEST_FLEX_CARD", True), \
             mock.patch.object(config, "FLEX_ROOM_SUMMARY", False), \
             mock.patch.object(mrh.format_fit_agent, "format_fits",
                               return_value=(True, "mock 適配")):
            h = self._handler(AgentSuggest())
        payload = json.loads(h._prod.sent[0][1])
        flex = payload["suggestions"][0]["flex"]
        self.assertIsNotNone(flex)
        self.assertEqual(flex["contents"]["type"], "carousel")
        self.assertIn("王小明", flex["altText"])
        self.assertIn("藍海天晴", json.dumps(flex["contents"], ensure_ascii=False))

    def test_agent_ref_summary_switches_to_general_card(self):
        """FLEX_ROOM_SUMMARY=ON(預設)且有建議回覆 -> 房況卡片改通用卡片, body=建議回覆。"""
        report = ("### ✅ 可連續入住\n\n**藍海天晴（大旺季）**\n\n"
                  "| 房型 | 5/6 | 每晚價 | 兩晚合計 |\n"
                  "| 海景二人房 | ○ | 3,200 | 6,400 |\n")

        class AgentSuggest(FakeSuggest):
            def collect_references(self, classification, **kwargs):
                refs = super().collect_references(classification, **kwargs)
                refs.append({"category": "1. 線上訂房與空房查詢與房間資訊", "origin": "agent",
                             "format": "flex_room_card.py", "text": report})
                return refs

        with mock.patch.object(config, "SUGGEST_FLEX_CARD", True), \
             mock.patch.object(config, "FLEX_ROOM_SUMMARY", True):
            h = self._handler(AgentSuggest())
        payload = json.loads(h._prod.sent[0][1])
        flex = payload["suggestions"][0]["flex"]
        self.assertIsNotNone(flex)
        self.assertEqual(flex["contents"]["type"], "bubble")
        self.assertEqual(flex["contents"]["header"]["contents"][0]["text"], "AI客服回覆")
        # body = 第二回建議回覆(FakeSuggest: 回覆給王小明), 非原始報告
        self.assertIn("回覆給", flex["contents"]["body"]["contents"][0]["text"])
        self.assertNotIn("3,200", json.dumps(flex["contents"], ensure_ascii=False))

    def test_doc_refs_default_general_card(self):
        """refs 無 format 子key -> 預設 flex_general_card.py 通用卡片。"""
        with mock.patch.object(config, "SUGGEST_FLEX_CARD", True):
            h = self._handler(FakeSuggest())  # refs 全是 origin=doc(無 format)
        payload = json.loads(h._prod.sent[0][1])
        flex = payload["suggestions"][0]["flex"]
        self.assertIsNotNone(flex)
        self.assertEqual(flex["type"], "flex")
        self.assertEqual(flex["contents"]["type"], "bubble")
        self.assertEqual(flex["contents"]["header"]["contents"][0]["text"], "AI客服回覆")
        # 通用卡片 body = 第二回的建議回覆(非參考內容)
        self.assertEqual(flex["contents"]["body"]["contents"][0]["text"], "回覆給王小明")

    def test_agent_ref_without_format_uses_default_general_card(self):
        """maps.json 分類無 format 子key -> 預設通用卡片(flex_general_card.py)。"""
        class NoFormatSuggest(FakeSuggest):
            def collect_references(self, classification, **kwargs):
                return [{"category": "2. 房間價格與優惠方案", "origin": "agent",
                         "format": "", "text": "海景二人房 每晚 3,200"}]

        with mock.patch.object(config, "SUGGEST_FLEX_CARD", True):
            h = self._handler(NoFormatSuggest())
        payload = json.loads(h._prod.sent[0][1])
        flex = payload["suggestions"][0]["flex"]
        self.assertIsNotNone(flex)
        self.assertEqual(flex["contents"]["header"]["contents"][0]["text"], "AI客服回覆")
        # body 用建議回覆(FakeSuggest: 回覆給王小明), 非 ref 文字
        self.assertIn("回覆給", flex["contents"]["body"]["contents"][0]["text"])

    def test_empty_ref_doc_falls_back_to_general_card(self):
        """ref 文檔空白(無文字)但有建議回覆 -> 通用卡片 body = 建議回覆(不再降級純文字)。"""
        class EmptyDocSuggest(FakeSuggest):
            def collect_references(self, classification, **kwargs):
                return [{"category": "10. 澎湖行程推薦與澎湖租車與代訂船票與代訂機票",
                         "origin": "doc", "format": "flex_general_card.py",
                         "file": "10-澎湖行程推薦與澎湖租車與代訂船票與代訂機票.md", "text": ""}]

        with mock.patch.object(config, "SUGGEST_FLEX_CARD", True):
            h = self._handler(EmptyDocSuggest())
        payload = json.loads(h._prod.sent[0][1])
        flex = payload["suggestions"][0]["flex"]
        self.assertIsNotNone(flex)
        self.assertEqual(flex["type"], "flex")
        self.assertEqual(flex["contents"]["header"]["contents"][0]["text"], "AI客服回覆")
        # body 用第二回的建議回覆(FakeSuggest: 回覆給王小明)
        self.assertIn("回覆給", flex["contents"]["body"]["contents"][0]["text"])

    def test_position_render_fail_falls_back_to_general_card(self):
        """flex_position_card.py 算繪失敗(參考文字認不出來) -> 降級通用卡片, 不退純文字。"""
        class PosSuggest(FakeSuggest):
            def collect_references(self, classification, **kwargs):
                return [{"category": "5. 民宿介紹與民宿位置與交通停車與接駁服務",
                         "origin": "doc", "format": "flex_position_card.py",
                         "text": "這是一段完全認不出來的參考文字"}]

        with mock.patch.object(config, "SUGGEST_FLEX_CARD", True), \
             mock.patch.object(mrh.format_fit_agent, "format_fits",
                               return_value=(True, "mock 適配")):
            h = self._handler(PosSuggest())
        payload = json.loads(h._prod.sent[0][1])
        flex = payload["suggestions"][0]["flex"]
        self.assertIsNotNone(flex)
        self.assertEqual(flex["contents"]["type"], "bubble")
        self.assertEqual(flex["contents"]["header"]["contents"][0]["text"], "AI客服回覆")
        # body = 第二回的建議回覆
        self.assertIn("回覆給", flex["contents"]["body"]["contents"][0]["text"])

    def test_no_analysis_degrades_to_empty_classification(self):
        h = self._handler(FakeSuggest(), analysis=None)
        payload = json.loads(h._prod.sent[0][1])
        s0 = payload["suggestions"][0]
        self.assertTrue(s0["ok"])
        self.assertEqual(s0["reply"], "回覆給王小明")
        self.assertEqual(s0["classification"], [])
        self.assertEqual(s0["pending_question"], "最新的一則")

    def test_suggest_exception_recorded_not_raised(self):
        h = self._handler(FakeSuggest(exc=RuntimeError("vLLM 掛了")))
        payload = json.loads(h._prod.sent[0][1])
        s0 = payload["suggestions"][0]
        self.assertFalse(s0["ok"])
        self.assertIn("vLLM 掛了", s0["error"])
        self.assertEqual(s0["content"], "最新的一則")

    def test_load_suggest_failure_skips_batch(self):
        prod = FakeProducer()
        h = MessageReceviedHandler(producer=prod, topics=[config.TOPIC_MESSAGE_OUT])
        with mock.patch.object(mrh, "_load_suggest", return_value=None):
            with mock.patch.object(mrh, "_load_analysis", return_value=FakeAnalysis()):
                h.ingest(EVENT, config.TOPIC_MESSAGE_OUT)
                h._due_at = 0
                h.flush_due()
        self.assertEqual(prod.sent, [])

    def test_load_analysis_failure_still_suggests(self):
        prod = FakeProducer()
        h = MessageReceviedHandler(producer=prod, topics=[config.TOPIC_MESSAGE_OUT])
        with mock.patch.object(mrh, "_load_suggest", return_value=FakeSuggest()), \
             mock.patch.object(mrh, "_load_analysis", return_value=None):
            h.ingest(EVENT, config.TOPIC_MESSAGE_OUT)
            h._due_at = 0
            h.flush_due()
        payload = json.loads(prod.sent[0][1])
        self.assertEqual(payload["suggestions"][0]["classification"], [])


if __name__ == "__main__":
    unittest.main()


class TestAugmentChatWithPending(unittest.TestCase):
    """_augment_chat_with_pending: 未讀競態時把 webhook pending 附加到暫時的聊天檔。"""

    def _chat(self, tmp: Path, msgs) -> Path:
        f = tmp / "acct-2026_12_22-person.json"
        f.write_text(json.dumps({"account": "acct", "person": "person",
                                 "messages": msgs}, ensure_ascii=False),
                     encoding="utf-8")
        return f

    def test_appends_when_pending_missing(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            f = self._chat(tmp, [{"content": "old", "sender": "person",
                                  "date": "2026/12/22", "time": "10:00"}])
            out, aug = mrh._augment_chat_with_pending(f, "person", "新问题")
            self.assertTrue(aug)
            self.assertNotEqual(out, f)
            data = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(data["messages"][-1]["content"], "新问题")
            self.assertEqual(data["messages"][-1]["sender"], "person")
            self.assertEqual(data["messages"][-1]["type"], "text")
            # 原檔不動
            self.assertEqual(len(json.loads(f.read_text(encoding="utf-8"))["messages"]), 1)
            out.unlink()

    def test_no_append_when_last_customer_message_matches(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            f = self._chat(tmp, [
                {"content": "舊問", "sender": "person", "date": "2026/12/22", "time": "10:00"},
                {"content": "我方回覆", "sender": "acct", "date": "2026/12/22", "time": "10:01"},
            ])
            out, aug = mrh._augment_chat_with_pending(f, "person", "舊問")
            self.assertFalse(aug)
            self.assertEqual(out, f)

    def test_empty_pending_returns_original(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            f = self._chat(tmp, [{"content": "old", "sender": "person",
                                  "date": "2026/12/22", "time": "10:00"}])
            out, aug = mrh._augment_chat_with_pending(f, "person", "")
            self.assertFalse(aug)
            self.assertEqual(out, f)

    def test_parse_failure_returns_original(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            f = tmp / "bad.json"
            f.write_text("{not json", encoding="utf-8")
            out, aug = mrh._augment_chat_with_pending(f, "person", "新问题")
            self.assertFalse(aug)
            self.assertEqual(out, f)


class TestPendingIsLastMsg(unittest.TestCase):
    """_pending_is_last_msg: 歷史檔最後一則是否就是客人 pending(重分類護欄用)。"""

    def _chat(self, tmp: Path, msgs) -> Path:
        f = tmp / "acct-2026_12_25-person.json"
        f.write_text(json.dumps({"account": "acct", "person": "person",
                                 "messages": msgs}, ensure_ascii=False),
                     encoding="utf-8")
        return f

    def test_true_when_last_msg_is_pending(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            f = self._chat(tmp, [
                {"content": "民宿介紹一下", "sender": "acct", "time": "17:42"},
                {"content": "民宿介紹一下", "sender": "person", "time": "17:48"},
            ])
            self.assertTrue(mrh._pending_is_last_msg(f, "person", "民宿介紹一下"))

    def test_false_when_last_msg_is_our_reply(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            f = self._chat(tmp, [
                {"content": "民宿介紹一下", "sender": "person", "time": "17:48"},
                {"content": "AI客服回覆 ...", "sender": "acct", "time": "17:49"},
            ])
            self.assertFalse(mrh._pending_is_last_msg(f, "person", "民宿介紹一下"))

    def test_false_when_sender_differs(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            f = self._chat(tmp, [{"content": "民宿介紹一下", "sender": "其他人", "time": "17:48"}])
            self.assertFalse(mrh._pending_is_last_msg(f, "person", "民宿介紹一下"))

    def test_false_on_bad_file(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "bad.json"
            f.write_text("{not json", encoding="utf-8")
            self.assertFalse(mrh._pending_is_last_msg(f, "person", "x"))


class TestStep0StickerQuickReply(unittest.TestCase):
    """step0 貼圖短路: 語意單純正向 -> 直接簡短回覆, 不進分類/第二回。"""

    def _chat_file(self, root: Path, last_msg: dict) -> Path:
        last_msg = dict(last_msg)
        last_msg.setdefault("date", datetime.now().strftime("%Y/%m/%d"))
        last_msg.setdefault("time", datetime.now().strftime("%H:%M"))
        data = {"account": "藍海天晴", "person": "王小明",
                "messages": [{"sender": "藍海天晴", "content": "您好", "type": "text"},
                             last_msg]}
        f = root / "藍海天晴-王小明.json"
        f.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return f

    def test_helper_positive_question_unknown(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            f = self._chat_file(root, {"sender": "王小明", "content": "",
                                       "type": "sticker",
                                       "sticker_info": "對話意圖:**開心、讚美、慶幸**(覺得太棒了)"})
            self.assertEqual(mrh._step0_sticker_simple_reply(f, "王小明"),
                             config.STICKER_SIMPLE_REPLY)
            f2 = self._chat_file(root, {"sender": "王小明", "content": "",
                                        "type": "sticker",
                                        "sticker_info": "對話意圖:疑問、存疑(對回覆有疑問)"})
            self.assertIsNone(mrh._step0_sticker_simple_reply(f2, "王小明"))
            f3 = self._chat_file(root, {"sender": "王小明", "content": "",
                                        "type": "sticker", "sticker_info": ""})
            self.assertIsNone(mrh._step0_sticker_simple_reply(f3, "王小明"))
            f4 = self._chat_file(root, {"sender": "藍海天晴", "content": "已回覆",
                                        "type": "text"})
            self.assertIsNone(mrh._step0_sticker_simple_reply(f4, "王小明"))
            f5 = self._chat_file(root, {"sender": "王小明", "content": "掰掰",
                                        "type": "text"})
            self.assertIsNone(mrh._step0_sticker_simple_reply(f5, "王小明"))
            # 旧贴图列(超过新鲜度窗口) -> 不短路, 交给分类流程
            from datetime import datetime, timedelta
            old_dt = datetime.now() - timedelta(minutes=60)
            f6 = self._chat_file(root, {
                "sender": "王小明", "content": "", "type": "sticker",
                "sticker_info": "對話意圖:感謝、開心",
                "date": old_dt.strftime("%Y/%m/%d"),
                "time": old_dt.strftime("%H:%M")})
            self.assertIsNone(mrh._step0_sticker_simple_reply(f6, "王小明"))

    def test_pipeline_short_circuits(self):
        with tempfile.TemporaryDirectory() as d:
            f = self._chat_file(Path(d), {"sender": "王小明", "content": "",
                                          "type": "sticker",
                                          "sticker_info": "對話意圖:感謝、開心"})

            class S(FakeSuggest):
                def resolve_chat_path_by_person(self, hotelname, name, chat_dir=None):
                    return f

            class A(FakeAnalysis):
                calls = 0

                def analyze_chat_file(self, *a, **k):
                    A.calls += 1
                    return super().analyze_chat_file(*a, **k)

            A.calls = 0
            suggest, anlz = S(), A()
            prod = FakeProducer()
            h = MessageReceviedHandler(producer=prod, topics=[config.TOPIC_MESSAGE_OUT])
            h._prod = prod
            ev = {"source": "t", "topics": ["events-line-message"], "ok": True,
                  "unreadFiles": ["藍海天晴-王小明.json"],
                  "matches": [{"hotelname": "藍海天晴", "name": "王小明",
                               "content": config.MEDIA_PENDING_LABEL,
                               "reply_token": "rt-s", "user_id": "U-w"}]}
            with mock.patch.object(mrh, "_load_suggest", return_value=suggest), \
                 mock.patch.object(mrh, "_load_analysis", return_value=anlz):
                h.ingest(ev, config.TOPIC_MESSAGE_OUT)
                h._due_at = 0
                h.flush_due()
            self.assertEqual(A.calls, 0)          # 第一回分類未執行
            self.assertEqual(suggest.calls, [])   # 第二回未執行
            self.assertEqual(len(prod.sent), 1)
            payload = json.loads(prod.sent[0][1])
            s0 = payload["suggestions"][0]
            self.assertEqual(s0["reply"], config.STICKER_SIMPLE_REPLY)
            self.assertEqual(s0["classification"][0]["category"], "11. 聊天貼圖回覆")
            self.assertEqual(s0["pending_question"], config.MEDIA_PENDING_LABEL)
