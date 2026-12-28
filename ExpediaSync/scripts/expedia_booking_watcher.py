"""expedia_booking_watcher.py - EPC 預訂轮询 watcher: diff -> Kafka 事件.

每 N 分鐘輪詢各家民宿的 EPC 預訂 (GraphQL reservationSearchV2), 與 diff 狀態檔
(state/booking-watch-state.json) 比對, 發出事件:

  booking topic (events-epc-booking):
    - new_booking  : 新出現的確認編號 (status 非 cancelled)
    - cancellation : 已知預訂 status 變 cancelled (或首次見即已取消)

  運維 topic (events-epc-watch-status):
    - session_expired : EPC session 失效且 cookie 快照恢复失败 (需人工 MFA 重登)
    - watch_error     : 其他失敗 (GraphQL / Kafka / 未预期例外)

互斥/時序: 與 sync_rooms_from_mgr_to_expedia.py 共用 booking-watch.lock (lock 檔記
holder); 有發事件時在狀態檔記 last_published.ids, 供 sync 的前置 gate 確認
EPC->mgr (EventHandle expedia_handler) 完成後才跑 mgr->EPC 同步。

Session 容錯: 每次成功執行都会經 open_epc_session 把最新 cookie 存回快照
(state/epc-cookies.json), 加上定時使用, session 多半自动续命; 快照失效时
ensure_login 会尝试注入恢复; 真的卡在 MFA 才发 session_expired。

用法:
  python expedia_booking_watcher.py --once             # 单次执行 (排程用)
  python expedia_booking_watcher.py --once --dry-run   # 只印事件, 不發 Kafka, 不存狀態
  python expedia_booking_watcher.py --loop --interval 900  # 常駐模式 (備選)

設定 (ExpediaSync/.env):
  KAFKA_BROKERS=192.168.1.83:29092
  KAFKA_TOPIC_EPC_BOOKING=events-epc-booking
  KAFKA_TOPIC_EPC_WATCH_STATUS=events-epc-watch-status
  EPC_WATCH_HTIDS=21192239,21192356,35574540   # 空=全部 (刮 MultiProperty 頁)
  EPC_WATCH_WINDOW_DAYS=2

Exit codes: 0=ok / 1=錯誤 (Kafka 或其他, 狀態檔不更新, 下輪補) / 2=參數 / 3=session 過期
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import sys
import time
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
BASE = SCRIPTS_DIR.parent                      # LineChat/ExpediaSync
STATE_DIR = BASE / "state"
STATE_FILE = STATE_DIR / "booking-watch-state.json"
LOCK_FILE = STATE_DIR / "booking-watch.lock"
LOCK_STALE_MIN = 25                            # lock 超过此分钟数视为残留, 可接管

SOURCE = "epc-watcher"


# ---- .env 載入 (純 stdlib; 只補未設定的環境變數) ----
def _load_env_file() -> None:
    path = Path(os.environ.get("MGR_ENV_FILE", BASE / ".env"))
    if not path.is_file():
        return
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError:
        return
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.lower().startswith("export "):
            line = line[len("export "):].lstrip()
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if key and key not in os.environ:
            os.environ[key] = value


_load_env_file()

KAFKA_BROKERS = [b.strip() for b in os.environ.get("KAFKA_BROKERS", "192.168.1.83:29092").split(",") if b.strip()]
TOPIC_BOOKING = os.environ.get("KAFKA_TOPIC_EPC_BOOKING", "events-epc-booking")
TOPIC_STATUS = os.environ.get("KAFKA_TOPIC_EPC_WATCH_STATUS", "events-epc-watch-status")
WATCH_HTIDS = [h.strip() for h in os.environ.get("EPC_WATCH_HTIDS", "").split(",") if h.strip()]
WINDOW_DAYS = int(os.environ.get("EPC_WATCH_WINDOW_DAYS", "2"))


def _now() -> str:
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


LOG_FILE = BASE / "logs" / "epc-watch.log"


def _log(msg: str) -> None:
    line = f"[{_now()}] {msg}"
    print(line, file=sys.stderr)
    # pythonw 模式無主控台, 另外寫檔 (EPC_WATCH_LOG=0 可關閉)
    if (os.environ.get("EPC_WATCH_LOG", "1") or "1") != "0":
        try:
            LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
            with open(LOG_FILE, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass


# ---- lock ----
def _acquire_lock() -> bool:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    if LOCK_FILE.exists():
        age_min = (time.time() - LOCK_FILE.stat().st_mtime) / 60
        if age_min < LOCK_STALE_MIN:
            _log(f"lock 存在 ({age_min:.1f} 分前), 另一輪還在跑, 跳過")
            return False
        _log("lock 残留 (上輪可能崩潰), 接管")
    payload = {"pid": os.getpid(), "holder": SOURCE, "started_at": _now()}
    LOCK_FILE.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return True


def _release_lock() -> None:
    try:
        LOCK_FILE.unlink()
    except OSError:
        pass


# ---- 狀態檔 ----
def _load_state() -> dict:
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except (ValueError, OSError) as e:
            _log(f"狀態檔讀取失敗 ({e}), 視為空狀態")
    return {"seen": {}}


def _save_state(state: dict) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(STATE_FILE)


def _event_id(ev: dict) -> str:
    """事件唯一 id (與 EventHandle ack / sync gate 比對一致)。"""
    return f"{ev.get('htid', '')}:{ev.get('event', '')}:{ev.get('confirmation_number', '')}"


# ---- Kafka ----
def _build_producer():
    from kafka import KafkaProducer
    return KafkaProducer(
        bootstrap_servers=KAFKA_BROKERS,
        key_serializer=lambda s: s.encode("utf-8") if isinstance(s, str) else s,
        value_serializer=lambda v: json.dumps(v, ensure_ascii=False).encode("utf-8"),
        request_timeout_ms=30000,
        max_block_ms=30000,
    )


def _publish(producer, topic: str, key: str, event: dict, dry_run: bool) -> None:
    if dry_run:
        print(json.dumps({"topic": topic, "key": key, **event}, ensure_ascii=False))
        return
    producer.send(topic, key=key, value=event).get(timeout=30)


# ---- 核心 ----
def run_once(*, dry_run: bool = False, wait_login_s: int = 30) -> int:
    """回傳 exit code。事件先全收集再一次發 Kafka; Kafka 失敗則狀態檔不存 (下輪重發)。"""
    from playwright.sync_api import sync_playwright
    from epc_common import open_epc_session, finish_session, reuse_or_open_epc_page
    from expedia_login import list_properties
    from expedia_query_booking import fetch_bookings, BOOKINGS_PAGE

    htids = list(WATCH_HTIDS)
    name_map: dict[str, str] = {}
    state = _load_state()
    booking_events: list[tuple[str, dict]] = []   # (topic, event)
    producer = None if dry_run else _build_producer()

    today = datetime.date.today()
    date_from = (today - datetime.timedelta(days=WINDOW_DAYS)).strftime("%Y-%m-%d")
    date_to = today.strftime("%Y-%m-%d")

    with sync_playwright() as p:
        try:
            browser, ctx, pg, opened = open_epc_session(p, wait_login_s=wait_login_s)
        except RuntimeError as e:
            _log(f"session 失效: {e}")
            ev = {"event": "session_expired", "source": SOURCE, "detail": str(e)[:300], "detected_at": _now()}
            _publish(producer, TOPIC_STATUS, "session", ev, dry_run)
            return 3

        try:
            # 民宿名稱對照 (best-effort)
            try:
                for it in list_properties(pg):
                    name_map[it["htid"]] = it.get("name") or ""
            except Exception as e:
                _log(f"民宿清單刮取失敗 (不影響): {e}")
            if not htids:
                htids = list(name_map.keys())
            if not htids:
                raise RuntimeError("無 htid 可查 (EPC_WATCH_HTIDS 空且刮不到 MultiProperty 清單)")

            bp, b_opened = reuse_or_open_epc_page(ctx, BOOKINGS_PAGE.format(htid=htids[0]))
            try:
                for htid in htids:
                    rows_made = fetch_bookings(bp, htid, date_from, date_to, "reservationMade")
                    rows_canc = fetch_bookings(bp, htid, date_from, date_to, "canceled")
                    # 合并: 同确认编号以 canceled 清单为准 (窗口内已取消)
                    merged: dict[str, dict] = {}
                    for r in rows_made:
                        merged[r["confirmation_number"]] = r
                    for r in rows_canc:
                        merged.setdefault(r["confirmation_number"], r)
                        merged[r["confirmation_number"]]["booking_status"] = "cancelled"

                    seen = state["seen"].setdefault(htid, {})
                    for key, row in merged.items():
                        status = row.get("booking_status") or "confirmed"
                        prev = seen.get(key)
                        base = {
                            "source": SOURCE, "htid": htid, "property": name_map.get(htid, ""),
                            "confirmation_number": key, "booking_item_id": row.get("booking_item_id", ""),
                            "guest": row.get("guest", ""), "checkin": row.get("checkin", ""),
                            "checkout": row.get("checkout", ""), "room": row.get("room", ""),
                            "amount": row.get("amount"), "currency": row.get("currency", ""),
                            "pos": row.get("pos", ""), "booked_at": row.get("booked_at", ""),
                            "booking_status": status, "detected_at": _now(),
                            "window": {"from": date_from, "to": date_to},
                        }
                        if prev is None:
                            ev_name = "cancellation" if status == "cancelled" else "new_booking"
                            booking_events.append((TOPIC_BOOKING, {"event": ev_name, **base}))
                            _log(f"[{ev_name}] {htid} {name_map.get(htid,'')} #{key} {row.get('guest','')}")
                        elif status == "cancelled" and prev.get("status") != "cancelled":
                            booking_events.append((TOPIC_BOOKING, {"event": "cancellation", **base}))
                            _log(f"[cancellation] {htid} {name_map.get(htid,'')} #{key} {row.get('guest','')}")
                        seen[key] = {
                            "status": status,
                            "first_seen": prev["first_seen"] if prev else _now(),
                            "last_seen": _now(),
                        }
            finally:
                if b_opened:
                    try:
                        bp.close()
                    except Exception:
                        pass
            finish_session(browser, ctx, pg, opened)
        except Exception as e:
            _log(f"watch_error: {e}")
            ev = {"event": "watch_error", "source": SOURCE, "detail": str(e)[:500], "detected_at": _now()}
            try:
                _publish(producer, TOPIC_STATUS, "error", ev, dry_run)
            except Exception:
                pass
            return 1

    # 发 Kafka (全部成功才存状态档)
    try:
        for topic, ev in booking_events:
            _publish(producer, topic, ev.get("htid", ""), ev, dry_run)
        if producer is not None:
            producer.flush(timeout=30)
            producer.close(timeout=10)
    except Exception as e:
        _log(f"Kafka 发送失败 ({e}); 状态档不更新, 下轮重发")
        return 1

    if not dry_run:
        state["last_run"] = _now()
        state["htids"] = htids
        if booking_events:
            # 供 sync gate: 已發布、待 EventHandle 完成 EPC->mgr 的事件 id
            state["last_published"] = {"ts": _now(),
                                       "ids": [_event_id(ev) for _, ev in booking_events]}
        _save_state(state)
    _log(f"完成: {len(htids)} 家, {len(booking_events)} 個事件" + (" (dry-run)" if dry_run else ""))
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="EPC 預訂轮询 watcher: diff -> Kafka")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--once", action="store_true", help="单次执行 (预设)")
    g.add_argument("--loop", action="store_true", help="常驻模式")
    ap.add_argument("--interval", type=int, default=900, help="loop 模式间隔秒数 (预设 900)")
    ap.add_argument("--dry-run", action="store_true", help="只印事件, 不發 Kafka, 不存狀態")
    ap.add_argument("--wait-login", type=int, default=30, help="人工登入等候上限秒数")
    args = ap.parse_args(argv)

    if not _acquire_lock():
        return 0
    try:
        while True:
            code = run_once(dry_run=args.dry_run, wait_login_s=args.wait_login)
            if not args.loop:
                return code
            if code == 3:
                _log(f"session 過期, {args.interval}s 後重试")
            time.sleep(args.interval)
    finally:
        _release_lock()


if __name__ == "__main__":
    sys.exit(main())
