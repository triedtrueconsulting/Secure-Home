# Looks at this PC without changing anything, and prints JSON.
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8

Add-Type -Namespace SecureHome -Name Processor -MemberDefinition @'
[System.Runtime.InteropServices.DllImport("kernel32.dll")]
public static extern bool IsProcessorFeaturePresent(uint feature);
'@
$PF_AVX2 = 40

$system = Get-CimInstance Win32_ComputerSystem
$processors = @(Get-CimInstance Win32_Processor)
$build = [Environment]::OSVersion.Version.Build
$needed = @('VirtualMachinePlatform')
# Before Windows 11, WSL 2 refuses to run without this one too.
if ($build -lt 22000) { $needed += 'Microsoft-Windows-Subsystem-Linux' }
$missing = @($needed | Where-Object {
  $feature = Get-CimInstance Win32_OptionalFeature -Filter "Name='$_'"
  -not ($feature -and $feature.InstallState -eq 1)
})
$winlogon = Get-ItemProperty 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon'
$drives = @(Get-CimInstance Win32_LogicalDisk -Filter 'DriveType=3' |
  Where-Object { $_.FileSystem -eq 'NTFS' } |
  ForEach-Object { @{ name = $_.DeviceID; label = [string]$_.VolumeName; free = [long]$_.FreeSpace; size = [long]$_.Size } })

@{
  build = $build
  x64 = $env:PROCESSOR_ARCHITECTURE -eq 'AMD64'
  avx2 = [SecureHome.Processor]::IsProcessorFeaturePresent($PF_AVX2)
  processor = $processors[0].Name.Trim()
  cores = [int]($processors | Measure-Object NumberOfCores -Sum).Sum
  memory = [long]$system.TotalPhysicalMemory
  graphics = @(Get-CimInstance Win32_VideoController | ForEach-Object { [string]$_.Name })
  # Once Windows uses virtualization itself, the processor no longer reports it.
  virtualization = [bool]($system.HypervisorPresent -or $processors[0].VirtualizationFirmwareEnabled)
  hypervisor = [bool]$system.HypervisorPresent
  feature = $missing.Count -eq 0
  # Whether Windows signs this person in by itself when the PC starts
  signsIn = $winlogon.AutoAdminLogon -eq '1' -and $winlogon.DefaultUserName -eq $env:USERNAME
  drives = $drives
} | ConvertTo-Json -Depth 4 -Compress
