@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo Run setup.bat first.
    pause
    exit /b 1
)
title Meeting Assistant - console (close to quit)
".venv\Scripts\python.exe" -m assistant %*
if errorlevel 1 pause
