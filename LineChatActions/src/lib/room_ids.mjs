// room_ids.mjs - 聊天室索引(chat.line.biz 內部 API) + 橋接表(web userId <-> Kafka userId)。
//   背景: chat.line.biz 的 profile.userId 與 Messaging API(Kafka) 的 userId 是兩套 ID(探測實證 0 交集),
//   但名稱/暱稱可對上 line_user_map(display_name + previous_names)。本模組:
//     1) fetchRoomIndex: 抓完整聊天室清單 {chatId, name, nickname, userId(web)}
//     2) syncBridge:    以「帳號(hotel)相符 + 名稱唯一相符」建立/更新 mid_bridge.json
//     3) resolveRoomEntry / resolveLineUserId: 同步流程取用
//   橋接表: Line-Data/line_user_map/mid_bridge.json, key=webUserId:
//     { lineUserId, hotelname, roomName, nickname, updatedAt }
import fs from 'node:fs';
import path from 'node:path';
import { CONFIG } from '../config.mjs';

const MAP_DIR = path.join(CONFIG.DATA_DIR, 'line_user_map');
const MAP_FILE = path.join(MAP_DIR, 'line_user_map.json');
const BRIDGE_FILE = path.join(MAP_DIR, 'mid_bridge.json');

const norm = (s) => String(s || '').replace(/\s+/g, ' ').trim();
const keyEq = (a, b) => norm(a).toLowerCase() === norm(b).toLowerCase();

// 帳號名稱 vs map 的 hotelname: 相等或互相包含(澎湖民宿藍海天晴 vs 藍海天晴)
export function hotelMatches(account, hotelname) {
  const a = norm(account).toLowerCase();
  const b = norm(hotelname).toLowerCase();
  if (!a || !b) return false;
  return a === b || a.includes(b) || b.includes(a);
}

// 抓某帳號聊天頁的完整聊天室清單(分頁, 上限 60 頁 x 25)。需在該帳號的 chat.line.biz 頁面上執行。
export async function fetchRoomIndex(ctx, account = '', { maxPages = 60, timeoutMs = 20000 } = {}) {
  const pages = ctx.pages();
  let page = pages.find((p) => /chat\.line\.biz\/U[^/?#]+/.test(p.url())) ?? null;
  if (!page) page = pages.find((p) => p.url().includes('chat.line.biz')) ?? null;
  if (!page) throw new Error('fetchRoomIndex: 找不到 chat.line.biz 頁面');
  const m = page.url().match(/chat\.line\.biz\/([^/?#]+)/);
  const botId = m ? m[1] : '';
  if (!botId) throw new Error('fetchRoomIndex: 無法從 URL 解析 botId: ' + page.url());

  const rooms = [];
  let next = '';
  for (let i = 0; i < maxPages; i++) {
    const q = '/api/v2/bots/' + botId + '/chats?folderType=ALL&limit=25&prioritizePinnedChat=true'
      + (next ? '&next=' + encodeURIComponent(next) : '');
    const data = await page.evaluate(async (u) => {
      const r = await fetch(u, { headers: { accept: 'application/json' } });
      if (!r.ok) return { __error: 'HTTP ' + r.status };
      return await r.json();
    }, q);
    if (data && data.__error) throw new Error('chats API ' + data.__error);
    const list = (data && data.list) || [];
    for (const c of list) {
      const p = c.profile || {};
      rooms.push({ chatId: c.chatId || '', name: norm(p.name), nickname: norm(p.nickname), userId: norm(p.userId), chatType: c.chatType || '' });
    }
    next = (data && data.next) || '';
    if (!next || !list.length) break;
  }
  // 只留 1:1 聊天
  return rooms.filter((r) => r.chatType === 'USER' && r.userId);
}

export function loadLineUserMap() {
  try { return JSON.parse(fs.readFileSync(MAP_FILE, 'utf8')); } catch { return {}; }
}

export function loadBridge() {
  try {
    const d = JSON.parse(fs.readFileSync(BRIDGE_FILE, 'utf8'));
    return d && typeof d === 'object' && !Array.isArray(d) ? d : {};
  } catch { return {}; }
}

export function saveBridge(bridge) {
  fs.mkdirSync(MAP_DIR, { recursive: true });
  const tmp = BRIDGE_FILE + '.tmp';
  fs.writeFileSync(tmp, JSON.stringify(bridge, null, 2), 'utf8');
  fs.renameSync(tmp, BRIDGE_FILE);
  return true;
}

// map 條目的候選名稱(顯示名 + 歷史名)
function entryNames(e) {
  const out = [];
  if (e.display_name) out.push(norm(e.display_name));
  for (const n of (e.previous_names || [])) if (n) out.push(norm(n));
  return out.filter(Boolean);
}

// 以「hotel 相符 + 名稱唯一相符」更新橋接表。回傳更新後的 bridge(有變更才寫檔)。
//   配對規則: room.name 或 room.nickname 精確相等 entry 的 display_name/previous_names;
//   同一 entry 只配一室、同一室只配一 entry, 多候選者跳過(寧缺勿濫)。
export function syncBridge(roomIndex, map, account, { save = true, bridge = null } = {}) {
  const b = bridge || loadBridge();
  const entries = Object.entries(map || {});
  const pairs = []; // { webUserId, lineUserId, roomName, nickname }
  for (const room of roomIndex || []) {
    const cands = entries.filter(([uid, e]) => hotelMatches(account, e.hotelname)
      && entryNames(e).some((n) => keyEq(n, room.name) || keyEq(n, room.nickname)));
    if (cands.length === 1) {
      pairs.push({ webUserId: room.userId, lineUserId: cands[0][0], roomName: room.name, nickname: room.nickname });
    }
  }
  let changed = false;
  const now = new Date().toISOString();
  for (const p of pairs) {
    const old = b[p.webUserId];
    if (!old || old.lineUserId !== p.lineUserId) {
      b[p.webUserId] = { lineUserId: p.lineUserId, hotelname: account, roomName: p.roomName, nickname: p.nickname, updatedAt: now };
      changed = true;
    } else {
      old.roomName = p.roomName; old.nickname = p.nickname; // 名稱更新, 不動 updatedAt
    }
  }
  if (changed && save) saveBridge(b);
  return b;
}

// DOM 清單列名稱 -> 聊天室索引項目(name 精確 > nickname > 包含)
export function resolveRoomEntry(roomIndex, domName) {
  if (!roomIndex || !roomIndex.length || !domName) return null;
  const n = norm(domName);
  return roomIndex.find((r) => keyEq(r.name, n))
    || roomIndex.find((r) => r.nickname && keyEq(r.nickname, n))
    || roomIndex.find((r) => (r.name && r.name.includes(n)) || (n && n.includes(r.name)))
    || null;
}

export function resolveLineUserId(bridge, webUserId) {
  if (!bridge || !webUserId) return '';
  const e = bridge[webUserId];
  return e && e.lineUserId ? e.lineUserId : '';
}