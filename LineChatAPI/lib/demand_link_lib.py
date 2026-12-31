# -*- coding: utf-8 -*-
"""demand_link_lib.py -- 聊天紀錄 -> LINE userId -> mgr 需求單清單 (C2)。

流程: chat_history 檔 -> line_user_map 解析 userId (互含比對, 精確顯示名優先)
-> 民宿名變體組合「民宿:userId」複合值 -> mgr125 /demand/listlineuserid
(精確比對) -> 需求單列。

複合值前綴用 mgr 公司名 (藍海風晴/藍海天晴/飛樂米); line_user_map 的
hotelname 可能是 LINE 官方帳號名 (澎湖民宿藍海天晴 / 飛樂米|澎湖民宿),
所以逐變體嘗試 listlineuserid, 第一個有結果的即為命中。
"""
from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests
from fastapi import HTTPException

from . import chat_lib
from uPenghu_mgr.api_clients import demand_api, demand_billing_api

MGR_BASE = os.environ.get("MGR_DEMAND_BASE", "http://mgr125.u-penghu.tw")
LINE_USER_ID_URL = f"{MGR_BASE}/demand/listlineuserid"
CHANGE_URL = f"{MGR_BASE}/demand/changelineuserid"
SEARCH_TIMEOUT = 75.0  # listkeyword 全掃描慢 (命中多時 30s+), 給較寬 timeout
DEFAULT_TIMEOUT = 25.0


def map_file() -> Path:
    """line_user_map.json 路徑: 與 chat_history 同層 parent 的 line_user_map/。"""
    env = os.environ.get("LINE_CHAT_LINE_USER_MAP_DIR")
    base = Path(env) if env else chat_lib.CHAT_HISTORY_DIR.parent / "line_user_map"
    return base / "line_user_map.json"


def _load_map() -> dict:
    p = map_file()
    if not p.is_file():
        return {}
    try:
        j = json.loads(p.read_text("utf-8"))
    except Exception:
        return {}
    return j if isinstance(j, dict) else {}


def _resolve_actions_suggest():
    """延遲 import LineChatActions 的 chat_vllm_suggest (跨目錄 reuse resolve)。"""
    actions_py = Path(__file__).resolve().parents[2] / "LineChatActions" / "src" / "py"
    if str(actions_py) not in sys.path:
        sys.path.insert(0, str(actions_py))
    try:
        import chat_vllm_suggest as cvs  # noqa: PLC0415
        return cvs
    except Exception:
        return None


def _hotel_variants(hotel: str) -> list[str]:
    """民宿名變體: 原值 / |/_ 前段 / 去「澎湖民宿」。mgr cpname 在變體之列。"""
    raw = [hotel, hotel.split("|")[0], hotel.split("_")[0],
           hotel.replace("澎湖民宿", "").strip()]
    out: list[str] = []
    for cand in raw:  # 確定性順序: 原值最可能是入庫複合值, 先試
        cand = (cand or "").strip()
        if cand and cand not in out:
            out.append(cand)
    return out


def _token() -> str:
    return os.environ.get("MGR_TOKEN") or demand_api.DEFAULT_TOKEN


def _fetch_demands(composite: str, *, timeout: float = DEFAULT_TIMEOUT) -> list[dict]:
    """GET listlineuserid (精確比對) -> parse_keyword_results 列。"""
    token = _token()
    if not token:
        raise HTTPException(status_code=502, detail="未提供 MGR_TOKEN")
    try:
        resp = requests.get(LINE_USER_ID_URL, params={"lineuserid": composite},
                            headers=demand_api.build_headers(token),
                            timeout=timeout, allow_redirects=True)
    except requests.RequestException as exc:
        raise HTTPException(status_code=502, detail=f"mgr 請求失敗: {exc}") from exc
    if not demand_api._looks_logged_in(resp):
        raise HTTPException(status_code=502,
                            detail=f"mgr 導向登入頁 (token 過期?): {resp.url}")
    if resp.status_code != 200:
        raise HTTPException(status_code=502, detail=f"mgr HTTP {resp.status_code}")
    return demand_api.parse_keyword_results(resp.text)


