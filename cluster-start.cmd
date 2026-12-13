@echo off
cd /d "%~dp0"
powershell.exe -NoProfile -File "%~dp0cluster.ps1" start
if errorlevel 1 pause
