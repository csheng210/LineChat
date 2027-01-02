r"""demand_bill_agent.py -- 第 8 類(訂單查詢/變更/取消)消費明細確定性 agent.

設計要點 (規格見 LineChatAPI/docs/demand_bill_agent-實作規格.md):
    無 LLM: 路由、候選選單、明細全部確定性; 金額定稿, 模型不重算不改寫
    (第二回模型經 message_recevied_handler._demand_bill_override 直通)。

    路由 (question 關鍵字):
      取消/退款/改日期/改房型/發票/收據/颱風/延期   -> manual (固定文字)
      明確需求單編號 (#52726 / 需求單 52726)         -> 直接用該單
      其他 (預設)                                    -> 明細流程

    明細流程:
      無 line_user_id                    -> notfound (查詢不到訂單)
      line_user_id -> line_user_map hotelname -> 「民宿:userId」複合值
                      反查 mgr /demand/listlineuserid (變體逐一嘗試)
      候選選單: checkin >= 今天 最近一筆 (同日 -> dmid 較大);
                  無 -> 最近過去住宿 (標「已入住訂單」);
                  全零日期 (0001-01-01) -> dmid 最大
      selected 單為取消/作廢/移除狀態    -> manual (取消單慎重)
      否則 -> demand_billing_api 明細 (與網頁面板同口徑) + 其他單提示

    state: bill | manual | notfound | error

run() 介面:
    run_detail(line_user_id, *, question="", chat_text="") -> dict
    run(line_user_id, *, question="", chat_text="") -> str
CLI (LineChatAPI 目錄, .venv Python):
    .venv\Scripts\python.exe -m uPenghu_mgr.agents.demand_bill_agent --line-user-id U6bc... --question "給我消費明細"
"""
from __future__ import annotations

import re
import sys
from datetime import date as _date

from lib import demand_link_lib
from ..api_clients import demand_billing_api
# ---------- 固定文字 ----------
_NOTFOUND_REPLY = ("抱歉, 查詢不到訂單, 無法取得消費明細。"
                   "若已訂房, 請提供入住日期與旅客大名, 或由管理者協助查詢。")
_ERROR_REPLY = "系統暫時查詢不到訂單資料, 請稍後再試; 造成不便, 敬請見諒。"
_MANUAL_POLICY_REPLY = ("取消/退款/修改訂單這部分需要由店員親自為您處理~"
                        " 已通知店員, 會盡快與您聯絡喔~ 謝謝")
_MANUAL_CANCELLED_REPLY = ("您這筆訂單是取消/作廢狀態, 需要由店員親自為您處理~"
                           " 已通知店員, 會盡快與您聯絡喔~ 謝謝")

# ---------- 關鍵字 / 正則 ----------
_CANCEL_RE = re.compile(
    r"取消|退款|退訂|退費|退刷|改日期|改期|換日期|改房型|換房型|換房|發票|收據|颱風|延期")
_DMID_RES = (re.compile(r"#(\d{3,7})"),
             re.compile(r"(?:需求單|訂單|明細)\s*(\d{3,7})"))
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
# mgr state 觀測值: 建立/詢問/確認/移除; 以下關鍵字視為取消/作廢
_CANCELLED_KEYS = ("取消", "作廢", "移除", "刪除")
# line_user_map 未命中時, 嘗試這些民宿名變體 (複合值前綴)
_DEFAULT_HOTELS = ["藍海天晴", "澎湖民宿藍海天晴", "藍海風晴", "澎湖民宿藍海風晴",
                   "飛樂米", "飛樂米_澎湖民宿", "澎湖民宿飛樂米"]


def _route(question: str) -> tuple:
    """-> (route, dmid): manual | dmid | bill。取消關鍵字優先(含帶單號的情形)。"""
    q = str(question or "")
    if _CANCEL_RE.search(q):
        return "manual", 0
    for rx in _DMID_RES:
        m = rx.search(q)
        if m:
            return "dmid", int(m.group(1))
    return "bill", 0


