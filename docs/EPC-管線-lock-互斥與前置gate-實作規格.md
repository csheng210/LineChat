# EPC 管線 Lock 互斥與前置 Gate 實作規格

- 版本: 1.0 (2026-12-29)
- 相關 commit: `5b898dd`
- 適用腳本: `ExpediaSync/scripts/expedia_booking_watcher.py`、`LineChatEventHandle/handlers/expedia_handler.py`、`ExpediaSync/scripts/sync_rooms_from_mgr_to_expedia.py`

## 1. 背景

EPC 資料流分三段, 跨兩個常駐程式:

```
EPCBookingWatcher (排程, 每 15 分, --once)
  │ 輪詢 EPC 預訂 -> diff 狀態檔 -> 發 Kafka events-epc-booking
  ▼
LineChatEventHandle / expedia_handler (常駐)
  │ new_booking  -> insert_expedia_booking_to_mgr_system.py (mgr125 建需求單)
  │ cancellation -> mgr_demand_delete_rooms.py (mgr125 釋出房間)
  │ 每筆處理完寫 ack 檔 (epc-booking-ack.json)
  ▼
SyncRoomsMgrToEpc (排程 SyncRoomsMgrToEpc, 每日 04:00)
  │ mgr125 房況 -> EPC 關房/開房/庫存 (常駐 Chrome CDP 9222)
```

問題案例 (2026-12-29 04:00): watcher 與 sync 腳本同時操作同一個常駐 Chrome 分頁,
sync Phase 2 進行中 watcher 導航, 觸發 `Execution context was destroyed`,
sync exit=1, 當晚 Phase 2 動作半數未套用。

目標:
1. **互斥**: watcher 與 sync 不可同時使用 EPC 瀏覽器分頁。
2. **時序**: sync 執行前, 必須確認 watcher 跑過、且 EPC->mgr 的資料同步已完成,
   否則 mgr 資料可能不完整/過期, 同步會誤開關房。

## 2. 共用檔案 (全部在 `ExpediaSync/state/`, 已 gitignore)

### 2.1 booking-watch.lock — 互斥鎖

JSON 格式:

```json
{"pid": 24356, "holder": "sync-rooms", "started_at": "2026-12-29T06:58:19+08:00"}
```

- `holder`: `epc-watcher`(watcher 輪次) 或 `sync-rooms`(同步腳本), 除錯用。
- 过期判断用檔案 **mtime**(非內容): 超過 `LOCK_STALE_MIN = 25` 分視為殘留
  (上輪崩潰), 可被接管。
- watcher 與 sync 的接管 Threshold 相同 (25 分)。

### 2.2 booking-watch-state.json — watcher 狀態檔

| 欄位 | 說明 |
| --- | --- |
| `seen` | htid -> confirmation_number -> {status, first_seen, last_seen}, diff 基準 |
| `last_run` | 最後一輪成功完成時間 (gate 新鲜度檢查用) |
| `htids` | 本轮監控的 htid 清單 |
| `last_published` | 最近一輪有發事件時記錄: `{ts, ids}`, 供 gate 檢查 ack |

只在 Kafka 全部發送成功後才寫檔 (失敗下輪重發, 不漏事件)。

### 2.3 epc-booking-ack.json — EPC->mgr 完成確認 (EventHandle 寫入)

```json
{
 "last_ack_ts": "2026-12-29T07:12:00+08:00",
 "acked": {
  "21192239:new_booking:2625677105": {"result": "ok", "ts": "...", "detail": ""},
  "21192356:cancellation:1234567890": {"result": "failed", "ts": "...", "detail": "insert rc=1"}
 }
}
```

- `result`: `ok` (mgr 寫入成功) / `failed` (腳本 rc!=0、逾時、或腳本/venv 找不到) /
  `noop` (非 new_booking/cancellation 的事件, 不涉 mgr 寫入)。
- 原子寫入 (tmp + replace), 保留最近 500 筆 (依 ts FIFO 裁剪)。
- best-effort: 寫入失敗只印 log, 不影響 EventHandle 主流程。

### 2.4 Event id 演算法 (三方必須一致)

