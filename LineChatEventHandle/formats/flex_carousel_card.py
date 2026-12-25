"""formats/flex_carousel_card.py - 輪播卡片: 回覆自然分成 2~5 塊 -> 左右滑動 carousel。

第二回建議回覆會在內容有明顯獨立主題時以 '## 小標題' 分塊(例: 三家民宿空況各一塊 + 最後一塊補充說明)。
本模組把這種輸出每塊組一個 bubble(標頭=小標題 + AI客服回覆副標),
各卡 footer: 該塊 body 有連結 -> 「查看連結」uri 按鈕(最多 3 個); 無連結 -> 「聯絡我們」。
切不出 2~5 塊(包括無標題)時降級回 flex_general_card 單卡。

render() 介面與 formats/ 其他模組一致: render(text, **kwargs) -> dict | None。
"""
from __future__ import annotations

import re

from formats import clean_display_text, extract_links, link_button_label
from formats import flex_general_card as _general

_TITLE = _general._TITLE
_CONTACT_LABEL = _general._CONTACT_LABEL
_HEADER_COLOR = _general._HEADER_COLOR
_HEADING_RE = re.compile(r"^#{1,6}\s+(.+?)\s*$")
_MAX_CARDS = 5


def _split_sections(text: str):
    """訊息文字 -> [(標題, 內文)]。

    偵測 markdown 標題行(## 小標題); 第一塊標題前的前言(非空)成一個無標題塊。
    完全沒有標題 -> [] (呼叫端降級單卡)。
    """
    sections, title, buf = [], "", []

    def flush():
        body = "\n".join(buf).strip()
        if title or body:
            sections.append((title, body))

    for ln in str(text or "").split("\n"):
        s = ln.strip()
        m = _HEADING_RE.match(s) if s.startswith("#") else None
        if m:
            flush()
            title, buf = m.group(1), []
        else:
            buf.append(ln)
    flush()
    return sections


def _card_buttons(body: str, hotel_name: str, contact_urls) -> tuple:
    """一張卡的 (內文, 按鈕列): body 有連結 -> 查看連結 uri 按鈕; 否則 -> 聯絡我們。"""
    body_clean, links = extract_links(body)
    body_text = body_clean.strip() or body
    buttons = []
    if links:
        for i, lk in enumerate(links, 1):
            buttons.append({"type": "button",
                            "style": "primary" if len(links) == 1 else "secondary",
                            "action": {"type": "uri",
                                       "label": link_button_label(lk, i, len(links)),
                                       "uri": lk["url"]}})
    else:
        url = _general._lookup_contact(contact_urls, hotel_name)
        if url:
            buttons.append({"type": "button", "style": "primary",
                            "action": {"type": "uri", "label": _CONTACT_LABEL, "uri": url}})
        else:
            buttons.append({"type": "button", "style": "primary",
                            "action": {"type": "message", "label": _CONTACT_LABEL,
                                       "text": _CONTACT_LABEL}})
    return body_text, buttons


def _build_carousel(sections, *, guest_name: str = "", hotel_name: str = "",
                    contact_urls: dict | None = None) -> dict | None:
    """[(標題, 內文)] -> Flex carousel(每塊一個 bubble); 無有效塊回 None。"""
    bubbles = []
    for title, body in sections:
        if not body:
            continue    # 只有標題沒有內容的塊跳過
        body_text, buttons = _card_buttons(body, hotel_name, contact_urls)
        header_contents = [{"type": "text", "text": title or _TITLE,
                            "size": "md", "weight": "bold", "color": "#ffffff",
                            "wrap": True}]
        if title:
            header_contents.append({"type": "text", "text": _TITLE,
                                    "size": "xs", "color": "#ffffffcc"})
        bubbles.append({
            "type": "bubble",
            "header": {"type": "box", "layout": "vertical", "spacing": "sm",
                       "backgroundColor": _HEADER_COLOR, "paddingAll": "12px",
                       "contents": header_contents},
            "body": {"type": "box", "layout": "vertical", "spacing": "sm",
                     "paddingAll": "12px", "contents": [
                         {"type": "text", "text": body_text, "size": "lg",
                          "wrap": True, "color": "#333333"}]},
            "footer": {"type": "box", "layout": "vertical", "spacing": "sm",
                       "contents": buttons}})
    if not bubbles:
        return None
    who = f"{guest_name} " if str(guest_name or "").strip() else ""
    return {"altText": f"{who}{_TITLE}",
            "contents": {"type": "carousel", "contents": bubbles}}


def build_flex(text, *, guest_name: str = "", hotel_name: str = "",
               contact_urls: dict | None = None, **_ignored) -> dict | None:
    """2~5 塊 -> carousel; 否則降級 flex_general_card 單卡。"""
    body_text = str(text or "").strip()
    if not body_text:
        return None
    sections = _split_sections(body_text)
    if 2 <= len(sections) <= _MAX_CARDS:
        carousel = _build_carousel(sections, guest_name=guest_name,
                                   hotel_name=hotel_name, contact_urls=contact_urls)
        if carousel:
            return carousel
    return _general.build_flex(text, guest_name=guest_name, hotel_name=hotel_name,
                               contact_urls=contact_urls)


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
