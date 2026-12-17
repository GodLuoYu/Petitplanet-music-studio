@echo off
set "SELF=%~f0"
net session >nul 2>&1
if errorlevel 1 (
    powershell -NoProfile -Command "Start-Process -FilePath $env:SELF -Verb RunAs"
    exit /b
)
cd /d "%~dp0"
if exist ".venv\Scripts\pythonw.exe" (
    start "" ".venv\Scripts\pythonw.exe" "app.py" %*
    exit /b 0
)
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" "app.py" %*
    if errorlevel 1 pause
    exit /b %errorlevel%
)
python "app.py" %*
if errorlevel 1 (
    echo.
    echo [ERROR] Failed to launch app.py. Ensure pywebview is installed.
    pause
)