```
{htid}:{event}:{confirmation_number}
例: 21192239:new_booking:2625677105
```

實作位置: watcher `_event_id()` / expedia_handler `booking_event_id()` /
sync gate 讀 `state.last_published.ids` 比對。

## 3. 互斥行為 (Lock)

| 參與者 | 情境 | 行為 |
| --- | --- | --- |
| Watcher | lock 存在且未過期 | **跳過本輪** (log「另一輪還在跑」), 15 分後下一輪自然補上 |
| Watcher | lock 殘留 (> 25 分) | 接管 |
| Sync | lock 被持有 | **每 30 秒重查, 最多等 10 分** (`GATE_LOCK_WAIT_MIN`); 讓出 -> 取得並執行 |
| Sync | 等滿 10 分仍被持有 | gate 阻擋 (watcher 可能卡死): 發失敗報告 + exit 4 |
| Sync | lock 殘留 (> 25 分) | 接管 |
| Sync | 執行期間 | 持有 lock 跑完 Phase 1+2, **atexit 保證釋放** (正常結束/例外/sys.exit 都釋放) |

sync 正常耗時約 2~10 分, 遠低於 25 分接管 Threshold, 一般不會被 watcher 中途接管。

04:00 典型時序:

```
04:00:01  SyncRoomsMgrToEpc 啟動 -> 嘗試取得 lock
04:00:52  watcher 輪次取得 lock (排程每 15 分)
04:00:01~ watcher 執行中, sync 每 30s 重查等待
04:02~    watcher 完成釋放 lock -> sync 取得 lock -> Phase 1/2
04:15:52  watcher 下一輪: lock 被 sync 持有 (未過期) -> 跳過
04:30:52  watcher 下一輪: 若 sync 已完成 -> 正常執行
```

## 4. 前置 Gate (sync 专用)

`sync_rooms_from_mgr_to_expedia.py` 開跑前 (Phase 1 之前) 三項檢查, 依序:

| # | 檢查 | 參數 | 失敗處理 |
| --- | --- | --- | --- |
| 1 | lock 空闲 (watcher 輪次結束) | 最多等 10 分, 30 秒重查 | 阻擋 |
| 2 | watcher 跑過且新鲜: `last_run` 距現在 <= 20 分 | `GATE_WATCHER_FRESH_MIN = 20` (watcher 每 15 分一輪) | 阻擋 |
| 3 | EPC->mgr 完成: `last_published.ids` 全部 acked 且 result 為 ok/noop | pending 每 30 秒重查, 最多等 5 分 (`GATE_ACK_WAIT_SEC = 300`); 有 **failed 立即阻擋** | 阻擋 |

Gate 阻擋時:
- 發 `sync_report` (event=`sync_report`, failed=true, error=阻擋原因) 到
  `events-epc-watch-status` -> EventHandle 通知管理者 (Telegram -> Gmail -> LINE)。
- **exit code 4**。
- 通知文字附注「人工排除後可用 --no-gate 手動補跑」。

跳過 gate 的情況: `--no-gate`(手動補跑) 或 `--dry-run`(唯讀, 不碰 EPC)。

Gate 設計原則: **mgr 資料不可信時不硬跑** — 寧可跳過一輪 (明天 04:00 自動重試,
或人工排除後 --no-gate 補跑), 也不拿不完整/過期的 mgr 房況去改 EPC 庫存。

## 5. Exit Codes

| 腳本 | code | 意義 |
| --- | --- | --- |
| sync | 0 | 全部完成 |
| sync | 1 | Phase 2 例外 / session 失效 |
| sync | 2 | MGR_TOKEN 無效 / POST 失敗 / 驗證不符 / 參數錯誤 |
| sync | 4 | **前置 gate 阻擋 (跳過本輪)** |
| watcher | 0 | ok |
| watcher | 1 | Kafka/其他失敗 (狀態檔不更新, 下輪補) |
| watcher | 2 | 參數錯誤 |
| watcher | 3 | session 過期 (需人工 MFA 重登) |

## 6. 已知邊界

