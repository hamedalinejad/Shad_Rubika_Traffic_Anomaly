@echo off
setlocal
cd /d "%~dp0"

REM Fixed path for SDM TT Monitor (requested)
set "TT_SCRIPT=e:\SDM_TT_Monitor\tt_monitor-v76.py"
set "TT_DIR=e:\SDM_TT_Monitor"

if not exist "%TT_SCRIPT%" (
  echo ERROR: Script not found:
  echo   %TT_SCRIPT%
  echo Check the path or drive letter.
  pause
  exit /b 1
)

set "PY="
if exist "%~dp0bin\python\python.exe" set "PY=%~dp0bin\python\python.exe"
if not defined PY if exist "%TT_DIR%\bin\python\python.exe" set "PY=%TT_DIR%\bin\python\python.exe"
if not defined PY set "PY=python"

echo Starting TT Monitor
echo   Script : %TT_SCRIPT%
echo   Python : %PY%
echo   Workdir: %TT_DIR%
echo.

cd /d "%TT_DIR%"
"%PY%" "%TT_SCRIPT%" %*
set "EC=%ERRORLEVEL%"
if not "%EC%"=="0" (
  echo.
  echo TT Monitor exited with code %EC%
  pause
)
endlocal & exit /b %EC%
