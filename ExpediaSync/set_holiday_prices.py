# -*- coding: utf-8 -*-
"""一次性驱动: 藍海天晴 連假/節日 双人房3280 / 四人房4280。"""
import sys, json
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent / "scripts"))
from expedia_multi_set_room_price import multi_set_room_price

HTID = "21192239"
DOUBLE = [202326180, 202326173, 202324324, 202324327]   # 丁香/海豚/海鷗/雲雀 陽台雙人房
QUAD   = [202324330, 202326158, 202326161, 202326165, 202324317]  # 榕樹/燈塔/珊瑚/珍珠/風車
RANGES = [
    ("2027-04-03", "2027-04-06", "兒童節暨清明節"),
    ("2027-06-09", "2027-06-09", "端午節"),
    ("2027-09-15", "2027-09-15", "中秋節"),
    ("2027-09-28", "2027-09-28", "教師節"),
    ("2027-10-09", "2027-10-11", "國慶日"),
]
TIERS = [(DOUBLE, "3280", "雙人房"), (QUAD, "4280", "四人房")]
DOWS = [1, 2, 3, 4, 5, 6, 7]  # 全部, 由腳本过滤成區間內实际星期幾

mode = sys.argv[1] if len(sys.argv) > 1 else "dry"
dry = mode != "go"
summary = []
for (s, e, label), (rooms, price, tname) in [(r, t) for r in RANGES for t in TIERS]:
    res = multi_set_room_price(HTID, rooms, s, e, DOWS, price, dry_run=dry, verbose=False)
    rec = res["result"] or {}
    n_plans = len(res.get("plans") or [])
    verify = rec.get("verify") or []
    bad = [v for v in verify if not v["ok"]]
    summary.append({"label": label, "range": f"{s}~{e}", "tier": tname, "price": price,
                    "dows": res.get("daysOfWeek"), "plans": n_plans,
                    "submitted": rec.get("submitted"),
                    "verify_ok": f"{len(verify)-len(bad)}/{len(verify)}",
                    "bad": bad[:3]})
    print(f"[{'dry' if dry else 'GO'}] {label} {s}~{e} {tname}={price} dows={res.get('daysOfWeek')} plans={n_plans} "
          f"submitted={rec.get('submitted')} verify={len(verify)-len(bad)}/{len(verify)}")

Path(r"C:\Users\Administrator\Documents\LineChat\ExpediaSync\state\set-price-driver-last.json").write_text(
    json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
print("\n=== summary ===")
for r in summary:
    print(f"  {r['label']:>12} {r['range']}  {r['tier']}={r['price']}  plans={r['plans']}  "
          f"submitted={r['submitted']}  verify={r['verify_ok']}" + (f"  BAD={r['bad']}" if r['bad'] else ""))
