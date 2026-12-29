"""handlers/expedia_handler.py - events-epc-booking 的處理程式。

接收 ExpediaSync watcher (expedia_booking_watcher.py) 發布的 EPC 訂單事件:
  - new_booking: 新訂單 -> 打印紀錄, 並自動呼叫 insert_expedia_booking_to_mgr_system.py
    接入 mgr125 (查連續空房 -> 建同業需求單; 輸出以 [epc-insert] 前綴印出)。
  - cancellation: 取消 -> 打印紀錄, 並自動呼叫 mgr_demand_delete_rooms.py
    在 mgr125 釋出對應需求單的房間 (輸出以 [epc-delete] 前綴印出)。

無合併窗口: 每則事件獨立處理(ingest 印出, flush 為 no-op)。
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
from handlers.epc_alert_handler import send_line_message

# new_booking -> insert_expedia_booking_to_mgr_system.py (ExpediaSync 的 venv/腳本)
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
INSERT_PY = os.path.join(_REPO_ROOT, "ExpediaSync", ".venv", "Scripts", "python.exe")
INSERT_SCRIPT = os.path.join(_REPO_ROOT, "ExpediaSync", "scripts", "insert_expedia_booking_to_mgr_system.py")
DELETE_SCRIPT = os.path.join(_REPO_ROOT, "ExpediaSync", "scripts", "mgr_demand_delete_rooms.py")

# EPC->mgr 處理結果 ack: sync_rooms_from_mgr_to_expedia.py 的前置 gate 用
ACK_FILE = os.path.join(_REPO_ROOT, "ExpediaSync", "state", "epc-booking-ack.json")
ACK_KEEP = 500

# 訂單通知歸檔目錄 (reports/epc-booking/, gitignored)
NOTIF_DIR = os.path.join(_REPO_ROOT, "ExpediaSync", "reports", "epc-booking")


def booking_event_id(ev: dict) -> str:
    """事件唯一 id (與 watcher _event_id / sync gate 演算法一致)。"""
    return f"{ev.get('htid', '')}:{ev.get('event', '')}:{ev.get('confirmation_number', '')}"


def _write_ack(ev: dict, result: str, detail: str = "") -> None:
    """寫 ack 檔: result = ok / failed / noop。best-effort, 失敗只印訊息。"""
    try:
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        data: dict = {"last_ack_ts": now, "acked": {}}
        if os.path.exists(ACK_FILE):
            try:
                with open(ACK_FILE, encoding="utf-8") as f:
                    loaded = json.load(f)
                if isinstance(loaded, dict):
                    data = loaded
            except Exception:  # noqa: BLE001
                pass
        acked = data.get("acked")
        if not isinstance(acked, dict):
            acked = {}
            data["acked"] = acked
        data["last_ack_ts"] = now
        acked[booking_event_id(ev)] = {"result": result, "ts": now, "detail": str(detail)[:200]}
        if len(acked) > ACK_KEEP:
            for k in sorted(acked, key=lambda x: acked[x].get("ts") or "")[: len(acked) - ACK_KEEP]:
                del acked[k]
        os.makedirs(os.path.dirname(ACK_FILE), exist_ok=True)
        tmp = ACK_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        os.replace(tmp, ACK_FILE)
        print(f"[epc-ack] {booking_event_id(ev)} -> {result}")
    except Exception as exc:  # noqa: BLE001
        print(f"[epc-ack] ack 寫入失敗 (不影響主流程): {exc}")


def _archive_notification(ev: dict, kind: str, text: str):
    """訂單通知存 reports/epc-booking/ (best-effort); 回傳存檔路徑或 None。"""
    try:
        os.makedirs(NOTIF_DIR, exist_ok=True)
        conf = str(ev.get("confirmation_number") or "").strip() or "x"
        _now = datetime.now()
        ts = _now.strftime("%Y%m%d_%H%M%S") + f"_{_now.microsecond // 1000:03d}"
        path = os.path.join(NOTIF_DIR, f"{ts}_{conf}_{kind}.txt")
        with open(path, "w", encoding="utf-8") as f:
            f.write(text + "\n\n--- event ---\n"
                    + json.dumps(ev, ensure_ascii=False, indent=1) + "\n")
        print(f"[epc-booking] 通知已存檔: {path}")
        return path
    except OSError as exc:
        print(f"[epc-booking] 通知存檔失敗 (不影響主流程): {exc}")
        return None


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


def booking_notify_text(ev: dict, kind: str) -> str:
    """订单接入/取消 成功 -> 管理者通知文字(純函數, 供測試)。

    kind: "insert"=新訂單已建 mgr125 需求單; "delete"=取消已釋出房間。
    """
    prop = str(ev.get("property") or "").strip()
    conf = str(ev.get("confirmation_number") or "?").strip()
    guest = str(ev.get("guest") or "").strip()
    checkin = str(ev.get("checkin") or "").strip()
    checkout = str(ev.get("checkout") or "").strip()
    room = str(ev.get("room") or "").strip()
    if kind == "delete":
        title, action = "[EPC 訂單取消]", "mgr125 房間已釋出"
    else:
        title, action = "[EPC 新訂單]", "mgr125 需求單已建立"
    lines = [f"{title} {prop} #{conf} {guest}".strip()]
    stay = f"{checkin}~{checkout}".strip("~")
    if stay or room:
        lines.append(f"{stay} {room}".strip())
    lines.append(action)
    return "\n".join(lines)


class ExpediaHandler(TopicHandler):
    """events-epc-booking: 目前只打印收到的訂單事件紀錄。"""

    def ingest(self, value, topic: str) -> None:
        ev = _decode(value)
        if ev is None:
            print(f"[epc-booking] {datetime.now().astimezone().isoformat(timespec='seconds')} 收到無法解析的事件: {value!r}")
            return
        self._handle(ev)

    def flush_due(self) -> None:
        pass  # 無合併窗口

    def flush_all(self) -> None:
        pass  # 無累積狀態

    def _handle(self, ev: dict) -> None:
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        kind = ev.get("event", "?")
        htid = ev.get("htid", "?")
        prop = ev.get("property", "")
        conf = ev.get("confirmation_number", "?")
        guest = ev.get("guest", "")
        checkin = ev.get("checkin", "")
        checkout = ev.get("checkout", "")
        room = ev.get("room", "")
        print(
            f"[epc-booking] {now} {kind} | {htid} {prop} | #{conf} {guest} | "
            f"{checkin}~{checkout} | {room}"
        )
        if kind == "new_booking":
            self._insert_to_mgr(ev)
        elif kind == "cancellation":
            self._delete_rooms_in_mgr(ev)
        else:
            _write_ack(ev, "noop", f"未知事件 kind={kind}")

    def _insert_to_mgr(self, ev: dict) -> None:
        """new_booking -> 呼叫 insert_expedia_booking_to_mgr_system.py 建 mgr125 需求單。"""
        self._run_script(INSERT_SCRIPT, ev, "[epc-insert]", "insert", 300)

    def _delete_rooms_in_mgr(self, ev: dict) -> None:
        """cancellation -> 呼叫 mgr_demand_delete_rooms.py 釋出需求單房間。"""
        self._run_script(DELETE_SCRIPT, ev, "[epc-delete]", "delete", 120)

    def _emit_alert(self, ev: dict, kind: str, detail: list[str]) -> None:
        """腳本失敗/逾時 -> 發 manual_action_required 告警到 events-epc-alert
        (EpcAlertHandler 消費 -> LINE 通知 + 待處理單)。best-effort, 失敗只警告。"""
        payload = {
            "event": "manual_action_required",
            "source": "expedia_handler",
            "kind": kind,  # insert_failed / delete_failed / script_timeout
            "htid": str(ev.get("htid") or ""),
            "property": str(ev.get("property") or ""),
            "confirmation_number": str(ev.get("confirmation_number") or ""),
            "guest": str(ev.get("guest") or ""),
            "checkin": str(ev.get("checkin") or ""),
            "checkout": str(ev.get("checkout") or ""),
            "room": str(ev.get("room") or ""),
            "detail": list(detail),
            "detected_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        }
        try:
            self.producer.send(
                config.TOPIC_EPC_ALERT,
                key=(payload["confirmation_number"] or "alert").encode("utf-8"),
                value=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            ).get(timeout=15)
            print(f"[epc-alert] 已發 {config.TOPIC_EPC_ALERT} kind={kind}")
        except Exception as exc:
            print(f"[epc-alert] 告警發送失敗 (不影響主流程): {exc}")

    def _run_script(self, script: str, ev: dict, prefix: str, label: str, timeout: int) -> None:
        if not (os.path.exists(INSERT_PY) and os.path.exists(script)):
            print(f"{prefix} 找不到 {label} 腳本/venv, 跳過: {script}")
            _write_ack(ev, "failed", f"{label} 腳本/venv 找不到")
            return
        conf = ev.get("confirmation_number", "?")
        print(f"{prefix} #{conf} 開始 {label} 處理 ...")
        env = dict(os.environ, PYTHONIOENCODING="utf-8")
        payload = json.dumps(ev, ensure_ascii=False)
        try:
            r = subprocess.run([INSERT_PY, script], input=payload.encode("utf-8"),
                               capture_output=True, timeout=timeout, env=env,
                               cwd=os.path.dirname(script))
        except subprocess.TimeoutExpired:
            print(f"{prefix} #{conf} {label} 腳本逾時 ({timeout}s)。")
            self._emit_alert(ev, "script_timeout", [f"{label} 腳本逾時 ({timeout}s)"])
            _write_ack(ev, "failed", f"{label} 腳本逾時 ({timeout}s)")
            return
        for ln in (r.stdout or b"").decode("utf-8", "replace").splitlines():
            print(f"{prefix} {ln}")
        for ln in (r.stderr or b"").decode("utf-8", "replace").splitlines():
            print(f"{prefix}:err {ln}")
        print(f"{prefix} #{conf} 完成 rc={r.returncode}")
        if r.returncode != 0:
            self._emit_alert(ev, f"{label}_failed", [f"{label} 腳本 rc={r.returncode}"])
            _write_ack(ev, "failed", f"{label} rc={r.returncode}")
        else:
            _write_ack(ev, "ok")
            self._notify_success(ev, "delete" if label == "delete" else "insert")

    def _notify_success(self, ev: dict, kind: str) -> None:
        """接入/取消 成功 -> 背景執行緒發管理者通知(Telegram -> Gmail -> LINE)。

        best-effort: 通道未設定/發送失敗只印訊息, 不影響主流程。
        """
        text = booking_notify_text(ev, kind)
        _archive_notification(ev, kind, text)  # 本機歸檔 (與通知通道獨立)
        if not manager_notify.any_channel_ready():
            print("[epc-booking] Telegram/Gmail/LINE 都未設定, 跳過成功通知。")
            return

        def _send() -> None:
            try:
                channel = manager_notify.send_manager_alert(
                    [text], subject=text.splitlines()[0] if text else "[EPC 订单]",
                    line_sender=send_line_message)
                print(f"[epc-booking] 成功通知已送 (通道: {channel or '無'})")
            except Exception as exc:  # noqa: BLE001
                print(f"[epc-booking] 成功通知發送失敗: {exc}")

        threading.Thread(target=_send, daemon=True,
                         name=f"epc-booking-notify-{kind}").start()
