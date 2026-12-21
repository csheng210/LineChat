"""expedia_multi_set_room_avail.py - 大量更新供應情況: 批次開關房 + 改庫存數量。

操作來源: EPC「大量更新供應情況」頁 (bulkinventory.html) 背後的 API:
    POST /lodging/roomsandrates/properties/{htid}/room-types/inventories?htid={htid}
    {"startDate","endDate","blackoutDates":[],
     "availability":[{"availability":"N","closed":bool,"roomTypeId":int,"roomTypeName":str}]}
實測語意: availability 省略 = 數量不變; closed 省略 = 狀態不變; 两者皆給 = 皆更新。

輸入:
  1. changes 陣列, 每元素: {"htid", "roomId", "qty", "state"}
       roomId = -1 (或省略) -> 該民宿全部房型
       qty    = -1 -> 數量無須更動; >=0 -> 設為該可售間數
       state  = -1 -> 狀態無須更動; 0 -> 關房; 1 -> 開房
  2. 開始/結束日期 (含), 跨月由 API 一次處理。

用法:
  python expedia_multi_set_room_avail.py --from 2027-01-10 --to 2027-01-12 ^
      --changes "[{\\"htid\\":\\"21192239\\",\\"roomId\\":-1,\\"qty\\":2,\\"state\\":1}]"
  python expedia_multi_set_room_avail.py --from 2027-01-10 --to 2027-01-12 --changes-file my.json
  python expedia_multi_set_room_avail.py --from ... --to ... --changes ... --dry-run   # 只印 payload
  python expedia_multi_set_room_avail.py --from ... --to ... --changes ... --yes       # 免確認

Python API (未來包 Web API):
  from expedia_multi_set_room_avail import multi_set_room_avail
  result = multi_set_room_avail([{"htid": "21192239", "roomId": -1, "qty": 2, "state": 1}],
                                "2027-01-10", "2027-01-12", dry_run=True)
"""
import argparse
import datetime
import json
import time
import sys

from playwright.sync_api import sync_playwright

from epc_common import (
    RATES_AVAIL_URL,
    finish_session,
    capture_base_body,
    fetch_month_model,
    month_chunks,
    open_epc_session,
    screenshot,
    setup_stdio,
)

INVENTORY_API = ("https://apps.expediapartnercentral.com/lodging/roomsandrates/"
                 "properties/{htid}/room-types/inventories?htid={htid}")

FETCH_JS = """async (args) => {
    const r = await fetch(args.url, {method:'POST', headers:{'Content-Type':'application/json'}, body: args.body});
    let text = '';
    try { text = (await r.text()).slice(0, 500); } catch (e) { text = ''; }
    return {status: r.status, text};
}"""


def _room_catalog(pg, htid: str) -> tuple[dict, dict]:
    """開 ratesAndAvail 頁取得 base body, 回傳 ({roomTypeId(str): name}, base)。"""
    pg.goto(RATES_AVAIL_URL.format(htid=htid), wait_until="domcontentloaded", timeout=90_000)
    base = capture_base_body(pg, htid)
    summary = (base.get("roomAndRatePlanSummaryModel") or {}).get("roomTypeSummary", [])
    return {str(rt.get("roomTypeId")): (rt.get("name") or "").strip() for rt in summary}, base


def _expand_changes(changes: list, catalog: dict, htid: str) -> list:
    """把 changes 展開成 per-room 的最終意圖: [{roomTypeId, qty, state}]。"""
    per_room = {}
    order = []
    for ch in changes:
        if str(ch.get("htid")) != str(htid):
            continue
        rid = ch.get("roomId", -1)
        rid = -1 if rid in (-1, "-1", None, "") else int(rid)
        qty = ch.get("qty", -1)
        qty = -1 if qty in (-1, "-1", None, "") else int(qty)
        state = ch.get("state", -1)
        state = -1 if state in (-1, "-1", None, "") else int(state)
        if state not in (-1, 0, 1):
            raise ValueError(f"state 須為 -1/0/1: {ch}")
        if rid == -1:
            targets = list(catalog.keys())
        else:
            if str(rid) not in catalog:
                raise ValueError(f"htid={htid} 查无 roomId={rid}; 可用: {sorted(catalog)}")
            targets = [str(rid)]
        if qty == -1 and state == -1:
            continue
        for t in targets:
            if t not in per_room:
                per_room[t] = {"roomTypeId": t, "qty": -1, "state": -1}
                order.append(t)
            if qty != -1:
                per_room[t]["qty"] = qty
            if state != -1:
                per_room[t]["state"] = state
    return [per_room[t] for t in order]


