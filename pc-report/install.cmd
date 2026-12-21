@echo off
rem Double-click installer for the Sphere PC reporter: asks for admin rights, a name for this PC and the API key.
net session >nul 2>&1
if errorlevel 1 (
  powershell -NoProfile -Command "Start-Process -Verb RunAs -FilePath '%~f0'"
  exit /b
)
set /p LABEL=Name for this PC on the status page (letters, digits, space, dot, dash; max 24):
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup-pc-report.ps1" -Label "%LABEL%"
pause
