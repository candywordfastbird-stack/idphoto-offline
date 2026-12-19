@echo off
rem ============================================================
rem  Build offline ID-photo tool into a standalone exe
rem  Output: dist\  (exe with icon + version info, launcher, zip)
rem  Requirements: python + pip install -r requirements.txt
rem ============================================================
cd /d "%~dp0"
python -m pip install --quiet pyinstaller
python build_exe.py
if errorlevel 1 pause
pause
