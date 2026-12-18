# -*- coding: utf-8 -*-
"""mgr_demand_delete_rooms.py - EPC 取消單 -> mgr125 需求單釋出房間。

收到 events-epc-booking 的 cancellation 事件 (或直接用 --dmid) 後的流程:
  1) /demand/listkeyword?keyword=EPC{確認號} 搜尋對應需求單
     (建單時電話欄 = EPC{confirmation_number}; keyword 只搜聯絡欄位, 備註搜不到)
  2) 命中多張 -> 全部列出不動作 (等人工確認); 零命中 -> 報錯
  3) 開需求單 item 頁: 讀防偽權杖/備註/表單欄位
  4) /demand/MainProductList?pdtypeid=1&dmid=&inner=1 讀「住宿」列
     (每夜一列: 日期/房型/間數/bkid)
  5) 核對: 只挑「日期落在事件 checkin ~ checkout-1」的列釋放出; 其他列不動
  6) 先在備註附加 [取消處理] 記錄 (哪些日期/房型/bkid 已釋出), 再逐列
     POST /demand/MainProductBookingDelete 釋出房間
  7) 重讀住宿列驗證: 目標列消失、其餘列完好

用法:
  python scripts/mgr_demand_delete_rooms.py --event-file cancel.json
  type cancel.json | python scripts/mgr_demand_delete_rooms.py
  python scripts/mgr_demand_delete_rooms.py --dmid 52687 --checkin 2027-02-10 --checkout 2027-02-11
  --dry-run 只印計畫不動作。

Exit code: 0=完成(或本來就無住宿列) / 2=部分失敗 / 3=命中多張單 / 4=找不到或核對不上。

設定: 自動載入 ExpediaSync/.env (MGR_TOKEN 等, 同 mgr_query_room_state.py)。
"""
from __future__ import annotations

import argparse
import datetime as _dt
import html as _html
import json
import re
import sys

import requests

import mgr_query_room_state as mqr
from mgr_demand_insert import BASE, COOKIE_NAME, _token
from insert_expedia_booking_to_mgr_system import load_event, _nights

TIMEOUT = mqr.DEFAULT_TIMEOUT

_ROOM_ROW_RE = re.compile(r'<tr class="pdroom productItem">(.*?)</tr>', re.S)
_ROOM_DATE_RE = re.compile(r'class="room_date"[^>]*>([^<]*)<')
_CPNAME_RE = re.compile(r'class="cpname">([^<]*)<')
_PDNAME_RE = re.compile(r'class="mainpdname">([^<]*)<')
_QTY_RE = re.compile(r'class="confirmcount">([^<]*)<')
_BKID_RE = re.compile(r'del_bk k-button"\s*bkid="(\d+)"')
_DEMANDURL_RE = re.compile(r'demandurl="/query/(\d+)/(\d+)"')
_CONTACTNAME_RE = re.compile(r'contactname="([^"]*)"')
_TR_RE = re.compile(r'<tr[^>]*>.*?</tr>', re.S)
_ITEMLINK_RE = re.compile(r'/demand/item/(\d+)')
_TEL_RE = re.compile(r'tel:([^"<]+)')


def _decode(resp: requests.Response) -> str:
    """mgr125 頁面是 BIG5 + HTML entities; 統一解成文字。"""
    return _html.unescape(resp.content.decode("big5", errors="replace"))


def _new_session() -> requests.Session:
    s = requests.Session()
    s.headers.update({"User-Agent": mqr._UA, "Cookie": f"{COOKIE_NAME}={mqr.DEFAULT_TOKEN}"})
    return s


