"""expedia_login.py - 登入 Expedia Partner Central (EPC) 並持久化登入狀態。

帳號: summerblue.ph@gmail.com (預設, 可用 --email 覆蓋)
機制:
  - 優先接上 CDP 常駐 Chrome (父目錄 epc_session), 不可用時退回 .epc-profile。
  - 已有登入 session / cookie 快照恢复成功 -> 直接通過。
  - 否則在彈出的瀏覽器視窗中預填帳號, 人工完成密碼 + 2FA,
    程式偵測到離開登入頁後把 cookie 存到 state/epc-cookies.json。

用法:
  python expedia_login.py                 # 登入(已登入則直接驗證)
  python expedia_login.py --check         # 只檢查是否已登入, 不等待
  python expedia_login.py --timeout 600   # 等待人工登入上限秒數
  python expedia_login.py --list-properties   # 登入後列出可管理的民宿 (hotelid)
"""
import argparse
import re
import sys

from playwright.sync_api import sync_playwright

from epc_common import (
    DEFAULT_EMAIL,
    LOG_DIR,
    MULTIPROPERTY,
    finish_session,
    reuse_or_open_epc_page,
    is_logged_in,
    open_epc_session,
    prefill_email,
    screenshot,
    setup_stdio,
    wait_manual_login,
)


def list_properties(pg) -> list[dict]:
    """best-effort 從 MultiProperty 頁刮出民宿名稱 + htid。"""
    props = []
    try:
        items = pg.evaluate("""() => {
            const out = [];
            for (const a of document.querySelectorAll('a[href*="htid="], a[href*="HTID="]')) {
                const m = a.href.match(/htid=(\\d+)/i);
                if (!m) continue;
                let name = (a.textContent || '').trim().slice(0, 80);
                if (!name) {
                    const card = a.closest('li, tr, [class*=property], [class*=card]');
                    if (card) name = (card.textContent || '').trim().slice(0, 80);
                }
                out.push({htid: m[1], name});
            }
            return out;
        }""")
        seen = set()
        for it in items:
            if it["htid"] in seen:
                continue
            seen.add(it["htid"])
            props.append(it)
    except Exception as e:
        print(f"[props] 刮取失敗: {e}")
    return props


def check_only(p, headless: bool) -> bool:
    """--check: 只看既有 session 是否已登入。"""
    import epc_session
    persistent = False
    try:
        b, ctx = epc_session.connect(p)
        pg, opened = reuse_or_open_epc_page(ctx, MULTIPROPERTY)
    except Exception:
        ctx = None
        b = None
        pg = None
    if pg is None:
        # fallback: 持久化 profile 開一次看 URL
        from epc_common import launch_persistent
        ctx = launch_persistent(p, headless)
        persistent = True
        pg = ctx.pages[0] if ctx.pages else ctx.new_page()
        pg.goto(MULTIPROPERTY, wait_until="domcontentloaded", timeout=60_000)
        pg.wait_for_timeout(4000)
    ok = is_logged_in(pg.url)
    print(f"[check] {'已登入' if ok else '未登入'} (URL: {pg.url})")
    finish_session(b, ctx, pg, opened)
    return ok


def main() -> int:
    setup_stdio()
    ap = argparse.ArgumentParser(description="登入 EPC 並持久化登入狀態")
    ap.add_argument("--check", action="store_true", help="只檢查登入狀態")
    ap.add_argument("--timeout", type=int, default=600, help="等待人工登入上限秒數")
    ap.add_argument("--email", default=DEFAULT_EMAIL, help="預填帳號")
    ap.add_argument("--headless", action="store_true")
    ap.add_argument("--list-properties", action="store_true",
                    help="登入後列出可管理的民宿 (hotelid)")
    args = ap.parse_args()

    with sync_playwright() as p:
        if args.check:
            ok = check_only(p, args.headless)
            return 0 if ok else 1

        try:
            browser, ctx, pg, opened = open_epc_session(
                p, headless=args.headless, wait_login_s=args.timeout,
                prefill=True, email=args.email)
        except RuntimeError as e:
            print(f"[失敗] {e}")
            return 1
        except Exception as e:
            print(f"[失敗] {e}")
            return 1

        print(f"[狀態] 已登入: {pg.url}")
        import epc_session
        n = len([c for c in ctx.cookies() if "expedia" in c.get("domain", "")])
        print(f"[Cookie] expedia 相關 cookie: {n} 筆 (快照: state/epc-cookies.json)")
        screenshot(pg, "login-ok")

        if args.list_properties:
            props = list_properties(pg)
            if props:
                print(f"[民宿] 共 {len(props)} 間:")
                for it in props:
                    print(f"  htid={it['htid']:<10} {it['name']}")
            else:
                print("[民宿] 頁面上沒刮到 htid 連結, 請手動確認 MultiProperty 頁。")

        # 留時間讓使用者看一眼驗證畫面
        pg.wait_for_timeout(5000)
        finish_session(browser, ctx, pg, opened)
        print("[完成] 登入狀態已持久化, 之後 expedia_query_room_state.py 可直接使用。")
        return 0


if __name__ == "__main__":
    sys.exit(main())
