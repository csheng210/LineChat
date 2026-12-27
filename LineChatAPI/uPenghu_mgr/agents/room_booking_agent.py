"""room_booking_agent.py -- 線上訂房 LangGraph State Machine agent.

與 room_agent.py(空房查詢, 單次 LLM 呼叫)不同: 用 LangGraph StateGraph
表達訂房流程(State Machine), 規格見 LineChatAPI/docs/room_booking_agent-實作規格.md。

狀態流程:
    START -> extract(LLM 抽欄位) -> route(確定性三路由)
        不完整            -> 狀態1 missing (摘要還缺甚麼輸入資訊)
        完整但未確認       -> 狀態2 confirm (先前置空房檢查: 全部有空 -> 訂單確認
        摘要, 帶【訂單確認】標記; 有房間被訂走/不足 -> 改回「已被訂走 +
        其他可訂建議」(state=unavailable, 不帶標記); 查詢失敗 fail-open 走原流程)
        完整且已確認       -> 狀態3 book    (執行線上訂購; 過渡期回訂位成功)
    -> END

無狀態設計: 每次把整段聊天紀錄(chat_text 或 prompt)傳進來, 從對話重抽欄位,
不存 session。完整性/確認性判定皆為確定性規則(不用 LLM)。

run() 介面與 room_agent 一致: run(prompt, *, chat_text="", force_fallback=False) -> str。
"""
from __future__ import annotations

import datetime as _dt
import json
import re
from typing import TypedDict

from ..agent_tools.promotion_tools import apply_promotions
from ..agent_tools.room_tools import collect_room_rows
from ..libs.llm import build_llm

# 狀態2 輸出的固定標記: route 用確定性偵測「前一步是否為訂單確認摘要」。
CONFIRM_MARKER = "【訂單確認】"
# 日期跨度: 以最早日期為第 1 天, 含第一天最多 7 天 -> (max-min).days <= 6。
_MAX_SPAN_DAYS = 7

_PHONE_RE = re.compile(r"09\d{6,8}")
# 完整日期: 2027/5/1、2027年5月1日、2027-05-01、2027.5.1 (年 3~4 碼; <1911 視為民國年)
_YMD_RE = re.compile(r"(\d{3,4})\s*[/\-.年]\s*(\d{1,2})\s*[/\-.月]\s*(\d{1,2})\s*日?")
# 月/日(無年): 5/1、5月1日 (前面不是數字/符號, 後面不接分隔日期)
_MD_RE = re.compile(r"(?<![\d/\-.])(\d{1,2})\s*[/月]\s*(\d{1,2})\s*日?(?![\d/\-.月])")

# 肯定/否定(修改) keywords: 客人最後一句的確定性判讀。
_AFFIRMATIVE = ("確認", "確定", "沒問題", "没问题", "好", "OK", "ok", "可以",
                "訂吧", "就這個", "就這樣", "就这样", "決定", "定了", "同意",
                "沒問題", "是的", "對", "訂下去", "下訂", "去吧")
_NEGATIVE = ("改", "不要", "換", "取消", "問題", "再想", "考慮", "但是", "可是",
             "不然", "等等", "先不用", "再看看")

# 狀態4 判定: 客人明確「延後/再想想」的語氣(比 _NEGATIVE 窄, 避免把
# 「請問有什麼問題」這類提問誤判成延後)。
_DEFER_WORDS = ("我在想想", "再想想", "想想", "考慮", "考虑", "先不要", "先不用",
                "先不", "先取消", "暫時不", "暂时不", "不訂了", "不订了",
                "取消訂房", "不住了", "再說", "再说", "看看再說")


def is_deferring(last_says: str) -> bool:
    """客人最後一句是否為「延後/再想想」語氣(狀態4 判定用)。"""
    s = str(last_says or "").strip()
    if not s:
        return False
    return any(k in s for k in _DEFER_WORDS)


