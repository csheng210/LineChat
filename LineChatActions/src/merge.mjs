// merge.mjs - 同步/備份共用的純函式(整合自 update 腳本與 open_chat_history_backup.mjs)。
import fs from 'node:fs';
import path from 'node:path';

export const FN_SAFE = (s) => (s || '').replace(/[\\/:*?"<>|]/g, '_').trim();

export function keyOf(fname) {
  const m = /^(.*)-(\d{4}_\d{2}_\d{2})-(.*)\.json$/.exec(fname);
  return m ? { acc: m[1], date: m[2], person: m[3] } : null;
}

export function timeMinutes(t) {
  if (!t) return 0;
  const s = String(t).trim();
  let hh;
  let mm;
  let pm;
  const ap = s.match(/(上午|下午|AM|PM)/i);
  const hm = s.match(/(\d{1,2}):(\d{2})/);
  if (!hm) return 0;
  hh = +hm[1];
  mm = +hm[2];
  const tag = ap ? ap[1].toUpperCase() : '';
  if (tag === '下午' || tag === 'PM') pm = true;
  else if (tag === '上午' || tag === 'AM') pm = false;
  if (pm === true && hh < 12) hh += 12;
  if (pm === false && hh === 12) hh = 0;
  return hh * 60 + mm;
}

// 內容鍵(不含時間): 供 reply_record「近時窗」去重比對。
export function contentKey(m) {
  return [m.date || '', m.sender || '', m.type || '', m.content || '',
    m.sticker_url || '', m.image_url || '', m.image_local || ''].join('\u0000');
}

export function msgKey(m) {
  // 時間正規化成分鐘數: '9:56' 與 '09:56' 為同一則
  // (reply_record 附加補零 vs DOM 掃描不補零)。
  return contentKey(m) + '\u0000' + timeMinutes(m.time);
}

const pad5 = (n) => String(n).padStart(5, '0');

// 近時窗去重: 附加進檔的訊息(AI 回覆 reply_record / 網頁手動傳送 web_manual)
// 帶 src 標記; 內容相同且時間差 <= 視窗分鐘數時, 任一側有標記(src 非空)
// 就把後者跳過(附加記時與 LINE WEB 顯示可能漂移 +-1 分鐘)。
export const REPLY_SRC = 'reply_record';
export const REPLY_DEDUP_WINDOW_MIN = 3;
export const isMarked = (m) => String((m && m.src) || '').trim() !== '';

export function mergeMessages(existingMsgs, newMsgs) {
  const seen = new Set();
  const buckets = new Map(); // contentKey -> [{ min, marked }](已保留的訊息)
  const out = [];
  const push = (m) => {
    if (!m || typeof m !== 'object') return;
    const k = msgKey(m);
    if (seen.has(k)) return;
    const ck = contentKey(m);
    const min = timeMinutes(m.time);
    const marked = isMarked(m);
    const list = buckets.get(ck);
    if (list && (marked || list.some((e) => e.marked))
        && list.some((e) => Math.abs(e.min - min) <= REPLY_DEDUP_WINDOW_MIN)) return;
    seen.add(k);
    if (list) list.push({ min, marked });
    else buckets.set(ck, [{ min, marked }]);
    out.push(m);
  };
  (Array.isArray(existingMsgs) ? existingMsgs : []).forEach(push);
  (Array.isArray(newMsgs) ? newMsgs : []).forEach(push);
  out.sort((a, b) => {
    const ka = (a.date || '') + '\u0000' + pad5(timeMinutes(a.time));
    const kb = (b.date || '') + '\u0000' + pad5(timeMinutes(b.time));
    return ka < kb ? -1 : ka > kb ? 1 : 0;
  });
  return out;
}

export function computeStale(changed, allJson) {
  const changedSet = new Set(changed);
  const groupKeys = new Set();
  for (const nf of changed) {
    const k = keyOf(nf);
    if (k) groupKeys.add(k.acc + '\u0000' + k.person);
  }
  const stale = new Set();
  for (const g of allJson) {
    if (changedSet.has(g)) continue;
    const kg = keyOf(g);
    if (!kg) continue;
    if (groupKeys.has(kg.acc + '\u0000' + kg.person)) stale.add(g);
  }
  return [...stale].sort();
}

export function buildRecord({ account, accountId, person, messages, Unread, extra }) {
  const msgs = Array.isArray(messages) ? messages : [];
  const dated = msgs.map((m) => m.date).filter(Boolean).sort();
  const rec = {
    account: account || '',
    accountId: accountId || '',
    person: person || '',
    startDate: dated[0] || '',
    endDate: dated[dated.length - 1] || '',
    totalMessages: msgs.length,
    messages: msgs,
    Unread: Unread === true,
  };
  if (extra && typeof extra === 'object') Object.assign(rec, extra);
  return rec;
}

export function scanPriorHistory(outDir, account, person) {
  const accSeg = FN_SAFE(account);
  const personSeg = FN_SAFE(person);
  const msgs = [];
  const files = [];
  let maxEnd = '';
  let entries = [];
  try { entries = fs.readdirSync(outDir); } catch { return { msgs, maxEnd, files }; }
  for (const f of entries) {
    if (!f.toLowerCase().endsWith('.json')) continue;
    const k = keyOf(f);
    if (!k || k.acc !== accSeg || k.person !== personSeg) continue;
    files.push(f);
    try {
      const j = JSON.parse(fs.readFileSync(path.join(outDir, f), 'utf8'));
      if (j && Array.isArray(j.messages)) msgs.push(...j.messages);
      const end = (j && j.endDate) || k.date.replace(/_/g, '/');
      if (end > maxEnd) maxEnd = end;
    } catch { /* skip */ }
  }
  return { msgs, maxEnd, files };
}

// 依 record 內 lineUserId 找既有檔(改名後的舊名檔也用得上)。回傳 { msgs, maxEnd, files }。
export function scanPriorByLineUserId(outDir, account, lineUserId) {
  if (!lineUserId) return { msgs: [], maxEnd: '', files: [] };
  const accSeg = FN_SAFE(account);
  const msgs = [];
  const files = [];
  let maxEnd = '';
  let entries = [];
  try { entries = fs.readdirSync(outDir); } catch { return { msgs, maxEnd, files }; }
  for (const f of entries) {
    if (!f.toLowerCase().endsWith('.json')) continue;
    const k = keyOf(f);
    if (!k || k.acc !== accSeg) continue;
    let j = null;
    try { j = JSON.parse(fs.readFileSync(path.join(outDir, f), 'utf8')); } catch { continue; }
    if (!j || String(j.lineUserId || '') !== lineUserId) continue;
    files.push(f);
    if (Array.isArray(j.messages)) msgs.push(...j.messages);
    const end = j.endDate || k.date.replace(/_/g, '/');
    if (end > maxEnd) maxEnd = end;
  }
  return { msgs, maxEnd, files };
}
export function snapshotDir(dir) {
  const map = {};
  try {
    for (const f of fs.readdirSync(dir)) {
      if (f.toLowerCase().endsWith('.json')) map[f] = fs.statSync(path.join(dir, f)).mtimeMs;
    }
  } catch { /* not exist */ }
  return map;
}

export function setUnreadField(filePath, val) {
  try {
    const obj = JSON.parse(fs.readFileSync(filePath, 'utf8'));
    if (obj && typeof obj === 'object') {
      obj.Unread = val === true;
      fs.writeFileSync(filePath, JSON.stringify(obj, null, 2), 'utf8');
      return true;
    }
  } catch { /* skip */ }
  return false;
}
