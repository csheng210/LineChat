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
import sys
from datetime import date as _date, timedelta
from pathlib import Path

import requests

from uPenghu_mgr.api_clients import demand_api, demand_billing_api
from uPenghu_mgr.libs.envfile import load_env_file

REPO_ROOT = Path(__file__).resolve().parents[3]
LISTQUERY_URL = "http://mgr125.u-penghu.tw/demand/listquery"
PUSH_URL = "https://api.line.me/v2/bot/message/push"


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


def run(target: _date | None = None, *, dry_run: bool = False) -> dict:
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
                    hotel = comp.split(":", 1)[0] if ":" in comp else ""
                    ok, detail = push_text(hotel, uid, msg)
                    it["action"] = "sent" if ok else "error"
                    it["detail"] = detail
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
    args = ap.parse_args(argv)
    target = _date.fromisoformat(args.date.strip()) if args.date.strip() else None
    out = run(target, dry_run=args.dry_run)
    return 0 if not any(i["action"] == "error" for i in out["items"]) else 1


if __name__ == "__main__":
    sys.exit(main())


def send_billing_for_dmid(dmid: int) -> dict:
    """Manual send (drawer "send billing" button): billing report -> push to the demand's LineUserId.

    Same pipeline as the pretrip notify: gate control + format_report (mode 1) + LINE push.
    """
    dmid = int(dmid)
    billing = demand_billing_api.build_billing_summary(dmid)
    if billing.get("error"):
        return {"ok": False, "dmid": dmid, "detail": billing["error"]}
    demand = demand_billing_api.fetch_demand(dmid, billing.get("contact", "")) or {}
    comp = str(demand.get("LineUserId") or "").strip()
    if not comp:
        return {"ok": False, "dmid": dmid,
                "detail": "需求單無 LineUserId (請先在聊天頁連結)"}
    gate = load_gate()
    if not gate["enabled"]:
        return {"ok": False, "dmid": dmid, "lineuserid": comp,
                "detail": "gate 停用 (enabled=false)"}
    if not gate_allows(gate, comp):
        return {"ok": False, "dmid": dmid, "lineuserid": comp,
                "detail": "不在 gate 允許清單"}
    uid = comp.split(":", 1)[1] if ":" in comp else comp
    hotel = comp.split(":", 1)[0] if ":" in comp else ""
    report = demand_billing_api.format_report(billing)
    msg = compose_message(billing, report)
    ok, detail = push_text(hotel, uid, msg)
    return {"ok": ok, "dmid": dmid, "lineuserid": comp, "uid": uid,
            "detail": detail, "message": msg}
