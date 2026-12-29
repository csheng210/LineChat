# -*- coding: utf-8 -*-
r"""test_epc_mgr_story.py - EPC <-> mgr125 雙向 story 模擬測試 (全 fake, 無網路/瀏覽器)。

Story case:
  step1  EPC 新訂單 EP001 -> watcher 發 new_booking -> handler 呼叫 insert 腳本 -> mgr 建需求單
  step2  mgr -> EPC 同步: 陽台四人房 3 晚客滿 -> EPC 關房 3/10~3/12 (diff-only 報告)
  step3  EPC 取消 EP001 -> watcher 發 cancellation -> handler 呼叫 delete 腳本 -> mgr 釋出房間
  step4  mgr -> EPC 同步: 陽台四人房 可訂 -> EPC 開回
  step5  gate 驗證: last_published.ids 未 ack -> sync 阻擋 (exit 4 + 失敗報告); ack 後 -> 通過
  final  無異動重跑: 報告只列 (另 N 項與 EPC 現值相同, 未列入) + 0 家有異動

執行:
  ExpediaSync\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_epc_mgr_story.py" -v
  (或 .venv\Scripts\python.exe tests\test_epc_mgr_story.py)
"""
from __future__ import annotations

import datetime as _dt
import importlib.util
import json
import os
import subprocess as real_subprocess
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]           # LineChat
EXP = REPO / "ExpediaSync"
SCRIPTS = EXP / "scripts"
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import fakes_epc_mgr as fk  # noqa: E402

import mgr_query_room_state as mqr  # noqa: E402
import mgr_demand_insert as mdi  # noqa: E402
import mgr_demand_delete_rooms as mdr  # noqa: E402
import insert_expedia_booking_to_mgr_system as ins_mod  # noqa: E402
import expedia_booking_watcher as watcher  # noqa: E402
import epc_common  # noqa: E402
import expedia_login  # noqa: E402
import expedia_query_booking  # noqa: E402
import sync_rooms_from_mgr_to_expedia as s  # noqa: E402

D0, D1, D2 = "2027-03-10", "2027-03-11", "2027-03-12"
NIGHTS = [D0, D1, D2]
CHECKOUT = "2027-03-13"
HTID = "21192239"          # 藍海天晴 (cpid=2)
CONF = "EP001"
MADE_ROW = {
    "confirmation_number": CONF, "booking_item_id": "BI1", "guest": "陳小鈞",
    "checkin": D0, "checkout": CHECKOUT, "room": "陽台四人房",
    "amount": 3600, "currency": "TWD", "pos": "VLD",
    "booked_at": "2026-12-20T10:00:00", "booking_status": "",
}
# EPC 房型目錄 (htid -> {roomTypeId: name}); 703 榕樹二人房 = IGNORED, 不可被觸碰
CATALOGS = {
    "21192239": {"701": "陽台四人房", "702": "海景二人房", "703": "榕樹二人房"},
    "21192356": {"901": "海景四人房"},
    "35574540": {"801": "二人房", "802": "四人房"},
}


class _Ctx:
    def __enter__(self):
        return object()

    def __exit__(self, *a):
        return False


class _FakeFetchBookings:
    """expedia_query_booking.fetch_bookings 代理: made/canceled 清單由測試設定。"""

    def __init__(self):
        self.made: list[dict] = []
        self.canceled: list[dict] = []

    def __call__(self, pg, htid, date_from, date_to, kind):
        return list(self.made) if kind == "reservationMade" else list(self.canceled)


class _SubprocShim:
    """expedia_handler._run_script 的 subprocess 代理: 行程內分派 main()。"""

    TimeoutExpired = type("TimeoutExpired", (Exception,), {})

    def __init__(self, td, ref):
        self.td = td
        self.ref = ref

    def run(self, args, input=None, capture_output=False, timeout=None, env=None, cwd=None):
        script = str(args[-1])
        ef = os.path.join(self.td, "event.json")
        with open(ef, "wb") as f:
            f.write(input or b"")
        base = os.path.basename(script)
        if base.startswith("insert_"):
            rc = ins_mod.main(["--event-file", ef])
        elif base.startswith("mgr_demand_delete"):
            rc = mdr.main(["--event-file", ef])
        else:
            rc = 127
        return real_subprocess.CompletedProcess(args, rc, b"", b"")


