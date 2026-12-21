"""mgr_demand_insert.py - 在 mgr125 管理站建立「同業需求單」(含住房訂房)。

重現 /demand/listnew 的「同業需求單」新增流程 (端點皆由頁面 JS 反推驗證):
  1) GET  /demand/itemcreate?cpid={cpid}   建立需求單 (回 401 但會建立; DMID 從轉址取)
  2) GET  /demand/item/{dmid}              取 __RequestVerificationToken
  3) POST /demand/basicupdate              代表公司(CompanyID)/大人小孩嬰兒/狀態/備註
  4) POST /demand/contactupdate            訂位姓名(CUName)/連絡電話(Tel)
  5) POST /demand/roombookingsub           住房: {dmid, pds:[房型明細 JSON]}
     房曆資料改用 /mgr/freeproductquery (fetch_free_rooms) 取得, 並先做
     「同一間房連續夜晚皆可訂」檢查 (與 insert_expedia_booking_to_mgr_system 一致)。

驗證方式: Cookie `PenghuLookAccessToken=<JWT>` (MGR_TOKEN)。
  注意: /demand/* 的寫入流程須「同一個 session 完成建單+訂房+删除」;
  跨 session 會被判「你不是需求單的管理者」。itemcreate 回 401 屬server異常但
  記錄仍建立, 本腳本以轉址 URL 的 DMID 為準繼續。

用法:
  # 蓝海天晴, 2027-02-17 起兩夜, 指定房型 PDID=53, 1 間
  python scripts/mgr_demand_insert.py --property 藍海天晴 --date 2027-02-17 --nights 2 `
      --pdid 53 --qty 1 --name 王小明 --tel 0912345678

  # 逐夜指定不同房型: --rooms 2027-02-17:53:1 2027-02-18:54:2
  python scripts/mgr_demand_insert.py --cpid 2 --rooms 2027-02-17:53:1 --name 王小明 --tel 0912345678

  # 先用 freeproductquery 看有哪些房可訂
  python scripts/mgr_query_room_state.py --cpid 2 --dtstart 2027-02-17

  --source "Expedia" (預設) 寫入備註 "[同業訂購] Expedia"; --dry-run 只印計畫不送出。

  # 待處理需求單 (只建單+聯絡人, 不排住房; EPC 告警工作清單用)
  python scripts/mgr_demand_insert.py --property 藍海天晴 --name 王小明 --tel 0912345678 --no-rooms
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import re
import sys

import requests

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent))
import mgr_query_room_state as mqr  # noqa: E402

BASE = (mqr.DEFAULT_URL.split("/mgr/")[0] if mqr.DEFAULT_URL else "http://mgr125.u-penghu.tw").rstrip("/")
COOKIE_NAME = mqr.COOKIE_NAME
# 代表公司對照 (同業需求單的 cpid 下拉選單)
CPID_BY_NAME = {"遊澎湖": "0", "藍海風晴": "1", "藍海天晴": "2", "飛樂米": "105"}

# 同業訂購 (outerbuy) 編號對照: 來自 /demand/mainproductnew 頁 select[name=outerbuy];
# 寫入 pds 的 OuterBuy 欄位, 需求單「同業訂購」即以此顯示 (102=Expedia)。
OUTERBUY_BY_NAME = {"Booking": 100, "Agoda": 101, "Expedia": 102, "阿里巴巴": 103,
                    "Eztravel": 2117}
CR_USER_ID = "114"   # 陳建聖 (與頁面表單一致; 不同帳號時由伺服器覆寫)
CR_USER_NAME = "陳建聖"


class DemandError(RuntimeError):
    pass


def _token(text: str) -> str:
    m = re.search(r'name="__RequestVerificationToken"[^>]*value="([^"]+)"', text)
    return m.group(1) if m else ""


def _now() -> str:
    return _dt.datetime.now().strftime("%Y-%m-%d %H:%M")


def resolve_cpid(args) -> str:
    if args.cpid:
        return args.cpid
    if args.property:
        for name, cpid in CPID_BY_NAME.items():
            if args.property in name or name in args.property:
                return cpid
        raise SystemExit(f"錯誤: 民宿名稱 '{args.property}' 不在對照表 {list(CPID_BY_NAME)}; 請用 --cpid。")
    raise SystemExit("錯誤: 請指定 --property 或 --cpid。")


def parse_rooms(args) -> list[tuple[str, str, int]]:
    """回傳 [(date, pdid, qty), ...]: --rooms 或 --pdid+--date+--nights。"""
    if args.rooms:
        out = []
        for spec in args.rooms:
            parts = spec.split(":")
            if len(parts) == 2:
                out.append((parts[0], parts[1], 1))
            elif len(parts) == 3:
                out.append((parts[0], parts[1], int(parts[2])))
            else:
                raise SystemExit(f"錯誤: --rooms 格式 DATE:PDID[:QTY], 收到 '{spec}'。")
        return out
    if args.pdid and args.date:
        d0 = _dt.date.fromisoformat(args.date)
        return [( (d0 + _dt.timedelta(days=i)).isoformat(), str(args.pdid), args.qty )
                for i in range(args.nights)]
    raise SystemExit("錯誤: 請用 --rooms DATE:PDID[:QTY]... 或 --pdid + --date (+--nights)。")


def _fetch_by_date(tok: str, cpid: str, date: str) -> list[dict]:
    """取含 date 的房曆。freeproductquery 對特定 dtstart 偶發 500,
    此时把 dtstart 逐日前移重試 (每個視窗覆蓋 dtstart 起約 7 天, 最遠回退 6 天)。"""
    last: Exception | None = None
    for back in range(7):
        d0 = (_dt.date.fromisoformat(date) - _dt.timedelta(days=back)).isoformat()
        try:
            rows = mqr.fetch_free_rooms(pdtypeid=1, inner=1, cpid=cpid, dtstart=d0, token=tok)
        except mqr.FreeRoomError as exc:
            last = exc
            continue
        if any(str(r.get("Date", ""))[:10] == date for r in rows):
            return rows
        last = mqr.FreeRoomError(f"{d0} 視窗未含 {date}")
    raise DemandError(f"取 {date} 房曆失敗 (dtstart 回退 7 天皆無): {last}")


def build_pds(session: requests.Session, token: str, cpid: str,
               rooms: list[tuple[str, str, int]], outerbuy: int | None = None) -> list[dict]:
    """用 freeproductquery 房曆組 pds; 逐夜檢查同一間房可訂 (連續空房)。"""
    # 注意: fetch_free_rooms 一次回傳 dtstart 起約 7 天的資料,
    # 必須照 r["Date"] 逐日過濾, 否則 PDID 鍵會被其他日期覆蓋。
    tok = session.headers.get("Cookie", "").split("=", 1)[-1]
    by_date: dict[str, dict] = {}
    cache: dict[str, list[dict]] = {}
    for date in sorted({d for d, _, _ in rooms}):
        if date not in cache:
            for r in _fetch_by_date(tok, cpid, date):
                cache.setdefault(str(r.get("Date", ""))[:10], []).append(r)
        by_date[date] = {str(r.get("PDID")): r for r in cache.get(date, [])}
    # 連續空房檢查: 同一 PDID 每晚 NowPdCount >= qty
    per_room: dict[str, list] = {}
    for date, pdid, qty in rooms:
        per_room.setdefault(pdid, []).append((date, qty))
    pds = []
    for pdid, nights in per_room.items():
        for date, qty in nights:
            row = by_date.get(date, {}).get(pdid)
            if row is None:
                raise DemandError(f"{date} 查无 PDID={pdid} 的房型。")
            if int(row.get("NowPdCount") or 0) < qty:
                raise DemandError(f"{date} PDID={pdid} {row.get('PDName')} 可訂 {row.get('NowPdCount')} < 需求 {qty} (無連續空房)。")
        # 同一間房多夜 -> 每夜一筆 (JS 行為: 選取的每格各一筆)
        for date, qty in nights:
            row = by_date[date][pdid]
            pds.append({
                "BKID": 0, "BKDate": row["Date"], "CPID": row["CPID"], "CPName": row["CPName"],
                "PDID": row["PDID"], "PDName": row["PDName"], "DMID": 0,
                "Price": row["PriceSpecial"], "ReservPrice": row["PDReservPercent"], "State": 0,
                "ConfirmCount": qty, "QueueCount": 0, "PriceName": row["PriceName"],
                "IsNationalHoliday": row["IsNationalHoliday"], "IsWeekend": row["IsWeekend"],
                "PriceOrig": row["PriceOrig"], "PriceSpecial": row["PriceSpecial"], "PriceNet": row["PriceNet"],
                "PdCount": row["PdCount"], "ForYear": row["ForYear"], "ForCPID": row["ForCPID"],
                "DepPDID": row["DepPDID"], "ActionSTime": "", "ActionETime": "", "ExtendValue": "",
                "OuterBuy": int(outerbuy if outerbuy is not None else cpid),
                "ExtPDID": row["ExtPDID"], "BKState": 0, "BKDelete": 0,
            })
    return pds


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="mgr125 同業需求單建單 (含住房訂房)")
    p.add_argument("--property", help="民宿名稱 (藍海天晴/藍海風晴/飛樂米/遊澎湖)")
    p.add_argument("--cpid", help="公司編號 (直接指定, 優先於 --property)")
    p.add_argument("--date", help="開始日期 YYYY-MM-DD (配合 --pdid/--nights)")
    p.add_argument("--nights", type=int, default=1, help=" nights (預設 1)")
    p.add_argument("--pdid", help="房型 PDID")
    p.add_argument("--qty", type=int, default=1, help="每夜間數 (預設 1)")
    p.add_argument("--rooms", nargs="+", help="逐夜指定: DATE:PDID[:QTY] ...")
    p.add_argument("--name", required=True, help="訂位姓名 (CUName)")
    p.add_argument("--tel", required=True, help="連絡電話 (Tel)")
    p.add_argument("--adults", type=int, default=2)
    p.add_argument("--children", type=int, default=0)
    p.add_argument("--babies", type=int, default=0)
    p.add_argument("--source", default="Expedia", help="同業訂購來源 (寫入備註; 預設 Expedia)")
    p.add_argument("--outerbuy", type=int, default=None,
                   help="同業訂購編號 (預設依 --source 名稱查 OUTERBUY_BY_NAME, 如 Expedia=102)")
    p.add_argument("--memo", default="", help="額外備註")
    p.add_argument("--no-rooms", action="store_true",
                   help="只建需求單+聯絡人, 不排住房 (待處理/人工處理工作清單)")
    p.add_argument("--dry-run", action="store_true", help="只印計畫, 不建單")
    args = p.parse_args(argv)

    cpid = resolve_cpid(args)
    rooms = [] if args.no_rooms else parse_rooms(args)
    memo = f"[同業訂購] {args.source}" + (f" {args.memo}" if args.memo else "")
    outerbuy = args.outerbuy
    if outerbuy is None:
        outerbuy = OUTERBUY_BY_NAME.get(args.source)
        if outerbuy is None:
            outerbuy = int(cpid)
            print(f"[提示] --source '{args.source}' 不在 OUTERBUY_BY_NAME, 同業訂購改用 cpid={cpid}。")
    prop_name = next((n for n, c in CPID_BY_NAME.items() if c == cpid), cpid)

    print(f"[1/5] 需求單: 代表公司={prop_name} (cpid={cpid}) | {args.name} / {args.tel}")
    print(f"      住房: {', '.join(f'{d} PDID={p} x{q}' for d, p, q in rooms) or '無 (待處理單)'}")
    print(f"      大人{args.adults} 小孩{args.children} 嬰兒{args.babies} | 同業訂購: {args.source} (OuterBuy={outerbuy}) | 備註: {memo}")
    if args.dry_run:
        print("[dry-run] 不送出。")
        return 0

    session = requests.Session()
    session.headers.update({"User-Agent": mqr._UA, "Cookie": f"{COOKIE_NAME}={mqr.DEFAULT_TOKEN}"})

    # 2) 建單 (server 回 401 但仍建立; 以轉址 DMID 為準)
    r = session.get(f"{BASE}/demand/itemcreate?cpid={cpid}", timeout=mqr.DEFAULT_TIMEOUT)
    m = re.search(r"/demand/item/(\d+)", r.url)
    if not m:
        raise DemandError(f"itemcreate 未取得 DMID (status={r.status_code}, url={r.url})")
    dmid = m.group(1)
    print(f"[2/5] 需求單建立: DMID={dmid} ({BASE}/demand/item/{dmid})")

    try:
        # 3) token + basicupdate
        r = session.get(f"{BASE}/demand/item/{dmid}", timeout=mqr.DEFAULT_TIMEOUT)
        tok = _token(r.text)
        if not tok:
            raise DemandError(f"item 頁 ({r.status_code}) 取不到防偽權杖。")
        now = _now()
        r = session.post(f"{BASE}/demand/basicupdate", data={
            "__RequestVerificationToken": tok, "CompanyID": cpid, "State": "0", "DMID": dmid,
            "CRUserID": CR_USER_ID, "CRUserName": CR_USER_NAME, "CRDate": now,
            "UPTDate": now, "UPTUserID": CR_USER_ID,
            "ExpiredTime": "", "Adult": str(args.adults), "Child": str(args.children),
            "Baby": str(args.babies), "Memo": memo},
            timeout=mqr.DEFAULT_TIMEOUT, headers={"X-Requested-With": "XMLHttpRequest"})
        if "資料已更新" not in r.text:
            raise DemandError(f"basicupdate 失敗: {r.status_code} {r.text[:120]!r}")
        print("[3/5] 基本資料 (代表公司/人數/備註) 已更新。")

        # 4) contactupdate
        r = session.post(f"{BASE}/demand/contactupdate", data={
            "__RequestVerificationToken": tok, "CUNo": "0", "DMID": dmid, "DMContact": "1",
            "CUName": args.name, "Tel": args.tel, "CUID": "", "Birthday": "", "Tel2": "",
            "Fax": "", "Sex": "0", "Single": "0", "Email": "", "Memo": ""},
            timeout=mqr.DEFAULT_TIMEOUT, headers={"X-Requested-With": "XMLHttpRequest"})
        if "資料已更新" not in r.text:
            raise DemandError(f"contactupdate 失敗: {r.status_code} {r.text[:120]!r}")
        print(f"[4/5] 聯絡人: {args.name} / {args.tel} 已更新。")

        # 5) 住房訂房 (--no-rooms: 待處理單, 不排住房)
        if not rooms:
            print("[5/5] 住房訂房: 跳過 (--no-rooms, 待處理/人工處理工作清單)")
            print(f"完成: DMID={dmid} -> {BASE}/demand/item/{dmid}")
            return 0
        pds = build_pds(session, tok, cpid, rooms, outerbuy=outerbuy)
        r = session.post(f"{BASE}/demand/roombookingsub",
                         data={"dmid": dmid, "pds": json.dumps(pds, ensure_ascii=False)},
                         timeout=mqr.DEFAULT_TIMEOUT, headers={"X-Requested-With": "XMLHttpRequest"})
        try:
            body = r.json()
        except ValueError:
            body = {}
        if r.status_code != 200 or not (body.get("State") or 0) > 0:
            raise DemandError(f"roombookingsub 失敗: {r.status_code} {r.text[:200]!r}")
        names = ", ".join(sorted({x['PDName'] for x in pds}))
        nights = sorted({x['BKDate'][:10] for x in pds})
        print(f"[5/5] 住房訂房完成 (State={body['State']}): {names} | {nights[0]} ~ {nights[-1]} ({len(nights)} 夜)")
        print(f"完成: DMID={dmid} -> {BASE}/demand/item/{dmid}")
        return 0
    except DemandError as exc:
        # 中途失敗: 同 session  attempt 删除, 避免留半成品單
        print(f"[錯誤] {exc}", file=sys.stderr)
        r = session.get(f"{BASE}/demand/itemdelete/{dmid}", timeout=mqr.DEFAULT_TIMEOUT, allow_redirects=False)
        print(f"[補救] itemdelete/{dmid}: {r.status_code} {r.headers.get('Location')}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())