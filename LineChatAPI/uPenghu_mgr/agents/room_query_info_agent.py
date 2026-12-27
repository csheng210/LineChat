"""room_query_info_agent.py -- 空房查詢與房間資訊 LangGraph State Machine agent.

適用 maps.json 第 2 類「空房查詢與房間資訊價格」。規格(與使用者確認過):

    START -> extract(LLM 抽 日期範圍/民宿名/房型名; 相對日期以今天換算)
        有日期範圍 -> vacancy(查詢系統空房; 無民宿名 -> ask_hotel)
        無日期     -> rooms  (抓官網 Gallery 房間資訊; 無民宿名 -> ask_hotel)
    -> END

狀態1 extract:
    日期只能是未來日期; 「2027/5/1 三天兩夜」= 5/1~5/3; 只有一個日期預設
    三天兩夜(+2 天); 多組日期取最新一次提問; 範圍上限 7 天(mgr125 單次只回
    7 天), 超過截斷並加註記。
狀態3 vacancy:
    有民宿名 -> collect_room_rows(單 cpid) 切日期範圍 -> 摘要; 無 -> ask_hotel。
    另抓官網 Gallery 房間(房型匹配/前九間)帶進 rooms+gallery_url, 上游
    (chat_vllm_suggest) 有 rooms 時改用房間資訊輪播卡(前九間+更多房間資訊)。
狀態4 rooms:
    有民宿名 -> 抓 Gallery 頁; 有房型名模糊匹配(匹配不到退前九間+註記),
    無房型名取前九間; 無民宿名 -> ask_hotel。
    有房型名且匹配到 -> 再抓該房詳情頁(/product/item/?pdid=N)照片清單
    帶進 room_photos, 上游用多卡片左右翻轉(carousel)呈現房間照片。
ask_hotel 回覆「請問你想查詢哪一家民宿呢? 請選擇以下民宿」, 按鈕文字依流程:
    vacancy -> 「查詢{民宿}空房」; rooms -> 「看{民宿}房間資訊」(message action,
    客人點選後走既有 webhook -> 分類護欄釘回第 2 類)。

無狀態設計: 每次把整段聊天紀錄(chat_text 或 prompt)傳進來重抽, 不存 session。
run() 介面與 room_booking_agent 一致: run(prompt, *, chat_text="", force_fallback=False)。
"""
from __future__ import annotations

import datetime as _dt
import json
import re
from typing import TypedDict

from ..agent_tools import room_gallery_tools as gallery
from ..agent_tools.room_tools import collect_room_rows
from ..api_clients import productbk_api
from ..libs.llm import build_llm
from .room_booking_agent import _extract_dates

# 日期範圍上限: mgr125 /mgr/freeproductquery 單次只回 7 天資料。
_MAX_RANGE_DAYS = 7
# 只給一個日期時的預設住別: 三天兩夜(退房 = 入住 + 2 天)。
_DEFAULT_NIGHTS = 2

_ASK_HOTEL_TEXT = "請問你想查詢哪一家民宿呢? 請選擇以下民宿"

# 規則式日期區間: "5/1-5/3"、"2027/5/1 ~ 5/3"、"5月1日到5月3日"
_RANGE_RE = re.compile(
    r"(?:(\d{3,4})\s*[/\-.年]\s*)?(\d{1,2})\s*[/月]\s*(\d{1,2})\s*日?\s*"
    r"[-~～—到至]\s*"
    r"(?:(\d{3,4})\s*[/\-.年]\s*)?(\d{1,2})\s*[/月]\s*(\d{1,2})\s*日?")


class QueryInfoState(TypedDict, total=False):
    conversation: str       # 整段聊天紀錄(外部帶入; 無狀態, 每次重抽)
    question: str           # 客人最新提問(抽取錨點; 空則用 conversation 尾端)
    force_fallback: bool    # True 跳過 LLM 抽取(規則式)
    date_from: str          # YYYY-MM-DD 或 ""
    date_to: str            # YYYY-MM-DD 或 ""
    hotel: str              # 民宿標準名(藍海風晴/藍海天晴/飛樂米)或 ""
    room_name: str          # 房型/房間名稱或 ""
    note: str               # 截斷/匹配不到等註記
    ask_kind: str           # ask_hotel 時: vacancy|rooms(決定按鈕文字)
    want_vacancy: bool      # 提問意圖為空房/房況(無日期時以今天起算查空房)
    rooms: list             # rooms 狀態的結構化房間清單
    gallery_url: str        # rooms 狀態的 Gallery 頁網址
    room_photos: list       # rooms 狀態有房型名且匹配到房間時, 該房詳情頁照片網址清單
    detail_url: str        # rooms 狀態有房型名時, 匹配房間的詳情頁網址
    reply: str              # 各狀態產出的回覆文字


