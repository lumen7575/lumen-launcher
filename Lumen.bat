@echo off
rem Lumen Launcher DEV copy: runs from source with its own data in .dev-data
rem (separate from the installed LumenLauncher.exe and the player's %APPDATA%\LumenLauncher).
cd /d "%~dp0"
if not exist ".venv\Scripts\pythonw.exe" (
    echo Virtual environment not found. Run setup.ps1 first:
    echo   powershell -ExecutionPolicy Bypass -File setup.ps1
    pause
    exit /b 1
)
start "" ".venv\Scripts\pythonw.exe" "%~dp0main.py"
