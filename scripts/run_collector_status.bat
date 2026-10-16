@echo off
setlocal
cd /d "%~dp0.."
echo Working directory: %CD%

set "PY="
if exist "bin\python\python.exe" set "PY=bin\python\python.exe"
if exist "bin\Python\python.exe" set "PY=bin\Python\python.exe"
if not defined PY set "PY=python"

echo Using: %PY%
if not exist "collector\__init__.py" (
  echo ERROR: collector package not found. Wrong folder?
  pause
  exit /b 1
)
"%PY%" run_collector.py status
if errorlevel 1 pause

echo.
pause
