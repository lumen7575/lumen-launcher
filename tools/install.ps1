# Install the built program (dist\LumenLauncher) into a folder and point shortcuts at it.
#
#   powershell -ExecutionPolicy Bypass -File tools\install.ps1 -InstallDir "D:\Games\Lumen Launcher"
#
# Player data lives in %APPDATA%\LumenLauncher and is not touched. distribution.json already in the
# target folder is kept. Creates/updates "Lumen Launcher" shortcuts on the desktop and in the Start menu.
# (ASCII only: Windows PowerShell 5.1 reads BOM-less scripts in the ANSI code page.)
param([Parameter(Mandatory = $true)][string]$InstallDir)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$app = Join-Path $root "dist\LumenLauncher"
if (-not (Test-Path (Join-Path $app "LumenLauncher.exe"))) { throw "Build first: tools\build.ps1" }

$exe = Join-Path $InstallDir "LumenLauncher.exe"
if (Test-Path $exe) {
    $running = Get-Process -Name LumenLauncher -ErrorAction SilentlyContinue |
        Where-Object { $_.Path -eq (Resolve-Path $exe).Path }
    if ($running) { throw "Lumen Launcher is running from $InstallDir - close it and try again." }
}

New-Item -ItemType Directory -Force $InstallDir | Out-Null
# files robocopy must neither overwrite nor delete in the target folder
$exclude = @("portable.txt")
if (Test-Path -LiteralPath (Join-Path $InstallDir "distribution.json")) { $exclude += "distribution.json" }
robocopy $app $InstallDir /MIR /XF $exclude /XD data /NFL /NDL /NJH /NJS /NP /R:2 /W:1 | Out-Null
if ($LASTEXITCODE -ge 8) { throw "Copy to $InstallDir failed (robocopy $LASTEXITCODE)" }

$ws = New-Object -ComObject WScript.Shell
foreach ($folder in @([Environment]::GetFolderPath("Desktop"), [Environment]::GetFolderPath("Programs"))) {
    $lnk = $ws.CreateShortcut((Join-Path $folder "Lumen Launcher.lnk"))
    $lnk.TargetPath = $exe
    $lnk.WorkingDirectory = $InstallDir
    $lnk.IconLocation = "$exe,0"
    $lnk.Description = "Lumen Launcher"
    $lnk.Save()
}
Write-Host "Installed to $InstallDir; desktop and Start menu shortcuts point to $exe"
