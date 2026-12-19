# Requires Administrator. Non-interactive.
# Repairs only the adapter carrying the active default route. No global privacy changes.
param(
    [string]$InterfaceAlias,
    [switch]$PinOnly
)

$ErrorActionPreference = "Stop"
$ConfirmPreference = "None"
$ProgressPreference = "SilentlyContinue"

function Get-PhysicalAdapter {
    # Prefer the adapter carrying an active default route.
    $route = Get-NetRoute -AddressFamily IPv6 -DestinationPrefix "::/0" -ErrorAction SilentlyContinue |
        Where-Object { $_.NextHop -ne "::" } |
        Sort-Object @{ Expression = { $_.RouteMetric + $_.InterfaceMetric } } |
        Select-Object -First 1
    if (-not $route) {
        $route = Get-NetRoute -AddressFamily IPv4 -DestinationPrefix "0.0.0.0/0" -ErrorAction SilentlyContinue |
            Sort-Object @{ Expression = { $_.RouteMetric + $_.InterfaceMetric } } |
            Select-Object -First 1
    }
    if ($route) {
        $adapter = Get-NetAdapter -InterfaceIndex $route.InterfaceIndex -ErrorAction Stop
        if ($adapter -and $adapter.Status -eq "Up") { return $adapter }
    }

    # Boot fallback: a physical Ethernet-like NIC, never a virtual/VPN adapter.
    $physical = Get-NetAdapter -ErrorAction SilentlyContinue |
        Where-Object {
            $_.Status -eq "Up" -and
            $_.InterfaceDescription -notmatch "Tailscale|Mihomo|Hyper-V|Virtual|VPN|TAP|Wintun|Loopback"
        } | Select-Object -First 1
    if ($physical) { return $physical }

    throw "No active default route or physical adapter; refusing to choose an adapter."
}

function Get-IPv6DefaultRoute {
    param([int]$InterfaceIndex)
    for ($attempt = 0; $attempt -lt 3; $attempt++) {
        $route = Get-NetRoute -InterfaceIndex $InterfaceIndex -AddressFamily IPv6 -DestinationPrefix "::/0" -ErrorAction SilentlyContinue |
            Where-Object { $_.NextHop -ne "::" } |
            Sort-Object @{ Expression = { $_.RouteMetric + $_.InterfaceMetric } } |
            Select-Object -First 1
        if ($route) { return $route }
        Start-Sleep -Seconds 3
    }
    return $null
}

function Get-GatewayMac {
    param([int]$InterfaceIndex, [string]$NextHop)
    $validMac = '^(?:[0-9A-Fa-f]{2}-){5}[0-9A-Fa-f]{2}$'
    for ($attempt = 0; $attempt -lt 3; $attempt++) {
        $entry = Get-NetNeighbor -InterfaceIndex $InterfaceIndex -AddressFamily IPv6 -ErrorAction SilentlyContinue |
            Where-Object { $_.IPAddress -eq $NextHop } |
            Select-Object -First 1
        if ($entry -and $entry.LinkLayerAddress -match $validMac -and $entry.LinkLayerAddress -ne '00-00-00-00-00-00') {
            return $entry.LinkLayerAddress
        }
        # Traffic to the link-local gateway makes Windows resolve its MAC.
        & ping.exe -6 -n 1 -w 1200 "${NextHop}%${InterfaceIndex}" | Out-Null
        Start-Sleep -Milliseconds 500
    }
    throw "Unable to resolve gateway MAC for $NextHop on interface $InterfaceIndex"
}

function Disable-TemporaryIPv6Source {
    param($Adapter)
    $idx = $Adapter.InterfaceIndex
    $random = @(Get-NetIPAddress -InterfaceIndex $idx -AddressFamily IPv6 -ErrorAction SilentlyContinue |
        Where-Object {
            $_.IPAddress -notlike "fe80::*" -and
            $_.SuffixOrigin -eq "Random"
        })

    # Campus network drops traffic sourced from Windows temporary (Random)
    # addresses while the stable address works. Persist the disable so a
    # reboot does not generate another unusable temporary source address.
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "SilentlyContinue"
    try {
        & netsh.exe interface ipv6 set privacy state=disabled store=persistent 2>$null | Out-Null
        $privacyCode = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $prevEap
    }
    if ($privacyCode -ne 0) {
        Write-Warning "Could not disable temporary IPv6 addresses (exit=$privacyCode)."
    }

    foreach ($addr in $random) {
        # SkipAsSource takes effect immediately even if removal is refused.
        try {
            Set-NetIPAddress -IPAddress $addr.IPAddress -InterfaceIndex $idx -SkipAsSource $true -ErrorAction Stop | Out-Null
        } catch {
            Write-Warning ("Could not mark temporary address skip-source: " + $addr.IPAddress + " -> " + $_.Exception.Message)
        }
        try {
            Remove-NetIPAddress -IPAddress $addr.IPAddress -InterfaceIndex $idx -Confirm:$false -ErrorAction Stop | Out-Null
            Write-Host ("Removed temporary IPv6 address: " + $addr.IPAddress)
        } catch {
            Write-Warning ("Could not remove temporary address: " + $addr.IPAddress + " -> " + $_.Exception.Message)
        }
    }
    if ($random.Count -eq 0) {
        Write-Host "No temporary IPv6 source addresses present."
    }
    return $random.Count
}

