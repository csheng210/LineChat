r"""travel_agent.py -- 旅遊顧問 LangGraph State Machine agent.

狀態流程 (規格見 LineChatAPI/docs/travel_agent-實作規格.md):
    START -> classify (狀態0: 問題分類; LLM 主路徑 + 關鍵字備援)
        -> route (確定性路由)
        計畫書        -> 狀態1 plan    (dmid: 需求單商品逐 pdid 抓內容;
                                        無 dmid: 請客人給訂單編號/入住日期)
        行程通知訊息  -> 狀態2 notice  (同上 + 最近一天行前通知卡 notice_card)
        行程推薦      -> 狀態3 recommend (LLM 推薦)
        型錄          -> 狀態4 catalog   (確定性型錄清單)
        機票/船票/租車 -> 狀態6/7/8 transport (知識檔 + LLM, 失敗轉人工)
        人工處理      -> 狀態5 manual    (固定文字, 不叫模型)
        -> END

分類/提示詞/上限設在 config/travel_agent.json (categories/prompts/limits),
改檔即精煉, 不用改程式碼; 景點知識放 config/attractions/*.md|txt
(glob 載入, 空檔/空目錄跳過, 之后丢檔即生效)。

內容來源 (collect_travel_context): svc125 型錄/價格 (product_api)
+ 官網型錄頁 (fetch_web_catalog, fail-soft) + 景點 notes;
新增來源只需加 loader, 節點不動。

dmid 前置解析 (run_detail 內, graph 前): 外來 dmid > 提問內 #編號 > line_user_id
    反查需求單 (demand_bill_agent resolve_demands+pick_candidate, 排除取消/作廢,
    取未來最近); 狀態1/2 無需求單 -> need_dmid_reply 請客人給訂單編號.

run() 介面: run(question, *, chat_text="", dmid=0, line_user_id="", force_fallback=False) -> str
CLI (LineChatAPI 目錄, .venv Python):
  .venv\Scripts\python.exe -m uPenghu_mgr.agents.travel_agent --question "幫我規劃三天兩夜" [--dmid 52726] [--line-user-id U6bc...] [--fallback] [--show-state]
"""
from __future__ import annotations

import json
import os
import re
import sys
from datetime import date as _date, timedelta as _timedelta
from pathlib import Path
from typing import TypedDict

from ..api_clients import product_api
from ..libs.llm import build_llm
from .demand_bill_agent import _is_cancelled, pick_candidate, resolve_demands

_CONFIG_FILE = Path(__file__).resolve().parents[1] / "config" / "travel_agent.json"
_ATTRACTIONS_DIR = Path(__file__).resolve().parents[1] / "config" / "attractions"
_TRANSPORT_DIR = Path(__file__).resolve().parents[1] / "config" / "transport"
# 狀態6/7/8: 機票/船票/租車 知識檔 (config/transport/*.md, 檔名=分類id)
_TRANSPORT_SOURCES = {"flight": "flight", "ferry": "ferry", "rental": "rental"}
_GROUP_ORDER = ["住宿", "接送", "交通", "行程"]
_DEFAULT_MANUAL_REPLY = "這部分需要由店員親自為您處理~ 已通知店員, 會盡快與您聯絡喔~ 謝謝"
_DEFAULT_NEED_DMID_REPLY = ("幫您規劃行程或寫行前通知之前, 需要先找到您的訂單~ "
                            "請提供訂單編號(#編號), 或告知入住日期與住宿的民宿名稱, "
                            "我們確認後馬上為您安排~ 謝謝")
_DMID_Q_RE = re.compile(r"#(\d{3,7})|(?:需求單|訂單|明細)\s*(\d{3,7})")
_STATE_BY_CATEGORY = {"plan": 1, "notice": 2, "recommend": 3, "catalog": 4,
                     "flight": 6, "ferry": 7, "rental": 8, "manual": 5}
_NODE_BY_CATEGORY = {"plan": "plan", "notice": "notice", "recommend": "recommend",
                     "catalog": "catalog", "flight": "transport",
                     "ferry": "transport", "rental": "transport", "manual": "manual"}
_DEFAULT_PLAN_PROMPT = ("你是澎湖民宿的旅遊顧問, 根據背景資料替客人寫旅遊計畫書; "
                        "只用資料中有的產品/價格/景點, 嚴禁捏造; 繁體中文純文字, LINE 友善。")
_DEFAULT_NOTICE_PROMPT = ("你是澎湖民宿的客服助理, 根據背景資料寫行程通知訊息; "
                          "以資料為準, 嚴禁捏造; 繁體中文純文字, LINE 友善。")
_DEFAULT_CATALOG_PROMPT = "把型錄清單整理成選單訊息; 不增刪項目、不改價格; 繁體中文純文字。"
_DEFAULT_RECOMMEND_PROMPT = ("根據背景資料與客人提問推薦 2~4 個行程/套裝/加購, 各附一句理由; "
                             "只用資料中有的項目; 繁體中文純文字。")
_DEFAULT_PLAN_CARD_SUMMARY = (
    "你是澎湖民宿的旅遊顧問助理, 根據『背景資料』與『行程卡片骨架』替計畫書卡片寫內容。\n"
    "只輸出一個 JSON 物件, 不要其他文字:\n"
    '{"intro": "開頭問候與總覽(40字以内)", '
    '"notes": ["入住須知重點(15字以内, 3~5項)"]}\n'
    "規則: notes 以『入住須知全文』為準摘錄進退房/早餐/人數等重點; "
    "只用資料中有的事實, 嚴禁捏造; 親切簡短, 不用 markdown; 全文繁體中文。")


class TravelState(TypedDict, total=False):
    question: str        # 客人提問
    chat_text: str       # 可選: 整段聊天紀錄
    dmid: int            # 可選: 需求單編號 (狀態1/2 脈絡來源)
    line_user_id: str    # LINE userId (前置解析: 反查需求單)
    other_demands: str   # 其他需求單提示 (名稱+日期, 不含價)
    resolve: str         # dmid 解析來源 (question|uid-<kind>|uid-none|uid-error:..)
    cfg: dict            # travel_agent.json 設定 (run_detail 載入帶入)
    force_fallback: bool # True 跳過所有 LLM (確定性路徑)
    category: str        # 狀態0 分類: plan|notice|recommend|catalog|manual
    mode: str            # recommend|catalog (狀態3/4 標識)
    reply: str           # 各狀態產出的回覆文字
    context: dict        # 狀態抓到的背景資料 (除錯用)
    plan_card: dict      # 狀態1 計畫書輪播卡結構 (build_plan_card; 無 -> 無此鍵)
    notice_card: dict    # 狀態2 行前通知卡結構 (build_notice_card; 無 -> 無此鍵)


# ---------- 設定載入 ----------

def load_travel_config(path=None) -> dict:
    """travel_agent.json -> dict; 讀取失敗擲例外 (呼叫端處理)."""
    p = Path(path) if path else _CONFIG_FILE
    return json.loads(p.read_text(encoding="utf-8-sig"))


def _prompt_text(cfg: dict, key: str, default: str) -> str:
    """prompts.<key> (字串或字串陣列) -> 單一文字; 空 -> default."""
    v = (cfg.get("prompts") or {}).get(key)
    if isinstance(v, list):
        return "\n".join(str(x) for x in v if str(x).strip())
    return str(v or "").strip() or default


# ---------- dmid 前置解析 (line_user_id -> 需求單) ----------

def _others_note_text(rows: list, *, limit: int = 3, today: str = "") -> str:
    """其他需求單提示: 名稱+日期 (不含價), 供模型行文時提及.

    只列未來未實現的單: 入住日 >= 今天; 零日期單入住未知, 一併保留."""
    today = today or _date.today().isoformat()
    dated = []
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        dmid = int(r.get("dmid") or 0)
        if dmid <= 0:
            continue
        start = str(r.get("start") or "")
        end = str(r.get("end") or "")
        has_date = bool(re.match(r"^\d{4}-\d{2}-\d{2}$", start)) and not start.startswith("0001")
        if has_date and start < today:
            continue  # 已實現 (已入住/已退房) 的單不提示
        seg = "#{}".format(dmid)
        name = str(r.get("contact") or "").strip()
        if name:
            seg += " " + name
        if has_date:
            seg += " {} ~ {}".format(start, end or start)
        dated.append(seg)
    if not dated:
        return ""
    lines = ["== 旅客其他需求單 (僅名稱+日期, 不含價) =="]
    lines.extend("  " + s for s in dated[:limit])
    if len(dated) > limit:
        lines.append("  …還有 {} 筆".format(len(dated) - limit))
    lines.append("(客人問到其他單時, 請其告知訂單編號再查)")
    return "\n".join(lines)


