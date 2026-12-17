$SharedDir = $PSScriptRoot
$ConfigFile = Join-Path $SharedDir "meet_config.json"
$ProfileDir = Join-Path $SharedDir "watcher_edge_profile"
$EdgeExe = "C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"

if (-not (Test-Path $EdgeExe)) {
    Write-Error "Microsoft Edge not found at $EdgeExe"
    exit 1
}

$cfg = Get-Content -Raw -Encoding UTF8 $ConfigFile | ConvertFrom-Json
$meetUrl = $cfg.meeting_url
$account = if ($cfg.watcher -and $cfg.watcher.auth_account) { [string]$cfg.watcher.auth_account } else { "" }
$sep = if ($meetUrl -match '\?') { '&' } else { '?' }
$targetUrl = if ($account) { "${meetUrl}${sep}authuser=${account}" } else { $meetUrl }

New-Item -ItemType Directory -Force -Path $ProfileDir | Out-Null

# Ensure background watcher isn't holding the profile lock while user logs in
& (Join-Path $SharedDir "start_watcher.ps1") -Stop | Out-Null

Write-Output "正在開啟 Microsoft Edge 專屬設定檔 ($ProfileDir)..."
Write-Output "請登入 $account 後確認可以看到 $meetUrl 的加入畫面（不必點加入），再關閉 Edge 視窗即可。"
Start-Process -FilePath $EdgeExe -ArgumentList @(
    "--user-data-dir=`"$ProfileDir`"",
    "--no-first-run",
    "--no-default-browser-check",
    "`"$targetUrl`""
)
