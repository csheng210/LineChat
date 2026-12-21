"""handlers/suggestion_reply_handler.py - events-line-reply-suggest 的處理程式。

收到 events-line-reply-suggest(MessageReceviedHandler 發布的建議回覆)後,
轉發給 LINE 管理者(review)：每組客人各發一則 LINE 訊息, 內容包含
  - 民宿名稱 / 客戶名稱
  - 客戶最新的訊息內容(suggestions[].content)
  - 建議回覆的內容(suggestions[].reply)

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


def build_line_message(sug: dict) -> str:
    """一組建議回覆 -> LINE 訊息本文(純函數, 供測試)。"""
    hotel = str(sug.get("hotelname") or "").strip() or "?"
    person = str(sug.get("name") or "").strip() or "?"
    content = _trunc(sug.get("content")) or "(無)"
    reply = _trunc(sug.get("reply"))
    if not reply:
        err = str(sug.get("error") or "").strip()
        reply = "(產出失敗" + (f": {err}" if err else "") + ")"
    return "\n".join([
        "[LINE 回覆建議]",
        f"民宿名稱: {hotel}",
        f"客戶名稱: {person}",
        f"客戶最新訊息: {content}",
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
        """逐組客人送出(跨事件由 _send_lock 序列化)。"""
        if not config.ALERT_LINE_RECIPIENT:
            print(f"[reply-suggest] ALERT_LINE_RECIPIENT 未設定(.env), 跳過 {len(sugs)} 組 LINE 通知。")
            return
        for sug in sugs:
            text = build_line_message(sug)
            print(f"[reply-suggest] LINE 通知 -> {config.ALERT_LINE_RECIPIENT}:\n{text}")
            with self._send_lock:
                self._send_line(text)

    def _send_line(self, text: str) -> int | None:
        """LINE desktop app 傳送(send_line_app_message.py; 含 vLLM 截圖驗證)。

        回傳送出 rc(0=成功); 腳本/venv 不存在或逾時回 None。
        """
        py, script = config.ALERT_LINE_PYTHON, config.ALERT_LINE_SCRIPT
        if not (os.path.exists(py) and os.path.exists(script)):
            print(f"[reply-suggest] 找不到 LINE 通知腳本/venv, 跳過: {script}")
            return None
        log_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "logs")
        os.makedirs(log_dir, exist_ok=True)
        shot = os.path.join(log_dir, f"reply_suggest_{datetime.now():%Y%m%d_%H%M%S}.png")
        env = dict(os.environ, PYTHONIOENCODING="utf-8")
        print(f"[reply-suggest] LINE 送出中 -> {config.ALERT_LINE_RECIPIENT} ...")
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
        print(f"[reply-suggest] LINE 送出完成 rc={r.returncode} (截圖: {shot})")
        return r.returncode
