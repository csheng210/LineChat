# ExpediaSync scripts

EPC (Expedia Partner Central) 登入與房態查詢, 供未來包成 Web API 前的直接使用。

## 環境

- 使用上層 `ExpediaSync/.venv` (Python 3.12 + Playwright):
  ```powershell
  C:\Users\Administrator\Documents\LineChat\ExpediaSync\.venv\Scripts\Activate.ps1
  ```
- Session 機制沿用 `scripts/epc_session.py`(同目錄):
  - 優先接上 CDP (port 9222) 常駐 Chrome (可用上層 `start-epc-chrome.cmd` 啟動)。
  - 接不上時退回 `.epc-profile` 持久化 profile。
  - 登入 cookie 快照存在 `../state/epc-cookies.json`, 重啟後自動恢复。
  - 分頁重用: 每次執行沿用同一個 EPC 分頁 (不累積未關閉分頁),
    結束時只關本次新開的分頁; 持久化 fallback 模式才關整個浏览器。

## 民宿清單 (htid)

| htid     | 民宿名稱       |
|----------|----------------|
| 21192239 | 藍海天晴       |
| 21192356 | 藍海風晴       |
| 35574540 | 飛樂米星空號   |

可用 `expedia_login.py --list-properties` 隨時重新確認。

## 預訂輪詢 watcher (Kafka)

`expedia_booking_watcher.py` 每 15 分鐘輪詢各家民宿預訂 (EPC GraphQL), 與
`state/booking-watch-state.json` diff 後發 Kafka 事件:

- `events-epc-booking`: `new_booking` / `cancellation` (key=htid)
- `events-epc-watch-status`: `session_expired` / `watch_error` (運維事件)

設定在 `ExpediaSync/.env`: `KAFKA_BROKERS` / `KAFKA_TOPIC_EPC_BOOKING` /
`KAFKA_TOPIC_EPC_WATCH_STATUS` / `EPC_WATCH_HTIDS` (空=全部) / `EPC_WATCH_WINDOW_DAYS`。

手動執行:

```powershell
.venv\Scripts\python.exe scripts\expedia_booking_watcher.py --once --dry-run   # 只印事件
.venv\Scripts\python.exe scripts\expedia_booking_watcher.py --once             # 實跑
.venv\Scripts\python.exe scripts\expedia_booking_watcher.py --loop --interval 900  # 常駐備選
```

排程: Windows 工作排程器任務 `EPCBookingWatcher` (pythonw, 每 15 分鐘, log 在
`logs/epc-watch.log`)。改頻率:

```powershell
$t = (Get-ScheduledTask -TaskName "EPCBookingWatcher").Triggers[0]
$t.Repetition = (New-TimeSpan -Minutes 10)          # 改成 10 分鐘
Set-ScheduledTask -TaskName "EPCBookingWatcher" -Trigger $t
```

或工作排程器 UI: 任務庫 -> EPCBookingWatcher -> 觸動程序 -> 內容 -> 進階設定 -> 重複任務間隔。

Session 容錯: 每次成功執行自動把最新 cookie 存回 `state/epc-cookies.json` (续命);
快照失效時 `ensure_login` 自動注入恢復; 真的需要 MFA 才發 `session_expired` 事件,
人工到常駐 Chrome 登入一次即恢復自動。

## EPC 訂單接入 mgr125 (insert_expedia_booking_to_mgr_system.py)

輸入一則 `events-epc-booking` 的 `new_booking` 事件 JSON, 用 `mgr_query_room_state`
逐夜查 mgr125 空房 (checkin ~ checkout-1), 做**連續空房交集**判定:

- 每一夜的可訂房型集合取交集 — 必須有「同一間房 (PDID)」每晚都可訂, 才算有連續空房
  (例: 三天兩夜, A 房只有 2/17 空、B 房只有 2/18 空 -> 交集空 -> 超賣)
- 有連續空房 -> `mgr_insert_newbooking()` -> 整合呼叫 `mgr_demand_insert` 建同業需求單:
  代表公司=民宿, 訂位姓名=事件 guest, 連絡電話=事件 tel/phone (缺時用 `EPC{確認號}`,
  server 要求非空), 同業訂購=Expedia (備註 `[同業訂購] Expedia EPC確認號 xxx`);
  房型自動挑連續空房交集內「每晚可訂數最多」的一間, 逐夜訂房。
  `--dry-run` 只演練不建單; 建單失敗回 rc=2 (已在同一 session 自動回收)。
