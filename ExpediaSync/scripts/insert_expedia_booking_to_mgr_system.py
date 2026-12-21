"""insert_expedia_booking_to_mgr_system.py - 把 EPC 新訂單接入 mgr125 管理站。

輸入一則 events-epc-booking 的 new_booking 事件 (JSON), 流程:
  1) 用 mgr_query_room_state.fetch_free_rooms 逐夜查詢管理站空房狀況
     (checkin ~ checkout-1, 每晚一個 dtStart)。
  2) 「連續空房」判定: 每一夜的空房房型集合取交集 —
     必須有「同一間房 (PDID)」在預定期間每一夜都可訂, 才算有連續空房。
     (例: 三天兩夜, A 房只有 2/17 空、B 房只有 2/18 空 -> 交集為空 -> 超賣)
  3) 有連續空房 -> mgr_insert_newbooking() -> 整合呼叫 mgr_demand_insert 建同業需求單
     (代表公司=民宿, 訂位姓名/連絡電話, 同業訂購 Expedia, 逐夜訂房含連續空房檢查;
      --dry-run 只演練不建單)
     無連續空房 -> mgr_insert_overbooking()  (打印「系統已經沒有空房, 超賣, 需要人工處理」)

範圍比對:
  - 民宿: 事件的 property 比對資料列的 CPName (比不到退回全部公司)。
  - 房型: 事件的 room 與 PDName 雙向子字串比對; 子字串比不到時用「房型關鍵字」
    對應: EPC 名含 四人/quad -> mgr 四人房; 含 二人/兩人/双人/double ->
    mgr 二人/兩人/双人房。關鍵字也比不到 -> 轉人工處理 (不退回其他房型誤接);
    事件房名無關鍵字時退回該民宿全部房型。--room-match 0 可关闭比對。
    飛樂米 (cpid=105) 一律排除保留房 (北冰洋四人房/印度洋双人房/天空藍双人房)。
  - 多夜連續住: 候選房型必須「同一間 PDID 每一夜都可訂」才算有連續空房,
    不能連續住 -> 超賣人工處理。

事件來源: expedia_booking_watcher.py 發布到 Kafka events-epc-booking 的內容, 例:
  {"event":"new_booking","htid":"21192239","property":"藍海天晴",
   "confirmation_number":"2625677105","guest":"建聖 陳",
   "checkin":"2027-02-17","checkout":"2027-02-19","room":"Standard Double Room", ...}

用法:
  python scripts/insert_expedia_booking_to_mgr_system.py --event-file event.json
  type event.json | python scripts/insert_expedia_booking_to_mgr_system.py
  python scripts/insert_expedia_booking_to_mgr_system.py --event "{...}"
  --cpid 指定公司 (預設 auto: 依事件 property 自動找出對應公司編號);
  --room-match 0 關閉房型比對。公司候選清單可用 .env 的 MGR_CPIDS (預設 1,2,105)。

設定: 自動載入 ExpediaSync/.env (MGR_TOKEN 等, 同 mgr_query_room_state.py)。
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import sys

import mgr_query_room_state as mqr

ROOM_MATCH_DEFAULT = 1

# htid -> mgr125 公司編號 (cpid) 對照表: 每則 new_booking 事件必帶單一 htid,
# 直接對照最確定; 可用 .env 的 MGR_HTID_CPIDS (JSON) 覆蓋/擴充。
# 21192239=藍海天晴, 21192356=藍海風晴, 35574540=飛樂米星空號
import os as _os
try:
    HTID_CPIDS = json.loads(_os.environ.get("MGR_HTID_CPIDS") or "{}") or {
        "21192239": "2",
        "21192356": "1",
        "35574540": "105",
    }
except ValueError:
    HTID_CPIDS = {"21192239": "2", "21192356": "1", "35574540": "105"}

# ---- 飛樂米保留房 + 房型關鍵字比對 ----
# 保留房為管理者使用, 不對外販售: 不納入 EPC 訂單候選 (cpid=105)。
FEILEMI_CPIDS = {"105"}
FEILEMI_RESERVED = {"北冰洋四人房", "印度洋双人房", "天空藍双人房"}


def _canon_name(s: str) -> str:
    """房型名稱正規化 (與 sync_rooms_from_mgr_to_expedia 一致):
    去空白/大小寫, 繁簡统一, 二人/兩人 -> 双人, 去掉陽台。"""
    t = "".join((s or "").split()).lower()
    t = t.replace(chr(0x96d9), chr(0x53cc)).replace(chr(0x81fa), chr(0x53f0))
    for a in ("二人", "兩人", "貳人"):
        t = t.replace(a, chr(0x53cc) + "人")
    return t.replace("陽台", "")


FEILEMI_RESERVED_CANON = frozenset(_canon_name(x) for x in FEILEMI_RESERVED)


def _room_type_keyword(room_name: str) -> str | None:
    """EPC 房名 -> 房型關鍵字: 四人/二人; 判不出回 None。

    canon 正規化後 (雙/双 統一為 双, 二人/兩人 -> 双人):
    四人: 含 四人 / quad (quad~quadruple); 二人: 含 双人 / double。
    """
    t = _canon_name(room_name)
    if "四人" in t or "quad" in t:
        return "四人"
    if "双人" in t or "double" in t:
        return "二人"
    return None


def _pd_matches_type(pdname: str, kw: str) -> bool:
    """mgr 房名是否屬 四人/二人 房型 (canon 正規化, 兼顧 雙/双 與 二人/兩人 變體)。"""
    t = _canon_name(pdname)
    if kw == "四人":
        return "四人" in t
    return "双人" in t


# ---- Kafka 告警 (manual_action_required -> events-epc-alert, EpcAlertHandler 消費) ----
def _build_alert_payload(ev: dict, kind: str, detail: list[str] | None) -> dict:
    """manual_action_required 告警 payload (純函數, 供測試)。"""
    return {
        "event": "manual_action_required",
        "source": "insert_expedia_booking_to_mgr_system",
        "kind": kind,  # overbooking / room_type_unmatched / insert_failed
        "htid": str(ev.get("htid") or ""),
        "property": str(ev.get("property") or ""),
        "confirmation_number": str(ev.get("confirmation_number") or ""),
        "guest": str(ev.get("guest") or ""),
        "checkin": str(ev.get("checkin") or ""),
        "checkout": str(ev.get("checkout") or ""),
        "room": str(ev.get("room") or ""),
        "detail": list(detail or []),
        "detected_at": _dt.datetime.now().astimezone().isoformat(timespec="seconds"),
    }


def emit_manual_alert(ev: dict, kind: str, detail: list[str] | None = None) -> None:
    """Best-effort 發 manual_action_required 告警到 events-epc-alert
    (EpcAlertHandler 消費 -> LINE 通知管理者 + mgr 待處理需求單)。
    Kafka 失敗只警告, 不影響主流程。"""
    payload = _build_alert_payload(ev, kind, detail)
    topic = _os.environ.get("KAFKA_TOPIC_EPC_ALERT", "events-epc-alert")
    try:
        from kafka import KafkaProducer  # pyright: ignore[reportMissingModuleSource]
        brokers = [b.strip() for b in (_os.environ.get("KAFKA_BROKERS") or "192.168.1.83:29092").split(",") if b.strip()]
        p = KafkaProducer(
            bootstrap_servers=brokers,
            value_serializer=lambda v: json.dumps(v, ensure_ascii=False).encode("utf-8"),
        )
        md = p.send(topic, key=(payload["confirmation_number"] or "alert").encode("utf-8"),
                    value=payload).get(timeout=15)
        p.close()
        print(f"[alert] 已發 {topic} (p{md.partition}@{md.offset}) kind={kind}")
    except Exception as exc:
        print(f"[alert] Kafka 告警發送失敗 (不影響主流程): {exc}", file=sys.stderr)


def load_event(args) -> dict:
    """從 --event / --event-file / stdin 讀事件 JSON。"""
    raw = None
    if args.event:
        raw = args.event
    elif args.event_file:
        from pathlib import Path
        raw = Path(args.event_file).read_text(encoding="utf-8-sig")
    elif not sys.stdin.isatty():
        raw = sys.stdin.read()
    if not raw or not raw.strip():
        raise SystemExit("錯誤: 請用 --event / --event-file / stdin 提供事件 JSON。")
    try:
        ev = json.loads(raw)
    except ValueError as exc:
        raise SystemExit(f"錯誤: 事件 JSON 解析失敗: {exc}")
    if not isinstance(ev, dict):
        raise SystemExit("錯誤: 事件內容須為 JSON 物件。")
    return ev


def _nights(checkin: str, checkout: str) -> list[str]:
    """checkin(含) ~ checkout(不含) 的每一夜日期字串。"""
    d0 = _dt.date.fromisoformat(checkin)
    d1 = _dt.date.fromisoformat(checkout)
    if d1 <= d0:
        raise SystemExit(f"錯誤: checkout({checkout}) 須晚於 checkin({checkin})。")
    out = []
    d = d0
    while d < d1:
        out.append(d.isoformat())
        d += _dt.timedelta(days=1)
    return out


def _norm(s: str) -> str:
    return "".join((s or "").split()).lower()


def _filter_date(rows: list[dict], date: str) -> list[dict]:
    """fetch_free_rooms 一次回傳約 7 天資料; 只留指定日期 (Date 空的列保留, 供測試)。"""
    return [r for r in rows if not str(r.get("Date") or "") or str(r["Date"])[:10] == date]


def _scope_rows(rows: list[dict], ev: dict, room_match: int, cpid: str = "",
                note: list[str] | None = None) -> list[dict]:
    """依事件篩選範圍: 先民宿 (property ~ CPName), 再房型 (room ~ PDName)。

    房型比對順序: 雙向子字串 -> 房型關鍵字 (四人/quad, 二人/兩人/双人/double)
    -> 關鍵字也比不到時回空集合 (轉人工處理, 不退回其他房型誤接);
    事件房名無關鍵字時退回該民宿全部房型。
    飛樂米 (cpid 在 FEILEMI_CPIDS) 排除保留房。note 給定時附加比對軌跡。
    """
    if rows and ev.get("property"):
        by_cp = [r for r in rows if _norm(ev["property"]) in _norm(r.get("CPName", "")) or _norm(r.get("CPName", "")) in _norm(ev["property"])]
        if by_cp:
            rows = by_cp
    if str(cpid) in FEILEMI_CPIDS:
        rows = [r for r in rows
                if _canon_name(str(r.get("PDName") or "")) not in FEILEMI_RESERVED_CANON]
    if room_match and rows and ev.get("room"):
        by_pd = [r for r in rows if _norm(ev["room"]) in _norm(r.get("PDName", "")) or _norm(r.get("PDName", "")) in _norm(ev["room"])]
        if by_pd:
            rows = by_pd
        else:
            kw = _room_type_keyword(str(ev.get("room") or ""))
            room = str(ev.get("room") or "")
            if kw is None:
                pass  # 無關鍵字: 退回全部房型 (原行為)
            else:
                by_kw = [r for r in rows if _pd_matches_type(str(r.get("PDName") or ""), kw)]
                if by_kw:
                    if note is not None:
                        note.append(f"房型比對: EPC '{room}' -> '{kw}' 關鍵字, mgr 候選 {len(by_kw)} 間")
                    rows = by_kw
                else:
                    if note is not None:
                        note.append(f"房型比對: EPC '{room}' -> '{kw}' 關鍵字, mgr 端無對應房型, 轉人工處理")
                    rows = []
    return rows


def _room_label(r: dict) -> str:
    return f"{r.get('CPName', '')} {r.get('PDName', '')} (PDID={r.get('PDID')})"


def _resolve_cpid(ev: dict, cpid_arg: str, pdtypeid: int, token: str,
                  first_date: str) -> tuple[str, list[dict], list[dict]]:
    """決定用哪個 cpid 查詢, 回傳 (cpid, 第一夜rows, 第一夜rows的scoped集合)。

    cpid_arg == 'auto' (預設): 依候選清單 (env MGR_CPIDS, 預設 1,2,105) 逐家查第一夜,
    用事件的 property 比對 CPName, 命中即用該家; 都不中就退回第一家有資料的。
    其餘: 直接用指定值。
    """
    if cpid_arg and cpid_arg.lower() != "auto":
        rows = mqr.fetch_free_rooms(pdtypeid=pdtypeid, inner=1, cpid=cpid_arg, dtstart=first_date, token=token)
        return cpid_arg, rows, _scope_rows(rows, ev, 1, cpid_arg)
    # auto: (1) htid 對照表優先 (每則事件必帶單一 htid, 最確定)
    import os
    htid = str(ev.get("htid") or "").strip()
    mapped = HTID_CPIDS.get(htid)
    if mapped:
        try:
            rows = mqr.fetch_free_rooms(pdtypeid=pdtypeid, inner=1, cpid=mapped, dtstart=first_date, token=token)
        except mqr.AuthError:
            raise
        except mqr.FreeRoomError as exc:
            print(f"[提示] htid={htid} 對照到 cpid={mapped} 但查詢失敗 ({exc}), 改走名稱比對。")
        else:
            return mapped, rows, _scope_rows(rows, ev, 1, mapped)
    # (2) fallback: property 名稱比對候選清單
    candidates = [c.strip() for c in (os.environ.get("MGR_CPIDS") or "1,2,105").split(",") if c.strip()]
    first = None
    for c in candidates:
        try:
            rows = mqr.fetch_free_rooms(pdtypeid=pdtypeid, inner=1, cpid=c, dtstart=first_date, token=token)
        except mqr.FreeRoomError:
            continue
        scoped_cp = _scope_rows(rows, ev, 0)  # 只比民宿, 不比房型
        cps = {str(x) for x in (r.get("CPName") for r in scoped_cp) if x}
        prop = str(ev.get("property") or "")
        if prop and cps and any(_norm(prop) in _norm(x) or _norm(x) in _norm(prop) for x in cps):
            return c, rows, _scope_rows(rows, ev, 1, c)
        if first is None and rows:
            first = (c, rows)
    if first:
        print(f"[提示] property '{ev.get('property')}' 比不到任何公司 CPName, 改用 {first[0]}。")
        return first[0], first[1], _scope_rows(first[1], ev, 1, first[0])
    raise SystemExit(f"錯誤: 候選公司 {candidates} 都查無 '{first_date}' 空房資料。")


def _night_available(rows: list[dict]) -> dict:
    """單一夜的可訂集合: {PDID: (label, 可訂數)}; 只認 NowPdCount > 0。"""
    out = {}
    for r in rows:
        n = int(r.get("NowPdCount") or 0)
        if n > 0:
            out[str(r.get("PDID"))] = (_room_label(r), n)
    return out


def consecutive_check(nights_avail: list[dict]) -> dict:
    """純函數: 各夜可訂集合取交集 -> 連續空房判定。

    nights_avail: [{date, available: {PDID: (label, n)}, ...}, ...]
    回傳 {all_available, common: {PDID: (label, 各夜最小可訂數)}, per_night: [...]}
    """
    if not nights_avail:
        return {"all_available": False, "common": {}, "per_night": []}
    common = dict(nights_avail[0]["available"])
    for night in nights_avail[1:]:
        common = {pid: (info[0], min(info[1], night["available"][pid][1]))
                  for pid, info in common.items() if pid in night["available"]}
    return {
        "all_available": bool(common),
        "common": common,
        "per_night": [{"date": n["date"], "available_count": len(n["available"])} for n in nights_avail],
    }


def check_availability(ev: dict, cpid: str, pdtypeid: int, room_match: int) -> dict:
    """逐夜查空房 -> 连续空房交集判定。"""
    checkin = str(ev.get("checkin") or "").strip()
    checkout = str(ev.get("checkout") or "").strip()
    if not checkin or not checkout:
        raise SystemExit("錯誤: 事件缺少 checkin/checkout 欄位。")
    token = mqr.DEFAULT_TOKEN
    dates = _nights(checkin, checkout)
    try:
        cpid, rows0, scoped0 = _resolve_cpid(ev, cpid, pdtypeid, token, dates[0])
    except mqr.AuthError as exc:
        raise SystemExit(f"錯誤: MGR_TOKEN 無效/過期: {exc}")
    print(f"  公司: cpid={cpid}")
    scope_note: list[str] = []
    scoped0 = _scope_rows(_filter_date(rows0, dates[0]), ev, room_match, cpid, scope_note)
    nights_avail = [{"date": dates[0], "rows": len(scoped0), "available": _night_available(scoped0)}]
    for date in dates[1:]:
        try:
            rows = mqr.fetch_free_rooms(pdtypeid=pdtypeid, inner=1, cpid=cpid, dtstart=date, token=token)
        except mqr.AuthError as exc:
            raise SystemExit(f"錯誤: MGR_TOKEN 無效/過期: {exc}")
        except mqr.FreeRoomError as exc:
            raise SystemExit(f"錯誤: 查詢 {date} 空房失敗: {exc}")
        # fetch 回傳約 7 天窗口 -> 先筛日期再 scope (否則其他夜的列混入本夜判定)
        scoped = _scope_rows(_filter_date(rows, date), ev, room_match, cpid, scope_note)
        nights_avail.append({"date": date, "rows": len(scoped), "available": _night_available(scoped)})
    result = consecutive_check(nights_avail)
    result["cpid"] = cpid
    result["scope_notes"] = list(dict.fromkeys(scope_note))
    result["nights_detail"] = [
        {"date": n["date"], "rooms": n["rows"], "available": len(n["available"])} for n in nights_avail
    ]
    return result


def _fmt_common(common: dict, limit: int = 8) -> str:
    items = list(common.items())
    head = "; ".join(f"{info[0]} x{info[1]}" for _pid, info in items[:limit])
    if len(items) > limit:
        head += f"; ... 共 {len(items)} 種"
    return head


def _pick_pdid(common: dict) -> str:
    """從連續空房交集選房型: 每晚最少可訂數最多者優先, 同量以 PDID 遞增取先。"""
    def key(pid: str):
        n = int(common[pid][1])
        return (-n, int(pid) if str(pid).isdigit() else 0)
    return sorted(common, key=key)[0]


def mgr_insert_newbooking(ev: dict, av: dict, dry_run: bool = False) -> int:
    """整合 mgr_demand_insert: 為 EPC 訂房建 mgr125 同業需求單 (含逐夜住房訂房)。

    - cpid: 空房查詢結果 av["cpid"] 優先, 退回 HTID_CPIDS 的 htid 對照表。
    - 房型: 從連續空房交集 av["common"] 挑每晚可訂數最多的一間 (_pick_pdid)。
    - 訂位姓名: 事件 guest (缺時用 EPC{確認號}); 連絡電話: 事件 tel/phone,
      缺時用 EPC{確認號} (server 要求電話欄非空, 實測任意非空文字可過)。
    - 同業訂購: --source Expedia (寫入備註); 備註另帶 EPC 確認號。
    回傳 mgr_demand_insert.main() 的 exit code (0=成功; 2=建單失敗已自動回收)。
    """
    import mgr_demand_insert as mdi
    htid = str(ev.get("htid") or "").strip()
    cpid = str(av.get("cpid") or HTID_CPIDS.get(htid) or "").strip()
    if not cpid:
        print(f"[錯誤] 無法決定 cpid (htid={htid or '?'} 不在對照表, 空房結果也無 cpid)。", file=sys.stderr)
        return 2
    conf = str(ev.get("confirmation_number") or "").strip()
    checkin = str(ev.get("checkin") or "").strip()
    checkout = str(ev.get("checkout") or "").strip()
    common = av.get("common") or {}
    if not common:
        print("[錯誤] 無連續空房房型可選 (common 為空)。", file=sys.stderr)
        return 2
    nights = _nights(checkin, checkout) if checkin and checkout else []
    if not nights:
        print("[錯誤] 事件缺少或無效的 checkin/checkout。", file=sys.stderr)
        return 2
    pdid = _pick_pdid(common)
    label, minavail = common[pdid]
    name = str(ev.get("guest") or "").strip() or (f"EPC{conf}" if conf else "EPC客人")
    tel = str(ev.get("tel") or ev.get("phone") or "").strip() or (f"EPC{conf}" if conf else "EPC0000000")
    memo = f"EPC確認號 {conf}" if conf else "EPC"
    argv = ["--cpid", cpid, "--date", nights[0], "--nights", str(len(nights)),
            "--pdid", pdid, "--qty", "1", "--name", name, "--tel", tel,
            "--source", "Expedia", "--memo", memo]
    if dry_run:
        argv.append("--dry-run")
    print(f"  訂房房型: {label} (每晚最少可訂 {minavail}) | 連續空房候選: {_fmt_common(common)}")
    rc = mdi.main(argv)
    if rc == 0:
        if dry_run:
            print("串接到系統預定 (dry-run: 未實際建單)")
        else:
            print(f"串接到系統預定: {ev.get('property', '')} #{conf} | {name} | {checkin} ~ {checkout} | {label}")
    else:
        print(f"[警告] mgr_demand_insert 回傳 rc={rc} (建單失敗, 已在同一 session 自動回收)。", file=sys.stderr)
    return rc


def mgr_insert_overbooking(ev: dict, av: dict) -> None:
    """(預留) 超賣 handling; 目前只打印。"""
    print("系統已經沒有空房, 超賣, 需要人工處理")
    print(f"  確認號: {ev.get('confirmation_number', '?')} | 民宿: {ev.get('htid', '?')} {ev.get('property', '')}")
    print(f"  客人: {ev.get('guest', '')} | {ev.get('checkin')} ~ {ev.get('checkout')} | 房型: {ev.get('room', '')}")
    for n in av.get("scope_notes") or []:
        if "人工處理" in n:
            print(f"  原因: {n}")
    for n in av["nights_detail"]:
        flag = "有空房" if n["available"] else "客滿"
        print(f"  - {n['date']}: {flag} (候選 {n['rooms']} 種, 可訂 {n['available']} 種)")
    if not any(n["available"] for n in av["nights_detail"]):
        print("  原因: 預定期間内有夜晚完全無空房。")
    else:
        print("  原因: 各夜雖有空房, 但無「同一間房」可連續住满整個期間 (交集為空)。")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="EPC 新訂單 -> 查 mgr125 連續空房 -> 接入或標記超賣")
    src = p.add_mutually_exclusive_group()
    src.add_argument("--event", help="事件 JSON 字串")
    src.add_argument("--event-file", help="事件 JSON 檔路徑")
    p.add_argument("--cpid", default="auto", help="公司編號 (預設 auto: 依 property 自動比對; 可用 .env MGR_CPIDS 設定候選清單)")
    p.add_argument("--pdtypeid", type=int, default=1, help="產品類別 (預設 1=住宿)")
    p.add_argument("--room-match", type=int, default=ROOM_MATCH_DEFAULT,
                   help="1=比對民宿/房型名稱(比不到退回全部); 0=不比對名稱 (預設 1)")
    p.add_argument("--dry-run", action="store_true", help="有空房時只演練 mgr_demand_insert, 不實際建單")
    args = p.parse_args(argv)

    ev = load_event(args)
    if str(ev.get("event") or "") and str(ev["event"]) != "new_booking":
        print(f"[警告] 事件類型為 {ev.get('event')}, 本腳本設計處理 new_booking, 仍繼續處理。")

    print(f"[1/2] 查詢 mgr125 空房 (cpid={args.cpid}, {ev.get('checkin')} ~ {ev.get('checkout')}) ...")
    av = check_availability(ev, args.cpid, args.pdtypeid, args.room_match)
    for n in av.get("scope_notes") or []:
        print(f"  [比對] {n}")
    if av["all_available"]:
        print(f"[2/2] 有連續空房 ({len(av['common'])} 種房型每晚皆可訂):")
        rc = mgr_insert_newbooking(ev, av, dry_run=args.dry_run)
        if rc != 0 and not args.dry_run:
            emit_manual_alert(ev, "insert_failed", [f"mgr_demand_insert rc={rc} (建單失敗,  see [epc-insert] log)"])
        return rc
    print("[2/2] 無連續空房:")
    mgr_insert_overbooking(ev, av)
    if not args.dry_run:
        notes = av.get("scope_notes") or []
        kind = "room_type_unmatched" if any("人工處理" in n for n in notes) else "overbooking"
        nights = av.get("nights_detail") or []
        detail = [f"{n['date']}: {'有空房' if n['available'] else '客滿'} (候選 {n['rooms']} 種, 可訂 {n['available']} 種)"
                  for n in nights]
        if not any(n["available"] for n in nights):
            detail.append("原因: 預定期間内有夜晚完全無空房。")
        else:
            detail.append("原因: 各夜雖有空房, 但無「同一間房」可連續住满整個期間 (交集為空)。")
        emit_manual_alert(ev, kind, detail)
    return 0


if __name__ == "__main__":
    sys.exit(main())