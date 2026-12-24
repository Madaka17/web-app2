@echo off
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
set "OPENPLOT_EXTRA_DATA=%~dp0..\Data\scrape_2026-12|2026-12-12"
set "OPENPLOT_FOLD_LOCK=%~dp0models_2026-12\fold_lock_oct.csv.gz"
set "OPENPLOT_MODELS_DIR=%~dp0models_stale"
set "OPENPLOT_PARAMS=%~dp0models_2026-12\tuned_params.json"
set "OPENPLOT_RECENT_WEIGHT="
set "OPENPLOT_WEIGHT_METRIC="
set "OPENPLOT_FIT_CLEAN_K="
set "OPENPLOT_FIT_DENOISE="
set "OPENPLOT_ROADS=%~dp0..\Data\osm\roads_bkk.npz"
set "OPENPLOT_STALE_DROP="
set "OPENPLOT_STALE_FEATURE="
if not exist "models_stale" mkdir "models_stale"
.venv\Scripts\python.exe fit_clean_sweep.py --roads > "models_stale\sweep_roads_ref.log" 2>&1
if errorlevel 1 exit /b %errorlevel%
.venv\Scripts\python.exe fit_clean_sweep.py --stale > "models_stale\sweep_stale.log" 2>&1
if errorlevel 1 exit /b %errorlevel%
set "OPENPLOT_STALE_FEATURE=1"
.venv\Scripts\python.exe fit_clean_sweep.py --stale-feature > "models_stale\sweep_stale_feature.log" 2>&1
if errorlevel 1 exit /b %errorlevel%
.venv\Scripts\python.exe stale_judge.py --dir models_stale --max-age 365 > "models_stale\judge_fresh.log" 2>&1
exit /b %errorlevel%
