// probe_user_id.mjs - 唯讀探測: chat.line.biz 爬蟲端能否取得旅客 userId。
// 做法: 掛 context response listener 攔 JSON API + dump 清單列 HTML + 開聊天室後掃 frame DOM 的 U+32hex 樣式。
// 用法: node scripts/probe_user_id.mjs [帳號] [目標名稱] [預期userId]
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { acquire, release } from '../src/browser.mjs';
import { enterRoom } from '../src/chat_nav.mjs';
import { findChatList } from '../src/lib/chat_list.mjs';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const ACCOUNT = process.argv[2] || '澎湖民宿藍海天晴';
const TARGET = process.argv[3] || '陳建聖b';
const EXPECT = process.argv[4] || 'U6bc6f0978a82e677bd7acc527f7d5803';
const OUT = path.resolve(__dirname, '..', '..', 'Line-Data', 'probe_user_id_result.json');

const captured = [];
const ctx = await acquire();

ctx.on('response', async (res) => {
  try {
    const url = res.url();
    const ct = String(res.headers()['content-type'] || '');
    if (!/json/i.test(ct)) return;
    if (!/chat|room|conversation|friend|user|list|message|contact/i.test(url)) return;
    const body = await res.text().catch(() => '');
    const ids = [...new Set(body.match(/U[0-9a-f]{32}/gi) || [])];
    captured.push({ url: url.slice(0, 300), status: res.status(), len: body.length, ids, head: body.slice(0, 1500) });
  } catch { /* ignore */ }
});

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const result = { account: ACCOUNT, target: TARGET, expect: EXPECT };

try {
  await enterRoom(ctx, ACCOUNT, TARGET, {});
  await sleep(3000);

  const page = ctx.pages().find((p) => p.url().includes('chat.line.biz')) ?? ctx.pages()[0];
  result.roomUrl = page.url();

  // 1) 清單列 HTML dump (側欄清單在開聊天室後仍可見)
  const found = await findChatList(ctx, 10000);
  if (found) {
    const html = await found.frame.evaluate(() =>
      [...document.querySelectorAll('.chatlist .list-group-item, [class*="chatlist"] .list-group-item, .list-group-item')]
        .slice(0, 4).map((r) => r.outerHTML.slice(0, 1200))
    ).catch((e) => String(e));
    result.listRowHtml = html;
  } else {
    result.listRowHtml = '(找不到清單列)';
  }

  // 2) 掃所有 frame DOM 找 U+32hex / 其他 id 樣式
  const frameHits = [];
  for (const f of page.frames()) {
    const hits = await f.evaluate(() => {
      const html = document.documentElement.outerHTML;
      const uIds = [...new Set(html.match(/U[0-9a-f]{32}/gi) || [])];
      const dataAttrs = [...document.querySelectorAll('*')]
        .flatMap((el) => [...el.attributes].map((a) => a.name))
        .filter((n) => /mid|user|uid|id/i.test(n))
        .filter((n) => n.startsWith('data-'));
      return { uIds, dataAttrs: [...new Set(dataAttrs)].slice(0, 30), title: document.title, url: location.href.slice(0, 200) };
    }).catch(() => null);
    if (hits && ((hits.uIds && hits.uIds.length) || (hits.dataAttrs && hits.dataAttrs.length))) frameHits.push(hits);
  }
  result.frameHits = frameHits;

  // 3) 攔到的 API: 哪些含 U+32hex、哪個含預期 userId
  result.apiWithUserIds = captured.filter((c) => c.ids && c.ids.length).map((c) => ({ url: c.url, count: c.ids.length, sample: c.ids.slice(0, 5), hasExpect: c.ids.some((x) => x.toLowerCase() === EXPECT.toLowerCase()) }));
  result.expectInApis = result.apiWithUserIds.filter((a) => a.hasExpect);
  result.allApiUrls = captured.map((c) => c.url);

  await page.screenshot({ path: path.resolve(__dirname, 'probe_user_id.png'), fullPage: false }).catch(() => {});
  result.ok = true;
} catch (e) {
  result.ok = false;
  result.error = String(e && e.message || e).slice(0, 500);
} finally {
  result.capturedCount = captured.length;
  fs.writeFileSync(OUT, JSON.stringify(result, null, 2), 'utf8');
  console.log('=== PROBE RESULT ===');
  console.log('ok:', result.ok, result.error || '');
  console.log('roomUrl:', result.roomUrl || '');
  console.log('apis captured:', captured.length, '| apis with U+32hex ids:', (result.apiWithUserIds || []).length);
  console.log('expect found in APIs:', JSON.stringify(result.expectInApis || [], null, 1).slice(0, 800));
  console.log('frame DOM hits:', JSON.stringify(result.frameHits || [], null, 1).slice(0, 1500));
  console.log('list rows sample:', String(result.listRowHtml || '').slice(0, 1200));
  console.log('detail ->', OUT);
  release();
}