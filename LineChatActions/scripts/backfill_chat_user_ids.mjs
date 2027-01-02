// backfill_chat_user_ids.mjs - 一次性回填: 給既有 chat_history 檔補 lineUserId/webChatId,
//   並把「同一 lineUserId 的多個改名檔」合併成一檔(保留endDate最新者, 刪其餘)。
// 用法: node scripts/backfill_chat_user_ids.mjs [--dry-run] [帳號名稱...]
//   不給帳號 = 全部三個帳號。需要 Chrome 已登入 chat.line.biz(會開視窗抓聊天室索引)。
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { CONFIG } from '../src/config.mjs';
import { bnbs } from '../src/accounts.mjs';
import { acquire, release } from '../src/browser.mjs';
import { enterRoom } from '../src/chat_nav.mjs';
import { FN_SAFE, keyOf, mergeMessages } from '../src/merge.mjs';
import { fetchRoomIndex, loadLineUserMap, syncBridge, resolveRoomEntry } from '../src/lib/room_ids.mjs';

const DRY = process.argv.includes('--dry-run');
const args = process.argv.slice(2).filter((a) => a !== '--dry-run');
const accounts = args.length ? args : Object.keys(bnbs);
const norm = (s) => String(s || '').replace(/\s+/g, ' ').trim();
const keyEq = (a, b) => norm(a).toLowerCase() === norm(b).toLowerCase();
const chatDir = CONFIG.CHAT_DIR;

function entryNames(e) {
  const out = [];
  if (e.display_name) out.push(norm(e.display_name));
  for (const n of (e.previous_names || [])) if (n) out.push(norm(n));
  return out.filter(Boolean);
}
function hotelMatches(account, hotelname) {
  const a = norm(account).toLowerCase();
  const b = norm(hotelname).toLowerCase();
  if (!a || !b) return false;
  return a === b || a.includes(b) || b.includes(a);
}

const map = loadLineUserMap();
let filesTouched = 0;
let filesMerged = 0;
let filesDeleted = 0;
const report = [];

const ctx = await acquire();
for (const account of accounts) {
  const accSeg = FN_SAFE(account);
  // 1) 聊天室索引 + 橋接
  let roomIndex = [];
  try {
    await enterRoom(ctx, account, '', {});
    roomIndex = await fetchRoomIndex(ctx, account);
    syncBridge(roomIndex, map, account);
    console.log(`[${account}] 聊天室索引 ${roomIndex.length} 間`);
  } catch (e) {
    console.log(`[${account}] 聊天室索引失敗(僅用名稱比對): ${e.message}`);
  }
  // 2) 逐檔回填
  const accFiles = [];
  for (const f of fs.readdirSync(chatDir)) {
    if (!f.toLowerCase().endsWith('.json')) continue;
    const k = keyOf(f);
    if (!k || k.acc !== accSeg) continue;
    accFiles.push({ f, k, p: path.join(chatDir, f) });
  }
  const byLineUser = new Map();
  for (const item of accFiles) {
    let j;
    try { j = JSON.parse(fs.readFileSync(item.p, 'utf8')); } catch { continue; }
    const person = norm(j.person) || k.person;
    let dirty = false;
    if (!j.lineUserId) {
      const cands = Object.entries(map).filter(([, e]) => hotelMatches(account, e.hotelname)
        && entryNames(e).some((n) => keyEq(n, person)));
      if (cands.length === 1) { j.lineUserId = cands[0][0]; dirty = true; }
    }
    if (!j.webChatId && roomIndex.length) {
      const entry = resolveRoomEntry(roomIndex, person);
      if (entry) { j.webChatId = entry.chatId; dirty = true; }
    }
    if (dirty && !DRY) {
      fs.writeFileSync(item.p, JSON.stringify(j, null, 2), 'utf8');
      filesTouched++;
    }
    report.push({ account, file: item.f, person, lineUserId: j.lineUserId || '', webChatId: j.webChatId || '', dry: DRY });
    if (j.lineUserId) {
      const g = byLineUser.get(j.lineUserId) || [];
      g.push({ ...item, rec: j });
      byLineUser.set(j.lineUserId, g);
    }
  }
  // 3) 同 lineUserId 多檔 -> 合併
  for (const [uid, group] of byLineUser) {
    if (group.length < 2) continue;
    group.sort((a, b) => String(a.rec.endDate || '').localeCompare(String(b.rec.endDate || '')));
    const keep = group[group.length - 1];
    const allMsgs = group.reduce((acc, x) => mergeMessages(acc, x.rec.messages || []), []);
    const dated = allMsgs.map((m) => m.date).filter(Boolean).sort();
    keep.rec.messages = allMsgs;
    keep.rec.startDate = dated[0] || keep.rec.startDate || '';
    keep.rec.endDate = dated[dated.length - 1] || keep.rec.endDate || '';
    keep.rec.totalMessages = allMsgs.length;
    filesMerged++;
    console.log(`[合併] ${account} uid=${uid}: ${group.length} 檔 -> ${keep.f} (${allMsgs.length} 則)`);
    if (!DRY) {
      fs.writeFileSync(keep.p, JSON.stringify(keep.rec, null, 2), 'utf8');
      for (const x of group.slice(0, -1)) {
        fs.unlinkSync(x.p);
        filesDeleted++;
        console.log(`  [刪除] ${x.f}`);
      }
    }
  }
}
release();
console.log(`\n=== 回填完成 ${DRY ? '(dry-run)' : ''} ===`);
console.log(`補欄位: ${filesTouched} 檔 | 合併群: ${filesMerged} | 刪除舊檔: ${filesDeleted}`);
fs.writeFileSync(path.join(CONFIG.DATA_DIR, 'backfill_chat_user_ids_report.json'), JSON.stringify(report, null, 2), 'utf8');
console.log('明細 ->', path.join(CONFIG.DATA_DIR, 'backfill_chat_user_ids_report.json'));