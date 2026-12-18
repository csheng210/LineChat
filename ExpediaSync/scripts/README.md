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
- 有連續空房 -> `mgr_insert_newbooking()` (目前只打印「串接到系統預定」)
- 無連續空房 -> `mgr_insert_overbooking()` (打印「系統已經沒有空房, 超賣, 需要人工處理」)

```powershell
# 事件檔 / stdin / 字串 三種輸入皆可
.venv\Scripts\python.exe scripts\insert_expedia_booking_to_mgr_system.py --event-file event.json
type event.json | .venv\Scripts\python.exe scripts\insert_expedia_booking_to_mgr_system.py
# --cpid 指定公司 (預設 auto); --room-match 0 關閉名稱比對
# cpid 解析: htid 對照表 (21192239->2 藍海天晴, 21192356->1 藍海風晴, 35574540->105 飛樂米,
#  可用 env MGR_HTID_CPIDS JSON 覆蓋) 優先; 未知 htid 退回 property~CPName 名稱比對 (env MGR_CPIDS)
```

範圍比對: 民宿 (property ~ CPName, 決定 cpid) 與房型 (room ~ PDName) 皆採雙向
子字串比對, 比不到時退回上一層全部。`MGR_TOKEN` 需在環境變數 (User 層級) 或 `.env`。

測試 (25  case, mock 空房查詢不打網路; 含 MGR_TOKEN 時多跑一組實際查詢):

```powershell
.venv\Scripts\python.exe -m unittest discover -s tests -v   # 在 ExpediaSync 目錄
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

## 檔案

- `epc_common.py` - 共用 session/登入/API helper
- `expedia_login.py` - 登入與狀態檢查
- `expedia_query_room_state.py` - 逐日房態查詢
- `expedia_query_booking.py` - 預訂查詢 (一家或全部民宿; GraphQL reservationSearchV2; --date-type 決定類型)
- `expedia_booking_watcher.py` - 預訂輪詢 watcher: 排程 diff -> Kafka 事件 (new_booking / cancellation; 運維事件 -> events-epc-watch-status)
- `mgr_query_room_state.py` - mgr125 空房查詢 (u-penghu 管理站, 與 EPC 獨立)
- `expedia_multi_set_room_avail.py` - 大量更新供應情況 (開關房 + 庫存數量)
- `expedia_multi_set_room_price.py` - 大量更新房價和限制 (指定星期幾設定房價)