def _resolve_dmid(question: str, dmid: int, line_user_id: str) -> tuple:
    """dmid 解析優先序: 外來 dmid > 提問內 #編號 > line_user_id 反查.

    反查: 排除取消/作廢單 -> pick_candidate 取未來最近一筆; 其餘單給
    名稱+日期提示 (不含價). 回傳 (dmid, other_note, resolve_info).
    mgr/網路失敗 -> 保持原 dmid, info 記 uid-error (降級, 不中斷).
    """
    dmid = int(dmid or 0)
    info = ""
    if dmid <= 0:
        m = _DMID_Q_RE.search(str(question or ""))
        if m:
            dmid = int(m.group(1) or m.group(2) or 0)
            if dmid > 0:
                info = "question"
    other_note = ""
    if dmid <= 0 and str(line_user_id or "").strip():
        try:
            rows = [r for r in resolve_demands(line_user_id) if not _is_cancelled(r)]
            row, kind = pick_candidate(rows)
            if row and int(row.get("dmid") or 0) > 0:
                dmid = int(row["dmid"])
                info = "uid-" + str(kind)
                others = [r for r in rows if int(r.get("dmid") or 0) != dmid]
                other_note = _others_note_text(others, limit=3)
            else:
                info = "uid-none"
        except Exception as exc:  # noqa: BLE001 - 解析失敗降級為無 dmid
            info = "uid-error: {}".format(exc)
    return dmid, other_note, info


# ---------- 狀態0: 問題分類 ----------

def classify_by_keywords(question: str, cfg: dict) -> str:
    """確定性分類備援: 逐分類掃關鍵字 (config 順序), 第一命中即分類; 無命中 -> default."""
    q = str(question or "")
    for c in cfg.get("categories") or []:
        for kw in c.get("keywords") or []:
            if kw and str(kw) in q:
                return str(c.get("id"))
    return str(cfg.get("default_category") or "manual")


def _resp_text(resp) -> str:
    """LLM 回應 -> 純文字 (字串或多塊 content)."""
    content = getattr(resp, "content", "")
    if isinstance(content, list):
        content = "".join(str(b.get("text", "")) if isinstance(b, dict) else str(b)
                          for b in content)
    return str(content or "").strip()


def _llm_classify(question: str, cfg: dict) -> str | None:
    """LLM 分類: 提示詞由 categories 動態組合; 回傳合法分類id 或 None."""
    cats = cfg.get("categories") or []
    lines = ["- {}: {} — {}".format(c.get("id"), c.get("name"), c.get("description"))
             for c in cats]
    system = ("你是澎湖民宿旅遊客服的分類助理, 把客人提問分成最貼切的一類。\n"
              + "\n".join(lines)
              + "\n只輸出一行 JSON, 不要其他文字:\n"
              + '{"category": "分類id", "reason": "15字以内理由"}')
    resp = build_llm().invoke([("system", system), ("user", str(question or ""))])
    raw = _resp_text(resp)
    s, e = raw.find("{"), raw.rfind("}")
    if s < 0 or e <= s:
        return None
    try:
        data = json.loads(raw[s:e + 1])
    except (json.JSONDecodeError, ValueError):
        return None
    valid = {str(c.get("id")) for c in cats}
    cat = str((data or {}).get("category") or "")
    return cat if cat in valid else None


def _llm_compose(system_prompt: str, user_text: str) -> str:
    """系統提示 + 使用者文字 -> 模型輸出文字 (單呼叫, 無 tool)."""
    resp = build_llm().invoke([("system", system_prompt), ("user", user_text)])
    return _resp_text(resp)


def node_classify(state: TravelState) -> dict:
    """狀態0: 問題分類 (LLM 主路徑, 失敗/force_fallback 改關鍵字)."""
    cfg = state.get("cfg") or load_travel_config()
    question = str(state.get("question") or "").strip() or str(state.get("chat_text") or "").strip()
    category = None
    if not state.get("force_fallback") and question:
        try:
            category = _llm_classify(question, cfg)
        except Exception as exc:  # noqa: BLE001 - 模型掛掉走關鍵字備援
            print("[travel_agent] 分類 LLM 失敗, 改關鍵字: {}".format(exc), file=sys.stderr)
    if category is None:
        category = classify_by_keywords(question, cfg)
    cat = next((c for c in (cfg.get("categories") or []) if c.get("id") == category), None)
    state["category"] = category
    state["mode"] = str((cat or {}).get("mode")
                        or ("recommend" if (cat or {}).get("state") == 3
                            else "catalog" if (cat or {}).get("state") == 4 else ""))
    return state


def route_after_classify(state: TravelState) -> str:
    """確定性路由: recommend/catalog 各自節點."""
    return _NODE_BY_CATEGORY.get(str(state.get("category") or ""), "manual")


# ---------- 景點知識 (config/attractions/*.md|txt) ----------

def load_attraction_notes(dir=None, *, file_max: int = 4000, total_max: int = 8000) -> list:
    """glob 景點目錄 (*.md/*.txt, 檔名排序); 空檔跳過; 單檔/總量截斷.

    目錄不存在/空 -> [] (fail-soft, 不擋流程)。環境變數 TRAVEL_ATTRACTIONS_DIR 可覆寫目錄。
    """
    d = Path(dir) if dir else Path(os.environ.get("TRAVEL_ATTRACTIONS_DIR") or _ATTRACTIONS_DIR)
    if not d.is_dir():
        return []
    notes: list = []
    total = 0
    for p in sorted(d.iterdir()):
        if not p.is_file() or p.suffix.lower() not in (".md", ".txt"):
            continue
        try:
            text = p.read_text(encoding="utf-8-sig").strip()
        except OSError:
            continue
        if not text:
            continue
        text = text[:file_max]
        if total + len(text) > total_max:
            text = text[:max(0, total_max - total)]
        if not text.strip():
            continue
        notes.append({"file": p.name, "text": text})
        total += len(text)
        if total >= total_max:
            break
    return notes


# ---------- 背景資料收集 (內容來源層) ----------

def collect_travel_context(question: str = "", dmid: int = 0, *, cfg: dict | None = None,
                           other_demands: str = "") -> dict:
    """狀態1/2/3(recommend) 的背景資料.

    有 dmid: 需求單商品逐 pdid 抓內容 (型錄+價格+官網型錄, fail-soft);
    無 dmid: 全型錄分組 (節點端以摘要+上限帶入 prompt)。
    兩種情況都附型錄摘要與景點 notes; 各來源獨立 fail-soft, 失敗記 error 欄。
    """
    cfg = cfg or load_travel_config()
    limits = cfg.get("limits") or {}
    ctx: dict = {"dmid": int(dmid or 0), "demand": None, "demand_error": "",
                 "catalog": None, "catalog_error": "", "attractions": [],
                 "other_demands": str(other_demands or "")}
    if ctx["dmid"] > 0:
        try:
            ctx["demand"] = product_api.fetch_demand_products(
                ctx["dmid"], with_catalog=True, with_prices=True)
        except (product_api.ProductError, ValueError) as exc:
            ctx["demand_error"] = str(exc)
    try:
        ctx["catalog"] = product_api.group_products(product_api.fetch_all_products())
    except product_api.ProductError as exc:
        ctx["catalog_error"] = str(exc)
    ctx["attractions"] = load_attraction_notes(
        file_max=int(limits.get("attraction_file_max_chars", 4000)),
        total_max=int(limits.get("attraction_total_max_chars", 8000)))
    return ctx


# ---------- 脈絡文字渲染 (數字全部轉述, 模型不重算) ----------

def _prices_one_line(prices: list) -> str:
    """PriceTable 列 -> '淡季 1700; 小旺季 平日2480/假日2880' (Special 價優先)."""
    parts = []
    for r in prices or []:
        if not isinstance(r, dict):
            continue
        nm = str(r.get("PriceName") or "").strip()
        wd = r.get("PriceNormalSpecial")
        if wd in (None, ""):
            wd = r.get("PriceNormalOrig")
        hol = r.get("PriceHolidaySpecial")
        if hol in (None, ""):
            hol = r.get("PriceHolidayOrig")
        seg = nm
        try:
            if wd is not None and hol is not None and str(wd) != str(hol):
                seg += " 平日{}/假日{}".format(wd, hol)
            elif wd is not None:
                seg += " {}".format(wd)
        except (TypeError, ValueError):
            pass
        if seg.strip():
            parts.append(seg.strip())
    return "; ".join(parts)


def _seasons_one_line(cat: dict) -> str:
    """官網型錄 parsed dict -> '每人起價 TWD 1,700; 旺季 假日X/平日Y'."""
    parts = []
    pf = cat.get("price_from")
    if pf:
        try:
            parts.append("每人起價 TWD {:,}".format(int(pf)))
        except (TypeError, ValueError):
            pass
    for s in cat.get("seasons") or []:
        if not isinstance(s, dict):
            continue
        label = str(s.get("label") or "").strip()
        hol, wd = s.get("holiday"), s.get("weekday")
        seg = label
        if hol is not None and wd is not None and hol != wd:
            seg += " 假日{}/平日{}".format(hol, wd)
        elif hol is not None:
            seg += " {}".format(hol)
        if seg.strip():
            parts.append(seg)
    return "; ".join(parts)


