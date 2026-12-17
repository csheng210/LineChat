# epc_common.py - EPC (Expedia Partner Central) 共用 helper
#
# 提供:
#   - open_epc_session(): 建立已登入的 EPC session
#       優先走同目錄 epc_session 的 CDP 常駐 Chrome + cookie 快照恢复;
#       CDP 不可用時退回 .epc-profile 持久化 context。
#   - prefill_email() / wait_manual_login(): 登入頁預填帳號 + 等人工完成 2FA
#   - fetch_month_model(): 重送 ratesAndAvailGetModel JSON API 取每月房態模型
#
# 未來包成 Web API 時, 直接 import 本模組的函式即可。
import json
import sys
import time
import urllib.request
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
BASE_DIR = SCRIPTS_DIR.parent  # LineChat/ExpediaSync
STATE_DIR = BASE_DIR / "state"
LOG_DIR = BASE_DIR / "logs"
PROFILE_DIR = BASE_DIR / ".epc-profile"

from playwright.sync_api import sync_playwright  # noqa: E402
import epc_session  # noqa: E402  (同目錄 scripts/epc_session.py: CDP + cookie 快照)

MULTIPROPERTY = epc_session.MULTIPROPERTY
RATES_AVAIL_URL = "https://apps.expediapartnercentral.com/lodging/roomsandrates/ratesAndAvail.html?htid={htid}"
MODEL_API = "https://apps.expediapartnercentral.com/lodging/roomsandrates/ratesAndAvailGetModel-React.json?htid={htid}"

DEFAULT_EMAIL = "summerblue.ph@gmail.com"

FETCH_JS = """async (args) => {
    const r = await fetch(args.url, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: args.body});
    if (r.status !== 200) return {status: r.status, json: null};
    return {status: 200, json: await r.json()};
}"""


def epc_pages(ctx):
    """目前 context 裡所有 EPC 網域分頁。"""
    out = []
    for p in ctx.pages:
        try:
            if "expediapartnercentral" in (p.url or ""):
                out.append(p)
        except Exception:
            pass
    return out


def reuse_or_open_epc_page(ctx, url: str):
    """重用既有 EPC 分頁(多的同域分頁順手關掉); 沒有的才開新分頁。

    回傳 (page, opened): opened=True 表示本次新開, 結束時可關。
    避免每次跑程式都累積一個未關閉分頁。
    """
    pages = epc_pages(ctx)
    if pages:
        pg = pages[0]
        for extra in pages[1:]:
            try:
                extra.close()
            except Exception:
                pass
        pg.goto(url, wait_until="domcontentloaded", timeout=60_000)
        return pg, False
    pg = ctx.new_page()
    pg.goto(url, wait_until="domcontentloaded", timeout=60_000)
    return pg, True


def finish_session(browser, ctx, pg, opened: bool) -> None:
    """結束 session 的分頁收尾:
    - 持久化 fallback (browser is None): 關掉自己啟動的浏览器。
    - CDP 模式: 只關本次新開的分頁; 重用的分頁留著下次用。
    """
    if browser is None:
        try:
            pg.close()
        except Exception:
            pass
        try:
            ctx.close()
        except Exception:
            pass
    elif opened:
        try:
            pg.close()
        except Exception:
            pass


def is_logged_in(url: str) -> bool:
    return epc_session.is_logged_in(url)


def cdp_alive() -> bool:
    try:
        with urllib.request.urlopen(epc_session.CDP_URL + "/json/version", timeout=2) as r:
            return r.status == 200
    except Exception:
        return False


def launch_persistent(p, headless: bool = False):
    """退回方案: 用 .epc-profile 持久化 context 啟動有視窗 Chrome。"""
    PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    kwargs = dict(user_data_dir=str(PROFILE_DIR), headless=headless,
                  viewport=None, args=["--start-maximized"])
    try:
        return p.chromium.launch_persistent_context(channel="chrome", **kwargs)
    except Exception as e:
        print(f"[fallback] 系統 Chrome 啟動失敗({e}), 改用 Playwright Chromium。")
        return p.chromium.launch_persistent_context(**kwargs)


def prefill_email(pg, email: str = DEFAULT_EMAIL) -> None:
    """登入頁 best-effort 預填帳號; 失敗不影響(仍可手動輸入)。"""
    if not email:
        return
    selectors = [
        "input[type='email']", "input[name*=user i]", "input[name*=email i]",
        "#userId", "#username", "input[autocomplete='username']",
    ]
    for sel in selectors:
        try:
            loc = pg.locator(f"{sel}:visible").first
            if loc.count() and not (loc.input_value() or "").strip():
                loc.fill(email)
                print(f"[prefill] 已預填帳號 ({sel})")
                return
        except Exception:
            continue


def screenshot(pg, name: str) -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    path = LOG_DIR / f"{time.strftime('%Y%m%d-%H%M%S')}-{name}.png"
    try:
        pg.screenshot(path=str(path), full_page=False)
        print(f"[截圖] {path}")
    except Exception as e:
        print(f"[截圖] 失敗: {e}")


