@echo off
setlocal
cd /d "%~dp0"
echo === Meeting Assistant setup ===

where py >nul 2>nul
if %errorlevel%==0 (set "PY=py -3") else (set "PY=python")

if not exist ".venv\Scripts\python.exe" (
    echo Creating the Python environment...
    %PY% -m venv .venv || goto :error
)

echo Installing packages...
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -q --upgrade pip
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -q -r requirements.txt || goto :error

if not exist ".env" (
    copy ".env.example" ".env" >nul
)

echo.
echo Done. Now run start.bat
echo.
echo The app opens a short setup guide the first time: your name, your Claude
echo API key, and where the meeting text should come from. Nothing to edit by hand.
echo.
pause
exit /b 0

:error
echo.
echo Setup failed. Check your internet connection (or company proxy) and try again.
pause
exit /b 1
