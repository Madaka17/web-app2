@echo off
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
set "OPENPLOT_EXTRA_DATA=%~dp0..\Data\scrape_2026-12|2026-12-12"
set "OPENPLOT_FOLD_LOCK=%~dp0models_2026-12\fold_lock_oct.csv.gz"
set "OPENPLOT_MODELS_DIR=%~dp0models_roads"
set "OPENPLOT_PARAMS=%~dp0models_2026-12\tuned_params.json"
set "OPENPLOT_RECENT_WEIGHT="
set "OPENPLOT_WEIGHT_METRIC="
set "OPENPLOT_FIT_CLEAN_K="
set "OPENPLOT_FIT_DENOISE="
set "OPENPLOT_ROADS=%~dp0..\Data\osm\roads_bkk.npz"
if not exist "models_roads" mkdir "models_roads"
.venv\Scripts\python.exe train_models.py > "models_roads\train.log" 2>&1
exit /b %errorlevel%
