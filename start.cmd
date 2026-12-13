@echo off
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0start.ps1" %*
if errorlevel 1 (pause & exit /b 1)
if not defined TL_PORT set TL_PORT=8887
start "" "http://127.0.0.1:%TL_PORT/"
