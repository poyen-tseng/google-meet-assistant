param([string]$Url = "", [switch]$Stop, [int]$Port = 18767, [string]$ExtraArgs = "")
# Starts meet_edge_runner.py (real Edge window joins Meet so call audio reaches the local Whisper).
# -Stop leaves the call (POST /quit) and kills the runner and its Edge window.
$Dir = $PSScriptRoot
$PidFile = Join-Path $Dir "meet_edge_runner.pid"
$EdgeProfile = Join-Path $Dir "edge_meet_profile"

function Stop-Runner {
    try { Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:$Port/quit" -Body "{}" -ContentType "application/json" -TimeoutSec 20 | Out-Null } catch {}
    Start-Sleep -Milliseconds 800
    Get-CimInstance Win32_Process -Filter "Name like 'python%'" | Where-Object { $_.CommandLine -match 'meet_edge_runner\.py' -and $_.CommandLine -match "--port $Port" } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    $norm = $EdgeProfile.ToLowerInvariant()
    Get-CimInstance Win32_Process -Filter "Name = 'msedge.exe'" | Where-Object { ($_.CommandLine | Out-String).ToLowerInvariant() -like "*$norm*" } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    Remove-Item $PidFile -Force -ErrorAction SilentlyContinue
}

Stop-Runner
if ($Stop) { '{"ok":true,"action":"stopped"}'; exit 0 }
if (-not $Url) {
    try { $Url = (Get-Content (Join-Path $Dir "meet_config.json") -Raw -Encoding utf8 | ConvertFrom-Json).meeting_url } catch {}
}
if (-not $Url) { Write-Error "no meeting url"; exit 1 }

$py = Join-Path $Dir ".venv\Scripts\pythonw.exe"
$cmd = "`"$py`" -u `"$Dir\meet_edge_runner.py`" --url `"$Url`" --port $Port $ExtraArgs"
$r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{ CommandLine = $cmd; CurrentDirectory = $Dir }
if ($r.ReturnValue -ne 0) { Write-Error "Win32_Process.Create failed: $($r.ReturnValue)"; exit 1 }
for ($i = 0; $i -lt 40; $i++) {
    Start-Sleep -Milliseconds 500
    try {
        $h = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/health" -TimeoutSec 2
        if ($h.ok) { @{ ok = $true; action = "started"; pid = $h.pid; url = $Url } | ConvertTo-Json -Compress; exit 0 }
    } catch {}
}
Write-Error "meet_edge_runner did not answer /health; see meet_edge_runner.log"; exit 1

