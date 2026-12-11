# Install Sherlock separately from Nova's voice dependencies, and expose it in cmd.
$ErrorActionPreference = 'Stop'
$root = Join-Path $env:LOCALAPPDATA 'waifu'
$venv = Join-Path $root 'sherlock-venv'
$py = Join-Path $venv 'Scripts\python.exe'
$bin = Join-Path $root 'bin'
if (-not (Test-Path -LiteralPath $py)) {
    # The Python the environment is made with, as in setup.ps1: 3.13 through the py launcher, else
    # 3.13 in its usual folder, else whatever "python" is on PATH.
    $base = 'python'
    $usual = Join-Path $env:LOCALAPPDATA 'Programs\Python\Python313\python.exe'
    $found = $null
    if (Get-Command py -ErrorAction SilentlyContinue) {
        try { $found = & py -3.13 -c 'import sys; print(sys.executable)' | Select-Object -Last 1 } catch { $found = $null }
        if ($LASTEXITCODE -ne 0) { $found = $null }
    }
    if ($found) { $base = "$found".Trim() } elseif (Test-Path -LiteralPath $usual) { $base = $usual }
    Write-Host "Creating the Sherlock environment with $base..."
    & $base -m venv $venv
    if ($LASTEXITCODE -ne 0) { throw 'Could not create Sherlock environment' }
}
& $py -m pip install --disable-pip-version-check 'sherlock-project==0.16.2'
if ($LASTEXITCODE -ne 0) { throw 'Sherlock installation failed' }
New-Item -ItemType Directory -Force -Path $bin | Out-Null
@'
@echo off
"%LOCALAPPDATA%\waifu\sherlock-venv\Scripts\python.exe" -m sherlock_project %*
exit /b %errorlevel%
'@ | Set-Content -LiteralPath (Join-Path $bin 'sherlock.cmd') -Encoding Ascii

# Use the registry API: setx can truncate an existing PATH.
$userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
if ($bin -notin ($userPath -split ';')) {
    [Environment]::SetEnvironmentVariable('Path', ($userPath.TrimEnd(';') + ';' + $bin), 'User')
}
$env:Path = $env:Path + ';' + $bin
# Tell Explorer so newly opened cmd windows inherit the new PATH.
if (-not ('SherlockPathBroadcast' -as [type])) {
    Add-Type @'
using System;
using System.Runtime.InteropServices;
public static class SherlockPathBroadcast {
    [DllImport("user32.dll", CharSet = CharSet.Auto, SetLastError = true)]
    public static extern IntPtr SendMessageTimeout(IntPtr hwnd, uint msg,
        UIntPtr wParam, string lParam, uint flags, uint timeout, out UIntPtr result);
}
'@
}
$broadcastResult = [UIntPtr]::Zero
[void][SherlockPathBroadcast]::SendMessageTimeout([IntPtr]0xffff, 0x1a,
    [UIntPtr]::Zero, 'Environment', 2, 5000, [ref]$broadcastResult)
& $py -m sherlock_project --version
if ($LASTEXITCODE -ne 0) { throw 'Sherlock verification failed' }
Write-Host 'Sherlock is ready. In a new cmd window: sherlock USERNAME'
