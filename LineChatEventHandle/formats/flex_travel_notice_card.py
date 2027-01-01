"""formats/flex_travel_notice_card.py - 行前通知卡(travel_agent 狀態2)。

travel_agent 狀態2(寫行程通知訊息)的結構化資料 notice_card 算繪單一 Flex 卡片:
    Title  "D1 6/5"(離現在最近的行程日)
    Body   逐區塊: 項目列(接送/行程) + 說明(接送說明檔/出發前往通知固定模板)
           + 位置列(民宿位置/集合地點說明) + 「導航」按鈕(有 map_url 時)
notice_card 缺少/結構不對/無區塊 -> None, 呼叫端降級通用卡片。

render() 介面與 formats/ 其他模組一致:
    render(text, *, notice_card={...}, guest_name=..., hotel_name=..., **kwargs)。
"""
from __future__ import annotations

import json

from formats import clean_display_text
from formats import flex_general_card as _general
from formats.flex_travel_plan_card import _body, _header, _MAX_JSON_CHARS, _NAV_LABEL

_CONTACT_LABEL = _general._CONTACT_LABEL


def _block_contents(blk: dict) -> list:
    out = []
    item = str(blk.get("item") or "").strip()
    if item:
        out.append({"type": "text", "text": item, "size": "sm", "weight": "bold",
                    "wrap": True, "color": "#333333"})
    note = str(blk.get("note") or "").strip()
    if note:
        out.append({"type": "text", "text": note, "size": "xs",
                    "wrap": True, "color": "#666666"})
    label = str(blk.get("place_label") or "").strip()
    ptext = str(blk.get("place_text") or "").strip()
    if ptext:
        out.append({"type": "text",
                    "text": "{}：{}".format(label, ptext) if label else ptext,
                    "size": "xs", "wrap": True, "color": "#333333"})
    map_url = str(blk.get("map_url") or "").strip()
    if map_url.lower().startswith("https://"):
        out.append({"type": "button", "style": "secondary",
                    "action": {"type": "uri", "label": _NAV_LABEL, "uri": map_url}})
    return out


def build_flex(text, *, notice_card: dict | None = None, guest_name: str = "",
               hotel_name: str = "", contact_urls: dict | None = None,
               **_ignored) -> dict | None:
    """notice_card -> 單一 bubble(標題+逐區塊); 結構不對/無區塊回 None。"""
    if not isinstance(notice_card, dict):
        return None
    blocks = [b for b in (notice_card.get("blocks") or []) if isinstance(b, dict)]
    if not blocks:
        return None
    title = str(notice_card.get("title") or "").strip() or "行程通知"
    body = []
    for blk in blocks:
        contents = _block_contents(blk)
        if not contents:
            continue
        if body:
            body.append({"type": "separator", "color": "#dddddd", "margin": "sm"})
        body += contents
    if not body:
        return None
    dmid = int(notice_card.get("dmid") or 0)
    sub = "行前通知 · 需求單 #{}".format(dmid) if dmid > 0 else "行前通知"
    bubble = {"type": "bubble", "header": _header(title, sub), "body": _body(body)}
    url = _general._lookup_contact(contact_urls, hotel_name)
    footer_btn = ({"type": "button", "style": "primary",
                   "action": {"type": "uri", "label": _CONTACT_LABEL, "uri": url}}
                  if url else
                  {"type": "button", "style": "primary",
                   "action": {"type": "message", "label": _CONTACT_LABEL,
                              "text": _CONTACT_LABEL}})
    bubble["footer"] = {"type": "box", "layout": "vertical", "spacing": "sm",
                        "contents": [footer_btn]}
    if len(json.dumps(bubble, ensure_ascii=False)) > _MAX_JSON_CHARS:
        return None
    who = "{} ".format(str(guest_name).strip()) if str(guest_name or "").strip() else ""
    alt = "{}{} 行前通知".format(who, title)
    return {"altText": alt, "contents": bubble}


def render(text, **kwargs):
    """formats/ 統一介面: 通知卡 -> LINE flex 訊息 dict; 失敗回 None。"""
    try:
        flex = build_flex(clean_display_text(text), **kwargs)
    except Exception:
        return None
    if not flex:
        return None
    return {"type": "flex", "altText": flex["altText"], "contents": flex["contents"]}