def parse_keyword_hits(html_text: str) -> list[dict]:
    """listkeyword/listquery 結果頁 -> [{dmid, tel, contactname}] (依出現順序去重)。

    兩種列格式都吃: 有 demandurl 屬性的 (listquery) 與只有 /demand/item/ 連結的 (listkeyword)。
    """
    out: list[dict] = []
    seen = set()
    for m in _TR_RE.finditer(html_text):
        row = m.group(0)
        du = _DEMANDURL_RE.search(row)
        il = _ITEMLINK_RE.search(row)
        dmid = du.group(1) if du else (il.group(1) if il else None)
        if not dmid or dmid in seen:
            continue
        seen.add(dmid)
        tm = _TEL_RE.search(row)
        tel = du.group(2) if (du and du.group(2)) else (_html.unescape(tm.group(1)).strip() if tm else "")
        cm = _CONTACTNAME_RE.search(row)
        contact = _html.unescape(cm.group(1)) if cm else ""
        if not contact and il:
            am = re.search(r'>\s*([^<>]{1,40}?)\s*</a>', row[il.start():])
            if am:
                contact = _html.unescape(am.group(1)).strip()
        out.append({"dmid": dmid, "tel": tel, "contactname": contact})
    return out


def parse_room_rows(html_text: str) -> list[dict]:
    """MainProductList(inner=1) -> [{date, cpname, pdname, qty, bkid}]。

    room_date 有 rowspan 續列時會缺日期欄, 沿用它前一列的日期。
    """
    rows: list[dict] = []
    last_date = ""
    for m in _ROOM_ROW_RE.finditer(html_text):
        body = m.group(1)
        dm = _ROOM_DATE_RE.search(body)
        if dm:
            # 實際页面日期分隔可能是 / 或 -, 統一成 ISO 格式
            last_date = dm.group(1).strip().replace("/", "-")
        bm = _BKID_RE.search(body)
        if not bm:
            continue
        qm = _QTY_RE.search(body)
        cm = _CPNAME_RE.search(body)
        pm = _PDNAME_RE.search(body)
        rows.append({
            "date": last_date,
            "cpname": _html.unescape(cm.group(1)).strip() if cm else "",
            "pdname": _html.unescape(pm.group(1)).strip() if pm else "",
            "qty": int(qm.group(1)) if qm else 1,
            "bkid": bm.group(1),
        })
    return rows


def select_targets(rows: list[dict], nights: list[str], property_name: str = "") -> tuple[list[dict], list[dict]]:
    """核對: 日期落在 nights 且公司相符 (property_name 非空時) 的列 = 釋出目標。

    回傳 (targets, kept)。nights 為空 -> 全部列都是目標 (--dmid 直接模式)。
    """
    targets, kept = [], []
    want = set(nights)
    for r in rows:
        d = (r.get("date") or "")[:10]
        date_ok = (not want) or (d in want)
        cp_ok = (not property_name) or (property_name in r.get("cpname", "")
                                        or r.get("cpname", "") in property_name)
        (targets if (date_ok and cp_ok) else kept).append(r)
    return targets, kept


def build_cancel_memo(old_memo: str, targets: list[dict], conf: str, now_str: str) -> str:
    """備註附加取消處理記錄 (原備註保留)。"""
    lines = [f"{now_str} [取消處理] 房間已釋出 (EPC#{conf}):"]
    for t in targets:
        lines.append(f"  - {t['date'][:10]} {t['pdname']} x{t['qty']} (bkid={t['bkid']})")
    block = "\r\n".join(lines)
    return f"{old_memo.rstrip()}\r\n{block}" if old_memo.strip() else block


