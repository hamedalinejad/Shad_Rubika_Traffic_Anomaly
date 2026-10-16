@echo off
setlocal
cd /d "%~dp0.."
echo Working directory: %CD%
if not exist "collector\__init__.py" (
  echo ERROR: collector package not found. Wrong folder?
  pause
  exit /b 1
)
python run_collector.py loop
if errorlevel 1 pause