def demands_for_chat(file_name: str, *, timeout: float = DEFAULT_TIMEOUT) -> dict:
    """聊天檔 -> {userId, composite, demands:[...]}。

    解析不到 userId 回 {userId:"", demands:[], note}; 有 userId 無符合單回空列。
    """
    path = chat_lib._chat_path(file_name)  # 404/400 由 chat_lib 擲
    cvs = _resolve_actions_suggest()
    uid = ""
    if cvs is not None:
        try:
            uid = str(cvs.resolve_line_user_id(
                path, chat_dir=str(chat_lib.CHAT_HISTORY_DIR),
                map_file=map_file()) or "").strip()
        except Exception:
            uid = ""
    if not uid:
        return {"userId": "", "composite": "", "resolvedComposite": "", "demands": [],
                "note": "line_user_map 解析不到 userId (聊天檔名稱/(map)無符合entry)"}
    entry = _load_map().get(uid) or {}
    hotel = str(entry.get("hotelname") or "").strip()
    resolved = f"{hotel}:{uid}" if hotel else ""
    tried: list[dict] = []
    for h in _hotel_variants(hotel):
        composite = f"{h}:{uid}"
        rows = _fetch_demands(composite, timeout=timeout)
        tried.append({"composite": composite, "count": len(rows)})
        if rows:
            return {"userId": uid, "hotel": h, "composite": composite,
                    "resolvedComposite": resolved, "demands": rows, "tried": tried}
    return {"userId": uid, "composite": "", "resolvedComposite": resolved,
            "demands": [], "tried": tried,
            "note": f"userId 已解析但 listlineuserid 無符合單 (試過 {len(tried)} 個複合值)"}



def demand_billing(dmid: int) -> dict:
    """C2+: 需求單消費明細 (前端點需求單列 -> modal 顯示)。

    確定性報告 (與 productbk_agent 的 fallback 同口徑): svc125 ProductBK + PayFlow
    + Demand 基本資料 -> format_report 模式一純文字; 不走 LLM、不重算金額。
    """
    try:
        data = demand_billing_api.build_billing_summary(dmid)
        text = demand_billing_api.format_report(data)
    except demand_billing_api.DemandBillingError as exc:
        raise HTTPException(status_code=502, detail="svc125 查詢失敗: %s" % exc) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail="消費明細查詢失敗: %s" % exc) from exc
    return {"dmid": dmid, "text": text,
            "company": data.get("company") or "", "contact": data.get("contact") or ""}


def resolve_composite(file_name: str) -> dict:
    """手動連結: 聊天檔 -> {userId, composite, hotel} (獨立於有無需求單)。

    composite 用 map 原值 hotelname (讀端變體逐個嘗試時原值最先, 寫這串最穩)。
    """
    path = chat_lib._chat_path(file_name)
    cvs = _resolve_actions_suggest()
    uid = ""
    if cvs is not None:
        try:
            uid = str(cvs.resolve_line_user_id(
                path, chat_dir=str(chat_lib.CHAT_HISTORY_DIR),
                map_file=map_file()) or "").strip()
        except Exception:
            uid = ""
    if not uid:
        return {"userId": "", "composite": "", "hotel": "",
                "note": "line_user_map 解析不到 userId (聊天檔名稱/(map)無符合entry)"}
    entry = _load_map().get(uid) or {}
    hotel = str(entry.get("hotelname") or "").strip()
    return {"userId": uid, "hotel": hotel, "composite": f"{hotel}:{uid}"}


def search_demands_ui(keyword: str, *, timeout: float = SEARCH_TIMEOUT) -> dict:
    """手動連結: mgr listkeyword 關鍵字搜尋 (姓名/電話) -> 需求單列。"""
    kw = (keyword or "").strip()
    if not kw:
        return {"keyword": kw, "rows": [], "note": "請輸入關鍵字 (姓名/電話)"}
    try:
        rows = demand_api.search_demands(kw, timeout=timeout)
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"搜尋失敗: {exc}") from exc
    return {"keyword": kw, "rows": rows}


def demand_preview(dmid: int, contact: str = "", *, timeout: float = DEFAULT_TIMEOUT) -> dict:
    """手動連結: 需求單基本資料 + 現有 LineUserId (覆蓋判斷用)。"""
    row = demand_billing_api.fetch_demand(dmid, contact, timeout=timeout)
    bk = demand_billing_api.fetch_productbk(dmid, timeout=timeout) or []
    bk0 = bk[0] if bk else {}
    return {"dmid": int(dmid),
            "contact": str((row or {}).get("ContactName") or bk0.get("ContactName") or ""),
            "company": str((row or {}).get("CompanyName") or bk0.get("CPName") or ""),
            "lineuserid": str((row or {}).get("LineUserId") or "").strip(),
            "travel_start": str((row or {}).get("TravelStart") or "")[:10],
            "travel_end": str((row or {}).get("TravelEnd") or "")[:10],
            "found": bool(row or bk)}


