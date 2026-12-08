@echo off
setlocal
cd /d "%~dp0.."
echo.
echo Formula V3 Reference Window Lab
echo Project: %CD%
echo.
if exist "python\python.exe" (
  "python\python.exe" scripts\analyze_v4_reference_methods.py
) else (
  python scripts\analyze_v4_reference_methods.py
)
echo.
echo Exit code: %ERRORLEVEL%
pause
endlocal
