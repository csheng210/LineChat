"""formats/flex_room_photos_card.py - 房間照片輪播卡片(room_query_info_agent 狀態4)。

room_query_info_agent 狀態4(無日期 + 有房型名)專用: 用該房詳情頁
(/product/item/?pdid=N)抓到的照片清單(room_photos)算繪左右滑動 carousel,
每張卡一頁照片:
    header: AI客服回覆 + 房名 + 房間照片 x/N
    body:   一張全幅照片(20:13 cover)
    footer: 「我要訂這間」message 按鈕(發出「我要線上訂房 {房名}」)+`n          「查看房間詳情」uri 按鈕(有 detail_url 才加)
照片非 https(LINE flex 圖需 https)或清單空 -> None, 呼叫端降級其他卡片。

render() 介面與 formats/ 其他模組一致:
    render(text, *, room_photos=[...], room_name=..., detail_url=..., **kwargs)。
"""
from __future__ import annotations

from formats import clean_display_text
from formats import flex_general_card as _general

_TITLE = _general._TITLE
_HEADER_COLOR = _general._HEADER_COLOR
_DETAIL_LABEL = "查看房間詳情"
# LINE carousel 上限 12 bubble(50KB), 留餘裕。
_MAX_BUBBLES = 12


def _https_urls(room_photos) -> list:
    """照片清單 -> https 網址(去重, 保序, 上限 _MAX_BUBBLES); LINE 圖需 https。"""
    out, seen = [], set()
    for u in room_photos or []:
        s = str(u or "").strip()
        if not s.lower().startswith("https://") or s in seen:
            continue
        seen.add(s)
        out.append(s)
        if len(out) >= _MAX_BUBBLES:
            break
    return out


def _photo_bubble(url: str, name: str, idx: int, total: int,
                  detail_url: str) -> dict:
    label = f"{name} 房間照片" if name else "房間照片"
    header = {"type": "text", "text": _TITLE, "size": "md", "weight": "bold",
              "color": "#ffffff"}
    header_sub = {"type": "text", "text": f"{label} {idx}/{total}", "size": "sm",
                  "wrap": True, "color": "#e8f5f1"}
    body = [{"type": "image", "url": url, "size": "full",
             "aspectRatio": "20:13", "aspectMode": "cover"}]
    footer = []
    if name:
        # 「我要訂這間」: 客人點選後發出「我要線上訂房 {房名}」(線上訂房分類)
        footer.append({"type": "button", "style": "primary",
                       "action": {"type": "message", "label": "我要訂這間",
                                  "text": f"我要線上訂房 {name}"}})
    if detail_url:
        footer.append({"type": "button", "style": "primary",
                       "action": {"type": "uri", "label": _DETAIL_LABEL,
                                  "uri": detail_url}})
    return {
        "type": "bubble",
        "header": {"type": "box", "layout": "vertical", "spacing": "sm",
                   "backgroundColor": _HEADER_COLOR, "paddingAll": "12px",
                   "contents": [header, header_sub]},
        "body": {"type": "box", "layout": "vertical", "spacing": "sm",
                 "paddingAll": "0px", "contents": body},
        "footer": ({"type": "box", "layout": "vertical", "spacing": "sm",
                    "contents": footer} if footer else None),
    }


def build_flex(text, *, room_photos: list | None = None, room_name: str = "",
               detail_url: str = "", guest_name: str = "", **_ignored) -> dict | None:
    """room_photos -> carousel(每張照片一卡); 無 https 照片回 None。"""
    photos = _https_urls(room_photos)
    if not photos:
        return None
    name = str(room_name or "").strip()
    durl = str(detail_url or "").strip()
    total = len(photos)
    bubbles = [_photo_bubble(u, name, i + 1, total, durl)
               for i, u in enumerate(photos)]
    who = f"{guest_name} " if str(guest_name or "").strip() else ""
    return {"altText": f"{who}{name or '房間'} 照片",
            "contents": {"type": "carousel", "contents": bubbles}}


def render(text, **kwargs):
    """formats/ 統一介面: 房間照片 -> LINE flex 訊息 dict; 失敗回 None。"""
    try:
        flex = build_flex(clean_display_text(text), **kwargs)
    except Exception:
        return None
    if not flex:
        return None
    return {"type": "flex", "altText": flex["altText"],
            "contents": flex["contents"]}