def link_demand_to_chat(file_name: str, dmid: int, *, timeout: float = DEFAULT_TIMEOUT) -> dict:
    """手動連結: 把聊天的複合值寫進 dmid 的 LineUserId (POST changelineuserid)。"""
    res = resolve_composite(file_name)
    if not res.get("userId"):
        raise HTTPException(status_code=400, detail=res.get("note") or "解析不到 userId")
    dmid = int(dmid)
    token = _token()
    if not token:
        raise HTTPException(status_code=502, detail="未提供 MGR_TOKEN")
    h = demand_api.build_headers(token)
    h["X-Requested-With"] = "XMLHttpRequest"
    try:
        r = requests.post(CHANGE_URL, data={"dmid": dmid, "lineuserid": res["composite"]},
                          headers=h, timeout=timeout)
    except requests.RequestException as exc:
        raise HTTPException(status_code=502, detail=f"mgr 請求失敗: {exc}") from exc
    body = r.json() if r.status_code == 200 else {}
    ok = bool(body.get("State"))
    if not ok and r.status_code != 200:
        raise HTTPException(status_code=502, detail=f"mgr HTTP {r.status_code}")
    if ok:
        invalidate_link_status(file_name)
    return {"ok": ok, "dmid": dmid, "composite": res["composite"],
            "detail": f"HTTP {r.status_code} {str(body)[:120]}"}


# ---- Sidebar icons: per-page batch link status (userId / demand count) + 10-min cache ----

_LINK_STATUS_CACHE = {}  # file -> (ts, status)
_LINK_STATUS_TTL = 600.0
_LINK_STATUS_LOCK = threading.Lock()


def invalidate_link_status(file_name=None):
    """Invalidate link status cache: given file invalidates that file; None invalidates all."""
    with _LINK_STATUS_LOCK:
        if file_name is None:
            _LINK_STATUS_CACHE.clear()
        else:
            _LINK_STATUS_CACHE.pop(file_name, None)


def _link_status_one(file_name, *, timeout):
    """Single file link status: success -> {userId, composite, demandCount, dmids}; fail -> {error}."""
    try:
        d = demands_for_chat(file_name, timeout=timeout)
        rows = d.get("demands") or []
        return {"file": file_name,
                "userId": d.get("userId") or "",
                "composite": d.get("composite") or d.get("resolvedComposite") or "",
                "demandCount": len(rows),
                "dmids": [r.get("dmid") for r in rows
                          if isinstance(r, dict) and r.get("dmid")]}
    except HTTPException as exc:
        return {"file": file_name, "error": str(exc.detail)}
    except Exception as exc:  # noqa: BLE001
        return {"file": file_name, "error": str(exc)}


def link_status_for_chats(files, *, workers=8, timeout=12.0):
    """Batch link status (sidebar icons): cache hits returned directly, misses computed in parallel.

    Batch timeout is shorter than single lookup (DEFAULT_TIMEOUT) so one slow mgr call
    does not hold up a whole page of badges.
    """
    uniq, seen = [], set()
    for f in files or []:
        f = str(f or "").strip()
        if f and f not in seen:
            seen.add(f)
            uniq.append(f)
    now = time.time()
    by_file = {}
    missing = []
    with _LINK_STATUS_LOCK:
        for f in uniq:
            hit = _LINK_STATUS_CACHE.get(f)
            if hit and now - hit[0] < _LINK_STATUS_TTL:
                by_file[f] = hit[1]
            else:
                missing.append(f)
    if missing:
        with ThreadPoolExecutor(max_workers=max(1, min(workers, len(missing)))) as ex:
            for r in ex.map(lambda f: _link_status_one(f, timeout=timeout), missing):
                by_file[r["file"]] = r
                if not r.get("error"):
                    with _LINK_STATUS_LOCK:
                        _LINK_STATUS_CACHE[r["file"]] = (time.time(), r)
    return {"items": [by_file[f] for f in uniq if f in by_file]}



LISTQUERY_URL = f"{MGR_BASE}/demand/listquery"