def _day_index(bk_date: str, travel_start: str) -> int:
    """BKDate -> Dn (D1=旅行日期首日); 算不出來回傳 0."""
    try:
        d0 = _date.fromisoformat(str(travel_start))
        d1 = _date.fromisoformat(str(bk_date))
    except (TypeError, ValueError):
        return 0
    n = (d1 - d0).days + 1
    return n if n >= 1 else 0


def _when_text(it: dict, travel_start: str) -> str:
    """商品列的已訂日期+時間 -> '2027-06-05(D1) 15:00~17:00'; 無日期時間 -> ''."""
    bk = str(it.get("bk_date") or "")
    if not bk:
        return ""
    seg = bk
    n = _day_index(bk, travel_start)
    if n:
        seg += "(D{})".format(n)
    st = str(it.get("start_time") or "")
    en = str(it.get("end_time") or "")
    if st:
        seg += " " + st
        if en and en > st:
            seg += "~" + en
    return seg


def _demand_block(demand: dict, limits: dict) -> str:
    """需求單商品 -> 文字塊 (逐項: 名稱/價格/型錄價/已訂日期時間/進退房/說明)."""
    dmax = int(limits.get("desc_max_chars", 100))
    info = demand.get("demand_info") or {}
    tstart = str(info.get("travel_start") or "")
    tend = str(info.get("travel_end") or "")
    head = "== 需求單 #{} 已訂產品 ==".format(demand.get("dmid"))
    if tstart:
        span = "{} ~ {}".format(tstart, tend) if (tend and tend != tstart) else tstart
        head += " (旅行日期 {}, D1={})".format(span, tstart)
    lines = [head]
    ppl = []
    for k, lab in (("adult", "成人"), ("child", "小孩"), ("baby", "嬰兒")):
        try:
            iv = int(info.get(k) or 0)
        except (TypeError, ValueError):
            iv = 0
        if iv > 0:
            ppl.append("{} {}".format(lab, iv))
    if ppl:
        lines.append("人數: {}".format(", ".join(ppl)))
    if tstart:
        lines.append("(逐日行程以旅行日期首日為 D1; 已訂商品標了日期(Dn)/時間的,"
                     " 一定要排在對應的那一天與時間, 不可移到其他天。)")
    groups = demand.get("groups") or {}
    for g in _GROUP_ORDER + ["其他"]:
        items = groups.get(g) or []
        if not items:
            continue
        lines.append("-- {} --".format(g))
        for it in items:
            if not isinstance(it, dict):
                continue
            head = "[{}] {} {}".format(it.get("pdid"), g, it.get("pdname") or "")
            if it.get("cpname"):
                head += " ({})".format(it["cpname"])
            if it.get("price") not in (None, "", 0):
                head += " 單價:{} {}".format(it.get("price"), it.get("price_name") or "")
            if it.get("confirm_count"):
                head += " x{}".format(it["confirm_count"])
            lines.append("  " + head.strip())
            when = _when_text(it, tstart)
            if when:
                lines.append("    已訂: " + when)
            wc = it.get("web_catalog") or {}
            if wc.get("ok"):
                seg = _seasons_one_line(wc)
                if seg:
                    lines.append("    型錄: " + seg)
                if wc.get("checkin") or wc.get("checkout"):
                    lines.append("    進房:{} 退房:{}".format(
                        wc.get("checkin") or "", wc.get("checkout") or ""))
                if wc.get("desc"):
                    lines.append("    說明: " + str(wc["desc"])[:120])
            elif it.get("prices"):
                seg = _prices_one_line(it["prices"])
                if seg:
                    lines.append("    價格: " + seg)
            desc = str(it.get("desc") or "").strip()
            if desc:
                lines.append("    簡介: " + desc[:dmax])
    return "\n".join(lines)


def _catalog_summary(groups: dict, limits: dict) -> str:
    """全型錄分組 -> 摘要文字塊 (每組前 catalog_per_group 筆, PDDesc 截斷)."""
    per = int(limits.get("catalog_per_group", 20))
    dmax = int(limits.get("desc_max_chars", 100))
    lines = ["== 型錄摘要 (每組最多 {} 筆) ==".format(per)]
    for g in _GROUP_ORDER + ["其他"]:
        rows = groups.get(g) or []
        if not rows:
            continue
        lines.append("-- {} (共 {} 筆)".format(g, len(rows)))
        for r in rows[:per]:
            if not isinstance(r, dict):
                continue
            line = "[{}] {} {}".format(r.get("PDID"), r.get("CPName") or "",
                                       r.get("PDName") or "")
            desc = str(r.get("PDDesc") or "").strip()
            if desc:
                line += ": " + desc[:dmax]
            lines.append("  " + line)
    return "\n".join(lines)


def _context_block(ctx: dict, limits: dict, *, question: str = "") -> str:
    """背景資料 -> 單一 prompt 文字塊 (提問/需求單/型錄摘要/景點)."""
    parts = []
    if question:
        parts.append("== 客人提問 ==\n" + str(question))
    if ctx.get("demand"):
        parts.append(_demand_block(ctx["demand"], limits))
    if ctx.get("demand_error"):
        parts.append("(需求單查詢失敗: {})".format(ctx["demand_error"]))
    if ctx.get("other_demands"):
        parts.append(str(ctx["other_demands"]))
    if ctx.get("catalog"):
        parts.append(_catalog_summary(ctx["catalog"], limits))
    if ctx.get("catalog_error"):
        parts.append("(型錄查詢失敗: {})".format(ctx["catalog_error"]))
    if ctx.get("attractions"):
        parts.append("== 澎湖景點 ==\n" + "\n\n".join(
            "[{}]\n{}".format(n.get("file"), n.get("text")) for n in ctx["attractions"]))
    return "\n\n".join(parts)


# ---------- 型錄確定性清單 (狀態4 catalog) ----------

def _starting_price(prices: list):
    """PriceTable 列 -> 每人起價 (各列 Special 價最小值); 無 -> None."""
    vals = []
    for r in prices or []:
        if not isinstance(r, dict):
            continue
        for k in ("PriceNormalSpecial", "PriceHolidaySpecial"):
            try:
                iv = int(str(r.get(k) or "").replace(",", ""))
            except (TypeError, ValueError):
                continue
            if iv > 0:
                vals.append(iv)
    return min(vals) if vals else None


def _catalog_listing(groups: dict, limits: dict) -> str:
    """型錄確定性清單: 住宿三家批次價格表補起價; 其他組前 catalog_price_probe 筆探價."""
    per = int(limits.get("catalog_per_group", 20))
    probe = int(limits.get("catalog_price_probe", 10))
    lines = ["== 旅遊行程型錄 =="]
    price_maps: dict = {}
    for cpid in sorted(product_api.BNB_CPIDS):
        try:
            price_maps[cpid] = product_api.fetch_price_table_for_cpid(cpid)
        except product_api.ProductError:
            price_maps[cpid] = {}
    for g in _GROUP_ORDER + ["其他"]:
        rows = groups.get(g) or []
        if not rows:
            continue
        lines.append("-- {} (共 {} 筆)".format(g, len(rows)))
        for i, r in enumerate(rows[:per]):
            if not isinstance(r, dict):
                continue
            pdid = int(r.get("PDID") or 0)
            cpid = r.get("CPID")
            line = "  [{}] {}".format(pdid, r.get("PDName") or "")
            sp = None
            if g == "住宿" and cpid in price_maps:
                sp = _starting_price((price_maps[cpid] or {}).get(pdid) or [])
            elif i < probe:
                try:
                    sp = _starting_price(product_api.fetch_price_table(
                        pdid, cpid=cpid, timeout=6.0))
                except product_api.ProductError:
                    sp = None
            if sp:
                line += " — 每人起價 TWD {:,}".format(sp)
            if g != "住宿" and r.get("DepPDName"):
                line += " ({})".format(r["DepPDName"])
            lines.append(line)
        if len(rows) > per:
            lines.append("  …其餘 {} 筆從略, 需要完整清單再跟我們說".format(len(rows) - per))
    return "\n".join(lines)


# ---------- 狀態1: 計畫書輪播卡 (plan_card -> formats/flex_travel_plan_card.py) ----------

_REPO_ROOT = Path(__file__).resolve().parents[3]
_REF07_GLOB = "LineChatActions/question_class_rag/reference/07-*.md"
_PLAN_DEFAULT_CHECKIN = "15:00"
_PLAN_DEFAULT_CHECKOUT = "11:00"
_PLAN_DISCOUNT_MARK = "優惠"
_PLAN_NOTE_KEYS = ("入住", "退房", "check in", "check out", "早餐",
                   "人數", "寵物", "吸煙", "備品", "飲水")