- 無連續空房 -> `mgr_insert_overbooking()` (打印「系統已經沒有空房, 超賣, 需要人工處理」),
  並 best-effort 發 `manual_action_required` 告警到 Kafka `events-epc-alert`
  (kind=`overbooking` / `room_type_unmatched`; `--dry-run` 不發), 由 LineChatEventHandle
  的 EpcAlertHandler 消費 -> LINE 通知管理者 + 建 mgr 待處理需求單。
  建單失敗 (rc!=0) 另發 kind=`insert_failed`。

```powershell
# 事件檔 / stdin / 字串 三種輸入皆可
.venv\Scripts\python.exe scripts\insert_expedia_booking_to_mgr_system.py --event-file event.json
type event.json | .venv\Scripts\python.exe scripts\insert_expedia_booking_to_mgr_system.py
# --cpid 指定公司 (預設 auto); --room-match 0 關閉名稱比對; --dry-run 只演練
# cpid 解析: htid 對照表 (21192239->2 藍海天晴, 21192356->1 藍海風晴, 35574540->105 飛樂米,
#  可用 env MGR_HTID_CPIDS JSON 覆蓋) 優先; 未知 htid 退回 property~CPName 名稱比對 (env MGR_CPIDS)
```

範圍比對: 民宿 (property ~ CPName, 決定 cpid) 與房型 (room ~ PDName) 皆採雙向
子字串比對; 子字串比不到時改用「房型關鍵字」對應 — EPC 名含 四人/quad ->
mgr 四人房, 含 二人/兩人/双人/double -> mgr 二人/兩人/双人房 (「Standard Double
Room」這類 EPC 通用房名即由此對應); 關鍵字也比不到 -> 轉人工處理, 不退回其他
房型誤接; 房名無關鍵字 (如 suite) 時才退回全部房型。飛樂米 (cpid=105) 一律
排除保留房 (北冰洋四人房/印度洋双人房/天空藍双人房)。多夜住宿需「同一間 PDID
每晚可訂」, 不能連續住 -> 超賣人工處理。`MGR_TOKEN` 需在環境變數 (User 層級) 或 `.env`。

測試 (46 case, mock 空房查詢不打網路; 含 MGR_TOKEN 時多跑一組實際查詢):

```powershell
.venv\Scripts\python.exe -m unittest discover -s tests -v   # 在 ExpediaSync 目錄
```


## EPC 告警 (manual_action_required -> events-epc-alert)

需要人工處理的 EPC 訂單事件會發告警到 `events-epc-alert` (`.env` 的
`KAFKA_TOPIC_EPC_ALERT`, 預設 `events-epc-alert`), 由 LineChatEventHandle 的
`EpcAlertHandler` 消費, 做兩件事:

1. **LINE 通知管理者** (LINE desktop app, `send_line_app_message.py`, 預設收件人
   `ALERT_LINE_RECIPIENT=陳建聖`)。
2. **建 mgr125 待處理需求單** (`mgr_demand_insert.py --no-rooms`, 可用
   `ALERT_PENDING_SLIP=0` 關閉): 備註含 `[同業訂購] Expedia` + `EPC確認號 xxx` +
   原因, 之後可用 `/demand/listkeyword?keyword=EPC{確認號}` 搜成工作清單。

告警來源與 kind:

| 來源 | kind | 情境 |
| --- | --- | --- |
| insert 腳本 | `overbooking` | 無連續空房 (超賣) |
| insert 腳本 | `room_type_unmatched` | EPC 房名在 mgr 比不到對應房型 |
| insert 腳本 | `insert_failed` | mgr_demand_insert 建單失敗 |
| ExpediaHandler | `insert_failed` / `delete_failed` / `script_timeout` | 接入/釋房腳本失敗或逾時 |

payload 例:

```json
{"event": "manual_action_required", "source": "insert_expedia_booking_to_mgr_system",
 "kind": "overbooking", "htid": "21192239", "property": "藍海天晴",
 "confirmation_number": "2625677105", "guest": "建聖 陳",
 "checkin": "2027-02-17", "checkout": "2027-02-19", "room": "Standard Double Room",
 "detail": ["2027-02-17: 客滿 (候選 3 種, 可訂 0 種)", "..."], "detected_at": "..."}
```

`events-epc-watch-status` (watcher 運維: `session_expired` / `watch_error`) 也由同一個
handler 消費, 只發 LINE 通知 (不建單)。查看訊息:

```powershell
# 在 LineChatEventHandle 目錄
.\.venv\Scripts\python.exe kafka_peek.py events-epc-alert 5
.\.venv\Scripts\python.exe kafka_peek.py events-epc-watch-status 5
```


## 房型清單 (roomTypeId)

### 藍海天晴 (htid=21192239)

| roomTypeId | 房型           |
|------------|----------------|
| 202326180  | 丁香陽台雙人房 |
| 202324330  | 榕樹四人房     |
| 202326173  | 海豚陽台雙人房 |
| 202324324  | 海鷗陽台雙人房 |
| 202326158  | 燈塔四人房     |
| 202326161  | 珊瑚陽台四人房 |
| 202326165  | 珍珠陽台四人房 |
| 202324327  | 雲雀陽台雙人房 |
| 202324317  | 風車陽台四人房 |

### 藍海風晴 (htid=21192356)

| roomTypeId | 房型           |
|------------|----------------|
| 202324346  | 七美海景四人房 |
| 202324350  | 吉貝四人房     |
| 202324369  | 員貝兩人房     |
| 202324368  | 望安海景兩人房 |
| 202324361  | 風櫃四人房     |
| 202324288  | 馬公海景四人房 |

### 飛樂米星空號 (htid=35574540)

| roomTypeId | 房型                                        |
|------------|---------------------------------------------|
| 218147830  | 豪華四人房, 多張床, 非吸煙房, 部分海景      |
| 218147786  | 豪華雙人房, 1 張特大雙人床, 非吸煙房, 部分海景 |

房態查詢輸出 (`state/room-state-*.json`) 的 `roomTypeId` 即对应上表。

## 用法

### 1. 登入 (帳號 summerblue.ph@gmail.com)

```powershell
cd C:\Users\Administrator\Documents\LineChat\ExpediaSync\scripts
  ..\..\.venv\Scripts\python.exe expedia_login.py
```

- 已登入 -> 直接驗證通過。
- 未登入 -> 彈出瀏覽器並預填帳號, 人工完成密碼 + 2FA, 程式自動偵測並存 cookie。
- `--check` 只檢查狀態; `--list-properties` 登入後列出可管理的民宿 htid。

### 2. 查詢房間狀況 (hotelid + 起訖日期)

```powershell
python expedia_query_room_state.py --htid 21192239 --from 2026-12-20 --to 2026-12-26
python expedia_query_room_state.py --htid 21192239 --date 2026-12-20
python expedia_query_room_state.py --htid 21192239 --from 2027-01-01 --to 2027-03-31 --json out.json

# 新預訂 (今日; --all 全部民宿)
python expedia_query_booking.py --htid 21192239
python expedia_query_booking.py --all
python expedia_query_booking.py --all --from 2026-12-01 --to 2026-12-18 --json -
```

- 主控台印出矩陣: 列=日期, 欄=房型, `O(間數)`=開房可售, `X(sellState)`=關房。
- JSON 預設存 `../state/room-state-{htid}-{起}_{訖}.json`, `--no-json` 可關閉。
- 跨月區間會自動逐月呼叫 `ratesAndAvailGetModel` API 組裝。

### 3. 大量更新供應情況 (開關房 + 庫存數量)

操作 EPC「大量更新供應情況」(bulkinventory.html) 背後的 inventories API。

輸入陣列, 每元素 `{"htid", "roomId", "qty", "state"}`:

- `roomId`: `-1` (或省略) = 該民宿全部房型
- `qty`: `-1` = 數量無須更動; `>=0` = 設為可售間數
- `state`: `-1` = 狀態無須更動; `0` = 關房; `1` = 開房
- 區間: `--from` / `--to` (含), 跨月由 API 一次處理

