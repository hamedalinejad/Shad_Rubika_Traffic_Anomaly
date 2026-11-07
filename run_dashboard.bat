@echo off
setlocal
cd /d "%~dp0"
set "PY=python"
if exist "%~dp0bin\python\python.exe" set "PY=%~dp0bin\python\python.exe"
if exist "%~dp0bin\Python\python.exe" set "PY=%~dp0bin\Python\python.exe"
if "%DASHBOARD_HOST%"=="" set "DASHBOARD_HOST=127.0.0.1"
if "%DASHBOARD_PORT%"=="" set "DASHBOARD_PORT=8765"
echo Starting dashboard with %PY%
echo Host=%DASHBOARD_HOST%  Port=%DASHBOARD_PORT%
if "%DASHBOARD_HOST%"=="127.0.0.1" echo Local-only binding. Use 0.0.0.0 only with API token and HTTPS origin.
"%PY%" "%~dp0run_dashboard.py" --host %DASHBOARD_HOST% --port %DASHBOARD_PORT%
set "RC=%ERRORLEVEL%"
echo.
if not "%RC%"=="0" echo ERROR: Dashboard exited with code %RC%.
echo Dashboard process ended. This window will stay open so the exit reason remains visible.
pause
exit /b %RC%
