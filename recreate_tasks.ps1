# Recreate all Xidian tasks. Run as Administrator.
# Keep this entry point for existing users; the implementation lives in install.ps1.
$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
& (Join-Path $here "install.ps1") -WithFixTask

Write-Host "===="
Get-ScheduledTask -TaskName XidianNetworkAutoLogin, XidianNetworkMonitor, XidianFixIPv6 |
    ForEach-Object {
        $p = $_.Principal
        "{0,-24} {1,-28} {2,-16} {3}" -f $_.TaskName, $p.UserId, $p.LogonType, $p.RunLevel
    }
Write-Host "DONE"
