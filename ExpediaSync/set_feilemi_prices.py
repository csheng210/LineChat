# -*- coding: utf-8 -*-
"""一次性驱动: 飛樂米星空號 (35574540) 2027 全年房價。

豪華四人房 218147830 / 豪華雙人房 218147786 (每間房 2 個房價計畫)。
1-3月+10-12月: 四人 3400 / 双人 2400 (所有日期)
4月+9月:       四人 3880 / 双人 2880 (所有日期)
5-8月:         四人 一~四 3880, 五/六/日 4280; 双人 一~四 2880, 五/六/日 3280
"""
import sys, json
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent / "scripts"))
from expedia_multi_set_room_price import multi_set_room_price

HTID = "35574540"
QUAD, DOUBLE = [218147830], [218147786]
ALL = [1, 2, 3, 4, 5, 6, 7]
WEEK = [1, 2, 3, 4]          # 一~四
WEND = [5, 6, 7]             # 五、六、日

CALLS = [
    # (label, start, end, rooms, dows, price)
    ("1-3月 四人房",   "2027-01-01", "2027-03-31", QUAD,   ALL,  "3400"),
    ("10-12月 四人房", "2027-10-01", "2027-12-31", QUAD,   ALL,  "3400"),
    ("1-3月 雙人房",   "2027-01-01", "2027-03-31", DOUBLE, ALL,  "2400"),
    ("10-12月 雙人房", "2027-10-01", "2027-12-31", DOUBLE, ALL,  "2400"),
    ("4月 四人房",     "2027-04-01", "2027-04-30", QUAD,   ALL,  "3880"),
    ("9月 四人房",     "2027-09-01", "2027-09-30", QUAD,   ALL,  "3880"),
    ("4月 雙人房",     "2027-04-01", "2027-04-30", DOUBLE, ALL,  "2880"),
    ("9月 雙人房",     "2027-09-01", "2027-09-30", DOUBLE, ALL,  "2880"),
    ("5-8月 四人房 一~四",   "2027-05-01", "2027-08-31", QUAD,   WEEK, "3880"),
    ("5-8月 四人房 五/六/日", "2027-05-01", "2027-08-31", QUAD,   WEND, "4280"),
    ("5-8月 雙人房 一~四",   "2027-05-01", "2027-08-31", DOUBLE, WEEK, "2880"),
    ("5-8月 雙人房 五/六/日", "2027-05-01", "2027-08-31", DOUBLE, WEND, "3280"),
]

mode = sys.argv[1] if len(sys.argv) > 1 else "dry"
dry = mode != "go"
summary = []
for label, s, e, rooms, dows, price in CALLS:
    res = multi_set_room_price(HTID, rooms, s, e, dows, price, dry_run=dry, verbose=False)
    rec = res["result"] or {}
    verify = rec.get("verify") or []
    bad = [v for v in verify if not v["ok"]]
    summary.append({"label": label, "range": f"{s}~{e}", "dows": res.get("daysOfWeek"),
                    "price": price, "plans": len(res.get("plans") or []),
                    "submitted": rec.get("submitted"),
                    "verify_ok": f"{len(verify)-len(bad)}/{len(verify)}", "bad": bad[:3]})
    print(f"[{'dry' if dry else 'GO'}] {label} {s}~{e} dows={res.get('daysOfWeek')} "
          f"price={price} submitted={rec.get('submitted')} verify={len(verify)-len(bad)}/{len(verify)}"
          + (f" BAD={bad[:3]}" if bad else ""))

Path(r"C:\Users\Administrator\Documents\LineChat\ExpediaSync\state\set-price-feilemi-last.json").write_text(
    json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
print("\n=== summary ===")
for r in summary:
    print(f"  {r['label']:<18} {r['range']}  price={r['price']}  plans={r['plans']}  "
          f"submitted={r['submitted']}  verify={r['verify_ok']}" + (f"  BAD={r['bad']}" if r['bad'] else ""))
