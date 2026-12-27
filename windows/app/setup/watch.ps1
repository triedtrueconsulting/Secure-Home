# Lets Windows open the app again within 5 minutes if it stopped by itself. Runs as the
# owner, without administrator rights. The app ends at once if it is already open.
param([string]$Program, [string]$Turn)
$ErrorActionPreference = 'Stop'
$name = 'Secure Home watch'

if ($Turn -ne 'on') {
  Unregister-ScheduledTask -TaskName $name -Confirm:$false -ErrorAction SilentlyContinue
  exit 0
}
$action = New-ScheduledTaskAction -Execute $Program -Argument '--watch'
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes 5)
# Without these, Windows would run it slowly, end it after 3 days and stop it on a battery.
$rules = New-ScheduledTaskSettingsSet -Priority 5 -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew
$owner = New-ScheduledTaskPrincipal -UserId ([Security.Principal.WindowsIdentity]::GetCurrent().Name) -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger -Settings $rules -Principal $owner -Force | Out-Null
exit 0
