# AI 回覆寫入聊天紀錄 - 實作規格

版本: 2026-12-31 / 狀態: 已實作

## 背景與問題

客人訊息 -> kafka -> `MessageReceviedHandler` -> `events-line-reply-suggest` ->
`SuggestionReplyHandler` 用 reply token(或 push 補送)直接回覆客人。

AI 回覆是在「該則客人訊息觸發的同步」完成**之後**才送出, 因此不會出現在那次同步
抓回的聊天檔裡, 只能等下一次同步(客人再傳訊/夜間同步)才進 LINE WEB 的记录。
結果: LineChatWebNet 聊天紀錄上, AI 回覆遲遲看不到。

## 決策: 直接附加(不走新 topic + handler)

回覆成功的當下, `SuggestionReplyHandler` 直接把**實際送出的訊息**附加進本地聊天檔:

1. **寫入**: `POST {LINE_CHAT_API_BASE}/api/chats/{file}/append`(LineChatAPI 8201),
   與網頁店員手動回覆後寫入聊天紀錄同一條路徑(原子寫入、totalMessages/endDate 更新、
   摘要快取自動失效)。sender 不帶 -> API 預設用聊天檔的 account, 與 LINE WEB 一致。
2. **網頁刷新**: 寫入成功後發布 `events-line-synced`(既有 topic, 既有 producer),
   8201 背景 consumer 收著 -> 網頁每 5 秒輪詢 `/api/sync/latest` -> 自動重載清單與明細。
   **前端零改動**。
3. 不新增 topic、不新增 handler、不改前端。

## 記錄格式(flex 展平)

LINE WEB 对 Flex 卡片的記錄方式: 依序取文字節點與按鈕 label, 空格相連, 換行轉空格。
對照真實記錄(2026-12-31 19:59, 澎湖民宿藍海天晴-2026_12_31-陳建聖b.json):

    AI客服回覆 陳建聖b <內文…換行轉空格> 聯絡我們

`reply_record.flex_to_record_text()`: 遞迴走 flex JSON, 收 `type=text` 節點的文字 +
按鈕 `action.label`(message action 的 `action.text` 與 label 同值, 只計一次);
bubble/carousel 都支援; altText 不計。text 訊息原樣(換行轉空格)。

## 去重

下次同步從 LINE WEB 抓回同一則訊息時, `LineChatActions/src/merge.mjs` 兩層去重:

1. **全等去重**: msgKey = contentKey([date,sender,type,content,sticker_url,
   image_url,image_local]) + 時間正規化成分鐘(`timeMinutes`); `9:56` 與 `09:56`
   視為同一則(附加路徑補零、DOM 掃描不補零)。
2. **近時窗去重**: 附加進檔的訊息由 `/api/chats/{file}/append` 帶 src 標記
   (AI 回覆 `reply_record`、網頁手動傳送 `web_manual`); 內容相同且時間差
   <=3 分鐘(`REPLY_DEDUP_WINDOW_MIN`)時, 任一側有標記(src 非空)即跳過
   後來者——涵蓋附加記時與 LINE WEB 顯示漂移 +-1 分鐘的情況。

無標記的訊息(如客人連送兩則相同文字, DOM 掃回不带 src)不受近時窗影響,
只走全等去重。
標記機制前的舊檔殘留重複, 用 `LineChatActions/scripts/dedup_reply_records.mjs`
一次性清理(規則: src 標記 > read 布林差異 > 補零格式差異, 判無聊則保留)。

## 記錄範圍(實際送出才記)

| 情境 | 訊息 | 筆數 |
|---|---|---|
| 直接回覆(1~11 類, 過 debug gate) | reply token 直回的文字/Flex | 1 |
| 訂房成功(狀態3) | 訂房內容 flex 卡 + 訂金匯款純文字 | 2 |
| reply token 失效 push 補送 | 同上(實際送出的那份) | 1~2 |
| 轉人工通知客人(第 12 類/無分類) | 轉通知文字/Flex | 1 |

Flex 送出失敗降級純文字時, **記錄實際送出的純文字**(不是展平後的卡片), 確保與
LINE WEB 下次抓回的內容一致(去重)。

## 檔案解析

`reply_record.resolve_chat_file()`:
1. `sug.chat_file`(上游 resolve 出來的路徑)取 basename, 存在即用;
2. 否則扫 `CHAT_HISTORY_DIR` 的 `*-{客人}.json`, 優先用檔名含民宿名的, 再取 endDate 最新;
3. 都找不到 -> 跳過記錄(印 log), 由下次同步後盾。

## 設定(config.py)

| 鍵 | 預設 | 說明 |
|---|---|---|
| `LINE_CHAT_API_BASE` | `http://127.0.0.1:8201` | LineChatAPI 基底網址(env 同名可覆寫) |
| `AI_REPLY_RECORD` | ON | `OFF` 關閉「AI 回覆附加進聊天紀錄」 |

## Fail-soft 與後盾

- 記錄全程(flex 展平/解析/HTTP/發布)任何失敗只印 `[reply-record]` log, **永不影響
  對客人的回覆**(`_record_replies` 包 try/except)。
- 8201 掛掉/檔案找不到 -> 這則訊息等下一次同步(客人再傳訊)或夜間同步從 LINE WEB 補回。

## 程式位置

- `reply_record.py`(根目錄): 展平/解析/寫入/發布, 純函數 + HTTP, 可單測。
- `handlers/suggestion_reply_handler.py`: `_record_replies()`; `_reply_via_token` /
  `_post_push` 加 `sug` 參數, 在**實際成功點**記錄實際送出的訊息清單。
- 測試: `tests/test_reply_record.py`(展平/解析/寫入/發布)、
  `tests/test_suggestion_reply_handler.py` 的 `AiReplyRecordTests`。

## 驗證

- 單元: `.venv\Scripts\python.exe -X utf8 -m unittest discover -s tests`(339 OK)。
- 實機: 陳建聖b 傳訊 -> AI 回覆 -> 網頁聊天紀錄 5 秒內出現該則; 下一次同步後無重複。
