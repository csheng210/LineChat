# Start-LineChat.ps1 - 啟動 LineChat: 後端 LineChatAPI(讀, uvicorn) -> 動作後端 LineChatActions(Node/Playwright, 送訊) -> 前端 LineChatWebNet(Kestrel 正式版: 靜態檔+auth+YARP)
# 啟動設定一律以各專案目錄下的 .env 為準(端口/資料目錄等); 命令列參數僅作為 .env 缺值時的備援覆寫。
# 前端端口以 LineChatWebNet\publish\appsettings.json 的 Port 為準(-WebPort 可覆寫)。
# 用法: 於 LineChat 目錄執行  .\Start-LineChat.ps1   或直接雙擊 Start-LineChat.cmd
# 各服務各開一個獨立視窗顯示 log; 要關掉直接關那個視窗即可。
param(
  [int]$ApiPort = 0,
  [int]$ActionsPort = 0,
  [int]$WebPort = 0,
  [int]$ComfyPort = 0,
  [int]$FlyPort = 0
)
$ErrorActionPreference = 'Stop'
$root       = $PSScriptRoot
$apiDir     = Join-Path $root 'LineChatAPI'
$pubDir     = Join-Path $root 'LineChatWebNet\publish'
$webExe     = Join-Path $pubDir 'LineChatWebNet.Web.exe'
$webAppSet  = Join-Path $pubDir 'appsettings.json'
$actionsDir = Join-Path $root 'LineChatActions'
$comfyDir   = Join-Path $root 'ComfyAPI'
$flyDir     = Join-Path $root 'FlyTicket\FlyTicketAPI'
$py         = Join-Path $apiDir '.venv\Scripts\python.exe'
$comfyPy    = Join-Path $comfyDir '.venv\Scripts\python.exe'

$apiEnv     = Join-Path $apiDir     '.env'
$actionsEnv = Join-Path $actionsDir '.env'
$comfyEnv   = Join-Path $comfyDir   '.env'
$flyEnv     = Join-Path $flyDir     '.env'

# 從 .env 檔讀取某個 key 的值(忽略註解/export 前綴/前後引號); 找不到回 $null
function Get-EnvValue([string]$path, [string]$key) {
  if (-not (Test-Path $path)) { return $null }
  foreach ($line in (Get-Content $path)) {
    $t = $line.Trim()
    if (-not $t -or $t.StartsWith('#')) { continue }
    $t = $t -replace '^export\s+', ''
    $idx = $t.IndexOf('=')
    if ($idx -lt 1) { continue }
    if ($t.Substring(0, $idx).Trim() -ne $key) { continue }
    $v = $t.Substring($idx + 1).Trim()
    if ($v.Length -ge 2 -and ((($v[0] -eq '"' -and $v[-1] -eq '"')) -or (($v[0] -eq "'" -and $v[-1] -eq "'")))) {
      $v = $v.Substring(1, $v.Length - 2)
    }
    return $v
  }
  return $null
}

# 端口優先序: 命令列參數 > .env > 硬預設
function Resolve-Port([int]$paramPort, [string]$envPath, [string]$envKey, [int]$fallback) {
  if ($paramPort -gt 0) { return $paramPort }
  $v = Get-EnvValue $envPath $envKey
  if ($v -and $v -match '^\d+$') { return [int]$v }
  return $fallback
}

# 前端端口: 命令列參數 > publish\appsettings.json 的 Port > 8200
function Get-WebPortFromAppSettings([string]$path, [int]$fallback) {
  if (Test-Path $path) {
    try {
      $j = Get-Content $path -Raw | ConvertFrom-Json
      if ($j.Port -and "$($j.Port)" -match '^\d+$') { return [int]$j.Port }
    } catch { }
  }
  return $fallback
}
$webPortParam = $WebPort
if ($WebPort -le 0) { $WebPort = Get-WebPortFromAppSettings $webAppSet 8200 }

$ApiPort     = Resolve-Port $ApiPort     $apiEnv     'LINE_CHAT_API_PORT' 8201
$ActionsPort = Resolve-Port $ActionsPort $actionsEnv 'ACTIONS_PORT'       8202
$ComfyPort   = Resolve-Port $ComfyPort   $comfyEnv   'COMFYAPI_PORT'      8204
$FlyPort     = Resolve-Port $FlyPort     $flyEnv     'PORT'               8205

# 後端資料目錄: 以 LineChatAPI/.env 為準(缺值則退回 repo 根 Line-Data)
$chatDir  = Get-EnvValue $apiEnv 'LINE_CHAT_API_CHAT_DIR'
$mediaDir = Get-EnvValue $apiEnv 'LINE_CHAT_API_MEDIA_DIR'
if (-not $chatDir)  { $chatDir  = Join-Path $root 'Line-Data\chat_history' }
if (-not $mediaDir) { $mediaDir = Join-Path $root 'Line-Data\chat_media' }

Write-Host "設定來源: API=$ApiPort (LineChatAPI/.env), Actions=$ActionsPort (LineChatActions/.env), Web=$WebPort (LineChatWebNet\publish\appsettings.json), Comfy=$ComfyPort (ComfyAPI/.env), FlyTicket=$FlyPort (FlyTicketAPI/.env)" -ForegroundColor DarkGray

