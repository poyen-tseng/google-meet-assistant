# Saves the OpenBot webhook signing secret from the CLIPBOARD (no typing/pasting into a prompt),
# then sends one signed self-test to the bridge. The secret is never printed.
# Usage: copy the whsec_... secret in OpenBot Routines settings, then run this script.

$s = (Get-Clipboard -Raw)
if ($s) { $s = $s.Trim().Trim('"').Trim("'").Trim() }
if (-not $s) { Write-Host "剪貼簿是空的：請先在 Routines 設定複製 whsec_ 密鑰，再執行一次。" -ForegroundColor Red; exit 1 }
if ($s -match '\s') { Write-Host "剪貼簿內容含空白或換行，看起來不是密鑰（請只複製密鑰本身）。" -ForegroundColor Red; exit 1 }
if (-not $s.StartsWith("whsec_")) { Write-Host "剪貼簿內容不是 whsec_ 開頭（長度 $($s.Length)），未儲存。" -ForegroundColor Red; exit 1 }

[Environment]::SetEnvironmentVariable("OPENBOT_WEBHOOK_SECRET", $s, "User")
$env:OPENBOT_WEBHOOK_SECRET = $s
Set-Clipboard -Value " "
Write-Host "已儲存密鑰：長度 $($s.Length)，開頭 whsec_（剪貼簿已清空）" -ForegroundColor Green
Remove-Variable s

try { $h = Invoke-RestMethod http://127.0.0.1:18765/health -TimeoutSec 3 }
catch { & "$PSScriptRoot\start_bridge.ps1" | Out-Null; $h = Invoke-RestMethod http://127.0.0.1:18765/health -TimeoutSec 3 }
Write-Host "橋接器 pid=$($h.pid) webhook_secret_set=$($h.webhook_secret_set)"

$t = Invoke-RestMethod -Method Post http://127.0.0.1:18765/test-webhook -ContentType "application/json" -Body "{}" -TimeoutSec 60
if ($t.status -eq "sent") {
    Write-Host "Webhook 測試成功：HTTP $($t.http_status)（簽章格式 $($t.variant)）" -ForegroundColor Green
} else {
    Write-Host "Webhook 測試失敗：$($t.status) HTTP $($t.http_status)" -ForegroundColor Red
    $t.attempts | ForEach-Object { Write-Host "  $($_.variant): HTTP $($_.http_status) $($_.body)" }
}
