# Stops the irrigation bridge and removes its scheduled task. Run as Administrator:
#
#   powershell -ExecutionPolicy Bypass -File C:\irrigation\service\uninstall-task.ps1

$TaskName = "Irrigation Bridge"
$task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if (-not $task) { Write-Host "No '$TaskName' task is installed."; exit 0 }
Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
Write-Host "Stopped and removed '$TaskName'." -ForegroundColor Green
