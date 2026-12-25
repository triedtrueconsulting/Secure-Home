# Turns on what the engine needs in Windows. Runs as administrator.
# Exit codes: 0 done, 3010 done after a restart, 10 to 12 see src/setup.js.
param([string]$Package, [string]$Sha256)
$ErrorActionPreference = 'Stop'
$restart = $false

try {
  $feature = Get-WindowsOptionalFeature -Online -FeatureName VirtualMachinePlatform
  if ($feature.State -ne 'Enabled') {
    $result = Enable-WindowsOptionalFeature -Online -FeatureName VirtualMachinePlatform -All -NoRestart -WarningAction SilentlyContinue
    $restart = $true
  }
  # Some games and programs tell people to turn this off.
  if ((& bcdedit.exe /enum '{current}') -match '^hypervisorlaunchtype\s+Off') {
    & bcdedit.exe /set '{current}' hypervisorlaunchtype auto | Out-Null
    $restart = $true
  }
  if (-not (Get-CimInstance Win32_ComputerSystem).HypervisorPresent) { $restart = $true }
} catch {
  exit 10
}

if ($Package -ne 'none') {
  # Checked again in a folder that only administrators can change.
  $folder = Join-Path $env:SystemRoot ('Temp\secure-home-' + [Guid]::NewGuid())
  try {
    $rules = New-Object Security.AccessControl.DirectorySecurity
    $rules.SetSecurityDescriptorSddlForm('O:BAG:BAD:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)')
    [IO.Directory]::CreateDirectory($folder, $rules) | Out-Null
    $copy = Join-Path $folder 'wsl.msi'
    Copy-Item -LiteralPath $Package -Destination $copy
    if ((Get-FileHash -LiteralPath $copy -Algorithm SHA256).Hash -ne $Sha256) { exit 11 }
    $process = Start-Process msiexec.exe -Wait -PassThru -ArgumentList "/i `"$copy`" /qn /norestart"
    if ($process.ExitCode -eq 3010) { $restart = $true }
    elseif ($process.ExitCode -ne 0) { exit 12 }
  } catch {
    exit 12
  } finally {
    Remove-Item -LiteralPath $folder -Recurse -Force -ErrorAction SilentlyContinue
  }
}

if ($restart) { exit 3010 }
exit 0
