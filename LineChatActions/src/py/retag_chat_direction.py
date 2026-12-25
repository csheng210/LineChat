# -*- coding: utf-8 -*-
"""retag_chat_direction.py - 一次性修復: chat_history 中被誤記為客人方的我方訊息。

unread_preview.mjs 舊版把未讀對話框內所有訊息硬記 sender=客人、read=false,
使我方(Messaging API reply token / Flex 卡片)訊息在 UI 顯示為客人端。
本腳本依內容特徵把這些列改回 sender=帳號:
  - 通用卡片 header: 以「AI客服回覆」開頭(只有我方 Flex 卡片會带)
  - 房況卡片: 以民宿短名開頭且前 40 字含 ✅/❌/👉/⚠️/可連續入住
預設 dry-run 只列統計; --apply 才寫回。

用法( repo 根 ):
  LineChatEventHandle/.venv/Scripts/python.exe LineChatActions/src/py/retag_chat_direction.py [--apply]
"""
from __future__ import annotations

import argparse
import json
import sys

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[reportAttributeAccessIssue]
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
CHAT_DIR = ROOT / "Line-Data" / "chat_history"
CHANNELS = ROOT / "LineChatEventHandle" / "line_channels.json"

# 只收 Flex 卡片專屬標記; 不收純文字「客滿」(舊 prose 常含)
_MARKS = ("✅", "❌", "👉", "⚠️", "可連續入住")


def _accounts():
    names = set()
    if CHANNELS.is_file():
        try:
            for k in (json.loads(CHANNELS.read_text(encoding="utf-8")) or {}):
                names.add(str(k).strip())
        except Exception:
            pass
    names |= {"澎湖民宿藍海天晴", "澎湖民宿藍海風晴", "飛樂米_澎湖民宿"}
    # 短名: 排除「澎湖民宿…」全名, 只留卡片標題用的短名, 避免誤中舊 prose
    shorts = set()
    for n in names:
        if n.startswith("澎湖民宿"):
            shorts.add(n[len("澎湖民宿"):])
        elif n.startswith("飛樂米"):
            shorts.add("飛樂米")
        else:
            shorts.add(n)
    shorts.discard("")
    return names, shorts


def retag_messages(msgs, account, names, shorts):
    """回傳 (changed 列表, msgs); changed 為被改列的摘要。"""
    changed = []
    for m in msgs:
        if not isinstance(m, dict):
            continue
        if str(m.get("sender") or "") in names:
            continue
        c = str(m.get("content") or "").strip()
        if not c:
            continue
        head = c[:40]
        if c.startswith("AI客服回覆") or (
                any(c.startswith(s) for s in shorts) and any(k in head for k in _MARKS)):
            m["sender"] = account
            changed.append({"date": m.get("date"), "time": m.get("time"),
                            "content": c[:40]})
    return changed


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default=str(CHAT_DIR))
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    names, shorts = _accounts()
    total = 0
    for path in sorted(Path(args.dir).glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception as e:
            print(f"[skip] {path.name}: {e}")
            continue
        msgs = data.get("messages") or []
        account = str(data.get("account") or "")
        if not account:
            continue
        changed = retag_messages(msgs, account, names, shorts)
        if not changed:
            continue
        total += len(changed)
        print(f"[{ 'apply' if args.apply else 'dry  ' }] {path.name}: {len(changed)} 列")
        for c in changed[:6]:
            print(f"    {c['date']} {c['time']} {c['content']}")
        if args.apply:
            path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"共 {total} 列{'已寫回' if args.apply else '(dry-run, 未寫回)'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
