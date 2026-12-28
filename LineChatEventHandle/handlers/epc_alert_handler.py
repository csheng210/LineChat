"""handlers/epc_alert_handler.py - EPC 告警處理程式。

訂閱兩個 topic(每則事件獨立處理, 無合併窗口):
  - events-epc-alert: insert 腳本/本服務發出的 manual_action_required 告警
    (kind: overbooking 超賣 / room_type_unmatched 房型比不到 / insert_failed 建單失敗 /
     delete_failed / script_timeout)。處理:
      1) 通知管理者(固定順序 Telegram -> Gmail -> LINE, LINE 走 send_line_app_message.py);
      2) 建 mgr125「待處理需求單」(mgr_demand_insert.py --no-rooms) 當人工工作清單,
         備註含 EPC 確認號, 可用 /demand/listkeyword?keyword=EPC{確認號} 搜到。
  - events-epc-watch-status: watcher 運維事件(session_expired / watch_error) -> 只 LINE 通知。

LINE 傳送(pywinauto UIA, 約數秒~数十秒)與建單都在背景執行緒, 避免阻塞主迴圈。
"""
from __future__ import annotations

import json
import os
import subprocess
import threading
from datetime import datetime

import config
from handlers import manager_notify
from handlers.base import TopicHandler

# kind -> 中文標籤(LINE 訊息/待處理單備註用)
KIND_LABEL = {
    "overbooking": "超賣, 無連續空房",
    "room_type_unmatched": "mgr 房型比對不到",
    "insert_failed": "mgr 建單失敗",
    "delete_failed": "mgr 取消/釋房失敗",
    "script_timeout": "處理腳本逾時",
}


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


def build_line_message(ev: dict, pending_slip: bool = False) -> str:
    """告警事件 -> LINE 訊息本文(純函數, 供測試)。精簡版: 只留關鍵資訊。"""
    kind = str(ev.get("event") or "?")
    if kind == "sync_report":
        # 房況同步報告(sync_rooms_from_mgr_to_expedia 完成/失敗): 文字由腳本組好, 直接透傳。
        return str(ev.get("text") or "[EPC 房況同步] (無報告文字)")
    if kind == "manual_action_required":
        sub = str(ev.get("kind") or "?")
        conf = str(ev.get("confirmation_number") or "").strip()
        lines = [
            f"[EPC 告警] {KIND_LABEL.get(sub, sub)}",
            f"{ev.get('property', '')} #{conf or '?'} {ev.get('guest', '')}".strip(),
            f"{ev.get('checkin', '')}~{ev.get('checkout', '')} {ev.get('room', '')}".strip(),
        ]
        detail = (ev.get("detail") or [""])[0]
        if detail:
            lines.append(f"原因: {detail}")
        if pending_slip and conf:
            lines.append(f"待處理單: EPC{conf}")
        return "\n".join(lines)
    # watch-status 類: session_expired / watch_error 等
    detail = str(ev.get("detail") or "")[:120]
    lines = [f"[EPC Watcher] {kind}"]
    if detail:
        lines.append(detail)
    return "\n".join(lines)


def pending_slip_argv(ev: dict) -> list[str] | None:
    """manual_action_required -> mgr_demand_insert.py argv(--no-rooms 待處理單)。

    事件缺 property(比不到公司)時回 None(只 LINE 通知, 不建單)。
    """
    prop = str(ev.get("property") or "").strip()
    if not prop:
        return None
    conf = str(ev.get("confirmation_number") or "").strip()
    guest = str(ev.get("guest") or "").strip() or (f"EPC待處理 {conf}" if conf else "EPC待處理")
    tel = f"EPC{conf}" if conf else "EPC0000000"
    sub = str(ev.get("kind") or "")
    memo = "EPC人工處理" + (f"({KIND_LABEL.get(sub, sub)})" if sub else "")
    if conf:
        memo += f" EPC確認號 {conf}"
    detail = " / ".join(str(x) for x in (ev.get("detail") or [])[:4])
    if detail:
        memo += f" | {detail}"
    return ["--property", prop, "--name", guest, "--tel", tel,
            "--source", "Expedia", "--memo", memo[:400], "--no-rooms"]


