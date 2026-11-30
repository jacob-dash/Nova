# Install Nova's browser, UI Automation and MCP clients in her existing environment.
$ErrorActionPreference = 'Stop'
$novaPython = Join-Path $env:LOCALAPPDATA 'waifu\venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $novaPython)) { throw 'Run setup.ps1 first to create Nova''s environment.' }
& $novaPython -m pip install -r (Join-Path $PSScriptRoot 'requirements-tools.txt')
if ($LASTEXITCODE -ne 0) { throw 'Tool dependency installation failed' }
& $novaPython -m playwright install chromium
if ($LASTEXITCODE -ne 0) { throw 'Chromium installation failed' }
Write-Host 'Nova tools installed. Restart Nova to load the new plugins.'
