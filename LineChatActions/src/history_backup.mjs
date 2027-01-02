// history_backup.mjs - 依 dateline 逐房進入抓「完整/增量」歷史並寫檔(移植自 open_chat_history_backup.mjs)。
//   context 由服務端注入; 增量模式: 讀 outDir 同 {帳號,使用者} 既有最新日期作 untilDate, 只向上補載至此日,
//   再與既有訊息合併寫回新 endDate 檔。outDir 通常是共享的 chat_history/。
import fs from 'node:fs';
import path from 'node:path';
import { getChatListByDateline, pickAccountId } from './chat_nav.mjs';
import { getChatHistory } from './lib/chat_history.mjs';
import { FN_SAFE, keyOf, scanPriorHistory, scanPriorByLineUserId, mergeMessages } from './merge.mjs';
import { fetchRoomIndex, loadLineUserMap, syncBridge, resolveRoomEntry, resolveLineUserId } from './lib/room_ids.mjs';

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

export async function backupChatHistoryByDateline(ctx, account, dateline, {
  datebelow = new Date(),
  includeUnread = false,
  outDir = '',
  incremental = false,
  ...listOpts
} = {}) {
  if (!account) throw new Error('account(民宿名稱)不可為空。');

  let chats = await getChatListByDateline(ctx, account, dateline, { datebelow, ...listOpts });
  if (!includeUnread) {
    const unreadCut = chats.filter((c) => c.isUnRead).length;
    if (unreadCut) chats = chats.filter((c) => !c.isUnRead);
  }
  const accountId = pickAccountId(ctx);

  // 聊天室索引 + 橋接表: 供紀錄檔補 lineUserId/webChatId, 以及改名後辨識舊檔(失敗不阻擋同步)。
  let roomIndex = [];
  let bridge = {};
  try {
    roomIndex = await fetchRoomIndex(ctx, account);
    bridge = syncBridge(roomIndex, loadLineUserMap(), account);
    console.log(`[備份] 聊天室索引 ${roomIndex.length} 間, 橋接表(全) ${Object.keys(bridge).length} 筆`);
  } catch (e) {
    console.log(`[備份] 聊天室索引/橋接取得失敗(不影響本輪同步): ${e.message}`);
  }

  if (!chats.length) {
    console.log(`[備份] 『${account}』沒有最新訊息日期大於 ${dateline} 的聊天室, 無需備份。`);
    return [];
  }
  console.log(`[備份] 『${account}』共 ${chats.length} 個聊天室待備份` + (incremental ? ' [增量合併模式]' : ''));

  const results = [];
  for (let i = 0; i < chats.length; i++) {
    const c = chats[i];
    console.log(`\n[備份 ${i + 1}/${chats.length}] 進入聊天室「${c.name}」...`);
    try {
      await c.open();
      await sleep(1500);

      // 聊天室 ID 解析: webChatId(chat.line.biz) + lineUserId(Kafka, 經橋接表)
      const entry = roomIndex.length ? resolveRoomEntry(roomIndex, c.name) : null;
      const webChatId = entry ? entry.chatId : '';
      const lineUserId = entry ? resolveLineUserId(bridge, entry.userId) : '';
      if (lineUserId) console.log(`  [聊天室] ${c.name} -> lineUserId=${lineUserId}`);

      let priorMsgs = [];
      let untilDate = '';
      let oldIdFiles = []; // 同 lineUserId 的舊名檔: 合併寫入成功後刪除
      if (incremental && outDir) {
        const prior = scanPriorHistory(outDir, account, c.name);
        priorMsgs = prior.msgs;
        untilDate = prior.maxEnd; // 無既有檔 -> '' -> getChatHistory 抓完整歷史
        if (untilDate) console.log(`  [增量] 既有最新日期 ${untilDate}, 只向上補載至此日 (既有 ${priorMsgs.length} 則)`);
        else console.log('  [增量] 無既有紀錄, 首次抓取完整歷史。');
        if (lineUserId) {
          const priorId = scanPriorByLineUserId(outDir, account, lineUserId);
          if (priorId.msgs.length) {
            priorMsgs = mergeMessages(priorId.msgs, priorMsgs);
            if (priorId.maxEnd > untilDate) untilDate = priorId.maxEnd;
            const curSeg = FN_SAFE(c.name);
            oldIdFiles = priorId.files.filter((f) => { const k = keyOf(f); return k && FN_SAFE(k.person) !== curSeg; });
            if (oldIdFiles.length) console.log(`  [改名合併] 依 lineUserId 辨識到 ${oldIdFiles.length} 個舊名檔: ${oldIdFiles.join(', ')}`);
          }
        }
      }

      const history = await getChatHistory(ctx, { account, person: c.name, accountId, outDir, untilDate });

      if (incremental && outDir && priorMsgs.length && history.endDate) {
        const mergedMsgs = mergeMessages(priorMsgs, history.messages);
        const dated = mergedMsgs.map((m) => m.date).filter(Boolean).sort();
        const rec = {
          account: history.account || account,
          accountId: history.accountId || accountId,
          person: history.person || c.name,
          startDate: dated[0] || '',
          endDate: dated[dated.length - 1] || '',
          totalMessages: mergedMsgs.length,
          messages: mergedMsgs,
        };
        if (lineUserId) rec.lineUserId = lineUserId;
        if (webChatId) rec.webChatId = webChatId;
        const name = `${FN_SAFE(history.account || account)}-${FN_SAFE(history.endDate) || 'noDate'}-${FN_SAFE(c.name)}.json`;
        fs.mkdirSync(outDir, { recursive: true });
        fs.writeFileSync(path.join(outDir, name), JSON.stringify(rec, null, 2), 'utf8');
        for (const f of oldIdFiles) {
          try { fs.unlinkSync(path.join(outDir, f)); console.log(`  [改名合併] 已刪除舊名檔 ${f}`); } catch { /* 忽略 */ }
        }
        history.totalMessages = mergedMsgs.length;
        console.log(`  -> 完成(合併): 既有 ${priorMsgs.length} + 本次 ${history.messages.length} -> 共 ${mergedMsgs.length} 則, 寫入 ${name}`);
      } else {
        console.log(`  -> 完成: ${history.totalMessages} 則`);
        // getChatHistory 已寫檔: 回填 lineUserId/webChatId 欄位
        if (outDir && (lineUserId || webChatId) && history.endDate) {
          const histFile = path.join(outDir, `${FN_SAFE(history.account || account)}-${FN_SAFE(history.endDate) || 'noDate'}-${FN_SAFE(history.person || c.name)}.json`);
          try {
            const j = JSON.parse(fs.readFileSync(histFile, 'utf8'));
            let dirty = false;
            if (lineUserId && j.lineUserId !== lineUserId) { j.lineUserId = lineUserId; dirty = true; }
            if (webChatId && j.webChatId !== webChatId) { j.webChatId = webChatId; dirty = true; }
            if (dirty) fs.writeFileSync(histFile, JSON.stringify(j, null, 2), 'utf8');
          } catch { /* 忽略 */ }
        }
      }
      results.push({ name: c.name, totalMessages: history.totalMessages });
    } catch (err) {
      // 保留堆疊首行(前 3 行), 讓 /sync/status 的 logTail 能顯示真正失敗位置而不只是訊息。
      const where = (err && err.stack) ? String(err.stack).split("\n").slice(0, 3).join(" | ") : err.message;
      console.error(`  -> 失敗: ${err.message}`);
      console.error(`     ${where}`);
      results.push({ name: c.name, totalMessages: 0, error: err.message, stack: where });
    }
  }
  console.log(`\n[備份] 『${account}』結束: 成功 ${results.filter((r) => !r.error).length} / ${chats.length} 間。`);
  return results;
}