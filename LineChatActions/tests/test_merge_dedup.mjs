// merge.mjs 去重測試(補零/漂移/近時窗)+ dedup_reply_records 清理規則。
// 執行: node --test tests/test_merge_dedup.mjs
import test from 'node:test';
import assert from 'node:assert/strict';
import { mergeMessages, msgKey } from '../src/merge.mjs';
import { dedupRecord, pickVictim } from '../scripts/dedup_reply_records.mjs';

const mk = (o) => ({ date: '2027/01/01', sender: '澎湖民宿藍海天晴', type: 'text', ...o });

test('msgKey 時間正規化: 9:56 與 09:56 相同', () => {
  assert.equal(msgKey(mk({ time: '9:56', content: 'A' })),
    msgKey(mk({ time: '09:56', content: 'A' })));
});

test('mergeMessages: 同分鐘補零差去重', () => {
  const merged = mergeMessages([mk({ time: '9:55', content: 'AI回覆' })],
    [mk({ time: '09:55', content: 'AI回覆' })]);
  assert.equal(merged.length, 1);
});

test('mergeMessages: 標記近時窗(<=3分)去重, 兩個方向都收斂', () => {
  const dom = mk({ time: '9:55', content: 'AI回覆', read: false });
  const rec = mk({ time: '09:56', content: 'AI回覆', src: 'reply_record' });
  assert.equal(mergeMessages([dom], [rec]).length, 1);
  assert.equal(mergeMessages([rec], [dom]).length, 1);
});

test('mergeMessages: web_manual 標記同樣觸發近時窗', () => {
  const dom = mk({ time: '9:55', content: '手動回覆', read: false });
  const rec = mk({ time: '09:56', content: '手動回覆', src: 'web_manual' });
  assert.equal(mergeMessages([dom], [rec]).length, 1);
  assert.equal(mergeMessages([rec], [dom]).length, 1);
});

test('mergeMessages: 無標記且超時窗 -> 保留', () => {
  const a = mk({ time: '9:50', sender: '客人', content: '相同' });
  const b = mk({ time: '9:52', sender: '客人', content: '相同' });
  assert.equal(mergeMessages([a], [b]).length, 2);
  // 標記側與所有既有訊息都差 >3 分鐘 -> 不觸發近時窗。
  const c = mk({ time: '9:59', sender: '客人', content: '相同', src: 'reply_record' });
  assert.equal(mergeMessages([a, b], [c]).length, 3);
});

test('dedupRecord: src標記 / 缺read / 補零 三規則各清一筆', () => {
  const rec = { account: '澎湖民宿藍海天晴', totalMessages: 0, messages: [
    mk({ time: '9:55', content: 'A', read: false }),
    mk({ time: '09:56', content: 'A', src: 'reply_record' }),
    mk({ time: '9:55', content: 'B', read: false }),
    mk({ time: '09:56', content: 'B' }),
    mk({ time: '9:55', content: 'C', read: false }),
    mk({ time: '09:56', content: 'C', read: false }),
  ] };
  const n = dedupRecord(rec);
  assert.equal(n, 3);
  assert.deepEqual(rec.messages.map((m) => m.content), ['A', 'B', 'C']);
  assert.deepEqual(rec.messages.map((m) => m.time), ['9:55', '9:55', '9:55']);
  assert.equal(rec.totalMessages, 3);
});

test('dedupRecord: 判無聊則(無標記/read同/補零同)保留', () => {
  const rec = { account: '澎湖民宿藍海天晴', messages: [
    mk({ time: '9:55', content: 'D' }),
    mk({ time: '9:56', content: 'D' }),
  ] };
  assert.equal(dedupRecord(rec), 0);
  assert.equal(rec.messages.length, 2);
});

test('pickVictim: src 標記優先於 read/補零', () => {
  assert.equal(pickVictim(mk({ src: 'reply_record' }), mk({ read: false })), 'a');
  assert.equal(pickVictim(mk({ read: false }), mk({ src: 'reply_record' })), 'b');
  assert.equal(pickVictim(mk({ src: 'web_manual' }), mk({ read: false })), 'a');
});
