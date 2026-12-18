"""expedia_query_booking.py - 查詢 EPC 民宿預訂 (一家或全部; 依 --date-type 決定查詢類型)。

資料來源: EPC 預訂頁背後的 GraphQL API
  POST https://api.expediapartnercentral.com/supply/experience/gateway/graphql?siteid=2056
  (reservationSearchV2), 經已登入的 EPC Chrome session 在頁面 context 內 fetch,
  比刮 UI 表格穩定。預設篩選 = 「預訂日期(reservationMade) = 今天」的新預訂。

用法:
  python expedia_query_booking.py --htid 21192239              # 一家, 今天
  python expedia_query_booking.py --all                        # 全部民宿 (從 MultiProperty 頁刮 htid)
  python expedia_query_booking.py --htid 21192239,35574540     # 多家 (逗號分隔)
  python expedia_query_booking.py --all --from 2026-12-01 --to 2026-12-31
  python expedia_query_booking.py --all --json out.json        # 輸出 JSON
  python expedia_query_booking.py --all --date-type checkIn   # 依入住日篩選

Python API (未來包 Web API 用):
  from expedia_query_booking import query_bookings
  results = query_bookings(["21192239"], "2026-12-18", "2026-12-18")
"""
import argparse
import datetime
import json
import sys

from playwright.sync_api import sync_playwright

from epc_common import (
    finish_session,
    open_epc_session,
    reuse_or_open_epc_page,
    setup_stdio,
)
from expedia_login import list_properties

BOOKINGS_PAGE = "https://apps.expediapartnercentral.com/lodging/bookings?htid={htid}"
GRAPHQL_URL = "https://api.expediapartnercentral.com/supply/experience/gateway/graphql?siteid=2056"

# 欄位取自 EPC 預訂頁實際送出的 reservationSearchV2 query (精簡版)。
QUERY_TEMPLATE = """query getReservationsBySearchCriteria {
  reservationSearchV2(input: {
    propertyId: {htid}, booked: true, externalBookingItemId: null,
    canceled: {canceled}, confirmationNumber: null, confirmed: true,
    startDate: "{date_from}", endDate: "{date_to}", dateType: "{date_type}",
    evc: false, expediaCollect: true, timezoneOffset: "{tz}",
    firstName: null, hotelCollect: true, isSpecialRequest: false,
    isVIPBooking: false, lastName: null, reconciled: false,
    readyToReconcile: false, returnBookingItemIDsOnly: false,
    searchParam: null, unconfirmed: true, searchForCancelWaiversOnly: false
  }) {
    reservationItems {
      reservationItemId
      reservationInfo {
        reservationTpid startDate endDate createDateTime pointOfSale
        reservationAttributes { bookingStatus stayStatus }
        product { unitName }
      }
      customer { id guestName }
      confirmationInfo { productConfirmationCode }
      totalAmounts {
        totalAmountForPartners { value currencyCode }
        propertyBookingTotal { value currencyCode }
      }
    }
    numOfCancelWaivers
  }
}"""

FETCH_JS = """async (args) => {
    const r = await fetch(args.url, {
        method: 'POST',
        headers: {'Content-Type': 'application/json', 'client-name': 'pc-reservations-web'},
        credentials: 'include',
        body: JSON.stringify({query: args.query, variables: {}}),
    });
    const t = await r.text();
    let json = null;
    try { json = JSON.parse(t); } catch (e) {}
    return {status: r.status, json: json, text: json ? null : t.slice(0, 300)};
}"""


def _local_tz_offset() -> str:
    """本機 UTC 偏移, e.g. +08:00 (EPC API 需要)。"""
    off = datetime.datetime.now().astimezone().utcoffset()
    total = int(off.total_seconds())
    sign = "+" if total >= 0 else "-"
    total = abs(total)
    return f"{sign}{total // 3600:02d}:{(total % 3600) // 60:02d}"


