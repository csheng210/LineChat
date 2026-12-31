# build.ps1 - LineChatWebNet 一鍵建置: ClientApp (React/vite) -> wwwroot -> dotnet publish
#   用法: .\build.ps1 [-Configuration Release]
#   產物: src\LineChatWebNet.Web\wwwroot (dev/debug 用) + publish\ (部署用)
param(
    [string]$Configuration = 'Release'
)
$ErrorActionPreference = 'Stop'

$root = $PSScriptRoot
$web = Join-Path $root 'src\LineChatWebNet.Web'
$clientApp = Join-Path $web 'ClientApp'
$dist = Join-Path $clientApp 'dist'
$wwwroot = Join-Path $web 'wwwroot'
$publishDir = Join-Path $root 'publish'
$dotnet = 'C:\Program Files\dotnet\dotnet.exe'

# 1/3 React build
Write-Host '== 1/3 ClientApp npm run build =='
Push-Location $clientApp
try {
    if (-not (Test-Path (Join-Path $clientApp 'node_modules'))) {
        Write-Host '-- node_modules 不存在, 先 npm ci --'
        npm ci
        if ($LASTEXITCODE -ne 0) { throw "npm ci failed ($LASTEXITCODE)" }
    }
    npm run build
    if ($LASTEXITCODE -ne 0) { throw "npm run build failed ($LASTEXITCODE)" }
} finally {
    Pop-Location
}

# 2/3 dist -> wwwroot (清掉舊產物, 保留 .gitkeep)
Write-Host '== 2/3 dist -> wwwroot =='
if (-not (Test-Path $dist)) { throw "dist 不存在: $dist" }
Get-ChildItem -LiteralPath $wwwroot -Force | Where-Object { $_.Name -ne '.gitkeep' } | Remove-Item -Recurse -Force
Get-ChildItem -LiteralPath $dist -Force | Copy-Item -Destination $wwwroot -Recurse -Force

# 3/3 dotnet publish
Write-Host "== 3/3 dotnet publish ($Configuration) =="
& $dotnet publish $web -c $Configuration -o $publishDir
if ($LASTEXITCODE -ne 0) { throw "dotnet publish failed ($LASTEXITCODE)" }

Write-Host 'Done.'
Write-Host "  wwwroot: $wwwroot"
Write-Host "  publish: $publishDir"

# 4/4 publish\wwwroot 與 dist 同步 (清掉 publish 目錄殘留的舊 bundle, 避免快取舊 index.html 載到舊 JS)
$pubWwwroot = Join-Path $publishDir 'wwwroot'
if (Test-Path $pubWwwroot) {
  Get-ChildItem -LiteralPath $pubWwwroot -Force | Where-Object { $_.Name -ne '.gitkeep' } | Remove-Item -Recurse -Force
}
Get-ChildItem -LiteralPath $wwwroot -Force | Copy-Item -Destination $pubWwwroot -Recurse -Force
Write-Host '== 4/4 publish wwwroot synced =='
