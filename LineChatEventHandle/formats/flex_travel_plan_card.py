"""formats/flex_travel_plan_card.py - 旅遊計畫書輪播卡片(travel_agent 狀態1)。

travel_agent 狀態1(寫旅遊計畫書)的結構化資料 plan_card 算繪左右滑動 carousel:
    卡1   總覽: intro + 住宿(入住/退房+時間) + 接送(接、送+起訖點)
           + 交通(品項+使用期間)
    卡2.. 逐日: "Dn 月/日" + 逐項「{時間} 名稱 (供應商)」+ 活動照片 + 當日摘要;
           末日無項目 -> 「自由活動 · 返程」
    末卡  住宿與注意事項: 進退房時間 + 入住須知摘錄 + 「聯絡我們」按鈕
plan_card 缺少/結構不對/超過 12 bubble/JSON 過大 -> None, 呼叫端降級通用卡片。

render() 介面與 formats/ 其他模組一致:
    render(text, *, plan_card={...}, guest_name=..., hotel_name=..., **kwargs)。
"""
from __future__ import annotations

import json
import re

from formats import clean_display_text
from formats import flex_general_card as _general

_TITLE = _general._TITLE
_CONTACT_LABEL = _general._CONTACT_LABEL
_HEADER_COLOR = _general._HEADER_COLOR
# LINE carousel 上限 12 bubble(50KB), 留餘裕; JSON 字數上限(~50KB 緩衝)。
_MAX_BUBBLES = 12
_MAX_JSON_CHARS = 45000
_DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
_LAST_DAY_EMPTY = "自由活動 · 返程"
_NAV_LABEL = "導航"


def _md(date_str: str) -> str:
    """'2027-06-05' -> '6/5'; 不合法 -> ''."""
    m = _DATE_RE.match(str(date_str or "").strip())
    if not m:
        return ""
    return "{}/{}".format(int(m.group(2)), int(m.group(3)))


def _header(title: str, sub: str = "") -> dict:
    contents = [{"type": "text", "text": title, "size": "md", "weight": "bold",
                 "color": "#ffffff"}]
    if sub:
        contents.append({"type": "text", "text": sub, "size": "xs",
                         "color": "#e8f5f1", "wrap": True})
    return {"type": "box", "layout": "vertical", "spacing": "sm",
            "backgroundColor": _HEADER_COLOR, "paddingAll": "12px",
            "contents": contents}


def _body(contents: list) -> dict:
    return {"type": "box", "layout": "vertical", "spacing": "sm",
            "paddingAll": "12px", "contents": contents}


def _lines_text(lines, size: str = "sm", color: str = "#333333",
                weight: str = "regular") -> list:
    return [{"type": "text", "text": ln, "size": size, "color": color,
             "wrap": True, "weight": weight} for ln in lines
            if str(ln or "").strip()]


def _section(label: str, lines) -> list:
    out = [{"type": "text", "text": label, "size": "xs", "weight": "bold",
            "color": _HEADER_COLOR}]
    out += _lines_text(lines)
    return out


def _overview_bubble(card: dict, guest_name: str) -> dict:
    ov = card.get("overview") or {}
    sub = "總覽 · {} ~ {}".format(_md(card.get("travel_start")),
                                  _md(card.get("travel_end")))
    body = []
    intro = str(card.get("intro") or "").strip()
    if intro:
        body.append({"type": "text", "text": intro, "size": "md",
                     "wrap": True, "color": "#333333"})
    body += _section("住宿", ov.get("stay") or [])
    body += _section("接送", ov.get("transfers") or [])
    body += _section("交通", ov.get("transport") or [])
    if not body:
        return None
    return {"type": "bubble", "header": _header(_TITLE, sub), "body": _body(body)}


def _photo_grid(item: dict) -> list:
    """photos -> 九宮格: 每列 3 張(1:1 cover 裁切); 上限 9 張, 張數無條件捨去
    至 3 的倍數(8->6, 5->3), 不足 3 張取 1 張(整幅單圖), 沒有照片回空."""
    photos = [str(p).strip() for p in (item.get("photos") or [])
              if str(p).strip().lower().startswith("https://")][:9]
    if not photos:
        return []
    url = str(item.get("url") or "").strip()
    action = ({"type": "uri", "uri": url}
              if url.lower().startswith("https://") else None)

    def _img(p, **extra):
        img = {"type": "image", "url": p}
        if action:
            img["action"] = action
        img.update(extra)
        return img

    if len(photos) < 3:
        return [_img(photos[0], size="full", aspectRatio="20:13",
                     aspectMode="cover")]
    photos = photos[:len(photos) - len(photos) % 3]
    rows = []
    for i in range(0, len(photos), 3):
        rows.append({"type": "box", "layout": "horizontal", "spacing": "xs",
                     "margin": "xs",
                     "contents": [_img(p, flex=1, aspectRatio="1:1",
                                       aspectMode="cover")
                                  for p in photos[i:i + 3]]})
    return rows


