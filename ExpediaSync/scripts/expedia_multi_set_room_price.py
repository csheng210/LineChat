# -*- coding: utf-8 -*-
"""expedia_multi_set_room_price.py - 大量更新房價和限制: 批次設定指定星期幾的房價。

操作來源: EPC「大量更新房價和限制」頁 (bulkRates.html) 背後的 API:
    POST /lodging/roomsandrates/properties/{htid}/room-types/rates-and-restrictions?htid={htid}
    {"startDate","endDate","blackoutDates":[],
     "ratePlanIds":[int],
     "roomTypeRatePlanNameDetails":[{"roomTypeName","roomTypeId","ratePlanName","ratePlanCode":null,"ratePlanId"}],
     "ratesAndRestrictionsDetails":[{"rates":[{"amount":"1588"}],"daysOfWeek":["Sun"]}]}
實測語意: 房價套用到 ratePlanIds 列出的所有房價計畫; daysOfWeek 决定套用到哪些星期幾;
          空欄位(未列出的星期幾/計畫)= 無變更。

輸入:
  1. htid (民宿 id)
  2. roomIds 陣列 (房型 id); -1 或空陣列 -> 該民宿全部房型
  3. 開始/結束日期 (含)
  4. daysOfWeek 星期幾 (1~7, 7=星期日), 可多選
  5. price 房間要設定的價格 (TWD)

用法:
  python expedia_multi_set_room_price.py --htid 35574540 --rooms -1 ^
      --from 2027-01-10 --to 2027-01-12 --dows 1,3,7 --price 1588
  python expedia_multi_set_room_price.py --htid 21192239 --rooms "[218147830]" ^
      --from 2027-02-01 --to 2027-02-28 --dows 6,7 --price 2500 --dry-run
  python expedia_multi_set_room_price.py ... --yes    # 免確認

Python API (未來包 Web API):
  from expedia_multi_set_room_price import multi_set_room_price
  result = multi_set_room_price("35574540", [-1], "2027-01-10", "2027-01-12",
                                [7, 1, 2], 1588, dry_run=True)
"""
import argparse
import datetime
import json
import sys

from playwright.sync_api import sync_playwright

from epc_common import (
    RATES_AVAIL_URL,
    finish_session,
    capture_base_body,
    month_chunks,
    open_epc_session,
    screenshot,
    setup_stdio,
)

RATES_API = ("https://apps.expediapartnercentral.com/lodging/roomsandrates/"
             "properties/{htid}/room-types/rates-and-restrictions?htid={htid}")
MODEL_API = "https://apps.expediapartnercentral.com/lodging/roomsandrates/ratesAndAvailGetModel-React.json?htid={htid}"

# 使用者星期幾 (1~6=一~六, 7=日) -> EPC daysOfWeek
DOW_MAP = {1: "Mon", 2: "Tue", 3: "Wed", 4: "Thu", 5: "Fri", 6: "Sat", 7: "Sun"}

FETCH_JS = """async (args) => {
    const r = await fetch(args.url, {method:'POST', headers:{'Content-Type':'application/json'}, body: args.body});
    let text = '';
    try { text = (await r.text()).slice(0, 800); } catch (e) { text = ''; }
    return {status: r.status, text};
}"""

MODEL_JS = """async (args) => {
    const r = await fetch(args.url, {method:'POST', headers:{'Content-Type':'application/json'}, body: args.body});
    if (r.status !== 200) return {status: r.status, json: null};
    return {status: 200, json: await r.json()};
}"""


def _price_str(price) -> str:
    """價格 -> API amount 字串; 整數值去掉小數多餘的 .0。"""
    if isinstance(price, str):
        s = price.strip()
        float(s)  # 驗證
        return s
    f = float(price)
    if f <= 0:
        raise ValueError(f"price 須為大於 0 的數字: {price}")
    return str(int(f)) if f == int(f) else f"{f:.2f}"