def _build_query(htid: str, date_from: str, date_to: str, date_type: str) -> str:
    return (QUERY_TEMPLATE
            .replace("{htid}", str(htid))
            .replace("{date_from}", date_from)
            .replace("{date_to}", date_to)
            .replace("{date_type}", date_type)
            .replace("{tz}", _local_tz_offset())
            .replace("{canceled}", "true" if date_type == "canceled" else "false"))


def _rows_from_response(res: dict, htid: str) -> list[dict]:
    if res.get("status") != 200 or not res.get("json"):
        raise RuntimeError(f"htid={htid}: GraphQL 回傳 {res.get('status')}: {res.get('text')}")
    data = res["json"]
    if data.get("errors"):
        raise RuntimeError(f"htid={htid}: GraphQL errors: {json.dumps(data['errors'], ensure_ascii=False)[:300]}")
    items = ((data.get("data") or {}).get("reservationSearchV2") or {}).get("reservationItems") or []
    rows = []
    for it in items:
        info = it.get("reservationInfo") or {}
        cust = it.get("customer") or {}
        conf = it.get("confirmationInfo") or {}
        totals = it.get("totalAmounts") or {}
        pbt = totals.get("propertyBookingTotal") or {}
        tpf = totals.get("totalAmountForPartners") or {}
        rows.append({
            "htid": htid,
            "confirmation_number": it.get("reservationItemId"),  # UI 的確認編號
            "booking_item_id": conf.get("productConfirmationCode") or "",  # UI 的預訂編號
            "guest": (cust.get("guestName") or "").strip(),
            "checkin": info.get("startDate"),
            "checkout": info.get("endDate"),
            "room": (info.get("product") or {}).get("unitName") or "",
            "booked_at": info.get("createDateTime"),
            "pos": info.get("pointOfSale") or "",
            "booking_status": (info.get("reservationAttributes") or {}).get("bookingStatus") or "",
            "amount": pbt.get("value") if pbt.get("value") is not None else tpf.get("value"),
            "currency": pbt.get("currencyCode") or tpf.get("currencyCode") or "",
        })
    return rows


def fetch_bookings(pg, htid: str, date_from: str, date_to: str,
                       date_type: str = "reservationMade") -> list[dict]:
    """在已登入的 EPC 頁面 context 內打 GraphQL, 回傳新預訂列陣。"""
    q = _build_query(htid, date_from, date_to, date_type)
    res = pg.evaluate(FETCH_JS, {"url": GRAPHQL_URL, "query": q})
    return _rows_from_response(res, htid)


def _fmt_amount(row: dict) -> str:
    if row.get("amount") in (None, ""):
        return ""
    try:
        return f"{float(row['amount']):,.2f} {row.get('currency') or ''}".strip()
    except (TypeError, ValueError):
        return str(row["amount"])


def format_report(results: list[dict], date_from: str, date_to: str, date_type: str) -> str:
    label = {"reservationMade": "預訂日期", "checkIn": "入住日期", "checkOut": "退房日期",
             "inhouse": "入住中", "canceled": "取消日期", "nextNReservations": "未來預訂"}.get(date_type, date_type)
    lines = [f"{label} {date_from} ~ {date_to} (dateType={date_type})"]
    total = 0
    for r in results:
        name = r.get("name") or ""
        head = f"=== htid {r['htid']}" + (f" ({name})" if name else "") + f" : {r['count']} 筆 ==="
        lines.append(head)
        total += r["count"]
        for b in r["bookings"]:
            booked = (b.get("booked_at") or "")[:16].replace("T", " ")
            lines.append(
                f"  - 確認#{b['confirmation_number']} | {b['guest']} | "
                f"{b['checkin']}~{b['checkout']} | {b['room']} | "
                f"{_fmt_amount(b)} | {b['pos']} | 預訂 {booked}"
                + (f" | 狀態 {b['booking_status']}" if b.get("booking_status") else "")
            )
    lines.append(f"合計: {total} 筆")
    return "\n".join(lines)


