param(
    [switch]$Stop,
    [switch]$Status,
    [switch]$Once,
    [switch]$DryRun,
    [switch]$Ensure,
    [int]$StaleSeconds = 300
)

$SharedDir = $PSScriptRoot
$PyExe = Join-Path $SharedDir ".venv\Scripts\python.exe"
$PyW = Join-Path $SharedDir ".venv\Scripts\pythonw.exe"
if (-not (Test-Path $PyW)) { $PyW = $PyExe }
$ScriptPath = Join-Path $SharedDir "meet_watcher.py"
$PidFile = Join-Path $SharedDir "meet_watcher.pid"
$StatusFile = Join-Path $SharedDir "meet_watcher_status.json"
$ProfileDir = Join-Path $SharedDir "watcher_edge_profile"

function Get-WatcherProcs {
    @(Get-CimInstance Win32_Process -Filter "Name LIKE 'python%'" | Where-Object { $_.CommandLine -match 'meet_watcher\.py' })
}

function Get-WatcherLeafProcs($allProcs) {
    $parentIds = @($allProcs | ForEach-Object { $_.ParentProcessId })
    @($allProcs | Where-Object { $parentIds -notcontains $_.ProcessId })
}

function Stop-StaleHeadlessEdge {
    $norm = $ProfileDir.ToLowerInvariant()
    Get-CimInstance Win32_Process -Filter "Name = 'msedge.exe'" -ErrorAction SilentlyContinue | Where-Object {
        $c = ($_.CommandLine | Out-String).ToLowerInvariant()
        ($c -like "*$norm*") -and ($c -like "*--headless*")
    } | ForEach-Object {
        Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
    }
}

if ($Once) {
    & $PyExe -u $ScriptPath --once
    exit $LASTEXITCODE
}

if ($Status) {
    $all = @(Get-WatcherProcs)
    $leaves = @(Get-WatcherLeafProcs $all)
    $st = $null
    if (Test-Path $StatusFile) {
        try { $st = Get-Content -Raw -Encoding UTF8 $StatusFile | ConvertFrom-Json } catch {}
    }
    [pscustomobject]@{
        running = ($leaves.Count -gt 0)
        pids = @($leaves | ForEach-Object { $_.ProcessId })
        all_pids = @($all | ForEach-Object { $_.ProcessId })
        status = $st
    } | ConvertTo-Json -Depth 6 -Compress
    exit 0
}

if ($Ensure) {
    $all = @(Get-WatcherProcs)
    $leaves = @(Get-WatcherLeafProcs $all)
    if ($leaves.Count -eq 1 -and (Test-Path $StatusFile)) {
        try {
            $st = Get-Content -Raw -Encoding UTF8 $StatusFile | ConvertFrom-Json
            if ($st.updated_at -and ($st.pid -eq $leaves[0].ProcessId)) {
                $updated = [datetimeoffset]::Parse($st.updated_at)
                $age = ([datetimeoffset]::UtcNow - $updated).TotalSeconds
                if ($age -lt $StaleSeconds) {
                    @{ ok = $true; action = "already_healthy"; pid = $leaves[0].ProcessId; age_s = [math]::Round($age, 1); state = $st.state } | ConvertTo-Json -Compress
                    exit 0
                }
            }
        } catch {}
    }
    # Missing, duplicate, or stale heartbeat: clean up watcher + stale headless Edge, then launch cleanly
    foreach ($p in $all) {
        Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue
    }
    if ($all.Count -gt 0) { Start-Sleep -Milliseconds 400 }
    Remove-Item $PidFile -Force -ErrorAction SilentlyContinue
    Stop-StaleHeadlessEdge
} else {
    $all = @(Get-WatcherProcs)
    $pidsToKill = New-Object System.Collections.Generic.HashSet[int]
    if (Test-Path $PidFile) {
        $oldPid = (Get-Content -Raw $PidFile -ErrorAction SilentlyContinue).Trim()
        if ($oldPid -match '^\d+$') { [void]$pidsToKill.Add([int]$oldPid) }
    }
    foreach ($p in $all) {
        [void]$pidsToKill.Add([int]$p.ProcessId)
    }
    foreach ($targetPid in $pidsToKill) {
        Stop-Process -Id $targetPid -Force -ErrorAction SilentlyContinue
    }
    if ($pidsToKill.Count -gt 0) { Start-Sleep -Milliseconds 400 }
    Remove-Item $PidFile -Force -ErrorAction SilentlyContinue
    Stop-StaleHeadlessEdge
}

if ($Stop) {
    Write-Output "meet_watcher stopped."
    exit 0
}

$extra = if ($DryRun) { " --dry-run" } else { "" }
$cmd = "`"$PyW`" -u `"$ScriptPath`"$extra"
$r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{ CommandLine = $cmd; CurrentDirectory = $SharedDir }
if ($r.ReturnValue -ne 0) { Write-Error "Win32_Process.Create failed: $($r.ReturnValue)"; exit 1 }

for ($i = 0; $i -lt 25; $i++) {
    Start-Sleep -Milliseconds 300
    if (Test-Path $StatusFile) {
        try {
            $st = Get-Content -Raw -Encoding UTF8 $StatusFile | ConvertFrom-Json
            $allNow = @(Get-WatcherProcs)
            $validPids = @($allNow | Where-Object { $_.ProcessId -eq $r.ProcessId -or $_.ParentProcessId -eq $r.ProcessId } | ForEach-Object { $_.ProcessId })
            if ($st.pid -and ($validPids -contains $st.pid)) {
                @{ ok = $true; action = "started"; pid = $st.pid; status = $st } | ConvertTo-Json -Depth 6 -Compress
                exit 0
            }
        } catch {}
    }
}

Write-Output (@{ ok = $true; action = "started_waiting_status"; pid = $r.ProcessId } | ConvertTo-Json -Compress)
