# Requires Administrator. Non-interactive.
# Repairs only the adapter carrying the active default route. No global privacy changes.
param(
    [string]$InterfaceAlias
)

$ErrorActionPreference = "Stop"
$ConfirmPreference = "None"
$ProgressPreference = "SilentlyContinue"

function Get-PhysicalAdapter {
    # Prefer physical NIC named 以太网 / Ethernet (not Tailscale/Mihomo/virtual)
    $physical = Get-NetAdapter -ErrorAction SilentlyContinue |
        Where-Object {
            $_.Status -eq "Up" -and
            ($_.Name -like "*以太网*" -or $_.Name -like "*Ethernet*" -or $_.Name -like "*本地连接*") -and
            ($_.Name -notmatch "Tailscale|Mihomo|Virtual|VPN|TAP|Wintun")
        } | Select-Object -First 1
    if ($physical) { return $physical }

    # Fallback: adapter with active default route
    $route = Get-NetRoute -AddressFamily IPv6 -DestinationPrefix "::/0" -ErrorAction SilentlyContinue |
        Where-Object { $_.NextHop -ne "::" } |
        Sort-Object @{ Expression = { $_.RouteMetric + $_.InterfaceMetric } } |
        Select-Object -First 1
    if (-not $route) {
        $route = Get-NetRoute -AddressFamily IPv4 -DestinationPrefix "0.0.0.0/0" -ErrorAction SilentlyContinue |
            Sort-Object @{ Expression = { $_.RouteMetric + $_.InterfaceMetric } } |
            Select-Object -First 1
    }
    if (-not $route) { throw "No active default route; refusing to choose an adapter." }
    $adapter = Get-NetAdapter -InterfaceIndex $route.InterfaceIndex -ErrorAction Stop
    if (-not $adapter -or $adapter.Status -ne "Up") {
        throw "Default-route adapter is not Up: index=$($route.InterfaceIndex)"
    }
    return $adapter
}

if ($InterfaceAlias) {
    $adapter = Get-NetAdapter -Name $InterfaceAlias -ErrorAction Stop
} else {
    $adapter = Get-PhysicalAdapter
}
if ($adapter.Status -ne "Up") { throw "Adapter is not Up: $($adapter.Name)" }
$if = $adapter.Name
Write-Host "Using active adapter: $if (index=$($adapter.InterfaceIndex))"

Write-Host "== ensure SLAAC router discovery =="
netsh interface ipv6 set interface "$if" routerdiscovery=enabled | Out-Null
if ($LASTEXITCODE -ne 0) { throw "Failed to enable router discovery on $if" }

Write-Host "== renew DHCPv6 / trigger router discovery (non-destructive) =="
ipconfig /renew6 "$if" | Out-Null
if ($LASTEXITCODE -ne 0) { throw "ipconfig /renew6 failed on $if" }
Start-Sleep -Seconds 5

function Test-GlobalAddress {
    $addr = Get-NetIPAddress -InterfaceAlias $if -AddressFamily IPv6 -ErrorAction SilentlyContinue |
        Where-Object {
            $_.AddressState -eq "Preferred" -and
            $_.IPAddress -notlike "fe80::*" -and
            $_.IPAddress -notlike "fc*" -and
            $_.IPAddress -notlike "fd*"
        } |
        Select-Object -First 1
    return [bool]$addr
}

if (-not (Test-GlobalAddress)) {
    Write-Host "== no global address; restarting adapter once =="
    Restart-NetAdapter -Name $if -Confirm:$false -ErrorAction Stop
    Start-Sleep -Seconds 12
}

$addresses = Get-NetIPAddress -InterfaceAlias $if -AddressFamily IPv6 -ErrorAction SilentlyContinue |
    Where-Object { $_.IPAddress -notlike "fe80::*" -and $_.AddressState -eq "Preferred" }
if (-not $addresses) { throw "No preferred global IPv6 address after repair on $if" }

$route = Get-NetRoute -InterfaceAlias $if -AddressFamily IPv6 -DestinationPrefix "::/0" -ErrorAction SilentlyContinue |
    Where-Object { $_.NextHop -ne "::" } |
    Select-Object -First 1
if (-not $route) { throw "No IPv6 default route after repair on $if" }

Write-Host "== result =="
$addresses | Select-Object IPAddress, AddressState, PrefixOrigin, ValidLifetime, PreferredLifetime |
    Format-Table -AutoSize | Out-String | Write-Host
Write-Host "Default route: $($route.NextHop) metric=$($route.RouteMetric + $route.InterfaceMetric)"
Write-Host "DONE"
exit 0
