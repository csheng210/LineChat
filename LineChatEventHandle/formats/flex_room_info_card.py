"""formats/flex_room_info_card.py - 房間資訊輪播卡片(room_query_info_agent 狀態4)。

room_query_info_agent 狀態4(查詢房間資訊)專用: 用結構化房間資料(rooms list)算繪
左右滑動 carousel, 每張卡:
    header: AI客服回覆
    body:   一張房間代表照片 + 房名 + 旺季價格(平日/假日)
    footer: 「我要訂這間」message 按鈕(發出「我要線上訂房 {房名}」)+`n          「更多房間資訊」uri 按鈕 -> 該房詳情頁 /product/item/?pdid=N
最後附加一張「更多房間資訊」卡(按鈕連 Gallery 首頁; 沒有 gallery_url 則不加)。
rooms 空 -> None, 呼叫端降級通用卡片。

render() 介面與 formats/ 其他模組一致:
    render(text, *, rooms=[...], gallery_url=..., note=..., **kwargs)。
"""
from __future__ import annotations

from formats import clean_display_text
from formats import flex_general_card as _general

_TITLE = _general._TITLE
_HEADER_COLOR = _general._HEADER_COLOR
_MORE_LABEL = "更多房間資訊"


def _money(v) -> str:
    s = str(v or "").strip()
    if not s.isdigit():
        return ""
    n = int(s)
    return f"NT${n:,}"


def _price_line(r: dict) -> str:
    w, h = _money(r.get("price_weekday")), _money(r.get("price_holiday"))
    if w and h:
        return f"旺季 平日 {w} / 假日 {h}"
    if w or h:
        return f"旺季 {w or h}"
    return "價格請來電/線上詢問"


def _room_bubble(r: dict) -> dict | None:
    name = str(r.get("name") or "").strip()
    if not name:
        return None
    body = []
    photo = str(r.get("photo_url") or "").strip()
    if photo:
        body.append({"type": "image", "url": photo, "size": "full",
                     "aspectRatio": "20:13", "aspectMode": "cover"})
    body.append({"type": "text", "text": name, "size": "lg", "weight": "bold",
                 "wrap": True, "color": "#333333"})
    body.append({"type": "text", "text": _price_line(r), "size": "md",
                 "wrap": True, "color": "#555555"})
    footer = []
    # 「我要訂這間」: message action, 客人點選後以客人身分發出
    # 「我要線上訂房 {房名}」-> 走既有「線上訂房」分類 -> room_booking_agent
    if name:
        footer.append({"type": "button", "style": "primary",
                       "action": {"type": "message", "label": "我要訂這間",
                                  "text": f"我要線上訂房 {name}"}})
    detail = str(r.get("detail_url") or "").strip()
    if detail:
        footer.append({"type": "button", "style": "secondary",
                       "action": {"type": "uri", "label": _MORE_LABEL, "uri": detail}})
    return {
        "type": "bubble",
        "header": {"type": "box", "layout": "vertical", "spacing": "sm",
                   "backgroundColor": _HEADER_COLOR, "paddingAll": "12px",
                   "contents": [{"type": "text", "text": _TITLE, "size": "md",
                                 "weight": "bold", "color": "#ffffff"}]},
        "body": {"type": "box", "layout": "vertical", "spacing": "sm",
                 "paddingAll": "12px", "contents": body},
        "footer": ({"type": "box", "layout": "vertical", "spacing": "sm",
                    "contents": footer} if footer else None),
    }


def _more_bubble(gallery_url: str, note: str) -> dict | None:
    url = str(gallery_url or "").strip()
    if not url:
        return None
    body = [{"type": "text", "text": "想看更多房間資訊嗎?", "size": "lg",
             "wrap": True, "color": "#333333"}]
    if str(note or "").strip():
        body.append({"type": "text", "text": str(note).strip(), "size": "sm",
                     "wrap": True, "color": "#888888"})
    return {
        "type": "bubble",
        "header": {"type": "box", "layout": "vertical", "spacing": "sm",
                   "backgroundColor": _HEADER_COLOR, "paddingAll": "12px",
                   "contents": [{"type": "text", "text": _TITLE, "size": "md",
                                 "weight": "bold", "color": "#ffffff"}]},
        "body": {"type": "box", "layout": "vertical", "spacing": "sm",
                 "paddingAll": "12px", "contents": body},
        "footer": {"type": "box", "layout": "vertical", "spacing": "sm",
                   "contents": [{"type": "button", "style": "secondary",
                                 "action": {"type": "uri", "label": _MORE_LABEL,
                                            "uri": url}}]},
    }


def build_flex(text, *, rooms: list | None = None, gallery_url: str = "",
               note: str = "", guest_name: str = "", **_ignored) -> dict | None:
    """rooms -> carousel(房間卡 + 最後一張更多房間資訊卡); rooms 空回 None。"""
    bubbles = []
    for r in rooms or []:
        if isinstance(r, dict):
            b = _room_bubble(r)
            if b:
                bubbles.append(b)
    if not bubbles:
        return None
    more = _more_bubble(gallery_url, note)
    if more:
        bubbles.append(more)
    who = f"{guest_name} " if str(guest_name or "").strip() else ""
    return {"altText": f"{who}{_TITLE}",
            "contents": {"type": "carousel", "contents": bubbles}}


def render(text, **kwargs):
    """formats/ 統一介面: 房間資料 -> LINE flex 訊息 dict; 失敗回 None。"""
    try:
        flex = build_flex(clean_display_text(text), **kwargs)
    except Exception:
        return None
    if not flex:
        return None
    return {"type": "flex", "altText": flex["altText"],
            "contents": flex["contents"]}