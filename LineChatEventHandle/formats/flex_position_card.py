"""formats/flex_position_card.py - 位置輪播卡片(分類 5: 民宿介紹與民宿位置與交通停車與接駁服務)。

左右滑動檢視三家民宿的位置, 共三頁:
    第 1 頁 = 當下聊天的民宿(hotel_name), 第 2~3 頁 = 另外兩家(文件順序)。
    每頁: 外觀照(FLEX_IMAGE_URLS hero) + 民宿名稱 + 地址/位置簡介
          + 「Google 導航」uri 按鈕(開啟 Google Map 導航到民宿)。

資料來源: question_class_rag/reference/05-民宿介紹與民宿位置與交通停車與接駁服務.md, 段結構约定:

    # 澎湖民宿-藍海風晴 民宿介紹與位置   (亦接受 民宿位置/民宿介紹 結尾)
    ...
    ## 位置簡介
    (intro 文字)
    ---
    ## 地址
    民宿外觀圖片：
    地址:澎湖縣馬公市山水里17-21號
    google 位置: https://maps.app.goo.gl/...

解析不到任何民宿段、或段內無地址也無 google 網址 -> 回 None(上游降級純文字)。

render() 介面與 formats/ 其他模組一致: render(text, **kwargs) -> dict | None。
"""
from __future__ import annotations

import re
from urllib.parse import quote

from formats import clean_display_text
from formats.flex_room_card import _lookup_url

_TITLE = "位置與交通"
_GMAP_LABEL = "Google 導航"
_HEADER_COLOR = "#1a7f6b"
_INTRO_MAX = 72

_SECTION_RE = re.compile(r"^#\s*(.+?)\s*民宿(?:介紹與位置|位置|介紹)\s*$", re.MULTILINE)
_ADDR_RE = re.compile(r"地址\s*[:：]\s*(\S+)")
_GMAP_RE = re.compile(r"google\s*位置\s*[:：]\s*(https?://\S+)", re.IGNORECASE)


def _norm_name(raw) -> str:
    """'澎湖民宿-藍海風晴' -> '藍海風晴'; 去掉前綴/後綴/空白供模糊比對。"""
    s = str(raw or "").strip()
    s = re.sub(r"^(澎湖民宿|飛樂米民宿|民宿)\s*[-—－]?\s*", "", s)
    s = re.sub(r"\s*[-—－]?\s*民宿$", "", s)
    return s.strip()


def _extract_intro(body: str) -> str:
    """'## 位置簡介' 之後到 '---'/下一標題前的文字; 收斂空白並截斷。"""
    lines = []
    cap = False
    for ln in str(body or "").split("\n"):
        s = ln.strip()
        if not cap:
            if s.startswith("#") and "位置簡介" in s:
                cap = True
            continue
        if s.startswith("#") or s.startswith("---"):
            break
        if s:
            lines.append(s)
    intro = "".join(lines)
    if len(intro) > _INTRO_MAX:
        intro = intro[:_INTRO_MAX].rstrip("，。、；： ）)】") + "…"
    return intro


def _split_sections(text: str):
    """參考文檔 -> [{"name","key","addr","gmap","intro"}](文件順序, 依 key 去重)。"""
    ms = list(_SECTION_RE.finditer(text))
    out, seen = [], set()
    for i, m in enumerate(ms):
        end = ms[i + 1].start() if i + 1 < len(ms) else len(text)
        body = text[m.end():end]
        raw = m.group(1).strip()
        key = _norm_name(raw)
        if not key or key in seen:
            continue
        seen.add(key)
        am = _ADDR_RE.search(body)
        gm = _GMAP_RE.search(body)
        out.append({
            "name": raw, "key": key,
            "addr": am.group(1).strip() if am else "",
            "gmap": gm.group(1).strip() if gm else "",
            "intro": _extract_intro(body),
        })
    return out


