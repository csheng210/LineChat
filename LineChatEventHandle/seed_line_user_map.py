#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""seed_line_user_map.py - 一次性: 把 chat_line_message_unread 的既有 line_user 灌進 line_user_map。

用法 (LineChatEventHandle 目錄):
  .venv\Scripts\python.exe seed_line_user_map.py [--dry-run]

unread 檔內容: [{event, line_user:{id,name,hotelname}, message:{send_time,...}, timestamp}]。
逐檔逐項 record() 後 save(); 重跑安全(record 冪等, 只累加 message_count 與 last_seen)。
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import config
from line_user_map import LineUserMap


def _norm_ts(raw) -> str | None:
    s = str(raw or "").strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(s, fmt).astimezone().isoformat(timespec="seconds")
        except ValueError:
            continue
    return None


def main() -> int:
    ap = argparse.ArgumentParser(description="seed line_user_map from unread files")
    ap.add_argument("--dry-run", action="store_true", help="只統計不落盤")
    args = ap.parse_args()

    m = LineUserMap.load(config.LINE_USER_MAP_FILE)
    before = len(m._data)
    files = sorted(config.CHAT_LINE_MESSAGE_UNREAD_DIR.glob("*.json"))
    items = 0
    for f in files:
        try:
            arr = json.loads(f.read_text("utf-8"))
        except Exception as exc:
            print(f"[skip] {f.name}: {exc}")
            continue
        if not isinstance(arr, list):
            continue
        for it in arr:
            if not isinstance(it, dict):
                continue
            lu = it.get("line_user") or {}
            uid = str(lu.get("id") or "").strip()
            if not uid:
                continue
            ts = _norm_ts((it.get("message") or {}).get("send_time") or it.get("timestamp"))
            m.record(uid, lu.get("name") or "", lu.get("hotelname") or "", ts=ts)
            items += 1

    print(f"unread 檔: {len(files)} | 事件項: {items} | map: {before} -> {len(m._data)} 筆")
    if not args.dry_run:
        m.save()
        print(f"已寫入: {config.LINE_USER_MAP_FILE}")
    else:
        print("(dry-run: 不落盤)")
    return 0


if __name__ == "__main__":
    sys.exit(main())