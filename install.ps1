# One-shot Windows setup for xidian-auto-login (no console flash).
#
# Install  (elevated PowerShell):
#   powershell -ExecutionPolicy Bypass -File .\install.ps1 -WithFixTask
# Uninstall:
#   powershell -ExecutionPolicy Bypass -File .\install.ps1 -Uninstall
# Re-apply ACL only (no task changes):
#   powershell -ExecutionPolicy Bypass -File .\install.ps1 -PermissionsOnly
#
# Tasks (all run as SYSTEM with pythonw.exe, so nothing flashes on screen):
#   XidianNetworkAutoLogin - monthly, day 1 at 01:00 (monthly kick)
#   XidianNetworkMonitor   - every N minutes (default 4), check + repair IPv6
#   XidianFixIPv6          - 30s after boot + on demand; pin IPv6 gateway / repair
#
# Security model:
#   The tasks run as SYSTEM, so anything a standard user can write here becomes
#   SYSTEM code execution. After install the whole tree (including the directory
#   itself and config.json) is owned by Administrators + SYSTEM only, with
#   inheritance disabled. Standard users cannot read the password, cannot edit
#   the scripts, and cannot delete-and-replace them.
#   Consequence: git, pytest and manual python runs must use an elevated shell.

param(
    [switch]$Uninstall,
    [switch]$WithFixTask,
    [switch]$PermissionsOnly,
    [string]$At = "01:00",
    [int]$MonitorMinutes = 4
)

$ErrorActionPreference = "Stop"

$here   = Split-Path -Parent $MyInvocation.MyCommand.Path
$script = Join-Path $here "auto_login.py"
$cfg    = Join-Path $here "config.json"
$TaskLogin = "XidianNetworkAutoLogin"
$TaskMon   = "XidianNetworkMonitor"
$TaskFix   = "XidianFixIPv6"

$AdminSid  = New-Object System.Security.Principal.SecurityIdentifier("S-1-5-32-544")
$SystemSid = New-Object System.Security.Principal.SecurityIdentifier("S-1-5-18")

function Assert-Admin {
    $id = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($id)
    if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        throw "Administrator privileges are required. Open an elevated PowerShell first."
    }
}

function Get-TreeItems {
    $root = Get-Item -LiteralPath $here -Force
    $children = @(Get-ChildItem -LiteralPath $here -Recurse -Force -ErrorAction SilentlyContinue)
    return @($root) + $children
}

function Set-LockedItem {
    # One pass: clear everything, then add BOTH principals. Adding them in two
    # separate passes would wipe the first one, because each pass clears the ACL.
    param($Item)
    $acl = Get-Acl -LiteralPath $Item.FullName
    $acl.SetAccessRuleProtection($true, $false)
    foreach ($old in @($acl.Access)) {
        [void]$acl.RemoveAccessRuleAll($old)
    }
    if ($Item.PSIsContainer) {
        $inherit = "ContainerInherit, ObjectInherit"
    } else {
        $inherit = "None"
    }
    foreach ($sid in @($AdminSid, $SystemSid)) {
        $rule = [System.Security.AccessControl.FileSystemAccessRule]::new(
            $sid, "FullControl", $inherit, "None", "Allow")
        [void]$acl.AddAccessRule($rule)
    }
    Set-Acl -LiteralPath $Item.FullName -AclObject $acl
}

function Set-LockedAcl {
    # Administrators + SYSTEM only, inheritance disabled, on every item.
    $locked = 0
    $failed = 0
    # Deepest first, project root LAST: locking the root first can cut the
    # traversal path to the children before they are processed.
    $items = @(Get-TreeItems)
    [array]::Reverse($items)
    foreach ($item in $items) {
        try {
            Set-LockedItem -Item $item
            $locked++
        } catch {
            $failed++
            Write-Warning ("acl skipped: " + $item.FullName + " -> " + $_.Exception.Message)
        }
    }
    Write-Host ("Locked ACL: {0} items, {1} failed (Administrators + SYSTEM only)." -f $locked, $failed)
}

