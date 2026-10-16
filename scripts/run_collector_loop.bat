@echo off
cd /d "%~dp0.."
echo Starting Collector loop...
python -m collector loop
pause