def _item_fields(html_text: str) -> dict:
    """item 頁 hidden/numberbox 欄位回讀 (basicupdate 需要原值)。"""
    out = {}
    for m in re.finditer(r'<input[^>]*>', html_text):
        tag = m.group(0)
        nm = re.search(r'name="([^"]+)"', tag)
        if not nm:
            continue
        name = nm.group(1)
        if name not in ("DMID", "CRUserID", "CRUserName", "CRDate", "UPTDate",
                        "UPTUserID", "CompanyID", "State", "Adult", "Child", "Baby"):
            continue
        vm = re.search(r'value="([^"]*)"', tag)
        out[name] = _html.unescape(vm.group(1)) if vm else ""
    tm = re.search(r'<textarea[^>]*name="Memo"[^>]*>(.*?)</textarea>', html_text, re.S)
    out["Memo"] = _html.unescape(tm.group(1)) if tm else ""
    return out


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="EPC 取消單 -> mgr125 需求單釋出房間 + 備註記錄")
    src = p.add_mutually_exclusive_group()
    src.add_argument("--event", help="cancellation 事件 JSON 字串")
    src.add_argument("--event-file", help="事件 JSON 檔路徑")
    src.add_argument("--dmid", help="直接指定需求單 DMID (搭配 --checkin/--checkout 或事件)")
    p.add_argument("--keyword", help="listkeyword 搜尋鍵 (預設 EPC{確認號})")
    p.add_argument("--checkin", help="入住日 (事件缺時用)")
    p.add_argument("--checkout", help="退房日 (事件缺時用)")
    p.add_argument("--pdtypeid", type=int, default=1)
    p.add_argument("--dry-run", action="store_true", help="只印計畫不動作")
    args = p.parse_args(argv)

    # 事件 / 直接模式
    ev: dict = {}
    if args.event or args.event_file or (not args.dmid and not sys.stdin.isatty()):
        if args.dmid and not (args.event or args.event_file):
            ev = {}
        else:
            ev = load_event(args)
    dmid_arg = args.dmid or str(ev.get("dmid") or "")
    conf = str(ev.get("confirmation_number") or "").strip()
    checkin = str(ev.get("checkin") or args.checkin or "").strip()
    checkout = str(ev.get("checkout") or args.checkout or "").strip()
    prop = str(ev.get("property") or "").strip()
    if checkin and checkout:
        try:
            nights = _nights(checkin, checkout)
        except SystemExit:
            print("[錯誤] checkin/checkout 無效。", file=sys.stderr)
            return 4
    else:
        nights = []
        if not dmid_arg:
            print("[錯誤] 需要事件 (含 checkin/checkout) 或 --dmid + --checkin/--checkout。", file=sys.stderr)
            return 4

    s = _new_session()

    # 1) 搜尋需求單
    if dmid_arg:
        hits = [{"dmid": dmid_arg, "tel": "", "contactname": ""}]
    else:
        if not conf:
            print("[錯誤] 事件缺少 confirmation_number, 無法搜尋。", file=sys.stderr)
            return 4
        keyword = args.keyword or f"EPC{conf}"
        r = s.get(f"{BASE}/demand/listkeyword", params={"keyword": keyword}, timeout=TIMEOUT)
        hits = parse_keyword_hits(_decode(r))
        print(f"[1/4] listkeyword '{keyword}': 命中 {len(hits)} 張 "
              f"{[h['dmid'] for h in hits]}")
        if not hits:
            print("找不到對應需求單 (可能尚未接入 mgr 或單號不符)。", file=sys.stderr)
            return 4
        if len(hits) > 1:
            print(f"[中止] 命中多張需求單, 為避免誤刪不動作, 請人工確認:", file=sys.stderr)
            for h in hits:
                print(f"  - DMID={h['dmid']} {h['contactname']} tel={h['tel']}", file=sys.stderr)
            return 3
    dmid = hits[0]["dmid"]

    # 2) item 頁 + 住宿列
    r = s.get(f"{BASE}/demand/item/{dmid}", timeout=TIMEOUT)
    item_html = _decode(r)
    tok = _token(item_html)
    fields = _item_fields(item_html)
    if not tok:
        print(f"[錯誤] item 頁取不到防偽權杖 (dmid={dmid})。", file=sys.stderr)
        return 4
    r = s.get(f"{BASE}/demand/MainProductList",
              params={"pdtypeid": args.pdtypeid, "dmid": dmid, "inner": 1}, timeout=TIMEOUT)
    rows = parse_room_rows(_decode(r))
    targets, kept = select_targets(rows, nights, prop)
    print(f"[2/4] 需求單 {dmid}: 住宿列 {len(rows)} 筆 -> 釋出目標 {len(targets)} 筆, 保留 {len(kept)} 筆")
    if not rows:
        print("      需求單內無住宿列 (房間可能已釋出)。")
        return 0
    if nights and not targets:
        print(f"[中止] 住宿列日期 ({sorted({x['date'][:10] for x in rows})}) "
              f"與訂單區間 {checkin}~{checkout} 核對不上, 不動作。", file=sys.stderr)
        return 4
    for t in targets:
        print(f"      釋放: {t['date'][:10]} {t['cpname']} {t['pdname']} x{t['qty']} (bkid={t['bkid']})")
    for k in kept:
        print(f"      保留: {k['date'][:10]} {k['pdname']} x{k['qty']} (bkid={k['bkid']})")
    if args.dry_run:
        print("[dry-run] 不動作。")
        return 0

    # 3) 備註記錄 -> 刪列
    now_str = _dt.datetime.now().strftime("%Y/%m/%d %H:%M:%S")
    new_memo = build_cancel_memo(fields.get("Memo", ""), targets, conf or "?", now_str)
    data = {"__RequestVerificationToken": tok, "CompanyID": fields.get("CompanyID", ""),
            "State": fields.get("State", "0"), "DMID": dmid,
            "CRUserID": fields.get("CRUserID", ""), "CRUserName": fields.get("CRUserName", ""),
            "CRDate": fields.get("CRDate", now_str), "UPTDate": now_str,
            "UPTUserID": fields.get("UPTUserID", fields.get("CRUserID", "")),
            "ExpiredTime": "", "Adult": fields.get("Adult", "2"),
            "Child": fields.get("Child", "0"), "Baby": fields.get("Baby", "0"),
            "Memo": new_memo}
    r = s.post(f"{BASE}/demand/basicupdate", data=data, timeout=TIMEOUT,
               headers={"X-Requested-With": "XMLHttpRequest"})
    if "資料已更新" not in r.text:
        print(f"[錯誤] 備註更新失敗, 不刪房: {r.status_code} {r.text[:120]!r}", file=sys.stderr)
        return 2
    print(f"[3/4] 備註已記錄取消處理 ({dmid})。")

    failed = []
    for t in targets:
        r = s.post(f"{BASE}/demand/MainProductBookingDelete",
                   data={"bkid": t["bkid"], "__RequestVerificationToken": tok}, timeout=TIMEOUT,
                   headers={"X-Requested-With": "XMLHttpRequest"})
        try:
            ok = (r.json() or {}).get("State", 0) > 0
        except ValueError:
            ok = False
        print(f"      delete bkid={t['bkid']}: {'OK' if ok else f'FAIL {r.status_code} {r.text[:80]!r}'}")
        if not ok:
            failed.append(t["bkid"])

    # 4) 驗證
    r = s.get(f"{BASE}/demand/MainProductList",
              params={"pdtypeid": args.pdtypeid, "dmid": dmid, "inner": 1}, timeout=TIMEOUT)
    rows2 = parse_room_rows(_decode(r))
    left = {x["bkid"] for x in rows2}
    gone_ok = all(t["bkid"] not in left for t in targets if t["bkid"] not in failed)
    kept_ok = all(k["bkid"] in left for k in kept)
    print(f"[4/4] 驗證: 目標列已移除={gone_ok}, 保留列完好={kept_ok}, 剩余 {len(rows2)} 筆")
    if failed or not gone_ok or not kept_ok:
        print(f"[警告] 部分失敗 bkid={failed}", file=sys.stderr)
        return 2
    print(f"完成: {dmid} 房間已釋出, 備註已記錄。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
