@echo off
cd /d "%~dp0"
where py >nul 2>nul
if not errorlevel 1 (
  py -3 radar_app.py
) else (
  python radar_app.py
)
if errorlevel 1 pause
