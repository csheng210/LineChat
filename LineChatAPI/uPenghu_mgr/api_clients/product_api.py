"""product_api.py -- 旅遊商品型錄/價格查詢客戶端 (svc125 Product + PriceTable + 型錄網頁)。

資料源:
  svc125  GET {base}/api/Product/GetProduct                       全型錄
          GET {base}/api/Product/GetProductByPDID/{pdid}          單筆
          GET {base}/api/PriceTable/GetPriceTableByPDID?cpid&pdid&year&forcpid
          GET {base}/api/PriceTable/GetPriceTableByCPID?cpid&year
  網頁  GET https://www.summer-blue.com/product/item/?pdid={pdid}
          人讀型錄 (每人起價/淡旺季平假日價/進退房/商品說明);
          樂商品常回 500 (如續住優惠 pdid=1867) -> fail-soft, 價格改用 PriceTable 補。

類別 (PDTypeID): 1=住宿 2=接送 3=交通(租車) 4=行程。
住宿只列三家民宿 cpid (1 藍海風晼 / 2 藍海天晴 / 105 飛米); 其餘類別不限。

用法 (LineChatAPI 目錄, 系統 Python312):
  python -m uPenghu_mgr.api_clients.product_api --dmid 52726 [--catalog] [--prices]
  python -m uPenghu_mgr.api_clients.product_api --all [--cpid 2]
"""
from __future__ import annotations

import argparse
import html as _html
import os
import re
import time

import requests

API_BASE = os.environ.get("MGR_SERVER_API_BASE", "http://svc125.u-penghu.tw:80").rstrip("/")
WEB_CATALOG_URL = os.environ.get("PRODUCT_WEB_CATALOG_URL",
                                 "https://www.summer-blue.com/product/item/?pdid=")
DEFAULT_TIMEOUT = 25.0
WEB_TIMEOUT = 20.0
CACHE_TTL = 600.0  # 秒: 型錄/價格表/網頁 共用記憶緩存
BNB_CPIDS = {1, 2, 105}  # 藍海風晼 / 藍海天晴 / 飛米
PDTYPE_GROUPS = {1: "住宿", 2: "接送", 3: "交通", 4: "行程"}
GROUP_ORDER = ["住宿", "接送", "交通", "行程"]
_KEEP_FIELDS = ("CPID", "CPName", "PDID", "PDName", "PDDesc", "PDTypeID", "PDTypeName",
                "PDOnline", "PDQueueable", "DepPDID", "DepPDName", "ExtPDID", "ExtPDName")


class ProductError(Exception):
    """svc125 / 型錄網頁 查詢或解析失敗。"""


def _get_json(path: str, params: dict | None = None, *, timeout: float = DEFAULT_TIMEOUT):
    url = API_BASE + path
    try:
        r = requests.get(url, params=params, timeout=timeout)
    except requests.RequestException as exc:
        raise ProductError(f"{path} 請求失敗: {exc}") from exc
    if r.status_code != 200:
        raise ProductError(f"{path} HTTP {r.status_code}")
    try:
        return r.json()
    except ValueError as exc:
        raise ProductError(f"{path} 非 JSON 回應") from exc


_cache: dict = {}  # key -> (ts, value)


def _cached(key: tuple, fn):
    now = time.time()
    hit = _cache.get(key)
    if hit and now - hit[0] < CACHE_TTL:
        return hit[1]
    val = fn()
    _cache[key] = (now, val)
    return val


def _trim_product(r: dict) -> dict:
    return {k: r.get(k) for k in _KEEP_FIELDS}


def fetch_all_products(*, cpid: int | None = None, pdtypeid: int | None = None,
                       online_only: bool = True, timeout: float = DEFAULT_TIMEOUT,
                       use_cache: bool = True) -> list:
    """功能二: 全型錄 (GetProduct)。住宿只留三家民宿; 可選 cpid/pdtypeid 過濹。"""
    def _load():
        rows = _get_json("/api/Product/GetProduct", timeout=timeout)
        return rows if isinstance(rows, list) else []
    rows = _cached(("all",), _load) if use_cache else _load()
    out = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        pt = r.get("PDTypeID")
        if online_only and not r.get("PDOnline"):
            continue
        if pdtypeid is not None and pt != pdtypeid:
            continue
        if cpid is not None and r.get("CPID") != cpid:
            continue
        if pdtypeid is None and pt == 1 and r.get("CPID") not in BNB_CPIDS:
            continue  # 住宿只三家民宿
        out.append(_trim_product(r))
    return out


