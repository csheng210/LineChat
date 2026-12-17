"""expedia_query_room_state.py - 查詢指定民宿 (htid) 某日期區間的房間狀況。

資料來源: EPC ratesAndAvail 頁面的 ratesAndAvailGetModel JSON API (逐月重送),
比刮 UI 網格穩定, 且可跨月查詢任意區間。

用法:
  python expedia_query_room_state.py --htid 21192239 --from 2026-12-20 --to 2026-12-26
  python expedia_query_room_state.py --htid 21192239 --from 2027-01-01 --to 2027-03-31 --json out.json
  python expedia_query_room_state.py --htid 21192239 --date 2026-12-20     # 單日

輸出:
  - 主控台矩陣: 每列一天, 每欄一個房型; ● 開房(後括號為可售間數), ○ 關房
  - JSON (--json 或預設 state/room-state-{htid}-{from}_{to}.json)

Python API (未來包 Web API 用):
  from expedia_query_room_state import query_room_state
  result = query_room_state("21192239", "2026-12-20", "2026-12-26")
"""
import argparse
import datetime
import json
import sys

from playwright.sync_api import sync_playwright

from epc_common import (
    STATE_DIR,
    finish_session,
    capture_base_body,
    fetch_month_model,
    month_chunks,
    open_epc_session,
    screenshot,
    setup_stdio,
)


def query_room_state(htid: str, start: str, end: str, headless: bool = False,
                     wait_login_s: int = 600, verbose: bool = True) -> dict:
    """查詢 htid 在 [start, end] (含) 的逐日房態。

    回傳:
      {
        "htid", "start", "end", "queried_at",
        "rooms": [
          {"roomTypeId", "roomName",
           "days": {"YYYY-MM-DD": {"open", "sellState", "inventoryAvailable", "sellRate"}}}
        ]
      }
    """
    d0 = datetime.date.fromisoformat(start)
    d1 = datetime.date.fromisoformat(end)
    if d0 > d1:
        raise ValueError(f"開始日期 {start} 晚於結束日期 {end}")
    wanted = set()
    cur = d0
    while cur <= d1:
        wanted.add(cur.isoformat())
        cur += datetime.timedelta(days=1)

    with sync_playwright() as p:
        browser, ctx, pg, opened = open_epc_session(p, headless=headless,
                                                    wait_login_s=wait_login_s)
        try:
            base_body = capture_base_body(pg, htid)

            # 房-價計畫對應 + 房型名稱
            rpbm = base_body.get("ratePlanBasicInfoMap") or {}
            plan_room = {pid: info.get("associatedRoomTypeId") for pid, info in rpbm.items()}
            names = {str(rt.get("roomTypeId")): (rt.get("name") or "").strip()
                     for rt in (base_body.get("roomAndRatePlanSummaryModel") or {}).get("roomTypeSummary", [])}

            rooms: dict[str, dict] = {}
            for seg_start, num_days in month_chunks(start, end):
                model = fetch_month_model(pg, htid, base_body, seg_start, num_days)
                if not model:
                    continue
                rri = model.get("ratesRestrictionsAndInventory") or {}
                room_map = rri.get("roomMap") or {}
                plan_map = rri.get("ratePlanMap") or {}

                # (roomId, date) -> 售價
                price_idx = {}
                for plan_id, plan in plan_map.items():
                    room_id = str(plan_room.get(int(plan_id), plan_room.get(plan_id, ""))
                                  if str(plan_id).isdigit() else plan_room.get(plan_id, ""))
                    for d, entries in ((plan or {}).get("rateAndRestrictionByDate") or {}).items():
                        for e in (entries or []):
                            rate = (e.get("rateInformation") or [{}])[0]
                            if rate.get("sellRate") is not None:
                                price_idx[(room_id, d)] = rate.get("sellRate")

                for room_id, room in room_map.items():
                    rid = str(room_id)
                    inv = (room or {}).get("inventoryDateMap") or {}
                    for d, info in inv.items():
                        if d not in wanted:
                            continue
                        im = (info or {}).get("inventoryInformationModel") or {}
                        sell = im.get("sellState")
                        avail = im.get("inventoryAvailable")
                        is_open = (sell == "FreeSell") and (avail or 0) > 0
                        entry = rooms.setdefault(rid, {
                            "roomTypeId": rid,
                            "roomName": names.get(rid, rid),
                            "days": {},
                        })
                        entry["days"][d] = {
                            "open": is_open,
                            "sellState": sell,
                            "inventoryAvailable": avail,
                            "sellRate": price_idx.get((rid, d)),
                        }
                if verbose:
                    print(f"[fetch] {seg_start} +{num_days}d -> 房型 {len(rooms)}")

            room_list = sorted(rooms.values(), key=lambda r: r["roomName"])
            for r in room_list:
                r["days"] = {d: r["days"][d] for d in sorted(r["days"])}
            return {
                "htid": str(htid),
                "start": start,
                "end": end,
                "queried_at": datetime.datetime.now().isoformat(timespec="seconds"),
                "rooms": room_list,
            }


        finally:
            finish_session(browser, ctx, pg, opened)

