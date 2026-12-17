<#
  將會議結束後的 會議筆記.md 與 會議筆記.docx（或鎖檔時間戳備援檔）同步改名為：
    YYYY-MM-DD_會議筆記_人名1、人名2.md / .docx
  若排除後無有效人名，則改名為：
    YYYY-MM-DD_會議筆記.md / .docx
  若同日資料夾中已有同名檔案（同日多場會議），自動加上 _2、_3 ... 避免覆寫。

  用法：
    pwsh -NoProfile -ExecutionPolicy Bypass -File rename_meeting_notes.ps1 -Folder "<日期資料夾>" -Names "王小明、黃小華"
    pwsh -NoProfile -ExecutionPolicy Bypass -File rename_meeting_notes.ps1 -Folder "<日期資料夾>" -Names "王小明","黃小華"
    pwsh -NoProfile -ExecutionPolicy Bypass -File rename_meeting_notes.ps1 -Folder "<日期資料夾>"  # 無報告人時
#>
param(
    [Parameter(Mandatory = $true)]
    [string]$Folder,
    [string[]]$Names = @(),
    [string]$Date = "",
    [string[]]$Exclude = @(),
    [switch]$DryRun
)

$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8

$out = [ordered]@{
    ok              = $false
    folder          = $Folder
    date            = $null
    names           = @()
    md              = $null
    docx            = $null
    md_name         = $null
    docx_name       = $null
    renamed         = $false
    already_renamed = $false
    dry_run         = [bool]$DryRun
    error           = $null
}

function Done {
    $out | ConvertTo-Json -Compress
    exit 0
}