def fetch_product(pdid: int, *, timeout: float = DEFAULT_TIMEOUT) -> dict | None:
    """單筆型錄 (GetProductByPDID); 没有回 None。"""
    rows = _get_json(f"/api/Product/GetProductByPDID/{int(pdid)}", timeout=timeout)
    if isinstance(rows, list):
        return _trim_product(rows[0]) if rows else None
    return _trim_product(rows) if isinstance(rows, dict) else None


def group_products(rows: list) -> dict:
    """型錄列 -> {住宿/接送/交通/行程/其他: [rows]}。"""
    groups = {g: [] for g in GROUP_ORDER}
    groups["其他"] = []
    for r in rows:
        groups[PDTYPE_GROUPS.get(r.get("PDTypeID")) or "其他"].append(r)
    return groups


def fetch_price_table(pdid: int, *, cpid: int | None = None, year: int | None = None,
                      forcpid: int | None = None, timeout: float = DEFAULT_TIMEOUT,
                      use_cache: bool = True) -> list:
    """單筆價格型錄 (PriceTable/GetPriceTableByPDID, query 參數)。"""
    params = {"pdid": int(pdid)}
    if cpid is not None:
        params["cpid"] = int(cpid)
    if year is not None:
        params["year"] = int(year)
    if forcpid is not None:
        params["forcpid"] = int(forcpid)

    def _load():
        rows = _get_json("/api/PriceTable/GetPriceTableByPDID", params=params, timeout=timeout)
        return rows if isinstance(rows, list) else []
    return _cached(("pt1", tuple(sorted(params.items()))), _load) if use_cache else _load()


def fetch_price_table_for_cpid(cpid: int, *, year: int | None = None,
                               timeout: float = DEFAULT_TIMEOUT,
                               use_cache: bool = True) -> dict:
    """整家價格表 -> {pdid: [rows]} (批次建 map, 避免 N 次單筆呼叫)。"""
    def _load():
        params = {"cpid": int(cpid)}
        if year is not None:
            params["year"] = int(year)
        rows = _get_json("/api/PriceTable/GetPriceTableByCPID", params=params, timeout=timeout)
        m: dict = {}
        for r in rows if isinstance(rows, list) else []:
            m.setdefault(int(r.get("PDID") or 0), []).append(r)
        return m
    return _cached(("ptc", int(cpid), year), _load) if use_cache else _load()


def _strip_tags(html_text: str) -> str:
    t = re.sub(r"<script.*?</script>", " ", html_text, flags=re.S | re.I)
    t = re.sub(r"<style.*?</style>", " ", t, flags=re.S | re.I)
    t = re.sub(r"<[^>]+>", " ", t)
    t = _html.unescape(t)
    return re.sub(r"\s+", " ", t)


def _parse_web_catalog(pdid: int, html_text: str) -> dict:
    """型錄網頁 → {ok, price_from, seasons[], checkin, checkout, weekday_def, desc}。"""
    txt = _strip_tags(html_text)
    out: dict = {"ok": True, "pdid": pdid, "error": ""}
    m = re.search(r"TWD\s*([\d,]+)\s*/\s*人", txt)
    out["price_from"] = int(m.group(1).replace(",", "")) if m else None
    seasons = []
    for m in re.finditer(r"(旺季|淡季)([^:：()]{0,20})[:：]\s*\(([^)]*)\)", txt):
        inside = m.group(3)
        s = {"label": (m.group(1) + (m.group(2) or "")).strip(), "range": (m.group(2) or "").strip()}
        hol = re.search(r"假日\s*([\d,]+)", inside)
        wd = re.search(r"平日\s*([\d,]+)", inside)
        nd = re.search(r"不分[^(]*?([\d,]+)", inside)
        if hol:
            s["holiday"] = int(hol.group(1).replace(",", ""))
        if wd:
            s["weekday"] = int(wd.group(1).replace(",", ""))
        if nd and not wd:
            s["weekday"] = s["holiday"] = int(nd.group(1).replace(",", ""))
        seasons.append(s)
    out["seasons"] = seasons
    m = re.search(r"進房[:：]\s*(\S+?)\s*[/／]\s*退房[:：]\s*(\S+)", txt)
    if m:
        out["checkin"], out["checkout"] = m.group(1), m.group(2)
    m = re.search(r"平假日定義[:：]\s*(.+?)(?:選擇方案|立即訂購|$)", txt)
    if m:
        out["weekday_def"] = m.group(1).strip()[:120]
    m = re.search(r"商品說明(.{0,300})", txt)
    if m:
        out["desc"] = m.group(1).strip()[:300]
    return out


