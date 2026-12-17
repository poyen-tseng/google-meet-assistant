param([string]$Name, [string[]]$Aliases)
# 改喚醒名稱與別名（會議中喊其中任何一個就會喚醒助理）。
# 用法：.\set_assistant_name.ps1 -Name 會議助理                  只改正式名稱
#       .\set_assistant_name.ps1 -Aliases 小助手,小幫手          只改別名清單（整份取代）
#       .\set_assistant_name.ps1 -Name 會議助理 -Aliases 小助手,小幫手
$Dir = $PSScriptRoot
if (-not $Name -and $null -eq $Aliases) { Write-Host "請給 -Name 或 -Aliases。" -ForegroundColor Red; exit 1 }
$cfg = @{}; if (Test-Path "$Dir\meet_config.json") { (Get-Content "$Dir\meet_config.json" -Raw -Encoding utf8 | ConvertFrom-Json).PSObject.Properties | % { $cfg[$_.Name] = $_.Value } }
if ($Name) {
    $n = $Name.Trim(); if ($n.Length -gt 20) { Write-Host "名稱最多 20 字。" -ForegroundColor Red; exit 1 }
    $cfg["assistant_name"] = $n
}
if ($null -ne $Aliases) {
    $list = @($Aliases | % { $_ -split '[,，、]' } | % { $_.Trim() } | ? { $_ } | Select-Object -Unique)
    $cfg["assistant_aliases"] = $list
}
[IO.File]::WriteAllText("$Dir\meet_config.json", ($cfg | ConvertTo-Json -Compress), (New-Object Text.UTF8Encoding $false))
Write-Host "正式名稱：$($cfg['assistant_name'])；別名：$((@($cfg['assistant_aliases']) -join '、'))" -ForegroundColor Green
try { $h = Invoke-RestMethod http://127.0.0.1:18765/health -TimeoutSec 3; Write-Host "橋接器已讀到：$(@($h.assistant_names) -join '、')" } catch { Write-Host "（橋接器目前未啟動，下次啟動會自動套用）" }