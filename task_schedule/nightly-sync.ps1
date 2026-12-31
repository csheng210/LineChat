# nightly-sync.ps1 — 每日凌晨 02:00(Windows 工作排程器)經 Kafka 路徑觸發「同步聊天紀錄」(回看 2 天)
# 流程: LineChatAPI POST /api/sync/trigger -> Kafka events-line-sync -> LineChatEventHandle
#       -> LineChatActions /sync -> 完成後發布 events-line-synced;
#       本腳本輪詢 GET /api/sync/latest 等新同步完成, 結果附寫到 nightly-sync.log。
# 手動測試: powershell -NoProfile -ExecutionPolicy Bypass -File nightly-sync.ps1 [-DryRun]
param(
  [switch]$DryRun
)
$ErrorActionPreference = 'Stop'
$Root    = Split-Path -Parent $MyInvocation.MyCommand.Path
$LogFile = Join-Path $Root 'nightly-sync.log'
$ApiBase = 'http://127.0.0.1:8201'   # LineChatAPI
# 回看天數: 讀 Line-Data/settings.json nightlyDays (1~30), 讀不到或超出範圍用預設 2
$Days = 2
$SettingsFile = Join-Path (Split-Path -Parent $Root) 'Line-Data\settings.json'
try {
  $sj = Get-Content -LiteralPath $SettingsFile -Raw -Encoding UTF8 | ConvertFrom-Json
  $sd = [int]$sj.nightlyDays
  if ($sd -ge 1 -and $sd -le 30) { $Days = $sd }
} catch { }
$ReadyWaitMin = 10    # LineChatAPI 没起來時, 等就緒的最長分鐘數
$SyncPollMin  = 45    # 等同步完成的最長分鐘數(後端 30min 逾時 + 佇列/接單寬裕)

function Write-Log([string]$msg) {
  $line = '[{0}] {1}' -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $msg
  Add-Content -LiteralPath $LogFile -Value $line -Encoding UTF8
  Write-Host $line
}

function Invoke-Api([string]$method, [string]$path, [string]$body) {
  $cargs = @('-s', '-m', '30', '-X', $method, ($ApiBase + $path), '-w', '\n%{http_code}')
  # body 走暫存檔(--data-binary @file): 避開 PS 5.1 傳含雙引號引數給 curl.exe 時被吃掉引號的問題
  $tmp = $null
  if ($body) {
    $tmp = [System.IO.Path]::GetTempFileName()
    [System.IO.File]::WriteAllText($tmp, $body)
    $cargs += @('-H', 'Content-Type: application/json', '--data-binary', "@$tmp")
  }
  $out = & curl.exe @cargs
  if ($tmp) { Remove-Item -LiteralPath $tmp -Force -ErrorAction SilentlyContinue }
  if (-not $out -or $out.Count -lt 1) { return @{ code = 0; text = '' } }
  $code = 0
  [void][int]::TryParse([string]$out[-1], [ref]$code)
  $text = ''
  if ($out.Count -ge 2) { $text = ($out[0..($out.Count - 2)] -join "`n") }
  return @{ code = $code; text = $text }
}

Write-Log ("=== 夜間同步開始 (Kafka 路徑, days=$Days dryRun=$($DryRun.IsPresent)) ===")

if ($DryRun) {
  Write-Log "DryRun: 會 POST $ApiBase/api/sync/trigger {days:$Days, includeUnread:true, source:NightlySync}"
  Write-Log '=== 夜間同步結束 ==='
  exit 0
}

# 1) 等 LineChatAPI 就緒
$ready = $false
$deadline = (Get-Date).AddMinutes($ReadyWaitMin)
while ((Get-Date) -lt $deadline) {
  $r = Invoke-Api 'GET' '/api/sync/latest' $null
  if ($r.code -eq 200) { $ready = $true; break }
  Write-Log '  LineChatAPI 未就緒, 20 秒後重試...'
  Start-Sleep -Seconds 20
}
if (-not $ready) { Write-Log 'LineChatAPI 未就緒(等待逾時), 本輪放棄'; exit 1 }

# 2) 發布觸發訊息到 Kafka events-line-sync
$bodyObj = @{ days = $Days; includeUnread = $true; onlyUnread = $false; autoWindow = $false; source = 'NightlySync' }
$body = $bodyObj | ConvertTo-Json -Compress
$triggerMs = [DateTimeOffset]::Now.ToUnixTimeMilliseconds()
$t = Invoke-Api 'POST' '/api/sync/trigger' $body
$ok = $false
$tj = $null
try { $tj = $t.text | ConvertFrom-Json; $ok = [bool]$tj.ok } catch { $ok = $false }
if ($t.code -ne 200 -or -not $ok) {
  Write-Log "觸發發布失败 HTTP $($t.code): $($t.text)"
  exit 1
}
$offsetInfo = ''
if ($tj) { $offsetInfo = " (partition=$($tj.partition) offset=$($tj.offset))" }
Write-Log "觸發訊息已發布$offsetInfo, 等待同步完成..."

# 3) 輪詢 /api/sync/latest, 等新 events-line-synced(startedAtMs 不早於觸發前 10 分鐘)
$floorMs = $triggerMs - 10 * 60 * 1000
$finished = $false
$deadline = (Get-Date).AddMinutes($SyncPollMin)
while ((Get-Date) -lt $deadline) {
  Start-Sleep -Seconds 20
  $s = Invoke-Api 'GET' '/api/sync/latest' $null
  if ($s.code -ne 200) { continue }
  try { $st = $s.text | ConvertFrom-Json } catch { continue }
  if (-not $st.found) { continue }
  $m = $st.message
  if ($m -and $m.startedAtMs -and $m.startedAtMs -ge $floorMs) {
    $finished = $true
    if ($m.ok) {
      $sum = ''
      if ($m.summary) { $sum = ' summary: ' + ($m.summary | ConvertTo-Json -Compress -Depth 5) }
      Write-Log ("同步完成($([math]::Round($m.durationMs / 1000))s)$sum")
    } else {
      Write-Log "同步結束(有錯誤): $($m | ConvertTo-Json -Compress -Depth 5)"
    }
    break
  }
}
if (-not $finished) { Write-Log "等待 ${SyncPollMin} 分鐘後同步仍未完成, 稍後用 GET /api/sync/latest 或 LineChatActions /sync/status 確認" }
Write-Log '=== 夜間同步結束 ==='