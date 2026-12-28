"""mgr_room_query.py -- 查詢空房狀況 (u-penghu 管理站 mgr125 /mgr/freeproductquery).

自 ExpediaSync/scripts/mgr_query_room_state.py 精簡移植 (只留 line_demand_insert
所需的查詢/解析部分), 讓 LineChatActions/src/mgr 自給自足, 不跨專案引用。

端點: POST {BASE}/mgr/freeproductquery?pdtypeid=1&inner=1&cpid=<cpid>&dtStart=YYYY-MM-DD
驗證: Cookie `PenghuLookAccessToken=<JWT>` (環境變數 MGR_TOKEN; 僅送 Cookie,
      實測再送 Authorization: Bearer 反而 401)。
設定: 自動載入 LineChatActions/.env (可用 MGR_ENV_FILE 覆寫路徑);
      真實環境變數優先。cpid 只支援單一整數, 多家民宿須逐一呼叫再合併。
"""
from __future__ import annotations

import datetime as _dt
import html
import json
import os
import re

import requests

# ---- 載入 .env (純 stdlib; 只補入尚未設定的環境變數, 真實環境變數優先) ----

def _load_env_file() -> None:
    """載入 LineChatActions/.env (可用 MGR_ENV_FILE 覆寫路徑) 到 os.environ."""
    from pathlib import Path
    path = Path(os.environ.get("MGR_ENV_FILE",
                               Path(__file__).resolve().parents[2] / ".env"))
    if not path.is_file():
        return
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError:
        return
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.lower().startswith("export "):
            line = line[len("export "):].lstrip()
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if key and key not in os.environ:
            os.environ[key] = value


_load_env_file()

DEFAULT_URL = os.environ.get("MGR_FREEROOM_URL", "http://mgr125.u-penghu.tw/mgr/freeproductquery")
DEFAULT_TIMEOUT = float(os.environ.get("MGR_TIMEOUT", "25"))
COOKIE_NAME = "PenghuLookAccessToken"
_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) freeroom-client/1.0"

DEFAULT_TOKEN = os.environ.get("MGR_TOKEN", "")


class AuthError(RuntimeError):
    """token 無效/過期, 或被導向登入/回 401 時拋出."""


class FreeRoomError(RuntimeError):
    """其他抓取/解析失敗."""


def _default_dtstart() -> str:
    return _dt.date.today().strftime("%Y-%m-%d")


def _headers(token: str) -> dict:
    h = {"User-Agent": _UA,
         "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
         "Referer": os.environ.get("MGR_REFERER", DEFAULT_URL)}
    if token:
        h["Cookie"] = f"{COOKIE_NAME}={token}"
    return h


def fetch_raw(token: str, url: str, pdtypeid: int, inner: int, cpid: str, dtstart: str,
              *, timeout: float = DEFAULT_TIMEOUT) -> requests.Response:
    """POST 端點並回原始 Response; 處理驗證/登入失敗。"""
    token = token or DEFAULT_TOKEN
    if not token:
        raise AuthError("未提供 token (環境變數 MGR_TOKEN 或 .env)")
    params = {"pdtypeid": pdtypeid, "inner": inner, "cpid": cpid, "dtStart": dtstart}
    try:
        # 參數放 query string + POST (實測最穩: 表單 body 會 500)
        return requests.post(url, params=params, headers=_headers(token),
                             timeout=timeout, allow_redirects=True)
    except requests.RequestException as exc:
        raise FreeRoomError(f"請求失敗: {exc}") from exc


_DATA_RE = re.compile(r'class="product_calendar"[^>]*data="(.*?)"', re.S)


def parse_free_rooms(html_text: str) -> list:
    """從回傳 HTML 擷取 .product_calendar 的 data 屬性並解析成 list[dict]。"""
    m = _DATA_RE.search(html_text or "")
    if not m:
        raise FreeRoomError("找不到 product_calendar data 屬性 (頁面結構可能不同或尚未登入成功)。")
    try:
        data = json.loads(html.unescape(m.group(1)))
    except ValueError as exc:
        raise FreeRoomError(f"data 屬性不是合法 JSON: {exc}") from exc
    if not isinstance(data, list):
        raise FreeRoomError(f"預期資料為陣列, 實得 {type(data).__name__}")
    return data


def fetch_free_rooms(pdtypeid: int = 1, inner: int = 1, cpid: str = "1",
                     dtstart: str | None = None, *, token: str = "",
                     url: str = DEFAULT_URL, timeout: float = DEFAULT_TIMEOUT) -> list:
    """查空房: 回傳房型級別的 dict 清單。dtstart 預設今天。"""
    dtstart = dtstart or _default_dtstart()
    resp = fetch_raw(token, url, pdtypeid, inner, cpid, dtstart, timeout=timeout)
    final = (resp.url or "").lower()
    if resp.status_code == 401:
        raise AuthError("取得 401 (token 可能過期/無效)。")
    if "account/login" in final:
        raise AuthError(f"被導向登入頁 ({resp.url}), token 未通過驗證或已過期。")
    if resp.status_code != 200:
        raise FreeRoomError(f"HTTP {resp.status_code}: {resp.text[:200]}")
    return parse_free_rooms(resp.text)