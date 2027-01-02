// probe_user_id2.mjs - 直接呼叫 chat.line.biz 內部 API, 看 chats 清單與明細的欄位結構。
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { acquire, release } from '../src/browser.mjs';
import { enterRoom } from '../src/chat_nav.mjs';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const ACCOUNT = process.argv[2] || '澎湖民宿藍海天晴';
const TARGET = process.argv[3] || '陳建聖b';
const OUT = path.resolve(__dirname, '..', '..', 'Line-Data', 'probe_user_id2_result.json');

const ctx = await acquire();
const result = { account: ACCOUNT, target: TARGET };
try {
  await enterRoom(ctx, ACCOUNT, '', {}); // 只進聊天頁, 不開聊天室
  const page = ctx.pages().find((p) => p.url().includes('chat.line.biz')) ?? ctx.pages()[0];
  result.pageUrl = page.url();
  const botId = (page.url().match(/chat\.line\.biz\/([^/?#]+)/) || [])[1] || '';
  result.botId = botId;

  const data = await page.evaluate(async (b) => {
    const r = await fetch('/api/v2/bots/' + b + '/chats?folderType=ALL&limit=25&prioritizePinnedChat=true', { headers: { accept: 'application/json' } });
    return await r.json();
  }, botId);
  result.chatsKeys = Object.keys(data || {});
  const items = data.list || [];
  result.chatCount = Array.isArray(items) ? items.length : 0;
  if (Array.isArray(items) && items.length) {
    result.sampleItem = items[0];
    const hit = items.find((c) => JSON.stringify(c).includes('陳建聖'));
    result.targetItem = hit || null;
    // 明細 API: 看 target 的 profile 欄位
    if (hit && hit.id) {
      const detail = await page.evaluate(async (b, cid) => {
        const r = await fetch('/api/v1/bots/' + b + '/chats/' + cid, { headers: { accept: 'application/json' } });
        return await r.json();
      }, botId, hit.id);
      result.targetDetail = detail;
    }
  }
  result.ok = true;
} catch (e) {
  result.ok = false;
  result.error = String((e && e.message) || e).slice(0, 500);
} finally {
  fs.writeFileSync(OUT, JSON.stringify(result, null, 2), 'utf8');
  console.log('ok:', result.ok, result.error || '');
  console.log('botId:', result.botId, '| chatCount:', result.chatCount);
  console.log('targetItem:', JSON.stringify(result.targetItem || null, null, 1).slice(0, 1500));
  console.log('targetDetail:', JSON.stringify(result.targetDetail || null, null, 1).slice(0, 1500));
  console.log('sampleItem:', JSON.stringify(result.sampleItem || null, null, 1).slice(0, 800));
  console.log('detail ->', OUT);
  release();
}
