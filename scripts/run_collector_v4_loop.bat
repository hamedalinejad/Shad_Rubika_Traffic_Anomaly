@echo off
setlocal
cd /d "%~dp0.."
echo ============================================
echo  Formula V4 Shad/Rubika Collector
echo ============================================
echo Working directory: %CD%
set "PY="
if exist "bin\python\python.exe" set "PY=bin\python\python.exe"
if exist "bin\Python\python.exe" set "PY=bin\Python\python.exe"
if not defined PY set "PY=python"
echo Using: %PY%
if not exist "collector_v4\collector.py" (
  echo ERROR: collector_v4 package is missing.
  pause
  exit /b 1
)
"%PY%" -m collector_v4.collector --loop
set "RC=%ERRORLEVEL%"
echo.
if not "%RC%"=="0" echo ERROR: Formula V4 collector exited with code %RC%.
echo Formula V4 collector stopped. Window remains open for diagnostics.
pause
exit /b %RC%
