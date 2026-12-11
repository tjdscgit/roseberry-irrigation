# Is the bridge running?
#
#   powershell -ExecutionPolicy Bypass -File C:\irrigation\service\status.ps1
#
# Windows only shows a SYSTEM task to an Administrator, so run it from an Admin
# PowerShell to see the task itself. The log lines work either way.

$TaskName = "Irrigation Bridge"
try {
    $task = Get-ScheduledTask -TaskName $TaskName -ErrorAction Stop
    $info = Get-ScheduledTaskInfo -TaskName $TaskName -ErrorAction Stop
    Write-Host "Task state : $($task.State)"
    Write-Host "Last start : $($info.LastRunTime)   (result $($info.LastTaskResult); 267009 = still running)"
} catch {
    Write-Host "Can't see the '$TaskName' task: run this as Administrator (or it isn't installed)." -ForegroundColor Yellow
}
Write-Host ""
Write-Host "Last lines of the log (the bridge is quiet when all is well):"
Get-Content (Join-Path (Split-Path -Parent $PSScriptRoot) "logs\bridge.log") -Tail 15
