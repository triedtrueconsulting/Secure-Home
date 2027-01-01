# For the report: what may block the network between Windows and the engine. Prints text,
# without passwords, Wi-Fi names or hardware addresses.
$ErrorActionPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
'Protection programs:'
foreach ($kind in 'AntiVirusProduct', 'FirewallProduct') {
  Get-CimInstance -Namespace root/SecurityCenter2 -ClassName $kind | ForEach-Object { "  $($kind): $($_.displayName)" }
}
'Network adapters:'
Get-NetAdapter -IncludeHidden | Where-Object Status -eq 'Up' | ForEach-Object { "  $($_.Name): $($_.InterfaceDescription)" }
'Addresses:'
Get-NetIPAddress -AddressFamily IPv4 | ForEach-Object { "  $($_.InterfaceAlias): $($_.IPAddress)/$($_.PrefixLength)" }
'Routes:'
Get-NetRoute -AddressFamily IPv4 | Where-Object DestinationPrefix -notmatch '/32$' | ForEach-Object { "  $($_.DestinationPrefix) by $($_.InterfaceAlias), $($_.NextHop)" }
'Firewall:'
Get-NetFirewallProfile | ForEach-Object { "  $($_.Name): on $($_.Enabled), incoming $($_.DefaultInboundAction), outgoing $($_.DefaultOutboundAction), local rules $($_.AllowLocalFirewallRules)" }
"  Internet Connection Sharing: $((Get-Service SharedAccess).Status)"