def _catalog(pg, htid: str):
    """開 ratesAndAvail 頁攔 base body; 回傳 (rooms, plans, base)。

    rooms: {roomTypeId(str): name};  plans: [{planId(int), roomId(str), name}]
    """
    pg.goto(RATES_AVAIL_URL.format(htid=htid), wait_until="domcontentloaded", timeout=90_000)
    base = capture_base_body(pg, htid)
    rooms = {str(rt.get("roomTypeId")): (rt.get("name") or "").strip()
             for rt in (base.get("roomAndRatePlanSummaryModel") or {}).get("roomTypeSummary", [])}
    plans = []
    for pid, info in (base.get("ratePlanBasicInfoMap") or {}).items():
        plans.append({"planId": int(pid),
                      "roomId": str(info.get("associatedRoomTypeId") or ""),
                      "name": (info.get("ratePlanName") or "").strip()})
    return rooms, plans, base


def _select_plans(rooms: dict, plans: list, room_ids) -> list:
    """依 roomIds 挑房价計畫; room_ids 含 -1/None/空 -> 全部。"""
    if room_ids is None:
        room_ids = [-1]
    if isinstance(room_ids, (int, str)):
        room_ids = [room_ids]
    room_ids = [-1 if r in (-1, "-1", None, "") else int(r) for r in room_ids]
    if -1 in room_ids:
        targets = list(rooms.keys())
    else:
        targets = []
        for r in room_ids:
            if str(r) not in rooms:
                raise ValueError(f"htid 查无 roomId={r}; 可用: {sorted(rooms)}")
            targets.append(str(r))
    selected = [p for p in plans if p["roomId"] in targets]
    if not selected:
        raise ValueError(f"htid 房型 {targets} 沒有房價計畫")
    return selected


def _dows_in_range(start: str, end: str) -> set:
    """區間內實際出現的星期幾 (1~7)。"""
    d0 = datetime.date.fromisoformat(start)
    d1 = datetime.date.fromisoformat(end)
    out = set()
    cur = d0
    while cur <= d1:
        out.add(7 if cur.weekday() == 6 else cur.weekday() + 1)  # Mon=1..Sun=7
        cur += datetime.timedelta(days=1)
    return out


def _build_payload(selected: list, dows: list, price: str, start: str, end: str) -> dict:
    rooms_name = {}
    details = []
    for p in selected:
        details.append({"roomTypeName": p.get("roomName", ""),
                        "roomTypeId": int(p["roomId"]),
                        "ratePlanName": p["name"],
                        "ratePlanCode": None,
                        "ratePlanId": p["planId"]})
    return {
        "startDate": start,
        "endDate": end,
        "blackoutDates": [],
        "ratePlanIds": [p["planId"] for p in selected],
        "roomTypeRatePlanNameDetails": details,
        "ratesAndRestrictionsDetails": [
            {"rates": [{"amount": price}], "daysOfWeek": [DOW_MAP[d]]} for d in dows
        ],
    }


def _read_rates(pg, htid: str, base: dict, start: str, end: str) -> dict:
    """{(planId(str), date): sellRate} 涵蓋整個區間 (逐月讀取, 避免單次天數過多)。"""
    out = {}
    for seg_start, num_days in month_chunks(start, end):
        body = dict(base)
        body["startDate"] = seg_start
        body["numberOfDays"] = num_days
        resp = pg.evaluate(MODEL_JS, {"url": MODEL_API.format(htid=htid),
                                      "body": json.dumps(body)})
        if resp.get("status") != 200 or not resp.get("json"):
            print(f"[warn] 讀回 model {seg_start}+{num_days}d HTTP {resp.get('status')}")
            continue
        plan_map = ((resp["json"].get("ratesRestrictionsAndInventory") or {}).get("ratePlanMap")) or {}
        for pid, plan in plan_map.items():
            for d, entries in ((plan or {}).get("rateAndRestrictionByDate") or {}).items():
                if isinstance(entries, list):
                    for e in entries:
                        ri = (e.get("rateInformation") or [{}])
                        out[(str(pid), d)] = (ri[0] or {}).get("sellRate")
    return out


