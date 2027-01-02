"""demand_api.py -- 查詢「目前需求單」(u-penghu 管理站 mgr125).

目標端點 (需求單清單頁):
  GET http://mgr125.u-penghu.tw/Demand/ListNew

驗證方式:
  該站以 Bearer token 保護 (/Demand/ListNew 回 WWW-Authenticate: Bearer)。
  本模組同時附上 `Authorization: Bearer <token>` 與 Cookie `PenghuLookAccessToken=<token>`
  兩種, 兼容不同設定。token 預設值可用環境變數覆寫。

註: 若 token 過期/無效會得到 401 (invalid_token) 或被導向 /Account/Login;
    本模組會把它轉成清楚的 AuthError 訊息。真正的資料若由 SPA 另打的 XHR API
    提供, 把 DEMAND_URL 換成該端點即可, 其餘不用改。

CLI:
  python -m uPenghu_mgr.api_clients.demand_api --token <TOKEN>
  python -m uPenghu_mgr.api_clients.demand_api --probe      # 只看狀態/標頭, 方便除錯
  python -m uPenghu_mgr.api_clients.demand_api --keyword 洪國軒        # 關鍵字查詢 (姓名/電話)
  python -m uPenghu_mgr.api_clients.demand_api --keyword 洪國軒 --json # 結構化輸出
  python -m uPenghu_mgr.api_clients.demand_api --name 洪國軒 --tel 0972726530  # 姓名+電話雙條件 (交集)
"""
from __future__ import annotations

import argparse
import html
import json
import os
import re
import sys

import requests

DEFAULT_URL = os.environ.get("MGR_DEMAND_URL", "http://mgr125.u-penghu.tw/Demand/ListNew")
# 關鍵字查詢頁 (mgr 站內搜尋, 比對欄位: 聯絡人姓名 / 電話; 不含備註)
KEYWORD_URL = os.environ.get("MGR_DEMAND_KEYWORD_URL", "http://mgr125.u-penghu.tw/demand/listkeyword")
# token 請写在 LineChatAPI/.env 的 MGR_DEMAND_TOKEN (或設真實環境變數 / --token 覆寫):
TOKEN_PLACEHOLDER = ""
DEFAULT_TOKEN = os.environ.get("MGR_TOKEN", "") or TOKEN_PLACEHOLDER
DEFAULT_TIMEOUT = float(os.environ.get("MGR_DEMAND_TIMEOUT", "25"))
COOKIE_NAME = "PenghuLookAccessToken"

_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) demand-client/1.0"


class AuthError(RuntimeError):
    """token 無效/過期, 或被導向登入頁時拋出."""


class DemandError(RuntimeError):
    """其他抓取/解析失敗."""


def build_headers(token: str) -> dict[str, str]:
    h = {
        "User-Agent": _UA,
        "Accept": "application/json, text/html;q=0.9, */*;q=0.8",
    }
    if token:
        #h["Authorization"] = f"Bearer {token}"
        h["Cookie"] = f"{COOKIE_NAME}={token}"
    return h


def _looks_logged_in(resp: requests.Response) -> bool:
    final = (resp.url or "").lower()
    return "account/login" not in final


def fetch(token: str = "", url: str = DEFAULT_URL, *, timeout: float = DEFAULT_TIMEOUT) -> requests.Response:
    """對端點發 GET, 回原始 Response (呼叫端決定要 json 或 text)。

    token/URL 留空時改用模組層預設(環境變數)。
    """
    token = token or DEFAULT_TOKEN
    url = url or DEFAULT_URL
    if not token:
        raise AuthError("未提供 token (請用 --token 或環境變數 MGR_DEMAND_TOKEN)")
    try:
        resp = requests.get(url, headers=build_headers(token), timeout=timeout, allow_redirects=True)
    except requests.RequestException as exc:
        raise DemandError(f"請求失敗: {exc}") from exc

    if resp.status_code == 401:
        www = resp.headers.get("WWW-Authenticate", "")
        raise AuthError(f"取得 401 (token 可能過期/無效)。WWW-Authenticate={www!r}")
    if resp.status_code in (403,):
        raise AuthError("取得 403 Forbidden (權限不足或 token 不符此端點)")
    if not _looks_logged_in(resp):
        raise AuthError(f"被導向登入頁 ({resp.url}), 代表 token 未通過驗證或已過期")
    if resp.status_code != 200:
        raise DemandError(f"HTTP {resp.status_code}: {resp.text[:200]}")
    return resp


