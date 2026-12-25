"""flex_room_card.py - room_agent 的 Markdown 空房報告 -> LINE Flex carousel 卡片。

room_agent(/api/room/report)回傳 Markdown, 常見兩種版型:
  A) ### ✅/⚠️ 分節 + **民宿(副標)** + 房型價格表(每晚價/兩晚合計)或條列房型;
  B) ## 🏠 民宿名(附註) + **5/6 尚有空房:** + | 房型 | 可訂 | 價格 | 表 + ❌ 客滿/👉 推薦行。
  C) 空房矩陣: **🏠 民宿名**(粗體, 可無分節) 或 ## 🏠 民宿名 +
     | 房型 | 5/21(四) | 5/22(五) |... 表, 格內 ✅ $價 / ❌客滿。
本模組把它解析成結構化資料再組 Flex JSON(每民宿一個 bubble:
頭圖/民宿名/房型列/價格/註記 + 「確認空房」按鈕)。
矩陣版 body 摘要: 相鄰日期且可訂房型+價格相同時合併為區間(5/21–5/23),
避免七天矩陣把卡片撐得過長。

按鈕用 message action: 客人點「確認空房」-> 自動回傳一句文字給官方帳號 ->
走正常 webhook 管線(不依賴 postback webhook 處理)。

解析失敗回空清單/None, 呼叫端降級回純文字回覆。
"""
from __future__ import annotations

import re
from datetime import date, timedelta

from formats import clean_display_text, extract_links

# 民宿粗體標題: **飛樂米（全年價，每晚 NT$2,280）** / **藍海天晴（大旺季）**
_HOTEL_RE = re.compile(r"^\*\*(.+?)\*\*\s*(.*)$")
# 條列房型: - **藍海風晴**：望安海景二人房（2,880）、員貝二人房（2,480）→ 僅 5/6 可訂...
_BULLET_RE = re.compile(r"^-\s*\*\*(.+?)\*\*\s*[：:]\s*(.*)$")
_ROOM_PRICE_RE = re.compile(r"([^、；（）\s][^、；（）]*?)（([\d,\.]+)\s*元?）")
# 矩陣表頭日期欄: 5/21(四) / 5/21 / 12/3(六)...
_DATE_RE = re.compile(r"^\s*\d{1,2}/\d{1,2}")
_STATUS_OK = "ok"
_STATUS_PARTIAL = "partial"
_COLORS = {_STATUS_OK: "#1a7f6b", _STATUS_PARTIAL: "#b25e2f", "": "#5f6b7a"}
_LABELS = {_STATUS_OK: "✅ 可連續入住", _STATUS_PARTIAL: "⚠️ 部分客滿", "": "房況"}


def _clean(s: str) -> str:
    return str(s or "").strip().strip("*").strip()


_YEAR_KWS = (("明年", 1), ("後年", 2), ("今年", 0))


def _with_stay(url: str, checkin: str, checkout: str) -> str:
    """訂房網址帶入入住/離開日期(travel-penghu: from/to, YYYY-MM-DD)。"""
    u = str(url or "")
    if not u or not checkin:
        return u
    sep = "&" if "?" in u else "?"
    u += sep + "from=" + str(checkin)
    if checkout:
        u += "&to=" + str(checkout)
    return u


def extract_stay_dates(text, today=None):
    """從文字(客人提問/房況報告)抽入住・離開日期 -> ("YYYY-MM-DD", "YYYY-MM-DD")。

    年份: 文字有 4 位西元年份或 今/明/後年 則用之; 無年份且日期已過 -> 視為明年。
    只找到一個日期 -> 離開 = 入住 + 2 晚。找不到 -> ("", "")。
    """
    today = today or date.today()
    t = str(text or "")
    if not t:
        return "", ""
    year = None
    m = re.search(r"(20\d{2})\D{0,3}\d{1,2}\s*[-/]\s*\d{1,2}", t)
    if m:
        year = int(m.group(1))
    else:
        for kw, off in _YEAR_KWS:
            if kw in t:
                year = today.year + off
                break
    pairs = re.findall(r"(?<!\d)(\d{1,2})\s*[-/]\s*(\d{1,2})(?!\d)", t)
    pairs += re.findall(r"(\d{1,2})\s*月\s*(\d{1,2})", t)
    ds = []
    for a, b in pairs:
        y = year or today.year
        try:
            d = date(y, int(a), int(b))
        except ValueError:
            continue
        if year is None and d < today:
            try:
                d = date(y + 1, int(a), int(b))
            except ValueError:
                continue
        ds.append(d)
    if not ds:
        return "", ""
    d1 = min(ds)
    later = [d for d in ds if d > d1]
    d2 = max(later) if later else d1 + timedelta(days=2)
    return d1.isoformat(), d2.isoformat()


