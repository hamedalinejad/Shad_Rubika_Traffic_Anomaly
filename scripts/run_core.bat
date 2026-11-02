@echo off
setlocal
cd /d "%~dp0.."
echo Working directory: %CD%
set "PY="
if exist "bin\python\python.exe" set "PY=bin\python\python.exe"
if exist "bin\Python\python.exe" set "PY=bin\Python\python.exe"
if not defined PY set "PY=python"
echo Using: %PY%
echo Starting Core loop...
"%PY%" run_core.py loop
if errorlevel 1 pause