def get_demand_json(token: str = "", url: str = DEFAULT_URL, *, timeout: float = DEFAULT_TIMEOUT):
    """回傳解析後的 JSON (若端點回的是 JSON)。非 JSON 時回 None 讓呼叫端改用 text。"""
    resp = fetch(token, url, timeout=timeout)
    try:
        return resp.json()
    except ValueError:
        return None


def summarize(data) -> str:
    """對常见需求單結構做通用摘要 (陣列 -> 逐筆; dict -> 鍵值)。未知欄位原樣呈現。"""
    if data is None:
        return "（端點不是 JSON; 請改用 --raw 看 HTML, 或提供真正的資料端點）"
    rows = data if isinstance(data, list) else data.get("data") or data.get("items") or data.get("rows") or [data]
    if not isinstance(rows, list):
        return json.dumps(data, ensure_ascii=False, indent=2)
    out = [f"需求單筆數: {len(rows)}"]
    for i, r in enumerate(rows, 1):
        if isinstance(r, dict):
            brief = ", ".join(f"{k}={r[k]}" for k in list(r.keys())[:8])
            out.append(f"{i}. {brief}")
        else:
            out.append(f"{i}. {r}")
    return "\n".join(out)


_ROW_RE = re.compile(r"<tr[^>]*>(.*?)</tr>", re.S)
_DMID_RE = re.compile(r'/demand/item/(\d+)')
_TD_RE = re.compile(r"<td[^>]*>(.*?)</td>", re.S)
_TAG_RE = re.compile(r"<[^>]+>")
_NAME_RE = re.compile(r'<a href="/demand/item/\d+">([^<]*)</a>')
_TEL_RE = re.compile(r'<a href="tel:([^"]*)"')
_LINEUID_TD_RE = re.compile(r'<td[^>]*\blineuserid="([^"]*)"')
_CR_RE = re.compile(r"^(.*?)(\d{4}/\d{2}/\d{2} \d{2}:\d{2})")


def parse_keyword_results(html_text: str) -> list[dict]:
    """解析 /demand/listkeyword 結果頁 -> list[dict] (純函式, 可離線測試).

    每列欄位: 聯絡資訊(姓名+電話) / 執行期間 / 所屬公司 / 建立資訊 /
    已付(應付) / 天數(狀態) / 動作。頁面 CJK 為 &#x...; entity, 先 unescape。
    lineuserid: mgr 在第一格 td(聯絡資訊)加 lineuserid 屬性(複合值, 未連結為空);
    舊頁無此屬性時回空字串(向後相容)。
    """
    text = html.unescape(html_text or "")
    rows: list[dict] = []
    for m in _ROW_RE.finditer(text):
        raw = m.group(1)
        dm = _DMID_RE.search(raw)
        if not dm:
            continue  # 表頭列或其他列
        cells = _TD_RE.findall(raw)
        if len(cells) < 6:
            continue
        name_m = _NAME_RE.search(raw)
        tel_m = _TEL_RE.search(raw)
        dates = [d.replace("/", "-") for d in re.findall(r"(\d{4}/\d{2}/\d{2})", cells[1])]
        pay_cell = _TAG_RE.sub("", cells[4]).strip()
        crd_cell = _TAG_RE.sub("", cells[5]).strip()
        pay_m = re.search(r"(\d+)\s*\((\d+)\)", pay_cell)
        crd_m = re.search(r"(\d+)\s*\(([^)]*)\)", crd_cell)
        cr_m = _CR_RE.match(_TAG_RE.sub("", cells[3]).strip())
        lu_m = _LINEUID_TD_RE.search(raw)
        rows.append({
            "dmid": int(dm.group(1)),
            "contact": (name_m.group(1).strip() if name_m else ""),
            "lineuserid": (lu_m.group(1).strip() if lu_m else ""),
            "tel": (tel_m.group(1).strip() if tel_m else ""),
            "start": dates[0] if len(dates) > 0 else "",
            "end": dates[1] if len(dates) > 1 else "",
            "company": _TAG_RE.sub("", cells[2]).strip(),
            "cr_user": (cr_m.group(1).strip() if cr_m else ""),
            "cr_date": (cr_m.group(2) if cr_m else ""),
            "paid": int(pay_m.group(1)) if pay_m else None,
            "pay_total": int(pay_m.group(2)) if pay_m else None,
            "cr_days": int(crd_m.group(1)) if crd_m else None,
            "state": (crd_m.group(2).strip() if crd_m else ""),
        })
    return rows


