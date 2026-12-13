@echo off
setlocal
set "PYTHON=%~dp0.venv\Scripts\python.exe"
if not exist "%PYTHON%" (
    echo Missing .venv. Follow the Python setup in docs\deployment.md. 1>&2
    exit /b 1
)
"%PYTHON%" -B "%~dp0cluster.py" start
exit /b %errorlevel%
