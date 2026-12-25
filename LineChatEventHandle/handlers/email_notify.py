"""handlers/email_notify.py - Gmail SMTP 傳送管理者通知(Gmail 補位通道)。

email_send() 用 smtplib + STARTTLS 登入寄送; 純網路呼叫, 不受 Windows session
鎖定影響。user/password/to 任一未設定回 False(呼叫端跳過或再往下補位)。
"""
from __future__ import annotations

import smtplib
from email.message import EmailMessage

DEFAULT_HOST = "smtp.gmail.com"
DEFAULT_PORT = 587


def email_send(body, *, subject, user="", password="", to="",
               host=DEFAULT_HOST, port=DEFAULT_PORT, timeout_s=20) -> bool:
    """寄一封 email; 未設定/例外回 False, 由呼叫端決定是否往下補位。"""
    user = str(user or "").strip()
    password = str(password or "").strip()
    to = str(to or "").strip()
    body = str(body or "").strip()
    if not user or not password or not to:
        print("[manager-notify:email] SMTP_USER/SMTP_APP_PASSWORD/ALERT_EMAIL_RECIPIENT "
              "未設定, 跳過 Gmail 傳送")
        return False
    if not body:
        return True
    msg = EmailMessage()
    msg["From"] = user
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(body)
    try:
        with smtplib.SMTP(host, port, timeout=timeout_s) as smtp:
            smtp.starttls()
            smtp.login(user, password)
            smtp.send_message(msg)
    except Exception as exc:
        print(f"[manager-notify:email] Gmail 傳送例外: {exc}")
        return False
    return True
