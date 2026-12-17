<#
  Meet notes -> Word, one shot. Used by the "Meet 筆記 Word 輸出員" routine every 15 minutes
  and by meet_watcher.py during meetings.
  Prints exactly one status line and exits:
    NO_MEETING   bridge http://127.0.0.1:18765/health not reachable (exit 0)
    NO_NOTES     bridge up but notes file missing (exit 0)
    OK <path>    converter printed 已輸出： (exit 0)
    FAIL <why>   converter failed twice or timed out (exit 1)
  The converter runs with a hard timeout; a hung MeetNotesToWord.exe is killed (whole process tree),
  so no orphan process is left behind. Any leftover MeetNotesToWord.exe from an earlier run is also
  killed before starting.
#>
param([int]$TimeoutSec = 120, [string]$Folder)  # -Folder: manual test (folder or .md path), skips the bridge check
$ErrorActionPreference = 'Stop'

$exe = $null
$cfgPath = Join-Path $PSScriptRoot 'meet_config.json'
if (Test-Path -LiteralPath $cfgPath) {
  try {
    $cfg = Get-Content -LiteralPath $cfgPath -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($cfg.notes_root) {
      $cand = Join-Path ([string]$cfg.notes_root) '_tools\MeetNotesToWord.exe'
      if (Test-Path -LiteralPath $cand) { $exe = $cand }
    }
  } catch { }
}
if (-not $exe) { 'FAIL MeetNotesToWord.exe not found (check notes_root in meet_config.json)'; exit 1 }

if ($Folder) {
  $target = $Folder
} else {
  try { $h = Invoke-RestMethod 'http://127.0.0.1:18765/health' -TimeoutSec 5 } catch { 'NO_MEETING'; exit 0 }
  $notes = $h.notes_file
  if (-not $notes -or -not (Test-Path -LiteralPath $notes)) { 'NO_NOTES'; exit 0 }
  $target = [System.IO.Path]::GetDirectoryName($notes)
}

# Clean up converters left over from an earlier, interrupted run.
Get-Process -Name 'MeetNotesToWord' -ErrorAction SilentlyContinue | ForEach-Object {
  & taskkill.exe /PID $_.Id /T /F 2>$null | Out-Null
}

function Invoke-Converter {
  $out = Join-Path $env:TEMP ("meet2word_{0}.out" -f [guid]::NewGuid())
  $err = "$out.err"
  try {
    $p = Start-Process -FilePath $exe -ArgumentList @("`"$target`"", '--no-open') -NoNewWindow -PassThru `
         -RedirectStandardOutput $out -RedirectStandardError $err
    if (-not $p.WaitForExit($TimeoutSec * 1000)) {
      & taskkill.exe /PID $p.Id /T /F 2>$null | Out-Null
      return @{ ok = $false; text = "timeout after ${TimeoutSec}s (process tree killed)"; outPath = $null }
    }
    $text = ((Get-Content -LiteralPath $out -Raw -ErrorAction SilentlyContinue) + (Get-Content -LiteralPath $err -Raw -ErrorAction SilentlyContinue)).Trim()
    $outPath = $null
    if ($text -match '已輸出：([^\r\n]+)') {
      $outPath = $Matches[1].Trim()
    }
    return @{ ok = ($null -ne $outPath); text = $text; outPath = $outPath }
  } catch {
    return @{ ok = $false; text = $_.Exception.Message; outPath = $null }
  } finally {
    Remove-Item -LiteralPath $out, $err -ErrorAction SilentlyContinue
  }
}

$r = Invoke-Converter
if (-not $r.ok) { Start-Sleep -Seconds 5; $r = Invoke-Converter }
if ($r.ok) { "OK $($r.outPath)"; exit 0 }
$why = ($r.text -replace '\s+', ' ')
if ($why.Length -gt 300) { $why = $why.Substring(0, 300) }
"FAIL $why | target=$target"
exit 1
