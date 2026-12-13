# Build LumenLauncher.exe and a release archive for distribution.
#
#   powershell -ExecutionPolicy Bypass -File tools\build.ps1
#   powershell -ExecutionPolicy Bypass -File tools\build.ps1 -InstallDir "D:\Games\Lumen Launcher"
#
# Result:
#   dist\LumenLauncher\LumenLauncher.exe          - the program (no Python needed)
#   release\LumenLauncher-<version>-Setup.exe     - installer for players (needs Inno Setup 6)
#   release\LumenLauncher-<version>-windows.zip   - portable archive (also used by the auto-updater)
#   release\latest.json                           - update manifest (fill in "url" after uploading the zip)
# (ASCII only: Windows PowerShell 5.1 reads BOM-less scripts in the ANSI code page.)
# -DownloadBase: where the release files will be served (e.g. https://github.com/<user>/<repo>/releases/download/v1.2.0)
# -ReleasePage:  page macOS/Linux users are sent to for a new version (e.g. .../releases/latest)
# -InnoDefine:   extra Inno Setup defines, e.g. -InnoDefine 'AppName=Lumen Test','AppId={{...}' for a test build
param([string]$InstallDir = "", [switch]$NoInstaller,
      [string]$DownloadBase = "https://YOUR-SITE", [string]$ReleasePage = "https://YOUR-SITE/",
      [string[]]$InnoDefine = @())

function Find-Iscc {
    $candidates = @(
        (Join-Path $env:LOCALAPPDATA "Programs\Inno Setup 6\ISCC.exe"),
        (Join-Path ${env:ProgramFiles(x86)} "Inno Setup 6\ISCC.exe"),
        (Join-Path $env:ProgramFiles "Inno Setup 6\ISCC.exe"))
    foreach ($hive in @("HKCU", "HKLM")) {
        foreach ($key in @("Software\Microsoft\Windows\CurrentVersion\Uninstall\Inno Setup 6_is1",
                           "Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\Inno Setup 6_is1")) {
            $item = Get-ItemProperty -LiteralPath "${hive}:\$key" -ErrorAction SilentlyContinue
            if ($item -and $item.InstallLocation) { $candidates += (Join-Path $item.InstallLocation "ISCC.exe") }
        }
    }
    foreach ($c in $candidates) { if ($c -and (Test-Path -LiteralPath $c)) { return $c } }
    return $null
}

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $root
$py = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $py)) { throw "Run setup.ps1 first." }

& $py -m pip install --disable-pip-version-check -q pyinstaller
if ($LASTEXITCODE -ne 0) { throw "pip install pyinstaller failed" }

$version = & $py -c "import lumen; print(lumen.VERSION)"
& $py tools\make_icon.py
if ($LASTEXITCODE -ne 0) { throw "icon generation failed" }

$versionFile = Join-Path $root "build\version_info.txt"
New-Item -ItemType Directory -Force (Split-Path $versionFile) | Out-Null
$parts = ($version.Split(".") + @("0", "0", "0"))[0..3] -join ", "
@"
VSVersionInfo(
  ffi=FixedFileInfo(filevers=($parts), prodvers=($parts), mask=0x3f, flags=0x0, OS=0x40004, fileType=0x1,
    subtype=0x0, date=(0, 0)),
  kids=[StringFileInfo([StringTable('040904B0', [
    StringStruct('FileDescription', 'Lumen Launcher - Minecraft launcher'),
    StringStruct('FileVersion', '$version'),
    StringStruct('ProductName', 'Lumen Launcher'),
    StringStruct('ProductVersion', '$version'),
    StringStruct('OriginalFilename', 'LumenLauncher.exe')])]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])]
)
"@ | Set-Content -LiteralPath $versionFile -Encoding ascii

& $py -m PyInstaller --noconfirm --clean --windowed --name LumenLauncher `
    --icon (Join-Path $root "assets\lumen.ico") --version-file $versionFile `
    --collect-data minecraft_launcher_lib --hidden-import lumen.i18n.en `
    --exclude-module tkinter --exclude-module pytest --exclude-module ruff `
    --distpath dist --workpath build\pyinstaller --specpath build main.py
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed" }

$app = Join-Path $root "dist\LumenLauncher"
Copy-Item -Force distribution.json, README.md $app

# self-test of the packaged program
$report = Join-Path $root "build\selftest.json"
$proc = Start-Process -FilePath (Join-Path $app "LumenLauncher.exe") -ArgumentList "--self-test", "`"$report`"" -Wait -PassThru
if ($proc.ExitCode -ne 0) { Get-Content $report; throw "Self-test of the built program failed" }
Write-Host "Self-test passed."

$release = Join-Path $root "release"
New-Item -ItemType Directory -Force $release | Out-Null
$zip = Join-Path $release "LumenLauncher-$version-windows.zip"
if (Test-Path $zip) { Remove-Item $zip }
Compress-Archive -Path (Join-Path $app "*") -DestinationPath $zip -CompressionLevel Optimal
$hash = (Get-FileHash $zip -Algorithm SHA256).Hash.ToLower()
$size = (Get-Item $zip).Length
# "url" + "sha256": archive for in-place update on Windows; "downloads": pages/installers that macOS and Linux
# users are sent to (their launcher cannot replace itself). Without -DownloadBase replace YOUR-SITE by hand.
$base = $DownloadBase.TrimEnd("/")
$downloads = [ordered]@{ windows = "$base/LumenLauncher-$version-Setup.exe"; macos = $ReleasePage; linux = $ReleasePage }
[ordered]@{ version = $version; url = "$base/LumenLauncher-$version-windows.zip"; sha256 = $hash;
            size = $size; notes = ""; downloads = $downloads } |
    ConvertTo-Json | Set-Content -LiteralPath (Join-Path $release "latest.json") -Encoding utf8
Write-Host "Release: $zip ($([int]($size / 1MB)) MB)"

if (-not $NoInstaller) {
    $iscc = Find-Iscc
    if (-not $iscc) {
        Write-Warning "Inno Setup 6 not found - installer skipped (winget install JRSoftware.InnoSetup)"
    } else {
        $defines = @($InnoDefine | Where-Object { $_ } | ForEach-Object { "/D$_" })
        & $iscc /Q "/DAppVersion=$version" "/DSourceDir=$app" "/DOutputDir=$release" @defines `
            (Join-Path $root "installer\windows\LumenLauncher.iss")
        if ($LASTEXITCODE -ne 0) { throw "Inno Setup failed" }
        $setup = Join-Path $release "LumenLauncher-$version-Setup.exe"
        Write-Host "Installer: $setup ($([int]((Get-Item $setup).Length / 1MB)) MB)"
    }
}
# "files" in latest.json: url + SHA-256 + size of every installer of this version (the launcher updates itself
# with them); on GitHub the release job runs this again when the macOS and Linux files are there too
& $py (Join-Path $root "tools\finalize_manifest.py") $release --base $base
if ($LASTEXITCODE -ne 0) { throw "finalize_manifest failed" }

if ($InstallDir) {
    & (Join-Path $PSScriptRoot "install.ps1") -InstallDir $InstallDir
}
