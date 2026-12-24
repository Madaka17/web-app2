@echo off
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
set "OPENPLOT_EXTRA_DATA=%~dp0..\Data\scrape_2026-12|2026-12-12"
set "OPENPLOT_MODELS_DIR=%~dp0models_2026-12"
if not exist "models_2026-12" mkdir "models_2026-12"
.venv\Scripts\python.exe train_models.py > "models_2026-12\train.log" 2>&1
exit /b %errorlevel%
