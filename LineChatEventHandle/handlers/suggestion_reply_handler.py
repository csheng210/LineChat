"""handlers/suggestion_reply_handler.py - events-line-reply-suggest 的處理程式。

收到 events-line-reply-suggest(MessageReceviedHandler 發布的建議回覆)後,
轉發給 LINE 管理者(review)：每組客人各發一則 LINE 訊息, 內容包含
  - 民宿名稱 / 客戶名稱
  - 客戶最新的訊息內容(suggestions[].content)
  - 分類得分最高的分類(suggestions[].classification, 無則顯示 (無分類))
  - 建議回覆的內容(suggestions[].reply)
每筆建議亦帶 suggestions[].reply_token(上游事件透传的 LINE reply token;
單次使用、會過期, 可用於 Messaging API 直接回覆客人)。

LINE 传送走 config.ALERT_LINE_PYTHON/ALERT_LINE_SCRIPT(send_line_app_message.py,
含 vLLM 截圖驗證), 收件人由 .env 的 ALERT_LINE_RECIPIENT 設定(未設定時跳過 LINE 通知)。
每則事件在背景執行緒處理(LINE UI 操作數秒~数十秒, 不阻塞主迴圈);
同一事件內多位客人依序送出, 跨事件以鎖序列化(LINE 剪貼簿/焦點會互相搶)。
"""
from __future__ import annotations

import json
import os
import subprocess
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime

import config
from handlers.base import TopicHandler

# 單一欄位(最新訊息/建議回覆)在 LINE 訊息中的截斷長度。
_MAX_FIELD = 300


def _decode(value):
    """bytes/str/dict -> dict(解析失敗回 None)。"""
    if isinstance(value, (bytes, bytearray)):
        try:
            value = value.decode("utf-8")
        except Exception:
            return None
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except Exception:
            return None
    return value if isinstance(value, dict) else None


def _trunc(s, limit: int = _MAX_FIELD) -> str:
    s = str(s or "").strip()
    return s if len(s) <= limit else s[:limit] + "..."


def _top_classification(sug: dict):
    """classification([{category, score}, ...]) -> 得分最高的分類 (category, score)。

    score 非數字視為 -1(排最後); 無有效分類回 (None, None)。
    """
    items = [c for c in (sug.get("classification") or [])
             if isinstance(c, dict) and str(c.get("category") or "").strip()]
    if not items:
        return None, None

    def _sc(c):
        v = c.get("score")
        return v if isinstance(v, (int, float)) else -1

    best = max(items, key=_sc)
    v = best.get("score")
    return str(best.get("category")).strip(), (v if isinstance(v, (int, float)) else None)


def _is_unclassified(sug: dict) -> bool:
    """最高分類為第 11 類(不屬於上面10個分類)或完全無分類 -> True。

    這種問題模型沒有對應領域的參考內容, 不直回客人, 交管理者人工处理。
    """
    top_cat, _score = _top_classification(sug)
    if not top_cat:
        return True
    return top_cat.startswith("11")


def _resolve_channel_token(hotelname: str) -> str:
    """依民宿名取 channel access token: 精確 -> 互相包含 -> 單一键 LINE_CHANNEL_ACCESS_TOKEN。"""
    tokens = config.LINE_CHANNEL_TOKENS or {}
    h = str(hotelname or "").strip()
    if h:
        tok = str(tokens.get(h) or "").strip()
        if tok:
            return tok
        for key, tok in tokens.items():
            k = str(key or "").strip()
            tok = str(tok or "").strip()
            if k and tok and (k in h or h in k):
                return tok
    return str(config.LINE_CHANNEL_ACCESS_TOKEN or "").strip()


def build_line_message(sug: dict) -> str:
    """一組建議回覆 -> LINE 訊息本文(純函數, 供測試)。"""
    hotel = str(sug.get("hotelname") or "").strip() or "?"
    person = str(sug.get("name") or "").strip() or "?"
    content = _trunc(sug.get("content")) or "(無)"
    reply = _trunc(sug.get("reply"))
    if not reply:
        err = str(sug.get("error") or "").strip()
        reply = "(產出失敗" + (f": {err}" if err else "") + ")"
    top_cat, top_score = _top_classification(sug)
    if top_cat:
        top_line = "最高分類: " + top_cat + (f" ({top_score}分)" if top_score is not None else "")
    else:
        top_line = "最高分類: (無分類)"
    return "\n".join([
        "[LINE 回覆建議]",
        f"民宿名稱: {hotel}",
        f"客戶名稱: {person}",
        f"客戶最新訊息: {content}",
        top_line,
        f"建議回覆: {reply}",
    ])