# ---------- 抽取(LLM 主路徑 + 規則備援) ----------

_EXTRACT_SYSTEM = (
    "你是民宿房況資料抽取助理。從對話內容抽出下列欄位, 只輸出 JSON(不要圍欄或其他文字):\n"
    '{"date_from": "YYYY-MM-DD 或空字串", "date_to": "YYYY-MM-DD 或空字串",\n'
    ' "hotel": "藍海風晴/藍海天晴/飛樂米 或空字串", "room_name": "房型/房間名稱或空字串"}\n'
    "規則:\n"
    "1. 日期只取未來日期(今天或以後); 相對日期(明天/週末/下週/明年...)以『今天日期』為基準換算。\n"
    "2. 「X天Y夜」(例: 三天兩夜)入住日起算 Y 夜 -> date_to = date_from + Y 天;\n"
    "   只給一個日期時預設三天兩夜(date_to = date_from + 2 天)。\n"
    "3. 有明確區間(例 5/1-5/3)照區間; 對話中有多組日期時只取客人最新一次提問的日期。\n"
    "4. hotel 只能是 藍海風晴/藍海天晴/飛樂米 三者之一; 沒講明或分不清就留空。\n"
    "5. room_name 是客人點名的房型/房間名稱(例: 海鷗陽台雙人房); 沒點名就留空。\n"
    "6. 只抽客人明確提供過的資訊, 嚴禁捏造; 抽不到就留空字串。\n"
    "7. 以『客人最新提問』為錨點: 最新提問是在問『有哪些民宿可選/哪一家/哪幾家』時,\n"
    "   代表客人重新開始提問, hotel 與日期都留空, 不要沿用聊天背景裡舊的日期或民宿名。\n"
)


