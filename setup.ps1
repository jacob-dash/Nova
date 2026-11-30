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
foreach ($name in 'kokoro-v1.0.onnx', 'voices-v1.0.bin') {
    $file = Join-Path $models $name
    if (-not (Test-Path $file)) {
        Write-Host "Downloading $name..."
        try {
            Invoke-WebRequest -UseBasicParsing -OutFile "$file.part" `
                "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/$name"
            Move-Item -Force "$file.part" $file
        } catch {
            Remove-Item -Force -ErrorAction SilentlyContinue "$file.part"
            Write-Warning "Could not download $name ($($_.Exception.Message)). Nova still runs; she has no local fallback voice until setup.ps1 is run again."
        }
    }
}

& (Join-Path $PSScriptRoot 'setup-sherlock.ps1')

Write-Host 'Setup complete. Start her with run.bat'
