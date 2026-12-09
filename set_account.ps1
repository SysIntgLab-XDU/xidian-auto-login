# Run from an elevated PowerShell. Any local administrator can use this script.
# The password is entered interactively and is never accepted as a command-line argument.
[CmdletBinding()]
param(
    [string]$Username,
    [string]$UserType
)

$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$cfgPath = Join-Path $here "config.json"
$examplePath = Join-Path $here "config.example.json"

function Read-TextValue([string]$Prompt) {
    Write-Host $Prompt -NoNewline
    return $Host.UI.ReadLine()
}

function Read-SecretValue([string]$Prompt) {
    Write-Host $Prompt -NoNewline
    $secure = New-Object Security.SecureString
    while ($true) {
        $key = $Host.UI.RawUI.ReadKey("NoEcho,IncludeKeyDown")
        if ($key.VirtualKeyCode -eq 13) { break }
        if ($key.VirtualKeyCode -eq 8) {
            if ($secure.Length -gt 0) {
                $secure.RemoveAt($secure.Length - 1)
                Write-Host "`b `b" -NoNewline
            }
            continue
        }
        if ($key.Character -and [int]$key.Character -ge 32) {
            $secure.AppendChar($key.Character)
            Write-Host "*" -NoNewline
        }
    }
    Write-Host ""
    return $secure
}

$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = New-Object Security.Principal.WindowsPrincipal($identity)
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw "Please run this script from an elevated Administrator PowerShell."
}

if (-not (Test-Path -LiteralPath $cfgPath)) {
    Copy-Item -LiteralPath $examplePath -Destination $cfgPath
}
$config = Get-Content -LiteralPath $cfgPath -Raw -Encoding UTF8 | ConvertFrom-Json

if (-not $Username) {
    $Username = Read-TextValue "Campus username (without @operator)"
}
$Username = $Username.Trim()
if (-not $Username) { throw "Username cannot be empty." }

if (-not $PSBoundParameters.ContainsKey("UserType")) {
    $currentType = ""
    if ($config.PSObject.Properties.Name -contains "user_type") {
        $currentType = [string]$config.user_type
    }
    $prompt = "Operator suffix (Enter=keep, '-'=clear, current=$currentType)"
    $enteredType = Read-TextValue $prompt
    if ($enteredType -eq "-") {
        $UserType = ""
    } elseif ($enteredType) {
        $UserType = $enteredType.Trim().TrimStart("@")
    } else {
        $UserType = $currentType
    }
}

$securePassword = Read-SecretValue "Campus password (hidden input)"
$bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($securePassword)
try {
    $password = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)
} finally {
    [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
}
if (-not $password) { throw "Password cannot be empty." }

$config.PSObject.Properties.Remove("username")
$config.PSObject.Properties.Remove("password")
$config.PSObject.Properties.Remove("user_type")
$config | Add-Member -NotePropertyName username -NotePropertyValue $Username
$config | Add-Member -NotePropertyName password -NotePropertyValue $password
$config | Add-Member -NotePropertyName user_type -NotePropertyValue $UserType

$json = $config | ConvertTo-Json -Depth 10
$tempPath = $cfgPath + ".tmp"
[IO.File]::WriteAllText($tempPath, $json + [Environment]::NewLine, (New-Object Text.UTF8Encoding($false)))
Move-Item -LiteralPath $tempPath -Destination $cfgPath -Force
$password = $null

# Restrict the whole project, including the new config and logs, to admins + SYSTEM.
& (Join-Path $here "install.ps1") -PermissionsOnly
Write-Host "Account updated. The next monitor run will use it; no task recreation is needed."
Write-Host "Verify manually: python auto_login.py --once --no-ipv6"