1. **sync 超過 25 分**: watcher 會接管殘留 lock, 碰撞風險重現。sync 正常 2~10 分,
   可接受; 若未來 Phase 2 變重, 需同步調高 `LOCK_STALE_MIN`。
2. **ack 寫入失敗** (best-effort): gate 可能誤判 pending 而阻擋; 重跑 gate 或等
   下一輪事件覆寫 `last_published` 即恢復。
3. **EventHandle 掛掉**: 無 ack -> gate 阻擋 (設計如此, mgr 資料不完整不同步)。
4. **failed ack 未處理**: 該筆 failed 會持續阻擋 gate, 直到 (a) 新預訂輪次發布新
   事件覆寫 `last_published.ids`, 或 (b) 人工處理 mgr 問題後 `--no-gate` 補跑。
   失敗當下已有 `manual_action_required` 告警 (EpcAlertHandler -> LINE + 待處理單)。
5. **改 `expedia_handler.py` 需重啟 LineChatEventHandle** 才生效。
6. state/ 三個檔皆 gitignore, 只存在本機; 跨機部署需各自初始化。

## 7. 相關檔案與函式

| 檔案 | 關鍵函式/位置 |
| --- | --- |
| `ExpediaSync/scripts/expedia_booking_watcher.py` | `_acquire_lock` / `_release_lock` / `_event_id` / run_once 尾端寫 `last_published` |
| `LineChatEventHandle/handlers/expedia_handler.py` | `booking_event_id` / `_write_ack`; `_run_script` 各結局寫 ack; `_handle` 未知 kind 寫 noop |
| `ExpediaSync/scripts/sync_rooms_from_mgr_to_expedia.py` | `_acquire_lock` / `_release_lock` / `_load_json` / `gate_watch_fresh` / `gate_ack_done`; main 內 gate 區塊 + `gate_blocked`; 常數 `GATE_*` / `LOCK_STALE_MIN` |
| `task_schedule/sync-rooms-mgr-to-epc.ps1` | 每日 04:00 wrapper (gate 在 Python 內, wrapper 只記 log) |

排程任務 (Windows Task Scheduler):
- `EPCBookingWatcher`: 每 15 分, `pythonw.exe scripts\expedia_booking_watcher.py --once`
- `SyncRoomsMgrToEpc`: 每日 04:00, wrapper `sync-rooms-mgr-to-epc.ps1`

## 8. 測試

- `ExpediaSync/tests/test_sync_rooms_from_mgr_to_expedia.py` (35 支):
  - `TestGateWatchFresh`: 新鲜/過期/缺 last_run/格式錯誤
  - `TestGateAck`: 無 pending / missing / ok / noop / failed / 混合
  - `TestLockHelpers`: 取得+釋放 / 被持有阻擋 / 殘留接管 (temp dir, 不碰真 lock)
- `LineChatEventHandle/tests/test_expedia_handler.py`:
  - `TestBookingEventId`: id 格式
  - `TestWriteAck`: 累加不覆蓋 / 壞檔自動重建

跑法 (tests 目錄無 `__init__.py`, 單檔直接跑):

```powershell
cd ExpediaSync; .venv\Scripts\python.exe tests\test_sync_rooms_from_mgr_to_expedia.py
cd LineChatEventHandle; .venv\Scripts\python.exe -m unittest discover -s tests -p "test_*.py"
```

## 9. 運維速查

```powershell
# 看目前 lock 持有者
Get-Content ExpediaSync\state\booking-watch.lock

# 看 watcher 最近輪次與已發布事件
Get-Content ExpediaSync\state\booking-watch-state.json | ConvertFrom-Json |
  Select-Object last_run, last_published

# 看 EPC->mgr ack 狀態
Get-Content ExpediaSync\state\epc-booking-ack.json | ConvertFrom-Json

# 手動補跑 (gate 阻擋排除後)
ExpediaSync\.venv\Scripts\python.exe ExpediaSync\scripts\sync_rooms_from_mgr_to_expedia.py `
  --from 2026-12-29 --to 2027-09-30 --yes --headless --no-gate

# 看同步歷史
Get-Content task_schedule\sync-rooms.log -Tail 30
```