def _build_payload(intent: list, start: str, end: str) -> dict:
    avail = []
    for it in intent:
        entry = {"roomTypeId": int(it["roomTypeId"]), "roomTypeName": it.get("name", "")}
        if it["qty"] != -1:
            entry["availability"] = str(it["qty"])
        if it["state"] != -1:
            entry["closed"] = it["state"] == 0
        avail.append(entry)
    return {"startDate": start, "endDate": end, "blackoutDates": [], "availability": avail}


def _read_current(pg, htid: str, base: dict, start: str, end: str) -> dict:
    """{(roomId, date): {"open": bool, "inv": int|None}} 涵蓋整個區間。"""
    cur = {}
    for seg_start, num_days in month_chunks(start, end):
        model = fetch_month_model(pg, htid, base, seg_start, num_days)
        if not model:
            continue
        room_map = ((model.get("ratesRestrictionsAndInventory") or {}).get("roomMap")) or {}
        for rid, room in room_map.items():
            for d, info in ((room or {}).get("inventoryDateMap") or {}).items():
                im = (info or {}).get("inventoryInformationModel") or {}
                # sellState 實測值: NormalSell/FreeSell = 開; StopSell 等 = 關
                state = im.get("sellState")
                cur[(str(rid), d)] = {"open": state in ("FreeSell", "NormalSell"),
                                      "inv": im.get("inventoryAvailable")}
    return cur


def multi_set_room_avail(changes: list, start: str, end: str, dry_run: bool = False,
                         headless: bool = False, wait_login_s: int = 600,
                         verbose: bool = True) -> dict:
    """批次更新供應情況; 回傳 {"start","end","results":[per-htid]}。"""
    d0 = datetime.date.fromisoformat(start)
    d1 = datetime.date.fromisoformat(end)
    if d0 > d1:
        raise ValueError(f"開始日期 {start} 晚於結束日期 {end}")
    if not changes:
        raise ValueError("changes 不可為空")

    htids = []
    for ch in changes:
        h = str(ch.get("htid", ""))
        if not h:
            raise ValueError(f"changes 元素缺 htid: {ch}")
        if h not in htids:
            htids.append(h)

    out = {"start": start, "end": end,
           "queried_at": datetime.datetime.now().isoformat(timespec="seconds"),
           "results": []}
    with sync_playwright() as p:
        browser, ctx, pg, opened = open_epc_session(p, headless=headless,
                                                    wait_login_s=wait_login_s)
        try:
            for htid in htids:
                catalog, base = _room_catalog(pg, htid)
                intent = _expand_changes(changes, catalog, htid)
                for it in intent:
                    it["name"] = catalog.get(it["roomTypeId"], "")
                payload = _build_payload(intent, start, end)
                rec = {"htid": htid, "payload": payload, "submitted": False,
                       "response": None, "verify": []}
                if verbose:
                    print(f"\n[htid={htid}] {len(intent)} 個房型 -> {json.dumps(payload['availability'], ensure_ascii=False)}")
                if dry_run or not payload["availability"]:
                    if not payload["availability"]:
                        print(f"[htid={htid}] 無任何變更 (qty/state 全為 -1), 跳過")
                    rec["response"] = "dry-run" if dry_run else "skipped"
                    out["results"].append(rec)
                    continue
                if not dry_run:
                    resp = pg.evaluate(FETCH_JS, {"url": INVENTORY_API.format(htid=htid),
                                                  "body": json.dumps(payload)})
                    rec["submitted"] = True
                    rec["response"] = {"status": resp["status"], "text": resp["text"]}
                    if verbose:
                        print(f"[htid={htid}] POST -> {resp['status']} {resp['text'][:160]}")
                    if resp["status"] != 200:
                        screenshot(pg, f"set-fail-{htid}")
                        out["results"].append(rec)
                        continue
                    # 驗證: 重讀 model 比對 (等 EPC 狀態落地, 避免快取延遲誤判)
                    time.sleep(3)
                    cur = _read_current(pg, htid, base, start, end)
                    dates = []
                    cur_d = d0
                    while cur_d <= d1:
                        dates.append(cur_d.isoformat())
                        cur_d += datetime.timedelta(days=1)
                    for it in intent:
                        rid = it["roomTypeId"]
                        for d in dates:
                            c = cur.get((rid, d))
                            if c is None:
                                rec["verify"].append({"roomTypeId": rid, "date": d, "ok": False, "reason": "no data"})
                                continue
                            ok = True
                            reason = []
                            if it["state"] != -1 and c["open"] != (it["state"] == 1):
                                ok = False
                                reason.append(f"state expect {it['state']} got open={c['open']}")
                            if it["qty"] != -1 and c["inv"] != it["qty"]:
                                ok = False
                                reason.append(f"qty expect {it['qty']} got {c['inv']}")
                            rec["verify"].append({"roomTypeId": rid, "date": d, "ok": ok,
                                                  "open": c["open"], "inv": c["inv"],
                                                  "reason": "; ".join(reason)})
                    bad = [v for v in rec["verify"] if not v["ok"]]
                    if verbose:
                        print(f"[htid={htid}] verify: {len(rec['verify']) - len(bad)}/{len(rec['verify'])} ok"
                              + (f" | 不符: {bad[:5]}" if bad else ""))
                out["results"].append(rec)
        finally:
            finish_session(browser, ctx, pg, opened)

    return out


