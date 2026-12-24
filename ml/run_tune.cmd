@echo off
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
set "OPENPLOT_EXTRA_DATA=%~dp0..\Data\scrape_2026-12|2026-12-12"
set "OPENPLOT_FOLD_LOCK=%~dp0models_2026-12\fold_lock_oct.csv.gz"
set "OPENPLOT_MODELS_DIR=%~dp0models_2026-12"
if not exist "models_2026-12" mkdir "models_2026-12"
.venv\Scripts\python.exe tune_experiment.py > "models_2026-12\tune.log" 2>&1
exit /b %errorlevel%
