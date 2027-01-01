"""room_gallery_tools.py -- 官網房間 Gallery 頁面抓取 -> 房間資訊清單.

來源: https://www.summer-blue.com/Room.aspx/Gallery/{gallery_id}
每間房的區塊以 <img src="/images/SB-Rooms/subicon10.png"> 分隔, 区块内:
  - 房名/pdid:  <a href="/product/item/?pdid=N" title="房名"><span class="room_header"> 房名</span></a>
  - 照片:       <img class="w-100 img-thumbnail p-2" src="/Resources/...jpg"> (相對路徑, 含 CJK/逗號)
  - 價格:       <span class="room_subtitle"><strong>旺季4/1~10/31：</strong>(平日<span class="room_subtitle2">2480</span>，假日<span class="room_subtitle2">2880</span>)</span>
                (巢狀 span; 页面只有旺季價, 無淡季價)

照片相對路徑補成絕對網址時需 percent-encode(CJK); 逗號是 URL 合法字元, safe 保留。

房間詳情頁(/product/item/?pdid=N)該房的照片集中在 Resources\...\catalog_房型名\
目錄(約 10 張); src 含 HTML entity(CJK)與反斜線路徑, 部分帶 ,wNNN 縮圖變體。
fetch_room_page_photos() 抓該頁全部房型照片(全解析度, 去重、去縮圖變體)。
"""
from __future__ import annotations

import html as _html
import re
from urllib.parse import quote

import requests

BASE_URL = "https://www.summer-blue.com"
DEFAULT_TIMEOUT = 15.0

# 三家民宿: 名稱 -> {cpid(與 mgr125 空房系統一致), gallery(官網Gallery頁)}
HOTELS = {
    "藍海風晴": {"cpid": "1", "gallery_id": "1"},
    "藍海天晴": {"cpid": "2", "gallery_id": "2"},
    "飛樂米": {"cpid": "105", "gallery_id": "105"},
}

# 民宿名正規化: 先比辨識度高的關鍵詞再比「藍海」前綴, 避免前綴衝突
# (例「藍海風晴」同時含「藍海」與「風晴」, 若先比「藍海」會分不清兩家)
_HOTEL_KEYS = (
    ("風晴", "藍海風晴"),
    ("天晴", "藍海天晴"),
    ("飛樂米", "飛樂米"),
    ("飛樂", "飛樂米"),
    ("藍海風晴", "藍海風晴"),
    ("藍海天晴", "藍海天晴"),
)

_SEP = '<img src="/images/SB-Rooms/subicon10.png">'
_PDID_RE = re.compile(r'href="/product/item/\?pdid=(\d+)"')
_TITLE_RE = re.compile(r'title="([^"]+)"')
_HEADER_RE = re.compile(r'<span class="room_header">\s*([^<]+?)\s*</span>')
_IMG_RE = re.compile(r'<img class="w-100 img-thumbnail p-2" src="([^"]+)"')
_PRICE_RE = re.compile(
    r'旺季[^<]*</strong>.*?平日<span[^>]*>\s*([\d,]+)\s*</span>\s*[，,]\s*假日<span[^>]*>\s*([\d,]+)\s*</span>',
    re.S)


def normalize_hotel(text) -> str:
    """自由文字 -> 民宿標準名("藍海風晴"/"藍海天晴"/"飛樂米"); 認不出來回 ""。"""
    s = str(text or "")
    if not s:
        return ""
    for key, name in _HOTEL_KEYS:
        if key in s:
            return name
    return ""


def photo_absolute_url(rel_path: str) -> str:
    """Gallery 圖片相對路徑 -> 絕對網址(CJK percent-encode; 逗號保留)。"""
    path = str(rel_path or "").strip()
    if not path:
        return ""
    if path.startswith("http://") or path.startswith("https://"):
        return path
    if not path.startswith("/"):
        path = "/" + path
    return BASE_URL + quote(path, safe="/,:@")


def gallery_url(hotel: str) -> str:
    """民宿標準名 -> Gallery 頁網址; 認不出來回 ""。"""
    info = HOTELS.get(str(hotel or "").strip())
    return f"{BASE_URL}/Room.aspx/Gallery/{info['gallery_id']}" if info else ""


