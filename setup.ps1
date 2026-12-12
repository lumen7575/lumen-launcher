# Lumen Launcher: create the virtual environment and install dependencies.
# Run: powershell -ExecutionPolicy Bypass -File setup.ps1
# (ASCII only: Windows PowerShell 5.1 reads BOM-less scripts in the ANSI code page.)
$ErrorActionPreference = "Stop"
Set-Location -LiteralPath $PSScriptRoot

if (-not (Test-Path ".venv\Scripts\python.exe")) {
    if (Get-Command py -ErrorAction SilentlyContinue) {
        py -3 -m venv .venv
    } else {
        python -m venv .venv
    }
}

$version = & .\.venv\Scripts\python.exe -c "import sys; print('%d.%d' % sys.version_info[:2])"
if ([version]$version -lt [version]"3.12") {
    Write-Error "Python 3.12 or newer is required (found $version). Install it from python.org and run this script again."
}

& .\.venv\Scripts\python.exe -m pip install --disable-pip-version-check --upgrade pip
& .\.venv\Scripts\python.exe -m pip install --disable-pip-version-check -r requirements.txt
Write-Host ""
Write-Host "Done. Start the launcher with Lumen.bat or the desktop shortcut."
