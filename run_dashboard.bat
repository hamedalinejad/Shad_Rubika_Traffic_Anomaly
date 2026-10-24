@echo off
setlocal
cd /d "%~dp0"

REM Portable Python under bin\python if present, else system python
set "PY=python"
if exist "%~dp0bin\python\python.exe" set "PY=%~dp0bin\python\python.exe"

REM Defaults (override before calling if needed)
if "%DASHBOARD_HOST%"=="" set "DASHBOARD_HOST=0.0.0.0"
if "%DASHBOARD_PORT%"=="" set "DASHBOARD_PORT=8765"

echo Starting dashboard with %PY%
echo Host=%DASHBOARD_HOST%  Port=%DASHBOARD_PORT%
"%PY%" "%~dp0run_dashboard.py" --host %DASHBOARD_HOST% --port %DASHBOARD_PORT%
endlocal
