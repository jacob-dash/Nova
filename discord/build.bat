@echo off
rem Builds nova-bridge.exe, the Rust program that is the Discord bridge (src\),
rem and puts it where it is run from: %LOCALAPPDATA%\waifu\discord-bridge.
rem The build's own files go there too (target\), outside OneDrive and outside
rem the repository. Needs Rust (https://rustup.rs). Run it again after editing
rem anything in src\; stop the bridge first, or the copy at the end fails.
setlocal
set "DEPS=%LOCALAPPDATA%\waifu\discord-bridge"
if not exist "%DEPS%" mkdir "%DEPS%"
where cargo >nul 2>&1
if errorlevel 1 (echo Rust is not installed: get it from https://rustup.rs and run this again. & exit /b 1)
set "CARGO_TARGET_DIR=%DEPS%\target"
pushd "%~dp0"
cargo build --release
if errorlevel 1 (popd & exit /b 1)
popd
copy /y "%DEPS%\target\release\nova-bridge.exe" "%DEPS%\nova-bridge.exe" >nul
if errorlevel 1 (echo Built, but nova-bridge.exe is in use: stop the bridge and run this again. & exit /b 1)
echo Built %DEPS%\nova-bridge.exe