class BookingState(TypedDict, total=False):
    conversation: str      # 整段聊天紀錄(外部带入; 無狀態, 每次重抽)
    guest_name: str        # 旅客大名
    guest_phone: str       # 手機
    rooms: list            # [{"date": "2027-05-01", "room_names": ["海鷗陽台雙人房"]}]
    last_customer_says: str  # 客人最後一句純文字(供確認性判定)
    force_fallback: bool   # True 跳過 LLM 抽取(規則式)
    complete: bool         # 客戶輸入完整性
    confirmed: bool        # 客戶最後回覆確認輸入
    deferring: bool        # 狀態4: 完整但客人要再想想/先取消
    missing: list          # 狀態1: 缺哪些欄位
    vacancy: dict          # 狀態2: 空房前置檢查結果(check_booking_availability)
    vacancy_ok: bool       # 狀態2: 空房檢查通過(True/查詢失敗 fail-open)/False=有房間被訂走
    promotion: dict        # 狀態2: 優惠方案套用結果(apply_promotions; 全部有空時)
    reply: str             # 各狀態產出的回覆文字


# ---------- 日期/電話工具 ----------

def _mk_date(y: int, m: int, d: int):
    try:
        return _dt.date(y, m, d)
    except ValueError:
        return None


def _norm_ymd(raw: str):
    """完整日期字串 -> date; 年 <1911 視為民國年(+1911)。"""
    m = _YMD_RE.search(str(raw or ""))
    if not m:
        return None
    y, mo, d = (int(x) for x in m.groups())
    if y < 1911:
        y += 1911
    return _mk_date(y, mo, d)


def _md_to_date(mo: int, d: int, today: _dt.date):
    """無年月的 月/日 -> 今年; 已過去則明年(訂房 unlikely 訂過去)。"""
    dt = _mk_date(today.year, mo, d)
    if dt is None or dt < today:
        dt = _mk_date(today.year + 1, mo, d)
    return dt


def _extract_dates(text: str, today: _dt.date):
    """規則抽日期(備援用): 完整日期優先, 無年的 月/日 以今天換算。"""
    out, covered = [], bytearray(len(text))
    for m in _YMD_RE.finditer(text):
        dt = _norm_ymd(m.group(0))
        if dt:
            out.append(dt)
            for i in range(m.start(), m.end()):
                covered[i] = 1
    for m in _MD_RE.finditer(text):
        if covered[m.start()]:
            continue
        mo, d = int(m.group(1)), int(m.group(2))
        if 1 <= mo <= 12 and 1 <= d <= 31:
            dt = _md_to_date(mo, d, today)
            if dt:
                out.append(dt)
    # 去重保序
    seen, uniq = set(), []
    for dt in out:
        if dt not in seen:
            seen.add(dt)
            uniq.append(dt)
    return uniq


def valid_phone(phone: str) -> bool:
    """手機格式: 09 開頭、總長 8~10 碼。"""
    return bool(_PHONE_RE.fullmatch(str(phone or "").strip()))


def _narrow_to_latest_request(rooms: list, last_says: str,
                              conversation: str, today: _dt.date) -> list:
    """整段歷史含多筆舊訂單時, 只保留最新一次訂房請求的日期簇。

    客人最後一句若有提到日期, 取含該日期(最晚提到的那天)的連續日期簇;
    沒提到日期或對不上任何簇(例如純確認訊息)就全保留。
    """
    rooms = list(rooms or [])
    parsed = []
    for r in rooms:
        try:
            parsed.append((_dt.date.fromisoformat(str(r.get("date") or "").strip()), r))
        except ValueError:
            continue
    if len(parsed) < 2:
        return rooms
    mentioned = _extract_dates(str(last_says or ""), today)
    if not mentioned:
        # 最後一句是純確認(「確定」等)沒日期: 從對話尾端往前找第一列有日期的
        # 文字(通常是 AI 訂單確認摘要), 視為最新訂房請求的日期。
        for line in reversed(str(conversation or "").splitlines()):
            mentioned = _extract_dates(line, today)
            if mentioned:
                break
    if not mentioned:
        return rooms
    parsed.sort(key=lambda x: x[0])
    clusters, cur = [], [parsed[0]]
    for item in parsed[1:]:
        if (item[0] - cur[-1][0]).days == 1:
            cur.append(item)
        else:
            clusters.append(cur)
            cur = [item]
    clusters.append(cur)
    for target in sorted(set(mentioned), reverse=True):
        for c in clusters:
            if any(d == target for d, _ in c):
                return [r for _, r in c]
    return rooms


# ---------- 抽取(LLM 主路徑 + 規則備援) ----------

