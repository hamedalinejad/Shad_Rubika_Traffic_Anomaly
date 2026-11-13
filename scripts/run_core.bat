@echo off
setlocal
set "PYTHONIOENCODING=utf-8:backslashreplace"
cd /d "%~dp0.."
echo Working directory: %CD%
set "PY="
if exist "bin\python\python.exe" set "PY=bin\python\python.exe"
if exist "bin\Python\python.exe" set "PY=bin\Python\python.exe"
if not defined PY set "PY=python"
echo Using: %PY%
echo Starting Core loop...
"%PY%" run_core.py loop
set "RC=%ERRORLEVEL%"
echo [%date% %time%] Core launcher observed exit_code=%RC%>> "data\logs\core.log"
echo Core exit code: %RC%
echo.
if not "%RC%"=="0" echo ERROR: Core loop exited with code %RC%.
echo Core log: data\logs\core.log
echo Crash report: data\logs\core-crash.log
echo Native fault log: data\logs\core-faulthandler.log
echo Core process ended. This window will stay open so the exit reason remains visible.
pause
exit /b %RC%