def parse_gallery_rooms(html_text: str) -> list:
    """Gallery 頁 HTML -> 房間清單(頁面顯示順序):

    [{"name", "pdid", "photo_url", "price_weekday", "price_holiday", "detail_url"}]
    價格是字串(已去逗號); 缺價格的房間 price_weekday/price_holiday 為 ""。
    """
    text = str(html_text or "")
    rooms = []
    for block in text.split(_SEP)[1:]:
        block = block[:4000]  # 區塊截斷, 避免吃到下一間房的資料
        pm = _PDID_RE.search(block)
        if not pm:
            continue
        pdid = pm.group(1)
        nm = _HEADER_RE.search(block) or _TITLE_RE.search(block)
        name = nm.group(1).strip() if nm else ""
        if not name:
            continue
        im = _IMG_RE.search(block)
        photo = photo_absolute_url(im.group(1)) if im else ""
        pr = _PRICE_RE.search(block)
        rooms.append({
            "name": name,
            "pdid": pdid,
            "photo_url": photo,
            "price_weekday": pr.group(1).replace(",", "") if pr else "",
            "price_holiday": pr.group(2).replace(",", "") if pr else "",
            "detail_url": f"{BASE_URL}/product/item/?pdid={pdid}",
        })
    return rooms


def fetch_gallery_rooms(hotel: str, *, timeout: float = DEFAULT_TIMEOUT) -> list:
    """抓某家民宿的 Gallery 頁 -> 房間清單; 抓取/解析失敗拋例外(呼叫端處理)。"""
    info = HOTELS.get(str(hotel or "").strip())
    if not info:
        raise ValueError(f"未知的民宿名稱: {hotel}")
    url = gallery_url(hotel)
    resp = requests.get(url, timeout=timeout,
                        headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) room-info-client/1.0"})
    if resp.status_code != 200:
        raise RuntimeError(f"Gallery 頁 HTTP {resp.status_code}: {url}")
    return parse_gallery_rooms(resp.text)


def match_rooms(rooms: list, room_name: str, limit: int = 9):
    """房名模糊匹配 -> (選出的房間, 註記或 "")。

    有 room_name: 雙向子字串比對(去空白); 匹配到就全列(通常一筆), 一筆都沒有
    -> 退前九間 + 註記。無 room_name: 取頁面顯示順序前九間。
    (九間 + 一張「更多房間資訊」卡 = 10 頁, 仍在 carousel 12 bubble 上限內)
    """
    rooms = list(rooms or [])
    query = re.sub(r"\s+", "", str(room_name or ""))
    if not query:
        return rooms[:limit], ""
    hits = [r for r in rooms
            if query and (query in re.sub(r"\s+", "", str(r.get("name") or ""))
                          or re.sub(r"\s+", "", str(r.get("name") or "")) in query)]
    if hits:
        return hits, ""
    return rooms[:limit], f"(找不到「{room_name}」這個房型, 先列出前 {min(limit, len(rooms))} 間房間)"


# ---------- 房間詳情頁照片 ----------

# 詳情頁 <img src>: 值可能是 "...jpg 600w"(srcset 殘留), 取空白前第一段。
_DETAIL_IMG_RE = re.compile(r'<img[^>]+src="([^"]+)"', re.I)
# 房型照片集中在 catalog_房型名 目錄; logo/手繪圖/etc 不在其中。
_CATALOG_MARK = "catalog_"
# 縮圖變體(D81_4029-sea,w600.jpg): 取全解析度, 排除 ,wNNN。
_THUMB_RE = re.compile(r",w\d+\.(jpe?g|png)", re.I)
# 單頁照片上限(carousel 12 bubble 上限留餘裕)。
_MAX_ROOM_PHOTOS = 10
# 詳情頁 Google Maps 嵌入的 place_id(行程卡「導航」按鈕用)。
_PLACE_ID_RE = re.compile(r"place_id:(ChIJ[A-Za-z0-9_-]+)")


def extract_place_id(html_text) -> str:
    """詳情頁 HTML -> Google place_id; 無 -> ''."""
    m = _PLACE_ID_RE.search(str(html_text or ""))
    return m.group(1) if m else ""


# embed 頁內座標對(lat,lng); 延遲/經度範圍過濾掉像素雜湊值。
_PLACE_COORD_RE = re.compile(r"(?<!\d)([-+]?\d{1,2}\.\d{3,})\s*,\s*([-+]?\d{1,3}\.\d{3,})")
# 詳情頁 iframe 內嵌的 Google Maps API key(embed 頁解析座標用)。
_EMBED_KEY_RE = re.compile(r"[?&]key=([A-Za-z0-9_\-]+)")


def extract_place_coords(html_text) -> tuple:
    """HTML -> (lat, lng) 第一組合法座標; 無 -> (0.0, 0.0)."""
    for m in _PLACE_COORD_RE.finditer(str(html_text or "")):
        lat, lng = float(m.group(1)), float(m.group(2))
        if -90 <= lat <= 90 and -180 <= lng <= 180:
            return lat, lng
    return 0.0, 0.0


