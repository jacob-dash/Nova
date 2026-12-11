# One-time setup. Installs everything outside OneDrive, in %LOCALAPPDATA%\waifu.
$ErrorActionPreference = 'Stop'
$root   = Join-Path $env:LOCALAPPDATA 'waifu'
$venv   = Join-Path $root 'venv'
$py     = Join-Path $venv 'Scripts\python.exe'
New-Item -ItemType Directory -Force $root | Out-Null

# The lookup tools are held at the versions in use since 2026-12-10, so running this script again
# never brings in whatever was published that day. To update one: read what changed, then put the
# new version (holehe, maigret: from PyPI) or commit (Blackbird, SpiderFoot: checkouts of their
# repositories) here on purpose.
$toolVersions     = @{ holehe = '1.61'; maigret = '0.6.7' }
$blackbirdCommit  = '471ef970b4cd45378de1270c1b2b06687aa158b7'
$spiderfootCommit = '0f815a203afebf05c98b605dba5cf0475a0ee5fd'

# The Python a new environment is made with: 3.13 through the py launcher, else 3.13 in its usual
# folder, else whatever "python" is on PATH (which may be another version, or another Python altogether).
function Get-BasePython {
    if (Get-Command py -ErrorAction SilentlyContinue) {
        try { $found = & py -3.13 -c 'import sys; print(sys.executable)' | Select-Object -Last 1 } catch { $found = $null }
        if ($LASTEXITCODE -eq 0 -and $found) { return "$found".Trim() }
    }
    $usual = Join-Path $env:LOCALAPPDATA 'Programs\Python\Python313\python.exe'
    if (Test-Path -LiteralPath $usual) { return $usual }
    return 'python'
}

# A checkout held at one commit: cloned if it is not there, the commit fetched if it is not in it
# yet, then checked out. Never the branch's newest. $LASTEXITCODE says whether it worked.
function Set-Checkout($folder, $url, $commit) {
    if (-not (Test-Path (Join-Path $folder '.git'))) { git clone --quiet --no-checkout --depth 1 $url $folder }
    git -C $folder rev-parse --quiet --verify "${commit}^{commit}" | Out-Null
    if ($LASTEXITCODE -ne 0) { git -C $folder fetch --quiet --depth 1 origin $commit }
    git -C $folder checkout --quiet --detach $commit
}

if (-not (Test-Path $py)) {
    $base = Get-BasePython
    Write-Host "Creating Python environment with $base..."
    & $base -m venv $venv
    if ($LASTEXITCODE -ne 0) { throw 'Could not create the Python environment' }
}
# The exact set that is known to work (requirements.lock, made with pip freeze) when it is there;
# without it, the ranges in requirements.txt.
$lock = Join-Path $PSScriptRoot 'requirements.lock'
$requirements = if (Test-Path -LiteralPath $lock) { $lock } else { Join-Path $PSScriptRoot 'requirements.txt' }
Write-Host "Installing Python packages from $(Split-Path -Leaf $requirements)..."
& $py -m pip install --quiet --upgrade pip
& $py -m pip install --quiet -r $requirements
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
    & $toolPy -m pip install --quiet --disable-pip-version-check "$tool==$($toolVersions[$tool])"
    if ($LASTEXITCODE -ne 0) { Write-Warning "Installing $tool failed; !$(if ($tool -eq 'holehe') { 'accounts' } else { 'maigret' }) will say it is not installed." }
}

# Blackbird (!blackbird) is not on PyPI: a checkout plus its own venv with its
# pinned requirements. Nova runs it through app/lookups/blackbird_runner.py.
$blackbird = Join-Path $root 'blackbird'
if (Get-Command git -ErrorAction SilentlyContinue) {
    Set-Checkout $blackbird 'https://github.com/p1ngul1n0/blackbird.git' $blackbirdCommit
    if ($LASTEXITCODE -ne 0) { Write-Warning "Blackbird could not be put at commit $blackbirdCommit; it stays as it was." }
    $blackbirdPy = Join-Path $root 'blackbird-venv\Scripts\python.exe'
    if (-not (Test-Path $blackbirdPy)) { & $py -m venv (Join-Path $root 'blackbird-venv') }
    & $blackbirdPy -m pip install --quiet --disable-pip-version-check -r (Join-Path $blackbird 'requirements.txt')
    if ($LASTEXITCODE -ne 0) { Write-Warning 'Installing Blackbird failed; !blackbird will say it is not installed.' }
} else {
    Write-Warning 'git is not installed, so Blackbird was skipped; !blackbird will say it is not installed.'
}

# SpiderFoot (osint_lookup provider "spiderfoot", passive modules only): a
# checkout plus its own venv. Its lxml<5 pin has no Python 3.13 wheel, so that
# one pin is relaxed to lxml 5; everything else installs as pinned. Nova finds
# it here without any config (app/osint.py spiderfoot_paths).
$spiderfoot = Join-Path $root 'spiderfoot'
if (Get-Command git -ErrorAction SilentlyContinue) {
    Set-Checkout $spiderfoot 'https://github.com/smicallef/spiderfoot.git' $spiderfootCommit
    if ($LASTEXITCODE -ne 0) { Write-Warning "SpiderFoot could not be put at commit $spiderfootCommit; it stays as it was." }
    $spiderfootPy = Join-Path $root 'spiderfoot-venv\Scripts\python.exe'
    if (-not (Test-Path $spiderfootPy)) { & $py -m venv (Join-Path $root 'spiderfoot-venv') }
    $req = Join-Path $env:TEMP 'nova-spiderfoot-requirements.txt'
    (Get-Content (Join-Path $spiderfoot 'requirements.txt')) -replace '^lxml.*', 'lxml>=5.3,<6' | Set-Content -Encoding ascii $req
    & $spiderfootPy -m pip install --quiet --disable-pip-version-check --prefer-binary -r $req
    if ($LASTEXITCODE -ne 0) { Write-Warning 'Installing SpiderFoot failed; the spiderfoot provider will say it is not installed.' }
    Remove-Item -Force -ErrorAction SilentlyContinue $req
} else {
    Write-Warning 'git is not installed, so SpiderFoot was skipped.'
}

Write-Host 'Setup complete. Start her with run.bat'
