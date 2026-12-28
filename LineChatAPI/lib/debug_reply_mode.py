"""debug_reply_mode - AI 自動回覆開關(GET/POST /api/debug/reply-mode)。

狀態檔 Line-Data/debug_send_only.json 由 LineChatEventHandle 共用:
  - EventHandle 主迴圈每輪 reload_debug_flags() 重讀, 不用重啟;
  - 檔案不存在時 EventHandle 沿用自身 env/預設(ON=只直回特殊使用者)。
sendOnlySpecialUser 語意(與 EventHandle DEBUG_SEND_ONLY_SPECIALUSER 相同):
  - true : AI 只直接回覆 DEBUG_SEND_ONLY_USER_ID 的客人(其餘留建議, 管理者自己回);
  - false: AI 直接回覆所有客人(全自動)。
本檔在 import 時讀環境變數, 上層 main.py 須先 load_env_file() 再 import。
"""
from __future__ import annotations

import json
import os
import threading
from datetime import datetime
from pathlib import Path

_lock = threading.Lock()
# 本檔在 LineChatAPI/lib/ 下, parents[2] = repo 根 LineChat
_repo_root = Path(__file__).resolve().parents[2]
DEBUG_FLAGS_FILE = Path(os.environ.get("DEBUG_FLAGS_FILE") or (_repo_root / "Line-Data" / "debug_send_only.json"))
DEBUG_SEND_ONLY_USER_ID = (os.environ.get("DEBUG_SEND_ONLY_USER_ID") or "").strip()


def _default_enabled() -> bool:
    raw = (os.environ.get("DEBUG_SEND_ONLY_SPECIALUSER") or "").strip().upper()
    return raw not in ("OFF", "FALSE", "0", "NO")


def _read_state() -> dict | None:
    try:
        data = json.loads(DEBUG_FLAGS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return None
    v = data.get("sendOnlySpecialUser")
    if not isinstance(v, bool):
        return None
    return {"sendOnlySpecialUser": v, "updatedAt": str(data.get("updatedAt") or "")}


def _write_state(send_only: bool) -> dict:
    payload = {
        "sendOnlySpecialUser": bool(send_only),
        "updatedAt": datetime.now().astimezone().isoformat(timespec="seconds"),
    }
    DEBUG_FLAGS_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = DEBUG_FLAGS_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, DEBUG_FLAGS_FILE)
    return {"sendOnlySpecialUser": payload["sendOnlySpecialUser"], "updatedAt": payload["updatedAt"]}


def get_state() -> dict:
    """回傳目前開關狀態; 檔案不存在時以 env 預設建立檔案(單一真相來源)。"""
    with _lock:
        state = _read_state()
        if state is None:
            state = _write_state(_default_enabled())
        state["userId"] = DEBUG_SEND_ONLY_USER_ID
        state["file"] = str(DEBUG_FLAGS_FILE)
        return state


def set_state(send_only: bool) -> dict:
    """寫入開關狀態(EventHandle 主迴圈下一輪 poll 即生效)。"""
    with _lock:
        state = _write_state(send_only)
        state["userId"] = DEBUG_SEND_ONLY_USER_ID
        state["file"] = str(DEBUG_FLAGS_FILE)
        return state