def _lookup_url(mapping, name: str) -> str:
    """{民宿名: 網址} 查詢: 精確 -> 互相包含(藍海天晴 <-> 澎湖民宿藍海天晴)。"""
    m = mapping or {}
    n = str(name or "").strip()
    if not n:
        return ""
    u = str(m.get(n) or "").strip()
    if u:
        return u
    for k, v in m.items():
        k = str(k or "").strip()
        v = str(v or "").strip()
        if k and v and (k in n or n in k):
            return v
    return ""


def _md_to_date(md: str, today):
    """'5/21' -> date(年,5,21); 已過的 m/d 視為明年; 解析失敗回 None。"""
    m = re.match(r"^\s*(\d{1,2})/(\d{1,2})", str(md or ""))
    if not m:
        return None
    try:
        d = date(today.year, int(m.group(1)), int(m.group(2)))
    except ValueError:
        return None
    if d < today:
        try:
            d = date(today.year + 1, int(m.group(1)), int(m.group(2)))
        except ValueError:
            return None
    return d


def _adjacent_days(a: str, b: str, today=None) -> bool:
    """兩個 'm/d' 是否曆法相鄰(+1 天); 解析失敗回 False(不合併)。"""
    today = today or date.today()
    da, db = _md_to_date(a, today), _md_to_date(b, today)
    return bool(da and db and (db - da).days == 1)


def _is_price(cell: str) -> bool:
    """表格欄位是否像價格: 含數字且有幣別符記/逗號(NT$2,480 / 2,280 / 3480元)。"""
    c = str(cell or "")
    return any(ch.isdigit() for ch in c) and ("$" in c or "元" in c or "," in c)


