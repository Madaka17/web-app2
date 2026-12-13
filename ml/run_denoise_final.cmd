@echo off
cd /d "%~dp0"
if "%~1"=="" (
  echo usage: run_denoise_final.cmd HOW TOL   e.g. run_denoise_final.cmd median 0.10
  exit /b 1
)
if "%~2"=="" (
  echo usage: run_denoise_final.cmd HOW TOL   e.g. run_denoise_final.cmd median 0.10
  exit /b 1
)
set PYTHONIOENCODING=utf-8
set "OPENPLOT_EXTRA_DATA=%~dp0..\Data\scrape_2026-12|2026-12-12"
set "OPENPLOT_FOLD_LOCK=%~dp0models_2026-12\fold_lock_oct.csv.gz"
set "OPENPLOT_MODELS_DIR=%~dp0models_denoise"
set "OPENPLOT_PARAMS=%~dp0models_2026-12\tuned_params.json"
set "OPENPLOT_RECENT_WEIGHT="
set "OPENPLOT_WEIGHT_METRIC="
set "OPENPLOT_FIT_CLEAN_K="
set "OPENPLOT_FIT_DENOISE=%~1:%~2"
if not exist "models_denoise" mkdir "models_denoise"
.venv\Scripts\python.exe train_models.py > "models_denoise\train.log" 2>&1
exit /b %errorlevel%
