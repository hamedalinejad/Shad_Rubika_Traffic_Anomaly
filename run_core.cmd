@echo off
setlocal
cd /d "%~dp0"

if exist "bin\python\python.exe" (
  "bin\python\python.exe" "%~dp0run_core.py" %*
  exit /b %ERRORLEVEL%
)

where python >nul 2>nul
if %ERRORLEVEL%==0 (
  python "%~dp0run_core.py" %*
  exit /b %ERRORLEVEL%
)

echo [FATAL] No portable Python at bin\python\python.exe and no python on PATH.
exit /b 1
