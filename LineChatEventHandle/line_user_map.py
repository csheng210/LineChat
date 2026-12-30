"""line_user_map.py - LINE userId <-> (民宿, 顯示名) 對照表的累積器。

資料來源: events-line-message Kafka 事件(line_user.id/name/hotelname),
由 LineMessageHandler._flush 每批累積(比對未讀不中也記, 身分資料以 Kafka 為準)。
用途:
  - 建單鏈路: 由「民宿+顯示名」解析 userId, 寫入 mgr demand 的 LineUserId(民宿:userId);
  - 聊天頁/需求單面板: userId 反查聊天與 demand 的精確連結。

儲存: Line-Data/line_user_map/line_user_map.json, 以 userId 為 key:
  {
    "U496f...": {
      "user_id": "U496f...",
      "display_name": "陳玉芳",
      "hotelname": "藍海天晴",
      "previous_names": ["小陳"],
      "first_seen": "2026-12-28T16:34:00+08:00",
      "last_seen": "2026-12-28T16:36:00+08:00",
      "message_count": 2
    }
  }

讀寫慣例: 只有 LineChatEventHandle 會寫(每批 save 一次, tmp+os.replace 原子寫入);
其他程序(LineChatActions 等)只讀檔, 不寫。
"""
from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


class LineUserMap:
    """userId -> {display_name, hotelname, previous_names, first/last_seen, message_count}。"""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self._data: dict = {}
        self._dirty = False

    @classmethod
    def load(cls, path: Path | str) -> "LineUserMap":
        m = cls(path)
        m._read()
        return m

    def _read(self) -> None:
        try:
            j = json.loads(self.path.read_text("utf-8"))
        except Exception:
            self._data = {}
            return
        if isinstance(j, dict):
            self._data = {str(k): v for k, v in j.items() if isinstance(v, dict)}

    # ---- 写入 ----

    def record(self, user_id, name="", hotelname="", ts=None) -> bool:
        """記一筆事件。回傳是否有該 uid(空 uid 回 False)。

        顯示名變更 -> 舊名進 previous_names(反查舊名仍命中);
        民宿名/顯示名以最新事件為準; message_count 累加。
        """
        uid = str(user_id or "").strip()
        if not uid:
            return False
        name = str(name or "").strip()
        hotelname = str(hotelname or "").strip()
        now = ts or _now_iso()
        e = self._data.get(uid)
        if e is None:
            e = {
                "user_id": uid,
                "display_name": name,
                "hotelname": hotelname,
                "previous_names": [],
                "first_seen": now,
                "last_seen": now,
                "message_count": 0,
            }
            self._data[uid] = e
        if name and name != e.get("display_name"):
            old = str(e.get("display_name") or "")
            if old and old not in e["previous_names"]:
                e["previous_names"].append(old)
            e["display_name"] = name
        if hotelname:
            e["hotelname"] = hotelname
        e["last_seen"] = now
        e["message_count"] = int(e.get("message_count") or 0) + 1
        self._dirty = True
        return True

    def save(self) -> bool:
        """有變動才寫; tmp + os.replace 原子替換。回傳是否寫入。"""
        if not self._dirty:
            return False
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps(self._data, ensure_ascii=False, indent=2), "utf-8")
        os.replace(tmp, self.path)
        self._dirty = False
        return True

    # ---- 查询 ----

    def get(self, user_id) -> dict | None:
        return self._data.get(str(user_id or "").strip())

    def find_by_person(self, hotelname, person) -> list[dict]:
        """由「民宿+顯示名」互含比對(與 _resolve_fallback_record 同策略)。

        webhook 民宿名可能是縮寫(藍海天晴 vs 澎湖民宿藍海天晴), 顯示名可能與
        檔名略有差異, 故採互相包含; 比對現名與 previous_names。
        多筆命中 = 同名不同人(或同人多帳號), 全部回傳由呼叫端決定(如標 ambiguous)。
        依 last_seen 新到舊排序。
        """
        h = str(hotelname or "").strip()
        p = str(person or "").strip()
        if not h or not p:
            return []
        out = []
        for e in self._data.values():
            names = [str(e.get("display_name") or "")] + [str(n) for n in (e.get("previous_names") or [])]
            if not any(n and (n in p or p in n) for n in names):
                continue
            eh = str(e.get("hotelname") or "")
            if not (eh in h or h in eh):
                continue
            out.append(e)
        # 精確顯示名優先, 其後依 last_seen 新到舊(互含命中但名稱不同者排後)。
        def _rank(e):
            exact = 1 if str(e.get("display_name") or "") == p else 0
            return (exact, str(e.get("last_seen") or ""))
        out.sort(key=_rank, reverse=True)
        return out

    @staticmethod
    def composite(hotelname, user_id) -> str:
        """mgr Demand.LineUserId 的複合值格式: 「民宿:userId」。"""
        return f"{str(hotelname or '').strip()}:{str(user_id or '').strip()}"