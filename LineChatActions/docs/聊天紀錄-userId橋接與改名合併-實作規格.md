# 聊天紀錄 userId 橋接與改名合併 - 實作規格

## 背景與問題

聊天紀錄檔以 `帳號-日期-顯示名.json` 存放(`Line-Data/chat_history/`), 同步時用檔名中的名稱區段
回撿舊檔合併(`scanPriorHistory`)。旅客在 LINE 更名後:

1. 同步抓到新名稱 -> 比對不到舊名檔 -> 產生新檔, 舊檔留在目錄中。
2. Web UI 聊天清單出現「舊名 + 新名」兩筆, 歷史被切成兩段。

需求單連結 / 行前通知不受影響: 那條路走 Kafka userId + `line_user_map`(含 `previous_names`)。

## 關鍵探測結論(2027-01-01)

- chat.line.biz 有內部 API: `GET /api/v2/bots/{botId}/chats?folderType=ALL&limit=25&next=...`,
  每筆含 `chatId` 與 `profile.{userId, name, nickname}`; 1:1 聊天 `chatType=USER`。
- **該 `profile.userId` 與 Messaging API(Kafka) 的 userId 是兩套 ID**: 1000 間聊天室與
  `line_user_map` 的 key 交集為 0; 但名稱/暱稱可對上 map(探測命中 9 筆)。
- 聊天室 URL 形如 `https://chat.line.biz/{botId}/chat/{chatId}`, chatId 即 profile.userId。
- 結論: 爬蟲端可拿到「穩定、改名不變」的 roomId, 但需橋接表換算成 Kafka userId。

## 架構

### 1. 聊天室索引與橋接表 `src/lib/room_ids.mjs`

- `fetchRoomIndex(ctx, account)`: 在該帳號的 chat.line.biz 頁面上 fetch 聊天室 API(分頁, 上限 60x25),
  回傳 `[{chatId, name, nickname, userId, chatType}]`(只留 USER)。
- `syncBridge(roomIndex, map, account, {save, bridge})`: 以「hotel 相符 + 名稱唯一相符」建橋。
  - hotel 相符: `hotelMatches()` 帳號名稱與 map `hotelname` 相等或互相包含。
  - 名稱相符: room.name / room.nickname 精確相等(忽略大小寫/空白) map 的 `display_name` 或 `previous_names`。
  - 同一 entry 只配一室、同一室只配一 entry; 多候選跳過(寧缺勿濫)。
- 橋接檔: `Line-Data/line_user_map/mid_bridge.json`, key = webUserId:
  `{ lineUserId, hotelname, roomName, nickname, updatedAt }`。只增不刪(名稱一時模糊時保留舊橋)。
- `resolveRoomEntry(roomIndex, domName)`: DOM 列名稱 -> 索引項目(name > nickname > 包含)。
- `resolveLineUserId(bridge, webUserId)`: 橋接換算。

### 2. 同步流程掛載點

- 已讀路徑 `src/history_backup.mjs`: 帳號層抓一次索引+橋接(失敗只 log, 不阻擋同步);
  逐房解析 `webChatId` / `lineUserId`; 增量合併時额外 `scanPriorByLineUserId` 回撿「同 uid 不同名」的舊檔,
  合併寫入新名檔後**刪除舊名檔**; 非合併路徑(getChatHistory 自寫檔)則回填檔案欄位。
- 未讀路徑 `src/sync_flow.mjs`: 同上, 於 `collectUnreadRooms` 後抓索引, 合併寫入時帶欄位並刪舊檔。
- 紀錄檔新增欄位: `lineUserId`(Kafka userId, 經橋接)、`webChatId`(chat.line.biz chatId)。
  向後相容: 無欄位的舊檔照舊以名稱比對。

### 3. merge 層 `src/merge.mjs`

- `scanPriorByLineUserId(outDir, account, lineUserId)`: 掃同帳號所有檔, 以 record 內 `lineUserId` 比對,
  回傳 `{msgs, maxEnd, files}`。
- `buildRecord({..., extra})`: extra 一併 spread 進紀錄(供 lineUserId/webChatId)。

### 4. 一次性回填 `scripts/backfill_chat_user_ids.mjs`

- 用法: `node scripts/backfill_chat_user_ids.mjs [--dry-run] [帳號...]`(不給帳號=三家)。
- 流程: 逐帳號開聊天頁 -> `fetchRoomIndex` + `syncBridge` -> 逐檔:
  1. 無 `lineUserId` 者以「hotel 相符 + 名稱唯一相符」補(map 的 display/previous names)。
  2. 無 `webChatId` 者以 `resolveRoomEntry` 補。
  3. 同 `(帳號, lineUserId)` 多檔 -> `mergeMessages` 合併, 保留 endDate 最新檔寫回, 刪其餘。
- 明細報表: `Line-Data/backfill_chat_user_ids_report.json`。
- dry-run 只印報表不寫檔(橋接表仍會寫, 供下次同步直接用)。

### 5. 讀端

- `LineChatAPI/lib/chat_lib.py`: `/api/chats` summary 增加 `lineUserId` / `webChatId` 欄位。
- `LineChatActions/src/py/chat_vllm_suggest.py` `resolve_line_user_id()`: dict 紀錄檔若自带
  `lineUserId` 直接回傳(優先於名稱比對), 供 `/api/chats/{file}/demands` 等使用。

## 改名後的行為(實作後)

1. 旅客更名 -> Kafka 事件更新 `line_user_map`(display_name + previous_names)。
2. 下一次同步: 橋接表以名稱(含歷史名)把新 roomId 換算回同一 Kafka userId ->
   `scanPriorByLineUserId` 找到舊名檔 -> 合併 -> 寫新名檔 -> 刪舊名檔。
3. 結果: 只有一份完整聊天紀錄, Web UI 只顯示一筆。

## 測試

- `cd LineChatActions; node --test tests/test_room_ids.mjs`
  涵蓋: hotelMatches / resolveRoomEntry / syncBridge 唯一性 / scanPriorByLineUserId 跨名撈檔與排除。
- 回填驗證: `--dry-run` 看報表的 lineUserId/webChatId 命中數, 再實際執行。

## 已知限制

- 橋接依賴名稱相符: 旅客改名「又」與 map 無歷史名可對時, 該室暫無橋(下次同步/Kafka 事件後可補)。
- 同名不同人(同 hotel)時跳過建橋, 需人工於 `mid_bridge.json` 補筆。
- 聊天室索引 API 為 chat.line.biz 內部接口, 改版時 `fetchRoomIndex` 失敗會自動降級為純名稱比對。