@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
set "OPENPLOT_FIT_CLEAN_K="
set "OPENPLOT_FIT_DENOISE="
set "OPENPLOT_FOLD_LOCK="
set "OPENPLOT_MODELS_DIR="
set "OPENPLOT_PARAMS="
set "OPENPLOT_ROADS=%~dp0..\Data\osm\roads_bkk.npz"
if not exist "models_fresh" mkdir "models_fresh"
.venv\Scripts\python.exe score_fresh.py --fresh-dir "%~dp0..\Data\%1" --fresh-date %2 ^
  --old-dir "%~dp0..\Data" --old-dir "%~dp0..\Data\scrape_2026-12" ^
  --extra "%~dp0..\Data\scrape_2026-12|2026-12-12" ^
  --bundle oct="%~dp0models_baseline_oct\ensemble.joblib" ^
  --bundle dec="%~dp0models_2026-12\ensemble.joblib" ^
  --bundle roads="%~dp0models_roads\ensemble.joblib" ^
  --hybrid คอนโด=oct --hybrid-default roads --ref oct ^
  --out "%~dp0models_fresh" > "%~dp0models_fresh\score.log" 2>&1
exit /b %errorlevel%