def parse_room_report(text: str) -> list:
    """Markdown 空房報告 -> [{hotel, subtitle, status, rooms, notes}]。

    版型 B(## 🏠 民宿名 + 價格表): 直接一個 block; ❌/客滿 行降為 partial 並記入 notes。
    版型 A(### ✅/⚠️ 分節 + 粗體標題): 表格末兩欄慣例為 每晚價/兩晚合計;
    條列房型用 _ROOM_PRICE_RE 抽 名稱+價格, → 後作 note。
    「建議回覆客人/小結」等節不產卡片; 解析不出任何房型回 []。
    """
    blocks = []
    index = {}   # (status, hotel) -> block
    status = ""
    hotel = ""
    last_header = []   # 上一個表頭列(判測矩陣表: 欄位為日期)

    def block_for(st, name, subtitle="", src="bold"):
        blk = index.get((st, name))
        if blk is None:
            blk = {"hotel": name, "subtitle": subtitle, "status": st,
                   "rooms": [], "notes": [], "src": src}
            index[(st, name)] = blk
            blocks.append(blk)
        return blk

    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line or line.startswith("---") or line.startswith(">"):
            continue
        if line.startswith("#"):
            head = line.lstrip("#").strip()
            if "🏠" in head:
                # 版型 B: ## 🏠 民宿名(附註) -> 民宿名 + 副標; 預設可用, ❌ 行再降 partial。
                name_part = head.replace("🏠", "").strip()
                for brace in ("(", "（"):
                    if brace in name_part:
                        name, _, rest = name_part.partition(brace)
                        hotel, subtitle = name.strip(), brace + rest
                        break
                else:
                    hotel, subtitle = name_part, ""
                status = _STATUS_OK
                block_for(status, hotel, subtitle, src="hash")
                continue
            if "✅" in head:
                status = _STATUS_OK
            elif "⚠" in head:
                status = _STATUS_PARTIAL
            else:
                status = ""   # 建議回覆/小結等其他節: 不產卡片
            hotel = ""
            continue
        if status not in (_STATUS_OK, _STATUS_PARTIAL):
            # 粗體標題版型(無 ###/## 分節): **🏠 民宿名**(附註) -> 認出並預設可用開始。
            m0 = _HOTEL_RE.match(line)
            if m0 and "🏠" in m0.group(1) and not line.startswith(("-", "|")):
                status = _STATUS_OK
            else:
                continue
        blk = index.get((status, hotel))
        if line.startswith("❌"):
            if blk is not None:
                blk["notes"].append(line)
                blk["status"] = _STATUS_PARTIAL
            continue
        if line.startswith("👉"):
            if blk is not None:
                blk["notes"].append(_clean(line.lstrip("👉").strip()))
            continue
        m = _HOTEL_RE.match(line)
        if m and not line.startswith("-") and not line.startswith("|"):
            # 粗體行: 🏠 block 的作副標; 否則為民宿標題(可能整體含全形括號)。
            if blk is not None and blk.get("src") == "hash":
                if not blk["subtitle"]:
                    blk["subtitle"] = _clean(m.group(1)).rstrip(":：")
                continue
            full, trail = _clean(m.group(1)), _clean(m.group(2))
            if "🏠" in full:
                full = full.replace("🏠", "").strip()
            if "（" in full:
                head_name, _, tail = full.partition("（")
                hotel = head_name.strip()
                subtitle = (("（" + tail).strip() + ((" " + trail) if trail else "")).strip()
            else:
                hotel, subtitle = full, trail
            blk = block_for(status, hotel, subtitle)
            continue
        if line.startswith("|"):
            cells = [_clean(c) for c in line.strip().strip("|").split("|")]
            if cells and cells[0] in ("房型", "日期"):
                last_header = cells
                continue
            if not cells or cells[0] == "" or set(cells[0]) <= {"-", ":"}:
                continue
            # 空房矩陣: 表頭欄位為日期(5/21(四)...)且資料格帶 ✅/❌ -> 每日 ✅價 / ❌客滿 彙成註記。
            if (hotel and last_header and len(last_header) >= 3
                    and _DATE_RE.match(str(last_header[1]))
                    and any(("✅" in str(c) or "❌" in str(c)) for c in cells[1:])):
                parts, any_full = [], False
                days = []
                for dcell, vcell in zip(last_header[1:], cells[1:]):
                    if not _DATE_RE.match(str(dcell)):
                        continue   # 價格/備註等非日期欄不作矩陣, 下面單獨取價格欄
                    day = re.split(r"[(（]", str(dcell))[0].strip()
                    v = str(vcell)
                    if "✅" in v:
                        price = re.sub(r"[✅\s]", "", v)
                        parts.append(day + " " + price if price else day + " 有")
                        days.append({"date": day, "price": price, "full": False})
                    else:
                        any_full = True
                        parts.append(day + " 客滿")
                        days.append({"date": day, "price": "", "full": True})
                # 末欄價格(非日期欄位, 如「價格」區間 NT$1,880~2,280) -> 每晚價顯示。
                per = ""
                if (len(cells) >= 2 and not _DATE_RE.match(str(last_header[-1]))
                        and _is_price(cells[-1])):
                    per = cells[-1]
                b = block_for(status, hotel)
                b["rooms"].append({"name": cells[0], "per_night": per, "total": "",
                                   "note": "・".join(parts), "days": days})
                if any_full:
                    b["status"] = _STATUS_PARTIAL
                continue
            # 日期列版: | 日期 | 尚有空房房型 | 淨價 | -> 名稱=日期, 房型列作註記, 末欄作價。
            if hotel and cells[0] and _DATE_RE.match(cells[0]):
                note = cells[1] if len(cells) >= 3 else ""
                rest = cells[2:] if len(cells) >= 3 else cells[1:]
                per = total = ""
                if len(rest) >= 2 and _is_price(rest[-2]) and _is_price(rest[-1]):
                    per, total = rest[-2], rest[-1]
                elif rest and _is_price(rest[-1]):
                    per = rest[-1]
                b = block_for(status, hotel)
                b["rooms"].append({"name": cells[0], "per_night": per, "total": total, "note": note})
                continue
            per = total = ""
            n_price = 0
            if len(cells) >= 2 and _is_price(cells[-2]) and _is_price(cells[-1]):
                per, total = cells[-2], cells[-1]
                n_price = 2
            elif _is_price(cells[-1]):
                per = cells[-1]
                n_price = 1
            # 中間欄的可訂資訊(日期欄 5/6、5/7 或「可訂」欄「3 晚(...)」)-> 註記, 逐日區分。
            note_parts = []
            for idx in range(1, len(cells) - n_price):
                cell = cells[idx]
                if not cell or _is_price(cell):
                    continue
                head = str(last_header[idx]) if last_header and idx < len(last_header) else ""
                if _DATE_RE.match(head):
                    note_parts.append(head + ": " + cell)
                elif any(k in cell for k in ("晚", "間", "可訂", "客滿")) or "晚" in head:
                    note_parts.append(cell)
            if hotel:
                b = block_for(status, hotel)
                b["rooms"].append({"name": cells[0], "per_night": per, "total": total,
                                   "note": "、".join(note_parts)})
            continue
        m = _BULLET_RE.match(line)
        if m:
            hotel = _clean(m.group(1))
            rest = m.group(2)
            note = rest.split("→")[-1].strip() if "→" in rest else ""
            rooms = [{"name": n, "per_night": p, "total": "", "note": ""}
                     for n, p in _ROOM_PRICE_RE.findall(rest)]
            if not rooms:
                rooms = [{"name": "", "per_night": "", "total": "", "note": rest}]
            b = block_for(status, hotel)
            b["rooms"].extend(rooms)
            if note:
                b["rooms"][-1]["note"] = note
            blk = b
            continue
    return [b for b in blocks if b["rooms"]]


