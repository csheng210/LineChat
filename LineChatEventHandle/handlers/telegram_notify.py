"""handlers/telegram_notify.py - Telegram Bot API(sendMessage) 傳送管理者通知。

人工處理管理者通知的主輔通道其一: 主通道(LINE 或 Telegram)失敗時由
telegram_send() 補送; 文字超過 Bot API 單則 4096 字上限時自動分段
多則送出。回傳 True/False 給呼叫端決定是否要改走另一通道補送。
"""
from __future__ import annotations

import json
import urllib.request

TELEGRAM_SEND_URL = "https://api.telegram.org/bot{token}/sendMessage"

# Bot API sendMessage 單則訊息長度上限。
_MAX_LEN = 4096


def _split(text) -> list:
    """把長文字切成數段各不超過 _MAX_LEN(先按行分段, 超長單行再硬切)。"""
    text = str(text or "").strip()
    if not text:
        return []
    if len(text) <= _MAX_LEN:
        return [text]
    parts, buf, size = [], [], 0
    for line in text.splitlines() or [text]:
        pieces = [line[i:i + _MAX_LEN] for i in range(0, max(len(line), 1), _MAX_LEN)] if line else [""]
        for piece in pieces:
            add = len(piece) + (1 if buf else 0)
            if buf and size + add > _MAX_LEN:
                parts.append("\n".join(buf))
                buf, size = [piece], len(piece)
            else:
                buf.append(piece)
                size += add
    if buf:
        parts.append("\n".join(buf))
    return parts


def telegram_send(text, *, token="", chat_id="", timeout_s=15) -> bool:
    """用 Telegram sendMessage 傳一則文字(>4096 字自動分段依序送)。

    token/chat_id 未設定、API 回 ok!=true 或網路例外都回 False;
    呼叫端(SuggestionReplyHandler)据此決定輔通道能否接手補送。
    """
    token = str(token or "").strip()
    chat_id = str(chat_id or "").strip()
    parts = _split(text)
    if not token or not chat_id:
        print("[reply-suggest:tg] TELEGRAM_BOT_TOKEN/TELEGRAM_MANAGER_CHAT_ID 未設定, 跳過 Telegram 傳送")
        return False
    if not parts:
        return True
    url = TELEGRAM_SEND_URL.format(token=token)
    ok = True
    for part in parts:
        payload = json.dumps({
            "chat_id": chat_id,
            "text": part,
            "disable_web_page_preview": True,
        }).encode("utf-8")
        req = urllib.request.Request(url, data=payload,
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout_s) as resp:
                body = json.loads(resp.read().decode("utf-8"))
        except Exception as exc:
            print(f"[reply-suggest:tg] Telegram 傳送例外: {exc}")
            ok = False
            continue
        if not body.get("ok"):
            print(f"[reply-suggest:tg] Telegram API 回覆失敗: {body.get('description') or body}")
            ok = False
    return ok
