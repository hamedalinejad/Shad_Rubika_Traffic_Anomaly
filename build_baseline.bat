@echo off
setlocal
cd /d "%~dp0"
set "PY=python"
if exist "bin\python\python.exe" set "PY=bin\python\python.exe"
if exist ".venv\Scripts\python.exe" set "PY=.venv\Scripts\python.exe"
"%PY%" build_baseline.py
pause
