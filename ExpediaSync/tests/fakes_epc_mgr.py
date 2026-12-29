# -*- coding: utf-8 -*-
"""fakes_epc_mgr.py - EPC <-> mgr125 story 模擬測試用 fake (全記憶體, 無網路/瀏覽器)。

  FakeMgr      mgr125: 空房 (freeproductquery 風格列) + 需求單/訂房狀態 + HTML 頁面
  FakeEpc      EPC 庫存: (htid, rid, date) -> {open, inv}; apply() 吃 _build_payload payload
  FakePage     pg.evaluate(FETCH_JS, {url, body}) 代理: INVENTORY_API -> FakeEpc.apply
  FakeSession  mgr_demand_delete_rooms._new_session 代理 (get/post -> FakeMgr)
  FakeProducer KafkaProducer 代理: 擷取 (topic, key, value)
"""
from __future__ import annotations

import datetime as _dt
import html as _html
import json
import re


class FakeMgr:
    """mgr125 假狀態: 各 cpid 房表 + 訂房列 (conf 鍵)。"""

    ROOMS = {
        "2": ("藍海天晴", [(501, "陽台四人房", 4), (502, "海景二人房", 2), (503, "榕樹二人房", 2)]),
        "1": ("藍海風晴", []),
        "105": ("飛樂米", []),
    }

    def __init__(self):
        self.bookings: list[dict] = []
        self.next_dmid = 9000
        self.next_bkid = 100
        self.updated_memos: list[str] = []   # basicupdate 的 Memo 記錄
        self.fetch_calls: list[tuple] = []   # (cpid, dtstart)

    # ---- 房表 ----
    def cpname(self, cpid) -> str:
        return self.ROOMS.get(str(cpid), ("?", []))[0]

    def room_name(self, cpid, pdid) -> str:
        for pid, name, _t in self.ROOMS.get(str(cpid), ("", []))[1]:
            if pid == int(pdid):
                return name
        return ""

    def booked_on(self, cpid, pdid, date) -> int:
        return sum(b["qty"] for b in self.bookings
                   if str(b["cpid"]) == str(cpid) and int(b["pdid"]) == int(pdid)
                   and date in b["nights"])

    def free_rooms_rows(self, cpid, dtstart) -> list[dict]:
        """freeproductquery 風格: dtstart 起 7 天窗口 x 房型列。"""
        self.fetch_calls.append((str(cpid), dtstart))
        d0 = _dt.date.fromisoformat(dtstart)
        cp, rooms = self.ROOMS.get(str(cpid), ("?", []))
        out = []
        for i in range(7):
            d = (d0 + _dt.timedelta(days=i)).isoformat()
            for pid, name, total in rooms:
                now = max(0, total - self.booked_on(cpid, pid, d))
                out.append({"CPID": int(cpid) if str(cpid).isdigit() else cpid,
                            "CPName": cp, "PDID": pid, "PDName": name,
                            "Date": d, "PdCount": total, "NowPdCount": now,
                            "NowQueueCount": 0})
        return out

    # ---- 訂房 ----
    def add_booking(self, conf, cpid, pdid, nights, qty=1, guest="", tel="",
                    checkin="", checkout="", property_="", room="",
                    source="", memo="") -> dict:
        b = {"conf": conf, "cpid": str(cpid), "pdid": int(pdid), "qty": int(qty),
             "nights": list(nights), "guest": guest, "tel": tel,
             "checkin": checkin, "checkout": checkout, "property": property_,
             "room": room, "source": source, "memo": memo,
             "dmid": self.next_dmid, "bkids": {}}
        self.next_dmid += 1
        for n in nights:
            b["bkids"][n] = self.next_bkid
            self.next_bkid += 1
        self.bookings.append(b)
        return b

    def find_by_conf(self, conf):
        for b in self.bookings:
            if b["conf"] == conf:
                return b
        return None

    def cancel_by_bkid(self, bkid):
        want = str(bkid)
        for b in self.bookings:
            if want in {str(v) for v in b["bkids"].values()}:
                self.bookings.remove(b)
                return b
        return None

    def bookings_for_dmid(self, dmid) -> list[dict]:
        return [b for b in self.bookings if b["dmid"] == int(dmid)]

    # ---- mgr125 HTML (BIG5) ----
    def _enc(self, text: str) -> bytes:
        return text.encode("big5", errors="replace")

    def keyword_hits_html(self, keyword: str) -> bytes:
        conf = keyword[3:] if keyword.startswith("EPC") else keyword
        b = self.find_by_conf(conf)
        if not b:
            return self._enc("<table></table>")
        return self._enc(
            f'<tr class="odd"><td>'
            f'<a href="/demand/item/{b["dmid"]}">{b["guest"]}</a>'
            f'<br /><a href="tel:{b["tel"]}">{b["tel"]}</a></td></tr>')

    def item_html(self, dmid) -> bytes:
        b = next((x for x in self.bookings if x["dmid"] == int(dmid)), None)
        memo = _html.escape(b["memo"]) if b else ""
        return self._enc(
            '<input name="__RequestVerificationToken" type="hidden" value="TOK-%s" />'
            '<input name="DMID" value="%s" />'
            '<input name="CRUserID" value="114" />'
            '<input name="CRUserName" value="管理員" />'
            '<input name="CRDate" value="2026-01-01 00:00" />'
            '<input name="UPTDate" value="2026-01-01 00:00" />'
            '<input name="UPTUserID" value="114" />'
            '<input name="CompanyID" value="2" />'
            '<input name="State" value="0" />'
            '<input name="Adult" value="2" />'
            '<input name="Child" value="0" />'
            '<input name="Baby" value="0" />'
            '<textarea name="Memo">%s</textarea>' % (dmid, dmid, memo))

    def room_list_html(self, dmid) -> bytes:
        rows = []
        for b in self.bookings_for_dmid(dmid):
            cp = self.cpname(b["cpid"])
            pdname = self.room_name(b["cpid"], b["pdid"])
            for n in b["nights"]:
                rows.append(
                    f'<tr class="pdroom productItem"><td class="room_date">{n}</td>'
                    f'<td class="pdname"><span class="cpname">{cp}</span>'
                    f'<span class="mainpdname">{pdname}</span>'
                    f'<span class="confirmcount">{b["qty"]}</span></td>'
                    f'<td><span class="del_bk k-button" bkid="{b["bkids"][n]}">刪除</span></td></tr>')
        return self._enc("<table>" + "".join(rows) + "</table>")