function Restore-Acl {
    # Bring back inheritance for code files, keep secrets locked.
    # preserveInheritance=false: the true branch needs SeSecurityPrivilege and
    # fails outside a fully privileged token.
    foreach ($item in (Get-TreeItems)) {
        try {
            $acl = Get-Acl -LiteralPath $item.FullName
            $acl.SetAccessRuleProtection($false, $false)
            Set-Acl -LiteralPath $item.FullName -AclObject $acl
        } catch {
            Write-Warning ("acl restore skipped: " + $item.FullName)
        }
    }
    foreach ($name in @("config.json", "login.log")) {
        $path = Join-Path $here $name
        if (Test-Path -LiteralPath $path) {
            try {
                Set-LockedItem -Item (Get-Item -LiteralPath $path -Force)
                Write-Host ("kept locked: " + $name)
            } catch {
                Write-Warning ("could not lock " + $name)
            }
        }
    }
}

function Resolve-Pythonw {
    # PATH is not trustworthy here: this machine only exposes the Microsoft Store
    # alias (WindowsApps\python.exe, no pythonw next to it) and Anaconda is on PATH
    # as C:\Anaconda\Scripts, which holds neither python.exe nor pythonw.exe.
    # Resolve a real interpreter, store the absolute path, and never use the alias.
    $candidates = New-Object System.Collections.Generic.List[string]

    foreach ($hive in @("HKLM:\SOFTWARE\Python\PythonCore", "HKCU:\SOFTWARE\Python\PythonCore")) {
        if (-not (Test-Path $hive)) { continue }
        foreach ($key in @(Get-ChildItem -Path $hive -ErrorAction SilentlyContinue)) {
            $dir = $null
            try {
                $dir = (Get-ItemProperty -Path (Join-Path $key.PSPath "InstallPath") -ErrorAction Stop).'(default)'
            } catch {}
            if ($dir) { $candidates.Add((Join-Path $dir "pythonw.exe")) }
        }
    }

    foreach ($explicit in @("C:\Anaconda\pythonw.exe", "C:\Miniconda3\pythonw.exe",
                            "C:\ProgramData\Anaconda3\pythonw.exe")) {
        $candidates.Add($explicit)
    }

    $globs = @(
        "C:\Python3*\pythonw.exe",
        "C:\Program Files\Python3*\pythonw.exe",
        (Join-Path $env:LOCALAPPDATA "Programs\Python\Python3*\pythonw.exe")
    )
    foreach ($g in $globs) {
        foreach ($f in @(Get-ChildItem -Path $g -ErrorAction SilentlyContinue)) {
            $candidates.Add($f.FullName)
        }
    }

    $onPath = Get-Command python.exe -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($onPath -and $onPath.Source) {
        $candidates.Add((Join-Path (Split-Path -Parent $onPath.Source) "pythonw.exe"))
    }

    foreach ($c in $candidates) {
        if (-not $c) { continue }
        if ($c -like "*\WindowsApps\*") { continue }
        if (Test-Path -LiteralPath $c) { return $c }
    }

    throw ("pythonw.exe not found. Checked the Python registry entries, C:\Anaconda, " +
           "C:\Miniconda3, C:\Python3*, %LOCALAPPDATA%\Programs\Python and PATH. " +
           "Install Python or add its folder to the machine PATH, then re-run.")
}

function Set-TaskSettings {
    param([string]$Name)
    try {
        $task = Get-ScheduledTask -TaskName $Name
        $task.Settings.DisallowStartIfOnBatteries = $false
        $task.Settings.StopIfGoingOnBatteries = $false
        $task.Settings.StartWhenAvailable = $true
        $task.Settings.ExecutionTimeLimit = "PT20M"
        try { $task.Settings.MultipleInstances = "IgnoreNew" } catch {}
        Set-ScheduledTask -TaskName $Name -Settings $task.Settings | Out-Null
    } catch {
        Write-Warning ("extra settings skipped for ${Name}: $_")
    }
}

# ---------------------------------------------------------------- uninstall ---
if ($Uninstall) {
    Assert-Admin
    foreach ($t in @($TaskLogin, $TaskMon, $TaskFix)) {
        schtasks /End /TN $t 2>$null | Out-Null
        schtasks /Delete /TN $t /F 2>$null | Out-Null
    }
    Write-Host "Removed tasks: $TaskLogin, $TaskMon, $TaskFix (if any)"
    Restore-Acl
    Write-Host "Restored normal inheritance; config.json and login.log stay admin-only."
    exit 0
}

