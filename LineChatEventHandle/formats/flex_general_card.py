"""formats/flex_general_card.py - 通用 Flex 卡片: AI客服回覆 + 聯絡我們按鈕。

任何分類的參考內容/建議回覆文字都能套用:
    header: [AI客服回覆](有 guest_name 時加副標)
    body:   回覆內容文字
    footer: 「聯絡我們」按鈕(uri: contact_urls 有該民宿/ default 網址; 無則退回 message action)

render() 介面與 formats/ 其他模組一致: render(text, **kwargs) -> {"type":"flex",...} | None。
"""
from __future__ import annotations

from formats import clean_display_text
from formats.flex_room_card import _lookup_url, _with_stay

_TITLE = "AI客服回覆"
_CONTACT_LABEL = "聯絡我們"
_HEADER_COLOR = "#1a7f6b"


def _lookup_contact(mapping, name: str) -> str:
    """{民宿名/ default: 網址} 查詢: 精確 -> 互相包含 -> "default"。"""
    m = mapping or {}
    n = str(name or "").strip()
    if n:
        u = str(m.get(n) or "").strip()
        if u:
            return u
        for k, v in m.items():
            k, v = str(k or "").strip(), str(v or "").strip()
            if k and k != "default" and v and (k in n or n in k):
                return v
    return str(m.get("default") or "").strip()


def build_flex(text, *, guest_name: str = "", hotel_name: str = "",
               contact_urls: dict | None = None, booking_urls: dict | None = None,
               checkin: str = "", checkout: str = "", **_ignored) -> dict | None:
    """回覆文字 -> Flex bubble(無文字回 None)。

    booking_urls/checkin/checkout: 該民宿有訂房網址時, footer 加「線上訂房」uri
    按鈕(帶入住/離開日期)置於「聯絡我們」之前。
    """
    body_text = str(text or "").strip()
    if not body_text:
        return None
    url = _lookup_contact(contact_urls, hotel_name)
    buttons = []
    book_url = _lookup_url(booking_urls, hotel_name)
    if book_url:
        buttons.append({"type": "button", "style": "primary",
                        "action": {"type": "uri", "label": "線上訂房",
                                   "uri": _with_stay(book_url, checkin, checkout)}})
    contact_style = "secondary" if book_url else "primary"
    if url:
        buttons.append({"type": "button", "style": contact_style,
                        "action": {"type": "uri", "label": _CONTACT_LABEL, "uri": url}})
    else:
        buttons.append({"type": "button", "style": contact_style,
                        "action": {"type": "message", "label": _CONTACT_LABEL,
                                   "text": _CONTACT_LABEL}})
    header_contents = [
        {"type": "text", "text": _TITLE, "size": "md", "weight": "bold",
         "color": "#ffffff"},
    ]
    if str(guest_name or "").strip():
        header_contents.append({"type": "text",
                                "text": str(guest_name).strip(), "size": "xs",
                                "color": "#ffffffcc"})
    bubble = {
        "type": "bubble",
        "header": {"type": "box", "layout": "vertical", "spacing": "sm",
                   "backgroundColor": _HEADER_COLOR, "paddingAll": "12px",
                   "contents": header_contents},
        "body": {"type": "box", "layout": "vertical", "spacing": "sm",
                 "paddingAll": "12px", "contents": [
                     {"type": "text", "text": body_text, "size": "lg",
                      "wrap": True, "color": "#333333"}]},
        "footer": {"type": "box", "layout": "vertical", "spacing": "sm",
                   "contents": buttons},
    }
    who = f"{guest_name} " if str(guest_name or "").strip() else ""
    return {"altText": f"{who}{_TITLE}", "contents": bubble}


def render(text, **kwargs):
    """formats/ 統一介面: 文字 -> LINE flex 訊息 dict; 失敗回 None。"""
    try:
        flex = build_flex(clean_display_text(text), **kwargs)
    except Exception:
        return None
    if not flex:
        return None
    return {"type": "flex", "altText": flex["altText"],
            "contents": flex["contents"]}
