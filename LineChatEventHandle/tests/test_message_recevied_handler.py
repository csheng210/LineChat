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
                refs.append({"category": "1. 線上訂房", "origin": "agent",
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
                refs.append({"category": "1. 線上訂房", "origin": "agent",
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
                return [{"category": "2. 空房查詢與房間資訊價格", "origin": "agent",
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


class TestConfirmCarryOver(unittest.TestCase):
    """短確認語 + 最近訂單確認 -> 分類承接「1. 線上訂房」。"""

    def _chat_file(self, tmp, last_sender, last_content):
        p = Path(tmp) / "chat.json"
        p.write_text(json.dumps({"messages": [
            {"sender": "民宿方", "content": "## 訂單確認\n旅客:陳建聖 2027/6/1 七美海景四人房"},
            {"sender": last_sender, "content": last_content},
        ]}, ensure_ascii=False), encoding="utf-8")
        return p

    def test_pending_is_confirmation(self):
        self.assertTrue(mrh._pending_is_confirmation("確定"))
        self.assertTrue(mrh._pending_is_confirmation("確認, 没问题"))
        # 延後語氣(確認卡片「我在想想」按鈕)也承接
        self.assertTrue(mrh._pending_is_confirmation("線上訂房, 先取消, 我在想想"))
        self.assertTrue(mrh._pending_is_confirmation("我在想想"))
        self.assertFalse(mrh._pending_is_confirmation("我要訂房 5/1 雙人房"))
        self.assertFalse(mrh._pending_is_confirmation(""))

    def test_recent_order_confirmation_true(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = self._chat_file(tmp, "客人A", "確定")
            self.assertTrue(mrh._recent_order_confirmation(p, "客人A"))

    def test_recent_order_confirmation_defer_marker(self):
        """狀態4 緩打回覆也算訂房流程中。"""
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "chat.json"
            p.write_text(json.dumps({"messages": [
                {"sender": "民宿方", "content": "我先不安排訂購, 等你確認再跟我們說囉~ 謝謝"},
                {"sender": "客人A", "content": "我在想想"},
            ]}, ensure_ascii=False), encoding="utf-8")
            self.assertTrue(mrh._recent_order_confirmation(p, "客人A"))

    def test_recent_order_confirmation_false(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "chat.json"
            p.write_text(json.dumps({"messages": [
                {"sender": "民宿方", "content": "歡迎重複詢問房價"},
                {"sender": "客人A", "content": "確定"},
            ]}, ensure_ascii=False), encoding="utf-8")
            self.assertFalse(mrh._recent_order_confirmation(p, "客人A"))


class TestBookingKeywordGuard(unittest.TestCase):
    """決定性關鍵字護欄: 含「線上訂房」字眼的 pending 一律歸第 1 類, 不依賴模型或上下文。"""

    def _chat(self, tmp, hostel_content):
        p = Path(tmp) / "chat.json"
        p.write_text(json.dumps({"messages": [
            {"sender": "民宿方", "content": hostel_content},
            {"sender": "客人A", "content": "線上訂房, 先取消, 我在想想"},
        ]}, ensure_ascii=False), encoding="utf-8")
        return p

    def test_force_reason_keyword_without_booking_context(self):
        # 最近訊息沒有訂單確認卡片(例: 已被人工處理訊息蓋過)時, 關鍵字仍要命中
        with tempfile.TemporaryDirectory() as tmp:
            p = self._chat(tmp, "已轉為人工處理, 管理員會盡快回覆您")
            reason = mrh._booking_force_reason("線上訂房, 先取消, 我在想想", p, "客人A")
            self.assertIn("線上訂房", reason)

    def test_force_reason_keyword_long_message(self):
        # 關鍵字路徑不限長度(短確認語路徑才有 20 字上限)
        with tempfile.TemporaryDirectory() as tmp:
            p = self._chat(tmp, "歡迎詢問")
            reason = mrh._booking_force_reason("請問線上訂房跟現場訂房有什麼差別", p, "客人A")
            self.assertIn("線上訂房", reason)

    def test_force_reason_short_phrase_needs_context(self):
        # 無「線上訂房」字眼: 短延後語需要最近訊息在訂房流程中才觸發
        with tempfile.TemporaryDirectory() as tmp:
            p = self._chat(tmp, "歡迎重複詢問房價")
            self.assertEqual(mrh._booking_force_reason("我在想想", p, "客人A"), "")

    def test_force_reason_plain_message(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = self._chat(tmp, "訂單確認 旅客:A")
            self.assertEqual(mrh._booking_force_reason("摩西分海幾點分海", p, "客人A"), "")

    def test_ensure_inserts_when_missing(self):
        cls = [{"category": "8. 訂單查詢與訂單變更與訂單取消", "score": 90}]
        out = mrh._ensure_booking_category(cls, "test", "H", "P")
        self.assertEqual(out[0]["category"], mrh._BOOKING_CATEGORY)
        self.assertEqual(out[0]["score"], 90)
        self.assertEqual(len(out), 2)

    def test_ensure_raises_low_score_and_moves_top(self):
        cat8 = {"category": "8. 訂單查詢與訂單變更與訂單取消", "score": 90}
        cat1 = {"category": mrh._BOOKING_CATEGORY, "score": 30}
        out = mrh._ensure_booking_category([cat8, cat1], "test", "H", "P")
        self.assertIs(out[0], cat1)
        self.assertEqual(cat1["score"], 90)

    def test_ensure_moves_top_keeps_score(self):
        cat8 = {"category": "8. 訂單查詢與訂單變更與訂單取消", "score": 85}
        cat1 = {"category": mrh._BOOKING_CATEGORY, "score": 75}
        out = mrh._ensure_booking_category([cat8, cat1], "test", "H", "P")
        self.assertIs(out[0], cat1)
        self.assertEqual(cat1["score"], 75)

    def test_ensure_no_change_when_already_top(self):
        cat1 = {"category": mrh._BOOKING_CATEGORY, "score": 85}
        cat8 = {"category": "8. 訂單查詢與訂單變更與訂單取消", "score": 75}
        out = mrh._ensure_booking_category([cat1, cat8], "test", "H", "P")
        self.assertIs(out[0], cat1)
        self.assertEqual(out[0]["score"], 85)
        self.assertIs(out[1], cat8)

    def test_recent_order_confirmation_rewrite_marker(self):
        # 模型改寫的緩打回覆「先不安排下訂」也算訂房流程中
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "chat.json"
            p.write_text(json.dumps({"messages": [
                {"sender": "民宿方", "content": "我們先不安排下訂, 等您確認好再跟我們說"},
                {"sender": "客人A", "content": "先取消"},
            ]}, ensure_ascii=False), encoding="utf-8")
            self.assertTrue(mrh._recent_order_confirmation(p, "客人A"))


class TestBuildFlexBookingConfirm(unittest.TestCase):
    """_build_flex: booking agent state=confirm 的 ref -> 訂單確認卡片(含 order)。"""

    def test_order_passed_to_format(self):
        refs = [{"category": "1. 線上訂房", "origin": "agent",
                 "format": "flex_booking_confirm_card.py",
                 "agent_state": "confirm",
                 "text": "【訂單確認】\n請確認您的訂購資訊：\n旅客: 陳建聖",
                 "order": {"guest_name": "陳建聖", "guest_phone": "0912345678",
                           "rooms": [{"date": "2027-06-01",
                                      "room_names": ["七美海景四人房"]}]}}]
        msg = mrh._build_flex(refs, "陳建聖b", pending="確定",
                              hotel="澎湖民宿藍海天晴", reply="請確認訂購資訊")
        self.assertIsNotNone(msg)
        self.assertEqual(msg["type"], "flex")
        buttons = msg["contents"]["footer"]["contents"]
        self.assertEqual([b["action"]["label"] for b in buttons], ["確認訂單", "我在想想"])


class TestBuildFlexTravelPlanCard(unittest.TestCase):
    """_build_flex: travel_agent 狀態1 的 plan_card ref -> 計畫書輪播卡片。"""

    def _card(self):
        return {"dmid": 52726, "days_count": 2, "contact": "陳建聖b",
                "travel_start": "2027-06-05", "travel_end": "2027-06-06",
                "intro": "共 2 天 1 夜",
                "overview": {"stay": ["6/5 15:00 入住 藍海天晴"], "transfers": [],
                             "transport": []},
                "days": [{"day": 1, "date": "2027-06-05", "summary": "海洋牧場",
                          "items": [{"time": "15:00", "name": "海洋牧場含半潛艇",
                                     "provider": "和慶", "pdid": 436}]},
                         {"day": 2, "date": "2027-06-06", "summary": "",
                          "items": []}],
                "notes": {"checkin": "15:00", "checkout": "11:00",
                          "lines": ["早餐 7~9 點"]}}

    def test_plan_card_rendered_as_carousel(self):
        refs = [{"category": "10. 澎湖行程推薦與澎湖租車與代訂船票與代訂機票",
                 "origin": "agent", "format": "flex_travel_plan_card.py",
                 "agent_state": "1", "text": "計畫書文字版",
                 "plan_card": self._card()}]
        msg = mrh._build_flex(refs, "陳建聖b", pending="幫我規劃两天一夜",
                              hotel="澎湖民宿藍海天晴", reply="計畫書文字版")
        self.assertIsNotNone(msg)
        self.assertEqual(msg["type"], "flex")
        self.assertEqual(msg["contents"]["type"], "carousel")
        self.assertEqual(len(msg["contents"]["contents"]), 4)  # 總覽+2天+注意事項

    def test_missing_plan_card_degrades_to_general(self):
        refs = [{"category": "10. 澎湖行程推薦與澎湖租車與代訂船票與代訂機票",
                 "origin": "agent", "format": "flex_travel_plan_card.py",
                 "agent_state": "1", "text": "計畫書文字版"}]
        msg = mrh._build_flex(refs, "陳建聖b", reply="計畫書文字版")
        self.assertIsNotNone(msg)
        self.assertEqual(msg["contents"]["type"], "bubble")


class TestBookingDeferOverride(unittest.TestCase):
    """狀態4(defer): 建議回覆直接用 agent 定稿文字, 不被第二回模型改寫。"""

    def test_override_with_defer_ref(self):
        refs = [{"origin": "agent", "agent_state": "defer",
                 "text": "我先不安排訂購, 等你確認再跟我們說囉~ 謝謝"}]
        result = {"reply": "已幫您取消, 不會有任何費用", "basis": ["x"]}
        out = mrh._booking_defer_override(result, refs)
        self.assertEqual(out["reply"], "我先不安排訂購, 等你確認再跟我們說囉~ 謝謝")
        self.assertIn("booking defer: 建議回覆用 agent 定稿文字", out["basis"])
        self.assertEqual(result["reply"], "已幫您取消, 不會有任何費用")

    def test_no_defer_ref_untouched(self):
        refs = [{"origin": "agent", "agent_state": "confirm", "text": "【訂單確認】"}]
        result = {"reply": "abc"}
        self.assertIs(mrh._booking_defer_override(result, refs), result)

    def test_defer_ref_empty_text_untouched(self):
        refs = [{"origin": "agent", "agent_state": "defer", "text": ""}]
        result = {"reply": "abc"}
        self.assertIs(mrh._booking_defer_override(result, refs), result)


class TestBookingSuccessOverride(unittest.TestCase):
    """狀態3(訂房成功): 建議回覆直接用 agent 定稿文字 + 透傳 booking/deposit/report2。"""

    def test_override_with_booked_ref(self):
        refs = [{"origin": "agent", "agent_state": "book",
                 "text": "🎉 訂位成功！以下是您的訂購資訊：",
                 "booking": {"ok": True, "demands": []},
                 "deposit": {"deposit": 900, "deadline": "2027-06-08"},
                 "report2": "訂金與匯款資訊說明"}]
        result = {"reply": "LLM 改寫版", "basis": []}
        out = mrh._booking_success_override(result, refs)
        self.assertEqual(out["reply"], "🎉 訂位成功！以下是您的訂購資訊：")
        self.assertEqual(out["booking"]["ok"], True)
        self.assertEqual(out["deposit"]["deposit"], 900)
        self.assertEqual(out["report2"], "訂金與匯款資訊說明")
        self.assertIn("booking success: 建議回覆用 agent 定稿文字", out["basis"])
        self.assertEqual(result["reply"], "LLM 改寫版")  # 原 result 不改

    def test_booking_not_ok_untouched(self):
        refs = [{"origin": "agent", "agent_state": "book", "text": "x",
                 "booking": {"ok": False}}]
        result = {"reply": "abc"}
        self.assertIs(mrh._booking_success_override(result, refs), result)

    def test_no_booking_field_untouched(self):
        refs = [{"origin": "agent", "agent_state": "book", "text": "x"}]
        result = {"reply": "abc"}
        self.assertIs(mrh._booking_success_override(result, refs), result)

    def test_empty_text_untouched(self):
        refs = [{"origin": "agent", "agent_state": "book", "text": "",
                 "booking": {"ok": True}}]
        result = {"reply": "abc"}
        self.assertIs(mrh._booking_success_override(result, refs), result)


class TestQueryInfoGuard(unittest.TestCase):
    """第 2 類護欄: 民宿選擇卡按鈕文字/民宿名+空房關鍵字 釘住第 2 類。"""

    def _chat(self, tmp, hostel_content):
        p = Path(tmp) / "chat.json"
        p.write_text(json.dumps({"messages": [
            {"sender": "民宿方", "content": hostel_content},
            {"sender": "客人A", "content": "藍海天晴"},
        ]}, ensure_ascii=False), encoding="utf-8")
        return p

    def test_button_text_vacancy(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = self._chat(tmp, "歡迎詢問")
            reason = mrh._query_info_force_reason("查詢藍海天晴空房", p, "客人A")
            self.assertIn("藍海天晴", reason)

    def test_button_text_rooms(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = self._chat(tmp, "歡迎詢問")
            reason = mrh._query_info_force_reason("看飛樂米房間資訊", p, "客人A")
            self.assertIn("飛樂米", reason)

    def test_short_hotel_name_with_choice_context(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = self._chat(tmp, "請問你想查詢哪一家民宿呢? 請選擇以下民宿")
            reason = mrh._query_info_force_reason("藍海天晴", p, "客人A")
            self.assertIn("藍海天晴", reason)

    def test_short_hotel_name_without_context(self):
        # 沒有民宿選擇脈絡: 純民宿名不觸發(可能是問位置等其他問題)
        with tempfile.TemporaryDirectory() as tmp:
            p = self._chat(tmp, "歡迎重複詢問")
            self.assertEqual(mrh._query_info_force_reason("藍海天晴", p, "客人A"), "")

    def test_hotel_name_other_topic(self):
        # 民宿名+非空房/房間關鍵字 -> 不觸發
        with tempfile.TemporaryDirectory() as tmp:
            p = self._chat(tmp, "歡迎詢問")
            self.assertEqual(mrh._query_info_force_reason("藍海天晴位置在哪", p, "客人A"), "")

    def test_no_hotel_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = self._chat(tmp, "請問你想查詢哪一家民宿呢?")
            self.assertEqual(mrh._query_info_force_reason("空房怎麼查", p, "客人A"), "")

    def test_ensure_category2(self):
        cls = [{"category": "5. 民宿介紹與民宿位置與交通停車與接駁服務", "score": 80}]
        out = mrh._ensure_booking_category(
            cls, "test", "H", "P", category=mrh._QUERY_INFO_CATEGORY)
        self.assertEqual(out[0]["category"], mrh._QUERY_INFO_CATEGORY)
        self.assertEqual(out[0]["score"], 90)