def _time_key(s):
    """'8:00'/'08:00' -> (8, 0); 空/非法 -> (999, 999) (排最後)."""
    m = re.match(r"^(\d{1,2}):(\d{2})", str(s or ""))
    if not m:
        return (999, 999)
    return (int(m.group(1)), int(m.group(2)))


def _md(d10) -> str:
    """'2027-06-05' -> '6/5'; 不合法 -> ''."""
    try:
        d = _date.fromisoformat(str(d10))
    except (TypeError, ValueError):
        return ""
    return "{}/{}".format(d.month, d.day)


def _hhmm(v, default: str) -> str:
    """進/退房時間文字 -> 'HH:MM' (含 AM/PM 換算); 認不出 -> default."""
    s = str(v or "").strip().upper()
    m = re.search(r"(PM)?\s*(\d{1,2}):(\d{2})", s)
    if not m:
        return default
    hh, mm, pm = int(m.group(2)), int(m.group(3)), m.group(1)
    if pm and hh < 12:
        hh += 12
    return "{:0>2}:{:0>2}".format(hh % 24, mm)


def _is_discount_item(it: dict) -> bool:
    """折價/加購列(例 續住優惠(每間), Price<0)不進行程卡."""
    if _PLAN_DISCOUNT_MARK in str(it.get("pdname") or ""):
        return True
    try:
        return float(it.get("price")) < 0
    except (TypeError, ValueError):
        return False


def _transfer_ev_parts(it: dict) -> tuple:
    """接送列 ExtendValue(JSON) -> (typ, sp, ep); 解析失敗 -> ('', '', '')."""
    ev = str(it.get("extend_value") or "").strip()
    if not ev.startswith("{"):
        return ("", "", "")
    try:
        d = json.loads(ev)
    except (ValueError, TypeError):
        return ("", "", "")
    typ = str((d.get("ShuttleType") or {}).get("Name") or "").strip()
    sp = str((d.get("StartPlace") or {}).get("Name") or "").strip()
    ep = str((d.get("EndPlace") or {}).get("Name") or "").strip()
    return (typ, sp, ep)


def _transfer_short(it: dict) -> str:
    """接送列 ExtendValue(JSON) -> '接 馬公機場 > 藍海天晴'; 解析失敗 -> ''."""
    typ, sp, ep = _transfer_ev_parts(it)
    if typ and sp and ep:
        return "{} {} > {}".format(typ, sp, ep)
    return ""


def _transfer_line(it: dict) -> str:
    """接送列 -> '6/5 12:00 接 馬公機場 > 藍海天晴'; 無 JSON 退回品名+時間."""
    seg = "{} {}".format(_md(str(it.get("bk_date") or "")),
                         str(it.get("start_time") or "")).strip()
    nm = _transfer_short(it) or str(it.get("pdname") or "").strip()
    return "{} {}".format(seg, nm).strip()


def _plan_notes_fulltext() -> str:
    """reference 07 入住須知全文 (LLM 摘錄與備援摘錄共用); 無檔 -> ''."""
    try:
        files = sorted(_REPO_ROOT.glob(_REF07_GLOB))
        if not files:
            return ""
        return files[0].read_text(encoding="utf-8-sig")
    except OSError:
        return ""


def _plan_notes_excerpt(limit: int = 6) -> list:
    """reference 07 -> 注意事項摘錄列 (進退房/早餐/人數/寵物/吸煙/備品...); 無檔 -> []."""
    text = _plan_notes_fulltext()
    if not text:
        return []
    out, seen = [], set()
    for ln in text.splitlines():
        s = ln.strip().lstrip("#").strip()
        s = re.sub(r"^\d+[\.、\)]\s*", "", s)
        if not s or s in seen or len(s) > 60:
            continue
        low = s.lower()
        if any(k in low for k in _PLAN_NOTE_KEYS):
            seen.add(s)
            out.append(s)
        if len(out) >= limit:
            break
    return out


def _plan_card_skeleton(ctx: dict, pcfg: dict) -> dict | None:
    """需求單商品 -> 計畫卡確定性骨架 (總覽 + 逐日項目); 無需求單/天數上限外 -> None.

    總覽: 住宿(入住/退房+時間) / 接送(接、送+起訖點) / 交通(品項+使用期間,
    租車 ExtendValue=天數); 逐日: 行程+接送 依 BKDate 排進 Dn (折價列不進)。
    """
    demand = ctx.get("demand")
    if not isinstance(demand, dict):
        return None
    info = demand.get("demand_info") or {}
    groups = demand.get("groups") or {}
    tstart = str(info.get("travel_start") or "")
    tend = str(info.get("travel_end") or "") or tstart
    if not tstart:
        dates = [str(it.get("bk_date")) for g in groups.values() for it in (g or [])
                 if isinstance(it, dict) and str(it.get("bk_date") or "")]
        if not dates:
            return None
        tstart = min(dates)
        tend = max(dates) if max(dates) > tstart else tstart
    try:
        d0 = _date.fromisoformat(tstart)
        d1 = _date.fromisoformat(tend)
    except (TypeError, ValueError):
        return None
    if d1 < d0:
        d1 = d0
    n_days = (d1 - d0).days + 1
    max_days = int(pcfg.get("max_days", 10) or 10)
    if n_days > max_days:
        return None

    # 住宿: 同房型去重 (列=每晚); 進退房時間取官網型錄, 預設 15:00/11:00
    checkin_t = checkout_t = ""
    stay_map: dict = {}
    for it in groups.get("住宿") or []:
        if not isinstance(it, dict):
            continue
        wc = it.get("web_catalog") or {}
        if wc.get("ok"):
            checkin_t = _hhmm(wc.get("checkin"), "") or checkin_t
            checkout_t = _hhmm(wc.get("checkout"), "") or checkout_t
        key = (str(it.get("pdname") or ""), str(it.get("cpname") or ""))
        bk = str(it.get("bk_date") or "")
        e = stay_map.setdefault(key, {"first": "9999-99-99", "nights": 0})
        if bk and bk < e["first"]:
            e["first"] = bk
        e["nights"] += 1
    checkin_t = checkin_t or _PLAN_DEFAULT_CHECKIN
    checkout_t = checkout_t or _PLAN_DEFAULT_CHECKOUT
    stay_lines = []
    for (nm, hotel), e in sorted(stay_map.items(), key=lambda kv: kv[1]["first"]):
        place = " · ".join(x for x in (hotel, nm) if x) or "住宿"
        seg = "{} {} 入住 {}".format(_md(e["first"]), checkin_t, place)
        if e["nights"] > 1:
            seg += " ({} 晚)".format(e["nights"])
        stay_lines.append(seg)
    if stay_map or tstart:
        stay_lines.append("{} {} 退房".format(_md(tend), checkout_t))

    # 接送: 日期時間 + 接/送起訖點 (ExtendValue JSON)
    transfer_lines = []
    for it in sorted(groups.get("接送") or [],
                     key=lambda x: (str(x.get("bk_date") or ""),
                                    str(x.get("start_time") or ""))):
        if isinstance(it, dict) and not _is_discount_item(it):
            transfer_lines.append(_transfer_line(it))

    # 交通: 品項 + 使用期間 (租車 ExtendValue=天數; 起日=BKDate)
    transport_lines = []
    for it in groups.get("交通") or []:
        if not isinstance(it, dict) or _is_discount_item(it):
            continue
        nm = str(it.get("pdname") or "").strip()
        if not nm:
            continue
        try:
            days = int(float(str(it.get("extend_value") or "").strip()))
        except ValueError:
            days = 1
        days = days if days > 0 else 1
        bk = str(it.get("bk_date") or "")
        seg = nm
        if bk:
            try:
                b0 = _date.fromisoformat(bk)
                b1 = b0 + _timedelta(days=days - 1)
                seg = ("{}~{} {}".format(_md(b0), _md(b1), nm) if b1 > b0
                       else "{} {}".format(_md(b0), nm))
            except (TypeError, ValueError):
                seg = "{} {}".format(_md(bk), nm)
        cnt = 0
        try:
            cnt = int(it.get("confirm_count") or 0)
        except (TypeError, ValueError):
            cnt = 0
        if cnt > 1:
            seg += " x{}".format(cnt)
        transport_lines.append(seg)

    # 逐日: 行程+接送 依 BKDate 排進 Dn; 折價列不進; 接送顯示起訖點
    day_items: dict = {}
    for g in ("行程", "接送"):
        for it in groups.get(g) or []:
            if not isinstance(it, dict) or _is_discount_item(it):
                continue
            n = _day_index(str(it.get("bk_date") or ""), tstart)
            if n < 1 or n > n_days:
                continue
            nm = str(it.get("pdname") or "")
            pv = str(it.get("cpname") or "")
            if g == "接送":
                short = _transfer_short(it)
                if short:
                    nm, pv = short, ""
            day_items.setdefault(n, []).append({
                "time": str(it.get("start_time") or ""),
                "name": nm, "provider": pv,
                "pdid": int(it.get("pdid") or 0)})
    days = []
    for n in range(1, n_days + 1):
        items = sorted(day_items.get(n) or [],
                       key=lambda x: (_time_key(x["time"]), x["name"]))
        days.append({"day": n, "date": (d0 + _timedelta(days=n - 1)).isoformat(),
                     "items": items})

    return {"dmid": int(demand.get("dmid") or 0),
            "contact": str(info.get("contact") or ""),
            "travel_start": tstart, "travel_end": str(tend),
            "nights": (d1 - d0).days, "days_count": n_days,
            "intro": "",
            "overview": {"stay": stay_lines, "transfers": transfer_lines,
                         "transport": transport_lines},
            "days": days,
            "notes": {"checkin": checkin_t, "checkout": checkout_t, "lines": []}}