def wait_manual_login(pg, ctx, wait_login_s: int = 600) -> None:
    """輪詢 URL 等人工登入完成(含 2FA), 完成後存 cookie 快照; 逾時擲 RuntimeError。"""
    print(f"[login] 需要人工登入 (帳號: {DEFAULT_EMAIL}), 等待中... 上限 {wait_login_s}s")
    deadline = time.time() + wait_login_s
    last = ""
    while time.time() < deadline:
        pg.wait_for_timeout(2500)
        cur = pg.url
        if cur != last:
            print(f"[URL] {cur}")
            last = cur
        if is_logged_in(cur):
            pg.wait_for_timeout(2000)
            n = epc_session.save_cookies(ctx)
            print(f"[login] 登入完成, cookie 已存 ({n} 筆)")
            return
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    screenshot(pg, "login-timeout")
    raise RuntimeError(f"等待人工登入逾時 ({wait_login_s}s)")


def open_epc_session(p, headless: bool = False, wait_login_s: int = 600,
                     prefill: bool = True, email: str = DEFAULT_EMAIL):
    """回傳 (browser, context, page, opened), 保证已登入。

    opened=True 表示 page 是本次新開的分頁, 結束時請用 finish_session() 收尾。

    順序: CDP attach -> cookie 快照恢复 -> 人工登入 -> .epc-profile 持久化 fallback。
    """
    used_persistent = False
    ctx = pg = None
    browser = None
    opened = False
    try:
        browser, ctx = epc_session.connect(p)
        pg, opened = reuse_or_open_epc_page(ctx, MULTIPROPERTY)
    except Exception as e:
        print(f"[fallback] CDP Chrome 不可用({e}), 改用持久化 profile。")
        ctx = launch_persistent(p, headless)
        used_persistent = True
        pg = ctx.pages[0] if ctx.pages else ctx.new_page()
        opened = False
        pg.goto(MULTIPROPERTY, wait_until="domcontentloaded", timeout=60_000)

    pg.wait_for_timeout(4000)
    if is_logged_in(pg.url):
        epc_session.save_cookies(ctx)
        return browser, ctx, pg, opened

    # 被踢回登入頁: 先試 cookie 快照恢复
    if epc_session.inject_cookies(ctx):
        try:
            pg.reload(wait_until="domcontentloaded")
        except Exception:
            pass
        pg.wait_for_timeout(3000)
        if is_logged_in(pg.url):
            print("[login] cookie 快照恢复成功")
            epc_session.save_cookies(ctx)
            return browser, ctx, pg, opened

    if prefill:
        prefill_email(pg, email)
    wait_manual_login(pg, ctx, wait_login_s)
    if not used_persistent:
        pg.goto(MULTIPROPERTY, wait_until="domcontentloaded", timeout=60_000)
        pg.wait_for_timeout(3000)
    return browser, ctx, pg, opened


def capture_base_body(pg, htid: str, wait_s: int = 9) -> dict:
    """開 ratesAndAvail 頁, 攔截頁面首次 ratesAndAvailGetModel 的 POST body。

    轮询等待 capture; 逾時自動 reload 再等一次(app 首次開啟偶爾不發請求)。
    """
    cap = {}

    def on_req(r):
        try:
            if "ratesAndAvailGetModel" in r.url and r.post_data:
                cap["body"] = r.post_data
        except Exception:
            pass

    pg.on("request", on_req)
    for attempt in (1, 2):
        if attempt == 2:
            print("[capture] 未攔到 model 請求, reload 重試...")
            try:
                pg.goto(RATES_AVAIL_URL.format(htid=htid),
                        wait_until="domcontentloaded", timeout=90_000)
            except Exception:
                pg.reload(wait_until="domcontentloaded", timeout=90_000)
        else:
            pg.goto(RATES_AVAIL_URL.format(htid=htid),
                    wait_until="domcontentloaded", timeout=90_000)
        deadline = time.time() + wait_s
        while time.time() < deadline and "body" not in cap:
            pg.wait_for_timeout(1000)
        if "body" in cap:
            return json.loads(cap["body"])
    screenshot(pg, f"htid-{htid}-no-model")
    raise RuntimeError(f"htid={htid} 頁面未發出 ratesAndAvailGetModel 請求"
                       "(可能未登入或 htid 不属于此帳號)")


def fetch_month_model(pg, htid: str, base_body: dict, start_date: str, num_days: int):
    """重送 model API 取一個月份的模型; 回傳 dict 或 None。"""
    body = dict(base_body)
    body["startDate"] = start_date
    body["numberOfDays"] = num_days
    resp = pg.evaluate(FETCH_JS, {"url": MODEL_API.format(htid=htid),
                                  "body": json.dumps(body)})
    if resp.get("status") != 200 or not resp.get("json"):
        print(f"[warn] {start_date} +{num_days}d HTTP {resp.get('status')}")
        return None
    model = resp["json"]
    if not model.get("successful", True):
        print(f"[warn] {start_date} successful=False errors={model.get('errorDetailsList')}")
    return model


def month_chunks(start_iso: str, end_iso: str):
    """把 [start, end] 切成每月一段: yield (startDate, numberOfDays)。"""
    import datetime
    cur = datetime.date.fromisoformat(start_iso)
    end = datetime.date.fromisoformat(end_iso)
    while cur <= end:
        first = cur.replace(day=1)
        seg_start = cur
        nxt = first.replace(month=first.month % 12 + 1,
                            year=first.year + (first.month == 12))
        month_end = nxt - datetime.timedelta(days=1)
        seg_end = min(month_end, end)
        yield seg_start.isoformat(), (seg_end - seg_start).days + 1
        cur = month_end + datetime.timedelta(days=1)


def setup_stdio():
    """Windows console 避免 UTF-8 輸出爆字元。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
