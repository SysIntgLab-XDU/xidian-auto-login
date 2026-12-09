# One-shot Windows setup for xidian-auto-login. Run as Administrator.
#   powershell -ExecutionPolicy Bypass -File .\install.ps1 -WithFixTask
# Uninstall / permissions:
#   powershell -ExecutionPolicy Bypass -File .\install.ps1 -Uninstall
#   powershell -ExecutionPolicy Bypass -File .\install.ps1 -PermissionsOnly
#
# Creates direct pythonw tasks (no asynchronous VBS):
#   XidianNetworkAutoLogin  - monthly, day 1 at 01:00
#   XidianNetworkMonitor    - every N minutes (default 1)
#   XidianFixIPv6           - optional elevated on-demand repair

param(
    [switch]$Uninstall,
    [switch]$WithFixTask,
    [switch]$PermissionsOnly,
    [string]$At = "01:00",
    [int]$MonitorMinutes = 1
)

$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$script = Join-Path $here "auto_login.py"
$TaskLogin = "XidianNetworkAutoLogin"
$TaskMon = "XidianNetworkMonitor"
$TaskFix = "XidianFixIPv6"

function Assert-Administrator {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($identity)
    if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        throw "Please run this script from an elevated Administrator PowerShell."
    }
}

function Set-ProjectAcl {
    # All local Administrators may change credentials and maintain scripts.
    # SYSTEM runs tasks and writes logs. Standard users cannot read the password
    # or modify code executed by a high-privilege task.
    $admins = New-Object Security.Principal.SecurityIdentifier("S-1-5-32-544")
    $system = New-Object Security.Principal.SecurityIdentifier("S-1-5-18")
    $items = @((Get-Item -LiteralPath $here -Force)) +
        @(Get-ChildItem -LiteralPath $here -Recurse -Force -ErrorAction Stop)
    foreach ($item in $items) {
        $acl = Get-Acl -LiteralPath $item.FullName
        $acl.SetAccessRuleProtection($true, $false)
        foreach ($oldRule in @($acl.Access)) {
            [void]$acl.RemoveAccessRuleAll($oldRule)
        }
        if ($item.PSIsContainer) {
            $inherit = [Security.AccessControl.InheritanceFlags]"ContainerInherit, ObjectInherit"
            $adminRule = New-Object Security.AccessControl.FileSystemAccessRule(
                $admins, "FullControl", $inherit, "None", "Allow")
            $systemRule = New-Object Security.AccessControl.FileSystemAccessRule(
                $system, "FullControl", $inherit, "None", "Allow")
        } else {
            $adminRule = New-Object Security.AccessControl.FileSystemAccessRule(
                $admins, "FullControl", "Allow")
            $systemRule = New-Object Security.AccessControl.FileSystemAccessRule(
                $system, "FullControl", "Allow")
        }
        $acl.AddAccessRule($adminRule)
        $acl.AddAccessRule($systemRule)
        Set-Acl -LiteralPath $item.FullName -AclObject $acl
    }
    Write-Host "Permissions: Administrators=FullControl, SYSTEM=FullControl; other users=no access"
}

Assert-Administrator
Set-ProjectAcl
if ($PermissionsOnly) {
    Write-Host "Permissions updated. No scheduled tasks were changed."
    return
}

function Uninstall-All {
    foreach ($t in @($TaskLogin, $TaskMon, $TaskFix)) {
        schtasks /Delete /TN $t /F 2>$null | Out-Null
    }
    Write-Host "Removed: $TaskLogin, $TaskMon, $TaskFix (if any)"
}

if ($Uninstall) {
    Uninstall-All
    exit 0
}

if (-not (Test-Path $script)) {
    throw "Missing $script"
}

# --- config ---
$cfg = Join-Path $here "config.json"
if (-not (Test-Path $cfg)) {
    Copy-Item (Join-Path $here "config.example.json") $cfg
    Write-Host "Created config.json - edit username/password then run again."
    exit 1
}