def _fetch_startin_rows(qdate: str, *, timeout: float = DEFAULT_TIMEOUT) -> list[dict]:
    """GET /demand/listquery?type=startin&qDate=YYYY/MM/DD -> demand rows."""
    token = _token()
    if not token:
        raise HTTPException(status_code=502, detail="MGR_TOKEN not provided")
    resp = requests.get(LISTQUERY_URL,
                        params={"type": "startin", "qDate": qdate.replace("-", "/")},
                        headers=demand_api.build_headers(token),
                        timeout=timeout, allow_redirects=True)
    if not demand_api._looks_logged_in(resp):
        raise HTTPException(status_code=502,
                            detail=f"mgr redirected to login page (token expired?): {resp.url}")
    if resp.status_code != 200:
        raise HTTPException(status_code=502, detail=f"listquery HTTP {resp.status_code}")
    return demand_api.parse_keyword_results(resp.text)


_CHAT_FILE_RE = re.compile(r"^(.+)-(\d{4}_\d{2}_\d{2})-(.+)$")


def _resolve_chat_file(hotels: list[str], names: list[str]) -> str:
    """Locate a chat file by mutual inclusion on hotel prefix / person name.

    Chat file names are {LINE account}-{YYYY_MM_DD}-{display}.json; the map
    hotelname may be the short form while the file prefix is the long form
    (e.g. 藍海天晴 vs 澎湖民宿藍海天晴), so compare by inclusion instead of
    exact match (same convention as resolve_line_user_id). Newest date wins.
    """
    chat_dir = Path(str(chat_lib.CHAT_HISTORY_DIR))
    if not chat_dir.is_dir():
        return ""

    def _inc(a: str, b: str) -> bool:
        return bool(a) and (a in b or b in a)

    best, best_date = None, ""
    for f in chat_dir.glob("*.json"):
        m = _CHAT_FILE_RE.match(f.stem)
        if not m:
            continue
        prefix, d, person = m.group(1), m.group(2), m.group(3)
        if not any(_inc(prefix, h) for h in hotels or []):
            continue
        if not any(_inc(person, n) for n in names or []):
            continue
        if d > best_date:
            best_date, best = d, f
    return best.name if best else ""


def checkin_for_date(qdate: str) -> dict:
    """Guests checking in on qdate (mgr startin) matched to chat_history files.

    Match chain per demand: LineUserId -> line_user_map (hotel/display/prev names)
    -> resolve_chat_path_by_person; fallback: company-name + contact name only.
    Returns {date, items, matched, unmatched}; matchType: userid / name / none.
    """
    rows = _fetch_startin_rows(qdate)
    items: list[dict] = []
    for row in rows:
        dmid = int(row.get("dmid") or 0)
        if not dmid:
            continue
        contact = str(row.get("contact") or "")
        it = {"dmid": dmid, "contact": contact,
              "company": str(row.get("company") or ""),
              "tel": str(row.get("tel") or ""),
              "start": str(row.get("start") or ""), "end": str(row.get("end") or ""),
              "lineuserid": "", "uid": "", "hotel": "",
              "chatFile": "", "matchType": "none", "error": ""}
        try:
            demand = demand_billing_api.fetch_demand(dmid, contact) or {}
            comp = str(demand.get("LineUserId") or "").strip()
            it["lineuserid"] = comp
            it["start"] = str(demand.get("TravelStart") or it["start"])[:10]
            it["end"] = str(demand.get("TravelEnd") or it["end"])[:10]
            uid = comp.split(":", 1)[1] if ":" in comp else comp
            it["uid"] = uid
            entry = (_load_map().get(uid) or {}) if uid else {}
            map_hotel = str(entry.get("hotelname") or "").strip()
            it["hotel"] = map_hotel or it["company"]
            names: list[str] = []
            for n in [str(entry.get("display_name") or ""), contact] + \
                     [str(x) for x in (entry.get("previous_names") or [])]:
                n = n.strip()
                if n and n not in names:
                    names.append(n)
            base_hotel = map_hotel or it["company"]
            hotels: list[str] = []
            for h in [map_hotel, it["company"]] + _hotel_variants(base_hotel):
                h = str(h or "").strip()
                if h and h not in hotels:
                    hotels.append(h)
            if uid:
                f = _resolve_chat_file(hotels, names)
                if f:
                    it["chatFile"], it["matchType"] = f, "userid"
            if not it["chatFile"]:
                f = _resolve_chat_file(hotels, names)  # name-only fallback
                if f:
                    it["chatFile"], it["matchType"] = f, "name"
        except HTTPException as exc:
            it["error"] = str(exc.detail)[:120]
        except Exception as exc:  # noqa: BLE001
            it["error"] = str(exc)[:120]
        items.append(it)
    matched = [i for i in items if i["chatFile"]]
    unmatched = [i for i in items if not i["chatFile"]]
    return {"date": qdate, "items": items, "matched": matched, "unmatched": unmatched}