def query_bookings(htids: list[str], date_from: str, date_to: str, *,
                       date_type: str = "reservationMade", headless: bool = False,
                       wait_login_s: int = 600, verbose: bool = True) -> list[dict]:
    """查詢一家或多家民宿的新預訂。回傳 [{"htid","name","count","bookings":[...]}]。"""
    with sync_playwright() as p:
        browser, ctx, pg, opened = open_epc_session(p, headless=headless, wait_login_s=wait_login_s)
        # 民宿名稱對照 (best-effort; 刮不到不影響查詢)
        name_map: dict[str, str] = {}
        try:
            for it in list_properties(pg):
                name_map[it["htid"]] = it.get("name") or ""
        except Exception as e:
            if verbose:
                print(f"[props] 民宿清單刮取失敗 (不影响查詢): {e}", file=sys.stderr)
        # fetch 需要在 apps.expediapartnercentral.com 網域的頁面 context 內執行
        bp, b_opened = reuse_or_open_epc_page(ctx, BOOKINGS_PAGE.format(htid=htids[0]))
        results = []
        try:
            for htid in htids:
                rows = fetch_bookings(bp, htid, date_from, date_to, date_type)
                results.append({"htid": htid, "name": name_map.get(htid, ""),
                                "count": len(rows), "bookings": rows})
                if verbose:
                    print(f"[ok] htid={htid} ({name_map.get(htid, '?')}): {len(rows)} 筆", file=sys.stderr)
        finally:
            if b_opened:
                try:
                    bp.close()
                except Exception:
                    pass
            finish_session(browser, ctx, pg, opened)
    return results


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="查詢 EPC 民宿預訂 (一家或全部)")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--htid", help="民宿 htid; 多家以逗號分隔 (e.g. 21192239,35574540)")
    g.add_argument("--all", action="store_true", help="全部民宿 (從 MultiProperty 頁刮 htid 清單)")
    ap.add_argument("--from", dest="date_from", default=None, help="預訂日期起 (YYYY-MM-DD, 預設今天)")
    ap.add_argument("--to", dest="date_to", default=None, help="預訂日期迄 (預設今天)")
    ap.add_argument("--date-type", default="reservationMade",
                    choices=["reservationMade", "checkIn", "checkOut", "inhouse", "canceled", "nextNReservations"],
                    help="篩選日期類型: reservationMade=預訂日(預設) / checkIn=入住日 / checkOut=退房日 / inhouse=入住中 / canceled=取消日 / nextNReservations=未来N筆")
    ap.add_argument("--json", metavar="PATH", default=None, help="輸出 JSON 到檔案 (預設 stdout)")
    ap.add_argument("--wait-login", type=int, default=600, help="人工登入等候上限秒數")
    args = ap.parse_args(argv)

    today = datetime.date.today().strftime("%Y-%m-%d")
    date_from = args.date_from or today
    date_to = args.date_to or today

    if args.all:
        # 先開 session 刮全清單
        with sync_playwright() as p:
            browser, ctx, pg, opened = open_epc_session(p, wait_login_s=args.wait_login)
            try:
                props = list_properties(pg)
            finally:
                finish_session(browser, ctx, pg, opened)
        htids = [it["htid"] for it in props]
        if not htids:
            print("[error] MultiProperty 頁刮不到任何 htid, 請改用 --htid", file=sys.stderr)
            return 1
    else:
        htids = [h.strip() for h in args.htid.split(",") if h.strip()]
        if not htids:
            print("[error] --htid 解析結果為空", file=sys.stderr)
            return 1

    results = query_bookings(htids, date_from, date_to,
                                 date_type=args.date_type, wait_login_s=args.wait_login)

    if args.json:
        payload = {"queried_at": datetime.datetime.now().isoformat(timespec="seconds"),
                   "date_from": date_from, "date_to": date_to, "date_type": args.date_type,
                   "results": results}
        text = json.dumps(payload, ensure_ascii=False, indent=1)
        if args.json == "-":
            print(text)
        else:
            with open(args.json, "w", encoding="utf-8") as f:
                f.write(text)
            print(f"[json] 已寫入 {args.json}")
    else:
        print(format_report(results, date_from, date_to, args.date_type))
    return 0


if __name__ == "__main__":
    sys.exit(main())
