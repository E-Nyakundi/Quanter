@echo off
title Quanter — Exness
cd /d "%~dp0"
call venv\Scripts\activate.bat 2>nul || call .venv\Scripts\activate.bat 2>nul
python gui.py --broker exness
pause
