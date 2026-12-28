"""promotion_tools.py -- 優惠方案套用(訂房狀態2 確認前; 明細+規則問模型).

config/promotions.json 記錄優惠規則(逐條 id/name/描述/天數條件/折數)。
apply_promotions() 把訂單明細(逐日逐房價格, 來自空房查詢)與規則組成提示詞問
模型, 得每間房適用的規則與可折金額; 小計由本地逐日價格加總(確定性), 最終總價
= 小計 - 總折數。模型失敗/輸出無法解析 -> applied=False(fail-open: 確認摘要
只顯示原價, 不挡訂房流程)。

apply_promotions(rooms, prices) 回傳:
    {"applied": bool,            # 有折到(discount_total > 0)
     "base_total": int,          # 小計(逐日逐房價格加總, TWD)
     "discount_total": int,      # 總折數
     "final_total": int,         # 優惠後總價 = base_total - discount_total
     "details": [{"room", "rule_id", "rule_name", "nights", "discount"}],
     "note": "", "error": ""}    # error: 模型失敗原因(applied=False 時)

rule_discounts(rooms, prices) 為確定性折價路徑(無 LLM): 逐房連續晚數套規則,
回傳 [{"room", "rule_id", "rule_name", "qty", "discount", "bk_date"}],
供 LINE 建單(line_demand_insert)過帳「續住優惠」。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from ..libs.llm import build_llm

_PROMOTIONS_FILE = Path(__file__).resolve().parents[1] / "config" / "promotions.json"

_PROMPT_SYSTEM = (
    "你是民宿訂房優惠計算助理。根據『優惠規則』計算『訂房明細』的可折金額。\n"
    "規則:\n"
    "1. 每間房各自判斷適用哪條規則(晚數 = 該房有計價的連續入住天數);\n"
    "   日期不連續或天數不符合任何規則 -> 該房不折(details 給 rule_id 空字串)。\n"
    "2. 小計(base_total)已给定, 以它為準; 折數以『每間每晚』為單位計算。\n"
    "3. 只輸出一行 JSON, 不要其他文字:\n"
    '{"details": [{"room": "房名", "rule_id": "規則id或空字串", '
    '"rule_name": "規則名或空字串", "nights": 晚數, "discount": 折數}],\n'
    ' "discount_total": 總折數, "note": "20字以内說明"}\n'
)


def load_promotions(path=None) -> dict:
    """優惠規則檔 -> dict; 讀取失敗拋例外(呼叫端處理)。"""
    p = Path(path) if path else _PROMOTIONS_FILE
    return json.loads(p.read_text(encoding="utf-8"))


def _money(v) -> int:
    """價格字數/整數 -> 整數 TWD; 非數字回 0。"""
    raw = str(v or "").replace(",", "").strip()
    return int(raw) if raw.isdigit() else 0


def room_night_details(rooms, prices) -> list:
    """訂單明細 + 空房查詢價格 -> 逐房計價清單(小計計算/提示詞共用)。

    rooms:  [{"date": "YYYY-MM-DD", "room_names": [...]}]
    prices: [{"date", "room", "price", "price_name"}] (空房查詢匹配列價格)
    回傳 [{"room", "dates": [...], "nights": [{"date", "price"}],
           "nights_count", "consecutive", "subtotal"}] (只含有計價的夜)。
    """
    price_map = {}
    for p in prices or []:
        if isinstance(p, dict):
            price_map.setdefault((str(p.get("date") or ""), str(p.get("room") or "")), p)
    per_room: dict = {}
    order: list = []
    for r in rooms or []:
        if not isinstance(r, dict):
            continue
        d = str(r.get("date") or "").strip()
        for n in r.get("room_names") or []:
            n = str(n).strip()
            if not d or not n:
                continue
            key = n
            if key not in per_room:
                per_room[key] = []
                order.append(key)
            per_room[key].append((d, n))
    out = []
    for room in order:
        nights, seen = [], set()
        for d, _n in sorted(per_room[room]):
            if d in seen:
                continue
            seen.add(d)
            price = _money((price_map.get((d, room)) or {}).get("price"))
            if price > 0:
                nights.append({"date": d, "price": price})
        if not nights:
            continue
        ds = [_dt_date(n["date"]) for n in nights]
        consecutive = len(ds) > 1 and all(
            (b - a).days == 1 for a, b in zip(ds, ds[1:]))
        out.append({"room": room,
                    "nights": nights,
                    "nights_count": len(nights),
                    "consecutive": consecutive,
                    "subtotal": sum(n["price"] for n in nights)})
    return out


def _dt_date(iso: str):
    import datetime as _dt
    try:
        return _dt.date.fromisoformat(str(iso))
    except ValueError:
        return _dt.date.min


def _match_rule(promos: dict, nights: int):
    """(規則檔, 晚數) -> 符合的規則 (min_nights <= 晚數 <= max_nights; max 可為 null=不上限)。"""
    for rule in (promos or {}).get("rules") or []:
        if not isinstance(rule, dict):
            continue
        lo = _money(rule.get("min_nights"))
        hi = rule.get("max_nights")
        hi = _money(hi) if hi is not None else None
        if nights >= lo and (hi is None or nights <= hi):
            return rule
    return None


def rule_discounts(rooms, prices) -> list:
    """明細+規則 -> 確定性折價列 (無 LLM; LINE 建單用)。

    rooms/prices 結構同 room_night_details。回傳
    [{"room", "rule_id", "rule_name", "qty", "discount", "bk_date"}]:
      - 只取連續入住 >= 2 晚且符合規則的房;
      - qty = 同日同房名最大出現數(間數);
      - discount = 每間每晚折數 x 折價夜數 x qty (兩晚規則跳過第一晚 ->
        300x1; 四晚規則 -> 300x4); per = 每間每晚折數, nights = 折價夜數
        (建單端以 Price=-per, ConfirmCount=nights x qty 入帳);
      - bk_date = 被折夜日期 (skip_first_night -> 第二晚; 否則第一晚)。
    """
    details = room_night_details(rooms, prices)
    if not details:
        return []
    promos = load_promotions()
    per_date: dict = {}
    for r in rooms or []:
        if not isinstance(r, dict):
            continue
        d = str(r.get("date") or "").strip()
        for n in r.get("room_names") or []:
            n = str(n).strip()
            if d and n:
                per_date.setdefault(n, {}).setdefault(d, 0)
                per_date[n][d] += 1
    out = []
    for d in details:
        if not d["consecutive"] or d["nights_count"] < 2:
            continue
        rule = _match_rule(promos, d["nights_count"])
        if rule is None:
            continue
        per = _money(rule.get("discount_per_room_per_night"))
        if per <= 0:
            continue
        skip = int(bool(rule.get("skip_first_night")))
        disc_nights = d["nights_count"] - skip
        if disc_nights <= 0:
            continue
        qty = max(per_date.get(d["room"], {}).values() or [1]) or 1
        out.append({"room": d["room"],
                    "rule_id": str(rule.get("id") or ""),
                    "rule_name": str(rule.get("name") or ""),
                    "qty": int(qty),
                    "per": per,
                    "nights": disc_nights,
                    "discount": per * disc_nights * int(qty),
                    "bk_date": d["nights"][skip]["date"]})
    return out


def _parse_llm_json(raw: str):
    """模型輸出 -> dict(容忍圍欄/前后文字; 取第一個 { 到最後一個 }); 失敗回 None。"""
    s, e = str(raw or "").find("{"), str(raw or "").rfind("}")
    if s < 0 or e <= s:
        return None
    try:
        data = json.loads(str(raw)[s:e + 1])
    except (json.JSONDecodeError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _llm_text(resp) -> str:
    content = getattr(resp, "content", "")
    if isinstance(content, list):
        content = "".join(str(b.get("text", "")) if isinstance(b, dict) else str(b)
                          for b in content)
    return str(content or "")


def apply_promotions(rooms, prices, *, llm=None) -> dict:
    """明細+規則問模型 -> 優惠結果 dict(見模組 docstring); 模型失敗 fail-open。"""
    details = room_night_details(rooms, prices)
    base_total = sum(d["subtotal"] for d in details)
    result = {"applied": False, "base_total": base_total, "discount_total": 0,
              "final_total": base_total, "details": [], "note": "", "error": ""}
    if not details or base_total <= 0:
        return result
    try:
        promos = load_promotions()
    except Exception as exc:  # noqa: BLE001 - 規則檔壞掉 -> fail-open
        result["error"] = f"優惠規則載入失敗: {exc}"
        return result
    lines = []
    for d in details:
        nights_txt = "; ".join(f"{n['date']} NT${n['price']:,}" for n in d["nights"])
        flag = "連續" if d["consecutive"] else "非連續"
        lines.append(f"- {d['room']}: {nights_txt} "
                     f"(共 {d['nights_count']} 晚, {flag}, 小計 NT${d['subtotal']:,})")
    user = ("=== 訂房明細(逐日逐房價格, TWD) ===\n" + "\n".join(lines)
            + f"\n小計(base_total): NT${base_total:,}\n"
            + "=== 優惠規則 ===\n" + json.dumps(promos.get("rules") or [],
                                                ensure_ascii=False))
    try:
        model = llm or build_llm()
        resp = model.invoke([("system", _PROMPT_SYSTEM), ("user", user)])
        data = _parse_llm_json(_llm_text(resp))
    except Exception as exc:  # noqa: BLE001 - 模型失敗 -> fail-open, 摘要只顯示原價
        result["error"] = f"優惠計算模型失敗: {exc}"
        return result
    if data is None:
        result["error"] = "優惠計算模型輸出無法解析"
        return result
    discount = data.get("discount_total")
    discount = _money(discount) if isinstance(discount, (int, float, str)) else 0
    discount = max(0, min(discount, base_total))  # 夾住: 不超過小計/不為負
    rows = []
    for item in data.get("details") or []:
        if not isinstance(item, dict):
            continue
        rows.append({"room": str(item.get("room") or "").strip(),
                     "rule_id": str(item.get("rule_id") or "").strip(),
                     "rule_name": str(item.get("rule_name") or "").strip(),
                     "nights": _money(item.get("nights")) or 0,
                     "discount": max(0, _money(item.get("discount")))})
    result["details"] = rows
    result["discount_total"] = discount
    result["final_total"] = base_total - discount
    result["applied"] = discount > 0
    result["note"] = str(data.get("note") or "").strip()
    return result