function Set-GatewayNeighbor {
    param($Adapter, $Route)
    $if = $Adapter.Name
    $idx = $Adapter.InterfaceIndex
    $nextHop = $Route.NextHop
    $mac = Get-GatewayMac -InterfaceIndex $idx -NextHop $nextHop

    # Best-effort persistent store. A startup task also re-applies it because
    # Windows can drop persistent neighbor entries across reboot/re-enumeration.
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "SilentlyContinue"
    try {
        & netsh.exe interface ipv6 delete neighbors "$if" "$nextHop" store=persistent 2>$null | Out-Null
        & netsh.exe interface ipv6 add neighbors "$if" "$nextHop" "$mac" store=persistent 2>$null | Out-Null
        $persistCode = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $prevEap
    }
    if ($persistCode -ne 0) {
        Write-Warning "Could not write persistent neighbor store; startup task will re-pin it."
    }

    # Replace the dynamic entry with a Permanent entry in the active store.
    Remove-NetNeighbor -InterfaceIndex $idx -IPAddress $nextHop -Confirm:$false -ErrorAction SilentlyContinue | Out-Null
    New-NetNeighbor -InterfaceIndex $idx -IPAddress $nextHop -LinkLayerAddress $mac -State Permanent -PolicyStore ActiveStore -ErrorAction Stop | Out-Null
    $check = Get-NetNeighbor -InterfaceIndex $idx -AddressFamily IPv6 -ErrorAction Stop |
        Where-Object { $_.IPAddress -eq $nextHop } |
        Select-Object -First 1
    if (-not $check -or $check.State -ne "Permanent" -or $check.LinkLayerAddress -ne $mac) {
        throw "Gateway neighbor was not set to Permanent on $if ($nextHop)"
    }
    return $mac
}

function Test-IPv6Internet {
    $curl = Join-Path $env:SystemRoot "System32\curl.exe"
    if (-not (Test-Path -LiteralPath $curl)) { return $false }
    # curl writes timeout details to stderr. Keep that non-terminating so a
    # failed probe falls through to the renew/restart ladder below.
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "SilentlyContinue"
    try {
        foreach ($url in @("https://www.baidu.com", "https://www.qq.com")) {
            & $curl -6 --noproxy "*" -sS -o NUL --connect-timeout 4 --max-time 7 $url 2>$null | Out-Null
            if ($LASTEXITCODE -eq 0) { return $true }
        }
    } finally {
        $ErrorActionPreference = $prevEap
    }
    return $false
}

if ($InterfaceAlias) {
    $adapter = Get-NetAdapter -Name $InterfaceAlias -ErrorAction Stop
} else {
    $adapter = Get-PhysicalAdapter
}
if ($adapter.Status -ne "Up") { throw "Adapter is not Up: $($adapter.Name)" }
$if = $adapter.Name
Write-Host "Using active adapter: $if (index=$($adapter.InterfaceIndex))"

$route = Get-IPv6DefaultRoute -InterfaceIndex $adapter.InterfaceIndex
if (-not $route) { throw "No IPv6 default route on $if; cannot identify the gateway neighbor." }

Write-Host "== clean broken IPv6 source addresses =="
[void](Disable-TemporaryIPv6Source -Adapter $adapter)

Write-Host "== pin IPv6 gateway neighbor =="
$mac = Set-GatewayNeighbor -Adapter $adapter -Route $route
Write-Host "Gateway $($route.NextHop) -> $mac (Permanent)"
if ($PinOnly) {
    Write-Host "PIN_DONE"
    exit 0
}

if (Test-IPv6Internet) {
    Write-Host "IPv6 internet is reachable after pinning the gateway; no renew/restart needed."
    Write-Host "DONE"
    exit 0
}

Write-Host "== ensure SLAAC router discovery =="
netsh interface ipv6 set interface "$if" routerdiscovery=enabled | Out-Null
if ($LASTEXITCODE -ne 0) { throw "Failed to enable router discovery on $if" }

Write-Host "== renew DHCPv6 / trigger router discovery (non-destructive) =="
ipconfig /renew6 "$if" | Out-Null
if ($LASTEXITCODE -ne 0) { throw "ipconfig /renew6 failed on $if" }
Start-Sleep -Seconds 4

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

$adapter = Get-NetAdapter -Name $if -ErrorAction Stop
$route = Get-IPv6DefaultRoute -InterfaceIndex $adapter.InterfaceIndex
if (-not $route) { throw "No IPv6 default route after repair on $if" }
$mac = Set-GatewayNeighbor -Adapter $adapter -Route $route

if (-not (Test-IPv6Internet)) {
    throw "IPv6 internet is still unreachable after pin/renew on $if"
}

Write-Host "== result =="
$addresses | Select-Object IPAddress, AddressState, PrefixOrigin, ValidLifetime, PreferredLifetime |
    Format-Table -AutoSize | Out-String | Write-Host
Write-Host "Default route: $($route.NextHop) -> $mac (Permanent)"
Write-Host "DONE"
exit 0
