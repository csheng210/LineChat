# EPC 報告與通知歸檔 實作規格

- 版本: 1.0 (2026-12-29)
- 相關檔案: `ExpediaSync/scripts/sync_rooms_from_mgr_to_expedia.py`、`LineChatEventHandle/handlers/expedia_handler.py`
- 前置: `docs/EPC-管線-lock-互斥與前置gate-實作規格.md`

## 1. 報告只列 diff (sync_rooms_from_mgr_to_expedia.py)

報告 (sync_report) 只列「實際與 EPC 現值有異動」的項目, 不再逐日重列已套用的動作。

Phase 2 每個 htid 套用前先讀 EPC 現值 (`_read_current`, 共用一份):

| 模式 | diff 規則 | 純函式 |
| --- | --- | --- |
| 關房 | 只列「EPC 目前為開」的日期; 整段都已關 -> 跳過 POST + 不列報告。同 diff 日期的房一組一起 POST (冪等) | `close_diff_dates(cur, rid, dates)` |
| 飛樂米庫存 | 逐日比對 `EPC 現值 != 目標`; 相同 -> 跳過; 報告只列變化的**連續子區間** | `qty_diff_dates(cur, rid, qty, dates)` |
| 開房 | 原有 filter (EPC 目前為關房才列), 改用共用 cur | — |

保守原則: EPC 無資料 (`cur.get(...) is None`) 的日期一律列入 diff (寧可重送也不漏關;
POST 後驗證機制會抓出「無資料」異常)。

報告格式變化:
- 無異動的民宿**整段省略** (原本列「(無動作)」)
- 尾端摘要: `{N} 家民宿: {M} 家有異動` + `合計: 同步 X 項, 異常 Y 項`
- 跳過項統計: `rep["_noop"]` -> `(另 N 項與 EPC 現值相同, 未列入)`
- `sync-rooms.log` 的 Phase 1 逐日明細維持現狀 (除錯用), 只有報告精簡

## 2. 每日報告存檔

- 目錄: `ExpediaSync/reports/sync-rooms/` (gitignore: `reports/`)
- 檔名: `YYYY-MM-DD_HHMMSS_mmm.txt` (存檔時刻, mmm=毫秒)
- 內容: 頭部 (範圍 / 結果 / 同步+異常項數 / 錯誤原因) + 報告全文
- 寫入點: `publish_report()` 開頭 `_archive_report_file()` — 正常報告、失敗報告、
  **gate 阻擋報告**都存 (只要有一輪報告就留檔)
- 跳過: `--dry-run` 與 `--no-report` (與 Kafka 发布同條件)
- best-effort: 存檔失敗只印訊息, 不影響 exit code
- 保留: 不自動清理 (純文字, 量小)

## 3. 訂單通知存檔 (expedia_handler.py)

Watcher 引發、EventHandle 發出的訂單通知 (新訂單/訂單取消) 同步存本機:

- 目錄: `ExpediaSync/reports/epc-booking/`
- 檔名: `YYYYMMDD_HHMMSS_mmm_{確認編號}_{insert|delete}.txt` (確認編號缺值用 `x`)
- 內容: `booking_notify_text` 全文 + `--- event ---` + 事件 JSON
- 寫入點: `_notify_success()` 先 `_archive_notification()` **再**判斷通知通道 —
  歸檔與通道 (Telegram/Gmail/LINE) 獨立, 通道沒設定也會存
- best-effort: 存檔失敗只印訊息, 不影響主流程
- 範圍: 只存成功通知; 失敗告警走 `manual_action_required` (LINE + 待處理單), 不重複存;
  sync_report 由 sync 腳本自己存 (第 2 節), EventHandle 端不重複

## 4. 目錄總覽

```
ExpediaSync/
  state/            # gitignored: lock / watcher 狀態 / ack
  reports/          # gitignored (本檔新增)
    sync-rooms/     # 每輪同步報告 (含 gate 阻擋)
    epc-booking/    # 每筆 EPC 訂單通知
  logs/             # gitignored: epc-watch.log 等
```

## 5. 測試

- `test_sync_rooms_from_mgr_to_expedia.py` (43 支):
  - `TestDiffHelpers`: `_date_range` / `close_diff_dates` / `qty_diff_dates`
    (含「無資料保守列入」「已全關/已相同 -> 空」)
  - `TestReportText`: 無異動省略、`N 家有異動` 摘要、`_noop` 行
- `test_expedia_handler.py` (300 支套件內):
  - `TestArchiveNotification`: 存檔內容/檔名、確認編號缺值 fallback

## 6. 運維速查

```powershell
# 看最近報告存檔
Get-ChildItem ExpediaSync\reports\sync-rooms\ | Sort-Object Name -Descending | Select-Object -First 5

# 看最新一份報告內容
Get-Content (Get-ChildItem ExpediaSync\reports\sync-rooms\*.txt |
  Sort-Object Name -Descending | Select-Object -First 1).FullName

# 看訂單通知歸檔
Get-ChildItem ExpediaSync\reports\epc-booking\ | Sort-Object Name -Descending | Select-Object -First 5
```
