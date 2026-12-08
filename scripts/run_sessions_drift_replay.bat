@echo off
setlocal
cd /d "%~dp0.."
echo.
echo Formula V3 Sessions Drift Replay
echo Project: %CD%
echo.
if exist "python\python.exe" (
  "python\python.exe" scripts\analyze_formula_v3_sessions_drift.py --series-id SHAD_RUBRIKA_SESSIONS --hours 6
) else (
  python scripts\analyze_formula_v3_sessions_drift.py --series-id SHAD_RUBRIKA_SESSIONS --hours 6
)
echo.
echo Exit code: %ERRORLEVEL%
pause
endlocal