def print_matrix(result: dict) -> None:
    """主控台矩陣輸出: 列=日期, 欄=房型。"""
    rooms = result["rooms"]
    if not rooms:
        print("(區間內沒有資料)")
        return
    dates = sorted({d for r in rooms for d in r["days"]})
    # 欄寬: 房型名稱
    name_w = max(len(r["roomName"]) for r in rooms)
    name_w = max(name_w, 8)
    header = "日期        " + "".join(r["roomName"].ljust(name_w + 8) for r in rooms)
    print()
    print(header)
    print("-" * len(header))
    for d in dates:
        row = [d]
        for r in rooms:
            info = r["days"].get(d)
            if info is None:
                row.append("-".ljust(name_w + 8))
            elif info["open"]:
                n = info.get("inventoryAvailable")
                row.append((f"O({n})" if n is not None else "O").ljust(name_w + 8))
            else:
                mark = info.get("sellState") or "?"
                row.append((f"X({mark})").ljust(name_w + 8))
        print(" ".join(row))
    print()
    print("圖例: O(間數)=開房可售, X(sellState)=關房, -=無資料")
    # 摘要
    for r in rooms:
        opens = sum(1 for v in r["days"].values() if v["open"])
        print(f"  {r['roomName']}: 開房 {opens}/{len(r['days'])} 天")


def main() -> int:
    setup_stdio()
    ap = argparse.ArgumentParser(description="查詢 EPC 民宿逐日房間狀況")
    ap.add_argument("--htid", required=True, help="民宿 hotel id (EPC htid)")
    ap.add_argument("--from", dest="d_from", help="開始日期 YYYY-MM-DD (含)")
    ap.add_argument("--to", dest="d_to", help="結束日期 YYYY-MM-DD (含)")
    ap.add_argument("--date", help="單日查詢 (等同 --from --to 同一天)")
    ap.add_argument("--json", dest="json_out", help="JSON 輸出路徑 (預設 state/ 內)")
    ap.add_argument("--no-json", action="store_true", help="不寫 JSON 檔")
    ap.add_argument("--headless", action="store_true")
    ap.add_argument("--timeout", type=int, default=600, help="等待人工登入上限秒數")
    args = ap.parse_args()

    if args.date:
        start = end = args.date
    elif args.d_from and args.d_to:
        start, end = args.d_from, args.d_to
    else:
        ap.error("需要 --date, 或 --from 加 --to")

    try:
        datetime.date.fromisoformat(start)
        datetime.date.fromisoformat(end)
    except ValueError as e:
        print(f"[錯誤] 日期格式須為 YYYY-MM-DD: {e}")
        return 2
    if start > end:
        print("[錯誤] 開始日期晚於結束日期")
        return 2

    try:
        result = query_room_state(args.htid, start, end,
                                  headless=args.headless, wait_login_s=args.timeout)
    except RuntimeError as e:
        print(f"[失敗] {e}")
        return 1
    except Exception as e:
        print(f"[失敗] {e}")
        return 1

    print_matrix(result)

    if not args.no_json:
        out = args.json_out
        if not out:
            STATE_DIR.mkdir(parents=True, exist_ok=True)
            out = str(STATE_DIR / f"room-state-{args.htid}-{start}_{end}.json")
        with open(out, "w", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False, indent=1)
        print(f"[JSON] {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
