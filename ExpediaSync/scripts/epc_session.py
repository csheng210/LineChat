# epc_session.py - EPC 連線/登入狀態管理(CDP + cookie 快照恢复)
#
# 機制:
#   - 同步用 Chrome 以 junction profile + CDP 9222 常駐(見 start-epc-chrome.cmd)。
#   - EPC 主驗證 cookie(EPCSession/JSESSIONID/epcsid/ssoidp/EG_SESSIONTOKEN)是
#     session 型,Chrome 重啟即失;因此登入後把 cookie 存 state/epc-cookies.json,
#     重啟後由 ensure_login() 注入恢复,免去重新 MFA。
#   - 注入後仍被踢回登入頁 -> 等人工登入,登入完成再存檔。
# 用法:
#   from epc_session import ensure_login
#   with sync_playwright() as p:
#       b, ctx, pg = ensure_login(p)
import json
import subprocess
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright

SCRIPTS_DIR = Path(__file__).resolve().parent
BASE = SCRIPTS_DIR.parent  # LineChat/ExpediaSync (state/.chrome-real 在上層)
STATE = BASE / "state"
COOKIES_FILE = STATE / "epc-cookies.json"
CHROME_REAL = BASE / ".chrome-real"          # junction -> 真實 Chrome User Data
CHROME_EXE = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
CDP_URL = "http://127.0.0.1:9222"
MULTIPROPERTY = "https://www.expediapartnercentral.com/lodging/multiproperty/MultiProperty.html"

LOGIN_HINTS = ("logon", "signin", "sign-in", "mfa", "accounts.expediagroup")


def is_logged_in(url: str) -> bool:
    u = url.lower()
    if "expedia" not in u:
        return False
    return not any(h in u for h in LOGIN_HINTS)


def chrome_alive() -> bool:
    try:
        with urllib.request.urlopen(CDP_URL + "/json/version", timeout=2) as r:
            return r.status == 200
    except Exception:
        return False


def start_chrome() -> None:
    """以 junction profile + CDP 啟動常駐 Chrome(已活著則不動)。"""
    if chrome_alive():
        return
    subprocess.Popen(
        [CHROME_EXE, f"--user-data-dir={CHROME_REAL}", "--remote-debugging-port=9222",
         "--no-first-run", "--no-default-browser-check"],
    )
    for _ in range(30):
        if chrome_alive():
            return
        time.sleep(1)
    raise RuntimeError("Chrome CDP 9222 啟動失敗")


def connect(p):
    start_chrome()
    b = p.chromium.connect_over_cdp(CDP_URL)
    ctx = b.contexts[0]
    return b, ctx


def save_cookies(ctx) -> int:
    STATE.mkdir(exist_ok=True)
    cookies = [c for c in ctx.cookies() if "expedia" in c["domain"]]
    COOKIES_FILE.write_text(json.dumps(cookies, ensure_ascii=False, indent=1), encoding="utf-8")
    return len(cookies)


def inject_cookies(ctx) -> int:
    if not COOKIES_FILE.exists():
        return 0
    cookies = json.loads(COOKIES_FILE.read_text(encoding="utf-8"))
    fixed = []
    for c in cookies:
        c = dict(c)
        c.setdefault("expires", -1)
        c.setdefault("sameSite", "Lax")
        fixed.append(c)
    try:
        ctx.add_cookies(fixed)
        return len(fixed)
    except Exception as e:
        print("[inject] 失敗:", e)
        return 0


def open_multiproperty(ctx):
    pg = ctx.new_page()
    pg.goto(MULTIPROPERTY, wait_until="domcontentloaded", timeout=60000)
    return pg


def ensure_login(p, wait_login_s: int = 600):
    """回傳 (browser, context, page)。必要時注入 cookie 快照、必要時等人工登入。"""
    b, ctx = connect(p)
    pg = open_multiproperty(ctx)
    pg.wait_for_timeout(4000)
    if is_logged_in(pg.url):
        save_cookies(ctx)
        return b, ctx, pg
    # 被踢回登入頁:先試 cookie 快照恢复
    if inject_cookies(ctx):
        pg.reload(wait_until="domcontentloaded")
        pg.wait_for_timeout(3000)
        if is_logged_in(pg.url):
            print("[login] cookie 快照恢复成功")
            save_cookies(ctx)
            return b, ctx, pg
    # 等人工登入
    print(f"[login] 需要人工登入,等待中(上限 {wait_login_s}s)...")
    deadline = time.time() + wait_login_s
    while time.time() < deadline:
        pg.wait_for_timeout(3000)
        if is_logged_in(pg.url):
            n = save_cookies(ctx)
            print(f"[login] 人工登入完成,cookie 已存 ({n} 筆)")
            return b, ctx, pg
    STATE.mkdir(exist_ok=True)
    pg.screenshot(path=str(STATE / "login-timeout.png"))
    raise RuntimeError("等待人工登入逾時")


if __name__ == "__main__":
    with sync_playwright() as p:
        b, ctx, pg = ensure_login(p)
        print("OK logged in:", pg.url)
        print("title:", pg.title())
        print("cookies saved:", save_cookies(ctx))
