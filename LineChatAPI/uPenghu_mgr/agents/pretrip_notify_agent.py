"""pretrip_notify_agent.py -- 行前通知 agent: 目標日開始的需求單, 推送消費明細給旅客。

流程:
  1. Gate 控制 (Line-Data/pretrip_notify/gate.json): enabled + 清單 (複合值「民宿:userId」或 userId);
  2. mgr /demand/listquery?type=startin&qDate=目標日 -> 需求單列 (與 listkeyword 同表結構);
  3. 逐列: /api/Demand -> LineUserId; 明細 = demand_billing_api.build_billing_summary + format_report (模式一);
  4. LINE push (各民宿 channel token, LineChatEventHandle/line_channels.json) 推送給旅客;
  5. TODO: 接送安排 (之後版本再加入)。

Gate 檔 (不存在/無效 -> 視為停用, 任何人不發):
  {"enabled": true, "allow_all": false, "allow": ["藍海天晴:U6bc...", "U6bc..."]}

用法 (LineChatAPI 目錄, 系統 Python312):
  python -m uPenghu_mgr.agents.pretrip_notify_agent
  python -m uPenghu_mgr.agents.pretrip_notify_agent --date 2027-01-01 --dry-run
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import date as _date, timedelta
from pathlib import Path

import requests

from uPenghu_mgr.api_clients import demand_api, demand_billing_api
from uPenghu_mgr.libs.envfile import load_env_file

REPO_ROOT = Path(__file__).resolve().parents[3]
LISTQUERY_URL = "http://mgr125.u-penghu.tw/demand/listquery"
PUSH_URL = "https://api.line.me/v2/bot/message/push"
ACTIONS_SEND_URL = "http://127.0.0.1:8202/send"  # LineChatActions POST /send (Playwright + LINE WEB)
ACTIONS_SEND_TIMEOUT = 330.0  # server SEND_TIMEOUT_MS=300s + 伺服緩衝


def _data_dir() -> Path:
    raw = os.environ.get("LINE_CHAT_DATA_DIR")
    p = Path(raw) if raw else REPO_ROOT / "Line-Data"
    return p if p.is_absolute() else (REPO_ROOT / p).resolve()


def gate_path() -> Path:
    return _data_dir() / "pretrip_notify" / "gate.json"


def load_gate(path: Path | None = None) -> dict:
    """讀 gate: {enabled, allow_all, allow[]}; 檔不存在/無效 -> enabled=False。"""
    p = Path(path) if path else gate_path()
    g = {"enabled": False, "allow_all": False, "allow": [], "path": str(p)}
    try:
        j = json.loads(p.read_text("utf-8"))
        if isinstance(j, dict):
            g["enabled"] = bool(j.get("enabled"))
            g["allow_all"] = bool(j.get("allow_all"))
            allow = j.get("allow") or []
            g["allow"] = [str(x).strip() for x in allow if str(x or "").strip()]
    except Exception:
        pass
    return g


def save_gate(enabled: bool, allow_all: bool, allow: list) -> dict:
    """寫 gate.json (原子寫入); allow 去空白/空字串。回新 gate dict。"""
    p = gate_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    g = {"enabled": bool(enabled), "allow_all": bool(allow_all),
         "allow": [str(x).strip() for x in (allow or []) if str(x or "").strip()]}
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(g, ensure_ascii=False, indent=2), "utf-8")
    os.replace(tmp, p)
    return {"enabled": g["enabled"], "allow_all": g["allow_all"],
            "allow": g["allow"], "path": str(p)}


def gate_allows(g: dict, composite: str) -> bool:
    """composite = "民宿:userId"; 全值或 userId 段命中 allow 清單即為允許。"""
    if g.get("allow_all"):
        return True
    comp = (composite or "").strip()
    uid = comp.split(":", 1)[1] if ":" in comp else comp
    for a in g.get("allow") or []:
        a = str(a).strip()
        if not a:
            continue
        a_uid = a.split(":", 1)[1] if ":" in a else a
        if comp and (comp == a or uid == a_uid or comp == a_uid or uid == a):
            return True
    return False


def fetch_startin_rows(qdate: _date, *, timeout: float = 30.0) -> list[dict]:
    """GET /demand/listquery?type=startin&qDate=YYYY/MM/DD -> 需求單列。"""
    token = demand_api.DEFAULT_TOKEN
    if not token:
        raise demand_api.AuthError("未提供 MGR_TOKEN")
    resp = requests.get(LISTQUERY_URL,
                        params={"type": "startin", "qDate": qdate.strftime("%Y/%m/%d")},
                        headers=demand_api.build_headers(token),
                        timeout=timeout, allow_redirects=True)
    if not demand_api._looks_logged_in(resp):
        raise demand_api.AuthError(f"mgr 導向登入頁 (token 過期?): {resp.url}")
    if resp.status_code != 200:
        raise demand_api.DemandError(f"listquery HTTP {resp.status_code}")
    return demand_api.parse_keyword_results(resp.text)


def _channel_tokens() -> dict:
    raw = os.environ.get("LINE_CHANNEL_ACCESS_TOKENS") or ""
    if not raw.strip():
        side = REPO_ROOT / "LineChatEventHandle" / "line_channels.json"
        if side.is_file():
            try:
                raw = side.read_text("utf-8")
            except OSError:
                raw = ""
    if not raw.strip():
        return {}
    try:
        j = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return j if isinstance(j, dict) else {}


def resolve_channel_token(hotel: str) -> str:
    """依民宿名取 channel token: 精確 -> 互相包含 (藍海天晴 <-> 澎湖民宿藍海天晴)。"""
    toks = _channel_tokens()
    h = (hotel or "").strip()
    if not h:
        return ""
    tok = str(toks.get(h) or "").strip()
    if tok:
        return tok
    for key, t in toks.items():
        if h in str(key) or str(key) in h:
            return str(t or "").strip()
    return ""


def push_text(hotel: str, user_id: str, text: str, *, timeout: float = 15.0) -> tuple[bool, str]:
    """LINE push 一則純文字訊息; 回 (ok, detail)。"""
    token = resolve_channel_token(hotel)
    if not token:
        return False, f"找不到 channel token (hotel={hotel})"
    if not user_id:
        return False, "無 userId"
    payload = json.dumps({"to": user_id, "messages": [{"type": "text", "text": text}]},
                         ensure_ascii=False).encode("utf-8")
    try:
        r = requests.post(PUSH_URL, data=payload,
                          headers={"Content-Type": "application/json",
                                   "Authorization": "Bearer " + token},
                          timeout=timeout)
    except requests.RequestException as exc:
        return False, f"push 請求失敗: {exc}"
    if 200 <= r.status_code < 300:
        return True, f"HTTP {r.status_code}"
    return False, f"push HTTP {r.status_code}: {r.text[:200]}"


def _line_user_map_file() -> Path:
    env = os.environ.get("LINE_CHAT_LINE_USER_MAP_DIR")
    if env:
        return Path(env) / "line_user_map.json"
    return _data_dir() / "line_user_map" / "line_user_map.json"


def _load_line_user_map() -> dict:
    p = _line_user_map_file()
    try:
        j = json.loads(p.read_text("utf-8"))
        return j if isinstance(j, dict) else {}
    except Exception:
        return {}


_BNBS_KEY_RE = re.compile(r"^\s*'([^']+)':\s*\{", re.M)


def _bnbs_accounts() -> list:
    """LineChatActions accounts.mjs 的 bnbs 帳號名 key 清單。"""
    p = REPO_ROOT / "LineChatActions" / "src" / "accounts.mjs"
    try:
        return _BNBS_KEY_RE.findall(p.read_text("utf-8"))
    except OSError:
        return []


def _resolve_account(hotel: str) -> str:
    """民宿名 -> bnbs 帳號名 (互相包含匹配, 與 resolve_channel_token 同口徑)。"""
    h = (hotel or "").strip()
    if not h:
        return ""
    accs = _bnbs_accounts()
    for a in accs:
        if h in a or a in h:
            return a
    h2 = h.replace("澎湖民宿", "").strip()
    if h2:
        for a in accs:
            if h2 in a or a in h2:
                return a
    return ""


_CHAT_FILE_RE = re.compile(r"^(.+)-(\d{4}_\d{2}_\d{2})-(.+)$")


def _find_chat_person(hotels: list, names: list) -> tuple:
    """chat_history 最新檔 -> (person, 檔前綴=LINE 帳號名); 找不到 -> ("", "")。"""
    chat_dir = _data_dir() / "chat_history"
    if not chat_dir.is_dir():
        return "", ""

    def _inc(a: str, b: str) -> bool:
        return bool(a) and (a in b or b in a)

    best, best_date, best_prefix = "", "", ""
    for f in chat_dir.glob("*.json"):
        m = _CHAT_FILE_RE.match(f.stem)
        if not m:
            continue
        prefix, d, person = m.group(1), m.group(2), m.group(3)
        if hotels and not any(_inc(prefix, h) for h in hotels):
            continue
        if names and not any(_inc(person, n) for n in names):
            continue
        if d > best_date:
            best_date, best, best_prefix = d, person, prefix
    return best, best_prefix


def resolve_line_friend(composite: str, contact: str = "", hotel_hint: str = "") -> tuple:
    """複合值 "民宿:userId" -> (bnbs 帳號名, LINE WEB 好友名); 解析不到 -> None。

    民宿候選: 複合值前綴 -> hotel_hint (訂單公司) -> line_user_map hotelname;
    名字候選: 最新 chat_history 檔的 person (WEB 端實際顯示名) -> display_name -> previous_names -> contact。
    """
    comp = (composite or "").strip()
    if not comp:
        return None
    hotel = comp.split(":", 1)[0] if ":" in comp else ""
    uid = comp.split(":", 1)[1] if ":" in comp else comp
    entry = _load_line_user_map().get(uid) or {}
    map_hotel = str(entry.get("hotelname") or "").strip()
    candidates: list = []
    for cand in (hotel, (hotel_hint or "").strip(), map_hotel):
        cand = (cand or "").strip()
        if cand and cand not in candidates:
            candidates.append(cand)
    names: list = [str(entry.get("display_name") or "").strip()]
    names += [str(x).strip() for x in (entry.get("previous_names") or []) if str(x or "").strip()]
    if contact:
        names.append(str(contact).strip())
    names = [n for n in names if n]

    # 1) 聊天檔人名最滋: 帳號取該檔前綴 (=實際 LINE 帳號), 前綴不在 bnbs 清單時才回候選民宿
    person, file_prefix = _find_chat_person(candidates, names)
    if person:
        account = _resolve_account(file_prefix)
        if not account:
            for cand in candidates:
                account = _resolve_account(cand)
                if account:
                    break
        if account:
            return account, person
        return None
    # 2) 無聊天檔: 帳號以候選民宿推, 名字用 map/聯絡人
    if names:
        for cand in candidates:
            account = _resolve_account(cand)
            if account:
                return account, names[0]
    return None


def send_text_web(account: str, person: str, text: str, *, timeout: float = ACTIONS_SEND_TIMEOUT) -> tuple:
    """LineChatActions POST /send (Playwright + LINE WEB); 失敗直接報告, 不自動回逆 Push。"""
    if not account or not person:
        return False, "解析不到 account/person"
    payload = {"account": account, "person": person, "message": text}
    try:
        r = requests.post(ACTIONS_SEND_URL, json=payload, timeout=timeout)
    except requests.RequestException as exc:
        return False, f"8202 /send 請求失敗: {exc}"
    try:
        j = r.json()
    except ValueError:
        j = {}
    if r.status_code == 200 and j.get("ok"):
        return True, f"WEB 已送出 ({account} / {person})"
    err = str((j or {}).get("error") or "")[:200] or ("HTTP %d" % r.status_code)
    return False, f"WEB 傳送失敗 ({account} / {person}): {err}"


def send_one(composite: str, text: str, method: str = "", contact: str = "", hotel_hint: str = "") -> dict:
    """以 method ("web"/"push") 送訊息; 空 = 用 settings.json pretripMethod 藏稱值。
    WEB 失敗/解析不到 → 直接報錯, 不自動改走 Push (使用者决定)。"""
    if not method:
        try:
            from lib import settings_lib
            method = str(settings_lib.load_settings().get("pretripMethod") or "web")
        except Exception:
            method = "web"
    method = (method or "web").strip().lower()
    if method not in ("web", "push"):
        method = "web"
    comp = (composite or "").strip()
    uid = comp.split(":", 1)[1] if ":" in comp else comp
    hotel = comp.split(":", 1)[0] if ":" in comp else ""
    if method == "push":
        ok, detail = push_text(hotel, uid, text)
        return {"ok": ok, "method": "push", "detail": detail}
    friend = resolve_line_friend(comp, contact, hotel_hint)
    if not friend:
        return {"ok": False, "method": "web",
                "detail": "解析不到 LINE 好友 (WEB): 查 line_user_map / chat_history / bnbs 帳號清單"}
    account, person = friend
    ok, detail = send_text_web(account, person, text)
    out = {"ok": ok, "method": "web", "account": account, "person": person, "detail": detail}
    return out


def compose_message(billing: dict, report: str) -> str:
    """客人視角的訊息: 問候 + 住宿期間 + 確定性消費明細 + 結語。"""
    who = billing.get("contact") or ""
    co = billing.get("company") or ""
    head = f"{who} 您好，歡迎蒞臨{co}！" if (who and co) else (f"{who} 您好！" if who else "您好！")
    stay = ""
    if billing.get("travel_start"):
        stay = f"\n住宿期間：{billing['travel_start']} ~ {billing.get('travel_end') or '?'}"
    return (head + stay + "\n\n以下為您的訂單消費明細：\n\n" + report
            + "\n\n若有任何問題，歡迎隨時與我們聯繫，期待您的蒞臨！")


def run(target: _date | None = None, *, dry_run: bool = False, method: str = "") -> dict:
    """主流程: 取目標日開始的需求單 -> gate -> 明細 -> push。回報告 dict。"""
    target = target or (_date.today() + timedelta(days=1))
    gate = load_gate()
    rows = fetch_startin_rows(target)
    items = []
    for row in rows:
        dmid = int(row.get("dmid") or 0)
        if not dmid:
            continue
        it = {"dmid": dmid, "contact": row.get("contact", ""), "lineuserid": "",
              "action": "", "detail": ""}
        try:
            demand = demand_billing_api.fetch_demand(dmid, row.get("contact", "")) or {}
            comp = str(demand.get("LineUserId") or "").strip()
            it["lineuserid"] = comp
            if not comp:
                it["action"], it["detail"] = "skip", "需求單無 LineUserId"
            elif not gate["enabled"]:
                it["action"], it["detail"] = "skip", "gate 停用 (enabled=false)"
            elif not gate_allows(gate, comp):
                it["action"], it["detail"] = "skip", "不在 gate 允許清單"
            else:
                uid = comp.split(":", 1)[1] if ":" in comp else comp
                it["uid"] = uid
                billing = demand_billing_api.build_billing_summary(dmid)
                report = demand_billing_api.format_report(billing)
                msg = compose_message(billing, report)
                it["message"] = msg
                if dry_run:
                    it["action"], it["detail"] = "dry-run", "未送出 (--dry-run)"
                else:
                    res = send_one(comp, msg, method, contact=row.get("contact", ""),
                                   hotel_hint=row.get("company", ""))
                    it["action"] = "sent" if res["ok"] else "error"
                    it["method"] = res["method"]
                    it["detail"] = res["detail"]
        except Exception as exc:  # noqa: BLE001
            it["action"], it["detail"] = "error", str(exc)[:200]
        items.append(it)
    out = {"date": target.isoformat(),
           "gate": {"enabled": gate["enabled"], "allow_all": gate["allow_all"],
                    "allow": gate["allow"], "path": gate["path"]},
           "count": len(items), "items": items}
    print(f"== 行前通知 {out['date']} | 需求單 {len(items)} 筆 | "
          f"gate enabled={gate['enabled']} allow_all={gate['allow_all']} allow={gate['allow']}")
    for it in items:
        print(f"  #{it['dmid']} {it.get('contact', '')} | "
              f"{it.get('lineuserid') or '(無 LineUserId)'} -> {it['action']}: {it.get('detail', '')}")
        if dry_run and it.get("message"):
            print("  ---- message ----")
            for ln in it["message"].splitlines():
                print("  | " + ln)
            print("  ----------------")
    return out


def main(argv=None):
    load_env_file()
    ap = argparse.ArgumentParser(description="行前通知: 目標日開始的需求單消費明細推送給旅客")
    ap.add_argument("--date", default="", help="目標日 YYYY-MM-DD (預設: 明天)")
    ap.add_argument("--dry-run", action="store_true", help="只組訊息不發送")
    ap.add_argument("--method", choices=["web", "push"], default="",
                    help="傳送方式 (預設: settings.json pretripMethod)")
    args = ap.parse_args(argv)
    target = _date.fromisoformat(args.date.strip()) if args.date.strip() else None
    out = run(target, dry_run=args.dry_run, method=args.method)
    return 0 if not any(i["action"] == "error" for i in out["items"]) else 1


if __name__ == "__main__":
    sys.exit(main())


def compose_billing(dmid: int) -> dict:
    """Preview (no push): gate state + demand + LineUserId + composed message."""
    dmid = int(dmid)
    billing = demand_billing_api.build_billing_summary(dmid)
    if billing.get("error"):
        return {"ok": False, "dmid": dmid, "detail": billing["error"]}
    demand = demand_billing_api.fetch_demand(dmid, billing.get("contact", "")) or {}
    comp = str(demand.get("LineUserId") or "").strip()
    gate = load_gate()
    out = {"ok": True, "dmid": dmid,
           "contact": billing.get("contact", ""),
           "company": billing.get("company", ""),
           "travel_start": billing.get("travel_start", ""),
           "travel_end": billing.get("travel_end", ""),
           "lineuserid": comp,
           "gate": {"enabled": gate["enabled"], "allow_all": gate["allow_all"],
                    "allow": gate["allow"]}}
    if not comp:
        out["ok"] = False
        out["detail"] = "需求單無 LineUserId (請先在聊天頁連結)"
        return out
    report = demand_billing_api.format_report(billing)
    out["message"] = compose_message(billing, report)
    return out


def push_billing(dmid: int, text: str = "", method: str = "") -> dict:
    """傳送明細: text 空 -> 自動組稿; 有帶 -> 用該文字 (使用者編輯過). gate 控管.
    method: "web"/"push", 空 = settings.json pretripMethod 藏稱值."""
    dmid = int(dmid)
    prev = compose_billing(dmid)
    if not prev.get("ok"):
        return {"ok": False, "dmid": dmid,
                "detail": prev.get("detail", "組稿失敗")}
    comp = prev["lineuserid"]
    gate = load_gate()
    if not gate["enabled"]:
        return {"ok": False, "dmid": dmid, "lineuserid": comp,
                "detail": "gate 停用 (enabled=false)"}
    if not gate_allows(gate, comp):
        return {"ok": False, "dmid": dmid, "lineuserid": comp,
                "detail": "不在 gate 允許清單"}
    msg = (text or "").strip() or prev.get("message", "")
    if not msg:
        return {"ok": False, "dmid": dmid, "detail": "訊息為空"}
    uid = comp.split(":", 1)[1] if ":" in comp else comp
    res = send_one(comp, msg, method, contact=prev.get("contact", ""),
                   hotel_hint=prev.get("company", ""))
    out = {"ok": res["ok"], "dmid": dmid, "lineuserid": comp, "uid": uid,
           "method": res["method"], "detail": res["detail"], "message": msg}
    if res["method"] == "web":
        out["account"] = res.get("account", "")
        out["person"] = res.get("person", "")
    return out


def send_billing_for_dmid(dmid: int, text: str = "", method: str = "") -> dict:
    """Manual send (drawer / chat menu): delegate to push_billing."""
    return push_billing(dmid, text, method)
