"""handlers/manager_notify.py - 管理者通知統一派送(固定順序: Telegram -> Gmail -> LINE)。

所有「必須通知管理者」的通知(回覆建議/人工處理/EPC 告警)都走 send_manager_alert():
Telegram 優先(各 part 各送一則); 失敗改 Gmail(全部 part 合一封 email, 主旨=subject);
再失敗改 LINE(line_sender 逐 part 送, rc=0 算成功)。補位通道只在前面通道失敗時接手;
回傳送達的通道名稱("telegram"/"email"/"line"), 全部失敗或未設定回 ""。
"""
from __future__ import annotations

import config
from handlers import email_notify, telegram_notify


def _tg_ready() -> bool:
    return bool(config.TELEGRAM_BOT_TOKEN and config.TELEGRAM_MANAGER_CHAT_ID)


def _email_ready() -> bool:
    return bool(config.SMTP_USER and config.SMTP_APP_PASSWORD and config.ALERT_EMAIL_RECIPIENT)


def _line_ready() -> bool:
    return bool(config.ALERT_LINE_RECIPIENT)


def any_channel_ready() -> bool:
    return _tg_ready() or _email_ready() or _line_ready()


def send_manager_alert(parts, *, subject: str, line_sender) -> str:
    """依 Telegram -> Gmail -> LINE 順序派送; 回傳送達通道名, 全部失敗/未設定回 ""。

    parts: 訊息分段(list[str]); Telegram/LINE 逐段各送一則, Gmail 合一封。
    line_sender(text) -> rc(0=成功), 由呼叫端 handler 的 _send_line 提供。
    註: 前段已部分送達但整體失敗時, 補位通道會收到完整內容(可能少量重複), 取好不取漏。
    """
    parts = [str(p) for p in parts if str(p or "").strip()]
    if _tg_ready():
        ok = True
        for p in parts:
            if not telegram_notify.telegram_send(
                    p, token=config.TELEGRAM_BOT_TOKEN,
                    chat_id=config.TELEGRAM_MANAGER_CHAT_ID,
                    timeout_s=config.TELEGRAM_TIMEOUT_S):
                ok = False
        if ok:
            return "telegram"
        print("[manager-notify] Telegram 失敗 -> Gmail 補位")
    if _email_ready():
        body = "\n\n".join(parts)
        if email_notify.email_send(
                body, subject=subject, user=config.SMTP_USER,
                password=config.SMTP_APP_PASSWORD, to=config.ALERT_EMAIL_RECIPIENT,
                host=config.SMTP_HOST, port=config.SMTP_PORT,
                timeout_s=config.SMTP_TIMEOUT_S):
            return "email"
        print("[manager-notify] Gmail 失敗 -> LINE 補位")
    if _line_ready():
        ok = True
        for p in parts:
            if line_sender(p) != 0:
                ok = False
        return "line" if ok else ""
    return ""
