@echo off
setlocal
set "PROJECT_ROOT=%~dp0.."
for %%I in ("%PROJECT_ROOT%") do set "PROJECT_ROOT=%%~fI"
pushd "%PROJECT_ROOT%" || (
  echo ERROR: Cannot enter project root: "%PROJECT_ROOT%"
  pause
  exit /b 1
)
echo ============================================
echo  Formula V4 Shad/Rubika Collector
echo ============================================
echo Project root: %CD%
set "PY="
if exist "%PROJECT_ROOT%\bin\python\python.exe" set "PY=%PROJECT_ROOT%\bin\python\python.exe"
if exist "%PROJECT_ROOT%\bin\Python\python.exe" set "PY=%PROJECT_ROOT%\bin\Python\python.exe"
if not defined PY set "PY=python"
echo Using Python: %PY%
if not exist "%PROJECT_ROOT%\collector_v4\__init__.py" (
  echo ERROR: Formula V4 package is missing:
  echo   "%PROJECT_ROOT%\collector_v4\__init__.py"
  echo Copy the complete collector_v4 folder from the baseline-v4 branch.
  pause
  popd
  exit /b 1
)
if not exist "%PROJECT_ROOT%\collector_v4\collector.py" (
  echo ERROR: Formula V4 collector entry point is missing:
  echo   "%PROJECT_ROOT%\collector_v4\collector.py"
  pause
  popd
  exit /b 1
)
set "PYTHONPATH=%PROJECT_ROOT%;%PYTHONPATH%"
echo Validating Formula V4 registry and source query templates...
"%PY%" -m collector_v4.collector --check
if errorlevel 1 (
  echo ERROR: Formula V4 local configuration validation failed.
  echo Fix collector_v4\registry.json and its query files before starting the loop.
  pause
  popd
  exit /b 1
)
:run_collector
"%PY%" "%PROJECT_ROOT%\collector_v4\collector.py" --loop
set "RC=%ERRORLEVEL%"
echo.
if "%RC%"=="0" goto :collector_stopped
if "%RC%"=="130" goto :collector_stopped
if "%RC%"=="-1073741510" goto :collector_stopped
echo ERROR: Formula V4 collector exited with code %RC%.
echo Restarting Formula V4 collector in 10 seconds...
timeout /t 10 /nobreak >nul
goto :run_collector

:collector_stopped
echo Formula V4 collector stopped. Window remains open for diagnostics.
pause
popd
exit /b %RC%