if (-not (Test-Path $py)) {
  Write-Host "找不到後端 venv: $py" -ForegroundColor Red
  Write-Host '請先建立: cd LineChatAPI; python -m venv .venv; .venv\Scripts\python.exe -m pip install -r requirements.txt' -ForegroundColor Yellow
  exit 1
}
if (-not (Test-Path $webExe)) {
  Write-Host "找不到前端產物: $webExe" -ForegroundColor Red
  Write-Host '請先建置: LineChatWebNet\build.ps1 (npm build -> wwwroot -> dotnet publish)' -ForegroundColor Yellow
  exit 1
}

# 用 Get-NetTCPConnection 權威檢測監聽中的 port(含 IPv4/IPv6)
function Test-Port([int]$port) {
  try {
    $l = Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction Stop
    return [bool]$l
  } catch { return $false }
}

# 前端 HTTPS 健康探測(打 /auth/me): PS7 用 -SkipCertificateCheck; 5.1 用編譯後 C# 回调跳過憑證驗證
#   (5.1 的回呼 script block 在 HTTP 執行緒池執行緒上會因無 Runspace 失敗, 故用 Add-Type delegate)
function Test-WebHealth([int]$port) {
  if ($PSVersionTable.PSVersion.Major -lt 7) {
    if (-not ('LcCertBypass' -as [type])) {
      Add-Type -TypeDefinition 'using System.Net.Security; using System.Security.Cryptography.X509Certificates; public static class LcCertBypass { public static bool Ignore(object sender, X509Certificate certificate, X509Chain chain, SslPolicyErrors sslPolicyErrors) { return true; } }'
    }
    $prevProto = [System.Net.ServicePointManager]::SecurityProtocol
    $prev = [System.Net.ServicePointManager]::ServerCertificateValidationCallback
    [System.Net.ServicePointManager]::SecurityProtocol = [System.Net.SecurityProtocolType]::Tls12
    [System.Net.ServicePointManager]::ServerCertificateValidationCallback = [Delegate]::CreateDelegate([System.Net.Security.RemoteCertificateValidationCallback], [LcCertBypass].GetMethod('Ignore'))
    try {
      $null = Invoke-RestMethod "https://127.0.0.1:$port/auth/me" -TimeoutSec 5
      return $true
    } catch { return $false }
    finally {
      [System.Net.ServicePointManager]::ServerCertificateValidationCallback = $prev
      [System.Net.ServicePointManager]::SecurityProtocol = $prevProto
    }
  } else {
    try {
      $null = Invoke-RestMethod "https://127.0.0.1:$port/auth/me" -TimeoutSec 5 -SkipCertificateCheck
      return $true
    } catch { return $false }
  }
}

# ---- 1) 後端 ----
$apiRunning = $false
if (Test-Port $ApiPort) {
  try {
    $h = Invoke-RestMethod "http://127.0.0.1:$ApiPort/api/health" -TimeoutSec 3
    if ($h.status -eq 'ok') { $apiRunning = $true }
  } catch { }
  if ($apiRunning) {
    Write-Host "後端已在執行 (port $ApiPort), 略過啟動" -ForegroundColor Yellow
  } else {
    Write-Host "後端 port $ApiPort 已被其他程式佔用, 無法啟動。請釋放該 port 或改 LineChatAPI/.env 的 LINE_CHAT_API_PORT(或用 -ApiPort 指定)。" -ForegroundColor Red
    exit 1
  }
} else {
  Write-Host "啟動後端 LineChatAPI (port $ApiPort)..." -ForegroundColor Cyan
  Start-Process powershell -WorkingDirectory $apiDir -ArgumentList @(
    '-NoExit', '-NoProfile', '-Command',
    "`$host.UI.RawUI.WindowTitle='LineChatAPI'; `$env:LINE_CHAT_API_CHAT_DIR='$chatDir'; `$env:LINE_CHAT_API_MEDIA_DIR='$mediaDir'; `$env:LINE_CHAT_API_PORT='$ApiPort'; & '$py' -m uvicorn main:app --host 127.0.0.1 --port $ApiPort --app-dir '$apiDir'"
  ) | Out-Null
}

# 等 health check 就緒(最多 45 秒)
$healthy = $false
$apiInfo = $null
$deadline = (Get-Date).AddSeconds(45)
while ((Get-Date) -lt $deadline) {
  try {
    $apiInfo = Invoke-RestMethod "http://127.0.0.1:$ApiPort/api/health" -TimeoutSec 3
    if ($apiInfo.status -eq 'ok') { $healthy = $true; break }
  } catch { Start-Sleep -Milliseconds 700 }
}
if (-not $healthy) {
  Write-Host '後端 45 秒內未就緒, 請看 LineChatAPI 視窗的錯誤訊息; 前端暫停啟動。' -ForegroundColor Red
  exit 1
}
Write-Host "後端就緒: http://127.0.0.1:$ApiPort (chat_history: $($apiInfo.chat_history_dir))" -ForegroundColor Green

