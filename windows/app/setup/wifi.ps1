# Uses the PC's Wi-Fi for the first setup of a camera, and prints JSON. Needs no
# administrator rights, and leaves no network behind in Windows' list.
#   status, scan, join or leave. Names come as base64, so that no sign in them has a meaning.
param(
  [Parameter(Mandatory)][ValidateSet('status', 'scan', 'join', 'leave')][string]$Do,
  [string]$Adapter, [string]$Name, [string]$Bssid, [string]$Profile64, [int]$Times = 1
)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
Add-Type -Path (Join-Path $PSScriptRoot 'Wifi.cs') -IgnoreWarnings

function Read-Text([string]$text) {
  if ($text) { [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($text)) }
}

function Show-Adapter($one) {
  @{ id = $one.Id.ToString(); name = $one.Name; connected = $one.Connected; profile = $one.Profile; ssid = $one.Ssid }
}

$wifi = $null
try {
  $wifi = New-Object SecureHome.Wifi
  $answer = @{}
  switch ($Do) {
    'status' { $answer.adapter = Show-Adapter ($wifi.Find()) }
    'scan' {
      # PowerShell turns a missing text into an empty one, which here means any network.
      $wanted = if ($Name) { Read-Text $Name } else { [NullString]::Value }
      $one = $wifi.Find()
      $answer.adapter = Show-Adapter $one
      $answer.networks = @($wifi.Scan($one.Id, $wanted, $Times) | ForEach-Object {
        @{ name = $_.Name; bssid = $_.Bssid; signal = $_.Signal; open = $_.Open }
      })
    }
    'join' {
      $place = $wifi.Join([Guid]$Adapter, (Read-Text $Name), $Bssid)
      $answer.address = $place.Address
      $answer.camera = $place.Camera
    }
    'leave' { $wifi.Leave([Guid]$Adapter, (Read-Text $Profile64)) }
  }
} catch {
  $reason = $_.Exception
  while ($reason.InnerException) { $reason = $reason.InnerException }
  $known = $reason -is [SecureHome.WifiException]
  $answer = @{ problem = $(if ($known) { $reason.Message } else { 'unknown' }); detail = $reason.Message }
} finally {
  if ($wifi) { $wifi.Dispose() }
}
$answer | ConvertTo-Json -Depth 4 -Compress
