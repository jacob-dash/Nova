@echo off
rem Starts Nova's Discord bridge (optional; Nova herself must already be running).
rem The bridge is nova-bridge.exe, a Rust program built from src\ by build.bat;
rem it starts bridge.mjs (Node) only for the length of a call. Its program,
rem packages, log and settings file live in %LOCALAPPDATA%\waifu, outside
rem OneDrive and outside the repository.  run.bat --selftest  films a test clip
rem without signing in to Discord.
setlocal
set "HOME_DIR=%LOCALAPPDATA%\waifu"
set "DEPS=%HOME_DIR%\discord-bridge"
if not exist "%DEPS%" mkdir "%DEPS%"
fc /b "%~dp0package.json" "%DEPS%\package.json" >nul 2>&1
if errorlevel 1 goto install
if not exist "%~dp0package-lock.json" goto installed
fc /b "%~dp0package-lock.json" "%DEPS%\package-lock.json" >nul 2>&1
if errorlevel 1 goto install
:installed
if not exist "%DEPS%\node_modules" goto install
goto speech

:install
rem With package-lock.json beside this file, exactly the versions it names are
rem installed, each checked against the hash recorded there (npm ci). Without
rem it, whatever is newest within package.json's ranges.
copy /y "%~dp0package.json" "%DEPS%\package.json" >nul
if not exist "%~dp0package-lock.json" goto unlocked
copy /y "%~dp0package-lock.json" "%DEPS%\package-lock.json" >nul
pushd "%DEPS%"
call npm ci --no-fund --no-audit
goto packages
:unlocked
pushd "%DEPS%"
call npm install --no-fund --no-audit
:packages
if errorlevel 1 (popd & del "%DEPS%\package.json" & pause & exit /b 1)
popd

:speech
rem Fast speech recognition (stt.py) needs NVIDIA's math libraries: about 1.8 GB,
rem fetched once, only on a PC with an NVIDIA card. Without them the bridge
rem uses Nova's own, slower recognition.
if exist "%DEPS%\cuda" goto settings
where nvidia-smi >nul 2>&1 || goto settings
if not exist "%HOME_DIR%\venv\Scripts\python.exe" goto settings
echo Fetching the libraries for fast speech recognition (once, about 1.8 GB)...
"%HOME_DIR%\venv\Scripts\python.exe" -m pip install --quiet --disable-pip-version-check --no-deps --target "%DEPS%\cuda" nvidia-cublas-cu12==12.9.2.10 "nvidia-cudnn-cu12>=9,<10"
if errorlevel 1 (rmdir /s /q "%DEPS%\cuda" 2>nul & echo That failed; carrying on without it.)

:settings
rem The voice check (speaker.py: answer only the owner's voice) needs a small
rem package and a 26 MB model, fetched once. Without them it cannot run.
if exist "%DEPS%\voice\wespeaker_en_voxceleb_resnet34_LM.onnx" if exist "%DEPS%\voice\sherpa_onnx" goto env
if not exist "%HOME_DIR%\venv\Scripts\python.exe" goto env
echo Fetching the voice check (once, about 60 MB)...
"%HOME_DIR%\venv\Scripts\python.exe" -m pip install --quiet --disable-pip-version-check --no-deps --target "%DEPS%\voice" sherpa-onnx==2.0.3 sherpa-onnx-core==2.0.3
if errorlevel 1 echo That failed; carrying on without it.
curl -sSfL -o "%DEPS%\voice\wespeaker_en_voxceleb_resnet34_LM.onnx" "https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/wespeaker_en_voxceleb_resnet34_LM.onnx"
if errorlevel 1 (del "%DEPS%\voice\wespeaker_en_voxceleb_resnet34_LM.onnx" 2>nul & echo Could not fetch the voice model; carrying on without it. & goto env)
rem The model decides whose voice is answered, so only the known file is kept:
rem its SHA-256 must be the one below (26,530,550 bytes).
certutil -hashfile "%DEPS%\voice\wespeaker_en_voxceleb_resnet34_LM.onnx" SHA256 | findstr /i /c:"e9848563da86f263117134dfd7ad63c92355b37de492b55e325400c9d9c39012" >nul
if errorlevel 1 (
    del "%DEPS%\voice\wespeaker_en_voxceleb_resnet34_LM.onnx" 2>nul
    echo The voice model that was fetched is not the expected file: its SHA-256 differs. It was deleted.
    pause
    exit /b 1
)

:env
if not exist "%HOME_DIR%\discord.env" (
    copy "%~dp0discord.env.example" "%HOME_DIR%\discord.env" >nul
    echo Created %HOME_DIR%\discord.env - fill it in, then run this again.
    notepad "%HOME_DIR%\discord.env"
    exit /b 0
)
rem The program itself: built once here, and again by build.bat after an edit.
if not exist "%DEPS%\nova-bridge.exe" call "%~dp0build.bat"
if not exist "%DEPS%\nova-bridge.exe" goto node
set "NOVA_DISCORD_DIR=%~dp0."
"%DEPS%\nova-bridge.exe" %*
if errorlevel 1 pause
exit /b

:node
rem No Rust on this PC: bridge.mjs on its own is still the whole bridge.
echo Running the bridge with Node alone (install Rust and run build.bat for the lighter one).
node "%~dp0bridge.mjs" %*
if errorlevel 1 pause