def _is_cancelled(row: dict) -> bool:
    st = str(row.get("state") or "")
    return any(k in st for k in _CANCELLED_KEYS)


def _valid_dated(rows: list) -> list:
    """有有效日期的列 (排除 0001-01-01 零日期)。"""
    out = []
    for r in rows:
        s = str(r.get("start") or "").strip()
        if _DATE_RE.match(s) and s[:4] != "0001":
            out.append(r)
    return out


def pick_candidate(rows: list, *, today: str = "") -> tuple:
    """離今天最近的一筆。-> (row|None, kind)

    kind: dated-future (checkin>=今天, 最近) | dated-past (全在過去, 最近)
          | nodate (全零日期 -> dmid 最大) | none (空列)
    """
    today = today or _date.today().isoformat()
    dated = _valid_dated(rows)
    if not dated:
        if not rows:
            return None, "none"
        best = max(rows, key=lambda r: int(r.get("dmid") or 0))
        return best, "nodate"
    future = [r for r in dated if str(r.get("start")) >= today]
    if future:
        best = min(future, key=lambda r: (str(r.get("start")), -int(r.get("dmid") or 0)))
        return best, "dated-future"
    best = max(dated, key=lambda r: (str(r.get("start")), int(r.get("dmid") or 0)))
    return best, "dated-past"


def resolve_demands(uid: str) -> list:
    """uid -> 需求單列。複合值「民宿:userId」; map 命中用 hotelname 變體,
    未命中用預設民宿名逐一嘗試。mgr/網路失敗會擲例外(呼叫端轉 error)。"""
    uid = str(uid or "").strip()
    if ":" in uid:
        return demand_link_lib._fetch_demands(uid)
    entry = demand_link_lib._load_map().get(uid) or {}
    hotel = str(entry.get("hotelname") or "").strip()
    hotels = demand_link_lib._hotel_variants(hotel) if hotel else list(_DEFAULT_HOTELS)
    tried = set()
    for h in hotels:
        composite = "{}:{}".format(h, uid)
        if composite in tried:
            continue
        tried.add(composite)
        rows = demand_link_lib._fetch_demands(composite)
        if rows:
            return rows
    return []


def _billing_text(dmid: int) -> str:
    data = demand_billing_api.build_billing_summary(dmid)
    return demand_billing_api.format_report(data)


def _others_note(rows: list, selected: dict, *, limit: int = 3, today: str = "") -> str:
    """其他訂單提示: 只列未來未實現的單 (入住日 >= 今天),
    排除選定單與取消單, 最多 limit 筆。"""
    today = today or _date.today().isoformat()
    sel_dmid = int(selected.get("dmid") or 0)
    others = [r for r in _valid_dated(rows)
              if int(r.get("dmid") or 0) != sel_dmid and not _is_cancelled(r)
              and str(r.get("start")) >= today]
    if not others:
        return ""
    others.sort(key=lambda r: str(r.get("start")))
    body = ["----", "其他訂單:"]
    for r in others[:limit]:
        s = str(r.get("start") or "")
        e = str(r.get("end") or "")
        span = "{} ~ {}".format(s, e) if e and e != s else s
        body.append("#{} ({})".format(r.get("dmid"), span))
    if len(others) > limit:
        body.append("…還有 {} 筆".format(len(others) - limit))
    body.append("如需其他筆的明細, 請告知訂單編號(#編號)或入住日期。")
    return "\n\n" + "\n".join(body)


# ---------- 問句日期解析 (明細比對前置) ----------

_QRANGE_MD_RE = re.compile(
    r"(?:(\d{4})[-/])?(\d{1,2})[-/](\d{1,2})\s*[-~–—到至]\s*(?:(\d{4})[-/])?(\d{1,2})[-/](\d{1,2})")