$Folder = $Folder.Trim().TrimEnd('\', '"')
$out.folder = $Folder

if (-not (Test-Path -LiteralPath $Folder -PathType Container)) {
    $out.error = "找不到筆記資料夾：$Folder"
    Done
}

# 1. 決定日期（優先 -Date，其次資料夾名稱 YYYY-MM-DD，最後今天日期）
if ($Date -and ($Date -match '^\d{4}-\d{2}-\d{2}$')) {
    $useDate = $Date
} else {
    $leaf = Split-Path -Path $Folder -Leaf
    if ($leaf -match '^\d{4}-\d{2}-\d{2}$') {
        $useDate = $leaf
    } else {
        $useDate = Get-Date -Format 'yyyy-MM-dd'
    }
}
$out.date = $useDate

# 2. 載入排除名單（meet_config.json notes_naming.exclude_names + 參數 -Exclude + 系統雜訊標籤）
$excludeSet = [System.Collections.Generic.HashSet[string]]::new([System.StringComparer]::OrdinalIgnoreCase)
foreach ($x in @(
    '未辨識發言者', '未知發言者', '會議發言者', '參與者',
    '系統', '未知', 'unknown', 'speaker', 'participant', 'anonymous',
    '小助手', '小幫手', '小助理', '小帮手'
)) {
    $null = $excludeSet.Add($x)
}

$cfgPath = Join-Path $PSScriptRoot 'meet_config.json'
if (Test-Path -LiteralPath $cfgPath) {
    try {
        $cfg = Get-Content -LiteralPath $cfgPath -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($cfg.assistant_name) { $null = $excludeSet.Add([string]$cfg.assistant_name) }
        if ($cfg.assistant_aliases) {
            foreach ($al in $cfg.assistant_aliases) {
                if ($al) { $null = $excludeSet.Add(([string]$al).Trim()) }
            }
        }
        if ($cfg.notes_naming -and $cfg.notes_naming.exclude_names) {
            foreach ($ex in $cfg.notes_naming.exclude_names) {
                if ($ex) { $null = $excludeSet.Add(([string]$ex).Trim()) }
            }
        }
    } catch {
        # Ignore config parse error and continue with built-in defaults
    }
}
foreach ($ex in $Exclude) {
    if ($ex) { $null = $excludeSet.Add($ex.Trim()) }
}

# 3. 清理與去重人名
$invalidChars = [System.IO.Path]::GetInvalidFileNameChars()
$cleanNames = [System.Collections.Generic.List[string]]::new()
$seen = [System.Collections.Generic.HashSet[string]]::new([System.StringComparer]::OrdinalIgnoreCase)

foreach ($rawItem in $Names) {
    if ([string]::IsNullOrWhiteSpace($rawItem)) { continue }
    $parts = $rawItem -split '[、,，;；|/\r\n]+'
    foreach ($p in $parts) {
        $n = $p.Trim()
        # 移除括號身分後綴，例如 (簡報)、（簡報）、(你)、(會議主辦人)、(Presentation)
        $n = $n -replace '[\s]*[\(（][^\)）]*(?:簡報|简报|簡報中|你|您|主辦人|主持人|Presentation|Presenting|You|Host)[^\)）]*[\)）]\s*$', ''
        $n = $n.Trim()
        if (-not $n) { continue }
        # 移除 Windows 檔名非法字元
        foreach ($ch in $invalidChars) {
            $n = $n.Replace([string]$ch, '')
        }
        $n = ($n -replace '\s+', ' ').Trim(' ', '.', '_')
        if (-not $n) { continue }
        if ($excludeSet.Contains($n)) { continue }
        if ($seen.Add($n)) {
            $cleanNames.Add($n)
        }
    }
}

$out.names = @($cleanNames)

# 4. 組合目標基本檔名（方案 2：YYYY-MM-DD_會議筆記_人名1、人名2）
$prefix = "${useDate}_會議筆記"
if ($cleanNames.Count -gt 0) {
    $namesPart = $cleanNames -join '、'
    $baseName = "${prefix}_${namesPart}"
} else {
    $baseName = $prefix
}

# Windows 路徑長度防呆（保留空間給副檔名與同日序號 _99.docx）
$maxPathLen = 240
$budget = $maxPathLen - $Folder.Length - 1 - 10  # '\' + '_99.docx' + margin
if ($budget -lt ($prefix.Length + 4)) { $budget = $prefix.Length + 4 }
if ($baseName.Length -gt $budget -and $cleanNames.Count -gt 0) {
    $kept = [System.Collections.Generic.List[string]]::new()
    $suffix = "等$($cleanNames.Count)人"
    foreach ($nm in $cleanNames) {
        $candidate = "${prefix}_" + ((@($kept) + $nm) -join '、') + $suffix
        if ($candidate.Length -le $budget) {
            $kept.Add($nm)
        } else {
            break
        }
    }
    if ($kept.Count -gt 0) {
        $baseName = "${prefix}_" + ($kept -join '、') + $suffix
    } else {
        $baseName = $prefix
    }
}

# 5. 定位待改名的來源檔（會議筆記.md 與最新 會議筆記*.docx）
$srcMdPath = Join-Path $Folder '會議筆記.md'
$srcMd = if (Test-Path -LiteralPath $srcMdPath -PathType Leaf) { Get-Item -LiteralPath $srcMdPath } else { $null }

$srcDocx = Get-ChildItem -LiteralPath $Folder -File -Filter '會議筆記*.docx' -ErrorAction SilentlyContinue |
    Where-Object { $_.Name -match '^會議筆記(?:_\d{6})?\.docx$' } |
    Sort-Object LastWriteTime -Descending |
    Select-Object -First 1

if (-not $srcMd -and -not $srcDocx) {
    # 冪等檢查：是否已經改名為目標檔名
    $existingMd = Join-Path $Folder "${baseName}.md"
    $existingDocx = Get-ChildItem -LiteralPath $Folder -File -Filter "${baseName}*.docx" -ErrorAction SilentlyContinue |
        Where-Object { $_.Name -match "^$([regex]::Escape($baseName))(?:_\d{6})?\.docx$" } |
        Sort-Object LastWriteTime -Descending |
        Select-Object -First 1
    if ((Test-Path -LiteralPath $existingMd -PathType Leaf) -or $existingDocx) {
        $out.ok = $true
        $out.already_renamed = $true
        if (Test-Path -LiteralPath $existingMd -PathType Leaf) {
            $out.md = $existingMd
            $out.md_name = Split-Path $existingMd -Leaf
        }
        if ($existingDocx) {
            $out.docx = $existingDocx.FullName
            $out.docx_name = $existingDocx.Name
        }
        Done
    }
    $out.error = "資料夾中找不到待改名的 會議筆記.md 或 會議筆記.docx：$Folder"
    Done
}

# 6. 同日防撞名（若有同名檔案已存在，自動加 _2、_3 ...，確保 .md 與 .docx 同名）
$finalBase = $baseName
$seq = 2
while (
    (Test-Path -LiteralPath (Join-Path $Folder "${finalBase}.md")) -or
    (Test-Path -LiteralPath (Join-Path $Folder "${finalBase}.docx"))
) {
    $finalBase = "${baseName}_${seq}"
    $seq++
    if ($seq -gt 99) {
        $out.error = "同日撞名序號超過上限：$baseName"
        Done
    }
}

$targetMdPath = if ($srcMd) { Join-Path $Folder "${finalBase}.md" } else { $null }
$targetDocxPath = if ($srcDocx) { Join-Path $Folder "${finalBase}.docx" } else { $null }

# 7. 執行改名（若 DryRun 則僅回報預計結果）
try {
    if (-not $DryRun) {
        if ($srcMd) {
            Move-Item -LiteralPath $srcMd.FullName -Destination $targetMdPath
        }
        if ($srcDocx) {
            try {
                Move-Item -LiteralPath $srcDocx.FullName -Destination $targetDocxPath
            } catch {
                # 若 .docx 正被他人開啟無法移動，改用複製以保留新檔名供 LINE 傳送
                Copy-Item -LiteralPath $srcDocx.FullName -Destination $targetDocxPath -Force
            }
        }
    }
} catch {
    $out.error = "改名失敗：$($_.Exception.Message)"
    Done
}

$out.ok = $true
$out.renamed = $true
if ($targetMdPath) {
    $out.md = $targetMdPath
    $out.md_name = Split-Path $targetMdPath -Leaf
}
if ($targetDocxPath) {
    $out.docx = $targetDocxPath
    $out.docx_name = Split-Path $targetDocxPath -Leaf
}
Done