# ---- 1.5) 瀏覽器動作後端 LineChatActions (Node + Playwright, port $ActionsPort) ----
$actionsFm = Join-Path $actionsDir 'node_modules\fastify'
$actionsPw = Join-Path $actionsDir 'node_modules\playwright'
if (-not (Test-Path $actionsFm) -or -not (Test-Path $actionsPw)) {
  Write-Host '未偵測到 LineChatActions 依賴(fastify/playwright), 送訊功能不會啟動。請先: cd LineChatActions; npm install' -ForegroundColor Yellow
} elseif (Test-Port $ActionsPort) {
  $aRunning = $false
  try { $ah = Invoke-RestMethod "http://127.0.0.1:$ActionsPort/health" -TimeoutSec 3; if ($ah.ok) { $aRunning = $true } } catch { }
  if ($aRunning) { Write-Host "LineChatActions 已在執行 (port $ActionsPort), 略過啟動" -ForegroundColor Yellow }
  else { Write-Host "LineChatActions port $ActionsPort 被其他程式佔用, 送訊暫不可用。" -ForegroundColor Red }
} else {
  Write-Host "啟動 LineChatActions (port $ActionsPort)..." -ForegroundColor Cyan
  Start-Process cmd -WorkingDirectory $actionsDir -ArgumentList @(
    '/k', "title LineChatActions && set ACTIONS_PORT=$ActionsPort&& npm start"
  ) | Out-Null
  $aDeadline = (Get-Date).AddSeconds(25)
  $aReady = $false
  while ((Get-Date) -lt $aDeadline) {
    try { $ah = Invoke-RestMethod "http://127.0.0.1:$ActionsPort/health" -TimeoutSec 2; if ($ah.ok) { $aReady = $true; break } }
    catch { Start-Sleep -Milliseconds 500 }
  }
  if ($aReady) { Write-Host "LineChatActions 就緒: http://127.0.0.1:$ActionsPort" -ForegroundColor Green }
  else { Write-Host "LineChatActions 25 秒內未就緒, 請看其視窗; 送訊可能暫時不可用。" -ForegroundColor Yellow }
}

# ---- 1.6) 生圖服務 ComfyAPI (FastAPI + uvicorn, port $ComfyPort) ----
#   包裝 ComfyUI 生圖腳本; 前端 /comfy/* 經 YARP proxy 轉到此服務。
if (-not (Test-Path $comfyPy)) {
  Write-Host '未偵測到 ComfyAPI venv, 生圖功能不會啟動。請先: cd ComfyAPI; python -m venv .venv; .venv\Scripts\python.exe -m pip install -r requirements.txt' -ForegroundColor Yellow
} elseif (Test-Port $ComfyPort) {
  $cRunning = $false
  try { $ch = Invoke-RestMethod "http://127.0.0.1:$ComfyPort/health" -TimeoutSec 3; if ($ch.status -eq 'ok') { $cRunning = $true } } catch { }
  if ($cRunning) { Write-Host "ComfyAPI 已在執行 (port $ComfyPort), 略過啟動" -ForegroundColor Yellow }
  else { Write-Host "ComfyAPI port $ComfyPort 被其他程式佔用, 生圖暫不可用。" -ForegroundColor Red }
} else {
  Write-Host "啟動 ComfyAPI 生圖服務 (port $ComfyPort)..." -ForegroundColor Cyan
  Start-Process powershell -WorkingDirectory $comfyDir -ArgumentList @(
    '-NoExit', '-NoProfile', '-Command',
    "`$host.UI.RawUI.WindowTitle='LineChatComfyAPI'; `$env:COMFYAPI_PORT='$ComfyPort'; & '$comfyPy' -m uvicorn app:app --host 127.0.0.1 --port $ComfyPort --app-dir '$comfyDir'"
  ) | Out-Null
  $cDeadline = (Get-Date).AddSeconds(25)
  $cReady = $false
  while ((Get-Date) -lt $cDeadline) {
    try { $ch = Invoke-RestMethod "http://127.0.0.1:$ComfyPort/health" -TimeoutSec 2; if ($ch.status -eq 'ok') { $cReady = $true; break } }
    catch { Start-Sleep -Milliseconds 500 }
  }
  if ($cReady) { Write-Host "ComfyAPI 就緒: http://127.0.0.1:$ComfyPort" -ForegroundColor Green }
  else { Write-Host "ComfyAPI 25 秒內未就緒, 請看其視窗; 生圖可能暫時不可用。" -ForegroundColor Yellow }
}

