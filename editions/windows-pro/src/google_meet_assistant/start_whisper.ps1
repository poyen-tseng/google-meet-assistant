param([switch]$Stop)
# Starts the live transcriber meet_whisper.py (WASAPI loopback -> ASR -> meet_bridge) detached via WMI.
# ASR backend comes from meet_config.json "asr.backend": "qwen3" (Qwen3-ASR-1.7B, .venv_qwen) or "whisper"
# (faster-whisper, .venv). With qwen3 and asr.pause_local_llm (default true), if asr.local_llm
# is configured in meet_config.json, the local LLM server is stopped first so the GPU holds one model;
# -Stop restarts it only if this script paused it.
$Dir = $PSScriptRoot
$PidFile = Join-Path $Dir "meet_whisper.pid"
$Marker = Join-Path $Dir "llm_paused.json"
$LlmLog = Join-Path $Dir "llm_pause.log"

$cfg = $null
try { $cfg = Get-Content (Join-Path $Dir "meet_config.json") -Raw -Encoding utf8 | ConvertFrom-Json } catch {}
$llmCfg = if ($cfg -and $cfg.asr -and $cfg.asr.local_llm) { $cfg.asr.local_llm } else { $null }
$LlmPy = if ($llmCfg -and $llmCfg.python) { [string]$llmCfg.python } else { "" }
$LlmMgr = if ($llmCfg -and $llmCfg.manager_script) { [string]$llmCfg.manager_script } else { "" }
$LlmWorkdir = if ($llmCfg -and $llmCfg.workdir) { [string]$llmCfg.workdir } else { $Dir }
$LlmPort = if ($llmCfg -and $llmCfg.port) { [int]$llmCfg.port } else { 8080 }

function Write-LlmLog([string]$msg) { Add-Content -Path $LlmLog -Value "[$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] $msg" -Encoding utf8 }

Get-CimInstance Win32_Process -Filter "Name like 'python%'" | Where-Object { $_.CommandLine -match 'meet_whisper\.py' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Remove-Item $PidFile -Force -ErrorAction SilentlyContinue

if ($Stop) {
    if (Test-Path $Marker) {
        if ($LlmPy -and $LlmMgr -and (Test-Path $LlmMgr)) {
            $r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{ CommandLine = "`"$LlmPy`" `"$LlmMgr`" start --no-ui"; CurrentDirectory = $LlmWorkdir }
            Write-LlmLog "restore local LLM: start --no-ui launched (rc=$($r.ReturnValue), pid=$($r.ProcessId))"
        }
        Remove-Item $Marker -Force -ErrorAction SilentlyContinue
        "meet_whisper stopped; local LLM restarting."
    } else { "meet_whisper stopped." }
    exit 0
}

$backend = "whisper"; $pauseLlm = $true
if ($cfg -and $cfg.asr) {
    if ($cfg.asr.backend) { $backend = [string]$cfg.asr.backend }
    if ($null -ne $cfg.asr.pause_local_llm) { $pauseLlm = [bool]$cfg.asr.pause_local_llm }
}
$qwenPy = Join-Path $Dir ".venv_qwen\Scripts\pythonw.exe"
if ($backend -eq "qwen3" -and -not (Test-Path $qwenPy)) { $backend = "whisper" }

if ($backend -eq "qwen3" -and $pauseLlm -and -not (Test-Path $Marker) -and $LlmPy -and $LlmMgr -and (Test-Path $LlmMgr)) {
    $listening = Get-NetTCPConnection -LocalPort $LlmPort -State Listen -ErrorAction SilentlyContinue
    if ($listening) {
        $out = & $LlmPy $LlmMgr stop 2>&1 | Out-String
        $ok = ($LASTEXITCODE -eq 0)
        Write-LlmLog "pause local LLM: stop ok=$ok $($out.Trim() -replace '\s+', ' ')"
        if ($ok) { @{ paused_at = (Get-Date).ToString("o") } | ConvertTo-Json -Compress | Set-Content $Marker -Encoding utf8 }
    }
}

if ($backend -eq "qwen3") { $py = $qwenPy } else { $py = Join-Path $Dir ".venv\Scripts\pythonw.exe" }
$r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{ CommandLine = "`"$py`" -u `"$Dir\meet_whisper.py`" --backend $backend"; CurrentDirectory = $Dir }
if ($r.ReturnValue -ne 0) { Write-Error "Win32_Process.Create failed: $($r.ReturnValue)"; exit 1 }
$status = Join-Path $Dir "meet_whisper_status.json"
$started = Get-Date
for ($i = 0; $i -lt 100; $i++) {
    Start-Sleep -Milliseconds 500
    if ((Test-Path $status) -and ((Get-Item $status).LastWriteTime -gt $started)) {
        $s = Get-Content $status -Raw -Encoding utf8 | ConvertFrom-Json
        if ($s.model_device -and $s.device) { $s | ConvertTo-Json -Compress; exit 0 }
    }
}
Write-Error "meet_whisper did not report ready; see meet_whisper.log"; exit 1