def _llm_extract(conversation: str, today: _dt.date, question: str = ""):
    """LLM 抽取; 回傳 dict 或 None(呼叫失敗/解析失敗)。"""
    llm = build_llm()
    q = str(question or "").strip()
    user = (f"今天日期: {today.isoformat()}\n"
            + (f"客人最新提問: {q}\n" if q else "")
            + f"\n=== 聊天背景 ===\n{conversation}")
    resp = llm.invoke([("system", _EXTRACT_SYSTEM), ("user", user)])
    content = getattr(resp, "content", "")
    if isinstance(content, list):
        content = "".join(str(b.get("text", "")) if isinstance(b, dict) else str(b)
                          for b in content)
    raw = str(content or "").strip()
    s, e = raw.find("{"), raw.rfind("}")
    if s < 0 or e <= s:
        return None
    try:
        data = json.loads(raw[s:e + 1])
    except (json.JSONDecodeError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _mk(y, m, d):
    try:
        return _dt.date(y, m, d)
    except ValueError:
        return None


def _rule_range(text: str, today: _dt.date):
    """規則式日期區間(備援): "5/1-5/3" 等; 無年月的月/日已過去則算明年。"""
    m = _RANGE_RE.search(text)
    if not m:
        return "", ""
    y1, m1, d1, y2, m2, d2 = (int(x) if x else 0 for x in m.groups())
    y1 = y1 or (today.year if _mk(today.year, m1, d1) and _mk(today.year, m1, d1) >= today
                else today.year + 1)
    y2 = y2 or y1
    a, b = _mk(y1, m1, d1), _mk(y2, m2, d2)
    if not a or not b or b < a:
        return "", ""
    return a.isoformat(), b.isoformat()


def _cluster_latest_range(dates: list, text: str, today: _dt.date):
    """規則式日期叢集 -> (date_from, date_to)。

    取「文字中最晚被提到」的日期, 向兩側收斂連續日期(间隔 1 天)成叢集;
    單一天 -> 預設三天兩夜(+2)。只留未來日期(<= today 剔除)。
    """
    fut = [d for d in dates if d >= today]
    if not fut:
        return "", ""

    def _last_pos(d):
        best = -1
        for pat in (d.isoformat(), f"{d.year}/{d.month}/{d.day}",
                    f"{d.year}年{d.month}月{d.day}日",
                    f"{d.month}/{d.day}", f"{d.month}月{d.day}日"):
            idx = str(text).rfind(pat)
            if idx > best:
                best = idx
        return best

    latest = max(fut, key=_last_pos)
    lo, hi = latest, latest
    changed = True
    while changed:  # 迭代收斂: 支援 5/1,5/2,5/3 多日列舉
        changed = False
        for d in fut:
            if (lo - d).days == 1:
                lo = d
                changed = True
            if (d - hi).days == 1:
                hi = d
                changed = True
    if lo == hi:
        hi = lo + _dt.timedelta(days=_DEFAULT_NIGHTS)  # 單一天 -> 三天兩夜
    return lo.isoformat(), hi.isoformat()


def _rule_extract(conversation: str, today: _dt.date):
    """規則式備援抽取: 日期區間(優先)/日期叢集 + 民宿名; room_name 留空。"""
    text = str(conversation or "")
    date_from, date_to = _rule_range(text, today)
    if not date_from:
        date_from, date_to = _cluster_latest_range(
            _extract_dates(text, today), text, today)
    return {"date_from": date_from, "date_to": date_to,
            "hotel": gallery.normalize_hotel(text), "room_name": ""}


def _extract(conversation: str, force_fallback: bool = False,
             today: _dt.date | None = None, question: str = ""):
    """抽取入口: LLM 主路徑, 失敗/force_fallback 時改規則式。"""
    today = today or _dt.date.today()
    if not force_fallback:
        try:
            data = _llm_extract(conversation, today, question)
            if data:
                return data
        except Exception:  # noqa: BLE001 - 模型失敗不中斷, 走規則備援
            pass
    return _rule_extract(conversation, today)


# 「有哪些民宿可選/哪一家」型提問: 客人重新開始問, 重置舊對話抽出的民宿/日期。
_HOTEL_CHOICE_Q_RE = re.compile(
    r"(有哪些民宿|哪一家民宿|哪幾家|幾家民宿|哪些民宿|都有那[些幾]家|"
    r"有那幾家|哪幾間民宿|都有哪些)")


def is_hotel_choice_question(text) -> bool:
    """提問是否在問「有哪些民宿可選/哪一家」(重置錨點判定)。"""
    return bool(_HOTEL_CHOICE_Q_RE.search(str(text or "")))


# 空房/房況意圖关键字(無日期時決定 route 到 vacancy 而非 rooms)。
_VACANCY_KEYWORDS = ("空房", "房況", "還有房", "空的情況", "還有沒有房")


def wants_vacancy(*texts) -> bool:
    """提問/對話是否為空房/房況意圖。"""
    blob = " ".join(str(t or "") for t in texts)
    return any(k in blob for k in _VACANCY_KEYWORDS)


def _norm_date(raw) -> _dt.date | None:
    try:
        return _dt.date.fromisoformat(str(raw or "").strip()[:10])
    except ValueError:
        return None


def _finalize_dates(state: QueryInfoState, today: _dt.date) -> None:
    """日期收尾: 只留未來日期; 補預設退房日; 上限 7 天截斷 + 註記。"""
    d_from, d_to = _norm_date(state.get("date_from")), _norm_date(state.get("date_to"))
    if d_from and d_from < today:
        d_from = d_to = None
    if d_from and not d_to:
        d_to = d_from + _dt.timedelta(days=_DEFAULT_NIGHTS)
    if d_from and d_to and d_to < d_from:
        d_from, d_to = d_to, d_from
    if d_from and d_to:
        span = (d_to - d_from).days + 1
        if span > _MAX_RANGE_DAYS:
            d_to = d_from + _dt.timedelta(days=_MAX_RANGE_DAYS - 1)
            state["note"] = (f"系統空房查詢上限 {_MAX_RANGE_DAYS} 天, "
                             f"已收斂為 {d_from.isoformat()} ~ {d_to.isoformat()}, "
                             "其餘日期請來電確認")
    state["date_from"] = d_from.isoformat() if d_from else ""
    state["date_to"] = d_to.isoformat() if d_to else ""


# ---------- 圖節點 ----------

def _last_lines(text: str, n: int = 3) -> str:
    """聊天文字尾端 n 行(無 question 時的錨點近似)。"""
    lines = [ln for ln in str(text or "").splitlines() if ln.strip()]
    return "\n".join(lines[-n:])


def node_extract(state: QueryInfoState) -> dict:
    conv = str(state.get("conversation") or "")
    question = str(state.get("question") or "").strip()
    anchor = question or _last_lines(conv)
    data = _extract(conv, bool(state.get("force_fallback")), question=question)
    state["hotel"] = gallery.normalize_hotel(data.get("hotel") or conv)
    state["room_name"] = str(data.get("room_name") or "").strip()
    state["date_from"] = str(data.get("date_from") or "").strip()
    state["date_to"] = str(data.get("date_to") or "").strip()
    # 「有哪些民宿可選」型提問: 重新開始問 -> 重置背景舊日期/民宿(決定性)。
    # 有明確 question 時只用 question 判斷(避免歷史裡民宿方的选择題回覆誤觸重置)。
    reset_probe = question if question else _last_lines(conv, 1)
    if is_hotel_choice_question(reset_probe):
        state["hotel"] = ""
        state["date_from"] = ""
        state["date_to"] = ""
    # 意圖只看提問錨點(不看整段歷史): 之前問過空房、現在問房間資訊不能被誤導
    state["want_vacancy"] = wants_vacancy(anchor)
    _finalize_dates(state, _dt.date.today())
    return state


def route_after_extract(state: QueryInfoState) -> str:
    """有日期範圍 -> 查空房; 無日期但空房/房況意圖 -> 查空房(今天起算);
    其餘(房間資訊/房型/價格) -> 查房間資訊。"""
    if state.get("date_from"):
        return "vacancy"
    return "vacancy" if state.get("want_vacancy") else "rooms"


def _ask_hotel(state: QueryInfoState, kind: str) -> dict:
    """民宿名未知: 回覆選擇題 + 三按鈕(按鈕文字依流程 kind)。"""
    state["ask_kind"] = kind
    state["reply"] = _ASK_HOTEL_TEXT
    return state


def node_vacancy(state: QueryInfoState) -> dict:
    """狀態3: 查詢系統空房(單 cpid, 切日期範圍) -> 摘要。"""
    if not state.get("hotel"):
        return _ask_hotel(state, "vacancy")
    info = gallery.HOTELS[state["hotel"]]
    d_from = state.get("date_from") or _dt.date.today().isoformat()
    if not state.get("date_from"):
        state["date_from"] = d_from
        state.setdefault("note", "")
        state["note"] = ((state["note"] + "; ") if state["note"] else "") \
            + f"未指定日期, 以今天({d_from})起算"
    rows, errors = collect_room_rows(info["cpid"], d_from)
    d_to = state.get("date_to") or ""
    kept = [r for r in rows if not d_to or str(r.get("Date", ""))[:10] <= d_to]
    lines = [f"空房查詢: {state['hotel']}  {d_from} ~ {d_to}",
             productbk_api.summarize(kept)]
    if errors:
        lines.append("查詢異常: " + "; ".join(str(e.get("error")) for e in errors))
    if state.get("note"):
        lines.append("註記: " + state["note"])
    state["reply"] = "\n".join(lines)
    # 房間資訊輪播卡資料: 空房查詢也抓 Gallery 房間(房型匹配/無房型名取前九間),
    # 上游有 rooms 時改用 flex_room_info_card(前九間 + 更多房間資訊卡);
    # 抓取失敗 -> 空清單, 上游沿用通用卡片(空房摘要文字), 不影響主回報。
    try:
        grown = gallery.fetch_gallery_rooms(state["hotel"])
        chosen, _match_note = gallery.match_rooms(
            grown, state.get("room_name") or "")
        state["rooms"] = chosen
        state["gallery_url"] = gallery.gallery_url(state["hotel"])
    except Exception:  # noqa: BLE001 - Gallery 失敗不中斷空房摘要
        state["rooms"] = []
        state["gallery_url"] = ""
    return state


def node_rooms(state: QueryInfoState) -> dict:
    """狀態4: 抓官網 Gallery 房間資訊(房型模糊匹配; 無/不匹配退前九間)。"""
    if not state.get("hotel"):
        return _ask_hotel(state, "rooms")
    hotel = state["hotel"]
    state["gallery_url"] = gallery.gallery_url(hotel)
    try:
        rooms = gallery.fetch_gallery_rooms(hotel)
    except Exception as exc:  # noqa: BLE001 - 抓取失敗 -> 錯誤回報(上游退 ref 文檔)
        state["reply"] = f"[房間資訊抓取失敗] {hotel}: {exc}"
        state["rooms"] = []
        return state
    chosen, match_note = gallery.match_rooms(rooms, state.get("room_name") or "")
    # 有房型名且匹配到 -> 抓該房詳情頁照片(多卡片翻轉用); 失敗 -> 空清單,
    # 上游沿用房間資訊卡, 不影響主回報。
    room_photos: list = []
    if state.get("room_name") and chosen:
        try:
            room_photos = gallery.fetch_room_page_photos(
                chosen[0].get("detail_url") or "")
        except Exception:  # noqa: BLE001 - 詳情頁照片失敗不中斷 rooms 主回報
            room_photos = []
    state["room_photos"] = room_photos
    state["detail_url"] = str(chosen[0].get("detail_url") or "") if chosen else ""
    notes = [n for n in (match_note, state.get("note")) if n]
    state["rooms"] = chosen
    lines = [f"房間資訊: {hotel}(旺季價格)"]
    for r in chosen:
        lines.append(f"  - {r['name']}: 平日 {r['price_weekday']} / 假日 {r['price_holiday']}")
    if notes:
        lines.append("註記: " + "; ".join(notes))
    lines.append(f"更多房間資訊: {state['gallery_url']}")
    state["reply"] = "\n".join(lines)
    if notes:
        state["note"] = "; ".join(notes)
    return state


def build_graph():
    """LangGraph StateGraph: extract -> (vacancy|rooms) -> END。"""
    from langgraph.graph import END, StateGraph

    g = StateGraph(QueryInfoState)
    g.add_node("extract", node_extract)
    g.add_node("vacancy", node_vacancy)
    g.add_node("rooms", node_rooms)
    g.set_entry_point("extract")
    g.add_conditional_edges("extract", route_after_extract,
                            {"vacancy": "vacancy", "rooms": "rooms"})
    g.add_edge("vacancy", END)
    g.add_edge("rooms", END)
    return g.compile()


# ---------- 對外主函式 ----------

def _result(s: dict) -> dict:
    """State -> 對外明細 dict(state 判讀: ask_hotel 優先, 其次依有無日期)。"""
    if s.get("ask_kind") and str(s.get("reply") or "").strip() == _ASK_HOTEL_TEXT:
        st = "ask_hotel"
    elif s.get("date_from") or s.get("want_vacancy"):
        st = "vacancy"
    else:
        st = "rooms"
    return {"state": st,
            "report": str(s.get("reply") or "").strip(),
            "rooms": s.get("rooms") or [],
            "gallery_url": str(s.get("gallery_url") or ""),
            "room_photos": s.get("room_photos") or [],
            "room_name": str(s.get("room_name") or ""),
            "detail_url": str(s.get("detail_url") or ""),
            "ask_kind": str(s.get("ask_kind") or ""),
            "note": str(s.get("note") or ""),
            "date_from": str(s.get("date_from") or ""),
            "date_to": str(s.get("date_to") or ""),
            "hotel": str(s.get("hotel") or "")}


def run_detail(prompt: str, *, chat_text: str = "", question: str = "",
              force_fallback: bool = False) -> dict:
    """執行狀態機, 回傳明細 dict:

    {"state": "vacancy|rooms|ask_hotel", "report": "回覆文字",
     "rooms": [...], "gallery_url": "...", "ask_kind": "vacancy|rooms",
     "room_photos": [...], "room_name": "...",
     "note": "...", "date_from": "...", "date_to": "...", "hotel": "..."}

    state=ask_hotel 時 report 是選擇題文字, ask_kind 決定按鈕文字
    (vacancy -> 查詢{X}空房; rooms -> 看{X}房間資訊)。
    """
    conversation = str(chat_text or "").strip() or str(prompt or "")
    state: QueryInfoState = {"conversation": conversation,
                             "question": str(question or "").strip(),
                             "force_fallback": force_fallback}
    try:
        result = build_graph().invoke(state)
        return _result(result)
    except Exception as exc:  # noqa: BLE001 - 圖失敗 -> 規則式降级
        try:
            state.update({"conversation": conversation})
            data = _rule_extract(conversation)
            state.update({"hotel": data.get("hotel", ""),
                          "date_from": data.get("date_from", ""),
                          "date_to": data.get("date_to", ""),
                          "room_name": ""})
            _finalize_dates(state, _dt.date.today())
            if not state.get("hotel"):
                _ask_hotel(state, "vacancy" if state.get("date_from") else "rooms")
            elif state.get("date_from"):
                node_vacancy(state)
            else:
                node_rooms(state)
            out = _result(state)
            out["report"] = f"[房況 agent 執行失敗, 改用規則式] {exc}\n\n" + out["report"]
            return out
        except Exception:  # noqa: BLE001
            return {"state": "rooms", "report": f"[房況 agent 失敗] {exc}",
                    "rooms": [], "gallery_url": "", "room_photos": [], "ask_kind": "",
                    "note": "", "date_from": "", "date_to": "", "hotel": "", "room_name": "", "detail_url": ""}


def run(prompt: str, *, chat_text: str = "", question: str = "",
        force_fallback: bool = False) -> str:
    """執行狀態機, 回傳回覆文字(run_detail 的 report 欄位)。"""
    return run_detail(prompt, chat_text=chat_text, question=question,
                      force_fallback=force_fallback)["report"]
