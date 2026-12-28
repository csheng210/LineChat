"""main.py - LineChatEventHandle 主程式(主迴圈)。

職責(與各 topic 的處理邏輯解耦):
  1) 依 handlers 註冊表建立所有 topic 處理程式, 並訂閱它們負責的所有 topic
  2) poll 到新訊息 -> 依 topic 分派給對應 handler 的 ingest(value, topic)
  3) 每輪結束     -> 請每個 handler flush_due()(自行判斷合併窗口)
  4) 收尾         -> 請每個 handler flush_all()

新增 topic 的處理只需在 handlers/__init__.py 註冊, 本檔不需改動。
"""
from __future__ import annotations

import signal
import sys
from datetime import datetime
from pathlib import Path

import config
import kafka_client
from handlers import build_handlers
from handlers.base import TopicHandler

# 讓 print 即時輸出(導向日誌檔時也逐行 flush)
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(line_buffering=True)  # type: ignore[reportAttributeAccessIssue]

# ---- 留檔: stdout/stderr 同時寫入 logs/event_handle.log(檔內每行加時間戳, console 原樣) ----
LOG_DIR = Path(__file__).resolve().parent / "logs"
LOG_FILE = LOG_DIR / "event_handle.log"


class _Tee:
    """console 原樣輸出; 檔案每行加時間戳。"""

    def __init__(self, console, path: Path) -> None:
        self._c = console
        self._f = open(path, "a", encoding="utf-8", buffering=1)
        self._buf = ""

    def write(self, s: str) -> int:
        try:
            self._c.write(s)
        except Exception:
            pass
        self._buf += s
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            ts = datetime.now().astimezone().isoformat(timespec="seconds")
            self._f.write(f"[{ts}] {line}\n")
        return len(s)

    def flush(self) -> None:
        for st in (self._c, self._f):
            try:
                st.flush()
            except Exception:
                pass

    def close(self) -> None:
        if self._buf:
            ts = datetime.now().astimezone().isoformat(timespec="seconds")
            self._f.write(f"[{ts}] {self._buf}\n")
            self._buf = ""
        try:
            self._f.close()
        except Exception:
            pass


LOG_DIR.mkdir(exist_ok=True)
_tee_out = _Tee(sys.stdout, LOG_FILE)
_tee_err = _Tee(sys.stderr, LOG_FILE)
sys.stdout = _tee_out
sys.stderr = _tee_err

_running = True


def main() -> int:
    producer = kafka_client.build_producer()
    handlers = build_handlers(producer)
    # topic -> handler(同一 handler 可對應多個 topic -> 這些 topic 合併成同一批)
    by_topic: dict[str, TopicHandler] = {}
    for h in handlers:
        for t in h.topics:
            by_topic[t] = h
    topics = list(by_topic)

    consumer = kafka_client.build_consumer(topics)
    config.reload_debug_flags()
    print(
        f"[debug] AI 自動回覆模式 sendOnlySpecialUser="
        f"{'ON' if config.debug_send_only_enabled() else 'OFF'}"
        f" (開關檔 {config.DEBUG_FLAGS_FILE}, 主迴圈每輪重載, 網頁可切換)"
    )
    print(
        f"[start] 訂閱 {topics} (group={config.KAFKA_GROUP_ID}) -> "
        f"poll {config.KAFKA_POLL_TIMEOUT_MS}ms -> 分派 {len(handlers)} 個 handler -> "
        f"發布 {config.TOPIC_OUT}"
    )

    def _stop(_sig, _frm):
        global _running
        _running = False
        print("[signal] 收到停止訊號, 準備收尾 ...")

    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)

    while _running:
        records = consumer.poll(timeout_ms=config.KAFKA_POLL_TIMEOUT_MS)
        config.reload_debug_flags()  # 重讀網頁開關(debug_send_only.json), mtime 未變時零成本
        for tp, msgs in records.items():
            handler = by_topic.get(tp.topic)
            if handler is None:
                continue
            for m in msgs:
                handler.ingest(m.value, tp.topic)
        for h in handlers:
            h.flush_due()

    # 收尾: 停止前請每個 handler 強制處理累積中未處理的訊息。
    for h in handlers:
        h.flush_all()
    try:
        consumer.close()
        producer.close()
    except Exception:
        pass
    print("[stop] 已結束。")
    _tee_out.close()
    _tee_err.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