def _load_handler(td: Path, notified: list, saved: list):
    """以 stub 模組載入 LineChatEventHandle/handlers/expedia_handler.py。"""
    handler_path = REPO / "LineChatEventHandle" / "handlers" / "expedia_handler.py"
    names = ("config", "handlers", "handlers.base", "handlers.manager_notify",
             "handlers.epc_alert_handler")
    for n in names:
        saved.append((n, sys.modules.get(n)))

    cfg = types.ModuleType("config")
    cfg.TOPIC_EPC_ALERT = "events-epc-alert"

    mn = types.ModuleType("handlers.manager_notify")
    mn.any_channel_ready = lambda: True

    def send_manager_alert(texts, subject=None, line_sender=None):
        notified.append({"text": texts[0], "subject": subject})
        return "telegram"

    mn.send_manager_alert = send_manager_alert

    base = types.ModuleType("handlers.base")

    class TopicHandler:
        def __init__(self, producer=None, **kw):
            self.producer = producer

    base.TopicHandler = TopicHandler

    eah = types.ModuleType("handlers.epc_alert_handler")
    eah.send_line_message = lambda *a, **kw: True

    pkg = types.ModuleType("handlers")
    pkg.__path__ = []
    pkg.manager_notify = mn
    pkg.base = base
    pkg.epc_alert_handler = eah

    sys.modules["config"] = cfg
    sys.modules["handlers"] = pkg
    sys.modules["handlers.base"] = base
    sys.modules["handlers.manager_notify"] = mn
    sys.modules["handlers.epc_alert_handler"] = eah

    spec = importlib.util.spec_from_file_location("eh_story", handler_path)
    eh = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(eh)
    return eh


_UNSET = object()