```powershell
# 全部房型開房 + 庫存 2 (先 dry-run 看 payload)
python expedia_multi_set_room_avail.py --from 2027-01-10 --to 2027-01-12 --dry-run --changes "[{""htid"":""21192239"",""roomId"":-1,""qty"":2,""state"":1}]"
# 實際送出 (確認提示可用 --yes 跳過)
python expedia_multi_set_room_avail.py --from 2027-01-10 --to 2027-01-12 --changes-file my.json
# 單一房型關房, 數量不動
python expedia_multi_set_room_avail.py --from 2027-01-10 --to 2027-01-12 --yes --changes "[{""htid"":""35574540"",""roomId"":218147786,""qty"":-1,""state"":0}]"
```

送出後會重讀 model API 逐日驗證 (開房狀態/庫存數量), 摘要印 ok 比例。

Python API:

```python
from expedia_multi_set_room_avail import multi_set_room_avail
multi_set_room_avail([{"htid": "21192239", "roomId": -1, "qty": 2, "state": 1}],
                     "2027-01-10", "2027-01-12", dry_run=True)
```

### 4. 大量更新房價和限制 (指定星期幾批次設定房價)

操作 EPC「大量更新房價和限制」(bulkRates.html) 背後的 rates-and-restrictions API。

輸入:

- `--htid`: 民宿 id
- `--rooms`: 房型 id 陣列 (JSON 或逗號分隔); `-1` = 全部房型
- `--from` / `--to`: 起訖日期 (含)
- `--dows`: 星期幾 1~6=一~六, 7=星期日, 逗號分隔可多選 (如 `1,6,7`)
- `--price`: 要設定的房價 (TWD), 套用到所选房型的所有房價計畫與所选星期幾

```powershell
# 全部房型, 周日/周一/周二, 每晚 1588 TWD (先 dry-run)
python expedia_multi_set_room_price.py --htid 35574540 --rooms -1 --from 2027-01-10 --to 2027-01-12 --dows 7,1,2 --price 1588 --dry-run
# 單一房型, 週末, 實際送出
python expedia_multi_set_room_price.py --htid 21192239 --rooms 202326180 --from 2027-02-01 --to 2027-02-28 --dows 6,7 --price 2500 --yes
```

- 所选星期幾若不在日期區間內會自動忽略 (並提示)。
- 送出後重讀 model API 逐日驗證 sellRate, 摘要印 ok 比例。

Python API:

```python
from expedia_multi_set_room_price import multi_set_room_price
multi_set_room_price("35574540", [-1], "2027-01-10", "2027-01-12", [7, 1, 2], 1588, dry_run=True)
```

### Python API (未來 Web API)

```python
from expedia_query_room_state import query_room_state
result = query_room_state("21192239", "2026-12-20", "2026-12-26")
```

回傳結構: `{"htid", "start", "end", "queried_at", "rooms": [{"roomTypeId", "roomName", "days": {date: {open, sellState, inventoryAvailable, sellRate}}}]}`

### `mgr_demand_insert.py` - mgr125 同業需求單建單 (含住房訂房)

重現 /mgr/freeroom 頁面「同業需求單」的新增流程: 建單 -> 基本資料 (代表公司/人數/備註)
-> 聯絡人 (訂位姓名/電話) -> 住房訂房 (逐夜選房, 檢查連續空房)。

用法:

```powershell
# 藍海天晴, 2027-02-17 起 2 夜, 房型 PDID=53, 訂位姓名+電話
.venv\Scripts\python.exe scripts\mgr_demand_insert.py --property 藍海天晴 `
  --date 2027-02-17 --nights 2 --pdid 53 --qty 1 `
  --name 王小明 --tel 0912345678

# 逐夜指定不同房型
.venv\Scripts\python.exe scripts\mgr_demand_insert.py --cpid 2 `
  --rooms 2027-02-17:53 2027-02-18:55:2 --name 王小明 --tel 0912345678

# 待處理需求單 (只建單+聯絡人, 不排住房; EPC 告警工作清單用)
.venv\Scripts\python.exe scripts\mgr_demand_insert.py --property 藍海天晴 `
  --name 王小明 --tel 0912345678 --no-rooms
```

