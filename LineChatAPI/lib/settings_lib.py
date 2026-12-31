"""settings_lib - 聊天頁設定 (Line-Data/settings.json).

目前欄位:
  nightlyDays      -- 夜間聊天同步回看天數 (1~30, 預設 2; nightly-sync.ps1 每輪現讀)
  syncDefaultRange -- 前端同步範圍 select 預設值 ('last'/'1'/'2'/'3'/'7'/'30'/'60')
  pretripMethod    -- 行前通知/消費明細傳送方式 ('web'=LINE WEB Playwright / 'push'=Messaging API, 預設 web)
"""
import json
import os
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]

RANGES = ["last", "1", "2", "3", "7", "30", "60"]
METHODS = ["web", "push"]
DEFAULTS = {"nightlyDays": 2, "syncDefaultRange": "2", "pretripMethod": "web"}


def _data_dir() -> Path:
    raw = os.environ.get("LINE_CHAT_DATA_DIR")
    p = Path(raw) if raw else REPO_ROOT / "Line-Data"
    return p if p.is_absolute() else (REPO_ROOT / p).resolve()


def settings_path() -> Path:
    return _data_dir() / "settings.json"


def load_settings() -> dict:
    out = dict(DEFAULTS)
    p = settings_path()
    try:
        j = json.loads(p.read_text("utf-8"))
        if isinstance(j, dict):
            d = j.get("nightlyDays")
            if isinstance(d, int) and 1 <= d <= 30:
                out["nightlyDays"] = d
            r = j.get("syncDefaultRange")
            if r in RANGES:
                out["syncDefaultRange"] = r
            m = j.get("pretripMethod")
            if m in METHODS:
                out["pretripMethod"] = m
    except Exception:
        pass
    return out


def save_settings(patch: dict) -> dict:
    cur = load_settings()
    d = patch.get("nightlyDays")
    if d is not None:
        d = int(d)
        if not (1 <= d <= 30):
            raise ValueError("nightlyDays 須為 1~30")
        cur["nightlyDays"] = d
    r = patch.get("syncDefaultRange")
    if r is not None:
        if r not in RANGES:
            raise ValueError("syncDefaultRange 不合法")
        cur["syncDefaultRange"] = r
    m = patch.get("pretripMethod")
    if m is not None:
        if m not in METHODS:
            raise ValueError("pretripMethod 不合法 (可用: web/push)")
        cur["pretripMethod"] = m
    p = settings_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(cur, ensure_ascii=False, indent=2), "utf-8")
    os.replace(tmp, p)
    return cur