def multi_set_room_price(htid: str, room_ids, start: str, end: str,
                         days_of_week, price, dry_run: bool = False,
                         headless: bool = False, wait_login_s: int = 600,
                         verbose: bool = True) -> dict:
    """批次設定房價; 回傳 {"htid","start","end","results":...}。

    room_ids: 房型 id 陣列 (-1/None/[] = 全部房型)
    days_of_week: [1..7], 7=星期日
    price: 價格 (TWD)
    """
    d0 = datetime.date.fromisoformat(start)
    d1 = datetime.date.fromisoformat(end)
    if d0 > d1:
        raise ValueError(f"開始日期 {start} 晚於結束日期 {end}")
    if not days_of_week:
        raise ValueError("days_of_week 不可為空")
    dows = sorted({int(d) for d in days_of_week})
    for d in dows:
        if d not in DOW_MAP:
            raise ValueError(f"days_of_week 須為 1~7 (7=星期日): {d}")
    amount = _price_str(price)

    in_range = _dows_in_range(start, end)
    skipped = [d for d in dows if d not in in_range]
    eff_dows = [d for d in dows if d in in_range]
    if not eff_dows:
        raise ValueError(f"所選星期幾 {dows} 都不在 {start}~{end} 區間內")

    out = {"htid": str(htid), "start": start, "end": end,
           "daysOfWeek": eff_dows, "price": amount,
           "queried_at": datetime.datetime.now().isoformat(timespec="seconds"),
           "result": None}
    if skipped and verbose:
        print(f"[warn] 星期幾 {skipped} 不在區間內, 已忽略")

    with sync_playwright() as p:
        browser, ctx, pg, opened = open_epc_session(p, headless=headless,
                                                    wait_login_s=wait_login_s)
        try:
            rooms, plans, base = _catalog(pg, htid)
            selected = _select_plans(rooms, plans, room_ids)
            for s in selected:
                s["roomName"] = rooms.get(s["roomId"], "")
            payload = _build_payload(selected, eff_dows, amount, start, end)
            out["plans"] = [{"planId": s["planId"], "roomId": s["roomId"],
                             "roomName": s["roomName"], "ratePlanName": s["name"]}
                            for s in selected]
            if verbose:
                print(f"\n[htid={htid}] {len(selected)} 個房價計畫 x 星期幾 {eff_dows} -> 每個 {amount} TWD")
            rec = {"payload": payload, "submitted": False, "response": None, "verify": []}
            out["result"] = rec
            if dry_run:
                rec["response"] = "dry-run"
                if verbose:
                    print("[dry-run] payload:", json.dumps(payload, ensure_ascii=False)[:600])
            else:
                resp = pg.evaluate(FETCH_JS, {"url": RATES_API.format(htid=htid),
                                              "body": json.dumps(payload)})
                rec["submitted"] = True
                rec["response"] = {"status": resp["status"], "text": resp["text"]}
                if verbose:
                    print(f"[htid={htid}] POST -> {resp['status']} {resp['text'][:200]}")
                if resp["status"] != 200:
                    screenshot(pg, f"set-price-fail-{htid}")
                else:
                    ok_json = False
                    try:
                        j = json.loads(resp["text"])
                        ok_json = bool(j.get("successful")) and (j.get("updateInformation") or {}).get("changeState") == "CHANGES_SUCCESSFUL"
                    except Exception:
                        pass
                    if not ok_json:
                        print("[warn] 回應非 CHANGES_SUCCESSFUL, 請檢查 response")
                    # 驗證: 重讀 model 比對價格
                    cur = _read_rates(pg, htid, base, start, end)
                    cur_d = d0
                    dates = []
                    while cur_d <= d1:
                        dates.append(cur_d.isoformat())
                        cur_d += datetime.timedelta(days=1)
                    dow_set = set(eff_dows)
                    for s in selected:
                        pid = str(s["planId"])
                        for d in dates:
                            dd = datetime.date.fromisoformat(d)
                            dw = 7 if dd.weekday() == 6 else dd.weekday() + 1
                            if dw not in dow_set:
                                continue
                            got = cur.get((pid, d))
                            rec["verify"].append({"planId": s["planId"], "roomId": s["roomId"],
                                                  "date": d, "dow": dw,
                                                  "expect": amount, "got": got,
                                                  "ok": str(got) == amount if got is not None else False})
                    bad = [v for v in rec["verify"] if not v["ok"]]
                    if verbose:
                        print(f"[htid={htid}] verify: {len(rec['verify']) - len(bad)}/{len(rec['verify'])} ok"
                              + (f" | 不符: {bad[:5]}" if bad else ""))
        finally:
            finish_session(browser, ctx, pg, opened)

    return out