def _day_bubble(card: dict, day: dict, total: int) -> dict:
    n = int(day.get("day") or 0)
    label = "D{} {}".format(n, _md(day.get("date"))).strip()
    items = day.get("items") or []
    # 逐項目區塊: 文字(商品頁連結,靠左無padding) -> 照片九宮格 ->
    # 集合地點說明 -> 導航按鈕; 區塊間以區隔線分段.
    blocks = []
    for it in items:
        seg = (str(it.get("time")) + " " if it.get("time") else "") + str(it.get("name") or "")
        if it.get("provider"):
            seg += " ({})".format(it["provider"])
        block = []
        if seg.strip():
            # 項目文字 -> 商品頁連結 (text+action: 靠左、無 padding、整行可點).
            t = {"type": "text", "text": seg.strip(), "size": "sm", "wrap": True}
            purl = str(it.get("url") or "").strip()
            if purl.lower().startswith("https://"):
                t["action"] = {"type": "uri", "uri": purl}
                t["decoration"] = "underline"
            block.append(t)
        # 照片九宮格 (photos 上限 9 張; 舊資料單張 photo 仍相容).
        block += _photo_grid(it)
        photo = str(it.get("photo") or "").strip()
        if photo.lower().startswith("https://") and not it.get("photos"):
            block.append({"type": "image", "url": photo, "size": "full",
                          "aspectRatio": "20:13", "aspectMode": "cover"})
        desc = str(it.get("desc") or "").strip()
        if desc:
            block.append({"type": "text", "text": desc, "size": "xs",
                          "wrap": True, "color": "#666666"})
        # 導航 -> uri 按鈕.
        map_url = str(it.get("map_url") or "").strip()
        if map_url.lower().startswith("https://"):
            block.append({"type": "button", "style": "secondary",
                          "action": {"type": "uri", "label": _NAV_LABEL,
                                     "uri": map_url}})

        if block:
            blocks.append(block)
    body = []
    for i, b in enumerate(blocks):
        if i:
            body.append({"type": "separator", "color": "#dddddd", "margin": "sm"})
        body += b
    if not body and n == total:
        body += _lines_text([_LAST_DAY_EMPTY], size="sm")
    # 第二張起標題直接用日序/卡名, 不再重複「AI客服回覆」(2027-01-01 決策).
    return {"type": "bubble", "header": _header(label), "body": _body(body)}


def _notes_bubble(card: dict, contact_urls, hotel_name: str) -> dict:
    notes = card.get("notes") or {}
    ci, co = str(notes.get("checkin") or ""), str(notes.get("checkout") or "")
    sub = "住宿與注意事項"
    body = []
    if ci or co:
        seg = "Check in {} · Check out {}".format(ci or "15:00", co or "11:00")
        body.append({"type": "text", "text": seg, "size": "sm", "weight": "bold",
                     "wrap": True, "color": "#333333"})
    body += _lines_text(notes.get("lines") or [], size="sm")
    url = _general._lookup_contact(contact_urls, hotel_name)
    footer_btn = ({"type": "button", "style": "primary",
                   "action": {"type": "uri", "label": _CONTACT_LABEL, "uri": url}}
                  if url else
                  {"type": "button", "style": "primary",
                   "action": {"type": "message", "label": _CONTACT_LABEL,
                              "text": _CONTACT_LABEL}})
    return {"type": "bubble", "header": _header(sub), "body": _body(body),
            "footer": {"type": "box", "layout": "vertical", "spacing": "sm",
                       "contents": [footer_btn]}}


def build_flex(text, *, plan_card: dict | None = None, guest_name: str = "",
               hotel_name: str = "", contact_urls: dict | None = None,
               **_ignored) -> dict | None:
    """plan_card -> carousel(總覽+逐日+注意事項); 結構不對/超限回 None。"""
    if not isinstance(plan_card, dict):
        return None
    days = plan_card.get("days")
    if not isinstance(days, list) or not days:
        return None
    total = int(plan_card.get("days_count") or len(days))
    if len(days) + 2 > _MAX_BUBBLES:
        return None
    bubbles = []
    ob = _overview_bubble(plan_card, guest_name)
    if ob is None:
        return None
    bubbles.append(ob)
    for d in days:
        if isinstance(d, dict):
            bubbles.append(_day_bubble(plan_card, d, total))
    bubbles.append(_notes_bubble(plan_card, contact_urls, hotel_name))
    who = "{} ".format(str(guest_name).strip()) if str(guest_name or "").strip() else ""
    alt = "{}旅遊計畫書".format(who)
    contents = {"type": "carousel", "contents": bubbles}
    if len(json.dumps(contents, ensure_ascii=False)) > _MAX_JSON_CHARS:
        return None
    return {"altText": alt, "contents": contents}


def render(text, **kwargs):
    """formats/ 統一介面: 計畫卡 -> LINE flex 訊息 dict; 失敗回 None。"""
    try:
        flex = build_flex(clean_display_text(text), **kwargs)
    except Exception:
        return None
    if not flex:
        return None
    return {"type": "flex", "altText": flex["altText"],
            "contents": flex["contents"]}
