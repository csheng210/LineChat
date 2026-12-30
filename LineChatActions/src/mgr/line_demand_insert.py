"""line_demand_insert.py -- 在 mgr125 管理站建立「同業需求單」(含住房訂房), LINE 線上訂房用.

自 ExpediaSync/scripts/mgr_demand_insert.py 移植重構, 供 room_booking_agent 狀態3
(線上訂房) 呼叫; 也可當独立 CLI 手動建單/驗證。

用法:
  # import 用 (room_booking_agent 走 subprocess + --json 同一支):
  from line_demand_insert import insert_demand
  result = insert_demand({"name": "王小明", "tel": "0912345678",
                          "rooms": [{"date": "2027-02-17", "room_name": "海鷗陽台二人房", "qty": 1}],
                          "adults": 2, "children": 0, "babies": 0, "source": "LINE"})
  # result = {"ok": bool, "dry_run": bool, "error": str,
  #           "demands": [{"cpid", "cpname", "dmid", "url",
  #                        "status": "booked|pending|manual|failed|planned",
  #                        "rooms": [...], "adults": int, "error": str}, ...]}

  # CLI:
  python line_demand_insert.py --property 藍海天晴 --rooms 2027-02-17:海鷗陽台二人房 `
      --name 王小明 --tel 0912345678 --json

  # 續住優惠 (order["promotion"], 由 room_booking_agent 依優惠規則算好帶入):
  insert_demand({..., "promotion": {"discounts": [
      {"room": "風車陽台四人房", "qty": 1, "per": 300, "nights": 4,
       "discount": 1200, "bk_date": "2027-09-01"}]}})

行為要點 (與参考脚本一致):
  - /demand/* 寫入須同一 session 完成建單+訂房; itemcreate 回 401 屬 server 異常
    但記錄仍建立, 以轉址 URL 的 DMID 為準繼續。
  - 中途失敗以同 session itemdelete 補救, 避免留半成品單。
  - 房曆用 /mgr/freeproductquery 取得, 逐夜檢查「同一間房連續夜晚皆可訂」
    (NowPdCount >= qty)。

LINE 線上訂房擴充:
  - 依 cpid 分組: 跨多家民宿的房間按每間房的所屬民宿各建一張需求單。
  - 房名 -> PDID 解析 (正規化精確比對 + 雙向子字串; 双人/雙人 -> 二人房 變體)。
  - 人數: 客人報的大人數 > 房型容量 -> 建「待處理單」(不排住房, status=manual,
    轉人工協助); 未報人數 -> 以房型人數當大人数 (二人房=2/四人房=4),
    解析不到預設 2。
  - 同業訂購 OuterBuy = -1 (顧客自訂; mgr125 無 LINE 選項)。
  - 備註預設 "[線上訂房] LINE"。
  - 續住優惠: 住房訂房完成後, discounts 依 (產品, BKDate) 合併組負價 pds 列,
    POST /demand/MainProductBookingSub (目錄 pdtypeid=4「續住優惠(每間)」,
    Price=每間每晚折價單價(-300), ConfirmCount=折價夜數x間數, OuterBuy="-1");
    失敗時備註補記待人工補過帳。

驗證: Cookie `PenghuLookAccessToken=<JWT>` (環境變數 MGR_TOKEN; 見 mgr_room_query)。
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import re
import sys
import time
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
import mgr_room_query as mrq  # noqa: E402

BASE = (mrq.DEFAULT_URL.split("/mgr/")[0] if mrq.DEFAULT_URL else "http://mgr125.u-penghu.tw").rstrip("/")
COOKIE_NAME = mrq.COOKIE_NAME

# 代表公司對照 (同業需求單的 cpid 下拉選單)
CPID_BY_NAME = {"遊澎湖": "0", "藍海風晴": "1", "藍海天晴": "2", "飛樂米": "105"}
# 空房查詢涵蓋的三家民宿 (與 room_booking_agent._ALL_CPIDS 一致)
ALL_CPIDS = ["1", "2", "105"]

# 同業訂購 (outerbuy) 編號: LINE 訂房無後台選項, 用「顧客自訂」-1
OUTERBUY_CUSTOMER = -1

CR_USER_ID = "114"   # 陳建聖 (與頁面表單一致; 不同帳號時由伺服器覆寫)
CR_USER_NAME = "陳建聖"

DEFAULT_ADULTS = 2   # 房型人數解析不到、客人又沒報時的大人預設值

# 官網/客人常說「双人房/雙人房」, mgr125 用「二人房」-> 比對前兩側統一寫法
_ROOM_NAME_VARIANTS = (("双人房", "二人房"), ("雙人房", "二人房"))

_CN_NUM = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5,
           "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
_CAPACITY_RE = re.compile(r"([一二三四五六七八九十]|\d+)\s*人")


class DemandError(RuntimeError):
    """建單/訂房流程失敗."""


def _token(text: str) -> str:
    m = re.search(r'name="__RequestVerificationToken"[^>]*value="([^"]+)"', text)
    return m.group(1) if m else ""


def _now() -> str:
    return _dt.datetime.now().strftime("%Y-%m-%d %H:%M")


def _norm_name(s) -> str:
    """房名正規化(去空白 + 同義變體統一), 供比對。"""
    out = re.sub(r"\s+", "", str(s or ""))
    for src, dst in _ROOM_NAME_VARIANTS:
        out = out.replace(src, dst)
    return out


def capacity_of(pdname) -> int | None:
    """房型名 -> 可容納大人数 (二人房=2/四人房=4); 解析不到回 None。"""
    m = _CAPACITY_RE.search(str(pdname or ""))
    if not m:
        return None
    g = m.group(1)
    return int(g) if g.isdigit() else _CN_NUM.get(g)


def resolve_cpid(property_name: str = "", cpid: str = "") -> str:
    """民宿名稱/直接指定 -> cpid 字串。"""
    if cpid:
        return str(cpid)
    if property_name:
        for name, cid in CPID_BY_NAME.items():
            if property_name in name or name in property_name:
                return cid
        raise DemandError(f"民宿名稱 '{property_name}' 不在對照表 {list(CPID_BY_NAME)}; 請直接給 cpid。")
    raise DemandError("請指定 property 或 cpid。")


# ---------- 房曆查詢/快取 ----------

def _fetch_window(tok: str, cpid: str, date: str, pdtypeid: int = 1) -> tuple:
    """取含 date 的房曆視窗 -> (rows, dtstart)。

    freeproductquery 對特定 dtstart 偶發 500, 此時把 dtstart 逐日前移重試
    (每個視窗覆蓋 dtstart 起約 7 天, 最遠回退 6 天); 偶發 401 (server 限流)
    則退避 1/2/3 秒整組重試, 最多 4 輪。
    """
    last: Exception | None = None
    for attempt in range(4):
        for back in range(7):
            d0 = (_dt.date.fromisoformat(date) - _dt.timedelta(days=back)).isoformat()
            try:
                rows = mrq.fetch_free_rooms(pdtypeid=pdtypeid, inner=1, cpid=cpid,
                                            dtstart=d0, token=tok)
            except mrq.AuthError as exc:
                last = exc
                break  # 限流 -> 退避後整組重試
            except mrq.FreeRoomError as exc:
                last = exc
                continue
            if any(str(r.get("Date", ""))[:10] == date for r in rows):
                return rows, d0
            last = mrq.FreeRoomError(f"{d0} 視窗未含 {date}")
        else:
            continue  # 7 個視窗皆試過 -> 下一輪
        if attempt < 3:
            time.sleep(float(attempt + 1))
    raise DemandError(f"取 {date} 房曆失敗 (cpid={cpid}, pdtypeid={pdtypeid}): {last}")


def _fetch_by_date(tok: str, cpid: str, date: str, pdtypeid: int = 1) -> list:
    """取含 date 的房曆列 (整組未過濾)。"""
    return _fetch_window(tok, cpid, date, pdtypeid=pdtypeid)[0]


class _Calendar:
    """(cpid, date) -> 房曆列 的快取; 同一 dtstart 視窗(~7天)跨日期重用, 省請求。"""

    def __init__(self, tok: str):
        self.tok = tok
        self._cache: dict = {}
        self._windows: list = []  # [(cpid, dtstart_iso, rows)]

    def rows(self, cpid: str, date: str) -> list:
        key = (cpid, date)
        if key in self._cache:
            return self._cache[key]
        # 已抓過的視窗若含 date -> 直接過濾重用 (避免逐日各打一發trigger限流)
        for c, d0, rows in self._windows:
            if c == cpid:
                out = [r for r in rows if str(r.get("Date", ""))[:10] == date]
                if out:
                    self._cache[key] = out
                    return out
        rows, d0 = _fetch_window(self.tok, cpid, date)
        self._windows.append((cpid, d0, rows))
        out = [r for r in rows if str(r.get("Date", ""))[:10] == date]
        self._cache[key] = out
        return out


def _find_room(rows: list, name: str):
    """(日期房曆列, 房名) -> 列: 正規化精確比對優先, 再雙向子字串模糊比對。"""
    q = _norm_name(name)
    for r in rows:
        if _norm_name(r.get("PDName")) == q:
            return r
    if q:
        for r in rows:
            pn = _norm_name(r.get("PDName"))
            if pn and (q in pn or pn in q):
                return r
    return None


# ---------- 房名 -> PDID 解析 + cpid 分組 ----------

def _norm_rooms(rooms: list) -> list:
    """輸入 rooms 正規化: [{"date", "room_name"|"pdid", "qty"}]。"""
    out = []
    for r in rooms or []:
        if not isinstance(r, dict):
            continue
        date = str(r.get("date") or "").strip()
        qty = int(r.get("qty") or 1)
        if qty < 1:
            qty = 1
        if not date:
            raise DemandError("rooms 每筆需有 date (YYYY-MM-DD)。")
        _dt.date.fromisoformat(date)  # 格式驗證
        item = {"date": date, "qty": qty}
        if str(r.get("pdid") or "").strip():
            item["pdid"] = str(r["pdid"]).strip()
        elif str(r.get("room_name") or "").strip():
            item["room_name"] = str(r["room_name"]).strip()
        else:
            raise DemandError(f"{date} 需給 room_name 或 pdid。")
        out.append(item)
    if not out:
        raise DemandError("rooms 不可為空。")
    return out


def resolve_groups(order: dict, cal: _Calendar) -> list:
    """rooms -> 按 cpid 分組的建單群組。

    每組: {"cpid", "cpname", "rooms": [{"date", "pdid", "qty", "pdname", "capacity"}],
           "unmatched": [{"date", "room_name"}]}
    order 給定 property/cpid 時只在那一家內解析; 否則三家房曆都找,
    以匹配列的 CPID 分組。找不到的房列進 unmatched。
    """
    rooms = _norm_rooms(order.get("rooms") or [])
    fixed_cpid = ""
    if order.get("cpid") or order.get("property"):
        fixed_cpid = resolve_cpid(order.get("property", ""), order.get("cpid", ""))
    cpids = [fixed_cpid] if fixed_cpid else ALL_CPIDS

    groups: dict = {}
    unmatched = []
    for item in rooms:
        date, matched = item["date"], None
        if "pdid" in item:
            # 直接給 PDID: 在指定家(或三家)房曆找該 PDID 的列取名稱/價格用
            for cpid in cpids:
                row = next((r for r in cal.rows(cpid, date)
                            if str(r.get("PDID")) == item["pdid"]), None)
                if row is not None:
                    matched = (cpid, row)
                    break
            if matched is None and fixed_cpid:
                matched = (fixed_cpid, {"PDID": item["pdid"], "PDName": "", "Date": ""})
        else:
            for cpid in cpids:
                row = _find_room(cal.rows(cpid, date), item["room_name"])
                if row is not None:
                    matched = (str(row.get("CPID") or cpid), row)
                    break
        if matched is None:
            unmatched.append({"date": date,
                              "room": item.get("room_name") or f"PDID={item.get('pdid')}"})
            continue
        cpid, row = matched
        g = groups.setdefault(cpid, {"cpid": cpid,
                                     "cpname": str(row.get("CPName") or ""),
                                     "rooms": [], "unmatched": []})
        if row.get("CPName") and not g["cpname"]:
            g["cpname"] = str(row["CPName"])
        g["rooms"].append({"date": date, "qty": item["qty"],
                           "pdid": str(row.get("PDID") or item.get("pdid", "")),
                           "pdname": str(row.get("PDName") or ""),
                           "capacity": capacity_of(row.get("PDName")) or DEFAULT_ADULTS,
                           "_row": row})
    out = list(groups.values())
    for g in out:
        g["unmatched"] = unmatched if len(out) == 1 else []
    if len(out) > 1 and unmatched:
        # 跨家分組時 unmatched 併入第一組回報(呼叫端會顯示)
        out[0]["unmatched"] = unmatched
    return out


# ---------- pds 組裝 ----------

def build_pds(cal: _Calendar, cpid: str, rooms: list, outerbuy: int = OUTERBUY_CUSTOMER) -> list:
    """用已解析的群組 rooms 組 pds; 逐夜檢查同一間房可訂 (連續空房)。

    rooms: [{"date", "pdid", "qty", "_row"}] (_row 為房曆列, resolve_groups 帶入)。
    """
    per_room: dict = {}
    for r in rooms:
        per_room.setdefault(r["pdid"], []).append((r["date"], r["qty"], r))
    pds = []
    for pdid, nights in per_room.items():
        for date, qty, r in nights:
            row = r.get("_row")
            if row is None or int(row.get("NowPdCount") or 0) < qty:
                avail = int((row or {}).get("NowPdCount") or 0)
                raise DemandError(f"{date} PDID={pdid} {(row or {}).get('PDName', '')} "
                                  f"可訂 {avail} < 需求 {qty} (無連續空房)。")
        for date, qty, r in nights:
            row = r["_row"]
            # 同一間房多夜 -> 每夜一筆 (JS 行為: 選取的每格各一筆)
            pds.append({
                "BKID": 0, "BKDate": row["Date"], "CPID": row["CPID"], "CPName": row["CPName"],
                "PDID": row["PDID"], "PDName": row["PDName"], "DMID": 0,
                "Price": row["PriceSpecial"], "ReservPrice": row["PDReservPercent"], "State": 0,
                "ConfirmCount": qty, "QueueCount": 0, "PriceName": row["PriceName"],
                "IsNationalHoliday": row["IsNationalHoliday"], "IsWeekend": row["IsWeekend"],
                "PriceOrig": row["PriceOrig"], "PriceSpecial": row["PriceSpecial"], "PriceNet": row["PriceNet"],
                "PdCount": row["PdCount"], "ForYear": row["ForYear"], "ForCPID": row["ForCPID"],
                "DepPDID": row["DepPDID"], "ActionSTime": "", "ActionETime": "", "ExtendValue": "",
                "OuterBuy": int(outerbuy),
                "ExtPDID": row["ExtPDID"], "BKState": 0, "BKDelete": 0,
            })
    return pds


# ---------- 續住優惠 (MainProductBookingSub) ----------

PROMO_PDTYPEID = 4          # mgr125 主產品目錄: 續住優惠(每間) 等加購產品
PROMO_NAME_HINT = "續住優惠"


def _pick_promo_product(rows: list, hint: str = ""):
    """pdtypeid=4 目錄列 -> 「續住優惠」產品列; 有多筆時優先名稱含 hint 房型字詞者。"""
    cands = [r for r in rows or []
             if PROMO_NAME_HINT in str(r.get("PDName") or "")]
    if not cands:
        return None
    if len(cands) == 1 or not hint:
        return cands[0]
    h = _norm_name(hint)
    m = re.search(r"[一二三四五六七八九十\d]+人房", h)
    tokens = {m.group(0)} if m else set()
    for r in cands:
        pn = _norm_name(r.get("PDName"))
        if any(t in pn for t in tokens) or h in pn or pn in h:
            return r
    return cands[0]


def _match_group_room(group: dict, room_name: str):
    """折價列房名 -> 建單群組內的房 (雙向子字串模糊比對); 找不到回 None。"""
    q = _norm_name(room_name)
    if not q:
        return None
    for r in group.get("rooms") or []:
        pn = _norm_name(r.get("pdname"))
        if pn and (q in pn or pn in q):
            return r
    return None


def _add_promotions(session: requests.Session, tok: str, group: dict,
                    discounts: list, dmid: str) -> tuple:
    """折價列 -> POST /demand/MainProductBookingSub 過帳續住優惠。

    discounts: [{"room", "qty", "per", "nights", "discount", "bk_date", ...}]
    (rule_discounts 輸出)。逐筆查 pdtypeid=4 目錄取產品列, 依 (產品, BKDate)
    合併負價 pds 列: Price=-per(每間每晚折價單價), ConfirmCount=折價夜數x間數,
    OuterBuy="-1" (無 per/nights 的舊格式 -> Price=-discount, ConfirmCount=間數)。
    回傳 (ok, error, 列數); 目錄缺產品/查詢失敗記 error, 不中斷其餘筆。
    """
    if not discounts:
        return True, "", 0
    cpid = group["cpid"]
    merged: dict = {}
    errors = []
    for d in discounts:
        if not isinstance(d, dict):
            continue
        amount = int(d.get("discount") or 0)
        bk = str(d.get("bk_date") or "")[:10]
        if amount <= 0 or not bk:
            continue
        qty = max(1, int(d.get("qty") or 1))
        per = int(d.get("per") or 0)
        disc_nights = int(d.get("nights") or 0)
        if per > 0 and disc_nights > 0:
            unit = -per                      # 單價 = 優惠規則的每間每晚折價
            units = disc_nights * qty        # 數量 = 折價夜數 x 間數
        else:
            unit = -amount                   # 舊格式備援: 直接以總折數入帳
            units = qty
        room = _match_group_room(group, d.get("room") or "")
        pdname = room["pdname"] if room else str(d.get("room") or "")
        try:
            cat = _fetch_by_date(tok, cpid, bk, pdtypeid=PROMO_PDTYPEID)
        except Exception as exc:  # noqa: BLE001 - 單筆目錄查詢失敗不中斷其餘筆
            errors.append(f"{pdname or d.get('room')}: 目錄查詢失敗 ({exc})")
            continue
        prod = _pick_promo_product(cat, pdname)
        if prod is None:
            errors.append(f"{pdname or d.get('room')}: cpid={cpid} 無「{PROMO_NAME_HINT}」目錄產品")
            continue
        key = (str(prod.get("PDID")), bk)
        row = merged.get(key)
        if row is None:
            merged[key] = {
                "BKID": 0, "BKDate": f"{bk}T00:00:00",
                "CPID": prod.get("CPID", cpid),
                "CPName": prod.get("CPName", group.get("cpname") or ""),
                "PDID": prod.get("PDID"), "PDName": prod.get("PDName"), "DMID": 0,
                "Price": unit, "ReservPrice": int(prod.get("PDReservPercent") or 0),
                "State": 0, "ConfirmCount": units, "QueueCount": 0,
                "PriceName": prod.get("PriceName", ""),
                "IsNationalHoliday": prod.get("IsNationalHoliday", 0),
                "IsWeekend": prod.get("IsWeekend", 0),
                "PriceOrig": unit, "PriceSpecial": unit, "PriceNet": unit,
                "PdCount": prod.get("PdCount", 100), "ForYear": prod.get("ForYear", 0),
                "ForCPID": prod.get("ForCPID", 0), "DepPDID": prod.get("DepPDID", 0),
                "ActionSTime": "", "ActionETime": "", "ExtendValue": "",
                "OuterBuy": str(OUTERBUY_CUSTOMER), "ExtPDID": prod.get("ExtPDID", 0),
                "BKState": 0, "BKDelete": 0}
        else:
            # 同產品同夜: 數量累加 (單價相同 -> Price 不變; 單價不同時保留首列)
            row["ConfirmCount"] += units
    if not merged:
        return False, "; ".join(errors) or "無有效折價列", 0
    r = session.post(f"{BASE}/demand/MainProductBookingSub",
                     data={"pdtypeid": str(PROMO_PDTYPEID), "dmid": dmid,
                           "pds": json.dumps(list(merged.values()), ensure_ascii=False)},
                     timeout=mrq.DEFAULT_TIMEOUT,
                     headers={"X-Requested-With": "XMLHttpRequest"})
    try:
        body = r.json()
    except ValueError:
        body = {}
    if r.status_code != 200 or not (body.get("State") or 0) > 0:
        detail = f"MainProductBookingSub 失敗: {r.status_code} {r.text[:200]!r}"
        return False, (f"{'; '.join(errors)}; {detail}" if errors else detail), 0
    return True, "; ".join(errors), len(merged)


# ---------- 單張需求單建單流程 ----------

def _set_line_user_id(session: requests.Session, dmid: str, value: str) -> tuple[bool, str]:
    """寫入 mgr Demand.LineUserId (複合值「民宿:userId」)。

    POST /demand/changelineuserid 需 X-Requested-With header(否則 server 回 -1);
    State>0 為成功。失敗不擋建單(呼叫端記 warning)。
    """
    try:
        r = session.post(f"{BASE}/demand/changelineuserid",
                         data={"dmid": dmid, "lineuserid": value},
                         timeout=mrq.DEFAULT_TIMEOUT,
                         headers={"X-Requested-With": "XMLHttpRequest"})
        body = r.json()
        if (body.get("State") or 0) > 0:
            return True, ""
        return False, f"State={body.get('State')} {body.get('Message') or ''}".strip()
    except Exception as exc:  # noqa: BLE001 - 寫入 LineUserId 失敗不挡建單
        return False, str(exc)


def _create_one(session: requests.Session, group: dict, order: dict,
                cal: _Calendar, dry_run: bool) -> dict:
    """一組(一家民宿) -> 一張需求單。回傳 group 結果 dict (status 見模組 docstring)。"""
    cpid = group["cpid"]
    name = str(order.get("name") or "").strip()
    tel = str(order.get("tel") or "").strip()
    children = int(order.get("children") or 0)
    babies = int(order.get("babies") or 0)
    adults_reported = int(order.get("adults") or 0)
    source = str(order.get("source") or "LINE").strip() or "LINE"
    memo = f"[線上訂房] {source}" + (f" {order.get('memo')}" if order.get("memo") else "")
    # LINE userId (B2): 原始 userId 補「民宿:」前綴; 已含 ':' 視為完整複合值直接用。
    line_uid = str(order.get("line_user_id") or "").strip()
    lu_composite = "" if not line_uid else (
        line_uid if ":" in line_uid else f"{group.get('cpname') or cpid}:{line_uid}")
    if lu_composite:
        memo += f" (LINE {lu_composite})"
    no_rooms = bool(order.get("no_rooms"))
    rooms = [] if no_rooms else group["rooms"]

    result = {"cpid": cpid, "cpname": group.get("cpname") or cpid, "dmid": "",
              "url": "", "rooms": [{"date": r["date"], "pdid": r["pdid"],
                                    "pdname": r["pdname"], "qty": r["qty"]} for r in rooms],
              "adults": adults_reported, "status": "failed", "error": "",
              "line_user_id": lu_composite}

    # 人數: 客人報的大人數 > 房型容量 -> 待處理單轉人工; 未報 -> 用房型容量。
    # 容量取「單夜最大」(該夜各房 容量x間數 加總): 多夜住同一間房不逐夜累加。
    per_date: dict = {}
    for r in rooms:
        per_date[r["date"]] = per_date.get(r["date"], 0) + r["qty"] * r["capacity"]
    cap = max(per_date.values()) if per_date else 0
    if adults_reported > 0 and adults_reported > cap:
        result["status"] = "manual"
        result["adults"] = adults_reported
        memo += f" (客人報 {adults_reported} 大人, 超过房型容量 {cap}, 待人工處理)"
        rooms = []
    elif adults_reported > 0:
        result["adults"] = adults_reported
    else:
        result["adults"] = cap or DEFAULT_ADULTS

    if dry_run:
        if rooms:
            pds = build_pds(cal, cpid, rooms)
            nights = sorted({p["BKDate"][:10] for p in pds})
            result["status"] = "planned"
            result["rooms_detail"] = pds
            print(f"[dry-run] cpid={cpid} {result['cpname']}: {result['adults']}大 "
                  f"{nights[0]}~{nights[-1]} ({len(nights)}夜) {len(pds)} 筆 pds")
            promos = (order.get("promotion") or {}).get("discounts") or []
            if promos:
                total = sum(int(p.get("discount") or 0) for p in promos)
                result["promotion"] = {"discounts": promos, "total": total}
                print("[dry-run] 優惠: " + "; ".join(
                    f"{p.get('room')} {p.get('bk_date')} -NT${int(p.get('discount') or 0):,}"
                    for p in promos) + f" (共 NT${total:,})")
        else:
            result["status"] = "planned"
            print(f"[dry-run] cpid={cpid} {result['cpname']}: 待處理單 (不排住房)")
        if lu_composite:
            print(f"[dry-run] cpid={cpid} line_user_id={lu_composite}")
        return result

    # 2) 建單 (server 回 401 但仍建立; 以轉址 DMID 為準)
    r = session.get(f"{BASE}/demand/itemcreate?cpid={cpid}", timeout=mrq.DEFAULT_TIMEOUT)
    m = re.search(r"/demand/item/(\d+)", r.url)
    if not m:
        result["error"] = f"itemcreate 未取得 DMID (status={r.status_code}, url={r.url})"
        return result
    dmid = m.group(1)
    result["dmid"] = dmid
    result["url"] = f"{BASE}/demand/item/{dmid}"

    try:
        # 3) token + basicupdate
        r = session.get(f"{BASE}/demand/item/{dmid}", timeout=mrq.DEFAULT_TIMEOUT)
        tok = _token(r.text)
        if not tok:
            raise DemandError(f"item 頁 ({r.status_code}) 取不到防偽權杖。")
        now = _now()
        r = session.post(f"{BASE}/demand/basicupdate", data={
            "__RequestVerificationToken": tok, "CompanyID": cpid, "State": "0", "DMID": dmid,
            "CRUserID": CR_USER_ID, "CRUserName": CR_USER_NAME, "CRDate": now,
            "UPTDate": now, "UPTUserID": CR_USER_ID,
            "ExpiredTime": "", "Adult": str(result["adults"]), "Child": str(children),
            "Baby": str(babies), "Memo": memo},
            timeout=mrq.DEFAULT_TIMEOUT, headers={"X-Requested-With": "XMLHttpRequest"})
        if "資料已更新" not in r.text:
            raise DemandError(f"basicupdate 失敗: {r.status_code} {r.text[:120]!r}")

        # 4) contactupdate
        r = session.post(f"{BASE}/demand/contactupdate", data={
            "__RequestVerificationToken": tok, "CUNo": "0", "DMID": dmid, "DMContact": "1",
            "CUName": name, "Tel": tel, "CUID": "", "Birthday": "", "Tel2": "",
            "Fax": "", "Sex": "0", "Single": "0", "Email": "", "Memo": ""},
            timeout=mrq.DEFAULT_TIMEOUT, headers={"X-Requested-With": "XMLHttpRequest"})
        if "資料已更新" not in r.text:
            raise DemandError(f"contactupdate 失敗: {r.status_code} {r.text[:120]!r}")

        # 4.5) LineUserId 複合值 (民宿:userId); 失敗只記 warning 不挡已建成的單
        if lu_composite:
            ok_lu, err_lu = _set_line_user_id(session, dmid, lu_composite)
            result["line_user_id_ok"] = ok_lu
            if not ok_lu:
                result["line_user_id_error"] = err_lu
                print(f"[line_user_id] dmid={dmid} 寫入失敗: {err_lu}", file=sys.stderr)

        # 5) 住房訂房 (manual/no_rooms: 待處理單, 不排住房)
        if not rooms:
            result["status"] = "manual" if result["status"] == "manual" else "pending"
            result["error"] = "" if result["status"] == "manual" else ""
            return result
        pds = build_pds(cal, cpid, rooms)
        r = session.post(f"{BASE}/demand/roombookingsub",
                         data={"dmid": dmid, "pds": json.dumps(pds, ensure_ascii=False)},
                         timeout=mrq.DEFAULT_TIMEOUT,
                         headers={"X-Requested-With": "XMLHttpRequest"})
        try:
            body = r.json()
        except ValueError:
            body = {}
        if r.status_code != 200 or not (body.get("State") or 0) > 0:
            raise DemandError(f"roombookingsub 失敗: {r.status_code} {r.text[:200]!r}")
        result["status"] = "booked"
        # 6) 續住優惠 (MainProductBookingSub; 失敗 -> 備註補記待人工補過帳)
        discounts = (order.get("promotion") or {}).get("discounts") or []
        if discounts:
            try:
                ok, err, n = _add_promotions(session, cal.tok, group, discounts, dmid)
            except Exception as exc:  # noqa: BLE001 - 優惠例外不挡已建成的單
                ok, err, n = False, f"優惠過帳例外: {exc}", 0
            result["promotion"] = {
                "rows": n,
                "total": sum(int(p.get("discount") or 0) for p in discounts),
                "error": err}
            if not ok:
                try:
                    r = session.get(f"{BASE}/demand/item/{dmid}",
                                    timeout=mrq.DEFAULT_TIMEOUT)
                    tok2 = _token(r.text) or tok
                    now2 = _now()
                    session.post(f"{BASE}/demand/basicupdate", data={
                        "__RequestVerificationToken": tok2, "CompanyID": cpid,
                        "State": "0", "DMID": dmid, "CRUserID": CR_USER_ID,
                        "CRUserName": CR_USER_NAME, "CRDate": now2, "UPTDate": now2,
                        "UPTUserID": CR_USER_ID, "ExpiredTime": "",
                        "Adult": str(result["adults"]), "Child": str(children),
                        "Baby": str(babies),
                        "Memo": memo + f" (優惠 NT${result['promotion']['total']:,} 入帳失敗, 待人工補記)"},
                        timeout=mrq.DEFAULT_TIMEOUT,
                        headers={"X-Requested-With": "XMLHttpRequest"})
                except Exception as exc:  # noqa: BLE001
                    result["promotion"]["error"] += f"; 備註補記失敗: {exc}"
        return result
    except (DemandError, mrq.FreeRoomError) as exc:
        # 中途失敗: 同 session 尝试删除, 避免留半成品單
        result["error"] = str(exc)
        try:
            r = session.get(f"{BASE}/demand/itemdelete/{dmid}",
                            timeout=mrq.DEFAULT_TIMEOUT, allow_redirects=False)
            result["deleted"] = f"{r.status_code} {r.headers.get('Location') or ''}"
        except requests.RequestException:
            pass
        return result


# ---------- 對外主函式 ----------

def insert_demand(order: dict) -> dict:
    """建立需求單 (LINE 線上訂房入口)。

    order: {"name", "tel", "rooms": [{"date", "room_name"|"pdid", "qty"}],
            "property"/"cpid" (可選, 預設三家都找),
            "adults"(0=未報), "children", "babies", "source"("LINE"),
            "memo", "no_rooms", "dry_run",
            "line_user_id" (可選, LINE userId 或完整複合值「民宿:userId」;
                           建單成功後寫入 mgr Demand.LineUserId + Memo 雙保險),
            "promotion"({"discounts": [{"room", "qty", "discount", "bk_date",
            "per"(每間每晚折數, 可選), "nights"(折價夜數, 可選)]}, 可選續住優惠)}
    回傳 {"ok", "dry_run", "error", "demands": [...]} (結構見模組 docstring)。
    ok=True: 沒有 failed 群組 (manual/pending 属正常結果, 由呼叫端話術處理)。
    """
    name = str(order.get("name") or "").strip()
    tel = str(order.get("tel") or "").strip()
    if not name or not tel:
        return {"ok": False, "dry_run": bool(order.get("dry_run")),
                "error": "name/tel 不可為空", "demands": []}
    if not mrq.DEFAULT_TOKEN:
        return {"ok": False, "dry_run": bool(order.get("dry_run")),
                "error": "未提供 MGR_TOKEN (環境變數或 LineChatActions/.env)", "demands": []}

    session = requests.Session()
    session.headers.update({"User-Agent": mrq._UA,
                            "Cookie": f"{COOKIE_NAME}={mrq.DEFAULT_TOKEN}"})
    tok = mrq.DEFAULT_TOKEN
    cal = _Calendar(tok)

    try:
        groups = resolve_groups(order, cal)
    except (DemandError, mrq.AuthError, mrq.FreeRoomError, ValueError) as exc:
        return {"ok": False, "dry_run": bool(order.get("dry_run")),
                "error": f"房曆解析失敗: {exc}", "demands": []}

    demands = []
    for g in groups:
        demands.append(_create_one(session, g, order, cal, bool(order.get("dry_run"))))
    ok = not any(d["status"] == "failed" for d in demands)
    return {"ok": ok, "dry_run": bool(order.get("dry_run")),
            "error": "" if ok else "; ".join(d["error"] for d in demands if d["status"] == "failed"),
            "demands": demands}


# ---------- CLI ----------

def _parse_rooms_arg(specs: list) -> list:
    """--rooms DATE:ROOM[:QTY] ... -> rooms 清單 (房間名可含中文, 以冒號分隔)。"""
    out = []
    for spec in specs:
        parts = spec.split(":")
        if len(parts) == 2:
            out.append({"date": parts[0], "room_name": parts[1], "qty": 1})
        elif len(parts) == 3:
            out.append({"date": parts[0], "room_name": parts[1], "qty": int(parts[2])})
        else:
            raise SystemExit(f"錯誤: --rooms 格式 DATE:ROOM[:QTY], 收到 '{spec}'。")
    return out


def main(argv: list | None = None) -> int:
    p = argparse.ArgumentParser(description="mgr125 同業需求單建單 (LINE 線上訂房; 含住房)")
    p.add_argument("--property", help="民宿名稱 (藍海天晴/藍海風晴/飛樂米/遊澎湖); 預設三家房曆都找")
    p.add_argument("--cpid", help="公司編號 (直接指定, 優先於 --property)")
    p.add_argument("--rooms", nargs="+", help="逐夜指定: DATE:ROOM[:QTY] ... (ROOM 為房型名或 PDID)")
    p.add_argument("--rooms-json", help='rooms JSON 陣列: [{"date","room_name"|"pdid","qty"}]')
    p.add_argument("--name", required=True, help="訂位姓名 (CUName)")
    p.add_argument("--tel", required=True, help="連絡電話 (Tel)")
    p.add_argument("--adults", type=int, default=0, help="大人民數 (0=未報, 用房型人數)")
    p.add_argument("--children", type=int, default=0)
    p.add_argument("--babies", type=int, default=0)
    p.add_argument("--source", default="LINE", help="來源 (寫入備註; 預設 LINE)")
    p.add_argument("--memo", default="", help="額外備註")
    p.add_argument("--line-user-id", default="",
                   help="LINE userId (U...) 或完整複合值「民宿:userId」; 建單後寫入 Demand.LineUserId")
    p.add_argument("--no-rooms", action="store_true", help="只建需求單+聯絡人, 不排住房")
    p.add_argument("--promotion-json",
                   help='續住優惠 JSON: [{"room","qty","discount","bk_date"}...] 或 {"discounts":[...]}')
    p.add_argument("--dry-run", action="store_true", help="只印計畫, 不建單")
    p.add_argument("--json", action="store_true", help="輸出 JSON 結果 (程式呼叫用)")
    args = p.parse_args(argv)

    if args.rooms_json:
        rooms = json.loads(args.rooms_json)
    elif args.rooms:
        rooms = _parse_rooms_arg(args.rooms)
    elif not args.no_rooms:
        raise SystemExit("錯誤: 請用 --rooms DATE:ROOM[:QTY]... 或 --rooms-json (或 --no-rooms)。")
    else:
        rooms = []

    order = {"property": args.property or "", "cpid": args.cpid or "",
             "rooms": rooms, "name": args.name, "tel": args.tel,
             "adults": args.adults, "children": args.children, "babies": args.babies,
             "source": args.source, "memo": args.memo,
             "no_rooms": args.no_rooms, "dry_run": args.dry_run,
             "line_user_id": args.line_user_id}
    promo: dict | None = None
    if args.promotion_json:
        data = json.loads(args.promotion_json)
        promo = ({"discounts": data.get("discounts") or []} if isinstance(data, dict)
                 else {"discounts": data if isinstance(data, list) else []})
    order["promotion"] = promo or {"discounts": []}

    result = insert_demand(order)

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        if result.get("error"):
            print(f"[錯誤] {result['error']}", file=sys.stderr)
        for d in result.get("demands") or []:
            print(f"[{d['status']}] cpid={d['cpid']} {d.get('cpname', '')} "
                  f"{d['adults']}大 DMID={d['dmid'] or '-'} {d['url'] or ''}"
                  + (f" error={d['error']}" if d.get("error") else "")
                  + (f" line_user={d['line_user_id']}" if d.get("line_user_id") else "")
                  + (" line_user_ok=False" if d.get("line_user_id_ok") is False else ""))
    if not result.get("ok"):
        return 2 if result.get("error") and not result.get("demands") else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