- 民宿對應 cpid: 0=遊澎湖, 1=藍海風晴, 2=藍海天晴, 105=飛樂米 (亦可 `--property` 名稱)。
- 「同業訂購」欄位 = 訂房 pds 的 `OuterBuy` 編號 (來自 /demand/mainproductnew 的
  select[name=outerbuy]): Expedia=102, Booking=100, Agoda=101, 阿里巴巴=103。
  脚本依 `--source` 名稱自動查號 (OUTERBUY_BY_NAME), 也可 `--outerbuy` 直接指定;
  備註另寫 `[同業訂購] Expedia EPC確認號 xxx`。
- 逐夜連續空房檢查: 同一 PDID 每晚可訂數 >= 需求的間數, 否則中斷並自動刪單 (itemdelete)。
- 端點流程: `GET /demand/itemcreate?cpid=` -> `GET /demand/item/{dmid}` 取防偽權杖 ->
  `POST /demand/basicupdate` -> `POST /demand/contactupdate` -> `POST /demand/roombookingsub`。

注意 (實測文件):

- **同一 session 限制**: Cookie 驗證下, 只有建單那個 session 能後續管理 (更新/訂房/刪除)
  此需求單; 跨 session 會被拒「你不是需求單的管理者」。所以整條鏈必须用同一個
  `requests.Session` 一次完成。
- `itemcreate` 帶 Cookie 時回 401 但需求單**已建立**, 以轉址後的最終 URL 解析 DMID。
- 房曆資料來自 `/mgr/freeproductquery` (同 `mgr_query_room_state.py`), 一次回傳約 7 天,
  脚本會照 `Date` 逐日過濾。

## EPC 取消訂單處理 (cancel_expedia_booking_to_mgr_system.py)

輸入一則 `events-epc-booking` 的 `cancellation` 事件 JSON, 逐夜查 mgr125 空房,
以「房型當夜被佔用數 = PdCount - NowPdCount」判定取消的日期與房間狀態:

- 預定期間仍有房型被佔用 -> `mgr_cancel_booking_in_mgr_system()`
  (目前只打印「串接到系統取消處理」)
- 預定期間候選房型全部是空房 -> `mgr_cancel_already_free_in_mgr_system()`
  (目前只打印「在系統中,房間已經釋出」)

```powershell
.venv\Scripts\python.exe scripts\cancel_expedia_booking_to_mgr_system.py --event-file event.json
type event.json | .venv\Scripts\python.exe scripts\cancel_expedia_booking_to_mgr_system.py
# --cpid 指定公司 (預設 auto); --room-match 0 關閉名稱比對
```

範圍比對與 cpid 解析同 insert 版 (共用 helper)。注意 `fetch_free_rooms` 一次回傳
約 7 天資料, 兩個腳本都會照 `Date` 逐夜過濾。

## 取消訂單 -> 需求單房間釋出 (mgr_demand_delete_rooms.py)

輸入一則 `events-epc-booking` 的 `cancellation` 事件 JSON, 直接在 mgr125 系統
把對應需求單的房間釋出:

1. `/demand/listkeyword?keyword=EPC{確認號}` 搜尋需求單 (EPC 確認號寫入電話欄 `EPC{conf}`,
   故可用電話關鍵字搜尋; 確認號已驗證在 Expedia 端唯一)
2. 命中多張 -> 中止 (exit 3); 查無 -> exit 4
3. 進入需求單住宿列, 選出入住夜 (checkin ~ checkout-1) 且民宿相符的房間列
4. 先在需求單備註追加 `[取消處理] 房間已釋出 (EPC#xxx)` 明細 (備註寫入失敗則中止)
5. 逐列 `POST /demand/MainProductBookingDelete {bkid, token}` 釋出房間
6. 重新載入驗證目標列已移除、保留列完好

```powershell
.venv\Scripts\python.exe scripts\mgr_demand_delete_rooms.py --event-file event.json
# --event '{json}' / stdin 亦可; --dry-run 只演練不移動
# exit code: 0 完成或無目標列; 2 部分刪除失敗; 3 多張命中中止; 4 查無/不符
```

注意: 刪除跨 session 的需求單 (`/demand/itemdelete`) 不可靠, 本腳本只刪房間列、
需求單本身**保留不刪** (故意: 單內備註即訂單從建單到取消的完整軌跡, 供追溯)。