def send_line_message(text: str) -> int:
    """LINE desktop app 傳送(send_line_app_message.py; 含 vLLM 截圖驗證)。回傳 rc。

    共用: EpcAlertHandler(告警)與 ExpediaHandler(订单成功通知)都走这里;
    LINE 補位通道只在 Telegram/Gmail 都失敗時才被呼叫。
    """
    py, script = config.ALERT_LINE_PYTHON, config.ALERT_LINE_SCRIPT
    if not (os.path.exists(py) and os.path.exists(script)):
        print(f"[epc-alert] 找不到 LINE 通知腳本/venv, 跳過: {script}")
        return 1
    log_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "logs")
    os.makedirs(log_dir, exist_ok=True)
    shot = os.path.join(log_dir, f"epc_alert_{datetime.now():%Y%m%d_%H%M%S}.png")
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    print(f"[epc-alert] LINE 送出中 -> {config.ALERT_LINE_RECIPIENT} ...")
    try:
        r = subprocess.run([py, script, config.ALERT_LINE_RECIPIENT, text, "--out", shot],
                           capture_output=True, timeout=config.ALERT_LINE_TIMEOUT_S, env=env)
    except subprocess.TimeoutExpired:
        print(f"[epc-alert] LINE 送出逾時 ({config.ALERT_LINE_TIMEOUT_S}s)。")
        return 1
    for ln in (r.stdout or b"").decode("utf-8", "replace").splitlines():
        print(f"[epc-alert:line] {ln}")
    for ln in (r.stderr or b"").decode("utf-8", "replace").splitlines():
        print(f"[epc-alert:line:err] {ln}")
    print(f"[epc-alert] LINE 送出完成 rc={r.returncode} (截圖: {shot})")
    return r.returncode


class EpcAlertHandler(TopicHandler):
    """events-epc-alert / events-epc-watch-status: LINE 通知 + 待處理單。"""

    def ingest(self, value, topic: str) -> None:
        ev = _decode(value)
        if ev is None:
            print(f"[epc-alert] {datetime.now().astimezone().isoformat(timespec='seconds')} 收到無法解析的事件: {value!r}")
            return
        print(f"[epc-alert] 收到 {topic}: {json.dumps(ev, ensure_ascii=False)[:400]}")
        threading.Thread(target=self._process, args=(ev,), daemon=True,
                         name=f"epc-alert-{ev.get('event', '?')}").start()

    def flush_due(self) -> None:
        pass  # 無合併窗口

    def flush_all(self) -> None:
        pass  # 無累積狀態(背景執行緒自行收尾)

    def _process(self, ev: dict) -> None:
        slip = ev.get("event") == "manual_action_required" and config.ALERT_PENDING_SLIP
        text = build_line_message(ev, pending_slip=bool(slip))
        if manager_notify.any_channel_ready():
            print(f"[epc-alert] 管理者通知 (Telegram -> Gmail -> LINE):\n{text}")
            manager_notify.send_manager_alert(
                [text], subject=text.splitlines()[0] if text else "[EPC 告警]",
                line_sender=self._send_line)
        else:
            print("[epc-alert] Telegram/Gmail/LINE 都未設定, 跳過 EPC 管理者通知。")
        if ev.get("event") == "manual_action_required" and config.ALERT_PENDING_SLIP:
            self._create_pending_slip(ev)

    def _send_line(self, text: str) -> None:
        return send_line_message(text)

    def _create_pending_slip(self, ev: dict) -> None:
        """mgr125 待處理需求單(mgr_demand_insert.py --no-rooms)。"""
        argv = pending_slip_argv(ev)
        if argv is None:
            print("[epc-alert] 事件缺 property, 跳過建待處理單 (只 LINE 通知)。")
            return
        py, script = config.ALERT_MGR_PYTHON, config.ALERT_MGR_INSERT_SCRIPT
        if not (os.path.exists(py) and os.path.exists(script)):
            print(f"[epc-alert] 找不到建單腳本/venv, 跳過: {script}")
            return
        env = dict(os.environ, PYTHONIOENCODING="utf-8")
        print(f"[epc-alert] 建待處理單: {' '.join(argv)}")
        try:
            r = subprocess.run([py, script, *argv], capture_output=True, timeout=120, env=env,
                               cwd=os.path.dirname(script))
        except subprocess.TimeoutExpired:
            print("[epc-alert] 待處理單建單逾時 (120s)。")
            return
        for ln in (r.stdout or b"").decode("utf-8", "replace").splitlines():
            print(f"[epc-alert:slip] {ln}")
        for ln in (r.stderr or b"").decode("utf-8", "replace").splitlines():
            print(f"[epc-alert:slip:err] {ln}")
        print(f"[epc-alert] 待處理單建單完成 rc={r.returncode}")