_QRANGE_CN_RE = re.compile(
    r"(?:(\d{4})[-/]?)?(\d{1,2})月(\d{1,2})日?\s*[-~–—到至]\s*(?:(\d{4})[-/]?)?(\d{1,2})月(\d{1,2})日?")
_QSINGLE_RE = re.compile(r"(?:(\d{4})[-/])?(\d{1,2})[-/](\d{1,2})")


def _q_date_span(question: str):
    """問句抽日期範圍 -> ((m1,d1,y1|None),(m2,d2,y2|None)); 單一日期 -> (d,d); 無 -> None.

    只認 M/D 與 M月D日 寫法 (年可省略, 比對時由需求單列推定年份);
    # 前綴數字 (訂單編號) 不視為日期。"""
    q = str(question or "")
    m = _QRANGE_CN_RE.search(q) or _QRANGE_MD_RE.search(q)
    if m:
        y1, m1, d1, y2, m2, d2 = [int(x) if x else None for x in m.groups()]
        if (m2, d2) < (m1, d1):
            (m1, d1), (m2, d2) = (m2, d2), (m1, d1)
            y1, y2 = y2, y1
        return (m1, d1, y1), (m2, d2, y2)
    m = _QSINGLE_RE.search(q)
    if m and not q[:m.start()].endswith("#"):
        y, mo, d = [int(x) if x else None for x in m.groups()]
        return (mo, d, y), (mo, d, y)
    return None


def _fmt_span(span) -> str:
    (m1, d1, _), (m2, d2, _) = span
    if (m1, d1) == (m2, d2):
        return "{}/{}".format(m1, d1)
    return "{}/{}~{}/{}".format(m1, d1, m2, d2)


def _pick_date_match(rows: list, span):
    """依問句日期範圍找符合的需求單列 (含取消單, 供狀態告知).

    年份推定: 問句明示年優先; 否則先試今年、再試列上出現過的年份,
    第一個有命中的年勝出。多筆命中: 非取消優先, 其次入住日最近。"""
    (m1, d1, y1), (m2, d2, y2) = span
    dated = _valid_dated(rows)
    years = [y for y in (y1, y2) if y]
    if not years:
        years = [_date.today().year]
        for r in dated:
            try:
                yr = int(str(r.get("start"))[:4])
            except ValueError:
                continue
            if yr > 1 and yr not in years:
                years.append(yr)
    for y in years:
        try:
            s, e = _date(y, m1, d1), _date(y, m2, d2)
        except ValueError:
            continue
        if e < s:
            s, e = e, s
        siso, eiso = s.isoformat(), e.isoformat()
        hits = [r for r in dated
                if str(r.get("start")) <= eiso
                and (str(r.get("end")) or str(r.get("start"))) >= siso]
        if hits:
            live = [r for r in hits if not _is_cancelled(r)] or hits
            return min(live, key=lambda r: (str(r.get("start")), int(r.get("dmid") or 0)))
    return None

# ---------- 對外主函式 ----------

