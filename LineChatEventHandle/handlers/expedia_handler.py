"""handlers/expedia_handler.py - events-epc-booking 的處理程式。

接收 ExpediaSync watcher (expedia_booking_watcher.py) 發布的 EPC 訂單事件:
  - new_booking: 新訂單
  - cancellation: 取消
目前只做「打印紀錄」(印到 console/log), 不做後續動作;
未來要接通知(Gmail/LINE)或入庫時, 在 _handle() 裡擴充即可。

無合併窗口: 每則事件獨立處理(ingest 印出, flush 為 no-op)。
"""
from __future__ import annotations

import json
from datetime import datetime

from handlers.base import TopicHandler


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
