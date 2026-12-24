@echo off
cd /d "%~dp0"
chcp 65001 >nul
.venv\Scripts\python.exe district_adjust_experiment.py %*
pause
