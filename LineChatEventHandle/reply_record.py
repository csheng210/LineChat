r"""reply_record.py - AI 回覆成功送出後, 直接附加進 chat_history 聊天檔。

背景: AI 回覆是在「該則客人訊息觸發的同步」完成後才送出, 所以不會出現在那次
同步抓回的聊天檔裡(要等下一次同步/夜間同步)。這裡在回覆成功的當下, 把實際送
出的訊息按 LINE WEB 的记录格式直接附加進本地聊天檔(LineChatAPI 8201 的
POST /api/chats/{file}/append, 與網頁手動傳送同一條寫入路徑), 並發布
events-line-synced, 讓 LineChatWebNet 網頁 5 秒內自動重載。

去重: 下次同步從 LINE WEB 抓回同一則訊息時, LineChatActions/src/merge.mjs
兩層去重: msgKey(時間正規化成分鐘)全等去重 + 「近時窗」去重(附加的訊息帶
src=reply_record 標記, 內容相同且時間差 <=3 分鐘視為同一則; 附加記時與
LINE WEB 顯示可能漂移 +-1 分鐘)。
Flex 卡片按 LINE WEB 的记录方式展平: 依序取 text 節點與按鈕 label, 空格相連,
換行轉空格(對照 2026-12-31 19:59 的真實記錄: "AI客服回覆 陳建聖b <內文> 聯絡我們")。

Fail-soft 全程: 任何失敗只印 log, 不影響對客人的回覆; 8201 掛掉或找不到檔案時,
這則訊息由下一次/夜間同步從 LINE WEB 補回(後盾)。
"""
from __future__ import annotations

import json
import urllib.parse
from datetime import datetime
from pathlib import Path

import config

try:
    import requests
except Exception:  # pragma: no cover - venv 必有 requests
    requests = None


def _norm_text(s) -> str:
    """換行 -> 空格(LINE WEB 記錄以空格相連 flex 文字節點)。"""
    return (str(s or "").replace("\r\n", "\n").replace("\r", "\n")
            .replace("\n", " ").strip())


def _collect_text_nodes(node, out: list) -> None:
    """依文件順序收集: type=text 節點的文字 + 按鈕 action.label。

    按鈕只取 label(message action 的 action.text 與 label 同值, 不重複計)。
    """
    if isinstance(node, dict):
        if node.get("type") == "text" and isinstance(node.get("text"), str):
            out.append(node["text"])
            return
        act = node.get("action")
        if isinstance(act, dict) and isinstance(act.get("label"), str):
            out.append(act["label"])
        for v in node.values():
            _collect_text_nodes(v, out)
    elif isinstance(node, (list, tuple)):
        for v in node:
            _collect_text_nodes(v, out)


def flex_to_record_text(flex) -> str:
    """Flex 訊息 dict -> LINE WEB 記錄格式(文字節點依序空格相連)。

    bubble/carousel 都支援; altText 等非文字欄位不計。無文字節點回 ""。
    """
    if not isinstance(flex, dict):
        return ""
    contents = flex.get("contents")
    if not isinstance(contents, (dict, list)):
        contents = flex
    parts: list = []
    _collect_text_nodes(contents, parts)
    return " ".join(p for p in (_norm_text(x) for x in parts) if p)


def message_to_record_text(msg) -> str:
    """一封送出的 LINE 訊息 -> 記錄文字(text 原樣; flex 展平; 其他取 altText)。"""
    if not isinstance(msg, dict):
        return ""
    t = str(msg.get("type") or "").strip()
    if t == "flex":
        return flex_to_record_text(msg)
    if t == "text":
        return _norm_text(msg.get("text"))
    return _norm_text(msg.get("altText"))


def build_record_entries(sent_messages) -> list:
    """送出的訊息清單 -> 非空記錄文字清單(依順序; 訂房兩則 -> 兩筆)。"""
    out = []
    for m in (sent_messages or []):
        t = message_to_record_text(m)
        if t:
            out.append(t)
    return out


