@echo off
setlocal EnableExtensions
set "PYTHONIOENCODING=utf-8:backslashreplace"
cd /d "%~dp0.."
echo Working directory: %CD%
set "PY="
if exist "bin\python\python.exe" set "PY=bin\python\python.exe"
if exist "bin\Python\python.exe" set "PY=bin\Python\python.exe"
if not defined PY set "PY=python"
echo Using: %PY%
set /a RESTARTS=0

:CORE_START
echo.
echo [%date% %time%] Starting Core loop (restart_count=%RESTARTS%)...
"%PY%" run_core.py loop
set "RC=%ERRORLEVEL%"
echo [%date% %time%] Core process exited with code %RC%.>> "data\logs\core.log"

if "%RC%"=="130" goto CLEAN_STOP
rem Exit code 0 is not a valid Core loop stop signal; restart it as unexpected.
if "%RC%"=="73" goto LOCK_CONFLICT

rem Unexpected Python/native failure: restart with bounded exponential backoff.
if %RESTARTS% LSS 15 set /a RESTARTS+=1
set /a WAIT=RESTARTS*2
if %WAIT% GTR 30 set "WAIT=30"
echo.
echo WARNING: Core exited unexpectedly (code %RC%).
echo Automatic restart %RESTARTS% in %WAIT% seconds...
echo [%date% %time%] Core auto-restart scheduled code=%RC% wait_seconds=%WAIT% attempt=%RESTARTS%.>> "data\logs\core.log"
timeout /t %WAIT% /nobreak >nul
goto CORE_START

:CLEAN_STOP
echo.
echo Core stopped cleanly by an operator request.
goto SHOW_LOGS

:LOCK_CONFLICT
echo.
echo ERROR: Another Core process already owns the writer lock.
echo Automatic restart is disabled to prevent competing Core instances.
goto SHOW_LOGS

:SHOW_LOGS
echo.
echo Core log: data\logs\core.log
echo Crash report: data\logs\core-crash.log
echo Native fault log: data\logs\core-faulthandler.log
echo.
pause
if "%RC%"=="0" exit /b 0
exit /b %RC%