def _print_summary(result: dict) -> None:
    rec = result.get("result") or {}
    n_plans = len(result.get("plans") or [])
    verify = rec.get("verify") or []
    bad = [v for v in verify if not v["ok"]]
    print(f"\n=== 摘要 htid={result['htid']} {result['start']} ~ {result['end']} ===")
    print(f"  房價計畫 {n_plans} 個 | 星期幾 {result['daysOfWeek']} | 價格 {result['price']} TWD"
          f" | submitted={rec.get('submitted')} | verify ok {len(verify) - len(bad)}/{len(verify)}")


def _parse_rooms(raw: str):
    raw = (raw or "").strip()
    if raw in ("", "-1"):
        return [-1]
    if raw.startswith("["):
        return json.loads(raw)
    return [int(x) for x in raw.replace("，", ",").split(",") if x.strip()]


def _parse_dows(raw: str):
    return [int(x) for x in raw.replace("，", ",").split(",") if x.strip()]


def main() -> int:
    setup_stdio()
    ap = argparse.ArgumentParser(description="EPC 大量更新房價和限制 (指定星期幾批次設定房價)")
    ap.add_argument("--htid", required=True, help="民宿 id")
    ap.add_argument("--rooms", default="-1", help="房型 id 陣列 JSON 或逗號分隔; -1=全部")
    ap.add_argument("--from", dest="d_from", required=True, help="開始日期 YYYY-MM-DD (含)")
    ap.add_argument("--to", dest="d_to", required=True, help="結束日期 YYYY-MM-DD (含)")
    ap.add_argument("--dows", required=True, help="星期幾 1~7 (7=星期日), 逗號分隔可多選, 如 1,6,7")
    ap.add_argument("--price", required=True, help="房價 (TWD)")
    ap.add_argument("--dry-run", action="store_true", help="只印 payload 不送出")
    ap.add_argument("--yes", action="store_true", help="跳过確認提示")
    ap.add_argument("--headless", action="store_true")
    ap.add_argument("--timeout", type=int, default=600, help="等待人工登入上限秒數")
    args = ap.parse_args()

    try:
        room_ids = _parse_rooms(args.rooms)
        dows = _parse_dows(args.dows)
        datetime.date.fromisoformat(args.d_from)
        datetime.date.fromisoformat(args.d_to)
    except (ValueError, json.JSONDecodeError) as e:
        print(f"[錯誤] 參數解析失敗: {e}")
        return 2

    if not args.dry_run and not args.yes:
        print(f"htid={args.htid} rooms={args.rooms} {args.d_from}~{args.d_to} "
              f"dows={dows} price={args.price}")
        ans = input(">> 確認送出? (y/N) ").strip().lower()
        if ans not in ("y", "yes"):
            print("[取消]")
            return 0

    try:
        result = multi_set_room_price(args.htid, room_ids, args.d_from, args.d_to,
                                      dows, args.price, dry_run=args.dry_run,
                                      headless=args.headless, wait_login_s=args.timeout)
    except (ValueError, RuntimeError) as e:
        print(f"[失敗] {e}")
        return 1
    except Exception as e:
        print(f"[失敗] {e}")
        return 1

    _print_summary(result)
    if args.dry_run:
        print(json.dumps(result, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
