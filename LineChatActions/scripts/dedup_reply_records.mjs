// dedup_reply_records.mjs - 一次性清理: 移除既有 chat_history 檔的「AI 回覆雙寫」。
//
// 背景: reply_record.py 在 AI 回覆送出後立即附加進聊天檔(帶 src=reply_record),
// 下一次同步又從 LINE WEB 抓回同一則再寫一次; 舊版 merge.mjs 去重採時間字串
// 精確比對, 補零差異(9:56 vs 09:56)與 +-1 分鐘漂移會漏掉 -> 歷史檔殘留兩筆
// 相同 AI 回覆。merge.mjs 已修(時間正規化 + 標記近時窗), 这支清舊檔。
//
// 用法(LineChatActions 目錄):
//   node scripts/dedup_reply_records.mjs --dry-run   // 只列出, 不寫檔
//   node scripts/dedup_reply_records.mjs             // 清理並重寫
//   node scripts/dedup_reply_records.mjs <chatDir> [--dry-run]
//
// 移除規則(候選對: contentKey 相同、sender=帳號 own 訊息、內容非空、
// 時間差 <= REPLY_DEDUP_WINDOW_MIN 分):
//   1. 一側 src 非空(附加標記 reply_record/web_manual) -> 移除有標記者;
//   2. 否則一側 read 為布林、另一側不是 -> 移除無布林 read 者(附加不帶 read);
//   3. 否則一側補零 HH:MM、另一側不補 -> 移除補零者(附加格式);
//   4. 判無聊則 -> 保守保留。
import fs from 'node:fs';
import path from 'node:path';
import { pathToFileURL } from 'node:url';
import { CONFIG } from '../src/config.mjs';
import { contentKey, timeMinutes, isMarked, REPLY_DEDUP_WINDOW_MIN } from '../src/merge.mjs';

const PADDED_RE = /^(0\d|[12]\d):/;

// 回傳要移除的是 a 還是 b('a'|'b'); 判無聊則回 null。
export function pickVictim(a, b) {
  const ma = isMarked(a);
  const mb = isMarked(b);
  if (ma !== mb) return ma ? 'a' : 'b';
  const ra = typeof a.read === 'boolean';
  const rb = typeof b.read === 'boolean';
  if (ra !== rb) return ra ? 'b' : 'a';
  const pa = PADDED_RE.test(String(a.time || ''));
  const pb = PADDED_RE.test(String(b.time || ''));
  if (pa !== pb) return pa ? 'a' : 'b';
  return null;
}

// 單一 record 去重(就地改 rec.messages/totalMessages), 回傳移除筆數。
export function dedupRecord(rec) {
  const msgs = Array.isArray(rec.messages) ? rec.messages : [];
  const account = rec.account || '';
  const buckets = new Map(); // contentKey -> [索引](僅帳號 own 且內容非空)
  msgs.forEach((m, i) => {
    if (!m || (m.sender || '') !== account || !m.content) return;
    const ck = contentKey(m);
    if (!buckets.has(ck)) buckets.set(ck, []);
    buckets.get(ck).push(i);
  });
  const drop = new Set();
  for (const idxs of buckets.values()) {
    const kept = [];
    for (const i of idxs) {
      for (const k of kept) {
        if (drop.has(k)) continue;
        if (Math.abs(timeMinutes(msgs[k].time) - timeMinutes(msgs[i].time)) > REPLY_DEDUP_WINDOW_MIN) continue;
        const v = pickVictim(msgs[k], msgs[i]);
        if (v === 'a') drop.add(k);
        else if (v === 'b') drop.add(i);
        break;
      }
      if (!drop.has(i)) kept.push(i);
    }
  }
  if (!drop.size) return 0;
  rec.messages = msgs.filter((_, i) => !drop.has(i));
  rec.totalMessages = rec.messages.length;
  return drop.size;
}

function main() {
  const args = process.argv.slice(2);
  const dryRun = args.includes('--dry-run');
  const dir = args.find((a) => !a.startsWith('--')) || CONFIG.CHAT_DIR;
  if (!fs.existsSync(dir)) { console.error('找不到目錄:', dir); process.exit(1); }
  let files = 0;
  let removed = 0;
  for (const f of fs.readdirSync(dir).sort()) {
    if (!f.toLowerCase().endsWith('.json')) continue;
    const p = path.join(dir, f);
    let rec;
    try { rec = JSON.parse(fs.readFileSync(p, 'utf8')); } catch { continue; }
    const n = dedupRecord(rec);
    if (!n) continue;
    files++;
    removed += n;
    console.log(`${dryRun ? '[dry-run] 可移除' : '[已移除]'} ${f}: ${n} 筆`);
    if (!dryRun) fs.writeFileSync(p, JSON.stringify(rec, null, 2), 'utf8');
  }
  console.log(`完成: ${files} 檔, 共 ${removed} 筆重複${dryRun ? '(dry-run, 未寫檔)' : ''}。`);
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) main();
