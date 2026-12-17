# 找出本次會議的 Word 筆記（不需要橋接器在跑），輸出一行 JSON。
# 規則：meet_config.json 的 notes_root\<會議代碼>\<今天>；今天沒有筆記就用該會議最近一天；
#       同時相容新檔名（YYYY-MM-DD_會議筆記_人名1、人名2.md/.docx）與舊檔名（會議筆記.md/.docx）；
#       若 Word 檔不存在或比對應 .md 舊，就用 _tools\MeetNotesToWord.exe 重新產生。
# 用法：powershell -NoProfile -ExecutionPolicy Bypass -File find_meeting_word.ps1
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$cfg = Get-Content (Join-Path $PSScriptRoot 'meet_config.json') -Raw -Encoding UTF8 | ConvertFrom-Json
$root = $cfg.notes_root
$code = ($cfg.meeting_url.TrimEnd('/') -split '/')[-1].Split('?')[0]
$out = [ordered]@{ ok = $false; meeting = $code; date = $null; folder = $null; md = $null; docx = $null; regenerated = $false;
                   already_sent = $false; line_group_name = $cfg.line_group_name; line_group_room = $cfg.line_group_room; error = $null }
function Done { $out | ConvertTo-Json -Compress; exit 0 }

function Get-LatestNoteMd([string]$dir) {
    if (-not (Test-Path -LiteralPath $dir -PathType Container)) { return $null }
    return Get-ChildItem -LiteralPath $dir -File -Filter '*會議筆記*.md' -ErrorAction SilentlyContinue |
        Sort-Object LastWriteTime -Descending | Select-Object -First 1
}

function Get-PairedDocx([string]$dir, [string]$stem) {
    if (-not (Test-Path -LiteralPath $dir -PathType Container)) { return $null }
    $pat = "^$([regex]::Escape($stem))(?:_\d{6})?\.docx$"
    return Get-ChildItem -LiteralPath $dir -File -Filter '*.docx' -ErrorAction SilentlyContinue |
        Where-Object { $_.Name -match $pat } |
        Sort-Object LastWriteTime -Descending | Select-Object -First 1
}

if (-not (Test-Path -LiteralPath $root)) { $out.error = "NAS 連不到：$root"; Done }
$meetDir = Join-Path $root $code
$today = Join-Path $meetDir (Get-Date -Format 'yyyy-MM-dd')
$folder = $null
$md = Get-LatestNoteMd $today
if ($md) {
    $folder = $today
} elseif (Test-Path -LiteralPath $meetDir) {
    foreach ($d in (Get-ChildItem -LiteralPath $meetDir -Directory | Where-Object { $_.Name -match '^\d{4}-\d{2}-\d{2}$' } | Sort-Object Name -Descending)) {
        $cand = Get-LatestNoteMd $d.FullName
        if ($cand) {
            $folder = $d.FullName
            $md = $cand
            break
        }
    }
}
if (-not $folder -or -not $md) { $out.error = "找不到會議 $code 的筆記資料夾"; Done }
$out.folder = $folder; $out.date = Split-Path $folder -Leaf
$out.md = $md.FullName
$stem = [System.IO.Path]::GetFileNameWithoutExtension($md.Name)

$docx = Get-PairedDocx $folder $stem
if (-not $docx -or $docx.LastWriteTime -lt $md.LastWriteTime) {
    $exe = Join-Path $root '_tools\MeetNotesToWord.exe'
    $null = & $exe $md.FullName --no-open 2>&1
    $out.regenerated = $true
    $docx = Get-PairedDocx $folder $stem
}
if (-not $docx) { $out.error = 'Word 檔產生失敗'; Done }
$out.docx = $docx.FullName
$stamp = $docx.Name + ' ' + $docx.LastWriteTime.ToString('yyyy-MM-dd HH:mm:ss')
$sent = Join-Path $folder 'line_sent.txt'
if ((Test-Path -LiteralPath $sent) -and ((Get-Content -LiteralPath $sent -Encoding UTF8) -contains $stamp)) { $out.already_sent = $true }
$out.sent_stamp = $stamp
$out.ok = $true
Done