class SuggestionReplyHandler(TopicHandler):
    """events-line-reply-suggest: 建議回覆 -> LINE 通知管理者 review。"""

    def __init__(self, producer, topics) -> None:
        super().__init__(producer, topics)
        # LINE 送出序列化鎖: 剪貼簿/前景焦點共用, 同時跑兩支會互相打斷。
        self._send_lock = threading.Lock()

    def ingest(self, value, topic: str) -> None:
        ev = _decode(value)
        if ev is None:
            print(f"[reply-suggest] {datetime.now().astimezone().isoformat(timespec='seconds')} "
                  f"收到無法解析的事件: {value!r}")
            return
        sugs = [s for s in (ev.get("suggestions") or []) if isinstance(s, dict)]
        if not sugs:
            print(f"[reply-suggest] 無建議回覆, 跳過: {json.dumps(ev, ensure_ascii=False)[:200]}")
            return
        print(f"[reply-suggest] 收到 {topic}: {len(sugs)} 組建議")
        threading.Thread(target=self._process, args=(sugs,), daemon=True,
                         name="reply-suggest").start()

    def flush_due(self) -> None:
        pass  # 無合併窗口(每則事件獨立處理)

    def flush_all(self) -> None:
        pass  # 無累積狀態(背景執行緒自行收尾)

    def _process(self, sugs: list[dict]) -> None:
        """逐組客人處理(跨事件由 _send_lock 序列化)。

        直接回覆客人: DEBUG_SEND_ONLY_SPECIALUSER 為真且 user_id == DEBUG_SEND_ONLY_USER_ID 時,
        用 reply token 直接回覆客人(成敗皆續行); 但最高分類為第 11 類/無分類時
        不直回客人, 只通知管理者。
        建議回覆是否另傳 LINE 通知給管理者, 由 ALERT_REPLY_SUGGEST_MGR 獨立控制(預設 ON)。
        """
        for sug in sugs:
            unclassified = _is_unclassified(sug)
            if unclassified:
                print("[reply-suggest] 最高分類為第 11 類/無分類 -> 不直回客人, 只通知管理者")
                direct = False
            else:
                direct = self._try_direct_reply(sug)
            if not config.ALERT_REPLY_SUGGEST_MGR:
                continue
            if not config.ALERT_LINE_RECIPIENT:
                print("[reply-suggest] ALERT_LINE_RECIPIENT 未設定(.env), 跳過這組 LINE 通知。")
                continue
            text = build_line_message(sug)
            if direct:
                text += "\n(已用 reply token 直接回覆客人)"
            elif unclassified:
                text += "\n(分類第 11 類/無分類, 未直接回覆客人)"
            print(f"[reply-suggest] LINE 通知 -> {config.ALERT_LINE_RECIPIENT}:\n{text}")
            with self._send_lock:
                self._send_line(text)

    def _try_direct_reply(self, sug: dict) -> bool:
        """Debug 直接回覆: 條件相符且成功用 reply token 回覆客人時回 True(呼叫端於管理者通知加註)。"""
        if not config.DEBUG_SEND_ONLY_SPECIALUSER:
            return False
        uid = str(sug.get("user_id") or "").strip()
        if not uid or uid != config.DEBUG_SEND_ONLY_USER_ID:
            return False
        reply = str(sug.get("reply") or "").strip()
        if not reply:
            print("[reply-suggest] debug 直接回覆: 建議回覆為空, 降級回管理者通知")
            return False
        rt = str(sug.get("reply_token") or "").strip()
        flex = sug.get("flex") if isinstance(sug.get("flex"), dict) else None
        kwargs = {"flex": flex} if flex else {}
        if self._reply_via_token(rt, reply, str(sug.get("hotelname") or ""), **kwargs):
            print(f"[reply-suggest] debug 直接回覆 -> {uid}: 已用 reply token 回覆客人")
            return True
        print(f"[reply-suggest] debug 直接回覆 -> {uid}: reply token 回覆失敗, 降級回管理者通知")
        return False

    def _reply_via_token(self, reply_token: str, text: str, hotelname: str = "",
                         flex: dict | None = None) -> bool:
        """打 LINE Messaging API reply 端點回覆客人(token 依民宿名取用); 2xx 回 True。

        flex(上游 flex_room_card 產的 Flex 訊息 dict)存在且 SUGGEST_FLEX_CARD ON 時,
        先以 Flex 卡片送出; 失敗降級改純文字重試一次。
        """
        token = _resolve_channel_token(hotelname)
        if not token:
            print(f"[reply-suggest] {hotelname or '(未指定民宿)'} 的 channel access token 未設定, 無法直接回覆")
            return False
        if not reply_token:
            print("[reply-suggest] 無 reply_token(事件未帶或已失效), 無法直接回覆")
            return False
        if flex and config.SUGGEST_FLEX_CARD:
            flex_msg = {"type": "flex",
                        "altText": str(flex.get("altText") or "房型房況與價格"),
                        "contents": flex.get("contents") or {}}
            if self._post_reply(token, reply_token, [flex_msg]):
                print("[reply-suggest] 已用 Flex 卡片直接回覆客人")
                return True
            print("[reply-suggest] Flex 卡片送出失敗, 改用純文字重試")
        return self._post_reply(token, reply_token, [{"type": "text", "text": text}])

    def _post_reply(self, token: str, reply_token: str, messages: list) -> bool:
        """送 messages 到 reply 端點; 2xx 回 True。"""
        payload = json.dumps(
            {"replyToken": reply_token, "messages": messages},
            ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            config.LINE_REPLY_API_URL, data=payload, method="POST",
            headers={"Content-Type": "application/json",
                     "Authorization": "Bearer " + token})
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                code = getattr(resp, "status", 200)
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = exc.read().decode("utf-8", "replace")[:300]
            except Exception:
                pass
            print(f"[reply-suggest] reply HTTP {exc.code}: {detail}")
            return False
        except Exception as e:
            print(f"[reply-suggest] reply 例外: {e}")
            return False
        if 200 <= code < 300:
            return True
        print(f"[reply-suggest] reply 非 2xx: HTTP {code}")
        return False

    def _send_line(self, text: str) -> int | None:
        """LINE desktop app 傳送(send_line_app_message.py; 含 vLLM 截圖驗證)。

        回傳送出 rc(0=成功); 腳本/venv 不存在或逾時回 None。
        rc 1/4/5/7 = 送出前崩潰或失敗(訊息必未送出), 10 秒後自動重試一次;
        rc 6 = 已送出但截圖驗證不符, 不重試(避免重複傳送)。
        """
        py, script = config.ALERT_LINE_PYTHON, config.ALERT_LINE_SCRIPT
        if not (os.path.exists(py) and os.path.exists(script)):
            print(f"[reply-suggest] 找不到 LINE 通知腳本/venv, 跳過: {script}")
            return None
        log_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "logs")
        os.makedirs(log_dir, exist_ok=True)
        shot = os.path.join(log_dir, f"reply_suggest_{datetime.now():%Y%m%d_%H%M%S}.png")
        env = dict(os.environ, PYTHONIOENCODING="utf-8")
        for attempt in (1, 2):
            print(f"[reply-suggest] LINE 送出中 -> {config.ALERT_LINE_RECIPIENT} (第 {attempt} 次) ...")
            try:
                r = subprocess.run([py, script, config.ALERT_LINE_RECIPIENT, text, "--out", shot],
                                   capture_output=True, timeout=config.ALERT_LINE_TIMEOUT_S, env=env)
            except subprocess.TimeoutExpired:
                print(f"[reply-suggest] LINE 送出逾時 ({config.ALERT_LINE_TIMEOUT_S}s)。")
                return None
            for ln in (r.stdout or b"").decode("utf-8", "replace").splitlines():
                print(f"[reply-suggest:line] {ln}")
            for ln in (r.stderr or b"").decode("utf-8", "replace").splitlines():
                print(f"[reply-suggest:line:err] {ln}")
            rc = r.returncode
            print(f"[reply-suggest] LINE 送出完成 rc={rc} (截圖: {shot})")
            if rc in (1, 4, 5, 7) and attempt < 2:
                print("[reply-suggest] 訊息未送出, 10 秒後重試 ...")
                time.sleep(10)
                continue
            return rc
        return None