def _plan_fill_photos(card: dict, pcfg: dict) -> None:
    """行程項目逐一抓詳情頁: 照片最多9張(九宮格) + 商品頁url + 座標/place_id -> map_url.

    平行(photo_workers)/上限(photo_max_items)/fail-soft: 單項失敗不擋卡片,
    無照片/無 place_id 的項目 respective 欄位留空.
    """
    from concurrent.futures import ThreadPoolExecutor

    from ..agent_tools import room_gallery_tools
    targets = [it for d in card.get("days") or [] for it in d.get("items") or []
               if int(it.get("pdid") or 0) > 0]
    targets = targets[:int(pcfg.get("photo_max_items", 8) or 8)]
    if not targets:
        return
    timeout = float(pcfg.get("photo_timeout_s", 6) or 6)
    workers = max(1, int(pcfg.get("photo_workers", 4) or 4))

    def _one(it):
        pdid = int(it["pdid"])
        url = "{}/product/item/?pdid={}".format(room_gallery_tools.BASE_URL, pdid)
        it["url"] = url  # 商品頁: 項目文字/照片點擊連結
        try:
            photos, place_id, coords, meet_desc = \
                room_gallery_tools.fetch_page_photos_and_place_id(url, timeout=timeout)
            if meet_desc:
                it["desc"] = meet_desc
            lat, lng = coords or (0.0, 0.0)
            if lat or lng:
                # 座標式 query: Maps app/網頁都穩定落到 pin; place_id 式在 app 內
                # 有時只開 app 首頁(2027-01-01 實測), 故座標優先.
                it["map_url"] = ("https://www.google.com/maps/search/"
                                 "?api=1&query={},{}".format(lat, lng))
            elif place_id:
                it["map_url"] = ("https://www.google.com/maps/search/"
                                 "?api=1&query_place_id=" + place_id)
            if photos:
                return photos[:9]  # 九宮格上限 9 張, 多餘省略
        except Exception as exc:  # noqa: BLE001 - 單一照片失敗不擋卡片
            print("[travel_agent] 計畫卡照片抓取失敗 pdid={}: {}".format(pdid, exc),
                  file=sys.stderr)
        return []

    with ThreadPoolExecutor(max_workers=workers) as ex:
        for it, phs in zip(targets, ex.map(_one, targets)):
            if phs:
                it["photos"] = phs


def _plan_json_parse(raw) -> dict | None:
    """LLM 輸出 -> 第一個 JSON 物件; 無 -> None."""
    s, e = str(raw or "").find("{"), str(raw or "").rfind("}")
    if s < 0 or e <= s:
        return None
    try:
        data = json.loads(str(raw)[s:e + 1])
    except (ValueError, TypeError):
        return None
    return data if isinstance(data, dict) else None


def _plan_fill_deterministic(card: dict) -> None:
    """確定性填補: intro/notes=reference 07 摘錄."""
    n = int(card.get("days_count") or 0)
    nights = int(card.get("nights") or 0)
    who = str(card.get("contact") or "").strip()
    head = "{} 您好, ".format(who) if who else ""
    card["intro"] = "{}共 {} 天 {} 夜, 行程如下 (可再調整)".format(head, n, nights)
    card["notes"]["lines"] = _plan_notes_excerpt()


def _plan_fill_llm(card: dict, ctx: dict, cfg: dict, limits: dict) -> None:
    """vLLM 產 intro/注意事項 (JSON); 成功欄位覆蓋確定性填補, 失敗不擋."""
    compact = json.dumps({
        "days": [{"day": d["day"], "date": d["date"],
                  "items": [{"time": i["time"], "name": i["name"],
                             "provider": i["provider"]} for i in d["items"]]}
                 for d in card.get("days") or []],
    }, ensure_ascii=False)
    user = _context_block(ctx, limits)
    user += "\n\n== 行程卡片骨架 (逐日已排項目) ==\n" + compact
    ref07 = _plan_notes_fulltext()
    if ref07:
        user += "\n\n== 入住須知全文 (注意事項摘錄用) ==\n" + ref07[:3000]
    system = _prompt_text(cfg, "plan_card_summary", _DEFAULT_PLAN_CARD_SUMMARY)
    data = _plan_json_parse(_llm_compose(system, user))
    if not data:
        return
    intro = str(data.get("intro") or "").strip()
    if intro:
        card["intro"] = intro[:200]
    notes = data.get("notes")
    if isinstance(notes, list):
        lines = [str(x).strip() for x in notes if str(x or "").strip()][:6]
        if lines:
            card["notes"]["lines"] = lines


def build_plan_card(ctx: dict, cfg: dict, *, force_fallback: bool = False) -> dict | None:
    """狀態1 計畫書輪播卡: 確定性骨架 + 照片 + LLM 潤飾 (vLLM 主路徑/確定性備援).

    無需求單商品/天數超過 limits.plan_card.max_days -> None (呼叫端降級文字計畫書)。
    """
    cfg = cfg or load_travel_config()
    limits = cfg.get("limits") or {}
    pcfg = limits.get("plan_card") or {}
    card = _plan_card_skeleton(ctx, pcfg)
    if card is None:
        return None
    _plan_fill_photos(card, pcfg)
    _plan_fill_deterministic(card)
    if pcfg.get("llm_summary", True) and not force_fallback:
        try:
            _plan_fill_llm(card, ctx, cfg, limits)
        except Exception as exc:  # noqa: BLE001 - LLM 失敗用確定性填補
            print("[travel_agent] 計畫卡 LLM 失敗, 用確定性填補: {}".format(exc),
                  file=sys.stderr)
    return card


# ---------- 狀態2: 行前通知卡 (最近行程日) ----------

_TRANSFER_NOTE_FILE = Path(__file__).resolve().parents[1] / "reference" / "接送說明.md"
_REF05_GLOB = "LineChatActions/question_class_rag/reference/05-*.md"
_HOTEL_NAMES = ("藍海風晴", "藍海天晴", "飛樂米")
_TRANSFER_SECTIONS = ("接機", "送機", "接船", "送船")


def _transfer_note_sections() -> dict:
    """reference/接送說明.md -> {段落名: 內文}; 無檔/解析失敗 -> {}."""
    try:
        text = _TRANSFER_NOTE_FILE.read_text(encoding="utf-8-sig")
    except OSError:
        return {}
    out: dict = {}
    cur, buf = "", []

    def _flush():
        if cur:
            body = "\n".join(buf).strip()
            if body:
                out[cur] = body

    for ln in text.splitlines():
        s = ln.strip()
        m = re.match(r"^#{2,3}\s*(" + "|".join(_TRANSFER_SECTIONS) + r")\s*$", s)
        if m:
            _flush()
            cur, buf = m.group(1), []
        elif s.startswith("#"):
            _flush()
            cur, buf = "", []
        elif cur:
            buf.append(ln)
    _flush()
    return out


def _transfer_note_key(typ: str, sp: str, ep: str, pdname: str) -> str:
    """接送列 -> 說明檔段落鍵 (接機/送機/接船/送船).

    地點含「機場」-> 機; 含「碼頭/船/港」-> 船; 其餘預設機.
    """
    typ = str(typ or "")
    direction = "接" if "接" in typ else ("送" if "送" in typ else "接")
    places = "{}{}{}".format(sp, ep, pdname or "")
    way = "船" if ("機場" not in places and re.search(r"碼頭|船|港", places)) else "機"
    return direction + way


def _hotel_locations() -> dict:
    """reference 05 -> {民宿名: {"addr": 地址, "map": google位置}}; 無檔 -> {}."""
    try:
        files = sorted(_REPO_ROOT.glob(_REF05_GLOB))
        if not files:
            return {}
        text = files[0].read_text(encoding="utf-8-sig")
    except OSError:
        return {}
    out: dict = {}
    for sec in re.split(r"(?m)^#\s+", text)[1:]:
        head, _, rest = sec.partition("\n")
        hotel = next((h for h in _HOTEL_NAMES if h in head), "")
        if not hotel:
            continue
        m = re.search(r"(?m)^地址[:：]\s*(.+?)\s*$", rest)
        g = re.search(r"(?m)^google\s*位置[:：]\s*(\S+)", rest)
        out[hotel] = {"addr": (m.group(1).strip() if m else ""),
                      "map": (g.group(1).strip() if g else "")}
    return out