class _Resp:
    def __init__(self, content: bytes, text: str | None = None, status_code: int = 200):
        self.content = content
        self._text = text
        self.status_code = status_code

    @property
    def text(self) -> str:
        if self._text is not None:
            return self._text
        return _html.unescape(self.content.decode("big5", errors="replace"))

    def json(self):
        return json.loads(self.content.decode("utf-8"))


class FakeSession:
    """mgr_demand_delete_rooms._new_session 代理。"""

    def __init__(self, mgr: FakeMgr):
        self.mgr = mgr
        self.headers: dict = {}
        self.posts: list[tuple] = []

    def get(self, url, params=None, timeout=None):
        params = params or {}
        if url.endswith("/demand/listkeyword"):
            body = self.mgr.keyword_hits_html(params.get("keyword", ""))
        elif "/demand/item/" in url:
            body = self.mgr.item_html(url.rsplit("/", 1)[-1])
        elif url.endswith("/demand/MainProductList"):
            body = self.mgr.room_list_html(params.get("dmid", ""))
        else:
            body = b"<table></table>"
        return _Resp(body)

    def post(self, url, data=None, timeout=None, headers=None):
        data = data or {}
        self.posts.append((url, data))
        if url.endswith("/demand/basicupdate"):
            self.mgr.updated_memos.append(data.get("Memo", ""))
            return _Resp("OK".encode("big5", errors="replace"), text="資料已更新")
        if url.endswith("/demand/MainProductBookingDelete"):
            self.mgr.cancel_by_bkid(data.get("bkid"))
            return _Resp(json.dumps({"State": 1}).encode("utf-8"))
        return _Resp(b"")


class FakeEpc:
    """EPC 庫存假狀態: (htid, rid, date) -> {"open": bool, "inv": int}。"""

    def __init__(self):
        self.cells: dict = {}
        self.post_log: list[dict] = []

    def seed(self, htid, rid, dates, open=True, inv=0):
        for d in dates:
            self.cells[(str(htid), str(rid), d)] = {"open": open, "inv": inv}

    def apply(self, htid, payload):
        """吃 _build_payload 輸出: closed -> 開/關房; availability -> 庫存。"""
        d0 = _dt.date.fromisoformat(payload["startDate"])
        d1 = _dt.date.fromisoformat(payload["endDate"])
        for entry in payload.get("availability", []):
            rid = str(entry["roomTypeId"])
            self.post_log.append({"htid": str(htid), "rid": rid,
                                  "closed": entry.get("closed"),
                                  "availability": entry.get("availability"),
                                  "start": payload["startDate"],
                                  "end": payload["endDate"]})
            d = d0
            while d <= d1:
                cell = self.cells.setdefault((str(htid), rid, d.isoformat()),
                                             {"open": True, "inv": 0})
                if "closed" in entry:
                    cell["open"] = not entry["closed"]
                if entry.get("availability") is not None:
                    cell["inv"] = int(entry["availability"])
                d += _dt.timedelta(days=1)

    def slice(self, htid, start, end) -> dict:
        out = {}
        for (h, rid, d), v in self.cells.items():
            if h == str(htid) and start <= d <= end:
                out[(rid, d)] = dict(v)
        return out

    def get(self, htid, rid, date):
        return self.cells.get((str(htid), str(rid), date))

    def posted_rids(self) -> set:
        return {e["rid"] for e in self.post_log}


class FakePage:
    """pg.evaluate 代理: INVENTORY_API POST -> FakeEpc.apply。"""

    def __init__(self, epc: FakeEpc):
        self.epc = epc

    def evaluate(self, script, arg):
        m = re.search(r"properties/(\d+)/", (arg or {}).get("url", ""))
        htid = m.group(1) if m else "?"
        payload = json.loads((arg or {}).get("body") or "{}")
        self.epc.apply(htid, payload)
        return {"status": 200,
                "text": json.dumps({"successful": True,
                                    "updateInformation": {"updatedCount": 1},
                                    "error": None})}

    def goto(self, *a, **kw):
        pass

    def close(self):
        pass


class _Future:
    def get(self, timeout=None):
        return ("partition-0", 0)


class FakeProducer:
    """KafkaProducer 代理: 擷取 send()。"""

    def __init__(self):
        self.sent: list[dict] = []

    def send(self, topic, key=None, value=None):
        self.sent.append({"topic": topic, "key": key, "value": value})
        return _Future()

    def flush(self, timeout=None):
        pass

    def close(self, timeout=None):
        pass
