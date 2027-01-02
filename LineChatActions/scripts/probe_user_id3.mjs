// probe_user_id3.mjs - 抓完整 chats 清單, 比對 profile.userId 與 line_user_map 的 key 是否同碼。
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { acquire, release } from '../src/browser.mjs';
import { enterRoom } from '../src/chat_nav.mjs';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const ACCOUNT = process.argv[2] || '澎湖民宿藍海天晴';
const OUT = path.resolve(__dirname, '..', '..', 'Line-Data', 'probe_user_id3_result.json');
const MAP = path.resolve(__dirname, '..', '..', 'Line-Data', 'line_user_map', 'line_user_map.json');

const ctx = await acquire();
const result = { account: ACCOUNT };
try {
  await enterRoom(ctx, ACCOUNT, '', {});
  const page = ctx.pages().find((p) => p.url().includes('chat.line.biz')) ?? ctx.pages()[0];
  const botId = (page.url().match(/chat\.line\.biz\/([^/?#]+)/) || [])[1] || '';
  result.botId = botId;

  // 分頁抓全部 chats
  const all = [];
  let next = '';
  for (let i = 0; i < 40; i++) {
    const q = '/api/v2/bots/' + botId + '/chats?folderType=ALL&limit=25&prioritizePinnedChat=true' + (next ? '&next=' + encodeURIComponent(next) : '');
    const data = await page.evaluate(async (u) => {
      const r = await fetch(u, { headers: { accept: 'application/json' } });
      return await r.json();
    }, q);
    const list = data.list || [];
    all.push(...list.map((c) => ({ chatId: c.chatId, name: c.profile?.name || '', nickname: c.profile?.nickname || '', userId: c.profile?.userId || '', chatType: c.chatType })));
    next = data.next || '';
    if (!next || !list.length) break;
  }
  result.chatTotal = all.length;

  const map = JSON.parse(fs.readFileSync(MAP, 'utf8'));
  const mapKeys = new Set(Object.keys(map));
  const mapByName = new Map();
  for (const e of Object.values(map)) {
    for (const n of [e.display_name, ...(e.previous_names || [])]) if (n) mapByName.set(String(n).trim(), e.user_id);
  }
  let userIdIntersect = 0;
  let nameIntersect = 0;
  const samples = [];
  for (const c of all) {
    const uidHit = mapKeys.has(c.userId);
    const nameHit = mapByName.has((c.name || '').trim()) || mapByName.has((c.nickname || '').trim());
    if (uidHit) userIdIntersect++;
    if (nameHit) nameIntersect++;
    if (samples.length < 400) samples.push({ ...c, uidHit, nameHit });
  }
  result.userIdIntersect = userIdIntersect;
  result.nameIntersect = nameIntersect;
  result.samples = samples;
  result.mapCount = mapKeys.size;
  result.ok = true;
} catch (e) {
  result.ok = false;
  result.error = String((e && e.message) || e).slice(0, 500);
} finally {
  fs.writeFileSync(OUT, JSON.stringify(result, null, 2), 'utf8');
  console.log('ok:', result.ok, result.error || '');
  console.log('chatTotal:', result.chatTotal, '| mapCount:', result.mapCount);
  console.log('userId 交集:', result.userIdIntersect, '| name/nickname 交集:', result.nameIntersect);
  const hits = (result.samples || []).filter((s) => s.uidHit || s.nameHit).slice(0, 15);
  console.log('命中樣本:', JSON.stringify(hits, null, 1).slice(0, 2000));
  console.log('detail ->', OUT);
  release();
}
