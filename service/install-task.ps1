# Registers the irrigation bridge as a Windows scheduled task. Run once, as Administrator:
#
#   Right-click PowerShell > Run as administrator, then:
#   powershell -ExecutionPolicy Bypass -File C:\irrigation\service\install-task.ps1
#
# One task, "Irrigation Bridge", running as SYSTEM (like the Mosquitto task), so it runs
# whether or not anyone is logged in. Two triggers:
#   * at start-up;
#   * every 10 minutes - if the bridge has died, this starts it again. While it is
#     running the extra starts are ignored (MultipleInstances IgnoreNew), so this costs
#     nothing when all is well.
#
# Settings that matter (learned the hard way on the Outback Monitor, 20/08/2026):
#   * AllowStartIfOnBatteries / DontStopIfGoingOnBatteries: this PC reports a battery,
#     and Windows' defaults would silently refuse to start the task, or kill it.
#   * ExecutionTimeLimit 0: the default would kill the bridge after 3 days.
#
# Stopping the task kills the bridge without its tidy shutdown; anything watering
# still stops by itself because every start sends its run time to the controller.
#
# To undo: service\uninstall-task.ps1

$ErrorActionPreference = "Stop"
$TaskName = "Irrigation Bridge"
$Root = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $Root "venv\Scripts\python.exe"

if (-not ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
        [Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Host "Please run this as Administrator (right-click PowerShell > Run as administrator)." -ForegroundColor Red
    exit 1
}
if (-not (Test-Path $Python)) { Write-Host "Can't find $Python" -ForegroundColor Red; exit 1 }

# Refuse to install with a settings file the bridge would reject. Run from the project
# folder: an Admin PowerShell starts in C:\WINDOWS\system32, where Python can't find it.
Push-Location $Root
try { & $Python -m bridge --check; $ok = ($LASTEXITCODE -eq 0) } finally { Pop-Location }
if (-not $ok) { Write-Host "config.toml check failed - fix that first." -ForegroundColor Red; exit 1 }

$action = New-ScheduledTaskAction -Execute $Python -Argument "-m bridge" -WorkingDirectory $Root
$atStartup = New-ScheduledTaskTrigger -AtStartup
$every10 = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) `
    -RepetitionInterval (New-TimeSpan -Minutes 10)
$principal = New-ScheduledTaskPrincipal -UserId "SYSTEM" -LogonType ServiceAccount -RunLevel Highest
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -MultipleInstances IgnoreNew -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Seconds 0) `
    -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger @($atStartup, $every10) `
    -Principal $principal -Settings $settings `
    -Description "Roseberry irrigation bridge (C:\irrigation). Logs: C:\irrigation\logs\bridge.log" `
    -Force | Out-Null

Start-ScheduledTask -TaskName $TaskName
Start-Sleep -Seconds 5
$info = Get-ScheduledTask -TaskName $TaskName
Write-Host ""
Write-Host "Registered and started '$TaskName' (state: $($info.State))." -ForegroundColor Green
Write-Host "It starts with the PC, and is restarted within 10 minutes if it ever stops."
Write-Host "Log file: $Root\logs\bridge.log"
