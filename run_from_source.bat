@echo off
rem Run directly from source (requires Python 3.8+ with packages in requirements.txt)
cd /d "%~dp0"
python main.py %*
if errorlevel 1 pause
