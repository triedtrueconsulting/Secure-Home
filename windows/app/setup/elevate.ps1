# Runs prepare.ps1 as administrator. Windows asks the owner first.
param([string]$Package, [string]$Sha256)
$script = Join-Path $PSScriptRoot 'prepare.ps1'
$words = "-NoProfile -NonInteractive -ExecutionPolicy Bypass -File `"$script`" -Package `"$Package`" -Sha256 $Sha256"
try {
  $process = Start-Process powershell.exe -Verb RunAs -WindowStyle Hidden -Wait -PassThru -ArgumentList $words
} catch {
  exit 1223 # the owner said no
}
exit $process.ExitCode
