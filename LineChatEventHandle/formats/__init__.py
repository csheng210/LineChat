"""formats/ - 由 maps.json 分類的 format 子key 選用的 LINE 訊息格式程式。

maps.json 範例: "1. 訂房與房況": {"agent": "room_agent", "ref": "...", "format": "flex_room_card.py"}。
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
