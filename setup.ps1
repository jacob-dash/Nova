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

# The local fallback voice (Kokoro, CPU): two model files, about 340 MB.
$models = Join-Path $root 'models'
New-Item -ItemType Directory -Force $models | Out-Null
# Each file must match its SHA-256 (taken from the copies in use since 2026-11),
# so a changed release asset is never loaded.
$expected = @{
    'kokoro-v1.0.onnx' = '7d5df8ecf7d4b1878015a32686053fd0eebe2bc377234608764cc0ef3636a6c5'
    'voices-v1.0.bin'  = 'bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d'
}
foreach ($name in 'kokoro-v1.0.onnx', 'voices-v1.0.bin') {
    $file = Join-Path $models $name
    if (-not (Test-Path $file)) {
        Write-Host "Downloading $name..."
        try {
            Invoke-WebRequest -UseBasicParsing -OutFile "$file.part" `
                "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/$name"
            $hash = (Get-FileHash -Algorithm SHA256 "$file.part").Hash.ToLower()
            if ($hash -ne $expected[$name]) { throw "the download does not match its expected SHA-256 ($hash)" }
            Move-Item -Force "$file.part" $file
        } catch {
            Remove-Item -Force -ErrorAction SilentlyContinue "$file.part"
            Write-Warning "Could not download $name ($($_.Exception.Message)). Nova still runs; she has no local fallback voice until setup.ps1 is run again."
        }
    }
}

& (Join-Path $PSScriptRoot 'setup-sherlock.ps1')

# holehe (!accounts) and maigret (!maigret) each get their own venv, like
# Sherlock, so their pinned dependencies never touch Nova's. Nova runs them
# as separate programs (app/lookups/accounts.py, plugins/sherlock.py).
foreach ($tool in 'holehe', 'maigret') {
    $toolPy = Join-Path $root "$tool-venv\Scripts\python.exe"
    if (-not (Test-Path $toolPy)) {
        Write-Host "Creating the $tool environment..."
        & $py -m venv (Join-Path $root "$tool-venv")
    }
    & $toolPy -m pip install --quiet --disable-pip-version-check --upgrade $tool
    if ($LASTEXITCODE -ne 0) { Write-Warning "Installing $tool failed; !$(if ($tool -eq 'holehe') { 'accounts' } else { 'maigret' }) will say it is not installed." }
}

Write-Host 'Setup complete. Start her with run.bat'