def _nav_url(sec: dict) -> str:
    """導航網址: google 位置優先; 無則用地址包 Google Maps 搜尋; 皆無 -> ''。"""
    if sec.get("gmap"):
        return sec["gmap"]
    if sec.get("addr"):
        return ("https://www.google.com/maps/search/?api=1&query="
                + quote(sec["addr"]))
    return ""


def _hero_url(images, sec: dict) -> str:
    """hero 頭圖: 精確/模糊查詢 flex_images; LINE Flex 圖片僅支援 https,
    非 https(例 飛樂米 http)回 ''(用色塊標頭代替破圖)。"""
    u = _lookup_url(images or {}, sec["key"]) or _lookup_url(images or {}, sec["name"])
    u = str(u or "").strip()
    return u if u.lower().startswith("https://") else ""


def _order_sections(secs, hotel_name: str):
    """聊天中的民宿排第一頁, 其餘維持文件順序。"""
    hn = _norm_name(hotel_name)
    if not hn:
        return list(secs)
    hit = None
    for s in secs:
        if hn == s["key"] or hn in s["key"] or s["key"] in hn:
            hit = s
            break
    if hit is None:
        return list(secs)
    return [hit] + [s for s in secs if s is not hit]


def build_flex(text, *, guest_name: str = "", hotel_name: str = "",
               images: dict | None = None, **_ignored) -> dict | None:
    """位置參考內容 -> 輪播卡片(左右滑動三頁); 認不出民宿段回 None。"""
    secs = _split_sections(clean_display_text(text))
    secs = [s for s in secs if _nav_url(s)]
    if not secs:
        return None
    ordered = _order_sections(secs, hotel_name)
    bubbles = []
    for s in ordered:
        hero = _hero_url(images or {}, s)
        bubble: dict = {"type": "bubble"}
        if hero:
            bubble["hero"] = {"type": "image", "url": hero, "size": "full",
                              "aspectRatio": "20:13", "aspectMode": "cover"}
        header_contents = [
            {"type": "text", "text": s["name"], "size": "md", "weight": "bold",
             "color": "#ffffff", "wrap": True},
            {"type": "text", "text": _TITLE, "size": "xs", "color": "#ffffffcc"},
        ]
        bubble["header"] = {"type": "box", "layout": "vertical", "spacing": "sm",
                            "backgroundColor": _HEADER_COLOR, "paddingAll": "12px",
                            "contents": header_contents}
        body_contents = []
        if s["addr"]:
            body_contents.append({"type": "text", "text": "📍 " + s["addr"],
                                  "size": "sm", "wrap": True, "weight": "bold",
                                  "color": "#333333"})
        if s["intro"]:
            body_contents.append({"type": "text", "text": s["intro"],
                                  "size": "sm", "wrap": True, "color": "#666666"})
        if body_contents:
            bubble["body"] = {"type": "box", "layout": "vertical", "spacing": "sm",
                              "paddingAll": "12px", "contents": body_contents}
        nav = _nav_url(s)
        if nav:
            bubble["footer"] = {"type": "box", "layout": "vertical", "spacing": "sm",
                                "contents": [{"type": "button", "style": "primary",
                                              "action": {"type": "uri",
                                                         "label": _GMAP_LABEL,
                                                         "uri": nav}}]}
        bubbles.append(bubble)
    first = ordered[0]
    alt = f"{guest_name} {first['name']} {_TITLE}" if str(guest_name or "").strip() \
        else f"{first['name']} {_TITLE}"
    return {"altText": alt,
            "contents": {"type": "carousel", "contents": bubbles}}


def render(text, **kwargs):
    """formats/ 統一介面: 位置參考內容 -> LINE flex 輪播 dict; 失敗回 None。"""
    try:
        flex = build_flex(text, **kwargs)
    except Exception:
        return None
    if not flex:
        return None
    return {"type": "flex", "altText": flex["altText"],
            "contents": flex["contents"]}