class TestEpcMgrStory(unittest.TestCase):
    _mod_saved: list = []

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        td = Path(cls.tmp.name)
        cls._saved: list = []

        cls.mgr = fk.FakeMgr()
        cls.epc = fk.FakeEpc()
        cls.page = fk.FakePage(cls.epc)
        cls.wp = fk.FakeProducer()
        cls.notified: list = []
        cls.reports: list = []
        cls.alerts: list = []
        cls.mdi_calls: list = []
        cls.fb = _FakeFetchBookings()

        cls.wstate = str(td / "booking-watch-state.json")
        cls.lockfile = str(td / "booking-watch.lock")
        cls.ackpath = str(td / "epc-booking-ack.json")
        cls.notifdir = str(td / "notif")
        cls.reportdir = str(td / "reports")

        # ---- mgr 腳本層 ----
        cls._patch(mqr, "fetch_free_rooms",
                   lambda pdtypeid=1, inner=1, cpid="1", dtstart=None, **kw:
                   cls.mgr.free_rooms_rows(cpid, dtstart))
        cls._patch(mdi, "main", cls._fake_mdi_main)
        cls.mdr_session = fk.FakeSession(cls.mgr)
        cls._patch(mdr, "_new_session", lambda: cls.mdr_session)
        cls._patch(ins_mod, "emit_manual_alert",
                   lambda ev, kind, detail=None: cls.alerts.append((kind, detail)))

        # ---- watcher ----
        cls._patch(watcher, "WATCH_HTIDS", [HTID])
        cls._patch(watcher, "STATE_DIR", td)
        cls._patch(watcher, "STATE_FILE", td / "booking-watch-state.json")
        cls._patch(watcher, "LOCK_FILE", td / "booking-watch.lock")
        cls._patch(watcher, "LOG_FILE", td / "epc-watch.log")
        cls._patch(watcher, "_build_producer", lambda: cls.wp)
        cls._patch(epc_common, "open_epc_session",
                   lambda p, **kw: (object(), object(), object(), False))
        cls._patch(epc_common, "finish_session", lambda *a, **kw: None)
        cls._patch(epc_common, "reuse_or_open_epc_page", lambda ctx, url: (object(), False))
        cls._patch(expedia_login, "list_properties",
                   lambda pg: [{"htid": HTID, "name": "藍海天晴"}])
        cls._patch(expedia_query_booking, "fetch_bookings", cls.fb)
        import playwright.sync_api as psa
        cls._patch(psa, "sync_playwright", lambda: _Ctx())

        # ---- sync ----
        cls._patch(s, "sync_playwright", lambda: _Ctx())
        cls._patch(s, "open_epc_session",
                   lambda p, headless=False, wait_login_s=600:
                   (object(), object(), cls.page, False))
        cls._patch(s, "finish_session", lambda *a, **kw: None)
        cls._patch(s, "screenshot", lambda *a, **kw: None)
        cls._patch(s, "_room_catalog", lambda pg, htid: (CATALOGS.get(htid, {}), {}))
        cls._patch(s, "_read_current",
                   lambda pg, htid, base, start, end: cls.epc.slice(htid, start, end))
        cls._patch(s, "REPORT_DIR", cls.reportdir)
        cls._patch(s, "publish_report", cls._capture_report)
        cls._patch(s, "STATE_DIR", cls.tmp.name)
        cls._patch(s, "LOCK_FILE", cls.lockfile)
        cls._patch(s, "WATCH_STATE_FILE", cls.wstate)
        cls._patch(s, "ACK_FILE", cls.ackpath)
        cls._patch(s, "GATE_ACK_WAIT_SEC", 0)
        cls._patch(s, "GATE_ACK_POLL_SEC", 0)
        cls._patch(s, "time", types.SimpleNamespace(time=time.time,
                                                    sleep=lambda *a: None,
                                                    monotonic=time.monotonic))

        # ---- handler ----
        cls.eh_mod = _load_handler(td, cls.notified, cls._mod_saved)
        cls._patch(cls.eh_mod, "subprocess", _SubprocShim(td, cls))
        cls._patch(cls.eh_mod, "ACK_FILE", cls.ackpath)
        cls._patch(cls.eh_mod, "NOTIF_DIR", cls.notifdir)
        cls.eh = cls.eh_mod.ExpediaHandler(producer=fk.FakeProducer())

        cls._seed()

    @classmethod
    def tearDownClass(cls):
        for obj, attr, old in reversed(cls._saved):
            if old is _UNSET:
                try:
                    delattr(obj, attr)
                except AttributeError:
                    pass
            else:
                setattr(obj, attr, old)
        for name, old in reversed(cls._mod_saved):
            if old is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = old
        cls.tmp.cleanup()

    @classmethod
    def _patch(cls, obj, attr, val):
        old = getattr(obj, attr, _UNSET)
        cls._saved.append((obj, attr, old))
        setattr(obj, attr, val)

    @classmethod
    def _fake_mdi_main(cls, argv):
        """mgr_demand_insert.main 代理: 解析 argv -> FakeMgr 建單。"""
        def opt(name):
            try:
                i = argv.index(name)
            except ValueError:
                return None
            return argv[i + 1]

        memo = opt("--memo") or ""
        conf = memo.split("EPC確認號")[-1].strip() if "EPC確認號" in memo else "X"
        d0 = _dt.date.fromisoformat(opt("--date"))
        nights = [(d0 + _dt.timedelta(days=i)).isoformat()
                  for i in range(int(opt("--nights") or 1))]
        b = cls.mgr.add_booking(conf=conf, cpid=opt("--cpid"), pdid=opt("--pdid"),
                                nights=nights, qty=int(opt("--qty") or 1),
                                guest=opt("--name") or "", tel=opt("--tel") or "",
                                checkin=nights[0], checkout=nights[-1],
                                source=opt("--source") or "", memo=memo)
        cls.mdi_calls.append({"argv": list(argv), "dmid": b["dmid"], "conf": conf})
        return 0

    @classmethod
    def _capture_report(cls, event):
        cls.reports.append(event)
        s._archive_report_file(event)

    @classmethod
    def _seed(cls):
        # mgr 既有訂房: 陽台四人房(4間)订走3 -> 剩1; 海景二人房(2間)全訂; 榕樹二人房(2間)全訂
        for conf in ("PRE0001", "PRE0002", "PRE0003", "PRE0004",
                     "PRE0005", "PRE0006", "PRE0007"):
            if conf in ("PRE0001", "PRE0004", "PRE0005"):
                pdid = 501
            elif conf in ("PRE0002", "PRE0003"):
                pdid = 502
            else:
                pdid = 503
            cls.mgr.add_booking(conf=conf, cpid="2", pdid=pdid, nights=NIGHTS,
                                qty=1, guest="既有客人", tel="0900000000",
                                memo="既有需求")
        for d in NIGHTS:
            cls.epc.seed(HTID, "701", [d], open=True, inv=4)
            cls.epc.seed(HTID, "702", [d], open=False, inv=2)   # 海景: mgr 已滿, EPC 先關
            cls.epc.seed(HTID, "703", [d], open=True, inv=2)    # 榕樹: 不可動
            cls.epc.seed("21192356", "901", [d], open=True, inv=2)
            cls.epc.seed("35574540", "801", [d], open=True, inv=0)
            cls.epc.seed("35574540", "802", [d], open=True, inv=0)

    def _wait_notified(self, n, timeout=5.0):
        deadline = time.time() + timeout
        while len(self.notified) < n and time.time() < deadline:
            time.sleep(0.05)
        self.assertGreaterEqual(len(self.notified), n)

    def _booking_events(self, since=0):
        return [m["value"] for m in self.wp.sent[since:]
                if m["topic"] == watcher.TOPIC_BOOKING]

    def _last_report_file(self):
        files = sorted(Path(self.reportdir).glob("*.txt"))
        self.assertTrue(files, "reports 目錄應有存檔")
        return files[-1].read_text(encoding="utf-8")

    # ================= story =================
    def test_full_story(self):
        self._step1_new_booking_to_mgr()
        self._step2_sync_close()
        self._step3_cancellation_releases_mgr()
        self._step4_sync_reopen()
        self._step5_gate_blocks_until_acked()

    # ---- step1 ----
    def _step1_new_booking_to_mgr(self):
        self.fb.made = [MADE_ROW]
        self.fb.canceled = []
        rc = watcher.run_once(wait_login_s=0)
        self.assertEqual(rc, 0)
        evs = self._booking_events()
        self.assertEqual(len(evs), 1)
        ev = evs[0]
        self.assertEqual(ev["event"], "new_booking")
        self.assertEqual(ev["htid"], HTID)
        self.assertEqual(ev["property"], "藍海天晴")
        self.assertEqual(ev["confirmation_number"], CONF)
        self.assertEqual(ev["guest"], "陳小鈞")
        self.assertEqual(ev["checkin"], D0)
        self.assertEqual(ev["checkout"], CHECKOUT)
        self.assertEqual(ev["room"], "陽台四人房")

        st = json.loads(Path(self.wstate).read_text(encoding="utf-8"))
        self.assertEqual(st["last_published"]["ids"], [f"{HTID}:new_booking:{CONF}"])
        self.assertEqual(st["seen"][HTID][CONF]["status"], "confirmed")

        # handler 消费 -> insert 腳本 -> mgr 建單
        self.eh.ingest(json.dumps(ev, ensure_ascii=False).encode("utf-8"),
                       watcher.TOPIC_BOOKING)
        self._wait_notified(1)
        n = self.notified[0]
        self.assertIn(f"[EPC 新訂單] 藍海天晴 #{CONF} 陳小鈞", n["text"])
        self.assertIn(f"{D0}~{CHECKOUT} 陽台四人房", n["text"])
        self.assertIn("mgr125 需求單已建立", n["text"])

        ack = json.loads(Path(self.ackpath).read_text(encoding="utf-8"))
        self.assertEqual(ack["acked"][f"{HTID}:new_booking:{CONF}"]["result"], "ok")

        b = self.mgr.find_by_conf(CONF)
        self.assertIsNotNone(b, "mgr 應有 EP001 需求單")
        self.assertEqual(int(b["pdid"]), 501)
        self.assertEqual(b["nights"], NIGHTS)
        self.assertEqual(len(self.mdi_calls), 1)
        self.assertIn("--source", self.mdi_calls[0]["argv"])

        files = list(Path(self.notifdir).glob(f"*_{CONF}_insert.txt"))
        self.assertEqual(len(files), 1)
        self.assertIn("[EPC 新訂單]", files[0].read_text(encoding="utf-8"))
        self.assertEqual(self.alerts, [], "成功路徑不應發告警")

    # ---- step2 ----
    def _step2_sync_close(self):
        self.reports.clear()
        rc = s.main(["--htid", "-1", "--from", D0, "--to", D2, "--yes", "--no-gate"])
        self.assertEqual(rc, 0)

        for d in NIGHTS:
            self.assertFalse(self.epc.get(HTID, "701", d)["open"],
                             f"{d} 陽台四人房應已關房")
        # 榕樹二人房 (IGNORED) 不可被觸碰; 海景 (EPC 先關) 不重複 POST
        self.assertTrue(self.epc.get(HTID, "703", D0)["open"])
        self.assertEqual(self.epc.get(HTID, "703", D0)["inv"], 2)
        self.assertNotIn("702", self.epc.posted_rids())
        self.assertNotIn("703", self.epc.posted_rids())

        rep = self.reports[-1]
        self.assertFalse(rep["failed"])
        self.assertTrue(rep["ok"])
        t = rep["text"]
        self.assertIn("關房 3/10~3/12: 陽台四人房", t)
        self.assertIn("1 家有異動", t)
        self.assertIn("同步 3 項, 異常 0 項", t)
        self.assertIn("另 2 項與 EPC 現值相同", t)   # 飛樂米 二人/四人 各 1
        self.assertNotIn("gate 阻擋", t)
        self.assertIn("關房 3/10~3/12", self._last_report_file())

    # ---- step3 ----
    def _step3_cancellation_releases_mgr(self):
        self.fb.made = []
        self.fb.canceled = [MADE_ROW]
        n_before = len(self.wp.sent)
        rc = watcher.run_once(wait_login_s=0)
        self.assertEqual(rc, 0)
        evs = self._booking_events(since=n_before)
        self.assertEqual(len(evs), 1)
        self.assertEqual(evs[0]["event"], "cancellation")
        self.assertEqual(evs[0]["confirmation_number"], CONF)

        st = json.loads(Path(self.wstate).read_text(encoding="utf-8"))
        self.assertEqual(st["last_published"]["ids"], [f"{HTID}:cancellation:{CONF}"])
        self.assertEqual(st["seen"][HTID][CONF]["status"], "cancelled")

        self.eh.ingest(json.dumps(evs[0], ensure_ascii=False).encode("utf-8"),
                       watcher.TOPIC_BOOKING)
        self._wait_notified(2)
        n2 = self.notified[1]
        self.assertIn(f"[EPC 訂單取消] 藍海天晴 #{CONF} 陳小鈞", n2["text"])
        self.assertIn("mgr125 房間已釋出", n2["text"])

        ack = json.loads(Path(self.ackpath).read_text(encoding="utf-8"))
        self.assertEqual(ack["acked"][f"{HTID}:cancellation:{CONF}"]["result"], "ok")

        self.assertIsNone(self.mgr.find_by_conf(CONF), "EP001 應已釋出")
        self.assertTrue(any("[取消處理]" in m for m in self.mgr.updated_memos),
                        "備註應記錄取消處理")
        rows = self.mgr.free_rooms_rows("2", D0)
        r501 = [r for r in rows if r["PDID"] == 501 and r["Date"] == D0]
        self.assertEqual(r501[0]["NowPdCount"], 1, "取消後 陽台四人房 應剩 1 間可訂")

        files = list(Path(self.notifdir).glob(f"*_{CONF}_delete.txt"))
        self.assertEqual(len(files), 1)
        self.assertIn("[EPC 訂單取消]", files[0].read_text(encoding="utf-8"))

    # ---- step4 ----
    def _step4_sync_reopen(self):
        self.reports.clear()
        rc = s.main(["--htid", "-1", "--from", D0, "--to", D2, "--yes", "--no-gate"])
        self.assertEqual(rc, 0)

        for d in NIGHTS:
            self.assertTrue(self.epc.get(HTID, "701", d)["open"],
                            f"{d} 陽台四人房應已開回")
        self.assertTrue(self.epc.get(HTID, "703", D0)["open"])
        self.assertEqual(self.epc.get(HTID, "703", D0)["inv"], 2)
        self.assertNotIn("702", self.epc.posted_rids())
        self.assertNotIn("703", self.epc.posted_rids())

        t = self.reports[-1]["text"]
        self.assertIn("開房 3/10~3/12: 陽台四人房", t)
        self.assertIn("1 家有異動", t)
        self.assertIn("同步 3 項, 異常 0 項", t)
        self.assertIn("另 3 項與 EPC 現值相同", t)   # 海景關房已同值1 + 飛樂米2
        self.assertIn("開房 3/10~3/12", self._last_report_file())

    # ---- step5: gate ----
    def _step5_gate_blocks_until_acked(self):
        # 5a: last_published.ids 有一筆未 ack -> 阻擋 exit 4 + 失敗報告
        now_iso = _dt.datetime.now().astimezone().isoformat(timespec="seconds")
        pend_id = f"{HTID}:new_booking:EP999"
        Path(self.wstate).write_text(json.dumps(
            {"seen": {}, "last_run": now_iso, "htids": [HTID],
             "last_published": {"ts": now_iso, "ids": [pend_id]}}), encoding="utf-8")
        self.reports.clear()
        rc = s.main(["--htid", HTID, "--from", D0, "--to", D2, "--yes"])  # gate 開
        self.assertEqual(rc, 4, "未 ack 應被 gate 阻擋 (exit 4)")

        rep = self.reports[-1]
        self.assertTrue(rep["failed"])
        self.assertFalse(rep["ok"])
        self.assertIn("gate 阻擋", rep["error"])
        self.assertIn("尚未處理完成", rep["text"])
        self.assertIn("--no-gate", rep["text"])
        self.assertFalse(os.path.exists(self.lockfile), "阻擋後 lock 應已釋放")
        self.assertIn("gate 阻擋", self._last_report_file())
        # 阻擋輪不該動 EPC
        self.assertEqual(len(self.epc.post_log), 2)

        # 5b: ack 後 -> gate 通過 -> 無異動重跑 (0 家有異動 + noop 列)
        self.eh_mod._write_ack({"htid": HTID, "event": "new_booking",
                            "confirmation_number": "EP999"}, "ok")
        self.reports.clear()
        rc = s.main(["--htid", HTID, "--from", D0, "--to", D2, "--yes"])
        self.assertEqual(rc, 0, "ack 後 gate 應通過")

        t = self.reports[-1]["text"]
        self.assertIn("0 家有異動", t)
        self.assertIn("未列入", t)
        self.assertIn("同步 0 項, 異常 0 項", t)
        self.assertEqual(len(self.epc.post_log), 2, "無異動輪不應有新 POST")
        self.assertTrue(self.epc.get(HTID, "701", D0)["open"])
        self.assertTrue(self.epc.get(HTID, "703", D0)["open"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
