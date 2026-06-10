@echo off
title Quanter — Pepperstone
cd /d "%~dp0"
call venv\Scripts\activate.bat 2>nul || call .venv\Scripts\activate.bat 2>nul
python gui.py --broker pepperstone
pause
