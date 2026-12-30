@echo off
rem Local developer launcher (dev-build branch). Marks the windows as DEV.
rem Interpreter: OPENWHISPER_DEV_VENV, else C:\venvs\openwhisper, else .venv.

setlocal
set "REPO=%~dp0.."
set "OPENWHISPER_DEV_BUILD=1"
if not defined OPENWHISPER_DEV_VENV set "OPENWHISPER_DEV_VENV=C:\venvs\openwhisper"
set "PYTHONW=%OPENWHISPER_DEV_VENV%\Scripts\pythonw.exe"
if not exist "%PYTHONW%" set "PYTHONW=%REPO%\.venv\Scripts\pythonw.exe"

if not exist "%PYTHONW%" (
    echo [openwhisper-dev] No Python environment found.
    exit /b 1
)

cd /d "%REPO%"
start "" "%PYTHONW%" "%REPO%\main.py" %*
endlocal
