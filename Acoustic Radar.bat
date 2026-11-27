@echo off
title Acoustic Radar
cd /d "%~dp0"
echo.
echo   Acoustic Radar - Touchless Doppler Control ^& Dynamic Island HUD
echo   Web Dashboard: http://127.0.0.1:8421
echo   Close this window or press Ctrl+C to stop.
echo.
where py >nul 2>nul
if not errorlevel 1 (
  py -3 radar_app.py
) else (
  python radar_app.py
)
if errorlevel 1 pause
