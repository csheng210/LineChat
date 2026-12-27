"""formats/flex_booking_confirm_card.py - 訂單確認 Flex 卡片(room_booking_agent 狀態2)。

room_booking_agent 狀態2(訂單確認摘要)專用: 用結構化訂單資料(order dict)算繪卡片,
footer 放「確認訂單」「我在想想」兩個按鈕(message action: 客人點選後 LINE 以該文字
發送訊息, 走既有 webhook 流程):
    確認訂單 -> "線上訂房, 我確認訂購" (肯定語+訂單確認標記 -> 狀態3 執行訂購)
    我在想想 -> "線上訂房, 先取消, 我在想想" (否定語 -> agent 不下訂)

    header: 訂單確認
    body:   旅客 / 手機 / 訂房內容(逐日 日期+房型; order.prices 有資料時附價格;`n            order.promotion 有優惠時附 小計/優惠/總價)
    footer: [確認] [取消]

render() 介面與 formats/ 其他模組一致: render(text, *, order=..., **kwargs)。
order 空(或無任何可顯示欄位)回 None, 呼叫端降級通用卡片。
"""
from __future__ import annotations

from formats import clean_display_text

_TITLE = "訂單確認"
_HEADER_COLOR = "#1a7f6b"
_ROW_SIZE = "lg"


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
    """order['prices'] 價格欄位 -> 'NT$2,500'; 無價格回 ''。"""
    if not isinstance(p, dict):
        return ""
    raw = str(p.get("price") or "").replace(",", "").strip()
    if not raw.isdigit():
        return ""
    return f"NT${int(raw):,}"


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


def _price_total(prices: list) -> int:
    """價格欄位加總(無優惠時『合計』顯示用)。"""
    total = 0
    for p in prices or []:
        if isinstance(p, dict):
            raw = str(p.get("price") or "").replace(",", "").strip()
            if raw.isdigit():
                total += int(raw)
    return total


def _order_lines(order: dict) -> list:
    """order dict -> 顯示列文字清單(旅客/手機; 日期分組房間; 合計/優惠/最終價格)。"""
    lines = []
    name = str(order.get("guest_name") or "").strip()
    phone = str(order.get("guest_phone") or "").strip()
    if name:
        lines.append(f"旅客: {_to_trad(name)}")
    if phone:
        lines.append(f"手機: {phone}")
    prices = [p for p in order.get("prices") or [] if isinstance(p, dict)]
    price_map = {}
    for p in prices:
        price_map.setdefault((str(p.get("date") or ""), str(p.get("room") or "")), p)
    for r in order.get("rooms") or []:
        if not isinstance(r, dict):
            continue
        d = str(r.get("date") or "").strip()
        names = [str(n).strip() for n in (r.get("room_names") or []) if str(n).strip()]
        if not d and not names:
            continue
        lines.append(f"{d}:")
        for n in names:
            pt = _price_text(price_map.get((d, n)))
            nn = _to_trad(n)
            lines.append(f"  {nn}: {pt}" if pt else f"  {nn}")
        lines.append("　")  # 日期群組間隔(全形空格)
    promo = order.get("promotion") or {}
    promo_on = isinstance(promo, dict) \
        and bool(promo.get("applied") and promo.get("discount_total"))
    if price_map or promo_on:
        if promo_on:
            lines.append(f"合計: NT${int(promo.get('base_total') or 0):,}")
            lines.append("——")
            lines.append(f"適用優惠方案: {_to_trad(_promo_desc(promo))}")
            lines.append(f"優惠減價: -NT${int(promo.get('discount_total') or 0):,}")
            lines.append(f"最終價格: NT${int(promo.get('final_total') or 0):,}")
        else:
            lines.append(f"合計: NT${_price_total(prices):,}")
    while lines and lines[-1] == "　":
        lines.pop()
    return lines


def build_flex(text, *, guest_name: str = "", order: dict | None = None, **_ignored) -> dict | None:
    """訂單資料 -> Flex bubble(order 無可顯示欄位回 None)。"""
    order = order if isinstance(order, dict) else {}
    lines = _order_lines(order)
    if not lines:
        return None
    body_contents = [{"type": "text", "text": ln, "size": _ROW_SIZE,
                      "wrap": True, "color": "#333333"} for ln in lines]
    buttons = [
        {"type": "button", "style": "primary",
         "action": {"type": "message", "label": "確認訂單",
                    "text": "線上訂房, 我確認訂購"}},
        {"type": "button", "style": "secondary",
         "action": {"type": "message", "label": "我在想想",
                    "text": "線上訂房, 先取消, 我在想想"}},
    ]
    bubble = {
        "type": "bubble",
        "header": {"type": "box", "layout": "vertical", "spacing": "sm",
                   "backgroundColor": _HEADER_COLOR, "paddingAll": "12px",
                   "contents": [{"type": "text", "text": _TITLE, "size": "md",
                                 "weight": "bold", "color": "#ffffff"}]},
        "body": {"type": "box", "layout": "vertical", "spacing": "sm",
                 "paddingAll": "12px", "contents": body_contents},
        "footer": {"type": "box", "layout": "vertical", "spacing": "sm",
                   "contents": buttons},
    }
    who = f"{guest_name} " if str(guest_name or "").strip() else ""
    return {"altText": f"{who}{_TITLE}", "contents": bubble}


def render(text, **kwargs):
    """formats/ 統一介面: 訂單資料 -> LINE flex 訊息 dict; 失敗回 None。"""
    try:
        flex = build_flex(clean_display_text(text), **kwargs)
    except Exception:
        return None
    if not flex:
        return None
    return {"type": "flex", "altText": flex["altText"],
            "contents": flex["contents"]}
