// test_room_ids.mjs - room_ids 純函式 + scanPriorByLineUserId 測試。
//   執行: cd LineChatActions; node --test tests/test_room_ids.mjs
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { hotelMatches, resolveRoomEntry, syncBridge } from '../src/lib/room_ids.mjs';
import { scanPriorByLineUserId } from '../src/merge.mjs';

test('hotelMatches: 相等/包含/不包含', () => {
  assert.equal(hotelMatches('澎湖民宿藍海天晴', '藍海天晴'), true);
  assert.equal(hotelMatches('飛樂米|澎湖民宿', '飛樂米'), true);
  assert.equal(hotelMatches('澎湖民宿藍海天晴', '澎湖民宿藍海天晴'), true);
  assert.equal(hotelMatches('澎湖民宿藍海天晴', '藍海風晴'), false);
  assert.equal(hotelMatches('', '藍海天晴'), false);
});

const rooms = [
  { chatId: 'Uaaa', name: '陳建聖', nickname: '陳建聖b', userId: 'W1', chatType: 'USER' },
  { chatId: 'Ubbb', name: '郭紫潔', nickname: '', userId: 'W2', chatType: 'USER' },
];

test('resolveRoomEntry: name 精確 > nickname > 包含', () => {
  assert.equal(resolveRoomEntry(rooms, '陳建聖b').chatId, 'Uaaa'); // nickname
  assert.equal(resolveRoomEntry(rooms, '陳建聖').chatId, 'Uaaa');  // name
  assert.equal(resolveRoomEntry(rooms, '郭紫潔').chatId, 'Ubbb');
  assert.equal(resolveRoomEntry(rooms, '不認識的人'), null);
  assert.equal(resolveRoomEntry([], '陳建聖'), null);
});

test('syncBridge: 唯一相符建橋、多候選跳過、異 hotel 跳過', () => {
  const map = {
    'U6a': { user_id: 'U6a', display_name: '陳建聖', hotelname: '藍海天晴', previous_names: ['陳建聖b'] },
    'U6b': { user_id: 'U6b', display_name: '陳建聖', hotelname: '藍海風晴', previous_names: [] },
    'U6c': { user_id: 'U6c', display_name: '郭紫潔', hotelname: '藍海天晴', previous_names: [] },
    'U6d': { user_id: 'U6d', display_name: '王小明', hotelname: '飛樂米', previous_names: [] },
  };
  const bridge = syncBridge(rooms, map, '澎湖民宿藍海天晴', { save: false, bridge: {} });
  assert.equal(bridge['W1'].lineUserId, 'U6a'); // 陳建聖 同名的兩筆分屬不同 hotel, 只有一筆 hotel 相符
  assert.equal(bridge['W2'].lineUserId, 'U6c');
  assert.equal(bridge['W3'], undefined);
});

test('scanPriorByLineUserId: 同 uid 跨名撈檔、異 uid/帳號排除', () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'rid-'));
  const mk = (name, uid, end, count) => {
    const rec = { person: name, lineUserId: uid, endDate: end, totalMessages: count,
      messages: Array.from({ length: count }, (_, i) => ({ content: name + i, date: end, time: '10:00' })) };
    fs.writeFileSync(path.join(dir, `澎湖民宿藍海天晴-${end.replace(/\//g, '_')}-${name}.json`), JSON.stringify(rec));
  };
  mk('舊名甲', 'U9x', '2026/10/17', 2);
  mk('新名乙', 'U9x', '2027/01/01', 3);
  mk('路人丙', 'U8y', '2027/01/01', 1);
  fs.writeFileSync(path.join(dir, '飛樂米_澎湖民宿-2027_01_01-異帳號丁.json'),
    JSON.stringify({ person: '異帳號丁', lineUserId: 'U9x', endDate: '2027-01-01', messages: [{ content: 'x', date: '2027-01-01' }] }));

  const r = scanPriorByLineUserId(dir, '澎湖民宿藍海天晴', 'U9x');
  assert.equal(r.files.length, 2);
  assert.equal(r.msgs.length, 5);
  assert.equal(r.maxEnd, '2027/01/01');
  const r2 = scanPriorByLineUserId(dir, '澎湖民宿藍海天晴', 'U9x2');
  assert.equal(r2.files.length, 0);
  const r3 = scanPriorByLineUserId(dir, '澎湖民宿藍海天晴', '');
  assert.equal(r3.files.length, 0);
});