# -------------------------------------------------------- permissions only ---
if ($PermissionsOnly) {
    Assert-Admin
    Set-LockedAcl
    Write-Host "Permissions refreshed. No task changes."
    exit 0
}

# --------------------------------------------------------------- validate ----
Assert-Admin

if (-not (Test-Path -LiteralPath $script)) {
    throw "Missing $script"
}

$needConfig = $false
if (-not (Test-Path -LiteralPath $cfg)) {
    Copy-Item -LiteralPath (Join-Path $here "config.example.json") -Destination $cfg
    Write-Host "Created config.json from example. Fill in the account first."
    $needConfig = $true
}

if ($At -notmatch '^([01]?\d|2[0-3]):([0-5]\d)$') {
    throw "-At must be HH:mm (got $At)"
}
$st = ([int]$Matches[1]).ToString("00") + ":" + $Matches[2]

$pyw = Resolve-Pythonw

# pythonw.exe directly: no console window, and the task result reports the real
# exit code. An async wscript/VBS launcher hides the exit code and makes a broken
# run look successful, so it is not used.
$action = '"{0}" "{1}" --once' -f $pyw, $script

Write-Host ("Launcher : " + $action)
Write-Host ("Login    : monthly day 1 at " + $st)
if ($MonitorMinutes -gt 0) {
    Write-Host ("Monitor  : every " + $MonitorMinutes + " min")
}

if ($needConfig) {
    Set-LockedAcl
    Write-Host ""
    Write-Host "config.json still has placeholder credentials. Run:"
    Write-Host "  powershell -ExecutionPolicy Bypass -File .\set_account.ps1"
    exit 1
}

# ------------------------------------------------------------------ tasks ----
foreach ($t in @($TaskLogin, $TaskMon, $TaskFix)) {
    schtasks /End /TN $t 2>$null | Out-Null
    schtasks /Delete /TN $t /F 2>$null | Out-Null
}

# /RU SYSTEM: non-interactive, never needs a logged-on session, never flashes.
schtasks /Create /F /TN $TaskLogin /TR $action /SC MONTHLY /D 1 /ST $st /RU SYSTEM | Out-Null
if ($LASTEXITCODE -ne 0) { throw "create $TaskLogin failed (exit $LASTEXITCODE)" }
Set-TaskSettings -Name $TaskLogin

if ($MonitorMinutes -gt 0) {
    schtasks /Create /F /TN $TaskMon /TR $action /SC MINUTE /MO $MonitorMinutes /RU SYSTEM | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "create $TaskMon failed (exit $LASTEXITCODE)" }
    Set-TaskSettings -Name $TaskMon
}

# --------------------------------------------------------------- fix task ----
if ($WithFixTask) {
    $fix = Join-Path $here "fix_ipv6_admin.ps1"
    if (Test-Path -LiteralPath $fix) {
        $ps = Join-Path $env:WINDIR "System32\WindowsPowerShell\v1.0\powershell.exe"
        $fixTr = '"{0}" -NoProfile -ExecutionPolicy Bypass -File "{1}"' -f $ps, $fix
        schtasks /Create /F /TN $TaskFix /TR $fixTr /SC ONSTART /DELAY 0000:30 /RU SYSTEM /RL HIGHEST | Out-Null

        if ($LASTEXITCODE -eq 0) {
            Set-TaskSettings -Name $TaskFix
            Write-Host ("FixTask  : " + $TaskFix + " (SYSTEM, 30s after boot + on demand)")
        } else {
            Write-Warning "fix task creation failed"
        }
    } else {
        Write-Warning "fix_ipv6_admin.ps1 not found, fix task skipped"
    }
}

# ------------------------------------------------------------------- acl -----
Set-LockedAcl

Write-Host ""
Write-Host "Installed."
Write-Host ("  pythonw  : " + $pyw)
Write-Host "  Run now  : schtasks /Run /TN XidianNetworkAutoLogin"
Write-Host "  Status   : python .\auto_login.py --status   (elevated shell)"
Write-Host "  Change   : powershell -ExecutionPolicy Bypass -File .\set_account.ps1"
Write-Host "  Remove   : powershell -ExecutionPolicy Bypass -File .\install.ps1 -Uninstall"
