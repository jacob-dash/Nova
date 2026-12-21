# Installs the Sphere PC reporter on this PC (run it here, in an elevated PowerShell).
#
#   powershell -ExecutionPolicy Bypass -File setup-pc-report.ps1 -Label "OMEN"
#
# Asks for a sphere API key (make one in the portal at auth.spherein.space; any scope will do, the key only
# has to be valid), stores it encrypted for this machine, copies sphere-pc-report.ps1 to
# %ProgramData%\sphere-pc-report, and registers the task SpherePcReport (runs as SYSTEM at startup, so it
# reports whoever is signed in or not; restarted if it stops). Then it sends one report and shows the answer.
#
#   -Url      where the status page is (default https://status.spherein.space)
#   -KeyFile  read the key from this file instead of asking (for unattended installs); the file is deleted after
#   -Remove   stops and removes the task and the folder
param([string]$Label = $env:COMPUTERNAME, [string]$Url = 'https://status.spherein.space', [string]$KeyFile = '',
      [switch]$Remove)
$ErrorActionPreference = 'Stop'
$home_ = Join-Path $env:ProgramData 'sphere-pc-report'
$task = 'SpherePcReport'

$admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $admin) { throw 'Run this from an elevated PowerShell (Run as administrator).' }

if ($Remove) {
    if (Get-ScheduledTask -TaskName $task -ErrorAction SilentlyContinue) {
        Stop-ScheduledTask -TaskName $task -ErrorAction SilentlyContinue
        Unregister-ScheduledTask -TaskName $task -Confirm:$false
    }
    if (Test-Path $home_) { Remove-Item $home_ -Recurse -Force }
    Write-Host 'Removed.'
    exit
}

if ($Label -notmatch '^[A-Za-z0-9][A-Za-z0-9 ._-]{0,23}$') {
    throw 'The label is what the status page calls this PC: 1-24 letters, digits, space, dot, dash or underscore.'
}

New-Item -ItemType Directory -Force $home_ | Out-Null
# Only SYSTEM and Administrators may read the folder (the key is in it).
$acl = New-Object Security.AccessControl.DirectorySecurity
$acl.SetAccessRuleProtection($true, $false)
foreach ($who in 'S-1-5-18', 'S-1-5-32-544') {
    $sid = New-Object Security.Principal.SecurityIdentifier $who
    $acl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule $sid, 'FullControl', 'ContainerInherit,ObjectInherit', 'None', 'Allow'))
}
Set-Acl $home_ $acl

if ($KeyFile) {
    $plain = (Get-Content -LiteralPath $KeyFile -Raw).Trim()
    Remove-Item -LiteralPath $KeyFile -Force
} else {
    $secure = Read-Host 'Sphere API key' -AsSecureString
    $plain = [Runtime.InteropServices.Marshal]::PtrToStringBSTR([Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure))
}
if (-not $plain) { throw 'No key given.' }
Add-Type -AssemblyName System.Security
$sealed = [Security.Cryptography.ProtectedData]::Protect([Text.Encoding]::UTF8.GetBytes($plain), $null,
    [Security.Cryptography.DataProtectionScope]::LocalMachine)
[IO.File]::WriteAllBytes((Join-Path $home_ 'key.dat'), $sealed)
$plain = $null

@{ label = $Label; url = $Url } | ConvertTo-Json | Set-Content -Path (Join-Path $home_ 'config.json') -Encoding UTF8
Copy-Item (Join-Path $PSScriptRoot 'sphere-pc-report.ps1') (Join-Path $home_ 'sphere-pc-report.ps1') -Force

$script = Join-Path $home_ 'sphere-pc-report.ps1'
$action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument "-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$script`""
$trigger = New-ScheduledTaskTrigger -AtStartup
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable `
    -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount -RunLevel Highest
if (Get-ScheduledTask -TaskName $task -ErrorAction SilentlyContinue) {
    Stop-ScheduledTask -TaskName $task -ErrorAction SilentlyContinue
    Unregister-ScheduledTask -TaskName $task -Confirm:$false
}
Register-ScheduledTask -TaskName $task -Action $action -Trigger $trigger -Settings $settings -Principal $principal | Out-Null

Write-Host "Sending one report as '$Label'..."
& powershell.exe -NoProfile -ExecutionPolicy Bypass -File $script -Once
Start-ScheduledTask -TaskName $task
Write-Host "Task $task is running; it reports every minute. Log: $home_\report.log"
