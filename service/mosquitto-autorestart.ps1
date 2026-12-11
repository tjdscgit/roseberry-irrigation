# Makes the existing "Mosquitto" scheduled task restart Mosquitto if it ever stops,
# the same way the bridge task does. Run once, as Administrator:
#
#   Right-click PowerShell > Run as administrator, then:
#   powershell -ExecutionPolicy Bypass -File C:\irrigation\service\mosquitto-autorestart.ps1
#
# Why: on 01/11/2026 Mosquitto stopped at about 5:26 am and stayed stopped for 12 hours,
# because the task only started it at boot. This keeps the task's own command and adds:
#   * a trigger every 10 minutes (ignored while Mosquitto is running: MultipleInstances IgnoreNew);
#   * restart on failure, no time limit, run on battery (same lessons as install-task.ps1).
# It also tells Mosquitto to write a log, so next time we can see why it stopped.

$ErrorActionPreference = "Stop"
$TaskName = "Mosquitto"
$Conf = "C:\Program Files\mosquitto\mosquitto.conf"
$LogFile = "C:\irrigation\logs\mosquitto.log"

if (-not ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
        [Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Host "Please run this as Administrator (right-click PowerShell > Run as administrator)." -ForegroundColor Red
    exit 1
}

$task = Get-ScheduledTask -TaskName $TaskName
Write-Host "Current command: $($task.Actions[0].Execute) $($task.Actions[0].Arguments)"

if (-not (Select-String -Path $Conf -Pattern '^\s*log_dest\s+file' -Quiet)) {
    Copy-Item $Conf "$Conf.before-logging" -Force
    Add-Content -Path $Conf -Value "`r`nlog_dest file $LogFile`r`nlog_timestamp_format %Y-%m-%d %H:%M:%S" -Encoding ascii
    Write-Host "Mosquitto will now log to $LogFile (backup: $Conf.before-logging)"
}

$atStartup = New-ScheduledTaskTrigger -AtStartup
$every10 = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) `
    -RepetitionInterval (New-TimeSpan -Minutes 10)
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -MultipleInstances IgnoreNew -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Seconds 0) `
    -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)

Set-ScheduledTask -TaskName $TaskName -Trigger @($atStartup, $every10) -Settings $settings | Out-Null

if (-not (Get-Process mosquitto -ErrorAction SilentlyContinue)) { Start-ScheduledTask -TaskName $TaskName }
Start-Sleep -Seconds 5
$running = [bool](Get-Process mosquitto -ErrorAction SilentlyContinue)
Write-Host ""
if ($running) {
    Write-Host "Mosquitto is running, and will be restarted within 10 minutes if it ever stops." -ForegroundColor Green
} else {
    Write-Host "Task updated, but Mosquitto isn't running. Tell Claude." -ForegroundColor Red
}
