@echo off
cd /d "%~dp0"
echo ========================================================
echo   StarValley Music Studio - PyInstaller Build Script
echo   Options: build_exe.bat --onefile  (single exe)
echo            build_exe.bat --no-uac   (no UAC manifest)
echo ========================================================
set "BUILD_ONEFILE=0"
set "BUILD_UAC_ADMIN=1"
:parse_args
if "%~1"=="" goto args_done
if /i "%~1"=="--onefile" set "BUILD_ONEFILE=1"
if /i "%~1"=="--no-uac" set "BUILD_UAC_ADMIN=0"
shift
goto parse_args
:args_done
set "PY=.venv\Scripts\python.exe"
if not exist "%PY%" (
    echo [1/3] Creating .venv...
    python -m venv .venv
    if errorlevel 1 (
        echo [ERROR] Failed to create venv.
        pause
        exit /b 1
    )
)
echo [1/3] Checking pywebview and pyinstaller...
"%PY%" -c "import webview" >nul 2>&1
if errorlevel 1 (
    "%PY%" -m pip install --no-cache-dir -r requirements.txt
    if errorlevel 1 (
        echo [ERROR] Failed to install pywebview.
        pause
        exit /b 1
    )
)
"%PY%" -c "import PyInstaller" >nul 2>&1
if errorlevel 1 (
    "%PY%" -m pip install --no-cache-dir pyinstaller
    if errorlevel 1 (
        echo [ERROR] Failed to install PyInstaller.
        pause
        exit /b 1
    )
)
echo [2/3] Building StarValley Music Studio...
".venv\Scripts\pyinstaller.exe" --noconfirm --clean starvalley_music.spec
if errorlevel 1 (
    echo [ERROR] PyInstaller build failed.
    pause
    exit /b 1
)
echo [3/3] Build succeeded! Check the dist folder.
pause
