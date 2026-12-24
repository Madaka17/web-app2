@echo off
cd /d "%~dp0"
if "%~1"=="" (
  echo usage: run_clean_final.cmd K [label]   e.g. run_clean_final.cmd 3.5 label
  exit /b 1
)
set PYTHONIOENCODING=utf-8
set "OPENPLOT_EXTRA_DATA=%~dp0..\Data\scrape_2026-12|2026-12-12"
set "OPENPLOT_FOLD_LOCK=%~dp0models_2026-12\fold_lock_oct.csv.gz"
set "OPENPLOT_MODELS_DIR=%~dp0models_cleaning"
set "OPENPLOT_PARAMS=%~dp0models_2026-12\tuned_params.json"
set "OPENPLOT_RECENT_WEIGHT="
set "OPENPLOT_WEIGHT_METRIC="
set "OPENPLOT_FIT_CLEAN_K=%~1"
set "OPENPLOT_FIT_CLEAN_DEDUPE=1"
if "%~2"=="label" set "OPENPLOT_FIT_CLEAN_DEDUPE=0"
if not exist "models_cleaning" mkdir "models_cleaning"
.venv\Scripts\python.exe train_models.py > "models_cleaning\train.log" 2>&1
exit /b %errorlevel%
