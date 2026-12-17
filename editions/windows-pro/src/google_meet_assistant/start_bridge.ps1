param(
    [switch]$Stop
)

$SharedDir = $PSScriptRoot
$PyExe = Join-Path $SharedDir ".venv\Scripts\python.exe"
$ScriptPath = Join-Path $SharedDir "meet_bridge.py"
$PidFile = Join-Path $SharedDir "meet_bridge.pid"

$userSecret = [Environment]::GetEnvironmentVariable("OPENBOT_WEBHOOK_SECRET", "User")
if ($userSecret) {
    $env:OPENBOT_WEBHOOK_SECRET = $userSecret.Trim()
} elseif ($env:OPENBOT_WEBHOOK_SECRET) {
    $env:OPENBOT_WEBHOOK_SECRET = $env:OPENBOT_WEBHOOK_SECRET.Trim()
}

$pidsToKill = New-Object System.Collections.Generic.HashSet[int]
if (Test-Path $PidFile) {
    $oldPid = (Get-Content -Raw $PidFile).Trim()
    if ($oldPid -match '^\d+$') { [void]$pidsToKill.Add([int]$oldPid) }
}
$conns = Get-NetTCPConnection -LocalAddress "127.0.0.1" -LocalPort 18765 -State Listen -ErrorAction SilentlyContinue
foreach ($c in $conns) {
    if ($c.OwningProcess -gt 0) { [void]$pidsToKill.Add([int]$c.OwningProcess) }
}
foreach ($targetPid in $pidsToKill) {
    $proc = Get-Process -Id $targetPid -ErrorAction SilentlyContinue
    if ($proc) {
        Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue
    }
}
if ($pidsToKill.Count -gt 0) { Start-Sleep -Milliseconds 400 }
Remove-Item $PidFile -Force -ErrorAction SilentlyContinue

if ($Stop) {
    Write-Output "meet_bridge stopped."
    exit 0
}

# Launch through WMI so the bridge is not a child of this shell / job object and survives
# when the calling terminal or agent command ends. The bridge reads the secret from the
# User environment (registry) on every send, so no secret is passed here.
$PyW = Join-Path $SharedDir ".venv\Scripts\pythonw.exe"
if (-not (Test-Path $PyW)) { $PyW = $PyExe }
$cmd = "`"$PyW`" -u `"$ScriptPath`""
$r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{ CommandLine = $cmd; CurrentDirectory = $SharedDir }
if ($r.ReturnValue -ne 0) { Write-Error "Win32_Process.Create failed: $($r.ReturnValue)"; exit 1 }
for ($i = 0; $i -lt 20; $i++) {
    Start-Sleep -Milliseconds 300
    if (Get-NetTCPConnection -LocalAddress "127.0.0.1" -LocalPort 18765 -State Listen -ErrorAction SilentlyContinue) { break }
}

try {
    $health = Invoke-RestMethod -Uri "http://127.0.0.1:18765/health" -TimeoutSec 3
    $health | ConvertTo-Json -Compress
} catch {
    Write-Error "meet_bridge failed health check: $_"
    exit 1
}
