@echo off
rem Builds nova-monitor.exe (docs\monitor.md) and puts it where it is run from:
rem %LOCALAPPDATA%\waifu\monitor. The build's own files go there too (target\),
rem outside the repository. Needs Rust (https://rustup.rs). A running copy is
rem renamed first, so it goes on until its keeper starts the new one.
setlocal
set "DEPS=%LOCALAPPDATA%\waifu\monitor"
if not exist "%DEPS%" mkdir "%DEPS%"
where cargo >nul 2>&1
if errorlevel 1 (echo Rust is not installed: get it from https://rustup.rs and run this again. & exit /b 1)
set "CARGO_TARGET_DIR=%DEPS%\target"
pushd "%~dp0"
for /f %%c in ('git rev-parse --short^=10 HEAD') do set "NOVA_MONITOR_COMMIT=%%c"
set "NOVA_MONITOR_DIRTY=0"
git diff --quiet HEAD -- . || set "NOVA_MONITOR_DIRTY=1"
cargo build --release
if errorlevel 1 (popd & exit /b 1)
popd
del /q "%DEPS%\nova-monitor.old*.exe" >nul 2>&1
if exist "%DEPS%\nova-monitor.exe" ren "%DEPS%\nova-monitor.exe" "nova-monitor.old%RANDOM%.exe"
copy /y "%DEPS%\target\release\nova-monitor.exe" "%DEPS%\nova-monitor.exe" >nul
if errorlevel 1 (echo Built, but nova-monitor.exe could not be put in place. & exit /b 1)
echo Built %DEPS%\nova-monitor.exe