def fetch_keyword_page(keyword: str, token: str = "", *,
                       timeout: float = DEFAULT_TIMEOUT, url: str = KEYWORD_URL) -> requests.Response:
    """GET /demand/listkeyword?keyword=... 並回原始 Response (含驗證失敗處理)."""
    token = token or DEFAULT_TOKEN
    if not token:
        raise AuthError("未提供 token (請用 --token 或環境變數 MGR_TOKEN)")
    try:
        resp = requests.get(url, params={"keyword": keyword}, headers=build_headers(token),
                            timeout=timeout, allow_redirects=True)
    except requests.RequestException as exc:
        raise DemandError(f"請求失敗: {exc}") from exc
    if resp.status_code == 401:
        raise AuthError(f"取得 401 (token 可能過期/無效)。WWW-Authenticate={resp.headers.get('WWW-Authenticate', '')!r}")
    if not _looks_logged_in(resp):
        raise AuthError(f"被導向登入頁 ({resp.url}), token 未通過驗證或已過期")
    if resp.status_code != 200:
        raise DemandError(f"HTTP {resp.status_code}: {resp.text[:200]}")
    return resp


def search_demands(keyword: str, *, token: str = "",
                   timeout: float = DEFAULT_TIMEOUT) -> list[dict]:
    """以關鍵字 (姓名/電話) 搜尋需求單, 回傳結構化列清單.

    注意: mgr 站的關鍵字比對欄位只有聯絡人姓名與電話, 不含備註。
    """
    keyword = (keyword or "").strip()
    if not keyword:
        raise DemandError("keyword 不可為空")
    resp = fetch_keyword_page(keyword, token, timeout=timeout)
    return parse_keyword_results(resp.text)


def _norm_tel(value: str) -> str:
    """電話正規化: 只留數字 (mgr 存的電話有 0972-726-530 / 0972726530 等寫法)."""
    return re.sub(r"\D", "", str(value or ""))


def search_demands_by_name_and_tel(name: str, tel: str, *, token: str = "",
                                   timeout: float = DEFAULT_TIMEOUT) -> list[dict]:
    """姓名 + 電話雙條件搜尋: 先搜姓名、再搜電話, 取兩輪結果的 dmid 交集.

    兩條件都成立 (兩輪搜尋都回傳該需求單) 才會出現在結果; 結果列以姓名搜尋
    的列優先, 缺的再用電話搜尋的列補。由新到舊照 dmid 遞減排序。
    """
    name = (name or "").strip()
    tel = (tel or "").strip()
    if not name or not tel:
        raise DemandError("name 與 tel 皆不可為空")
    rows_name = search_demands(name, token=token, timeout=timeout)
    rows_tel = search_demands(tel, token=token, timeout=timeout)
    ids_both = {r["dmid"] for r in rows_name} & {r["dmid"] for r in rows_tel}
    merged: dict[int, dict] = {}
    for r in rows_name + rows_tel:
        if r["dmid"] in ids_both and r["dmid"] not in merged:
            merged[r["dmid"]] = r
    return [merged[k] for k in sorted(ids_both, reverse=True)]

