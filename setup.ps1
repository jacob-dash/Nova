# One-time setup. Installs everything outside OneDrive, in %LOCALAPPDATA%\waifu.
$ErrorActionPreference = 'Stop'
$root   = Join-Path $env:LOCALAPPDATA 'waifu'
$venv   = Join-Path $root 'venv'
$py     = Join-Path $venv 'Scripts\python.exe'
New-Item -ItemType Directory -Force $root | Out-Null

if (-not (Test-Path $py)) {
    Write-Host 'Creating Python environment...'
    python -m venv $venv
}
Write-Host 'Installing Python packages...'
& $py -m pip install --quiet --upgrade pip
& $py -m pip install --quiet -r (Join-Path $PSScriptRoot 'requirements.txt')
if ($LASTEXITCODE -ne 0) { throw 'pip install failed' }

Write-Host 'Setup complete. Start her with run.bat'
