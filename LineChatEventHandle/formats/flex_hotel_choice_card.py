"""formats/flex_hotel_choice_card.py - 民宿選擇題輪播卡片(room_query_info_agent ask_hotel)。

room_query_info_agent 狀態3/4 缺民宿名時: 回覆「請問你想查詢哪一家民宿呢?」,
三家民宿各一頁(左右滑動 carousel), 每頁: 外觀照(FLEX_IMAGE_URLS hero,
與位置輪播卡片 flex_position_card 同源) + 民宿名稱 + 一顆按鈕(message action:
客人點選後 LINE 以該文字發送訊息, 走既有 webhook 流程 -> 分類護欄釘回第 2 類)。
按鈕文字依 ask_kind 區分流程:
    vacancy(查空房) -> 查詢{民宿}空房
    rooms(房間資訊) -> 看{民宿}房間資訊
無 https 外觀照的民宿用色塊標頭代替(避免破圖)。

render() 介面與 formats/ 其他模組一致: render(text, *, ask_kind=..., **kwargs)。
"""
from __future__ import annotations

from formats import clean_display_text
from formats import flex_general_card as _general
from formats.flex_room_card import _lookup_url

_TITLE = _general._TITLE
_HEADER_COLOR = _general._HEADER_COLOR
_HOTELS = ("藍海風晴", "藍海天晴", "飛樂米")
# 三家民宿各用自己的按鈕文字色(secondary 樣式)。注意: LINE Flex button 區塊
# 不支援 backgroundColor 欄位(只有 box 容器有), 放了會被 reply API 判 400
# unknown field /footer/contents/0/backgroundColor。
_HOTEL_COLORS = {
    "藍海風晴": "#2e86de",   # 海洋藍
    "藍海天晴": "#1a7f6b",   # 品牌青綠(與卡片標頭同色)
    "飛樂米": "#e67e22",     # 琥珀橙
}
_BUTTON_TEXTS = {
    "vacancy": "查詢{hotel}空房",
    "rooms": "看{hotel}房間資訊",
}
_PROMPT = "請問你想查詢哪一家民宿呢?"


def _hero_url(images, hotel: str) -> str:
    """hero 頭圖: 與 flex_position_card._hero_url 同規則; LINE Flex 圖片僅支援
    https, 非 https(例 飛樂米 http)回 ''(用色塊標頭代替破圖)。"""
    u = _lookup_url(images or {}, hotel)
    u = str(u or "").strip()
    return u if u.lower().startswith("https://") else ""


def build_flex(text, *, guest_name: str = "", ask_kind: str = "vacancy",
               images: dict | None = None, **_ignored) -> dict | None:
    """民宿選擇題 -> Flex carousel(三家各一頁, 左右滑動)。"""
    tpl = _BUTTON_TEXTS.get(str(ask_kind or "").strip(), _BUTTON_TEXTS["vacancy"])
    bubbles = []
    for h in _HOTELS:
        label = tpl.format(hotel=h)
        bubble: dict = {"type": "bubble"}
        hero = _hero_url(images, h)
        if hero:
            bubble["hero"] = {"type": "image", "url": hero, "size": "full",
                              "aspectRatio": "20:13", "aspectMode": "cover"}
        bubble["header"] = {"type": "box", "layout": "vertical", "spacing": "sm",
                            "backgroundColor": _HOTEL_COLORS.get(h, _HEADER_COLOR),
                            "paddingAll": "12px",
                            "contents": [
                                {"type": "text", "text": h, "size": "md",
                                 "weight": "bold", "color": "#ffffff", "wrap": True},
                                {"type": "text", "text": _PROMPT, "size": "xs",
                                 "color": "#ffffffcc", "wrap": True},
                            ]}
        bubble["footer"] = {"type": "box", "layout": "vertical", "spacing": "sm",
                            "contents": [{"type": "button", "style": "secondary",
                                          "color": _HOTEL_COLORS.get(h, _HEADER_COLOR),
                                          "action": {"type": "message",
                                                     "label": label, "text": label}}]}
        bubbles.append(bubble)
    who = f"{guest_name} " if str(guest_name or "").strip() else ""
    return {"altText": f"{who}{_PROMPT}",
            "contents": {"type": "carousel", "contents": bubbles}}


def render(text, **kwargs):
    """formats/ 統一介面: LINE flex 輪播 dict; 失敗回 None。"""
    try:
        flex = build_flex(clean_display_text(text), **kwargs)
    except Exception:
        return None
    if not flex:
        return None
    return {"type": "flex", "altText": flex["altText"],
            "contents": flex["contents"]}
