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
_TRAIL_PUNCT = ".,;:!?"


def extract_links(text, limit: int = 3):
    """抽出文字中的 http(s) 連結 -> (移除連結後文字, [連結])。\n\n
    依出現順序收集、去重, 最多 limit 個(預設 3); 結尾的中西文標點不視為連結一部分。
    """
    found = []

    def _repl(m):
        u = m.group(0).rstrip(_TRAIL_PUNCT)
        if u not in found and len(found) < limit:
            found.append(u)
        return ""

    cleaned = _URL_RE.sub(_repl, str(text or ""))
    return cleaned, found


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
