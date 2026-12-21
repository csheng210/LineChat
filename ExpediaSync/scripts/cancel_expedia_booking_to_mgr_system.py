# -*- coding: utf-8 -*-
"""cancel_expedia_booking_to_mgr_system.py - 把 EPC 取消訂單對接 mgr125 管理站。

輸入一則 events-epc-booking 的 cancellation 事件 (JSON), 流程:
  1) 用 mgr_query_room_state.fetch_free_rooms 逐夜查詢管理站空房狀況
     (checkin ~ checkout-1, 每晚一個 dtStart)。
  2) 「佔用判定」: 比對取消的日期與房間 —
     房型當夜被佔用數 = PdCount - NowPdCount; 大於 0 代表 mgr125 裡仍有訂單佔著。
  3) 預定期間內仍有房型被佔用 -> mgr_cancel_booking_in_mgr_system()
       (目前只打印「串接到系統取消處理」)
     預定期間內候選房型全部是空房 -> mgr_cancel_already_free_in_mgr_system()
       (目前只打印「在系統中,房間已經釋出」)

範圍比對 (同 insert_expedia_booking_to_mgr_system.py):
  - 民宿: 事件的 property 比對資料列的 CPName (比不到退回全部公司)。
  - 房型: 事件的 room 與 PDName 雙向子字串比對 (比不到退回該民宿全部房型)。
    --room-match 0 可關閉比對。

事件來源: expedia_booking_watcher.py 發布到 Kafka events-epc-booking 的內容, 例:
  {"event":"cancellation","htid":"21192239","property":"藍海天晴",
   "confirmation_number":"2625677105","guest":"建聖 陳",
   "checkin":"2027-02-17","checkout":"2027-02-19","room":"Standard Double Room", ...}

用法:
  python scripts/cancel_expedia_booking_to_mgr_system.py --event-file event.json
  type event.json | python scripts/cancel_expedia_booking_to_mgr_system.py
  python scripts/cancel_expedia_booking_to_mgr_system.py --event "{...}"
  --cpid 指定公司 (預設 auto); --room-match 0 關閉房型比對。

設定: 自動載入 ExpediaSync/.env (MGR_TOKEN 等, 同 mgr_query_room_state.py)。
"""
from __future__ import annotations

import argparse
import sys

import mgr_query_room_state as mqr
from insert_expedia_booking_to_mgr_system import (
    ROOM_MATCH_DEFAULT, load_event, _nights, _resolve_cpid, _scope_rows, _filter_date,
)


def _occupied_count(row: dict) -> int:
    """該房型當夜被佔用數 = 總數 - 目前可訂。"""
    return max(0, int(row.get("PdCount") or 0) - int(row.get("NowPdCount") or 0))


def check_cancel_state(ev: dict, cpid: str, pdtypeid: int, room_match: int) -> dict:
    """逐夜查空房 -> 取消日期/房間在 mgr125 的佔用狀態判定。"""
    checkin = str(ev.get("checkin") or "").strip()
    checkout = str(ev.get("checkout") or "").strip()
    if not checkin or not checkout:
        raise SystemExit("錯誤: 事件缺少 checkin/checkout 欄位。")
    token = mqr.DEFAULT_TOKEN
    dates = _nights(checkin, checkout)
    try:
        cpid, _rows0, scoped0 = _resolve_cpid(ev, cpid, pdtypeid, token, dates[0])
    except mqr.AuthError as exc:
        raise SystemExit(f"錯誤: MGR_TOKEN 無效/過期: {exc}")
    print(f"  公司: cpid={cpid}")
    nights = []
    for i, date in enumerate(dates):
        if i == 0:
            scoped = _filter_date(scoped0, date)
        else:
            try:
                rows = mqr.fetch_free_rooms(pdtypeid=pdtypeid, inner=1, cpid=cpid,
                                            dtstart=date, token=token)
            except mqr.AuthError as exc:
                raise SystemExit(f"錯誤: MGR_TOKEN 無效/過期: {exc}")
            except mqr.FreeRoomError as exc:
                raise SystemExit(f"錯誤: 查詢 {date} 空房失敗: {exc}")
            scoped = _scope_rows(_filter_date(rows, date), ev, room_match, cpid)
        occupied = sum(1 for r in scoped if _occupied_count(r) > 0)
        nights.append({"date": date, "rooms": len(scoped),
                       "occupied": occupied, "free": len(scoped) - occupied})
    any_occupied = any(n["occupied"] for n in nights)
    all_free = bool(nights) and all(n["rooms"] > 0 and n["occupied"] == 0 for n in nights)
    return {"cpid": cpid, "nights_detail": nights,
            "any_occupied": any_occupied, "all_free": all_free}


def _print_detail(ev: dict, state: dict) -> None:
    print(f"  確認號: {ev.get('confirmation_number', '?')} | 民宿: {ev.get('htid', '?')} {ev.get('property', '')}")
    print(f"  客人: {ev.get('guest', '')} | {ev.get('checkin')} ~ {ev.get('checkout')} | 房型: {ev.get('room', '')}")
    for n in state["nights_detail"]:
        print(f"  - {n['date']}: 候選房型 {n['rooms']} 種, 佔用中 {n['occupied']} 種, 空房 {n['free']} 種")
    if all(n["rooms"] == 0 for n in state["nights_detail"]):
        print("  注意: 比對不到任何候選房型, 仍以取消處理為準 (建議人工確認)。")


def mgr_cancel_booking_in_mgr_system(ev: dict, state: dict) -> None:
    """(預留) 接入系統取消; 目前只打印。"""
    print("串接到系統取消處理")
    _print_detail(ev, state)


def mgr_cancel_already_free_in_mgr_system(ev: dict, state: dict) -> None:
    """(預留) 房間已釋出; 目前只打印。"""
    print("在系統中,房間已經釋出")
    _print_detail(ev, state)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="EPC 取消訂單 -> 查 mgr125 佔用狀態 -> 取消處理或標記已釋出")
    src = p.add_mutually_exclusive_group()
    src.add_argument("--event", help="事件 JSON 字串")
    src.add_argument("--event-file", help="事件 JSON 檔路徑")
    p.add_argument("--cpid", default="auto", help="公司編號 (預設 auto: 依 property 自動比對)")
    p.add_argument("--pdtypeid", type=int, default=1, help="產品類別 (預設 1=住宿)")
    p.add_argument("--room-match", type=int, default=ROOM_MATCH_DEFAULT,
                   help="1=比對民宿/房型名稱(比不到退回全部); 0=不比對名稱 (預設 1)")
    args = p.parse_args(argv)

    ev = load_event(args)
    if str(ev.get("event") or "") and str(ev["event"]) != "cancellation":
        print(f"[警告] 事件類型為 {ev.get('event')}, 本腳本設計處理 cancellation, 仍繼續處理。")

    print(f"[1/2] 查詢 mgr125 空房 (cpid={args.cpid}, {ev.get('checkin')} ~ {ev.get('checkout')}) ...")
    state = check_cancel_state(ev, args.cpid, args.pdtypeid, args.room_match)
    if state["all_free"]:
        print("[2/2] 預定期間候選房型皆為空房 (mgr125 未見訂單佔用):")
        mgr_cancel_already_free_in_mgr_system(ev, state)
    else:
        print("[2/2] 預定期間仍有房型被佔用 (mgr125 尚未取消):")
        mgr_cancel_booking_in_mgr_system(ev, state)
    return 0


if __name__ == "__main__":
    sys.exit(main())