def fetch_web_catalog(pdid: int, *, timeout: float = WEB_TIMEOUT, use_cache: bool = True) -> dict:
    """型錄網頁抓取+解析; 500/空頁 -> {ok:False, error} (fail-soft, 不抛錯)。"""
    def _load():
        url = WEB_CATALOG_URL + str(int(pdid))
        try:
            r = requests.get(url, timeout=timeout,
                             headers={"User-Agent": "Mozilla/5.0 (LineChat product_api)"})
        except requests.RequestException as exc:
            return {"ok": False, "pdid": int(pdid), "error": f"請求失敗: {exc}"}
        if r.status_code != 200 or not (r.text or "").strip():
            return {"ok": False, "pdid": int(pdid),
                    "error": f"HTTP {r.status_code} (樂/優惠類常見)"}
        return _parse_web_catalog(int(pdid), r.text)
    return _cached(("web", int(pdid)), _load) if use_cache else _load()


def fetch_demand_products(dmid: int, *, with_catalog: bool = False, with_prices: bool = False,
                          timeout: float = DEFAULT_TIMEOUT) -> dict:
    """功能一: 該需求單的住宿/接送/交通/行程商品 (ProductBK) 分組。

    with_prices: 每列補 PriceTable 型錄; with_catalog: 補網頁型錄 (fail-soft)。
    每列另帶 bk_date/start_time/end_time (ProductBK 的 BKDate/ActionSTime/ActionETime),
    並附 demand_info (需求單旅行日期/人數, fail-soft) 供計畫書錨定 Dn。
    """
    from . import demand_billing_api
    dmid = int(dmid)
    rows = demand_billing_api.fetch_productbk(dmid, timeout=timeout)
    cat = {int(r.get("PDID") or 0): r for r in fetch_all_products(timeout=timeout)}
    pt_cache = {c: fetch_price_table_for_cpid(c, timeout=timeout) for c in sorted(BNB_CPIDS)}
    groups = {g: [] for g in GROUP_ORDER}
    groups["其他"] = []
    bk_dates: list = []
    for r in rows:
        pt = int(r.get("PDTypeID") or 0)
        pdid = int(r.get("PDID") or 0)
        c = cat.get(pdid) or {}
        bk_date = _date10(r.get("BKDate"))
        if bk_date:
            bk_dates.append(bk_date)
        item = {
            "pdid": pdid,
            "pdname": r.get("PDName") or c.get("PDName") or "",
            "category": PDTYPE_GROUPS.get(pt) or "其他",
            "cpid": c.get("CPID"),
            "cpname": c.get("CPName") or "",
            "price": r.get("Price"),
            "price_special": r.get("PriceSpecial"),
            "price_name": r.get("PriceName") or "",
            "confirm_count": r.get("ConfirmCount"),
            "extend_value": r.get("ExtendValue") or "",
            "dep_pdname": c.get("DepPDName") or "",
            "ext_pdname": c.get("ExtPDName") or "",
            "desc": c.get("PDDesc") or "",
            "bk_date": bk_date,
            "start_time": _clock(r.get("ActionSTime")),
            "end_time": _clock(r.get("ActionETime")),
        }
        if with_prices:
            m = pt_cache.get(item.get("cpid")) or {}
            item["prices"] = m.get(pdid) or fetch_price_table(pdid, cpid=item.get("cpid"),
                                                             timeout=timeout)
        if with_catalog:
            item["web_catalog"] = fetch_web_catalog(pdid)
        groups[item["category"]].append(item)
    return {"dmid": dmid, "count": len(rows), "groups": groups,
            "demand_info": _fetch_demand_info(dmid, rows, bk_dates, timeout=timeout)}


