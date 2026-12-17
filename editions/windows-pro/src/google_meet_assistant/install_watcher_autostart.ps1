param(
    [switch]$Uninstall
)

$ErrorActionPreference = 'Stop'
$SharedDir = $PSScriptRoot
$TaskName = "GoogleMeetWatcher_Watchdog"
$StartupVbs = Join-Path ([Environment]::GetFolderPath('Startup')) "GoogleMeetWatcher.vbs"
$WatchScript = Join-Path $SharedDir "start_watcher.ps1"

if ($Uninstall) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath $StartupVbs -Force -ErrorAction SilentlyContinue
    Write-Output (@{ ok = $true; uninstalled = $true; task = $TaskName; startup_vbs = $StartupVbs } | ConvertTo-Json -Compress)
    exit 0
}

$psArgs = "--headless powershell.exe -NoProfile -ExecutionPolicy Bypass -File `"$WatchScript`" -Ensure"
$action = New-ScheduledTaskAction -Execute "conhost.exe" -Argument $psArgs
$tLogon = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$tLogon.Delay = "PT20S"
$tRepeat = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 5)
$principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Minutes 2) -MultipleInstances IgnoreNew

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger @($tLogon, $tRepeat) -Principal $principal -Settings $settings -Force | Out-Null

$vbsContent = @"
Option Explicit
Dim sh
Set sh = CreateObject("WScript.Shell")
sh.Run "powershell.exe -NoProfile -ExecutionPolicy Bypass -File ""$WatchScript"" -Ensure", 0, False
"@
Set-Content -LiteralPath $StartupVbs -Value $vbsContent -Encoding ASCII

$task = Get-ScheduledTask -TaskName $TaskName
[pscustomobject]@{
    ok = $true
    task = $task.TaskName
    task_state = "$($task.State)"
    startup_vbs = $StartupVbs
    startup_vbs_exists = (Test-Path -LiteralPath $StartupVbs)
} | ConvertTo-Json -Compress
