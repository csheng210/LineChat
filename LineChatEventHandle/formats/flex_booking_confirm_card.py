"""formats/flex_booking_confirm_card.py - 訂單確認 Flex 卡片(room_booking_agent 狀態2)。

room_booking_agent 狀態2(訂單確認摘要)專用: 用結構化訂單資料(order dict)算繪卡片,
footer 放「確認訂單」「我在想想」兩個按鈕(message action: 客人點選後 LINE 以該文字
發送訊息, 走既有 webhook 流程):
    確認訂單 -> "線上訂房, 我確認訂購" (肯定語+訂單確認標記 -> 狀態3 執行訂購)
    我在想想 -> "線上訂房, 先取消, 我在想想" (否定語 -> agent 不下訂)

    header: 訂單確認
    body:   旅客 / 手機 / 訂房內容(逐日 日期+房型)
    footer: [確認] [取消]

render() 介面與 formats/ 其他模組一致: render(text, *, order=..., **kwargs)。
order 空(或無任何可顯示欄位)回 None, 呼叫端降級通用卡片。
"""
from __future__ import annotations

from formats import clean_display_text

_TITLE = "訂單確認"
_HEADER_COLOR = "#1a7f6b"
_ROW_SIZE = "lg"


def _order_lines(order: dict) -> list:
    """order dict -> 顯示列文字清单(旅客/手機/逐日房間)。"""
    lines = []
    name = str(order.get("guest_name") or "").strip()
    phone = str(order.get("guest_phone") or "").strip()
    if name:
        lines.append(f"旅客: {name}")
    if phone:
        lines.append(f"手機: {phone}")
    for r in order.get("rooms") or []:
        if not isinstance(r, dict):
            continue
        names = "、".join(str(n).strip() for n in (r.get("room_names") or []) if str(n).strip())
        d = str(r.get("date") or "").strip()
        if names or d:
            lines.append(f"{d}  {names}".strip())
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