def _notice_day_map(demand: dict) -> dict:
    """需求單 行程+接送 -> {date: [(group, 列)]}; 折價列/無日期列不進."""
    groups = demand.get("groups") or {}
    dm: dict = {}
    for gname in ("行程", "接送"):
        for it in groups.get(gname) or []:
            if not isinstance(it, dict) or _is_discount_item(it):
                continue
            bk = str(it.get("bk_date") or "")
            if bk:
                dm.setdefault(bk, []).append((gname, it))
    return dm


_NOTICE_DAY_RE = re.compile(r"D\s*(\d{1,2})", re.IGNORECASE)
# 明確日期: 6/6、6-6、6月6日、6月6 (前後不接數字, 避免誤抓電話/訂單編號)
_NOTICE_MD_RE = re.compile(
    r"(?<![\d/\-])(\d{1,2})\s*[月/\-/]\s*(\d{1,2})\s*日?(?![\d/\-])")


def notice_day_hint(question: str) -> dict:
    """從提問解析天數提示 (優先序: 明確日期 > 明天/後天 > D{n}).

    回 {"md": (月, 日)} / {"offset": 1|2} / {"day_num": n}; 沒有提示 -> {"offset": 0}.
    """
    q = str(question or "")
    m = _NOTICE_MD_RE.search(q)
    if m:
        mo, dy = int(m.group(1)), int(m.group(2))
        if 1 <= mo <= 12 and 1 <= dy <= 31:
            return {"md": (mo, dy)}
    if "後天" in q:
        return {"offset": 2}
    if "明天" in q or "明日" in q:
        return {"offset": 1}
    m = _NOTICE_DAY_RE.search(q)
    if m:
        n = int(m.group(1))
        if 1 <= n <= 60:
            return {"day_num": n}
    return {"offset": 0}


def _safe_date(ds: str):
    try:
        return _date.fromisoformat(str(ds))
    except (TypeError, ValueError):
        return None


def _nearest_notice_day(demand: dict, *, today=None, now_hm: str = "",
                        offset: int = 0, day_num: int = 0,
                        want_md: tuple | None = None) -> tuple:
    """從今天起算, 最近有項目的一天 -> (date, [(group, 列)], travel_start).

    offset>0: 從今天+offset 天起算 (明天=1); day_num>0: 取 >= 今天的第 n 個
    有項目日 (D{n}); date==起算日且未偏移時只算時間 >= now_hm 的列 (無時間的列
    保留); 濾完沒剩下就往後一天; 全部已過 -> ("", [], tstart).
    """
    today = today or _date.today()
    dm = _notice_day_map(demand)
    if not dm:
        return ("", [], "")
    info = demand.get("demand_info") or {}
    tstart = str(info.get("travel_start") or "") or min(dm)
    floor = today + _timedelta(days=offset) if offset else today
    if want_md:
        # 明確日期: 抓行程中月/日相同的一天 (優先 >= 今天); 找不到 -> 往後顺延邏輯
        cands = [ds for ds in sorted(dm)
                 if (lambda d: d and (d.month, d.day) == want_md)(
                     _safe_date(ds))]
        for ds in cands:
            if _safe_date(ds) and _safe_date(ds) >= today:
                pairs = sorted(dm[ds],
                               key=lambda ge: (_time_key(str(ge[1].get("start_time") or "")),
                                               str(ge[1].get("pdname") or "")))
                if pairs:
                    return (ds, pairs, tstart)
        if cands:
            ds = cands[0]
            pairs = sorted(dm[ds],
                           key=lambda ge: (_time_key(str(ge[1].get("start_time") or "")),
                                           str(ge[1].get("pdname") or "")))
            return (ds, pairs, tstart)
    seen = 0
    for ds in sorted(dm):
        try:
            d = _date.fromisoformat(ds)
        except (TypeError, ValueError):
            continue
        if d < floor:
            continue
        if day_num:
            seen += 1
            if seen < day_num:
                continue
        pairs = dm[ds]
        if ds == str(today) and not offset and not day_num and now_hm:
            pairs = [(g, it) for (g, it) in pairs
                     if not str(it.get("start_time") or "").strip()
                     or _time_key(it.get("start_time")) >= _time_key(now_hm)]
            if not pairs:
                continue
        pairs = sorted(pairs, key=lambda ge: (_time_key(str(ge[1].get("start_time") or "")),
                                              str(ge[1].get("pdname") or "")))
        return (ds, pairs, tstart)
    return ("", [], tstart)


