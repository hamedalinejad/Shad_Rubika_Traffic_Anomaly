@echo off
setlocal
cd /d "%~dp0"

echo ============================================
echo  Launch canonical services
echo ============================================
echo.

set "PY="
if exist "bin\python\python.exe" set "PY=bin\python\python.exe"
if exist "bin\Python\python.exe" set "PY=bin\Python\python.exe"
if not defined PY set "PY=python"

echo [1/4] Formula V4 Shad/Rubika collector loop...
start "Formula V4 Shad/Rubika Collector" cmd.exe /d /k ""%~dp0scripts\run_collector_v4_loop.bat""

echo [2/4] Legacy collector loop (other dashboards and current Bus/Core pipeline)...
start "Collector Loop" cmd.exe /d /k ""%~dp0scripts\run_collector_loop.bat""

echo.
echo Waiting for the complete Collector Bus Registry schema...
set "BUS_READY="
for /L %%I in (1,1,90) do (
  "%PY%" -c "import json,sqlite3,pathlib,sys; c=json.load(open('config/collector.json',encoding='utf-8')); raw=(c.get('bus') or {}).get('sqlite_path') or 'data/bus/points.sqlite'; p=pathlib.Path(raw); p=p if p.is_absolute() else pathlib.Path.cwd()/p; expected={str(x.get('bus_table') or '').casefold() for x in c.get('series',[]) if isinstance(x,dict) and x.get('enabled') is True and x.get('bus_table')}; con=sqlite3.connect(p.resolve().as_uri()+'?mode=ro',uri=True,timeout=1); actual={str(x[0]).casefold() for x in con.execute('SELECT name FROM sqlite_master')}; con.close(); sys.exit(0 if expected and expected.issubset(actual) else 1)" >nul 2>&1
  if not errorlevel 1 (
    set "BUS_READY=1"
    goto :bus_ready
  )
  timeout /t 1 /nobreak >nul
)

:bus_ready
if defined BUS_READY (
  echo Collector Bus Registry is ready. Starting Core.
) else (
  echo WARNING: Bus schema was not ready after 90 seconds.
  echo Core will start and retry; inspect the Collector window if this persists.
)

if exist "%~dp0scripts\run_core.bat" (
  echo [3/4] Core loop...
  start "Core Loop" cmd.exe /d /k ""%~dp0scripts\run_core.bat""
) else (
  echo [2/3] scripts\run_core.bat not found
)

if exist "%~dp0run_dashboard.bat" (
  echo [4/4] Dashboard...
  start "Dashboard" cmd.exe /d /k ""%~dp0run_dashboard.bat""
) else (
  echo [3/3] run_dashboard.bat not found
)

echo.
echo Service windows opened. Close a window to stop that service.
endlocal
