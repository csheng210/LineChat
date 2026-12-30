"""demand_billing_api.py -- 需求單消費明細查詢 (svc125 Web API, 免 token).

輸入 dmid, 組出該需求單的完整消費明細: 住宿/接送/租車/加購各組小計、
折價列、總計、已付流水與未付尾款。

資料來源 (皆為 svc125 Web API):
  GET {base}/api/productbk/GetProductBK_ByDMID?dmid=<dmid>
      ProductBK 明細, 一列 = 某產品 x 某日期 x ConfirmCount 數量.
  GET {base}/api/PayFlow/GetPayFlowByDMID/<dmid>
      付款流水 (FName 名稱 / FToMoney 金額 / FFromAccName -> FToAccName).
  GET {base}/api/Demand?type=0&ids=&keyword=<聯絡人首字>&qfrom=&qto=
      需求單基本資料 (ContactName/Tel, TravelStart/End, PayTotal, PayIn, StateName...).
      注意: keyword/qfrom/qto 三欄必填且不可為空, 故以明細列的聯絡人首字 +
      入住年份前後一年當查詢條件, 再於客戶端以 DMID 精確比對。

金額口徑:
  住宿/接送/加購: 每列 = Price × ConfirmCount
  租車 (PDTypeID=3): 每列 = Price × ConfirmCount × ExtendValue(天數)
    (mgr 的 PayTotal 對租車只算 Price×台數、不乘天數, 故另留 sys_total 對照欄)
  PayIn = Σ PayFlow 收入方向金額 (需求單帳號 -> 民宿帳號 = 收入; 反向 = 退款)

CLI:
  python -m uPenghu_mgr.api_clients.demand_billing_api --dmid 52136
  python -m uPenghu_mgr.api_clients.demand_billing_api --dmid 52136 --json
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import os

import requests

# 端點 base: 與 order_api 共用 MGR_SERVER_API_BASE (.env 由 envfile 啟動時載入)。
# 實測 svc125 的 8080 port 对外 TCP 不通, 80 正常, 故預設用 80。
API_BASE = os.environ.get("MGR_SERVER_API_BASE", "http://svc125.u-penghu.tw:80").rstrip("/")
DEFAULT_TIMEOUT = float(os.environ.get("MGR_SERVER_API_TIMEOUT", "20"))

# ProductBK.PDTypeID 的產品類別名稱 (mgr 目錄: 1=住宿 2=接送 3=租車 4=加購/優惠; 顯示名用「行程」)
PDTYPE_NAMES = {1: "住宿", 2: "接送", 3: "租車", 4: "行程"}


class DemandBillingError(RuntimeError):
    """呼叫 svc125 Web API 或解析資料失敗時拋出."""


def _get_json(path: str, params: dict | None, *, timeout: float) -> list[dict]:
    """GET svc125 端點並回傳 list[dict]; 非 200 / 非陣列 / 網路失敗都拋錯."""
    url = API_BASE + path
    try:
        resp = requests.get(url, params=params, timeout=timeout)
    except requests.RequestException as exc:
        raise DemandBillingError(f"呼叫 API 失敗 ({path}): {exc}") from exc
    if resp.status_code != 200:
        raise DemandBillingError(f"API 回傳 {resp.status_code} ({path}): {resp.text[:200]}")
    try:
        data = resp.json()
    except ValueError as exc:
        raise DemandBillingError(f"API 回傳不是合法 JSON ({path})") from exc
    if not isinstance(data, list):
        raise DemandBillingError(f"API 預期回傳陣列, 實得 {type(data).__name__} ({path})")
    return data


def fetch_productbk(dmid: int, *, timeout: float = DEFAULT_TIMEOUT) -> list[dict]:
    """取得該需求單的所有 ProductBK 明細列 (無訂房時回傳空陣列)."""
    return _get_json("/api/productbk/GetProductBK_ByDMID", {"dmid": int(dmid)}, timeout=timeout)


def fetch_payflow(dmid: int, *, timeout: float = DEFAULT_TIMEOUT) -> list[dict]:
    """取得該需求單的所有付款流水."""
    return _get_json(f"/api/PayFlow/GetPayFlowByDMID/{int(dmid)}", None, timeout=timeout)


def fetch_demand(dmid: int, contact: str = "", *, timeout: float = DEFAULT_TIMEOUT) -> dict | None:
    """用 /api/Demand 查需求單基本資料; 查不到回傳 None.

    keyword 必填: 用聯絡人名稱首字當線索, 再以 DMID 客戶端精確比對。
    qfrom/qto 必填: 以 BKDate 年份前後一年當區間。
    """
    year = _dt.date.today().year
    params = {
        "type": "0",
        "ids": str(int(dmid)),
        "keyword": (contact or "")[:1] or "　",
        "qfrom": f"{year - 1}-01-01",
        "qto": f"{year + 1}-12-31",
        # lineuserid 必填 (svc125): none = 不過濾
        "lineuserid": "none",
    }
    try:
        rows = _get_json("/api/Demand", params, timeout=timeout)
    except DemandBillingError:
        # keyword 猜錯 (例如聯絡人是罕見字) 時不整支中斷: 明細與付款流水仍可獨立成報。
        return None
    for r in rows:
        if int(r.get("DMID") or 0) == int(dmid):
            return r
    return None


def _int(v) -> int:
    try:
        return int(float(v or 0))
    except (TypeError, ValueError):
        return 0


def _date10(v) -> str:
    return str(v or "")[:10]


RENTAL_PDTYPES = {3}  # 租車: 小計要乘 ExtendValue 天數


def _ev_days(row: dict) -> int:
    """租車列的 ExtendValue = 租在天數 (數字字串); 接送列是 JSON 物件 -> 1."""
    try:
        d = int(float(str(row.get("ExtendValue") or "").strip()))
        return d if d > 0 else 1
    except ValueError:
        return 1


def _paid_amount(flows: list[dict]) -> tuple[int, int]:
    """(已收, 退款): 需求單帳號 -> 其他帳號 = 收入; 其他 -> 需求單帳號 = 退款."""
    paid = refunded = 0
    for f in flows:
        money = _int(f.get("FToMoney"))
        src = str(f.get("FFromAccName") or "")
        dst = str(f.get("FToAccName") or "")
        if "需求單" in src and "需求單" not in dst:
            paid += money
        elif "需求單" in dst:
            refunded += money
        else:
            paid += money  # 看不出方向時保守計入收入, 明細仍逐筆列出供核對
    return paid, refunded


def build_billing_summary(dmid: int, *, timeout: float = DEFAULT_TIMEOUT,
                          include_demand: bool = True) -> dict:
    """組出需求單消費明細的結構化 dict (金額全部確定性計算, 不交給模型)."""
    dmid = int(dmid)
    rows = fetch_productbk(dmid, timeout=timeout)
    flows = fetch_payflow(dmid, timeout=timeout)

    contact = str(rows[0].get("ContactName") or "") if rows else ""
    demand = fetch_demand(dmid, contact, timeout=timeout) if (include_demand and rows) else None

    summary: dict = {
        "dmid": dmid,
        "error": "",
        "contact": contact or (demand or {}).get("ContactName", ""),
        "tel": (demand or {}).get("ContactTel") or (rows[0].get("ContactTel") if rows else "") or "",
        "company": (demand or {}).get("CompanyName") or (rows[0].get("CPName") if rows else "") or "",
        "cpid": _int((demand or {}).get("CompanyID") or (rows[0].get("CPID") if rows else 0)),
        "adult": _int((demand or {}).get("Adult")),
        "child": _int((demand or {}).get("Child")),
        "baby": _int((demand or {}).get("Baby")),
        "travel_start": _date10((demand or {}).get("TravelStart")) or (
            min((_date10(r.get("BKDate")) for r in rows), default="")),
        "travel_end": _date10((demand or {}).get("TravelEnd")) or (
            max((_date10(r.get("BKDate")) for r in rows), default="")),
        "state_name": (demand or {}).get("StateName", ""),
        "cr_date": str((demand or {}).get("CRDate") or ""),
        "pay_total": _int((demand or {}).get("PayTotal")),
        "pay_in": _int((demand or {}).get("PayIn")),
    }

    # 明細分組: (PDTypeID, PDName, PriceName) -> 數量/單價/小計.
    # 租車小計含天數 (Price × 台數 × ExtendValue); 另記 subtotal_noday 供與 PayTotal 對照.
    buckets: dict[tuple, dict] = {}
    for r in rows:
        pt = _int(r.get("PDTypeID"))
        key = (pt, str(r.get("PDName") or f"PDID:{r.get('PDID')}"), str(r.get("PriceName") or ""))
        qty = _int(r.get("ConfirmCount"))
        days = _ev_days(r) if pt in RENTAL_PDTYPES else 1
        b = buckets.setdefault(key, {"qty": 0, "unit": _int(r.get("Price")), "subtotal": 0,
                                     "subtotal_noday": 0, "lines": 0, "days": days,
                                     "prices": {_int(r.get("Price"))}})
        b["qty"] += qty
        b["subtotal"] += _int(r.get("Price")) * qty * days
        b["subtotal_noday"] += _int(r.get("Price")) * qty
        b["prices"].add(_int(r.get("Price")))
        b["lines"] += 1

    groups: dict[str, list] = {}
    for (pt, name, price_name), b in sorted(buckets.items(), key=lambda kv: (kv[0][0], kv[0][1])):
        groups.setdefault(PDTYPE_NAMES.get(pt, f"其他#{pt}"), []).append(
            {"name": name, "price_name": price_name, "unit_price": b["unit"],
             "qty": b["qty"], "days": b["days"], "lines": b["lines"],
             "unit_varied": len(b["prices"]) > 1,
             "subtotal": b["subtotal"], "subtotal_noday": b["subtotal_noday"]})
    summary["groups"] = [
        {"type": gtype, "items": items, "subtotal": sum(i["subtotal"] for i in items)}
        for gtype, items in groups.items()]

    total = sum(i["subtotal"] for g in summary["groups"] for i in g["items"])
    sys_total = sum(i["subtotal_noday"] for g in summary["groups"] for i in g["items"])
    summary["total"] = total            # 含租車天數的應收合計
    summary["sys_total"] = sys_total    # mgr PayTotal 口徑 (租車不乘天數)
    summary["discount_total"] = sum(i["subtotal"] for g in summary["groups"] for i in g["items"]
                                    if i["subtotal"] < 0)
    # 與 Demand.PayTotal 交叉比對: sys_total 才是一致的口徑; total 差異來自租車天數
    mismatch = ""
    if demand is not None and summary["pay_total"] and sys_total != summary["pay_total"]:
        mismatch = f"明細合計 (租車不乘天數) {sys_total} 與需求單 PayTotal {summary['pay_total']} 不一致"
    summary["total_mismatch"] = mismatch
    if total != sys_total:
        summary["rental_days_note"] = (
            f"租車天數已計入: 應收合計 {total}, mgr PayTotal 口徑 {sys_total} "
            f"(差額 {total - sys_total} 來自租車天數)")

    paid, refunded = _paid_amount(flows)
    summary["paid"] = paid
    summary["refunded"] = refunded
    summary["net_paid"] = paid - refunded
    summary["balance"] = total - (paid - refunded)
    summary["pay_flows"] = [
        {"date": _date10(f.get("FToDate")) or _date10(f.get("FFromDate")),
         "name": str(f.get("FName") or ""), "money": _int(f.get("FToMoney")),
         "from": str(f.get("FFromAccName") or ""), "to": str(f.get("FToAccName") or "")}
        for f in flows]

    if not rows:
        summary["error"] = f"需求單 {dmid} 沒有 ProductBK 明細 (可能尚未成立訂單或 dmid 不存在)"
    return summary


def format_report(data: dict, *, mode: str = "detail") -> str:
    """把 build_billing_summary 的 dict 轉成 LINE 友善的純文字消費明細.

    mode="detail" (模式一): 分組小計 + 總計 + 已付 + 尾款/超付 (已實作)。
    mode="per_person" (模式二): 每人分攤呈現, 規則見 docs/消費明細人頭分攤規則.md,
    待「小孩真實歲數」資料完善後實作。
    """
    if mode == "per_person":
        raise NotImplementedError(
            "模式二(每人分攤)待小孩真實歲數資料完善後實作, "
            "規則見 uPenghu_mgr/docs/消費明細人頭分攤規則.md")
    if data.get("error"):
        return f"查詢結果: {data['error']}"
    lines: list[str] = []
    co = data.get("company") or f"公司{data.get('cpid')}"
    lines.append(f"需求單 #{data['dmid']} {co}")
    who = data.get("contact") or "(未知旅客)"
    tel = f" ({data['tel']})" if data.get("tel") else ""
    lines.append(f"旅客: {who}{tel}")
    stay = ""
    if data.get("travel_start"):
        stay = f"{data['travel_start']} ~ {data.get('travel_end') or '?'}"
        nights = ""
        try:
            d0 = _dt.date.fromisoformat(data["travel_start"])
            d1 = _dt.date.fromisoformat(data.get("travel_end") or "")
            nights = f" ({(d1 - d0).days} 晚)"
        except ValueError:
            pass
        stay += nights
    guests = ""
    if any(data.get(k) for k in ("adult", "child", "baby")):
        guests = f" | 大人{data.get('adult', 0)} 小孩{data.get('child', 0)} 嬰兒{data.get('baby', 0)}"
    state = f" | 狀態: {data['state_name']}" if data.get("state_name") else ""
    if stay or guests or state:
        lines.append((stay + guests + state).lstrip(" |"))

    for g in data.get("groups", []):
        lines.append(f"--- {g['type']} ---")
        for i in g["items"]:
            pn = f" [{i['price_name']}]" if i["price_name"] else ""
            unit = i["unit_price"]
            if i.get("unit_varied"):
                # 同組內各列單價不同 (例: 免費接送+付費接送): 只顯示小計, 避免誤導的 qty x unit
                lines.append(f"· {i['name']}{pn}: {i['qty']} 筆, 小計 {i['subtotal']} (單價不一)")
            elif i.get("days", 1) > 1:
                lines.append(f"· {i['name']}{pn}: {i['qty']} x {unit} x {i['days']}天 = {i['subtotal']}")
            else:
                lines.append(f"· {i['name']}{pn}: {i['qty']} x {unit} = {i['subtotal']}")
        lines.append(f"小計: {g['subtotal']}")

    lines.append("--- 合計 ---")
    disc = data.get("discount_total", 0)
    if disc:
        lines.append(f"含優惠折價: {disc}")
    lines.append(f"總計: {data.get('total', 0)}")
    if data.get("rental_days_note"):
        lines.append(f"({data['rental_days_note']})")
    bal = data.get("balance")
    if data.get("paid") or data.get("refunded"):
        pay_line = f"已付: {data.get('paid', 0)}"
        if data.get("refunded"):
            pay_line += f" | 退款: -{data['refunded']} | 淨付: {data.get('net_paid', 0)}"
        if bal is not None:
            if bal > 0:
                pay_line += f" | 未付尾款: {bal}"
            elif bal < 0:
                pay_line += f" | 超付: {-bal}"
            else:
                pay_line += " | 已結清"
        lines.append(pay_line)
    if data.get("pay_flows"):
        lines.append("付款紀錄:")
        for f in data["pay_flows"]:
            lines.append(f"· {f['date']} {f['name']} {f['money']} ({f['from']} -> {f['to']})")
    if data.get("total_mismatch"):
        lines.append(f"注意: {data['total_mismatch']}")
    return "\n".join(lines)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="需求單消費明細查詢")
    ap.add_argument("--dmid", type=int, required=True, help="需求單 DMID")
    ap.add_argument("--json", action="store_true", help="輸出結構化 JSON")
    ap.add_argument("--no-demand", action="store_true", help="不查 /api/Demand (只看明細與付款)")
    args = ap.parse_args()
    result = build_billing_summary(args.dmid, include_demand=not args.no_demand)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(format_report(result))