def format_keyword_report(keyword: str, rows: list[dict]) -> str:
    """把搜尋結果轉成純文字列表 (CLI/LLM 用)."""
    if not rows:
        return f"關鍵字 \"{keyword}\": 没有符合的需求單"
    lines = [f"關鍵字 \"{keyword}\": {len(rows)} 筆"]
    for i, r in enumerate(rows, 1):
        pay = ""
        if r.get("paid") is not None:
            pay = f" 已付{r['paid']}/應付{r['pay_total']}"
        stay = ""
        if r.get("start") and not r["start"].startswith("0001"):
            stay = f" {r['start']}~{r['end']}"
        lines.append(
            f"{i}. #{r['dmid']} {r['contact']} ({r['tel']}) {r['company']}"
            f"{stay}{pay} 狀態:{r['state']}")
    return "\n".join(lines)


def probe(token: str = "", url: str = DEFAULT_URL, *, timeout: float = DEFAULT_TIMEOUT) -> dict:
    """不拋錯的診斷: 回傳 status / content-type / www-authenticate / 最終 url / 前 200 字。"""
    token = token or DEFAULT_TOKEN
    try:
        resp = requests.get(url, headers=build_headers(token), timeout=timeout, allow_redirects=True)
        body = (resp.text or "")[:200]
        return {
            "status": resp.status_code,
            "content_type": resp.headers.get("Content-Type"),
            "www_authenticate": resp.headers.get("WWW-Authenticate"),
            "final_url": resp.url,
            "body_head": body,
        }
    except requests.RequestException as exc:
        return {"error": str(exc)}


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="查詢目前需求單 (u-penghu 管理站)")
    p.add_argument("--token", default=DEFAULT_TOKEN, help="Bearer/Cookie 用的 token (或設 MGR_DEMAND_TOKEN)")
    p.add_argument("--url", default=DEFAULT_URL, help="端點 URL (預設 /Demand/ListNew; 可換成真正資料端點)")
    p.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT)
    p.add_argument("--raw", action="store_true", help="直接輸出原始回應文字 (HTML/JSON)")
    p.add_argument("--probe", action="store_true", help="診斷模式: 顯示狀態碼與標頭, 不拋錯")
    p.add_argument("--keyword", default="", help="關鍵字查詢 (比對聯絡人姓名/電話): /demand/listkeyword")
    p.add_argument("--name", default="", help="雙條件搜尋: 姓名 (需與 --tel 同用)")
    p.add_argument("--tel", default="", help="雙條件搜尋: 電話 (需與 --name 同用)")
    p.add_argument("--json", action="store_true", help="關鍵字查詢時輸出結構化 JSON")
    args = p.parse_args(argv)

    if args.name or args.tel:
        if not (args.name and args.tel):
            print("--name 與 --tel 需一起使用", file=sys.stderr)
            return 2
        try:
            rows = search_demands_by_name_and_tel(args.name, args.tel, token=args.token,
                                                  timeout=args.timeout)
        except (AuthError, DemandError) as exc:
            print(f"[查詢失敗] {exc}", file=sys.stderr)
            return 1 if isinstance(exc, DemandError) else 2
        label = args.name + "+" + args.tel
        if args.json:
            print(json.dumps(rows, ensure_ascii=False, indent=2))
        else:
            print(format_keyword_report(label, rows))
        return 0

    if args.keyword:
        try:
            rows = search_demands(args.keyword, token=args.token, timeout=args.timeout)
        except (AuthError, DemandError) as exc:
            print(f"[查詢失敗] {exc}", file=sys.stderr)
            return 1 if isinstance(exc, DemandError) else 2
        if args.json:
            print(json.dumps(rows, ensure_ascii=False, indent=2))
        else:
            print(format_keyword_report(args.keyword, rows))
        return 0

    if args.probe:
        print(json.dumps(probe(args.token, args.url, timeout=args.timeout), ensure_ascii=False, indent=2))
        return 0

    try:
        data = get_demand_json(args.token, args.url, timeout=args.timeout)
        if data is None or args.raw:
            print(fetch(args.token, args.url, timeout=args.timeout).text)
        else:
            print(summarize(data))
    except AuthError as exc:
        print(f"[驗證失敗] {exc}", file=sys.stderr)
        print("提示: token 可能已過期。請重新登入取得, 或用 --probe 檢視; 亦可把 --url 換成 SPA 真正打的需求單資料端點。", file=sys.stderr)
        return 2
    except DemandError as exc:
        print(f"[查詢失敗] {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