# ---- 1.7) 航班同步後端 FlyTicketAPI (Node/Express, port $FlyPort) ----
#   同步立榮/華信 澎湖航班; 前端 /flights-api 經 YARP proxy 轉到此服務。
$flyNm = Join-Path $flyDir 'node_modules\express'
if (-not (Test-Path $flyNm)) {
  Write-Host '未偵測到 FlyTicketAPI 依賴(express), 航班同步功能不會啟動。請先: cd FlyTicket\FlyTicketAPI; npm install' -ForegroundColor Yellow
} elseif (Test-Port $FlyPort) {
  $fRunning = $false
  try { $fh = Invoke-RestMethod "http://127.0.0.1:$FlyPort/health" -TimeoutSec 3; if ($fh.ok) { $fRunning = $true } } catch { }
  if ($fRunning) { Write-Host "FlyTicketAPI 已在執行 (port $FlyPort), 略過啟動" -ForegroundColor Yellow }
  else { Write-Host "FlyTicketAPI port $FlyPort 被其他程式佔用, 航班同步暫不可用。" -ForegroundColor Red }
} else {
  Write-Host "啟動 FlyTicketAPI (port $FlyPort)..." -ForegroundColor Cyan
  Start-Process cmd -WorkingDirectory $flyDir -ArgumentList @(
    '/k', "title LineChatFlyTicketAPI && set PORT=$FlyPort&& npm start"
  ) | Out-Null
  $fDeadline = (Get-Date).AddSeconds(25)
  $fReady = $false
  while ((Get-Date) -lt $fDeadline) {
    try { $fh = Invoke-RestMethod "http://127.0.0.1:$FlyPort/health" -TimeoutSec 2; if ($fh.ok) { $fReady = $true; break } }
    catch { Start-Sleep -Milliseconds 500 }
  }
  if ($fReady) { Write-Host "FlyTicketAPI 就緒: http://127.0.0.1:$FlyPort" -ForegroundColor Green }
  else { Write-Host "FlyTicketAPI 25 秒內未就緒, 請看其視窗; 航班同步可能暫時不可用。" -ForegroundColor Yellow }
}

# ---- 2) 前端 LineChatWebNet (Kestrel 正式版: 靜態檔 + auth 門禁 + YARP proxy + SPA fallback) ----
#   產物在 LineChatWebNet\publish\; port 被佔時先探測是否已是本服務(是則略過), 否則報錯。
if (Test-Port $WebPort) {
  if (Test-WebHealth $WebPort) {
    Write-Host "前端 LineChatWebNet 已在執行 (port $WebPort), 略過啟動" -ForegroundColor Yellow
  } else {
    Write-Host "前端 port $WebPort 被其他程式佔用, 無法啟動。請釋放該 port 或改 publish\appsettings.json 的 Port(或用 -WebPort 指定)。" -ForegroundColor Red
    exit 1
  }
} else {
  Write-Host "啟動前端 LineChatWebNet (port $WebPort)..." -ForegroundColor Cyan
  $exeCmd = "title LineChatWebNet && $webExe"
  if ($webPortParam -gt 0) { $exeCmd += " --Port $webPortParam" }
  Start-Process cmd -WorkingDirectory $pubDir -ArgumentList @('/k', $exeCmd) | Out-Null
}

# 等前端起來(最多 30 秒), 完成後自動開瀏覽器
$deadline = (Get-Date).AddSeconds(30)
while ((Get-Date) -lt $deadline -and -not (Test-Port $WebPort)) { Start-Sleep -Milliseconds 500 }
if (Test-Port $WebPort) {
  Write-Host "前端就緒: https://summer-blue.com:$WebPort (或 https://127.0.0.1:$WebPort)" -ForegroundColor Green
  Start-Process "https://summer-blue.com:$WebPort"
} else {
  Write-Host '前端 30 秒內未就緒, 請看 LineChatWebNet 視窗訊息。' -ForegroundColor Red
  exit 1
}