def _date10(v) -> str:
    """date-time 字串 -> 'YYYY-MM-DD'; 非合法日期回傳 ''."""
    s = str(v or "")[:10]
    return s if re.match(r"^\d{4}-\d{2}-\d{2}$", s) else ""


def _clock(v) -> str:
    """ActionSTime/ActionETime -> 'HH:MM'; 'YYYY-MM-DD HH:MM' 取時間部分."""
    s = str(v or "").strip()
    if not s:
        return ""
    if " " in s:
        s = s.split(" ", 1)[1].strip()
    m = re.match(r"^(\d{1,2}):(\d{2})", s)
    return "{}:{:0>2}".format(int(m.group(1)), int(m.group(2))) if m else ""


def _fetch_demand_info(dmid: int, rows: list, bk_dates: list, *,
                       timeout: float = DEFAULT_TIMEOUT) -> dict:
    """需求單基本資料 (旅行日期/人數): /api/Demand 查詢, 失敗 fail-soft.

    travel_start/end 缺值時以明細 BKDate 範圍回退。
    """
    contact = str(rows[0].get("ContactName") or "") if rows else ""
    info: dict = {"contact": contact}
    try:
        from . import demand_billing_api
        d = demand_billing_api.fetch_demand(dmid, contact, timeout=timeout) or {}
    except Exception:  # noqa: BLE001 - 基本資料失敗不擋商品清單
        d = {}
    info["travel_start"] = _date10(d.get("TravelStart"))
    info["travel_end"] = _date10(d.get("TravelEnd"))
    for k in ("Adult", "Child", "Baby", "StateName"):
        v = d.get(k)
        if v not in (None, ""):
            info["state_name" if k == "StateName" else k.lower()] = v
    if not info["travel_start"] and bk_dates:
        info["travel_start"] = min(bk_dates)
    if not info["travel_end"] and bk_dates:
        info["travel_end"] = max(bk_dates)
    return info


def format_demand_report(result: dict) -> str:
    lines = [f"== 需求單 #{result['dmid']} 商品清單 ({result['count']} 列) =="]
    for g in GROUP_ORDER + ["其他"]:
        items = (result["groups"].get(g) or [])
        if not items:
            continue
        lines.append(f"-- {g} --")
        for it in items:
            cc = f" x{it['confirm_count']}" if it.get("confirm_count") else ""
            lines.append(f"  [{it['pdid']}] {it['pdname']} ({it['cpname'] or '?'}) "
                         f"{it['price']} {it['price_name']}{cc}")
    return "\n".join(lines)


def format_catalog_report(groups: dict) -> str:
    lines = ["== 型錄分組 =="]
    for g in GROUP_ORDER + ["其他"]:
        rows = groups.get(g) or []
        lines.append(f"-- {g} ({len(rows)}) --")
        for r in rows:
            lines.append(f"  [{r.get('PDID')}] {r.get('CPName')} {r.get('PDName')}")
    return "\n".join(lines)


def main(argv=None):
    from uPenghu_mgr.libs.envfile import load_env_file
    load_env_file()
    ap = argparse.ArgumentParser(description="旅遊商品型錄/價格查詢")
    ap.add_argument("--dmid", type=int, default=0, help="功能一: 需求單商品清單")
    ap.add_argument("--all", action="store_true", help="功能二: 全型錄分組")
    ap.add_argument("--cpid", type=int, default=None, help="品牌編號過濹")
    ap.add_argument("--catalog", action="store_true", help="功能一補網頁型錄")
    ap.add_argument("--prices", action="store_true", help="功能一補價格型錄")
    args = ap.parse_args(argv)
    if args.dmid:
        res = fetch_demand_products(args.dmid, with_catalog=args.catalog,
                                    with_prices=args.prices)
        print(format_demand_report(res))
    else:
        rows = fetch_all_products(cpid=args.cpid)
        print(format_catalog_report(group_products(rows)))
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(main())
