@echo off
cd /d "%~dp0"
if not exist "%LOCALAPPDATA%\waifu\venv\Scripts\python.exe" (
    powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup.ps1" || (pause & exit /b 1)
)
"%LOCALAPPDATA%\waifu\venv\Scripts\python.exe" -m app.server %*
if errorlevel 1 pause