## mgr 房間狀況 -> EPC 庫存同步 (sync_rooms_from_mgr_to_expedia.py)

防超賣雙向同步, 兩種模式:

**A) 一般民宿 (逐間開/關房)**: 逐日查 mgr125 空房, `NowPdCount <= 0` (客滿) 的房型
即在 mgr 系統已被訂走, 需在 EPC 端關房 (closed=true); 反向: mgr 有可訂空房但
EPC 目前為關房 -> 開回 (state=1, 庫存不動)。

**B) 飛樂米 (htid=35574540, 數量同步)**: EPC 只掛兩種房型 (二人房上限 3 間、四人房
上限 4 間); mgr 端 17 間各自獨立命名, 其中保留房 (北冰洋四人房/印度洋双人房/
天空藍双人房, 管理者使用不對外販售) 不納入計算。逐日算可販數量 (NowPdCount>0 且非保留):
可販 >= 上限 -> EPC 庫存設上限; 可販 < 上限 -> EPC 庫存 = 可販數 (qty 同步, 狀態不動)。

1. `mgr_query_room_state.fetch_free_rooms` 逐日查 (htid -> cpid 對照表, 單日 500 自動重試)
2. 比對 EPC 房型目錄 (ratesAndAvail 頁 roomTypeSummary): 正規化 + 繁簡/二人~双人同義替換
   + 雙向子字串; 比不到的房型列警告並跳過 (需人工), 不誤關其他房
3. 同一房型連續客滿夜合成區間, 同區間多房型合併, 用 inventories API 關房
   (`closed=true`, 數量不動; 沿用 expedia_multi_set_room_avail 的 payload/驗證邏輯)
4. 關房後重讀 inventory model 驗證 closed 狀態

```powershell
# 全部民宿, 指定區間 (含); --dry-run 只印計劃/payload; --yes 免確認; --headless 排程用
.venv\Scripts\python.exe scripts\sync_rooms_from_mgr_to_expedia.py --from 2027-02-01 --to 2027-02-28
.venv\Scripts\python.exe scripts\sync_rooms_from_mgr_to_expedia.py --htid 21192239 --from ... --to ... --dry-run
# exit code: 0 全部完成; 2 有 POST 失敗/驗證不符/房型比對不到
```

注意: 只做 mgr -> EPC 單向同步; EPC 端異動 -> mgr 反向不在範圍
(新單/取消由 watcher + insert/delete 腳本處理)。排程化 (類似 EPCBookingWatcher) 可之後再加。

## 檔案

- `epc_common.py` - 共用 session/登入/API helper
- `expedia_login.py` - 登入與狀態檢查
- `expedia_query_room_state.py` - 逐日房態查詢
- `expedia_query_booking.py` - 預訂查詢 (一家或全部民宿; GraphQL reservationSearchV2; --date-type 決定類型)
- `expedia_booking_watcher.py` - 預訂輪詢 watcher: 排程 diff -> Kafka 事件 (new_booking / cancellation; 運維事件 -> events-epc-watch-status)
- `mgr_query_room_state.py` - mgr125 空房查詢 (u-penghu 管理站, 與 EPC 獨立)
- `mgr_demand_insert.py` - mgr125 同業需求單建單 + 住房訂房 (同業訂購: Expedia)
- `insert_expedia_booking_to_mgr_system.py` - EPC 新訂單 -> 連續空房判定 -> 建需求單 (整合 mgr_demand_insert)
- `cancel_expedia_booking_to_mgr_system.py` - EPC 取消訂單 -> 佔用判定 -> 取消處理/已釋出
- `mgr_demand_delete_rooms.py` - EPC 取消訂單 -> 關鍵字搜需求單 -> 備註記錄 -> 逐夜刪除房間列
- `sync_rooms_from_mgr_to_expedia.py` - mgr 房間狀況 -> EPC 庫存同步 (一般=逐間關房; 飛樂米=數量同步, 防超賣)
- `expedia_multi_set_room_avail.py` - 大量更新供應情況 (開關房 + 庫存數量)
- `expedia_multi_set_room_price.py` - 大量更新房價和限制 (指定星期幾設定房價)