def _depart_note(start_time: str, depart_min: int, arrive_min: int) -> str:
    """行程項目固定模板: 活動前 arrive_min 分鐘抵達集合地點,
    從民宿出發提前 depart_min 分鐘; 無時間 -> 通用句."""
    arrive_min = max(0, int(arrive_min or 0))
    arrive_txt = ("活動前 {} 分鐘".format(arrive_min) if arrive_min > 0
                  else "活動前")
    m = re.match(r"^(\d{1,2}):(\d{2})", str(start_time or "").strip())
    if not m or depart_min <= 0:
        return "建議預留交通時間, 並在使用 {}抵達集合地點與我們會合。".format(arrive_txt)
    total = (int(m.group(1)) * 60 + int(m.group(2)) - depart_min) % (24 * 60)
    dep = "{:0>2}:{:0>2}".format(total // 60, total % 60)
    return ("建議 {} 從民宿出發 (活動前 {} 分鐘), 並在{}抵達集合地點與我們會合。"
            .format(dep, depart_min, arrive_txt))


def _notice_fill_web(targets: list, ncfg: dict) -> None:
    """行程項目逐一抓詳情頁 -> 集合地點說明 + map_url (平行/fail-soft)."""
    if not targets:
        return
    from concurrent.futures import ThreadPoolExecutor

    from ..agent_tools import room_gallery_tools
    timeout = float(ncfg.get("web_timeout_s", 6) or 6)
    workers = max(1, int(ncfg.get("web_workers", 4) or 4))

    def _one(pair):
        it, blk = pair
        pdid = int(it.get("pdid") or 0)
        url = "{}/product/item/?pdid={}".format(room_gallery_tools.BASE_URL, pdid)
        try:
            _photos, place_id, coords, meet_desc = \
                room_gallery_tools.fetch_page_photos_and_place_id(url, timeout=timeout)
            if meet_desc:
                blk["place_text"] = meet_desc
            lat, lng = coords or (0.0, 0.0)
            if lat or lng:
                blk["map_url"] = ("https://www.google.com/maps/search/"
                                  "?api=1&query={},{}".format(lat, lng))
            elif place_id:
                blk["map_url"] = ("https://www.google.com/maps/search/"
                                  "?api=1&query_place_id=" + place_id)
        except Exception as exc:  # noqa: BLE001 - 單一項目失敗不擋卡片
            print("[travel_agent] 通知卡詳情頁抓取失敗 pdid={}: {}".format(pdid, exc),
                  file=sys.stderr)

    with ThreadPoolExecutor(max_workers=workers) as ex:
        list(ex.map(_one, targets))


def build_notice_card(ctx: dict, ncfg: dict, *, today=None, now_hm: str = "",
                      offset: int = 0, day_num: int = 0,
                      md: tuple | None = None) -> dict | None:
    """狀態2 行前通知卡: 最近行程日 -> 確定性 blocks; 無未來項目 -> None.

    區塊時序排列: 接送(說明檔 + 民宿位置) / 行程(出發前往通知 + 集合地點說明);
    行程項目另抓詳情頁補 place_text/map_url (fail-soft).
    """
    demand = ctx.get("demand")
    if not isinstance(demand, dict):
        return None
    ds, pairs, tstart = _nearest_notice_day(demand, today=today, now_hm=now_hm,
                                            offset=offset, day_num=day_num,
                                            want_md=md)
    if not ds or not pairs:
        return None
    notes = _transfer_note_sections()
    hotels = _hotel_locations()
    day_n = _day_index(ds, tstart) if tstart else 1
    title = "D{} {}".format(max(day_n, 1), _md(ds)).strip()
    blocks: list = []
    web_targets: list = []
    for gname, it in pairs:
        md, tm = _md(ds), str(it.get("start_time") or "").strip()
        if gname == "接送":
            typ, sp, ep = _transfer_ev_parts(it)
            if typ and sp and ep:
                seg = "{} {} {} {} 》 {}".format(typ, md, tm, sp, ep)
            else:
                seg = "{} {} {}".format(md, tm, str(it.get("pdname") or ""))
            nkey = _transfer_note_key(typ, sp, ep, str(it.get("pdname") or ""))
            blk = {"item": re.sub(r"\s{2,}", " ", seg).strip(),
                   "note": notes.get(nkey, ""),
                   "place_label": "民宿位置", "place_text": "", "map_url": ""}
            hotel = next((h for h in _HOTEL_NAMES if h in (sp + ep)), "")
            loc = hotels.get(hotel) or {}
            if hotel and (loc.get("addr") or loc.get("map")):
                blk["place_text"] = "{} {}".format(hotel, loc.get("addr") or "").strip()
                blk["map_url"] = loc.get("map") or ""
            blocks.append(blk)
        else:
            seg = "{} {} {}".format(md, tm, str(it.get("pdname") or ""))
            pv = str(it.get("cpname") or "").strip()
            if pv:
                seg += " ({})".format(pv)
            blk = {"item": re.sub(r"\s{2,}", " ", seg).strip(),
                   "note": _depart_note(tm, int(ncfg.get("depart_before_min", 60) or 60),
                                        int(ncfg.get("arrive_before_min", 30) or 30)),
                   "place_label": "集合地點", "place_text": "", "map_url": ""}
            blocks.append(blk)
            if int(it.get("pdid") or 0) > 0:
                web_targets.append((it, blk))
    _notice_fill_web(web_targets, ncfg)
    return {"dmid": int(demand.get("dmid") or 0), "day": max(day_n, 1),
            "date": ds, "title": title, "blocks": blocks}


# ---------- 狀態1/2: 計畫書 / 通知訊息 ----------

def _system_outline(ctx: dict, limits: dict, *, title: str) -> str:
    """模型暫停時的確定性後備: 直接整理背景資料重點."""
    lines = ["【{}】".format(title), ""]
    lines.append(_context_block(ctx, limits))
    lines.append("")
    lines.append("(模型暫停, 先給重點整理; 店員會再補充)")
    return "\n".join(lines).strip()


def _compose_state(state: TravelState, *, prompt_key: str, default_prompt: str,
                   outline_title: str) -> dict:
    """狀態1/2 共用流程: 收背景資料 -> LLM 撰寫; 失敗/force_fallback -> 系統整理."""
    cfg = state.get("cfg") or load_travel_config()
    if int(state.get("dmid") or 0) <= 0:
        # 無需求單: 計畫書/通知改請客人給訂單編號或入住日期 (視同人工)
        state["category"] = "manual"
        state["reply"] = str(cfg.get("need_dmid_reply") or _DEFAULT_NEED_DMID_REPLY)
        return state
    limits = cfg.get("limits") or {}
    question = str(state.get("question") or "").strip()
    ctx = collect_travel_context(question, int(state.get("dmid") or 0), cfg=cfg,
                                 other_demands=state.get("other_demands") or "")
    state["context"] = ctx
    block = _context_block(ctx, limits, question=question)
    reply = ""
    if not state.get("force_fallback"):
        try:
            reply = _llm_compose(_prompt_text(cfg, prompt_key, default_prompt), block)
        except Exception as exc:  # noqa: BLE001 - 模型掛掉走確定性整理
            print("[travel_agent] {} LLM 失敗, 改系統整理: {}".format(prompt_key, exc),
                  file=sys.stderr)
    state["reply"] = reply or _system_outline(ctx, limits, title=outline_title)
    return state


def node_plan(state: TravelState) -> dict:
    """狀態1: 寫旅遊計畫書 (dmid 需求單商品 / 型錄摘要 + 景點 -> LLM 組文) + 計畫卡."""
    state = _compose_state(state, prompt_key="plan", default_prompt=_DEFAULT_PLAN_PROMPT,
                           outline_title="旅遊計畫 (系統整理)")
    ctx = state.get("context") or {}
    if ctx.get("demand") and int(state.get("dmid") or 0) > 0:
        try:
            card = build_plan_card(ctx, state.get("cfg") or load_travel_config(),
                                   force_fallback=bool(state.get("force_fallback")))
            if card:
                state["plan_card"] = card
        except Exception as exc:  # noqa: BLE001 - 卡片失敗不擋文字計畫書
            print("[travel_agent] 計畫卡產生失敗, 降級文字計畫書: {}".format(exc),
                  file=sys.stderr)
    return state


def node_notice(state: TravelState) -> dict:
    """狀態2: 寫行程通知訊息 (文字) + 最近一天行前通知卡 (notice_card)."""
    state = _compose_state(state, prompt_key="notice", default_prompt=_DEFAULT_NOTICE_PROMPT,
                           outline_title="行程通知 (系統整理)")
    if int(state.get("dmid") or 0) > 0:
        cfg = state.get("cfg") or load_travel_config()
        ncfg = (cfg.get("limits") or {}).get("notice") or {}
        try:
            hint = notice_day_hint(state.get("question") or "")
            card = build_notice_card(state.get("context") or {}, ncfg,
                                     offset=int(hint.get("offset") or 0),
                                     day_num=int(hint.get("day_num") or 0),
                                     md=hint.get("md"))
            if card:
                state["notice_card"] = card
        except Exception as exc:  # noqa: BLE001 - 卡片失敗不擋文字通知
            print("[travel_agent] 通知卡產生失敗, 只用文字通知: {}".format(exc),
                  file=sys.stderr)
    return state


# ---------- 狀態3/4: 推薦 / 型錄 ----------

def _recommend_fallback(ctx: dict, limits: dict) -> str:
    """推薦的確定性後備: 各組前 3 筆列名."""
    groups = ctx.get("catalog") or {}
    lines = ["【推薦摘要 (系統整理)】"]
    for g in _GROUP_ORDER:
        rows = (groups.get(g) or [])[:3]
        if rows:
            lines.append("-- {} --".format(g))
            for r in rows:
                if isinstance(r, dict):
                    lines.append("  [{}] {} {}".format(
                        r.get("PDID"), r.get("CPName") or "", r.get("PDName") or ""))
    lines.append("")
    lines.append("(模型暫停, 先列各組前幾筆; 店員會再補充推薦)")
    return "\n".join(lines)


def node_recommend(state: TravelState) -> dict:
    """狀態3: LLM 行程/套裝推薦 (失敗 -> 各組前 3 筆系統摘要)."""
    cfg = state.get("cfg") or load_travel_config()
    limits = cfg.get("limits") or {}
    question = str(state.get("question") or "").strip()
    ctx = collect_travel_context(question, int(state.get("dmid") or 0), cfg=cfg,
                                 other_demands=state.get("other_demands") or "")
    state["context"] = ctx
    block = _context_block(ctx, limits, question=question)
    reply = ""
    if not state.get("force_fallback"):
        try:
            reply = _llm_compose(
                _prompt_text(cfg, "recommend", _DEFAULT_RECOMMEND_PROMPT), block)
        except Exception as exc:  # noqa: BLE001
            print("[travel_agent] 推薦 LLM 失敗, 改系統摘要: {}".format(exc),
                  file=sys.stderr)
    state["reply"] = reply or _recommend_fallback(ctx, limits)
    return state


def node_catalog(state: TravelState) -> dict:
    """狀態4: 確定性型錄清單 (可選 LLM 排版)."""
    cfg = state.get("cfg") or load_travel_config()
    limits = cfg.get("limits") or {}
    # 確定性清單 (+ limits.catalog_llm_polish 可開 LLM 排版)
    try:
        groups = product_api.group_products(product_api.fetch_all_products())
    except product_api.ProductError as exc:
        state["reply"] = "型錄查詢失敗: {}".format(exc)
        return state
    base = _catalog_listing(groups, limits)
    reply = ""
    if limits.get("catalog_llm_polish") and not state.get("force_fallback"):
        try:
            reply = _llm_compose(
                _prompt_text(cfg, "catalog", _DEFAULT_CATALOG_PROMPT), base)
        except Exception as exc:  # noqa: BLE001 - 排版失敗用確定性清單
            print("[travel_agent] 型錄排版 LLM 失敗, 用確定性清單: {}".format(exc),
                  file=sys.stderr)
    state["reply"] = reply or base
    return state


# ---------- 狀態6/7/8: 機票 / 船票 / 租車 知識問答 ----------

_DEFAULT_TRANSPORT_PROMPT = (
    "你是澎湖民宿的旅遊顧問, 根據『知識文件』回答客人關於機票/船票/租車的問題; "
    "文件裡沒有的就明說, 不要編造時刻與價格; 代訂由店員協助處理; LINE 友善純文字。")


def load_transport_note(category: str, limits: dict) -> str:
    """狀態6/7/8 知識檔: config/transport/<category>.md (檔名排序、截斷, fail-soft).

    空檔/不存在 -> "" (節點端改轉人工話術)。環境變數 TRAVEL_TRANSPORT_DIR 可覆寫目錄。
    """
    d = Path(os.environ.get("TRAVEL_TRANSPORT_DIR", _TRANSPORT_DIR))
    stem = _TRANSPORT_SOURCES.get(str(category or ""), "")
    if not d.is_dir() or not stem:
        return ""
    file_max = int(limits.get("transport_file_max_chars", 4000))
    parts = []
    total = 0
    total_max = int(limits.get("transport_total_max_chars", 8000))
    for pth in sorted(d.glob(stem + "*")):
        if not pth.is_file() or pth.suffix.lower() not in (".md", ".txt"):
            continue
        try:
            text = pth.read_text(encoding="utf-8-sig").strip()
        except OSError:
            continue
        if not text:
            continue
        text = text[:file_max]
        parts.append("[{}]\n{}".format(pth.name, text))
        total += len(text)
        if total >= total_max:
            break
    return "\n\n".join(parts)


def _rental_listing(groups: dict, limits: dict, dmid: int = 0) -> str:
    """租車產品價目 (狀態8): 交通組逐項探價; 有 dmid 再帶入旅客已租品項."""
    probe = int(limits.get("catalog_price_probe", 10))
    lines = []
    rows = (groups or {}).get("交通") or []
    if rows:
        lines.append("== 租車產品價目 ==")
        for i, r in enumerate(rows):
            if not isinstance(r, dict):
                continue
            pdid = int(r.get("PDID") or 0)
            cpid = r.get("CPID")
            line = "  [{}] {}".format(pdid, r.get("PDName") or "")
            if i < probe:
                try:
                    sp = _starting_price(product_api.fetch_price_table(
                        pdid, cpid=cpid, timeout=6.0))
                    if sp:
                        line += " — 每人起價 TWD {:,}".format(sp)
                except product_api.ProductError:
                    pass
            if r.get("DepPDName"):
                line += " ({})".format(r["DepPDName"])
            lines.append(line)
    if dmid > 0:
        try:
            dem = product_api.fetch_demand_products(dmid)
            drows = ((dem or {}).get("groups") or {}).get("交通") or []
            if drows:
                lines.append("== 旅客已租品項 (需求單 #{}) ==".format(dmid))
                for r in drows:
                    if isinstance(r, dict):
                        seg = "  {}".format(r.get("pdname") or "")
                        if r.get("cpname"):
                            seg += " ({})".format(r["cpname"])
                        lines.append(seg)
        except product_api.ProductError:
            pass
    return "\n".join(lines)


def node_transport_info(state: TravelState) -> dict:
    """狀態6/7/8: 機票/船票/租車 知識問答 (知識檔 + LLM; 失敗 -> 轉人工話術)."""
    cfg = state.get("cfg") or load_travel_config()
    limits = cfg.get("limits") or {}
    category = str(state.get("category") or "")
    question = str(state.get("question") or "").strip()
    note = load_transport_note(category, limits)
    if category == "rental":
        try:
            groups = product_api.group_products(product_api.fetch_all_products())
            rental = _rental_listing(groups, limits, int(state.get("dmid") or 0))
        except product_api.ProductError:
            rental = ""
        if rental:
            note = (note + "\n\n" + rental) if note else rental
    fallback = str((cfg.get("transport_replies") or {}).get(category)
                   or cfg.get("manual_reply") or _DEFAULT_MANUAL_REPLY)
    if not note:
        state["reply"] = fallback
        return state
    block = "== 知識文件 ==\n" + note
    if question:
        block += "\n\n== 客人提問 ==\n" + question
    reply = ""
    if not state.get("force_fallback"):
        try:
            reply = _llm_compose(
                _prompt_text(cfg, "transport", _DEFAULT_TRANSPORT_PROMPT), block)
        except Exception as exc:  # noqa: BLE001
            print("[travel_agent] transport LLM 失敗, 改轉人工話術: {}".format(exc),
                  file=sys.stderr)
    state["reply"] = reply or fallback
    return state


# ---------- 狀態5: 人工處理 ----------

def node_manual(state: TravelState) -> dict:
    """狀態5: 固定轉人工文字 (不叫模型); 文字可於 travel_agent.json manual_reply 調整."""
    cfg = state.get("cfg") or load_travel_config()
    state["reply"] = str(cfg.get("manual_reply") or _DEFAULT_MANUAL_REPLY)
    return state


# ---------- 狀態機組裝 ----------

def build_graph():
    """LangGraph StateGraph: classify -> (路由) -> 狀態1~8 -> END."""
    from langgraph.graph import END, StateGraph

    g = StateGraph(TravelState)
    g.add_node("classify", node_classify)
    g.add_node("plan", node_plan)
    g.add_node("notice", node_notice)
    g.add_node("recommend", node_recommend)
    g.add_node("catalog", node_catalog)
    g.add_node("transport", node_transport_info)
    g.add_node("manual", node_manual)
    g.set_entry_point("classify")
    g.add_conditional_edges("classify", route_after_classify,
                            {"plan": "plan", "notice": "notice",
                             "recommend": "recommend", "catalog": "catalog",
                             "transport": "transport", "manual": "manual"})
    for n in ("plan", "notice", "recommend", "catalog", "transport", "manual"):
        g.add_edge(n, END)
    return g.compile()


# ---------- 對外主函式 ----------

def run_detail(question: str, *, chat_text: str = "", dmid: int = 0,
               line_user_id: str = "", force_fallback: bool = False) -> dict:
    """執行旅遊顧問狀態機, 回傳:

    {"state": 狀態碼(1~8), "category": 分類id, "mode": "recommend|catalog",
     "reply": 回覆文字, "resolve": dmid 解析來源,
     "plan_card": 狀態1 且有需求單時的計畫書輪播卡 dict (其餘 None),
     "notice_card": 狀態2 且有未來行程時的行前通知卡 dict (其餘 None)}

    state: 1=計畫書 2=通知訊息 3=推薦 4=型錄 6=機票 7=船票 8=租車 5=人工。
    question 為空時以 chat_text 代用; force_fallback=True 全程確定性路徑。
    dmid 解析: 外來 dmid > 提問內 #編號 > line_user_id 反查需求單
    (排除取消/作廢, 取未來最近); 狀態1/2 無需求單 -> 請客人給訂單編號.
    """
    question = str(question or "").strip() or str(chat_text or "").strip()
    cfg = load_travel_config()
    dmid, other_note, resolve_info = _resolve_dmid(question, dmid, line_user_id)
    state: TravelState = {"question": question, "chat_text": str(chat_text or ""),
                          "dmid": dmid, "cfg": cfg,
                          "force_fallback": force_fallback,
                          "other_demands": other_note, "resolve": resolve_info}
    try:
        result = build_graph().invoke(state)
    except Exception as exc:  # noqa: BLE001 - 圖失敗 -> 關鍵字分類 + 人工後備
        print("[travel_agent] 狀態機失敗: {}".format(exc), file=sys.stderr)
        try:
            category = classify_by_keywords(question, cfg)
        except Exception:  # noqa: BLE001
            category = "manual"
        return {"state": _STATE_BY_CATEGORY.get(category, 5), "category": category,
                "mode": "", "resolve": resolve_info,
                "reply": "[travel agent 執行失敗] {}\n\n{}".format(
                    exc, cfg.get("manual_reply") or _DEFAULT_MANUAL_REPLY)}
    category = str(result.get("category") or "manual")
    reply = str(result.get("reply") or "").strip()
    if not reply:
        reply = str(cfg.get("manual_reply") or _DEFAULT_MANUAL_REPLY)
    return {"state": _STATE_BY_CATEGORY.get(category, 5), "category": category,
            "mode": str(result.get("mode") or ""), "resolve": resolve_info,
            "reply": reply, "plan_card": result.get("plan_card"),
            "notice_card": result.get("notice_card")}


def run(question: str, *, chat_text: str = "", dmid: int = 0,
        line_user_id: str = "", force_fallback: bool = False) -> str:
    """執行旅遊顧問狀態機, 回傳回覆文字 (run_detail 的 reply 欄位)."""
    return run_detail(question, chat_text=chat_text, dmid=dmid,
                      line_user_id=line_user_id,
                      force_fallback=force_fallback)["reply"]


def main(argv=None):
    import argparse
    from uPenghu_mgr.libs.envfile import load_env_file
    load_env_file()
    ap = argparse.ArgumentParser(
        description="旅遊顧問 agent (分類 -> 計畫書/通知/型錄推薦/人工)")
    ap.add_argument("--question", default="", help="客人提問")
    ap.add_argument("--chat-text", default="", help="可選: 整段聊天紀錄")
    ap.add_argument("--dmid", type=int, default=0, help="可選: 需求單編號 (狀態1/2 脈絡)")
    ap.add_argument("--line-user-id", default="", help="可選: LINE userId (dmid 未給時反查需求單)")
    ap.add_argument("--fallback", action="store_true", help="跳過 LLM, 全程確定性路徑")
    ap.add_argument("--show-state", action="store_true", help="stderr 印出狀態/分類/模式")
    args = ap.parse_args(argv)
    question = args.question or args.chat_text
    if not str(question).strip():
        ap.error("--question 或 --chat-text 至少給一個")
    out = run_detail(question, chat_text=args.chat_text, dmid=args.dmid,
                     line_user_id=args.line_user_id, force_fallback=args.fallback)
    if args.show_state:
        print("[state={} category={} mode={}]".format(
            out["state"], out["category"], out["mode"]), file=sys.stderr)
    print(out["reply"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