def _print_summary(result: dict) -> None:
    print(f"\n=== 摘要 {result['start']} ~ {result['end']} ===")
    for rec in result["results"]:
        n_avail = len(rec["payload"]["availability"])
        bad = [v for v in rec["verify"] if not v["ok"]]
        print(f"  htid={rec['htid']}: 房型 {n_avail} | submitted={rec['submitted']}"
              f" | verify ok {len(rec['verify']) - len(bad)}/{len(rec['verify'])}")


def main() -> int:
    setup_stdio()
    ap = argparse.ArgumentParser(description="EPC 大量更新供應情況 (開關房 + 庫存數量)")
    ap.add_argument("--from", dest="d_from", required=True, help="開始日期 YYYY-MM-DD (含)")
    ap.add_argument("--to", dest="d_to", required=True, help="結束日期 YYYY-MM-DD (含)")
    ap.add_argument("--changes", help='JSON 陣列, 如 [{"htid":"21192239","roomId":-1,"qty":2,"state":1}]')
    ap.add_argument("--changes-file", help="JSON 檔案路徑 (同 --changes 格式)")
    ap.add_argument("--dry-run", action="store_true", help="只印 payload 不送出")
    ap.add_argument("--yes", action="store_true", help="跳过確認提示")
    ap.add_argument("--headless", action="store_true")
    ap.add_argument("--timeout", type=int, default=600, help="等待人工登入上限秒數")
    args = ap.parse_args()

    raw = args.changes
    if args.changes_file:
        with open(args.changes_file, encoding="utf-8") as f:
            raw = f.read()
    if not raw:
        ap.error("需要 --changes 或 --changes-file")
    try:
        changes = json.loads(raw)
    except json.JSONDecodeError as e:
        print(f"[錯誤] changes JSON 解析失敗: {e}")
        return 2
    if not isinstance(changes, list):
        print("[錯誤] changes 須為陣列")
        return 2

    try:
        datetime.date.fromisoformat(args.d_from)
        datetime.date.fromisoformat(args.d_to)
    except ValueError as e:
        print(f"[錯誤] 日期格式須為 YYYY-MM-DD: {e}")
        return 2

    if not args.dry_run and not args.yes:
        print(f"將更新 {args.d_from} ~ {args.d_to}, changes={json.dumps(changes, ensure_ascii=False)}")
        ans = input(">> 確認送出? (y/N) ").strip().lower()
        if ans not in ("y", "yes"):
            print("[取消]")
            return 0

    try:
        result = multi_set_room_avail(changes, args.d_from, args.d_to,
                                      dry_run=args.dry_run, headless=args.headless,
                                      wait_login_s=args.timeout)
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