# Resolve an absolute interpreter path now; SYSTEM does not inherit the user's PATH.
$pyw = $null
$pythonCommand = Get-Command pythonw.exe -ErrorAction SilentlyContinue
if ($pythonCommand) { $pyw = $pythonCommand.Source }
if (-not $pyw) {
    $pythonCommand = Get-Command python.exe -ErrorAction SilentlyContinue
    if ($pythonCommand) {
        $candidate = Join-Path (Split-Path -Parent $pythonCommand.Source) "pythonw.exe"
        if (Test-Path $candidate) { $pyw = $candidate } else { $pyw = $pythonCommand.Source }
    }
}
foreach ($base in @("C:\Anaconda", "C:\Miniconda3", "C:\Python313", "C:\Python312")) {
    if (-not $pyw -and (Test-Path (Join-Path $base "pythonw.exe"))) {
        $pyw = Join-Path $base "pythonw.exe"
    }
}
if (-not $pyw) { throw "pythonw.exe/python.exe not found. Install Python or add it to PATH." }

# SYSTEM + pythonw needs no asynchronous VBS launcher and returns the real exit code.
$tr = '"' + $pyw + '" "' + $script + '" --once'

if ($At -notmatch '^([01]?\d|2[0-3]):([0-5]\d)$') {
    throw "-At must be HH:mm (got $At)"
}
$hh = [int]$Matches[1]
$mm = [int]$Matches[2]
$st = $hh.ToString("00") + ":" + $mm.ToString("00")

Write-Host "Launcher: $tr"
Write-Host "Login   : monthly day 1 at $st"
if ($MonitorMinutes -gt 0) {
    Write-Host "Monitor : every $MonitorMinutes min"
}

# --- create tasks (SYSTEM, direct pythonw, no console flash) ---
foreach ($t in @($TaskLogin, $TaskMon)) {
    schtasks /End /TN $t 2>$null | Out-Null
    schtasks /Delete /TN $t /F 2>$null | Out-Null
}

# /RU SYSTEM = non-interactive, never flashes
schtasks /Create /F /TN $TaskLogin /TR $tr /SC MONTHLY /D 1 /ST $st /RU SYSTEM /RL LIMITED | Out-Null
if ($LASTEXITCODE -ne 0) { throw "create $TaskLogin failed" }

if ($MonitorMinutes -gt 0) {
    schtasks /Create /F /TN $TaskMon /TR $tr /SC MINUTE /MO $MonitorMinutes /RU SYSTEM /RL LIMITED | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "create $TaskMon failed" }
}

# niceties (battery / catch-up); ignore failures
try {
    foreach ($t in @($TaskLogin, $TaskMon)) {
        $task = Get-ScheduledTask -TaskName $t
        $task.Settings.DisallowStartIfOnBatteries = $false
        $task.Settings.StopIfGoingOnBatteries = $false
        $task.Settings.StartWhenAvailable = $true
        $task.Settings.ExecutionTimeLimit = "PT20M"
        $task.Settings.MultipleInstances = "IgnoreNew"
        Set-ScheduledTask -TaskName $t -Settings $task.Settings | Out-Null
    }
} catch {
    Write-Warning "extra settings skipped: $_"
}

# optional admin fix task (silent, no UAC later)
if ($WithFixTask) {
    $fix = Join-Path $here "fix_ipv6_admin.ps1"
    if (Test-Path $fix) {
        $ps = Join-Path $env:WINDIR "System32\WindowsPowerShell\v1.0\powershell.exe"
        $fixTr = '"' + $ps + '" -NoProfile -ExecutionPolicy Bypass -File "' + $fix + '"'
        schtasks /Create /F /TN $TaskFix /TR $fixTr /SC ONCE /ST 23:59 /RU SYSTEM /RL HIGHEST | Out-Null
        if ($LASTEXITCODE -eq 0) {
            Write-Host "FixTask : $TaskFix (Highest, run via schtasks /Run)"
        } else {
            Write-Warning "fix task needs elevated shell"
        }
    }
}

Write-Host ""
Write-Host "Installed."
Write-Host "  Test once : $pyw `"$script`" --once"
Write-Host "  Run now   : schtasks /Run /TN `"$TaskLogin`""
Write-Host "  Uninstall : powershell -ExecutionPolicy Bypass -File .\install.ps1 -Uninstall"
