@echo off
chcp 65001 > nul
cd /d "%~dp0"
python -m pip install -q requests beautifulsoup4
python tools\fetch_articles.py tools\candidates.txt
echo.
echo DONE
pause