def run_detail(line_user_id: str = "", *, question: str = "", chat_text: str = "") -> dict:
    """執行第 8 類訂單/消費明細流程。回傳:

    {"state": "bill|manual|notfound|error", "reply": 文字,
     "route": "manual|dmid|bill", "dmid": 單號 (0=未知)}
    """
    question = str(question or "").strip() or str(chat_text or "").strip()
    uid = str(line_user_id or "").strip()
    route, dmid_q = _route(question)
    base = {"route": route, "dmid": 0}

    if route == "manual":
        return dict(base, state="manual", reply=_MANUAL_POLICY_REPLY)

    if not uid:
        return dict(base, state="notfound", reply=_NOTFOUND_REPLY)

    try:
        rows = resolve_demands(uid)
    except Exception as exc:  # noqa: BLE001 - mgr/網路失敗 -> error 文字
        print("[demand_bill_agent] 反查失敗: {}".format(exc), file=sys.stderr)
        return dict(base, state="error", reply=_ERROR_REPLY)

    date_note = ""
    if route == "dmid":
        target = next((r for r in rows if int(r.get("dmid") or 0) == dmid_q), None)
        if target is None:
            return dict(base, state="notfound", reply=_NOTFOUND_REPLY)
        selected, kind = target, "explicit"
    else:
        if not rows:
            return dict(base, state="notfound", reply=_NOTFOUND_REPLY)
        # 前置: 問句有日期 -> 先比對需求單日期; 無命中降級 pick_candidate + 開頭註記
        selected, kind = None, ""
        span = _q_date_span(question)
        if span:
            matched = _pick_date_match(rows, span)
            if matched is not None:
                if _is_cancelled(matched):
                    m_dmid = int(matched.get("dmid") or 0)
                    ms = str(matched.get("start") or "")
                    me = str(matched.get("end") or "")
                    m_span = "{} ~ {}".format(ms, me) if me and me != ms else ms
                    m_state = str(matched.get("state") or "").strip() or "取消/作廢"
                    return dict(base, state="bill", route=route, dmid=m_dmid,
                                reply=("訂單 #{} ({}) 目前狀態: {}。這筆需要由店員親自為您處理~ "
                                       "已通知店員, 會盡快與您聯絡喔~ 謝謝").format(
                                           m_dmid, m_span, m_state))
                selected, kind = matched, "dated-match"
            else:
                date_note = "找不到 {} 的訂單, 改列最近的一筆:".format(_fmt_span(span))
        if selected is None:
            selected, kind = pick_candidate(rows)
            if selected is None:
                return dict(base, state="notfound", reply=_NOTFOUND_REPLY)

    if _is_cancelled(selected):
        return dict(base, state="manual", dmid=int(selected.get("dmid") or 0),
                    reply=_MANUAL_CANCELLED_REPLY)

    dmid = int(selected.get("dmid") or 0)
    try:
        text = _billing_text(dmid)
    except Exception as exc:  # noqa: BLE001 - svc125/明細失敗 -> error 文字
        print("[demand_bill_agent] 明細查詢失敗: {}".format(exc), file=sys.stderr)
        return dict(base, state="error", dmid=dmid, reply=_ERROR_REPLY)

    if kind == "dated-past":
        intro = "您已入住的訂單, 消費明細如下:"
    elif kind == "nodate":
        intro = "您的需求單消費明細如下:"
    else:
        intro = "您的訂單消費明細如下:"
    reply = intro + "\n\n" + str(text).strip() + _others_note(rows, selected)
    if date_note:
        reply = date_note + "\n" + reply
    return {"state": "bill", "route": route, "dmid": dmid, "reply": reply}


def run(line_user_id: str = "", *, question: str = "", chat_text: str = "") -> str:
    """回傳回覆文字 (run_detail 的 reply 欄位)。"""
    return run_detail(line_user_id, question=question, chat_text=chat_text)["reply"]


def main(argv=None):
    import argparse
    from uPenghu_mgr.libs.envfile import load_env_file
    load_env_file()
    ap = argparse.ArgumentParser(
        description="第 8 類訂單/消費明細 agent (確定性, 無 LLM)")
    ap.add_argument("--line-user-id", default="",
                    help="LINE userId (或 民宿:userId 複合值)")
    ap.add_argument("--question", default="", help="客人提問 (路由錨點)")
    ap.add_argument("--chat-text", default="", help="可選: 整段聊天紀錄")
    ap.add_argument("--show-state", action="store_true",
                    help="stderr 印出 state/route/dmid")
    args = ap.parse_args(argv)
    if not str(args.line_user_id).strip() and not str(args.question).strip():
        ap.error("--line-user-id 或 --question 至少給一個")
    out = run_detail(args.line_user_id, question=args.question,
                     chat_text=args.chat_text)
    if args.show_state:
        print("[state={} route={} dmid={}]".format(
            out["state"], out["route"], out["dmid"]), file=sys.stderr)
    print(out["reply"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