# ---- 3) Kafka 觸發器 LineChatEventHandle (Python 常駐, 無 HTTP port; 放最後啟動) ----
#   訂閱 events-line-message -> 合併 -> 呼叫 LineChatActions /sync -> 完成發 events-line-synced。
#   需 LineChatActions 已就緒(前面已啟動); 本服務無健康端點, 僅開視窗啟動, 不阻塞等待。
$syncDir = Join-Path $root 'LineChatEventHandle'
$syncPy  = Join-Path $syncDir '.venv\Scripts\python.exe'
$syncKafka = Join-Path $syncDir '.venv\Lib\site-packages\kafka'
if (-not (Test-Path $syncPy)) {
  Write-Host '未偵測到 LineChatEventHandle venv, 跳過啟動。請先: cd LineChatEventHandle; python -m venv .venv; .venv\Scripts\python.exe -m pip install -r requirements.txt' -ForegroundColor Yellow
} elseif (-not (Test-Path $syncKafka)) {
  Write-Host 'LineChatEventHandle 尚未安裝依賴(kafka-python-ng), 跳過啟動。請先: cd LineChatEventHandle; .venv\Scripts\python.exe -m pip install -r requirements.txt' -ForegroundColor Yellow
} else {
  $syncProc = Get-CimInstance Win32_Process -Filter "Name='python.exe'" -ErrorAction SilentlyContinue | Where-Object { # Start-LineChat.ps1 - 啟動 LineChat: 後端 LineChatAPI(讀, uvicorn) -> 動作後端 LineChatActions(Node/Playwright, 送訊) -> 前端 LineChatWebNet(Kestrel 正式版: 靜態檔+auth+YARP)
# 啟動設定一律以各專案目錄下的 .env 為準(端口/資料目錄等); 命令列參數僅作為 .env 缺值時的備援覆寫。
# 前端端口以 LineChatWebNet\publish\appsettings.json 的 Port 為準(-WebPort 可覆寫)。
# 用法: 於 LineChat 目錄執行  .\Start-LineChat.ps1   或直接雙擊 Start-LineChat.cmd
# 各服務各開一個獨立視窗顯示 log; 要關掉直接關那個視窗即可。
param(
  [int]$ApiPort = 0,
  [int]$ActionsPort = 0,
  [int]$WebPort = 0,
  [int]$ComfyPort = 0,
  [int]$FlyPort = 0
)
$ErrorActionPreference = 'Stop'
$root       = $PSScriptRoot
$apiDir     = Join-Path $root 'LineChatAPI'
$pubDir     = Join-Path $root 'LineChatWebNet\publish'
$webExe     = Join-Path $pubDir 'LineChatWebNet.Web.exe'
$webAppSet  = Join-Path $pubDir 'appsettings.json'
$actionsDir = Join-Path $root 'LineChatActions'
$comfyDir   = Join-Path $root 'ComfyAPI'
$flyDir     = Join-Path $root 'FlyTicket\FlyTicketAPI'
$py         = Join-Path $apiDir '.venv\Scripts\python.exe'
$comfyPy    = Join-Path $comfyDir '.venv\Scripts\python.exe'

$apiEnv     = Join-Path $apiDir     '.env'
$actionsEnv = Join-Path $actionsDir '.env'
$comfyEnv   = Join-Path $comfyDir   '.env'
$flyEnv     = Join-Path $flyDir     '.env'

# 從 .env 檔讀取某個 key 的值(忽略註解/export 前綴/前後引號); 找不到回 $null
function Get-EnvValue([string]$path, [string]$key) {
  if (-not (Test-Path $path)) { return $null }
  foreach ($line in (Get-Content $path)) {
    $t = $line.Trim()
    if (-not $t -or $t.StartsWith('#')) { continue }
    $t = $t -replace '^export\s+', ''
    $idx = $t.IndexOf('=')
    if ($idx -lt 1) { continue }
    if ($t.Substring(0, $idx).Trim() -ne $key) { continue }
    $v = $t.Substring($idx + 1).Trim()
    if ($v.Length -ge 2 -and ((($v[0] -eq '"' -and $v[-1] -eq '"')) -or (($v[0] -eq "'" -and $v[-1] -eq "'")))) {
      $v = $v.Substring(1, $v.Length - 2)
    }
    return $v
  }
  return $null
}

# 端口優先序: 命令列參數 > .env > 硬預設
function Resolve-Port([int]$paramPort, [string]$envPath, [string]$envKey, [int]$fallback) {
  if ($paramPort -gt 0) { return $paramPort }
  $v = Get-EnvValue $envPath $envKey
  if ($v -and $v -match '^\d+$') { return [int]$v }
  return $fallback
}

# 前端端口: 命令列參數 > publish\appsettings.json 的 Port > 8200
function Get-WebPortFromAppSettings([string]$path, [int]$fallback) {
  if (Test-Path $path) {
    try {
      $j = Get-Content $path -Raw | ConvertFrom-Json
      if ($j.Port -and "$($j.Port)" -match '^\d+$') { return [int]$j.Port }
    } catch { }
  }
  return $fallback
}
$webPortParam = $WebPort
if ($WebPort -le 0) { $WebPort = Get-WebPortFromAppSettings $webAppSet 8200 }

$ApiPort     = Resolve-Port $ApiPort     $apiEnv     'LINE_CHAT_API_PORT' 8201
$ActionsPort = Resolve-Port $ActionsPort $actionsEnv 'ACTIONS_PORT'       8202
$ComfyPort   = Resolve-Port $ComfyPort   $comfyEnv   'COMFYAPI_PORT'      8204
$FlyPort     = Resolve-Port $FlyPort     $flyEnv     'PORT'               8205

# 後端資料目錄: 以 LineChatAPI/.env 為準(缺值則退回 repo 根 Line-Data)
$chatDir  = Get-EnvValue $apiEnv 'LINE_CHAT_API_CHAT_DIR'
$mediaDir = Get-EnvValue $apiEnv 'LINE_CHAT_API_MEDIA_DIR'
if (-not $chatDir)  { $chatDir  = Join-Path $root 'Line-Data\chat_history' }
if (-not $mediaDir) { $mediaDir = Join-Path $root 'Line-Data\chat_media' }

Write-Host "設定來源: API=$ApiPort (LineChatAPI/.env), Actions=$ActionsPort (LineChatActions/.env), Web=$WebPort (LineChatWebNet\publish\appsettings.json), Comfy=$ComfyPort (ComfyAPI/.env), FlyTicket=$FlyPort (FlyTicketAPI/.env)" -ForegroundColor DarkGray

if (-not (Test-Path $py)) {
  Write-Host "找不到後端 venv: $py" -ForegroundColor Red
  Write-Host '請先建立: cd LineChatAPI; python -m venv .venv; .venv\Scripts\python.exe -m pip install -r requirements.txt' -ForegroundColor Yellow
  exit 1
}
if (-not (Test-Path $webExe)) {
  Write-Host "找不到前端產物: $webExe" -ForegroundColor Red
  Write-Host '請先建置: LineChatWebNet\build.ps1 (npm build -> wwwroot -> dotnet publish)' -ForegroundColor Yellow
  exit 1
}

# 用 Get-NetTCPConnection 權威檢測監聽中的 port(含 IPv4/IPv6)
function Test-Port([int]$port) {
  try {
    $l = Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction Stop
    return [bool]$l
  } catch { return $false }
}

# 前端 HTTPS 健康探測(打 /auth/me): PS7 用 -SkipCertificateCheck; 5.1 用編譯後 C# 回调跳過憑證驗證
#   (5.1 的回呼 script block 在 HTTP 執行緒池執行緒上會因無 Runspace 失敗, 故用 Add-Type delegate)
function Test-WebHealth([int]$port) {
  if ($PSVersionTable.PSVersion.Major -lt 7) {
    if (-not ('LcCertBypass' -as [type])) {
      Add-Type -TypeDefinition 'using System.Net.Security; using System.Security.Cryptography.X509Certificates; public static class LcCertBypass { public static bool Ignore(object sender, X509Certificate certificate, X509Chain chain, SslPolicyErrors sslPolicyErrors) { return true; } }'
    }
    $prevProto = [System.Net.ServicePointManager]::SecurityProtocol
    $prev = [System.Net.ServicePointManager]::ServerCertificateValidationCallback
    [System.Net.ServicePointManager]::SecurityProtocol = [System.Net.SecurityProtocolType]::Tls12
    [System.Net.ServicePointManager]::ServerCertificateValidationCallback = [Delegate]::CreateDelegate([System.Net.Security.RemoteCertificateValidationCallback], [LcCertBypass].GetMethod('Ignore'))
    try {
      $null = Invoke-RestMethod "https://127.0.0.1:$port/auth/me" -TimeoutSec 5
      return $true
    } catch { return $false }
    finally {
      [System.Net.ServicePointManager]::ServerCertificateValidationCallback = $prev
      [System.Net.ServicePointManager]::SecurityProtocol = $prevProto
    }
  } else {
    try {
      $null = Invoke-RestMethod "https://127.0.0.1:$port/auth/me" -TimeoutSec 5 -SkipCertificateCheck
      return $true
    } catch { return $false }
  }
}

# ---- 1) 後端 ----
$apiRunning = $false
if (Test-Port $ApiPort) {
  try {
    $h = Invoke-RestMethod "http://127.0.0.1:$ApiPort/api/health" -TimeoutSec 3
    if ($h.status -eq 'ok') { $apiRunning = $true }
  } catch { }
  if ($apiRunning) {
    Write-Host "後端已在執行 (port $ApiPort), 略過啟動" -ForegroundColor Yellow
  } else {
    Write-Host "後端 port $ApiPort 已被其他程式佔用, 無法啟動。請釋放該 port 或改 LineChatAPI/.env 的 LINE_CHAT_API_PORT(或用 -ApiPort 指定)。" -ForegroundColor Red
    exit 1
  }
} else {
  Write-Host "啟動後端 LineChatAPI (port $ApiPort)..." -ForegroundColor Cyan
  Start-Process powershell -WorkingDirectory $apiDir -ArgumentList @(
    '-NoExit', '-NoProfile', '-Command',
    "`$host.UI.RawUI.WindowTitle='LineChatAPI'; `$env:LINE_CHAT_API_CHAT_DIR='$chatDir'; `$env:LINE_CHAT_API_MEDIA_DIR='$mediaDir'; `$env:LINE_CHAT_API_PORT='$ApiPort'; & '$py' -m uvicorn main:app --host 127.0.0.1 --port $ApiPort --app-dir '$apiDir'"
  ) | Out-Null
}

# 等 health check 就緒(最多 45 秒)
$healthy = $false
$apiInfo = $null
$deadline = (Get-Date).AddSeconds(45)
while ((Get-Date) -lt $deadline) {
  try {
    $apiInfo = Invoke-RestMethod "http://127.0.0.1:$ApiPort/api/health" -TimeoutSec 3
    if ($apiInfo.status -eq 'ok') { $healthy = $true; break }
  } catch { Start-Sleep -Milliseconds 700 }
}
if (-not $healthy) {
  Write-Host '後端 45 秒內未就緒, 請看 LineChatAPI 視窗的錯誤訊息; 前端暫停啟動。' -ForegroundColor Red
  exit 1
}
Write-Host "後端就緒: http://127.0.0.1:$ApiPort (chat_history: $($apiInfo.chat_history_dir))" -ForegroundColor Green

# ---- 1.5) 瀏覽器動作後端 LineChatActions (Node + Playwright, port $ActionsPort) ----
$actionsFm = Join-Path $actionsDir 'node_modules\fastify'
$actionsPw = Join-Path $actionsDir 'node_modules\playwright'
if (-not (Test-Path $actionsFm) -or -not (Test-Path $actionsPw)) {
  Write-Host '未偵測到 LineChatActions 依賴(fastify/playwright), 送訊功能不會啟動。請先: cd LineChatActions; npm install' -ForegroundColor Yellow
} elseif (Test-Port $ActionsPort) {
  $aRunning = $false
  try { $ah = Invoke-RestMethod "http://127.0.0.1:$ActionsPort/health" -TimeoutSec 3; if ($ah.ok) { $aRunning = $true } } catch { }
  if ($aRunning) { Write-Host "LineChatActions 已在執行 (port $ActionsPort), 略過啟動" -ForegroundColor Yellow }
  else { Write-Host "LineChatActions port $ActionsPort 被其他程式佔用, 送訊暫不可用。" -ForegroundColor Red }
} else {
  Write-Host "啟動 LineChatActions (port $ActionsPort)..." -ForegroundColor Cyan
  Start-Process cmd -WorkingDirectory $actionsDir -ArgumentList @(
    '/k', "title LineChatActions && set ACTIONS_PORT=$ActionsPort&& npm start"
  ) | Out-Null
  $aDeadline = (Get-Date).AddSeconds(25)
  $aReady = $false
  while ((Get-Date) -lt $aDeadline) {
    try { $ah = Invoke-RestMethod "http://127.0.0.1:$ActionsPort/health" -TimeoutSec 2; if ($ah.ok) { $aReady = $true; break } }
    catch { Start-Sleep -Milliseconds 500 }
  }
  if ($aReady) { Write-Host "LineChatActions 就緒: http://127.0.0.1:$ActionsPort" -ForegroundColor Green }
  else { Write-Host "LineChatActions 25 秒內未就緒, 請看其視窗; 送訊可能暫時不可用。" -ForegroundColor Yellow }
}

# ---- 1.6) 生圖服務 ComfyAPI (FastAPI + uvicorn, port $ComfyPort) ----
#   包裝 ComfyUI 生圖腳本; 前端 /comfy/* 經 YARP proxy 轉到此服務。
if (-not (Test-Path $comfyPy)) {
  Write-Host '未偵測到 ComfyAPI venv, 生圖功能不會啟動。請先: cd ComfyAPI; python -m venv .venv; .venv\Scripts\python.exe -m pip install -r requirements.txt' -ForegroundColor Yellow
} elseif (Test-Port $ComfyPort) {
  $cRunning = $false
  try { $ch = Invoke-RestMethod "http://127.0.0.1:$ComfyPort/health" -TimeoutSec 3; if ($ch.status -eq 'ok') { $cRunning = $true } } catch { }
  if ($cRunning) { Write-Host "ComfyAPI 已在執行 (port $ComfyPort), 略過啟動" -ForegroundColor Yellow }
  else { Write-Host "ComfyAPI port $ComfyPort 被其他程式佔用, 生圖暫不可用。" -ForegroundColor Red }
} else {
  Write-Host "啟動 ComfyAPI 生圖服務 (port $ComfyPort)..." -ForegroundColor Cyan
  Start-Process powershell -WorkingDirectory $comfyDir -ArgumentList @(
    '-NoExit', '-NoProfile', '-Command',
    "`$host.UI.RawUI.WindowTitle='LineChatComfyAPI'; `$env:COMFYAPI_PORT='$ComfyPort'; & '$comfyPy' -m uvicorn app:app --host 127.0.0.1 --port $ComfyPort --app-dir '$comfyDir'"
  ) | Out-Null
  $cDeadline = (Get-Date).AddSeconds(25)
  $cReady = $false
  while ((Get-Date) -lt $cDeadline) {
    try { $ch = Invoke-RestMethod "http://127.0.0.1:$ComfyPort/health" -TimeoutSec 2; if ($ch.status -eq 'ok') { $cReady = $true; break } }
    catch { Start-Sleep -Milliseconds 500 }
  }
  if ($cReady) { Write-Host "ComfyAPI 就緒: http://127.0.0.1:$ComfyPort" -ForegroundColor Green }
  else { Write-Host "ComfyAPI 25 秒內未就緒, 請看其視窗; 生圖可能暫時不可用。" -ForegroundColor Yellow }
}

# ---- 1.7) 航班同步後端 FlyTicketAPI (Node/Express, port $FlyPort) ----
#   同步立榮/華信 澎湖航班; 前端 /flights-api 經 YARP proxy 轉到此服務。
$flyNm = Join-Path $flyDir 'node_modules\express'
if (-not (Test-Path $flyNm)) {
  Write-Host '未偵測到 FlyTicketAPI 依賴(express), 航班同步功能不會啟動。請先: cd FlyTicket\FlyTicketAPI; npm install' -ForegroundColor Yellow
} elseif (Test-Port $FlyPort) {
  $fRunning = $false
  try { $fh = Invoke-RestMethod "http://127.0.0.1:$FlyPort/health" -TimeoutSec 3; if ($fh.ok) { $fRunning = $true } } catch { }
  if ($fRunning) { Write-Host "FlyTicketAPI 已在執行 (port $FlyPort), 略過啟動" -ForegroundColor Yellow }
  else { Write-Host "FlyTicketAPI port $FlyPort 被其他程式佔用, 航班同步暫不可用。" -ForegroundColor Red }
} else {
  Write-Host "啟動 FlyTicketAPI (port $FlyPort)..." -ForegroundColor Cyan
  Start-Process cmd -WorkingDirectory $flyDir -ArgumentList @(
    '/k', "title LineChatFlyTicketAPI && set PORT=$FlyPort&& npm start"
  ) | Out-Null
  $fDeadline = (Get-Date).AddSeconds(25)
  $fReady = $false
  while ((Get-Date) -lt $fDeadline) {
    try { $fh = Invoke-RestMethod "http://127.0.0.1:$FlyPort/health" -TimeoutSec 2; if ($fh.ok) { $fReady = $true; break } }
    catch { Start-Sleep -Milliseconds 500 }
  }
  if ($fReady) { Write-Host "FlyTicketAPI 就緒: http://127.0.0.1:$FlyPort" -ForegroundColor Green }
  else { Write-Host "FlyTicketAPI 25 秒內未就緒, 請看其視窗; 航班同步可能暫時不可用。" -ForegroundColor Yellow }
}

# ---- 2) 前端 LineChatWebNet (Kestrel 正式版: 靜態檔 + auth 門禁 + YARP proxy + SPA fallback) ----
#   產物在 LineChatWebNet\publish\; port 被佔時先探測是否已是本服務(是則略過), 否則報錯。
if (Test-Port $WebPort) {
  if (Test-WebHealth $WebPort) {
    Write-Host "前端 LineChatWebNet 已在執行 (port $WebPort), 略過啟動" -ForegroundColor Yellow
  } else {
    Write-Host "前端 port $WebPort 被其他程式佔用, 無法啟動。請釋放該 port 或改 publish\appsettings.json 的 Port(或用 -WebPort 指定)。" -ForegroundColor Red
    exit 1
  }
} else {
  Write-Host "啟動前端 LineChatWebNet (port $WebPort)..." -ForegroundColor Cyan
  $exeCmd = "title LineChatWebNet && $webExe"
  if ($webPortParam -gt 0) { $exeCmd += " --Port $webPortParam" }
  Start-Process cmd -WorkingDirectory $pubDir -ArgumentList @('/k', $exeCmd) | Out-Null
}

# 等前端起來(最多 30 秒), 完成後自動開瀏覽器
$deadline = (Get-Date).AddSeconds(30)
while ((Get-Date) -lt $deadline -and -not (Test-Port $WebPort)) { Start-Sleep -Milliseconds 500 }
if (Test-Port $WebPort) {
  Write-Host "前端就緒: https://summer-blue.com:$WebPort (或 https://127.0.0.1:$WebPort)" -ForegroundColor Green
  Start-Process "https://summer-blue.com:$WebPort"
} else {
  Write-Host '前端 30 秒內未就緒, 請看 LineChatWebNet 視窗訊息。' -ForegroundColor Red
  exit 1
}

# ---- 3) Kafka 觸發器 LineChatEventHandle (Python 常駐, 無 HTTP port; 放最後啟動) ----
#   訂閱 events-line-message -> 合併 -> 呼叫 LineChatActions /sync -> 完成發 events-line-synced。
#   需 LineChatActions 已就緒(前面已啟動); 本服務無健康端點, 僅開視窗啟動, 不阻塞等待。
$syncDir = Join-Path $root 'LineChatEventHandle'
$syncPy  = Join-Path $syncDir '.venv\Scripts\python.exe'
$syncKafka = Join-Path $syncDir '.venv\Lib\site-packages\kafka'
if (-not (Test-Path $syncPy)) {
  Write-Host '未偵測到 LineChatEventHandle venv, 跳過啟動。請先: cd LineChatEventHandle; python -m venv .venv; .venv\Scripts\python.exe -m pip install -r requirements.txt' -ForegroundColor Yellow
} elseif (-not (Test-Path $syncKafka)) {
  Write-Host 'LineChatEventHandle 尚未安裝依賴(kafka-python-ng), 跳過啟動。請先: cd LineChatEventHandle; .venv\Scripts\python.exe -m pip install -r requirements.txt' -ForegroundColor Yellow
} else {
  Write-Host "啟動 LineChatEventHandle (Kafka 觸發器)..." -ForegroundColor Cyan
  Start-Process powershell -WorkingDirectory $syncDir -ArgumentList @(
    '-NoExit', '-NoProfile', '-Command',
    "`$host.UI.RawUI.WindowTitle='LineChatEventHandle'; & '$syncPy' main.py"
  ) | Out-Null
  Write-Host "LineChatEventHandle 已啟動(訂閱 events-line-message, 完成發 events-line-synced)" -ForegroundColor Green
  }
}
.CommandLine -like '*LineChatEventHandle*main.py*' }
  if ($syncProc) {
    Write-Host "LineChatEventHandle 已在執行 (PID $($syncProc.ProcessId -join ', ')), 略過啟動。" -ForegroundColor Yellow
  } else {
  Write-Host "啟動 LineChatEventHandle (Kafka 觸發器)..." -ForegroundColor Cyan
  Start-Process powershell -WorkingDirectory $syncDir -ArgumentList @(
    '-NoExit', '-NoProfile', '-Command',
    "`$host.UI.RawUI.WindowTitle='LineChatEventHandle'; & '$syncPy' main.py"
  ) | Out-Null
  Write-Host "LineChatEventHandle 已啟動(訂閱 events-line-message, 完成發 events-line-synced)" -ForegroundColor Green
}