def build_flex(blocks, *, guest_name: str = "", images: dict | None = None,
               confirm_text: str = "我想確認空房與價格",
               booking_urls: dict | None = None,
               checkin: str = "", checkout: str = "",
               links: list | None = None) -> dict | None:
    """parse_room_report 的結果 -> LINE Flex carousel 訊息; 無可用 block 回 None。

    links: 訂房報告中抽出的連結(最多 3 個)--有則 footer 改成各連結的
    「查看連結」uri 按鈕, 不再加「確認空房/線上訂房」預設按鈕。

    images: {民宿名: https 圖片 URL}(有則作 bubble 頭圖; 無則色塊標頭)。
    booking_urls: {民宿名: 訂房網址}(有則按鈕改 uri action「確認訂房」直接開瀏覽器;
    無則退回 message action「確認空房」回傳文字走 webhook)。
    """
    if not blocks:
        return None
    images = images or {}
    bubbles = []
    for b in blocks:
        color = _COLORS.get(b["status"], _COLORS[""])
        rows = []
        if b["rooms"] and all(r.get("days") for r in b["rooms"]):
            # 矩陣版: body 依日期分群; 相鄰日期且可訂房型+價格完全相同時
            # 合併成區間(5/21–5/23)作摘要, 避免 7 天 x 多房型把卡片撐過長。
            seen, order = set(), []
            for r in b["rooms"]:
                for d in r["days"]:
                    if d["date"] not in seen:
                        seen.add(d["date"])
                        order.append(d["date"])
            day_open = {day: [] for day in order}
            for r in b["rooms"]:
                for d in r["days"]:
                    if not d.get("full"):
                        day_open.setdefault(d["date"], []).append(
                            (r.get("name") or "", d.get("price") or ""))
            groups = []   # [[day, ...], sig]
            for day in order:
                sig = (("open",) + tuple(day_open[day])) if day_open.get(day) \
                    else ("full",)
                if (groups and groups[-1][1] == sig
                        and _adjacent_days(str(groups[-1][0][-1]), day)):
                    groups[-1][0].append(day)
                else:
                    groups.append([[day], sig])
            for days, sig in groups:
                label = days[0] if len(days) == 1 else days[0] + "–" + days[-1]
                rows.append({"type": "text", "text": label, "size": "lg",
                             "weight": "bold", "color": "#333333",
                             "margin": "md" if rows else "none"})
                if sig[0] == "full":
                    rows.append({"type": "text", "text": "全部客滿",
                                 "size": "xs", "color": "#b25e2f"})
                    continue
                for name, price in sig[1:]:
                    rows.append({"type": "box", "layout": "horizontal",
                                 "spacing": "xs", "contents": [
                        {"type": "text", "text": name, "size": "lg",
                         "wrap": True, "flex": 1, "color": "#333333"},
                        {"type": "text", "text": price, "size": "lg",
                         "align": "end", "weight": "bold",
                         "color": "#1a7f6b"}]})
        for r in b["rooms"]:
            if rows:
                break   # 已用日期分群版, 跳過逐房列表
            price = ""
            if r.get("per_night") and r.get("total"):
                price = f"{r['per_night']}/晚・合計 {r['total']}"
            elif r.get("per_night"):
                price = f"每晚 {r['per_night']}"
            elif r.get("total"):
                price = r["total"]
            note = r.get("note") or ""
            line = [
                {"type": "text", "text": r.get("name") or (note or "房型"), "size": "lg",
                 "wrap": True, "flex": 1, "color": "#333333"},
            ]
            if price:
                line.append({"type": "text", "text": price, "size": "lg", "align": "end",
                             "weight": "bold", "color": "#1a7f6b"})
            rows.append({"type": "box", "layout": "horizontal", "spacing": "sm",
                         "contents": line})
            if note:
                rows.append({"type": "text", "text": note, "size": "xs",
                             "color": "#888888", "wrap": True})
        for n in (b.get("notes") or []):
            rows.append({"type": "text", "text": n, "size": "xs",
                         "color": "#888888", "wrap": True})
        if not rows:
            continue
        header = {"type": "box", "layout": "vertical", "spacing": "sm",
                  "backgroundColor": color, "paddingAll": "12px", "contents": [
                      {"type": "text", "text": b["hotel"], "size": "md", "weight": "bold",
                       "color": "#ffffff", "wrap": True},
                  ]}
        if b.get("subtitle"):
            header["contents"].append({"type": "text", "text": b["subtitle"], "size": "xs",
                                       "color": "#ffffffcc", "wrap": True})
        header["contents"].append({"type": "text", "text": _LABELS.get(b["status"], ""),
                                   "size": "xs", "color": "#ffffffcc"})
        if links:
            footer_btns = [
                {"type": "button",
                 "style": "primary" if len(links) == 1 else "secondary",
                 "action": {"type": "uri",
                            "label": "查看連結" if len(links) == 1
                                     else f"查看連結 {i}",
                            "uri": u}}
                for i, u in enumerate(links, 1)]
        else:
            book_url = _lookup_url(booking_urls, b["hotel"])
            if book_url:
                action = {"type": "uri", "label": "線上訂房",
                          "uri": _with_stay(book_url, checkin, checkout)}
            else:
                action = {"type": "message", "label": "確認空房", "text": confirm_text}
            footer_btns = [{"type": "button", "style": "primary", "action": action}]
        bubble = {"type": "bubble", "header": header,
                  "body": {"type": "box", "layout": "vertical", "spacing": "sm",
                           "paddingAll": "12px", "contents": rows},
                  "footer": {"type": "box", "layout": "vertical", "spacing": "sm",
                             "contents": footer_btns}}
        url = str(images.get(b["hotel"]) or "").strip()
        if url:
            bubble["hero"] = {"type": "image", "url": url, "size": "full",
                              "aspectRatio": "20:13", "aspectMode": "cover"}
        bubbles.append(bubble)
    if not bubbles:
        return None
    who = f"{guest_name} " if guest_name else ""
    return {"altText": f"{who}房型房況與價格", "contents": {"type": "carousel", "contents": bubbles}}


