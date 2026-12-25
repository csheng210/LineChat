r"""simulate_suggestion_reply.py - SuggestionReplyHandler 假資料模擬 (不打 Kafka/LINE/模型)。

用法 (在 LineChatEventHandle 目錄):
  .venv\Scripts\python.exe simulate_suggestion_reply.py          # 模擬: LINE 只擷取不送出
  .venv\Scripts\python.exe simulate_suggestion_reply.py --real   # 真送: LINE App 會被操作

模擬 step3 -> step4 全鏈路:
  events-line-message-recevied (假) -> MessageReceviedHandler
    (假 chat_vllm_anlaysis 第一回分類 + 假 chat_vllm_suggest 第二回建議)
    -> events-line-reply-suggest -> SuggestionReplyHandler。
預設 LINE 传送改为擷取(模擬); --real 走 send_line_app_message.py 真送(含 vLLM 截圖驗證)。
另驗證「收件人未設定 -> 跳過」的降級分支。
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent
sys.path.insert(0, str(REPO))

import config  # noqa: E402
import handlers.message_recevied_handler as mrh  # noqa: E402
from handlers.message_recevied_handler import MessageReceviedHandler  # noqa: E402
from handlers.suggestion_reply_handler import SuggestionReplyHandler  # noqa: E402


class CapturingProducer:
    """假 producer: 擷取發布訊息, 不送 Kafka。"""

    def __init__(self):
        self.sent = []

    def send(self, topic, key=None, value=None):
        self.sent.append((topic, key, value))

    def flush(self):
        pass


class FakeSuggest:
    """假 chat_vllm_suggest: 林小美 失敗(找不到歷史檔), 阿寇 回長文, 其他固定建議。"""

    def resolve_chat_path_by_person(self, hotelname, name, chat_dir=None):
        if name == "林小美":
            return None
        return Path("Z:/fake") / f"{hotelname}-{name}.json"

    def collect_references(self, classification, **kwargs):
        return [{"category": c.get("category"), "origin": "doc", "file": "ref.md", "text": "參考內容"}
                for c in (classification or [])]

    def suggest_reply(self, chat_arg, *, classification=None, refs=None,
                      pending_question=None, **kwargs):
        name = Path(chat_arg).stem.split("-")[-1]
        reply = f"您好 {name}, 入住 15:00 後、退房 11:00 前, 可寄放行李, 歡迎參考線上訂房!"
        if name == "阿寇":
            reply = "您好, 月底尚可訂: " + "八人三晚三房、停車與美食推薦都可安排。" * 16
        return ({"ok": True, "parse_ok": True, "reply": reply,
                 "basis": ["參考資料"], "source": Path(chat_arg).name}, "", {})


class FakeAnalysis:
    """假 chat_vllm_anlaysis: 第一回問題分類。"""

    def analyze_chat_file(self, chat_arg, classification_path=None, **kwargs):
        return ({"ok": True, "parse_ok": True,
                 "classification": [{"category": "5. 民宿介紹與民宿位置與交通停車與接駁服務", "score": 85}],
                 "pending_question": "怎麼過去?",
                 "final_status": "待回覆", "summary": "摘要"}, "", {})


# ---- 假資料: events-line-message-recevied (4 位客人, 含邊角案例) ----
LONG_MSG = ("你好, 想問月底八人入住三晚三房, 有停車場嗎? 附近推薦美食? 入住幾點? "
            "可提前 check in 嗎? 有兒童床位嗎? 加人怎麼算? 訂金怎麼付?") * 4
RECEIVED_EV = {
    "source": "LineChatEventHandle",
    "topics": ["events-line-message"],
    "ok": True,
    "unreadFiles": [
        "藍海天晴-王小明.json",
        "藍海風晴-陳大.json",
        "飛樂米-林小美.json",
        "藍海天晴-阿寇.json",
    ],
    "matches": [
        {"hotelname": "藍海天晴", "name": "王小明", "content": "你好, 2/17 还有房吗? 兩晚兩人。", "chat_file": "a.json"},
        {"hotelname": "藍海風晴", "name": "陳大", "content": "入住時間几點? 可寄放行李嗎?", "chat_file": "b.json"},
        # 林小美: 無 matches -> content 空字串 (邊角: 顯示 "(無)")
        {"hotelname": "藍海天晴", "name": "阿寇", "content": LONG_MSG, "chat_file": "d.json"},
    ],
}


def main() -> int:
    # ---- step3: MessageReceviedHandler (假 suggest) -> events-line-reply-suggest ----
    prod1 = CapturingProducer()
    mr = MessageReceviedHandler(producer=prod1, topics=[config.TOPIC_MESSAGE_OUT])
    with mock.patch.object(mrh, "_load_suggest", return_value=FakeSuggest()):
        with mock.patch.object(mrh, "_load_analysis", return_value=FakeAnalysis()):
            mr.ingest(RECEIVED_EV, config.TOPIC_MESSAGE_OUT)
            mr._due_at = 0
            mr.flush_due()
    if not prod1.sent:
        print("[simulate] MessageReceviedHandler 未發布 (step3 失敗)")
        return 1
    topic, _key, value = prod1.sent[-1]
    print(f"== step3 發布 -> {topic} ==")
    print(json.dumps(json.loads(value), ensure_ascii=False, indent=2))

    # ---- step4: SuggestionReplyHandler (預設擷取模擬; --real 真送) ----
    real = "--real" in sys.argv[1:]
    srh = SuggestionReplyHandler(producer=CapturingProducer(), topics=[config.TOPIC_REPLY_OUT])
    sent: list[str] = []
    sugs = json.loads(value)["suggestions"]
    expected = len(sugs)
    rcs: list[int | None] = []
    if real:
        recipient = config.ALERT_LINE_RECIPIENT or "(未設定)"
        print(f"\n== step4 真送 LINE (收件人={recipient}, 共 {expected} 則; "
              f"每則含截圖驗證, 需數秒~数十秒) ==")
        real_send = srh._send_line

        def _counting(text: str):
            rc = real_send(text)
            sent.append(text)
            rcs.append(rc)
            return rc

        srh._send_line = _counting
        with mock.patch.object(config, "ALERT_LINE_RECIPIENT", config.ALERT_LINE_RECIPIENT or "測試管理者"):
            srh._process(sugs)   # 同步逐則送出(不經 ingest 執行緒)
    else:
        srh._send_line = lambda text: sent.append(text)
        with mock.patch.object(config, "ALERT_LINE_RECIPIENT", "陳建聖"):
            srh.ingest(value, config.TOPIC_REPLY_OUT)
            deadline = time.time() + 10
            while len(sent) < expected and time.time() < deadline:
                time.sleep(0.05)
    mode = "真送" if real else "模擬"
    rc_note = f", rc: {rcs}" if real else ""
    print(f"\n== step4 {mode} LINE 送出 ({len(sent)}/{expected} 則{rc_note}) ==")
    for i, t in enumerate(sent, 1):
        print(f"\n----- LINE #{i} -----")
        print(t)

    # ---- 邊角: 收件人未設定 -> 跳過 ----
    sent2: list[str] = []
    srh2 = SuggestionReplyHandler(producer=CapturingProducer(), topics=[config.TOPIC_REPLY_OUT])
    srh2._send_line = lambda text: sent2.append(text)
    with mock.patch.object(config, "ALERT_LINE_RECIPIENT", ""):
        srh2.ingest(value, config.TOPIC_REPLY_OUT)
        time.sleep(0.5)
    skip_ok = not sent2
    print(f"\n== 收件人未設定 -> 跳過 LINE: {'OK' if skip_ok else 'FAIL'} ==")

    rc_ok = all(rc == 0 for rc in rcs) if real else True
    ok = len(sent) == expected and skip_ok and rc_ok
    print(f"\n[simulate] {'全部通過' if ok else '有失敗項'}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
