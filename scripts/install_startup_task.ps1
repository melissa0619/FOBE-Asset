[CmdletBinding()]
param([switch]$Apply, [switch]$Replace)
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$launcher = Join-Path $PSScriptRoot 'start_all.bat'
$name = 'FOBE Asset Management'
Write-Host "Task: $name"
Write-Host "Trigger: Windows startup"
Write-Host "Action: $env:SystemRoot\System32\cmd.exe /c `"$launcher`""
Write-Host "Working directory: $root"
Write-Host 'Account: prompted on apply; password stored only by Windows Task Scheduler.'
Write-Host 'Settings: IgnoreNew, no time limit, retry 3 times at 1 minute, start when available, battery allowed.'
if (-not $Apply) { Write-Host 'Preview only. No task was registered.'; exit 0 }
foreach ($legacy in @('FOBE API Server', 'FOBE Asset Synchronization')) {
  $task = Get-ScheduledTask -TaskName $legacy -ErrorAction SilentlyContinue
  if ($task -and $task.State -ne 'Disabled') { throw "Disable the legacy task '$legacy' only after explicitly approving migration; no task was changed." }
}
$existing = Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
if ($existing -and -not $Replace) { throw 'The task already exists. Inspect it and use -Replace only with explicit approval.' }
$credential = Get-Credential -Message 'Choose the authorized Windows account that can access this repository, credentials, Node.js and tunnel log.'
if (-not $credential) { throw 'Installation cancelled.' }
$action = New-ScheduledTaskAction -Execute "$env:SystemRoot\System32\cmd.exe" -Argument ('/c ""{0}""' -f $launcher) -WorkingDirectory $root
$trigger = New-ScheduledTaskTrigger -AtStartup
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit (New-TimeSpan -Seconds 0) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable
$password = $credential.GetNetworkCredential().Password
try { Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger -Settings $settings -User $credential.UserName -Password $password -Force:$Replace | Out-Null }
finally { $password = $null; $credential = $null }
Write-Host "Registered '$name'. Verify account access and startup before removing any rollback tasks."
