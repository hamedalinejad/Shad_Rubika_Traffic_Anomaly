@echo off
setlocal
cd /d "%~dp0.."
echo Working directory: %CD%
python main.py
if errorlevel 1 pause
