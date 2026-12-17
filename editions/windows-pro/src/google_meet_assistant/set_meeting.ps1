param(
    [Parameter(Mandatory=$false)][string]$Url,
    [string[]]$Urls
)
# 改 Google Meet 小助手的會議連結。
# 用法：
#   .\set_meeting.ps1 https://meet.google.com/abc-defg-hij
#   .\set_meeting.ps1 -Urls https://meet.google.com/abc-defg-hij,https://meet.google.com/klm-nopq-rst
# 也接受只給會議代碼：.\set_meeting.ps1 abc-defg-hij
$Dir = $PSScriptRoot
$rawList = @()
if ($Urls -and $Urls.Count -gt 0) { $rawList += $Urls }
if ($Url) { $rawList += ($Url -split '[,\s]+' | Where-Object { $_ }) }
if ($rawList.Count -eq 0) { Write-Host "請提供至少一個 Meet 連結或代碼" -ForegroundColor Red; exit 1 }

$normUrls = @()
foreach ($item in $rawList) {
    $u = $item.Trim()
    if ($u -match '^[a-z]{3}-[a-z]{4}-[a-z]{3}$') { $u = "https://meet.google.com/$u" }
    if ($u -notmatch '^https://meet\.google\.com/([a-z]{3}-[a-z]{4}-[a-z]{3})') { Write-Host "不是有效的 Meet 連結：$item" -ForegroundColor Red; exit 1 }
    $code = $Matches[1].ToLower()
    $u = "https://meet.google.com/$code"
    if ($normUrls -notcontains $u) { $normUrls += $u }
}

$cfg = @{}; if (Test-Path "$Dir\meet_config.json") { (Get-Content "$Dir\meet_config.json" -Raw -Encoding utf8 | ConvertFrom-Json).PSObject.Properties | % { $cfg[$_.Name] = $_.Value } }
$cfg["meeting_url"] = $normUrls[0]
$cfg["meeting_urls"] = $normUrls
$json = $cfg | ConvertTo-Json -Depth 10
[IO.File]::WriteAllText("$Dir\meet_config.json", $json + "`n", (New-Object Text.UTF8Encoding $false))
Write-Host "已設定會議監聽清單：$($normUrls -join ', ')" -ForegroundColor Green
try { $h = Invoke-RestMethod http://127.0.0.1:18765/health -TimeoutSec 3; Write-Host "橋接器已讀到：$($h.meeting_url)" } catch { Write-Host "（橋接器目前未啟動，下次啟動會自動使用新連結）" }
Write-Host "若小助手正在其他會議中，請執行「啟動 Meet 小助手」workflow 切換。"