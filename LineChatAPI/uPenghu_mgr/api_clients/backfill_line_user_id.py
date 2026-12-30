# -*- coding: utf-8 -*-
"""backfill_line_user_id.py - C1: 舊需求單 LineUserId 回填 (一次性維運腳本)。

從 line_user_map (userId/顯示名/previous_names/民宿) 出发, 用 mgr
/demand/listkeyword 搜同名需求單, 民宿名互含比對 + 聯絡人精確比對,
把符合且 LineUserId 尚空白的單補上「民宿:userId」複合值。

用法 (LineChatAPI 目錄, 需 MGR_TOKEN):
  python -m uPenghu_mgr.api_clients.backfill_line_user_id            # dry-run 報告
  python -m uPenghu_mgr.api_clients.backfill_line_user_id --apply    # 實際寫入
  python -m uPenghu_mgr.api_clients.backfill_line_user_id --map-file X.json
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

import requests

from . import demand_api

DEFAULT_MAP_FILE = (Path(__file__).resolve().parents[3]
                    / "Line-Data" / "line_user_map" / "line_user_map.json")
MGR_BASE = "http://mgr125.u-penghu.tw"
CHANGE_URL = f"{MGR_BASE}/demand/changelineuserid"


def _inc(a: str, b: str) -> bool:
    return bool(a) and (a in b or b in a)


def _load_map(path: Path) -> dict:
    j = json.loads(Path(path).read_text("utf-8"))
    if not isinstance(j, dict):
        raise ValueError("map 檔格式不是 JSON object")
    return j


def _candidate_names(e: dict) -> list[str]:
    names = [str(e.get("display_name") or "").strip()]
    names += [str(n).strip() for n in (e.get("previous_names") or [])]
    seen, out = set(), []
    for n in names:
        if n and n not in seen:
            seen.add(n)
            out.append(n)
    return out


def plan_backfill(map_file: Path, *, token: str = "", timeout: float = 25.0,
                  fetch_row=None) -> dict:
    """掃描 map -> 比對候選單。回傳 {"matches": [...], "ambiguous": [...], "errors": [...]}。

    fetch_row(dmid, contact): 取單列 (預設 demand_api 同套 svc125; 測試可注入)。
    比對規則 (保守):
      - 聯絡人姓名 == map 顯示名/舊名 (精確)
      - 公司名與 map hotelname 互含
      - 該單 LineUserId 目前為空白
    同一單被多個 userId 命中 -> ambiguous (取 last_seen 最新, 其餘列錯)。
    """
    entries = _load_map(map_file)
    fetch_row = fetch_row or _default_fetch_row
    matches: dict[int, dict] = {}
    ambiguous: list[dict] = []
    errors: list[dict] = []

    for uid, e in entries.items():
        if not isinstance(e, dict) or not str(uid).strip():
            continue
        hotel = str(e.get("hotelname") or "").strip()
        last_seen = str(e.get("last_seen") or "")
        for name in _candidate_names(e):
            try:
                rows = demand_api.search_demands(name, token=token, timeout=timeout)
            except Exception as exc:  # noqa: BLE001 - 單名失敗不挡全部
                errors.append({"userId": uid, "name": name, "error": str(exc)})
                continue
            for r in rows:
                if str(r.get("contact") or "").strip() != name:
                    continue  # 模糊命中: 姓名不精確相等就跳過
                if not _inc(str(r.get("company") or ""), hotel):
                    continue  # 民宿不吻合 (同名不同家)
                dmid = int(r.get("dmid") or 0)
                if not dmid:
                    continue
                try:
                    row = fetch_row(dmid, name)
                except Exception as exc:  # noqa: BLE001
                    errors.append({"dmid": dmid, "error": str(exc)})
                    continue
                existing = str((row or {}).get("LineUserId") or "").strip()
                if existing and existing not in ("none", "None"):
                    continue  # 已有值, 不覆蓋
                composite = demand_api_line_user_composite(hotel, uid)
                cand = {"dmid": dmid, "contact": r.get("contact"),
                        "company": r.get("company"), "matchedName": name,
                        "userId": str(uid), "composite": composite,
                        "last_seen": last_seen}
                prev = matches.get(dmid)
                if prev is None:
                    matches[dmid] = cand
                elif prev["userId"] != str(uid):
                    # 同單多 userId: last_seen 新者勝, 另一個列 ambiguous
                    keep, drop = (cand, prev) if last_seen > prev["last_seen"] else (prev, cand)
                    matches[dmid] = keep
                    ambiguous.append({"dmid": dmid, "kept": keep, "dropped": drop})

    return {"matches": [matches[k] for k in sorted(matches, reverse=True)],
            "ambiguous": ambiguous, "errors": errors}


def demand_api_line_user_composite(hotel: str, uid: str) -> str:
    """「民宿:userId」複合值 (與 line_demand_insert 一致)。"""
    return f"{hotel}:{uid}"


def _default_fetch_row(dmid: int, contact: str) -> dict | None:
    from .demand_billing_api import fetch_demand
    return fetch_demand(dmid, contact)


def apply_backfill(planned: list[dict], *, token: str = "",
                   timeout: float = 25.0) -> list[dict]:
    """對 plan 結果逐筆 POST changelineuserid; 回傳逐筆結果。"""
    h = demand_api.build_headers(token or os.environ.get("MGR_TOKEN", ""))
    h["X-Requested-With"] = "XMLHttpRequest"
    out = []
    for c in planned:
        try:
            r = requests.post(CHANGE_URL, data={"dmid": c["dmid"],
                                                "lineuserid": c["composite"]},
                              headers=h, timeout=timeout)
            body = r.json() if r.status_code == 200 else {}
            ok = bool(body.get("State"))
            out.append({"dmid": c["dmid"], "ok": ok,
                        "detail": f"HTTP {r.status_code} {str(body)[:80]}"})
        except Exception as exc:  # noqa: BLE001
            out.append({"dmid": c["dmid"], "ok": False, "detail": str(exc)})
    return out


def format_report(plan: dict, applied: list[dict] | None = None) -> str:
    lines = []
    ms = plan["matches"]
    lines.append(f"候選回填: {len(ms)} 筆" + (f" (已套用 {sum(1 for a in applied or [] if a['ok'])} 筆)" if applied else ""))
    for c in ms:
        tag = ""
        if applied:
            a = next((x for x in applied if x["dmid"] == c["dmid"]), None)
            tag = " OK" if (a and a["ok"]) else f" FAIL({a['detail'] if a else '?'})"
        lines.append(f"  dmid={c['dmid']} {c['contact']} / {c['company']} "
                     f"<- {c['matchedName']} -> {c['composite']}{tag}")
    if plan["ambiguous"]:
        lines.append(f"歧義(同單多 userId, 取 last_seen 最新): {len(plan['ambiguous'])} 筆")
        for a in plan["ambiguous"]:
            lines.append(f"  dmid={a['dmid']} kept={a['kept']['userId']} dropped={a['dropped']['userId']}")
    if plan["errors"]:
        lines.append(f"錯誤: {len(plan['errors'])} 筆")
        for e in plan["errors"][:10]:
            lines.append(f"  {e}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="舊需求單 LineUserId 回填 (C1)")
    p.add_argument("--map-file", default=str(DEFAULT_MAP_FILE))
    p.add_argument("--token", default="")
    p.add_argument("--apply", action="store_true", help="實際寫入 (預設 dry-run)")
    p.add_argument("--timeout", type=float, default=25.0)
    args = p.parse_args(argv)

    token = args.token or os.environ.get("MGR_TOKEN", "")
    if not token:
        print("錯誤: 未提供 MGR_TOKEN", file=sys.stderr)
        return 2
    plan = plan_backfill(Path(args.map_file), token=token, timeout=args.timeout)
    if not args.apply:
        print(format_report(plan))
        print("(dry-run; 加 --apply 實際寫入)")
        return 0
    applied = apply_backfill(plan["matches"], token=token, timeout=args.timeout)
    print(format_report(plan, applied))
    return 0 if all(a["ok"] for a in applied) else 1


if __name__ == "__main__":
    sys.exit(main())