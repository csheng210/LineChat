"""formats/ - 由 maps.json 分類的 format 子key 選用的 LINE 訊息格式程式。

maps.json 範例: "1. 線上訂房與空房查詢與房間資訊": {"agent": "room_agent", "ref": "...", "format": "flex_room_card.py"}。
MessageReceviedHandler 把參考內容(text)交給本目錄對應模組的 render(),
得到 LINE 訊息 dict(例 {"type": "flex", "altText": ..., "contents": ...});
無 format 或算繪失敗回 None, 呼叫端降級純文字。

各格式模組的介面约定:
    render(text, *, guest_name="", images=None, confirm_text=..., **kwargs) -> dict | None
    text = 參考內容(如 room_agent 空房報告); 解析/算繪失敗回 None。
"""
from __future__ import annotations

import importlib
import re


def load(name):
    """format 名稱("flex_room_card" 或 "flex_room_card.py") -> 模組; 失敗回 None。"""
    mod = str(name or "").strip()
    if mod.endswith(".py"):
        mod = mod[:-3]
    if not mod or "." in mod or "/" in mod or "\\" in mod:
        return None
    try:
        return importlib.import_module("formats." + mod)
    except Exception as e:
        print(f"[formats] 格式模組載入失敗 {mod}: {e}")
        return None


_LITERAL_ESCAPES = (("\\r\\n", "\n"), ("\\n", "\n"), ("\\r", "\n"), ("\\t", "    "))


def clean_display_text(text) -> str:
    """顯示層文字清理: 字面 \\n / \\t escaping 符號 -> 真實換行/縮排,
    3+ 連續換行收斂為 2, 逐列去尾空白與首尾空白。空 -> ""。"""
    s = str(text or "")
    for lit, real in _LITERAL_ESCAPES:
        s = s.replace(lit, real)
    s = re.sub(r"\n{3,}", "\n\n", s)
    return "\n".join(ln.rstrip() for ln in s.split("\n")).strip()


_URL_RE = re.compile(r"https?://[^\s\uff0c\u3002\u3001\uff1b\uff01\uff1f\uff08\uff09\u300c\u300d\u300e\u300f\u3010\u3011\u3008\u3009<>\"']+")
_MD_LINK_RE = re.compile(r"\[([^\]\n]{1,20})\]\((https?://[^)\s]+)\)")
_TRAIL_PUNCT = ".,;:!?"
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def extract_links(text, limit: int = 3):
    """抽出文字中的連結 -> (移除連結後文字, [ {"url":..., "label":...} ])。

    兩種來源, 依出現順序收集、去重, 最多 limit 個(預設 3):
      1. markdown 連結 [按鈕文字](https://...)          -> label = 按鈕文字
      2. 裸網址: 取同一行網址前最近一段文字(以：:、，,。；;（( 切段,
         含中文且 <=16 字)                                -> label = 該段文字
    取不到 label 時留空, 呼叫端用 link_button_label() 給預設文字。
    """
    s = str(text or "")
    links = []

    def add(url, label=""):
        url = str(url or "").rstrip(_TRAIL_PUNCT)
        if not url or len(links) >= limit:
            return ""
        if any(l["url"] == url for l in links):
            return ""
        links.append({"url": url, "label": str(label or "").strip()[:16]})
        return ""

    def _md_repl(m):
        return add(m.group(2), m.group(1))

    s = _MD_LINK_RE.sub(_md_repl, s)

    def _bare_repl(m):
        line_start = s.rfind("\n", 0, m.start()) + 1
        prev = s[line_start:m.start()]
        pieces = [x for x in re.split(r"[\uff1a:\u3001\uff0c,\u3002\uff1b;\uff08(]", prev)
                       if x.strip()]
        piece = pieces[-1].strip() if pieces else ""
        label = piece if (1 < len(piece) <= 16 and _CJK_RE.search(piece)) else ""
        return add(m.group(0), label)

    cleaned = _URL_RE.sub(_bare_repl, s)
    return cleaned, links


def link_button_label(lk, index: int, total: int) -> str:
    """連結 dict -> 按鈕文字: 優先用連結自帶文字; 否則「查看連結」(多條加編號)。"""
    label = str((lk or {}).get("label") or "").strip()
    if label:
        return label
    return "查看連結" if total == 1 else f"查看連結 {index}"


def render(name, text, **kwargs):
    """依 format 名稱算繪參考內容; 回傳 LINE 訊息 dict, 失敗回 None。"""
    m = load(name)
    if m is None:
        return None
    fn = getattr(m, "render", None)
    if not callable(fn):
        print(f"[formats] {name} 缺少 render() 介面")
        return None
    try:
        return fn(text, **kwargs)
    except Exception as e:
        print(f"[formats] {name} 算繪例外: {e}")
        return None
