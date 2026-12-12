@echo off
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
set "OPENPLOT_EXTRA_DATA=%~dp0..\Data\scrape_2026-12|2026-12-12"
set "OPENPLOT_FOLD_LOCK=%~dp0models_2026-12\fold_lock_oct.csv.gz"
set "OPENPLOT_MODELS_DIR=%~dp0models_2026-12"
set "OPENPLOT_PARAMS=%~dp0models_2026-12\tuned_params.json"
set "OPENPLOT_RECENT_WEIGHT="
set "OPENPLOT_WEIGHT_METRIC="
.venv\Scripts\python.exe train_models.py > "models_2026-12\train_final.log" 2>&1
exit /b %errorlevel%
