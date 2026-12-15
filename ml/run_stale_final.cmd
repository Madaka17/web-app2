@echo off
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
set "OPENPLOT_EXTRA_DATA=%~dp0..\Data\scrape_2026-12|2026-12-12"
set "OPENPLOT_FOLD_LOCK=%~dp0models_2026-12\fold_lock_oct.csv.gz"
set "OPENPLOT_MODELS_DIR=%~dp0models_stale_%~1"
set "OPENPLOT_PARAMS=%~dp0models_2026-12\tuned_params.json"
set "OPENPLOT_RECENT_WEIGHT="
set "OPENPLOT_WEIGHT_METRIC="
set "OPENPLOT_FIT_CLEAN_K="
set "OPENPLOT_FIT_DENOISE="
set "OPENPLOT_ROADS=%~dp0..\Data\osm\roads_bkk.npz"
set "OPENPLOT_STALE_DROP="
set "OPENPLOT_STALE_FEATURE="
if not exist "models_stale_%~1" mkdir "models_stale_%~1"
if /i "%~1"=="drop" if not "%~2"=="" goto drop_ok
if /i "%~1"=="feature" goto feature_ok
echo usage: run_stale_final.cmd drop ^<days^>   or   run_stale_final.cmd feature
exit /b 2
:drop_ok
set "OPENPLOT_STALE_DROP=%~2"
goto run
:feature_ok
set "OPENPLOT_STALE_FEATURE=1"
:run
.venv\Scripts\python.exe train_models.py > "models_stale_%~1\train.log" 2>&1
exit /b %errorlevel%
