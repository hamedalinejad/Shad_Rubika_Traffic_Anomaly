@echo off
setlocal
cd /d "%~dp0"

echo ============================================
echo  Launch canonical services
echo ============================================
echo.

if exist "%~dp0scripts\run_collector_loop.bat" (
  echo [1/3] Collector loop...
  start "Collector Loop" cmd.exe /d /k ""%~dp0scripts\run_collector_loop.bat""
) else (
  echo [1/3] scripts\run_collector_loop.bat not found
)

if exist "%~dp0scripts\run_core.bat" (
  echo [2/3] Core loop...
  start "Core Loop" cmd.exe /d /k ""%~dp0scripts\run_core.bat""
) else (
  echo [2/3] scripts\run_core.bat not found
)

if exist "%~dp0run_dashboard.bat" (
  echo [3/3] Dashboard...
  start "Dashboard" cmd.exe /d /k ""%~dp0run_dashboard.bat""
) else (
  echo [3/3] run_dashboard.bat not found
)

echo.
echo Three service windows opened. Close a window to stop that service.
endlocal
