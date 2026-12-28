# sync-rooms-mgr-to-epc.ps1 — 每日 04:00 (Windows 工作排程器 SyncRoomsMgrToEpc):
#   mgr125 房況 -> EPC 庫存同步 (三家民宿, 動態起日=今天 ~ 2027-09-30)。
#   呼叫 ExpediaSync/scripts/sync_rooms_from_mgr_to_expedia.py --yes --headless;
#   結果與 exit code 附寫 sync-rooms.log。超過結束日期後自動跳過。
#   exit 4 = 前置 gate 阻擋 (watcher 未跑/EPC->mgr 未完成/lock 互斥), 本輪跳過 + 失敗報告。
# 手動測試: powershell -NoProfile -ExecutionPolicy Bypass -File sync-rooms-mgr-to-epc.ps1
$ErrorActionPreference = 'Stop'
$Root    = Split-Path -Parent $MyInvocation.MyCommand.Path
$LogFile = Join-Path $Root 'sync-rooms.log'
$SyncDir = 'C:\Users\Administrator\Documents\LineChat\ExpediaSync'
$Py      = Join-Path $SyncDir '.venv\Scripts\python.exe'
$SyncPy  = Join-Path $SyncDir 'scripts\sync_rooms_from_mgr_to_expedia.py'
$EndDate = '2027-09-30'

function Write-Log([string]$msg) {
  $line = '[{0}] {1}' -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $msg
  Add-Content -LiteralPath $LogFile -Value $line -Encoding UTF8
  Write-Host $line
}

$today = Get-Date
$end   = [datetime]::ParseExact($EndDate, 'yyyy-MM-dd', $null)
if ($today -gt $end) {
  Write-Log "今天 $($today.ToString('yyyy-MM-dd')) 已超過結束日期 $EndDate, 跳過。"
  exit 0
}
$from = $today.ToString('yyyy-MM-dd')

Write-Log "開始同步: $from ~ $EndDate (三家)"
$env:PYTHONIOENCODING = 'utf-8'
& $Py $SyncPy --from $from --to $EndDate --yes --headless 2>&1 |
  ForEach-Object { Add-Content -LiteralPath $LogFile -Value ([string]$_) -Encoding UTF8 }
$code = $LASTEXITCODE
Write-Log "完成: exit=$code ($from ~ $EndDate)"
exit $code