_EXTRACT_SYSTEM = (
    "你是訂房資料抽取助理。從對話內容抽出訂房資訊, 只輸出 JSON(不要圍欄或其他文字):\n"
    '{"guest_name": "旅客大名或空字串", "guest_phone": "手機或空字串",\n'
    ' "rooms": [{"date": "YYYY-MM-DD", "room_names": ["房型名", ...]}],\n'
    ' "last_customer_says": "客人最後一句純文字"}\n'
    "規則:\n"
    "1. 相對日期(明年/明天/週末/下週)以『今天日期』為基準換算成 YYYY-MM-DD。\n"
    "2. rooms 依日期由近到遠排序; 同一天有多間房合併為一筆的 room_names。\n"
    "3. 只抽客人明確提供過的資訊, 嚴禁捏造; 抽不到就給空字串/空陣列。\n"
    "4. 若對話中有多筆訂房請求(先前已報過其他日期/房型的舊訂單), "
       "只抽客人最新一次提出的訂房內容, 忽略更早的歷史訂單。\n"
    "5. last_customer_says = 對話中客人(非民宿方)最後發送的一則訊息文字。\n"
)


def _llm_extract(conversation: str, today: _dt.date):
    """LLM 抽取訂房欄位; 回傳 dict 或 None(解析失敗/呼叫失敗)。"""
    llm = build_llm()
    user = f"今天日期: {today.isoformat()}\n\n=== 對話內容 ===\n{conversation}"
    resp = llm.invoke([("system", _EXTRACT_SYSTEM), ("user", user)])
    content = getattr(resp, "content", "")
    if isinstance(content, list):
        content = "".join(str(b.get("text", "")) if isinstance(b, dict) else str(b)
                          for b in content)
    raw = str(content or "").strip()
    # 容忍 json 圍欄/前后文字: 取第一個 { 到最後一個 }
    s, e = raw.find("{"), raw.rfind("}")
    if s < 0 or e <= s:
        return None
    try:
        data = json.loads(raw[s:e + 1])
    except (json.JSONDecodeError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _rule_extract(conversation: str, today: _dt.date):
    """規則式備援抽取(不依賴模型): 電話/日期/姓名線索。"""
    text = str(conversation or "")
    pm = _PHONE_RE.search(text)
    name = ""
    nm = re.search(r"(?:大名|姓名|旅客|住客)\s*[:：]\s*([^\s,，、;；:：]{2,10})", text)
    if nm:
        name = nm.group(1).strip()
    rooms = [{"date": dt.isoformat(), "room_names": []}
             for dt in _extract_dates(text, today)]
    return {"guest_name": name, "guest_phone": pm.group(0) if pm else "",
            "rooms": rooms, "last_customer_says": ""}


def _extract(conversation: str, force_fallback: bool = False,
             today: _dt.date | None = None):
    """抽取入口: LLM 主路徑, 失敗/force_fallback 時改規則式。"""
    today = today or _dt.date.today()
    if not force_fallback:
        try:
            data = _llm_extract(conversation, today)
            if data:
                return data
        except Exception:  # noqa: BLE001 - 模型失敗不中斷, 走規則備援
            pass
    return _rule_extract(conversation, today)


# ---------- 完整性/確認性(確定性規則) ----------

def check_completeness(state: BookingState):
    """客戶輸入完整性 -> (complete, missing 清單)。

    必要: 旅客大名(非空)、手機(09 開頭 8~10 碼)、房間清單至少一筆
    (每筆要有日期+至少一個房間名); 日期跨度以最早日期起算 <= 7 天。
    """
    missing = []
    if not str(state.get("guest_name") or "").strip():
        missing.append("旅客大名")
    if not valid_phone(state.get("guest_phone")):
        missing.append("手機號碼(09 開頭、共 8~10 碼)")
    rooms = state.get("rooms") or []
    if not rooms:
        missing.append("訂房房間與日期(至少一組: 日期+房間名稱)")
    dates = []
    for r in rooms:
        if not isinstance(r, dict):
            continue
        d = str(r.get("date") or "").strip()
        names = [str(n).strip() for n in (r.get("room_names") or []) if str(n).strip()]
        if d:
            dates.append(d)
        if not d or not names:
            missing.append("訂房房間與日期(每組需有日期+至少一個房間名稱)")
            break
    if rooms and not dates:
        missing.append("訂房日期(YYYY-MM-DD)")
    if dates:
        try:
            parsed = sorted(_dt.date.fromisoformat(d) for d in dates)
            span = (parsed[-1] - parsed[0]).days + 1
            if span > _MAX_SPAN_DAYS:
                missing.append(
                    f"日期需收斂在 {_MAX_SPAN_DAYS} 天內"
                    f"(以最早日期 {parsed[0].isoformat()} 起算, 最遠 "
                    f"{(parsed[0] + _dt.timedelta(days=_MAX_SPAN_DAYS - 1)).isoformat()})")
        except ValueError:
            missing.append("訂房日期格式(YYYY-MM-DD)")
    # 去重保序
    uniq = list(dict.fromkeys(missing))
    return (not uniq), uniq


def is_confirmed(conversation: str, last_says: str) -> bool:
    """客戶最後回覆確認輸入: 對話中有【訂單確認】標記(狀態2 摘要已出現),
    且客人最後一句是肯定(無否定/修改語氣)。"""
    conv_text = str(conversation or "")
    # 標記容忍: 第二回模型可能把【訂單確認】改寫成「訂單確認」等無圍欄形式
    if CONFIRM_MARKER not in conv_text and "訂單確認" not in conv_text:
        return False
    s = str(last_says or "").strip()
    if not s:
        return False
    if any(k in s for k in _NEGATIVE):
        return False
    return any(k in s for k in _AFFIRMATIVE)


# ---------- 空房前置檢查(狀態2 確認前) ----------

# 三家民宿 cpid(mgr125 空房系統; 端點僅支援單一 cpid, collect_room_rows 逐家查)。
_ALL_CPIDS = "1,2,105"
_MAX_SUGGESTIONS = 5


# 官網/客人常說「双人房/雙人房」, mgr125 空房系統用「二人房」(例: 海豚陽台二人房)
# -> 比對前兩側統一成同一寫法。只列實證過的同義變體; 不用編輯距離類通用模糊
# 比對, 避免「海景/山景」「四人/二人」這種一字之差但不同房型的誤匹配。
_ROOM_NAME_VARIANTS = (("双人房", "二人房"), ("雙人房", "二人房"))


def _norm_name(s) -> str:
    """房名正規化(去空白 + 同義變體統一), 供比對。"""
    out = re.sub(r"\s+", "", str(s or ""))
    for src, dst in _ROOM_NAME_VARIANTS:
        out = out.replace(src, dst)
    return out


def _find_room_row(rows_by_date: dict, date: str, name: str):
    """(日期, 房名) -> mgr125 列: 先正規化精確比對, 再雙向子字串模糊比對。"""
    q = _norm_name(name)
    rows = rows_by_date.get(date) or []
    for r in rows:
        if _norm_name(r.get("PDName")) == q:
            return r
    if q:
        for r in rows:
            pn = _norm_name(r.get("PDName"))
            if pn and (q in pn or pn in q):
                return r
    return None


def check_booking_availability(rooms, *, collect=None) -> dict:
    """訂房前置空房檢查(狀態2 確認前用; 確定性, 不打 LLM)。

    rooms [{"date": "YYYY-MM-DD", "room_names": [...]}] 逐筆到 mgr125 空房系統
    (collect_room_rows, 最早日期起算 7 天; 完整性檢查已保證跨度 <= 7 天)核對:
    每間房至少可訂 1 間(NowPdCount)。回傳:
      {"checked": bool,      # False=查詢失敗(fail-open, 呼叫端走原確認流程)
       "ok": bool,           # 全部有空 且 房型都認得出來
       "error": "",          # checked=False 時的原因
       "unavailable": [...], # {"date","room","available","limit"} 已訂走/不足
       "unknown": [...],     # {"date","room"} 系統找不到此房型
       "suggestions": [...], # 受影響日期的替代建議 {"date","hotel","room",
                             #  "available","price"}, 每日期最多 _MAX_SUGGESTIONS 筆
       "prices": [...]}      # 匹配到列的點名房型價格 {"date","room","price",
                             #  "price_name"}(確認摘要/卡片顯示用)
    """
    empty = {"checked": True, "ok": True, "error": "", "unavailable": [],
             "unknown": [], "suggestions": [], "prices": []}
    rooms = [r for r in rooms or [] if isinstance(r, dict)]
    if not rooms:
        return empty
    dates = sorted({str(r.get("date") or "").strip() for r in rooms if r.get("date")})
    if not dates:
        return empty
    collect = collect or collect_room_rows
    rows, errors = collect(_ALL_CPIDS, dates[0])
    rows = list(rows or [])
    if errors and not rows:
        return {"checked": False, "ok": True,
                "error": "; ".join(str(e.get("error", e)) for e in errors),
                "unavailable": [], "unknown": [], "suggestions": [], "prices": []}
    rows_by_date: dict = {}
    for r in rows:
        rows_by_date.setdefault(str(r.get("Date", ""))[:10], []).append(r)
    # 每 (日期, 房名) 需要的間數(同日同名重複點名合併)
    needed: dict = {}
    for r in rooms:
        d = str(r.get("date") or "").strip()
        for n in r.get("room_names") or []:
            n = str(n).strip()
            if d and n:
                needed[(d, n)] = needed.get((d, n), 0) + 1
    unavailable, unknown, hotels, prices = [], [], {}, []
    for (d, n), cnt in needed.items():
        row = _find_room_row(rows_by_date, d, n)
        if row is None:
            unknown.append({"date": d, "room": n})
            continue
        prices.append({"date": d, "room": n,
                       "price": str(row.get("PriceNet") or ""),
                       "price_name": str(row.get("PriceName") or "")})
        cp = str(row.get("CPName") or "")
        if cp and cp not in hotels:
            hotels[cp] = cp  # 保序: 第一筆匹配列的公司 -> 建議限同家民宿
        avail = int(row.get("NowPdCount") or 0)
        if avail < cnt:
            unavailable.append({"date": d, "room": n, "available": avail,
                                "limit": int(row.get("PdCount") or 0)})
    ok = not unavailable and not unknown
    suggestions = []
    if not ok:
        hotel = next(iter(hotels), "")
        bad_dates = sorted({u["date"] for u in unavailable + unknown})
        asked = {d: {_norm_name(n) for (dd, n) in needed if dd == d}
                 for d in bad_dates}
        for date in bad_dates:
            cand = [r for r in rows_by_date.get(date, [])
                    if int(r.get("NowPdCount") or 0) > 0
                    and _norm_name(r.get("PDName")) not in asked[date]
                    and (not hotel or str(r.get("CPName") or "") == hotel)]
            cand.sort(key=lambda r: -int(r.get("NowPdCount") or 0))
            for r in cand[:_MAX_SUGGESTIONS]:
                suggestions.append({"date": date,
                                    "hotel": str(r.get("CPName") or ""),
                                    "room": str(r.get("PDName") or ""),
                                    "available": int(r.get("NowPdCount") or 0),
                                    "price": str(r.get("PriceNet") or "")})
    return {"checked": True, "ok": ok, "error": "", "unavailable": unavailable,
            "unknown": unknown, "suggestions": suggestions, "prices": prices}


def _unavailable_reply(state: BookingState, check: dict) -> str:
    """無空房/不足/房型認不出 -> 回覆被訂走 + 其他可訂建議(不帶確認標記)。"""
    lines = ["不好意思，您的訂房內容有以下房間目前無法下訂："]
    for u in check.get("unavailable") or []:
        lines.append("  - {} {}：已被訂走（可訂 {}/{}）".format(
            u.get("date", ""), _to_trad(u.get("room", "")),
            u.get("available", 0), u.get("limit", 0)))
    for u in check.get("unknown") or []:
        lines.append("  - {} {}：系統中找不到這個房型".format(
            u.get("date", ""), _to_trad(u.get("room", ""))))
    sugs = check.get("suggestions") or []
    if sugs:
        hotels = sorted({str(s.get("hotel") or "").strip()
                         for s in sugs if str(s.get("hotel") or "").strip()})
        multi = len(hotels) > 1  # 建議跨多家民宿 -> 每筆附公司名, 標題不標特定家
        head = "" if multi else (hotels[0] + " " if hotels else "")
        lines.append("")
        lines.append(head + "其他可訂房間建議：")
        by_date: dict = {}
        for s in sugs:
            by_date.setdefault(s["date"], []).append(s)
        for date in sorted(by_date):
            parts = []
            for s in by_date[date]:
                price = str(s.get("price") or "")
                tail = ", NT${:,}".format(int(price)) if price.isdigit() else ""
                room = _to_trad(s.get("room") or "")
                if multi and str(s.get("hotel") or "").strip():
                    room = "{} {}".format(_to_trad(s["hotel"]), room)
                parts.append("{}(可訂 {}{})".format(room, s.get("available", 0), tail))
            lines.append("  {}: {}".format(date, "、".join(parts)))
        lines.append("")
        lines.append("換上面的房型或日期，再幫您確認訂房！")
    else:
        lines.append("")
        lines.append("想換其他房型或日期的話，隨時告訴我們！")
    return "\n".join(lines)


# ---------- 圖節點 ----------

_CC = None  # opencc 簡轉繁轉換器(延遲初始化)


def _to_trad(text) -> str:
    """顯示文字簡轉繁(opencc s2tw, 臺->台 對齊 mgr125 命名); 套件缺漏 -> 原字。"""
    s = str(text or "")
    if not s:
        return s
    global _CC
    if _CC is None:
        try:
            from opencc import OpenCC
            _CC = OpenCC("s2tw")
        except Exception:
            _CC = False
    if _CC:
        s = _CC.convert(s).replace("臺", "台")
    return s


def _price_text(p: dict | None) -> str:
    """空房檢查價格欄位 -> 顯示文字 ' NT$2,500'; 無價格回 ''。"""
    if not isinstance(p, dict):
        return ""
    raw = str(p.get("price") or "").replace(",", "").strip()
    if not raw.isdigit():
        return ""
    return f" NT${int(raw):,}"


def _vacancy_price_map(state: BookingState) -> dict:
    """(日期, 房名) -> 價格欄位(狀態2 空房前置檢查帶進 state['vacancy'])。"""
    prices = (state.get("vacancy") or {}).get("prices") or []
    out = {}
    for p in prices:
        if isinstance(p, dict):
            out.setdefault((str(p.get("date") or ""), str(p.get("room") or "")), p)
    return out


def _promo_desc(promo: dict) -> str:
    """優惠說明文字: LLM note 優先, 缺則以規則名去重組合。"""
    note = str(promo.get("note") or "").strip()
    if note:
        return note
    names = []
    for d in promo.get("details") or []:
        if isinstance(d, dict):
            nm = str(d.get("rule_name") or d.get("rule_id") or "").strip()
            if nm and nm not in names:
                names.append(nm)
    return "、".join(names) or "優惠方案"


def _price_total(price_map: dict) -> int:
    """空房價格欄位加總(無優惠時『合計』顯示用)。"""
    total = 0
    for p in price_map.values():
        if isinstance(p, dict):
            raw = str(p.get("price") or "").replace(",", "").strip()
            if raw.isdigit():
                total += int(raw)
    return total


def _order_summary(state: BookingState) -> str:
    """訂單摘要文字(狀態2/3 共用): 姓名/電話/逐日房間(日期分組) + 合計/優惠/最終價格。"""
    lines = [f"旅客: {_to_trad(state.get('guest_name', ''))}",
             f"手機: {state.get('guest_phone', '')}", "訂房內容:"]
    price_map = _vacancy_price_map(state)
    promo = state.get("promotion") or {}
    promo_on = bool(promo.get("applied") and promo.get("discount_total"))
    for r in state.get("rooms") or []:
        if isinstance(r, dict):
            d = str(r.get("date") or "")
            lines.append(f"{d}:")
            for n in (r.get("room_names") or []):
                pt = _price_text(price_map.get((d, str(n))))
                nn = _to_trad(n)
                lines.append(f"  {nn}: {pt.strip()}" if pt else f"  {nn}")
            lines.append("")
    if price_map or promo_on:
        if promo_on:
            lines.append(f"合計: NT${int(promo.get('base_total') or 0):,}")
            lines.append("——")
            lines.append(f"適用優惠方案: {_to_trad(_promo_desc(promo))}")
            lines.append(f"優惠減價: -NT${int(promo.get('discount_total') or 0):,}")
            lines.append(f"最終價格: NT${int(promo.get('final_total') or 0):,}")
        else:
            lines.append(f"合計: NT${_price_total(price_map):,}")
    return "\n".join(lines).rstrip()


def node_extract(state: BookingState) -> dict:
    """LLM/規則抽取欄位 + 確定性判定 complete/confirmed。"""
    conv = str(state.get("conversation") or "")
    data = _extract(conv, bool(state.get("force_fallback")))
    rooms = []
    for r in data.get("rooms") or []:
        if isinstance(r, dict):
            rooms.append({"date": str(r.get("date") or "").strip(),
                          "room_names": [str(n).strip() for n in (r.get("room_names") or [])
                                         if str(n).strip()]})
    merged: dict = {}
    for r in rooms:  # 同日期合併 room_names(保序去重)
        d = r["date"]
        if d not in merged:
            merged[d] = []
        for n in r["room_names"]:
            if n not in merged[d]:
                merged[d].append(n)
    state.update({
        "guest_name": str(data.get("guest_name") or "").strip(),
        "guest_phone": str(data.get("guest_phone") or "").strip(),
        "rooms": [{"date": d, "room_names": ns} for d, ns in sorted(merged.items())],
        "last_customer_says": str(data.get("last_customer_says") or "").strip(),
    })
    # 歷史多筆舊訂單 -> 只留最新一次訂房請求的日期簇
    state["rooms"] = _narrow_to_latest_request(
        state["rooms"], state["last_customer_says"], conv, _dt.date.today())
    complete, missing = check_completeness(state)
    state["complete"] = complete
    state["missing"] = missing
    state["confirmed"] = complete and is_confirmed(conv, state["last_customer_says"])
    state["deferring"] = complete and not state["confirmed"] \
        and is_deferring(state["last_customer_says"])
    return state


def route_after_extract(state: BookingState) -> str:
    """route_node 四路由(確定性): 不完整 -> missing; 完整+已確認 -> book;
    完整+延後(我在想想/先取消) -> defer; 完整未確認 -> confirm。"""
    if not state.get("complete"):
        return "missing"
    if state.get("confirmed"):
        return "book"
    if state.get("deferring"):
        return "defer"
    return "confirm"


def node_missing(state: BookingState) -> dict:
    """狀態1: 簡短列出「已提供的訂房資訊」+「還缺的資訊」, 要求客戶補資料。"""
    known = []
    name = str(state.get("guest_name") or "").strip()
    phone = str(state.get("guest_phone") or "").strip()
    if name:
        known.append(f"旅客: {_to_trad(name)}")
    if phone:
        known.append(f"手機: {phone}")
    for r in state.get("rooms") or []:
        if isinstance(r, dict):
            names = "、".join(_to_trad(n).strip()
                              for n in (r.get("room_names") or []) if str(n).strip())
            d = str(r.get("date") or "").strip()
            if names or d:
                known.append(f"{d}  {names}".strip())
    items = "\n".join(f"- {m}" for m in state.get("missing") or [])
    lines = ["您好！先整理您已提供的訂房資訊："]
    lines.extend(known if known else ["(目前尚無可辨識的訂房資訊)"])
    lines.append("")
    lines.append("還缺以下資訊，請補齊後我們盡快協助您訂房：")
    lines.append(items)
    lines.append("")
    lines.append("補資料範例：陳建聖, 0912345678, 5/1 海鷗陽台雙人房、5/2 海豚陽台雙人房")
    lines.append(f"(日期以最早一天起算最多 {_MAX_SPAN_DAYS} 天)")
    state["reply"] = "\n".join(lines)
    return state


def node_confirm(state: BookingState) -> dict:
    """狀態2: 空房前置檢查 -> 訂單確認摘要(帶【訂單確認】標記)。

    請客人確認前先查 mgr125 空房: 全部有空 -> 確認摘要; 有房間已被訂走/
    不足或房型認不出 -> 改回「已被訂走 + 其他可訂建議」(不帶標記, 下一輪
    不會被判定為已確認); 空房查詢失敗(fail-open) -> 仍走原確認流程加註記。
    """
    check = check_booking_availability(state.get("rooms") or [])
    state["vacancy"] = check
    if check.get("checked") and not check.get("ok"):
        state["vacancy_ok"] = False
        state["reply"] = _unavailable_reply(state, check)
        return state
    state["vacancy_ok"] = True
    # 全部有空 -> 套用優惠方案(config/promotions.json 規則 + 空房查詢價格問模型)
    state["promotion"] = apply_promotions(state.get("rooms") or [],
                                          check.get("prices") or [])
    note = ""
    if check.get("error"):
        note = "\n\n（註：空房系統暫時查詢異常，尚未確認空房，下訂時再幫您核對。）"
    state["reply"] = (
        f"{CONFIRM_MARKER}\n請確認您的訂購資訊：\n\n"
        f"{_order_summary(state)}\n\n"
        "確認無誤回覆『確認』即可為您下訂；需要修改直接告訴我們。"
        + note)
    return state


def node_defer(state: BookingState) -> dict:
    """狀態4: 訂房資訊完整, 但客人選「我在想想」/要再考虑 -> 緩打不下訂。"""
    state["reply"] = "我先不安排訂購, 等你確認再跟我們說囉~ 謝謝"
    return state


def execute_booking(state: BookingState) -> dict:
    """狀態3: 執行線上訂購。

    TODO: 往後換成系統 API 呼叫直接訂購(端點/參數待提供); 目前過渡期
    只回覆訂位成功 + 訂購摘要。換 API 時只動這個函式, 圖結構不動。
    """
    state["reply"] = (
        "🎉 訂位成功！以下是您的訂購資訊：\n\n"
        f"{_order_summary(state)}\n\n"
        "感謝您的訂購，歡迎再次與我們聯繫！")
    return state


def node_book(state: BookingState) -> dict:
    return execute_booking(state)


def build_graph():
    """LangGraph StateGraph: extract -> (三路由) -> 狀態1/2/3 -> END。"""
    from langgraph.graph import END, StateGraph

    g = StateGraph(BookingState)
    g.add_node("extract", node_extract)
    g.add_node("missing", node_missing)
    g.add_node("confirm", node_confirm)
    g.add_node("defer", node_defer)
    g.add_node("book", node_book)
    g.set_entry_point("extract")
    g.add_conditional_edges("extract", route_after_extract,
                            {"missing": "missing", "confirm": "confirm",
                             "defer": "defer", "book": "book"})
    g.add_edge("missing", END)
    g.add_edge("confirm", END)
    g.add_edge("defer", END)
    g.add_edge("book", END)
    return g.compile()


# ---------- 對外主函式 ----------

def run_detail(prompt: str, *, chat_text: str = "", force_fallback: bool = False) -> dict:
    """執行訂房狀態機, 回傳明細 dict:

    {"state": "missing|confirm|unavailable|defer|book", "report": "回覆文字",
     "order": {"guest_name", "guest_phone", "rooms", "prices"},
     "vacancy": {"checked", "ok", "error", "unavailable", "unknown",
                 "suggestions"}}

    state 對應 route_after_extract 四路由: 不完整=missing(狀態1)、
    完整未確認=confirm(狀態2)、完整+延後(我在想想/先取消)=defer(狀態4)、
    完整+已確認=book(狀態3)。
    """
    conversation = str(chat_text or "").strip() or str(prompt or "")
    state: BookingState = {"conversation": conversation, "force_fallback": force_fallback}

    def _order(s: dict) -> dict:
        return {"guest_name": str(s.get("guest_name") or ""),
                "guest_phone": str(s.get("guest_phone") or ""),
                "rooms": s.get("rooms") or [],
                "prices": (s.get("vacancy") or {}).get("prices") or [],
                "promotion": s.get("promotion") or {}}

    try:
        result = build_graph().invoke(state)
        reply = str(result.get("reply") or "").strip()
        if reply:
            if not result.get("complete"):
                st = "missing"
            elif result.get("confirmed"):
                st = "book"
            elif result.get("deferring"):
                st = "defer"
            elif result.get("vacancy_ok") is False:
                st = "unavailable"   # 狀態2 前置空房檢查: 有房間被訂走/不足
            else:
                st = "confirm"
            return {"state": st, "report": reply, "order": _order(result),
                    "vacancy": result.get("vacancy") or {}}
    except Exception as exc:  # noqa: BLE001 - 模型/圖失敗 -> 規則式缺項回覆
        state.update({"conversation": conversation})
        try:
            data = _rule_extract(conversation)
            state.update({"guest_name": data.get("guest_name", ""),
                          "guest_phone": data.get("guest_phone", ""),
                          "rooms": data.get("rooms", [])})
            _complete, missing = check_completeness(state)
            state["missing"] = missing
            return {"state": "missing",
                    "report": (f"[訂房 agent 執行失敗, 改用規則式回覆] {exc}\n\n"
                               + node_missing(state)["reply"]),
                    "order": _order(state)}
        except Exception:  # noqa: BLE001
            return {"state": "missing", "report": f"[訂房 agent 失敗] {exc}", "order": {}}
    return {"state": "missing", "report": "[訂房 agent] 無法產生回覆, 請稍後再試。", "order": {}}


def run(prompt: str, *, chat_text: str = "", force_fallback: bool = False) -> str:
    """執行訂房狀態機, 回傳回覆文字(run_detail 的 report 欄位)。

    conversation 優先用 chat_text(整段聊天紀錄), 沒有則用 prompt。
    force_fallback=True 跳過 LLM 抽取(規則式, 除錯/備援用)。
    """
    return run_detail(prompt, chat_text=chat_text,
                      force_fallback=force_fallback)["report"]
