"""sync_rooms_from_mgr_to_expedia.py - mgr125 房間狀況 -> EPC 庫存同步 (防超賣)。

兩種模式:
  A) 一般民宿 (逐間開/關房): 用 mgr_query_room_state.fetch_free_rooms 逐日查空房,
     NowPdCount <= 0 (客滿) 的房型列 = 在 mgr 系統已被訂走, 到 EPC 關房 (closed=true);
     反向: mgr 有可訂空房但 EPC 目前為關房 -> 開回 (state=1, 庫存不動)。
  B) 飛樂米 (htid=35574540, 數量同步): EPC 只掛兩種房型 (二人房上限 3 間、四人房上限 4 間),
     mgr 端 17 間各自獨立命名; 北冰洋四人房/印度洋二人房/天空藍二人房為保留房 (管理者使用,
     不對外販售, 不納入計算)。逐日計算可販數量 (NowPdCount > 0 且非保留房):
       - 可販 >= 上限 -> EPC 庫存設為上限 (3 / 4)
       - 可販 <  上限 -> EPC 庫存設為可販數
     以 qty (inventory) 方式同步, 狀態不動; 连续相同目標夜合成區間。

比對 EPC 房型目錄 (ratesAndAvail 頁 roomTypeSummary) 用正規化 + 繁簡/同義替換 + 子字串;
飛樂米依房型名稱關鍵字 (二人/四人) 對應 EPC roomTypeId。比不到一律警告跳過, 不誤動。

輸入:
  --htid  民宿 id; -1 (預設) = 全部 (HTID_CPIDS 對照表)
  --from / --to  日期範圍 (含), YYYY-MM-DD

用法:
  python sync_rooms_from_mgr_to_expedia.py --from 2027-01-10 --to 2027-01-16
  python sync_rooms_from_mgr_to_expedia.py --htid 35574540 --from ... --to ... --dry-run
  python sync_rooms_from_mgr_to_expedia.py --from ... --to ... --yes        # 免確認
  python sync_rooms_from_mgr_to_expedia.py --from ... --to ... --headless   # 排程用

Exit code: 0 全部完成; 2 有 POST 失敗/驗證不符/房型比對不到。
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import sys
import time

from playwright.sync_api import sync_playwright

import mgr_query_room_state as mqr
from epc_common import (
    finish_session,
    open_epc_session,
    screenshot,
    setup_stdio,
)
from expedia_multi_set_room_avail import (
    FETCH_JS,
    INVENTORY_API,
    _build_payload,
    _read_current,
    _room_catalog,
)

# htid -> cpid 對照 (與 insert 腳本一致); 可用 .env MGR_HTID_CPIDS (JSON) 覆蓋。
if os.environ.get("MGR_HTID_CPIDS"):
    HTID_CPIDS = json.loads(os.environ["MGR_HTID_CPIDS"])
else:
    HTID_CPIDS = {"21192239": "2", "21192356": "1", "35574540": "105"}

HTID_PROPERTY = {"21192239": "藍海天晴", "21192356": "藍海風晴", "35574540": "飛樂米"}

# ---- 飛樂米特殊模式 ----
FEILEMI_HTID = "35574540"
# 保留房 (管理者使用, 不對外販售): 不納入可販計算, EPC 也未掛售。
FEILEMI_RESERVED = {"北冰洋四人房", "印度洋双人房", "天空藍双人房"}
# 房型關鍵字 -> EPC 可售上限 (二人房 3 間, 四人房 4 間)
FEILEMI_TYPE_CAPS = {"二人": 3, "四人": 4}


def _norm(s: str) -> str:
    return "".join((s or "").split()).lower()


def _canon(s: str) -> str:
    """房型名稱正規化: 去空白/大小寫, 繁簡统一, 二人/兩人 -> 双人, 去掉陽台。"""
    t = _norm(s)
    t = t.replace(chr(0x96d9), chr(0x53cc)).replace(chr(0x81fa), chr(0x53f0))
    for a in ("二人", "兩人", "貳人"):
        t = t.replace(a, chr(0x53cc) + "人")
    return t.replace("陽台", "")


# 保留房比對用 canon 名稱 (二人/双人/繁簡統一), 避免 mgr 命名變體漏比。
FEILEMI_RESERVED_CANON = frozenset(_canon(x) for x in FEILEMI_RESERVED)

# 忽略房型 (mgr 房名): 關房/開房兩個方向都不參與決策, 也不同時警告,
# 避免 sync 誤動 EPC 端對應房型的狀態。
# 榕樹二人房 (mgr 名稱) 對應 EPC「榕樹四人房」(htid=21192239, roomTypeId=202324330):
# EPC 端已於 2026-12-28 手動關房停止販售, 兩邊名稱不同無法自動比對,
# 明確忽略, 讓 sync 不會把它開回或關掉。
IGNORED_ROOMS = {"榕樹二人房"}
IGNORED_ROOMS_CANON = frozenset(_canon(x) for x in IGNORED_ROOMS)


def _match_room(pdname: str, catalog: dict) -> str | None:
    """mgr PDName -> EPC roomTypeId。回傳 None 表示比不到。

    順序: 正規化完全相等 -> 雙向子字串 -> 正規化後子字串。
    catalog: {roomTypeId(str): name}
    """
    if not pdname:
        return None
    p, c = _norm(pdname), _canon(pdname)
    exact = {rid: _norm(name) for rid, name in catalog.items()}
    for rid, n in exact.items():
        if n == p:
            return rid
    for rid, n in exact.items():
        if p and (p in n or n in p):
            return rid
    for rid, name in catalog.items():
        cn = _canon(name)
        if c and (c in cn or cn in c):
            return rid
    return None


def _feilemi_type(pdname: str) -> str | None:
    """飛樂米 mgr 房間名稱 -> 房型關鍵字 (二人/四人)。"""
    if "四人" in pdname:
        return "四人"
    if ("二人" in pdname or "兩人" in pdname
            or "双人" in pdname or "雙人" in pdname):
        return "二人"
    return None


def _match_feilemi_rids(catalog: dict) -> dict[str, str]:
    """EPC 目錄 -> {房型關鍵字: roomTypeId} (依 EPC 房型名稱的 二人/四人 關鍵字)。"""
    out: dict[str, str] = {}
    for rid, name in catalog.items():
        t = _feilemi_type(name)
        if t and t not in out:
            out[t] = rid
    return out


def _fetch_day(token: str, cpid: str, date: str, retries: int = 2) -> list[dict]:
    """逐日查 mgr 空房 (fetch_free_rooms 單日偶發 500, 重試)。"""
    last_exc = None
    for i in range(retries + 1):
        try:
            rows = mqr.fetch_free_rooms(pdtypeid=1, inner=1, cpid=cpid, dtstart=date, token=token)
            return [r for r in rows if str(r.get("Date") or "")[:10] == date]
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            if i < retries:
                time.sleep(2)
    raise mqr.FreeRoomError(f"{date} cpid={cpid} 查詢失敗: {last_exc}")


def _prop_match(prop: str, cpname: str) -> bool:
    if not prop or not cpname:
        return True
    a, b = _norm(prop), _norm(cpname)
    return a in b or b in a


def collect_room_states(htid: str, cpid: str, dates: list[str], token: str) -> list[dict]:
    """一般模式: 回傳 [{date, pdname, pdid, now, pd, full}] — full = NowPdCount<=0 (客滿)。"""
    prop = HTID_PROPERTY.get(htid, "")
    out: list[dict] = []
    for date in dates:
        rows = _fetch_day(token, cpid, date)
        scoped = [r for r in rows if _prop_match(prop, str(r.get("CPName") or ""))]
        if rows and not scoped:
            print(f"  [提示] {date} property '{prop}' 比不到 CPName, 用該公司全部列。")
            scoped = rows
        for r in scoped:
            if _canon(str(r.get("PDName") or "")) in IGNORED_ROOMS_CANON:
                continue  # 忽略房型: 不參與關房/開房決策 (見 IGNORED_ROOMS)
            now = int(r.get("NowPdCount") or 0)
            out.append({"date": date, "pdname": str(r.get("PDName") or ""),
                        "pdid": r.get("PDID"), "now": now,
                        "pd": int(r.get("PdCount") or 0), "full": now <= 0})
    return out


def collect_full_rooms(htid: str, cpid: str, dates: list[str], token: str) -> list[dict]:
    """一般模式: 只回傳客滿 (NowPdCount<=0) 的房型列。"""
    return [r for r in collect_room_states(htid, cpid, dates, token) if r["full"]]


def avail_rooms_by_name(states: list[dict]) -> dict[str, list[str]]:
    """一般模式: 可訂 (非客滿) 房型 -> 各晚日期列表 (供 Phase 2 開房比對)。"""
    out: dict[str, list[str]] = {}
    for r in states:
        if not r["full"]:
            out.setdefault(r["pdname"], []).append(r["date"])
    return out


def _runs_of_dates(dates: list[str]) -> list[tuple[str, str]]:
    """日期列表 -> 連續夜區間 [(start, end), ...]。"""
    ds = sorted(set(dates))
    out: list[tuple[str, str]] = []
    if not ds:
        return out
    start = prev = ds[0]
    d0 = datetime.date.fromisoformat(ds[0])
    for d in ds[1:]:
        dd = datetime.date.fromisoformat(d)
        if (dd - d0).days == (datetime.date.fromisoformat(prev) - d0).days + 1:
            prev = d
            continue
        out.append((start, prev))
        start = prev = d
    out.append((start, prev))
    return out


def collect_feilemi_counts(cpid: str, dates: list[str], token: str) -> dict[str, dict[str, int]]:
    """飛樂米模式: {date: {"二人": 可販數, "四人": 可販數}} (排除保留房)。"""
    counts: dict[str, dict[str, int]] = {}
    for date in dates:
        rows = _fetch_day(token, "105" if cpid in ("", None) else str(cpid), date)
        scoped = [r for r in rows if _prop_match("飛樂米", str(r.get("CPName") or ""))]
        if rows and not scoped:
            print(f"  [提示] {date} property '飛樂米' 比不到 CPName, 用該公司全部列。")
            scoped = rows
        c = {t: 0 for t in FEILEMI_TYPE_CAPS}
        for r in scoped:
            name = str(r.get("PDName") or "")
            if _canon(name) in FEILEMI_RESERVED_CANON:
                continue
            t = _feilemi_type(name)
            if t is None:
                print(f"  [警告] {date} 房間 '{name}' 看不出 二人/四人 房型, 跳過。")
                continue
            if int(r.get("NowPdCount") or 0) > 0:
                c[t] += 1
        counts[date] = c
    return counts


def feilemi_targets(counts: dict[str, dict[str, int]]) -> dict[str, dict[str, int]]:
    """可販數 -> EPC 目標庫存: min(可販, 上限)。"""
    out: dict[str, dict[str, int]] = {}
    for date, c in counts.items():
        out[date] = {t: min(n, cap) for t, (n, cap) in
                     ((t, (c.get(t, 0), FEILEMI_TYPE_CAPS[t])) for t in FEILEMI_TYPE_CAPS)}
    return out


def group_runs(full: list[dict]) -> list[dict]:
    """一般模式: 依 pdname 找連續客滿夜, 再依 (start,end) 分組。

    回傳 [{"start", "end", "rooms": [pdname, ...]}] (同區間多房型合併一次 API 呼叫)。
    """
    by_room: dict[str, set[str]] = {}
    for f in full:
        by_room.setdefault(f["pdname"], set()).add(f["date"])
    runs: dict[tuple[str, str], list[str]] = {}
    for room, dates in by_room.items():
        ds = sorted(dates)
        start = prev = ds[0]
        d0 = datetime.date.fromisoformat(ds[0])
        for d in ds[1:]:
            dd = datetime.date.fromisoformat(d)
            if (dd - d0).days == (datetime.date.fromisoformat(prev) - d0).days + 1:
                prev = d
                continue
            runs.setdefault((start, prev), []).append(room)
            start = prev = d
        runs.setdefault((start, prev), []).append(room)
    return [{"start": s, "end": e, "rooms": rooms} for (s, e), rooms in sorted(runs.items())]


def feilemi_runs(targets: dict[str, dict[str, int]]) -> list[dict]:
    """飛樂米模式: 每房型找「連續相同目標庫存」的夜區間。

    回傳 [{"start", "end", "type", "qty"}]。
    """
    dates = sorted(targets)
    runs: list[dict] = []
    for t in FEILEMI_TYPE_CAPS:
        start = prev = dates[0]
        cur_q = targets[dates[0]].get(t)
        d0 = datetime.date.fromisoformat(dates[0])
        for d in dates[1:]:
            q = targets[d].get(t)
            dd = datetime.date.fromisoformat(d)
            consecutive = (dd - d0).days == (datetime.date.fromisoformat(prev) - d0).days + 1
            if consecutive and q == cur_q:
                prev = d
                continue
            runs.append({"start": start, "end": prev, "type": t, "qty": cur_q})
            start = prev = d
            cur_q = q
        runs.append({"start": start, "end": prev, "type": t, "qty": cur_q})
    return runs


def run_phase2(htids: list[str], plans: dict, *, dry_run: bool, headless: bool,
               wait_login_s: int, report: dict | None = None) -> tuple[int, int]:
    """EPC 同步。plans: {htid: {"mode": "close"|"qty", ...}}。回傳 (ok, bad)。

    report: 可選 dict, 就地收集逐民宿動作明細 (供同步報告)。
    """
    ok = bad = 0
    rep = report if report is not None else {}
    with sync_playwright() as p:
        browser, ctx, pg, opened = open_epc_session(p, headless=headless, wait_login_s=wait_login_s)
        try:
            for htid in htids:
                plan = plans.get(htid)
                if not plan:
                    continue
                catalog, base = _room_catalog(pg, htid)
                d0 = datetime.date.fromisoformat(plan["start"])
                d1 = datetime.date.fromisoformat(plan["end"])
                dates = []
                cd = d0
                while cd <= d1:
                    dates.append(cd.isoformat())
                    cd += datetime.timedelta(days=1)

                if plan["mode"] == "qty":
                    rid_by_type = _match_feilemi_rids(catalog)
                    for t, rid in rid_by_type.items():
                        if t not in FEILEMI_TYPE_CAPS:
                            continue
                    for run in plan["runs"]:
                        t = run["type"]
                        rid = rid_by_type.get(t)
                        if rid is None:
                            bad += 1
                            print(f"  [警告] htid={htid} 飛樂米 EPC 目錄比不到 '{t}' 房型, 跳過。")
                            _rep_prop(rep, htid)["unmatched"].append(t)
                            continue
                        intent = [{"roomTypeId": rid, "qty": run["qty"], "state": -1,
                                   "name": catalog.get(rid, "")}]
                        payload = _build_payload(intent, run["start"], run["end"])
                        print(f"\n[htid={htid}] {run['start']}~{run['end']} {t}房 庫存->{run['qty']}"
                              f" (上限 {FEILEMI_TYPE_CAPS[t]}): {catalog.get(rid, '')}")
                        _rep_prop(rep, htid)["qty"].append(
                            (run["start"], run["end"], t, run["qty"]))
                        ok, bad = _apply_payload(pg, htid, base, intent, payload, dates_for(payload, run),
                                                 dry_run, ok, bad, htid)
                    continue

                # close mode
                matched: dict[tuple[str, str], list[str]] = {}
                for run in plan["runs"]:
                    rids: list[str] = []
                    for room in run["rooms"]:
                        rid = _match_room(room, catalog)
                        if rid is None:
                            bad += 1
                            print(f"  [警告] htid={htid} 房型 '{room}' 比不到 EPC roomTypeId, 跳過 (需人工)。")
                            _rep_prop(rep, htid)["unmatched"].append(room)
                        else:
                            rids.append(rid)
                    if rids:
                        matched.setdefault((run["start"], run["end"]), []).extend(rids)
                for (start, end), rids in sorted(matched.items()):
                    intent = [{"roomTypeId": rid, "qty": -1, "state": 0,
                               "name": catalog.get(rid, "")} for rid in sorted(set(rids))]
                    payload = _build_payload(intent, start, end)
                    print(f"\n[htid={htid}] {start}~{end} 關房 {len(intent)} 間: "
                          f"{[i['name'] for i in intent]}")
                    _rep_prop(rep, htid)["closes"].append(
                        (start, end, [i["name"] for i in intent]))
                    run_dates = []
                    cd = datetime.date.fromisoformat(start)
                    ed = datetime.date.fromisoformat(end)
                    while cd <= ed:
                        run_dates.append(cd.isoformat())
                        cd += datetime.timedelta(days=1)
                    ok, bad = _apply_payload(pg, htid, base, intent, payload, run_dates,
                                             dry_run, ok, bad, htid)

                # 開房方向: mgr 有可訂空房 + EPC 目前 closed -> 開回 (state=1, qty 不動)
                open_rooms = plan.get("open_rooms") or {}
                if open_rooms:
                    cur = _read_current(pg, htid, base, plan["start"], plan["end"])
                    closed_by_rid: dict[str, list[tuple[str, str]]] = {}
                    unmatched: list[str] = []
                    for room, ds in sorted(open_rooms.items()):
                        rid = _match_room(room, catalog)
                        if rid is None:
                            unmatched.append(room)
                            continue
                        closed_dates = [d for d in sorted(set(ds))
                                        if cur.get((rid, d)) is not None
                                        and not cur[(rid, d)]["open"]]
                        closed_by_rid.setdefault(rid, []).extend(_runs_of_dates(closed_dates))
                    if unmatched:
                        print(f"  [警告] htid={htid} 可訂房型比不到 EPC 目錄: {unmatched} (若 EPC 已關需人工開回)")
                        _rep_prop(rep, htid)["unmatched"].extend(unmatched)
                    span_rids: dict[tuple[str, str], list[str]] = {}
                    for rid, spans in closed_by_rid.items():
                        for span in spans:
                            rids = span_rids.setdefault(span, [])
                            if rid not in rids:
                                rids.append(rid)
                    for (start, end), rids in sorted(span_rids.items()):
                        intent = [{"roomTypeId": rid, "qty": -1, "state": 1,
                                   "name": catalog.get(rid, "")} for rid in sorted(set(rids))]
                        payload = _build_payload(intent, start, end)
                        print(f"\n[htid={htid}] {start}~{end} 開房 {len(intent)} 間 (mgr 可訂, EPC 原為關房): "
                              f"{[i['name'] for i in intent]}")
                        _rep_prop(rep, htid)["opens"].append(
                            (start, end, [i["name"] for i in intent]))
                        ok, bad = _apply_payload(pg, htid, base, intent, payload,
                                                 dates_for(payload, {"start": start, "end": end}),
                                                 dry_run, ok, bad, htid)
        finally:
            finish_session(browser, ctx, pg, opened)
    return ok, bad


def dates_for(payload: dict, run: dict) -> list[str]:
    d0 = datetime.date.fromisoformat(run["start"])
    d1 = datetime.date.fromisoformat(run["end"])
    out = []
    cd = d0
    while cd <= d1:
        out.append(cd.isoformat())
        cd += datetime.timedelta(days=1)
    return out


def _apply_payload(pg, htid: str, base: dict, intent: list, payload: dict,
                   run_dates: list[str], dry_run: bool, ok: int, bad: int,
                   tag: str) -> tuple[int, int]:
    if dry_run:
        print(f"  [dry-run] payload: {json.dumps(payload, ensure_ascii=False)}")
        ok += len(intent) * len(run_dates)
        return ok, bad
    resp = pg.evaluate(FETCH_JS, {"url": INVENTORY_API.format(htid=htid),
                                  "body": json.dumps(payload)})
    print(f"  POST -> {resp['status']} {resp['text'][:160]}")
    if resp["status"] != 200:
        bad += len(intent) * len(run_dates)
        screenshot(pg, f"sync-fail-{htid}")
        return ok, bad
    time.sleep(3)  # 等 EPC 狀態落地, 避免快取延遲誤判
    cur = _read_current(pg, htid, base, run_dates[0], run_dates[-1])
    for it in intent:
        for d in run_dates:
            c = cur.get((it["roomTypeId"], d))
            if c is None:
                bad += 1
                print(f"  [驗證不符] {htid} {it['name']} {d}: 無資料")
            elif it["qty"] != -1 and c["inv"] != it["qty"]:
                bad += 1
                print(f"  [驗證不符] {htid} {it['name']} {d}: 庫存 expect {it['qty']} got {c['inv']}")
            elif it["state"] != -1 and c["open"] != (it["state"] == 1):
                bad += 1
                print(f"  [驗證不符] {htid} {it['name']} {d}: 狀態不符 open={c['open']}")
            else:
                ok += 1
    return ok, bad


# ---- 同步報告: 收集結果 -> events-epc-watch-status (EventHandle -> 通知管理者) ----
KAFKA_BROKERS = [b.strip() for b in os.environ.get("KAFKA_BROKERS", "192.168.1.83:29092").split(",") if b.strip()]
TOPIC_WATCH_STATUS = os.environ.get("KAFKA_TOPIC_EPC_WATCH_STATUS", "events-epc-watch-status")
REPORT_SOURCE = "sync-rooms-mgr-to-epc"


def _rep_prop(rep: dict, htid: str) -> dict:
    """報告裡每家民宿的條目(延遲建立)。"""
    return rep.setdefault(htid, {"closes": [], "opens": [], "qty": [], "unmatched": []})


def _md(s: str) -> str:
    d = datetime.date.fromisoformat(s)
    return f"{d.month}/{d.day}"


def _span(a: str, b: str) -> str:
    return _md(a) if a == b else f"{_md(a)}~{_md(b)}"


def format_report_text(rep: dict, d_from: str, d_to: str, htids: list[str],
                       ok: int, bad: int, *, started_at: str,
                       failed: bool = False, error: str = "",
                       notes: list[str] | None = None) -> str:
    """報告文字(純函數, 供測試)。逐民宿列 關房/開房/庫存調整/比不到。"""
    lines = [f"[EPC 房況同步報告] {started_at}",
             f"範圍: {d_from} ~ {d_to} ({len(htids)} 家)"]
    if failed:
        lines.append("狀態: 失敗")
        if error:
            lines.append(f"原因: {str(error)[:200]}")
    for h in htids:
        prop = HTID_PROPERTY.get(h, h)
        e = rep.get(h) or {}
        entries = e.get("closes", []) + e.get("opens", []) + e.get("qty", [])
        if not entries and not failed:
            lines.append(f"\n{prop}\n  (無動作)")
            continue
        lines.append(f"\n{prop}")
        for start, end, names in e.get("closes", []):
            lines.append(f"  關房 {_span(start, end)}: {'、'.join(names)}")
        for start, end, names in e.get("opens", []):
            lines.append(f"  開房 {_span(start, end)}: {'、'.join(names)}")
        for start, end, t, qty in e.get("qty", []):
            lines.append(f"  {t}房 {_span(start, end)} 庫存 {qty}")
        if e.get("unmatched"):
            lines.append(f"  比不到: {'、'.join(sorted(set(e['unmatched'])))}")
    if notes:
        lines.extend(notes)
    if not failed:
        tail = "" if not bad else "(明細見 sync-rooms.log)"
        lines.append(f"\n合計: 同步 {ok} 項, 異常 {bad} 項{tail}")
    return "\n".join(lines)


def build_report_event(rep: dict, d_from: str, d_to: str, htids: list[str],
                       ok: int, bad: int, *, started_at: str,
                       failed: bool = False, error: str = "",
                       notes: list[str] | None = None) -> dict:
    return {
        "event": "sync_report",
        "source": REPORT_SOURCE,
        "ok": (not failed) and bad == 0,
        "range": {"from": d_from, "to": d_to},
        "htids": htids,
        "summary": {"synced": ok, "bad": bad},
        "failed": bool(failed),
        "error": str(error or "")[:300],
        "text": format_report_text(rep, d_from, d_to, htids, ok, bad,
                                   started_at=started_at, failed=failed,
                                   error=error, notes=notes),
        "detected_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
    }


def publish_report(event: dict) -> None:
    """sync_report 發到 events-epc-watch-status(由 EventHandle 通知管理者)。

    best-effort: 發布失敗只印訊息, 不影響同步結果的 exit code。
    """
    try:
        from kafka import KafkaProducer
        producer = KafkaProducer(
            bootstrap_servers=KAFKA_BROKERS,
            key_serializer=lambda s: s.encode("utf-8") if isinstance(s, str) else s,
            value_serializer=lambda v: json.dumps(v, ensure_ascii=False).encode("utf-8"),
            request_timeout_ms=30000,
            max_block_ms=30000,
        )
        producer.send(TOPIC_WATCH_STATUS, key="sync-report", value=event).get(timeout=30)
        producer.flush(timeout=30)
        producer.close(timeout=10)
        print(f"[report] sync_report 已發布 -> {TOPIC_WATCH_STATUS}")
    except Exception as exc:  # noqa: BLE001
        print(f"[report] Kafka 發布失敗 (不影響同步結果): {exc}")


def main(argv: list[str] | None = None) -> int:
    setup_stdio()
    ap = argparse.ArgumentParser(description="mgr125 房間狀況 -> EPC 庫存同步 (防超賣)")
    ap.add_argument("--htid", default="-1", help="民宿 id; -1 = 全部 (預設)")
    ap.add_argument("--from", dest="d_from", required=True, help="開始日期 YYYY-MM-DD (含)")
    ap.add_argument("--to", dest="d_to", required=True, help="結束日期 YYYY-MM-DD (含)")
    ap.add_argument("--dry-run", action="store_true", help="只印同步計劃/payload 不送出")
    ap.add_argument("--yes", action="store_true", help="跳过確認提示")
    ap.add_argument("--headless", action="store_true")
    ap.add_argument("--timeout", type=int, default=600, help="等待人工登入上限秒數")
    ap.add_argument("--no-report", action="store_true",
                    help="不發同步報告 (預設: 完成/失敗都發 sync_report 到 Kafka -> 通知管理者)")
    args = ap.parse_args(argv)

    d0 = datetime.date.fromisoformat(args.d_from)
    d1 = datetime.date.fromisoformat(args.d_to)
    if d0 > d1:
        print(f"錯誤: 開始日期 {args.d_from} 晚於結束日期 {args.d_to}")
        return 2
    dates = []
    cd = d0
    while cd <= d1:
        dates.append(cd.isoformat())
        cd += datetime.timedelta(days=1)

    if args.htid in ("-1", ""):
        htids = list(HTID_CPIDS.keys())
    else:
        htids = [h.strip() for h in args.htid.split(",") if h.strip()]
        unknown = [h for h in htids if h not in HTID_CPIDS]
        if unknown:
            print(f"錯誤: 未知 htid {unknown}; 對照表: {HTID_CPIDS}")
            return 2

    token = mqr.DEFAULT_TOKEN
    t0 = time.time()
    started_at = datetime.datetime.now().astimezone().strftime("%Y-%m-%d %H:%M")
    rep: dict = {}

    def send_report(ok: int, bad: int, *, failed: bool = False, error: str = "",
                    notes: list[str] | None = None) -> None:
        if args.dry_run or args.no_report:
            return
        ev = build_report_event(rep, args.d_from, args.d_to, htids, ok, bad,
                                started_at=started_at, failed=failed, error=error,
                                notes=notes)
        print(f"\n=== 報告: 發布 sync_report (耗時 {time.time() - t0:.0f}s) ===")
        publish_report(ev)

    print(f"=== Phase 1: mgr125 房間檢查 ({', '.join(htids)}) {args.d_from} ~ {args.d_to} ===")
    plans: dict[str, dict] = {}
    for htid in htids:
        cpid = str(HTID_CPIDS.get(htid) or "")
        prop = HTID_PROPERTY.get(htid, "")
        mode = "qty" if htid == FEILEMI_HTID else "close"
        print(f"\n[htid={htid}] {prop} (cpid={cpid}, 模式={'數量同步' if mode == 'qty' else '逐間關房'})")
        try:
            if mode == "qty":
                counts = collect_feilemi_counts(cpid, dates, token)
                targets = feilemi_targets(counts)
                for date in dates:
                    c, tg = counts[date], targets[date]
                    print(f"  {date}: 可販 二人 {c['二人']} 四人 {c['四人']}"
                          f" -> EPC 目標 二人 {tg['二人']}/{FEILEMI_TYPE_CAPS['二人']}"
                          f" 四人 {tg['四人']}/{FEILEMI_TYPE_CAPS['四人']}")
                runs = feilemi_runs(targets)
                changed = [r for r in runs if r["qty"] is not None]
                if not changed:
                    print("  無目標庫存異動。")
                    continue
                plans[htid] = {"mode": "qty", "start": dates[0], "end": dates[-1], "runs": runs}
            else:
                states = collect_room_states(htid, cpid, dates, token)
                full = [r for r in states if r["full"]]
                open_rooms = avail_rooms_by_name(states)
                if not full and not open_rooms:
                    print("  區間內無房型資料, 无需同步。")
                    continue
                for f in full:
                    print(f"  客滿: {f['date']} {f['pdname']} (PDID={f['pdid']}, 可訂 {f['now']}/{f['pd']})")
                for name, ds in sorted(open_rooms.items()):
                    print(f"  可訂: {name} ({len(ds)} 晚: {ds[0]}~{ds[-1]})")
                plans[htid] = {"mode": "close", "start": dates[0], "end": dates[-1],
                               "runs": group_runs(full) if full else [],
                               "open_rooms": open_rooms}
        except mqr.AuthError as exc:
            print(f"錯誤: MGR_TOKEN 無效/過期: {exc}")
            send_report(0, 0, failed=True, error=f"MGR_TOKEN 無效/過期: {exc}")
            return 2
        except mqr.FreeRoomError as exc:
            print(f"錯誤: {exc}")
            send_report(0, 0, failed=True, error=str(exc))
            return 2

    if not plans:
        print("\n=== 完成: 區間內没有需要同步的房型 ===")
        send_report(0, 0, notes=["區間內没有需要同步的房型"])
        return 0

    print(f"\n=== Phase 2: EPC 同步計劃 ===")
    for h, plan in plans.items():
        for r in plan["runs"]:
            if plan["mode"] == "qty":
                print(f"  [htid={h}] {r['start']}~{r['end']} {r['type']}房 庫存->{r['qty']}")
            else:
                print(f"  [htid={h}] {r['start']}~{r['end']} 關房: {', '.join(r['rooms'])}")
        for name, ds in sorted((plan.get("open_rooms") or {}).items()):
            print(f"  [htid={h}] 開房候選 (mgr 可訂): {name} ({ds[0]}~{ds[-1]}, {len(ds)} 晚)")

    if not args.dry_run and not args.yes:
        ans = input("\n確認同步? [y/N] ").strip().lower()
        if ans not in ("y", "yes"):
            print("已取消。")
            return 0

    try:
        ok, bad = run_phase2(list(plans.keys()), plans, dry_run=args.dry_run,
                             headless=args.headless, wait_login_s=args.timeout,
                             report=rep)
    except Exception as exc:  # noqa: BLE001  (session 失效/未预期例外 -> 失敗報告)
        print(f"錯誤: Phase 2 失敗: {type(exc).__name__}: {exc}")
        send_report(0, 0, failed=True, error=f"{type(exc).__name__}: {exc}")
        return 1
    print(f"\n=== 摘要: 同步 {ok} 項, 異常 {bad} 項 ===")
    send_report(ok, bad, notes=(["部分驗證不符, 請人工確認 (明細見 sync-rooms.log)"] if bad else None))
    if bad:
        print("有異常項 (見上方警告/驗證不符), 請人工確認。")
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
