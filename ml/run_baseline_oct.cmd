@echo off
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
set "OPENPLOT_EXTRA_DATA="
set "OPENPLOT_FOLD_LOCK="
set "OPENPLOT_MODELS_DIR=%~dp0models_baseline_oct"
if not exist "models_baseline_oct" mkdir "models_baseline_oct"
.venv\Scripts\python.exe train_models.py > "models_baseline_oct\train.log" 2>&1
exit /b %errorlevel%
