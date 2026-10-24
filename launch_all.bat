@echo off
setlocal
cd /d "%~dp0"

echo ============================================
echo  Launch services
echo ============================================
echo.

REM 1) Web dashboard (this project)
if exist "%~dp0run_dashboard.bat" (
  echo [1/2] Starting web dashboard...
  start "TrafficWatch Dashboard" cmd /k "%~dp0run_dashboard.bat"
) else (
  echo [1/2] run_dashboard.bat not found — skip
)

REM 2) TT Monitor from fixed path
set "TT_SCRIPT=e:\SDM_TT_Monitor\tt_monitor-v76.py"
if exist "%TT_SCRIPT%" (
  echo [2/2] Starting TT Monitor from e:\SDM_TT_Monitor\...
  start "SDM TT Monitor" cmd /k "%~dp0run_tt_monitor.bat"
) else (
  echo [2/2] TT Monitor script not found: %TT_SCRIPT%
)

echo.
echo Windows opened. Close each window to stop that service.
endlocal