def build_flex_from_report(report_text: str, *, guest_name: str = "",
                           images: dict | None = None, confirm_text: str = "我想確認空房與價格",
                           booking_urls: dict | None = None,
                           checkin: str = "", checkout: str = "") -> dict | None:
    """報告文字 -> Flex 訊息(解析+組卡一步; 失敗回 None)。"""
    text, links = extract_links(report_text)
    try:
        return build_flex(parse_room_report(text), guest_name=guest_name,
                          images=images, confirm_text=confirm_text, booking_urls=booking_urls,
                          checkin=checkin, checkout=checkout, links=links)
    except Exception:
        return None


def render(report_text: str, *, guest_name: str = "", images: dict | None = None,
           confirm_text: str = "我想確認空房與價格", booking_urls: dict | None = None,
           checkin: str = "", checkout: str = "", **_ignored) -> dict | None:
    """formats/ 統一介面: 報告文字 -> LINE flex 訊息 dict; 失敗回 None。"""
    flex = build_flex_from_report(clean_display_text(report_text), guest_name=guest_name,
                                  images=images, confirm_text=confirm_text,
                                  booking_urls=booking_urls,
                                  checkin=checkin, checkout=checkout)
    if not flex:
        return None
    return {"type": "flex", "altText": flex["altText"], "contents": flex["contents"]}
