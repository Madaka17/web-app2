@echo off
rem Full scrape of the four listing sites into scrape_2026-12\ (one window per site).
rem Running this again resumes: finished pages/jobs are read from the *_done.txt files.
cd /d "%~dp0"
chcp 65001 >nul
set "OUT=%~dp0scrape_2026-12"
set "PY=%~dp0..\ml\.venv\Scripts\python.exe"
set PYTHONIOENCODING=utf-8

start "scrape ddproperty" cmd /k "chcp 65001>nul & mode con: cols=150 lines=25 & "%PY%" scrape_sites.py --site ddproperty --out-dir "%OUT%""
start "scrape hipflat" cmd /k "chcp 65001>nul & mode con: cols=150 lines=25 & "%PY%" scrape_sites.py --site hipflat --out-dir "%OUT%""
start "scrape baania" cmd /k "chcp 65001>nul & mode con: cols=150 lines=25 & "%PY%" scrape_sites.py --site baania --out-dir "%OUT%""
start "scrape dotproperty" cmd /k "chcp 65001>nul & mode con: cols=150 lines=25 & "%PY%" scrape_dotproperty.py --out-dir "%OUT%""
