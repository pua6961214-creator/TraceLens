@echo off
cd /d "%~dp0"
powershell.exe -NoProfile -File "%~dp0cluster.ps1" stop
if errorlevel 1 pause
