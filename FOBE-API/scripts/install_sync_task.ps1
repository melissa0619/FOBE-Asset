
[CmdletBinding()]
param(
    [string]$TaskName = 'FOBE Asset Synchronization',
    [datetime]$SyncTime = (Get-Date '03:00'),
    [System.DayOfWeek]$SyncDay = [System.DayOfWeek]::Sunday
)

$ErrorActionPreference = 'Stop'

$projectRoot = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$python = Join-Path $projectRoot '.venv\Scripts\python.exe'
$syncScript = Join-Path $projectRoot 'main.py'

if (-not (Test-Path -LiteralPath $python)) {
    throw "Virtual-environment Python was not found: $python"
}

if (-not (Test-Path -LiteralPath $syncScript)) {
    throw "Synchronization script was not found: $syncScript"
}

$identity = [Security.Principal.WindowsIdentity]::GetCurrent().Name

$action = New-ScheduledTaskAction `
    -Execute $python `
    -Argument ('"{0}"' -f $syncScript) `
    -WorkingDirectory $projectRoot

# Run once every week
$trigger = New-ScheduledTaskTrigger `
    -Weekly `
    -WeeksInterval 1 `
    -DaysOfWeek $SyncDay `
    -At $SyncTime

$settings = New-ScheduledTaskSettingsSet `
    -MultipleInstances IgnoreNew `
    -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 5) `
    -ExecutionTimeLimit (New-TimeSpan -Hours 2) `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable

$principal = New-ScheduledTaskPrincipal `
    -UserId $identity `
    -LogonType Interactive `
    -RunLevel Limited

$existing = Get-ScheduledTask `
    -TaskName $TaskName `
    -ErrorAction SilentlyContinue

if ($existing) {
    Write-Host "Updating existing '$TaskName' task."
} else {
    Write-Host "Creating '$TaskName' task."
}

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $action `
    -Trigger $trigger `
    -Settings $settings `
    -Principal $principal `
    -Description 'Runs itemit-to-SQLite synchronization weekly.' `
    -Force | Out-Null

Write-Host "Installed '$TaskName'."
Write-Host "Schedule: Every $SyncDay at $($SyncTime.ToString('h:mm tt'))."
Write-Host "Verify: Get-ScheduledTaskInfo -TaskName '$TaskName'"