def resolve_chat_file(sug: dict, chat_dir=None) -> str | None:
    """解析這則回覆對應的聊天檔名。

    優先 sug.chat_file(basename, 須存在) -> 扫 chat_dir 的 *-{客人}.json,
    優先用檔名含民宿名的, 再取 endDate 最新者。回檔名或 None。
    """
    d = Path(chat_dir or config.CHAT_HISTORY_DIR)
    if not d.is_dir():
        return None
    sug = sug or {}
    cf = str(sug.get("chat_file") or "").strip()
    if cf:
        name = Path(cf.replace("\\", "/")).name
        if (d / name).is_file():
            return name
    person = str(sug.get("name") or "").strip()
    hotel = str(sug.get("hotelname") or "").strip()
    if not person:
        return None
    cands = [f for f in d.glob("*.json") if f.name.endswith("-" + person + ".json")]
    if hotel:
        pref = [f for f in cands if hotel in f.name]
        if pref:
            cands = pref

    def _end(f: Path) -> str:
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
            return str(data.get("endDate") or "")
        except Exception:
            return ""

    cands.sort(key=lambda f: (_end(f), f.name))
    return cands[-1].name if cands else None


def append_message(file_name: str, payload: dict, *, base: str | None = None,
                   timeout: float = 5.0) -> bool:
    """POST LineChatAPI /api/chats/{file}/append(網頁手動傳送同一條路徑)。

    sender 不帶: LineChatAPI 預設用聊天檔的 account(與 LINE WEB 記錄一致)。
    200 回 True; 其餘(含例外)印 log 回 False。
    """
    if requests is None:
        print("[reply-record] requests 不可用, 跳過寫入聊天紀錄")
        return False
    b = (base or config.LINE_CHAT_API_BASE).rstrip("/")
    url = b + "/api/chats/" + urllib.parse.quote(file_name) + "/append"
    try:
        r = requests.post(url, json=payload, timeout=timeout)
    except Exception as e:
        print(f"[reply-record] append 請求例外: {e}")
        return False
    if r.status_code == 200:
        return True
    print(f"[reply-record] append HTTP {r.status_code}: {str(r.text)[:200]}")
    return False


def record_suggestion_reply(sug: dict, sent_messages, *, producer=None,
                            base: str | None = None, chat_dir=None) -> int:
    """把實際送出的訊息附加進聊天檔 + 發布 events-line-synced(供網頁重載)。

    回傳成功附加的筆數(0 = 未寫入)。各步失敗只印 log, 不拋例外。
    """
    if not config.AI_REPLY_RECORD:
        return 0
    entries = build_record_entries(sent_messages)
    if not entries:
        return 0
    sug = sug or {}
    fname = resolve_chat_file(sug, chat_dir=chat_dir)
    if not fname:
        print(f"[reply-record] 找不到聊天檔, 跳過記錄: "
              f"{sug.get('hotelname') or '?'}/{sug.get('name') or '?'}")
        return 0
    now = datetime.now()
    date = now.strftime("%Y/%m/%d")
    hhmm = now.strftime("%H:%M")
    ok = 0
    for content in entries:
        payload = {"content": content, "date": date, "time": hhmm, "type": "text",
                   "src": "reply_record"}
        if append_message(fname, payload, base=base):
            ok += 1
    if ok and producer is not None:
        try:
            payload = {
                "source": "AiReplyRecord",
                "syncedAt": now.astimezone().isoformat(timespec="seconds"),
                "chatFile": fname,
                "count": ok,
                "hotelname": sug.get("hotelname"),
                "person": sug.get("name"),
            }
            producer.send(config.TOPIC_OUT, key=payload["syncedAt"],
                          value=json.dumps(payload, ensure_ascii=False))
            producer.flush()
        except Exception as e:
            print(f"[reply-record] 發布 events-line-synced 例外(聊天檔已寫入): {e}")
    return ok