# 「集合地點」區塊後的 <p> 說明文字(旅客集合/動線說明).
_MEET_DESC_RE = re.compile(r"集合地點.*?<p>(.*?)</p>", re.S)


def extract_meeting_desc(html_text) -> str:
    """詳情頁「集合地點」區塊 <p> 說明 -> 純文字; 無 -> ''."""
    m = _MEET_DESC_RE.search(str(html_text or ""))
    if not m:
        return ""
    s = _html.unescape(m.group(1))
    s = re.sub(r"<[^>]+>", "", s)
    return re.sub(r"\s+", " ", s).strip()


def extract_embed_key(html_text) -> str:
    """詳情頁 iframe src -> Google Maps API key; 無 -> ''."""
    m = _EMBED_KEY_RE.search(str(html_text or ""))
    return m.group(1) if m else ""


def fetch_place_coords_via_embed(place_id: str, api_key: str, *,
                                 timeout: float = DEFAULT_TIMEOUT) -> tuple:
    """embed v1 place 頁 -> (lat, lng); 任何失敗回 (0.0, 0.0)(不拋例外)."""
    if not place_id or not api_key:
        return (0.0, 0.0)
    u = ("https://www.google.com/maps/embed/v1/place"
         "?key={}&q=place_id:{}&language=zh-TW".format(api_key, place_id))
    try:
        resp = requests.get(u, timeout=timeout,
                            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) room-info-client/1.0"})
        if resp.status_code != 200:
            return (0.0, 0.0)
        return extract_place_coords(resp.text)
    except Exception:  # noqa: BLE001 - 座標補抓失敗不擋卡片
        return (0.0, 0.0)


def _detail_photo_url(raw: str) -> str:
    """詳情頁 img src -> LINE 可用的 https 網址; 不合條件回 ""。

    原始值例: https://www.summer-blue.com\Resources\&#x85CD;..._1\catalog_馬公海景四人房\D81_4029-sea.jpg
    處理: HTML entity 解碼 -> 反斜線轉斜線 -> 取首段(去 srcset 寬度殘留)
    -> 排除縮圖變體 -> 只留 catalog_ 目录 -> percent-encode。
    """
    s = _html.unescape(str(raw or "").strip()).split()[0] if raw else ""
    if not s:
        return ""
    s = s.replace("\\", "/")
    if _THUMB_RE.search(s):
        return ""
    if _CATALOG_MARK not in s:
        return ""
    if not s.lower().startswith(("http://", "https://")):
        s = BASE_URL + (s if s.startswith("/") else "/" + s)
    return quote(s, safe="/,:@?=&")


def parse_room_page_photos(html_text: str) -> list:
    """房間詳情頁 HTML -> 該房照片網址清單(頁面順序, 去重, 上限 10 張)。"""
    out, seen = [], set()
    for m in _DETAIL_IMG_RE.finditer(str(html_text or "")):
        u = _detail_photo_url(m.group(1))
        if u and u not in seen:
            seen.add(u)
            out.append(u)
        if len(out) >= _MAX_ROOM_PHOTOS:
            break
    return out


def fetch_page_photos_and_place_id(detail_url: str, *, timeout: float = DEFAULT_TIMEOUT) -> tuple:
    """抓房間詳情頁 -> (照片清單, place_id, (lat,lng), 集合地點說明); 失敗拋例外。"""
    u = str(detail_url or "").strip()
    if not u:
        raise ValueError("缺少詳情頁網址")
    resp = requests.get(u, timeout=timeout,
                        headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) room-info-client/1.0"})
    if resp.status_code != 200:
        raise RuntimeError(f"詳情頁 HTTP {resp.status_code}: {u}")
    photos = parse_room_page_photos(resp.text)
    pid = extract_place_id(resp.text)
    coords = extract_place_coords(resp.text)
    if pid and not (coords[0] or coords[1]):
        # 詳情頁只有 place_id; 座標在 embed 頁 -> 用內嵌 key 補抓一次.
        coords = fetch_place_coords_via_embed(pid, extract_embed_key(resp.text),
                                              timeout=timeout)
    return photos, pid, coords, extract_meeting_desc(resp.text)


def fetch_room_page_photos(detail_url: str, *, timeout: float = DEFAULT_TIMEOUT) -> list:
    """抓房間詳情頁 -> 該房照片清單; 抓取/解析失敗拋例外(呼叫端處理)。"""
    photos, _pid = fetch_page_photos_and_place_id(detail_url, timeout=timeout)
    return photos
