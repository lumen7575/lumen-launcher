#!/usr/bin/env bash
# Сборка Lumen Launcher для macOS и Linux. Запускать на той системе, для которой собираете
# (PyInstaller не умеет собирать «под другую ОС»): bash tools/build_unix.sh
#
# macOS → release/LumenLauncher-<версия>-macOS-<arm64|x86_64>.dmg   (Lumen Launcher.app внутри)
# Linux → release/lumen-launcher_<версия>_<arch>.deb                (Debian, Ubuntu, Mint…)
#         release/LumenLauncher-<версия>-linux-<arch>.tar.gz        (любой дистрибутив, распаковать и запустить)
#
# Подпись для macOS (по желанию): без неё приложение подписывается «ad-hoc», и при первом запуске macOS
# попросит подтвердить открытие. С сертификатом Apple Developer ID задайте переменные окружения:
#   MACOS_SIGN_IDENTITY="Developer ID Application: Имя (TEAMID)"
#   и для нотаризации: APPLE_ID, APPLE_TEAM_ID, APPLE_APP_PASSWORD (пароль приложения appleid.apple.com)
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT="$PWD"
PY="${PYTHON:-python3}"

if [ ! -x .venv/bin/python ]; then
    "$PY" -m venv .venv
fi
VPY="$ROOT/.venv/bin/python"
"$VPY" -m pip install -q --disable-pip-version-check -r requirements.txt pyinstaller

VERSION="$("$VPY" -c 'import lumen; print(lumen.VERSION)')"
ARCH="$(uname -m)"
QT_QPA_PLATFORM=offscreen "$VPY" tools/make_icon.py
mkdir -p release build

COMMON=(--noconfirm --clean --windowed --name LumenLauncher
        --collect-data minecraft_launcher_lib --hidden-import lumen.i18n.en
        --exclude-module tkinter --exclude-module pytest --exclude-module ruff
        --add-data "$ROOT/distribution.json:."
        --distpath dist --workpath build/pyinstaller --specpath build)

if [ "$(uname -s)" = "Darwin" ]; then
    "$VPY" -m PyInstaller "${COMMON[@]}" --icon "$ROOT/assets/lumen.icns" \
        --osx-bundle-identifier net.lumenlauncher.launcher main.py
    APP="dist/LumenLauncher.app"
    PLIST="$APP/Contents/Info.plist"
    /usr/libexec/PlistBuddy -c "Set :CFBundleShortVersionString $VERSION" "$PLIST"
    /usr/libexec/PlistBuddy -c "Set :CFBundleVersion $VERSION" "$PLIST" 2>/dev/null || \
        /usr/libexec/PlistBuddy -c "Add :CFBundleVersion string $VERSION" "$PLIST"
    /usr/libexec/PlistBuddy -c "Add :CFBundleDisplayName string Lumen Launcher" "$PLIST" 2>/dev/null || true
    /usr/libexec/PlistBuddy -c "Add :LSMinimumSystemVersion string 11.0" "$PLIST" 2>/dev/null || true
    /usr/libexec/PlistBuddy -c "Add :NSHighResolutionCapable bool true" "$PLIST" 2>/dev/null || true

    if [ -n "${MACOS_SIGN_IDENTITY:-}" ]; then
        codesign --force --deep --options runtime --timestamp --sign "$MACOS_SIGN_IDENTITY" "$APP"
    else
        codesign --force --deep --sign - "$APP"  # ad-hoc: без неё Apple Silicon не запустит программу
    fi
    QT_QPA_PLATFORM=offscreen "$APP/Contents/MacOS/LumenLauncher" --self-test "$ROOT/build/selftest.json"
    echo "Self-test passed."

    STAGE="build/dmg"
    rm -rf "$STAGE" && mkdir -p "$STAGE"
    cp -R "$APP" "$STAGE/Lumen Launcher.app"
    ln -s /Applications "$STAGE/Applications"
    DMG="release/LumenLauncher-$VERSION-macOS-$ARCH.dmg"
    rm -f "$DMG"
    hdiutil create -volname "Lumen Launcher" -srcfolder "$STAGE" -ov -format UDZO "$DMG"
    if [ -n "${MACOS_SIGN_IDENTITY:-}" ] && [ -n "${APPLE_ID:-}" ]; then
        codesign --sign "$MACOS_SIGN_IDENTITY" --timestamp "$DMG"
        xcrun notarytool submit "$DMG" --apple-id "$APPLE_ID" --team-id "$APPLE_TEAM_ID" \
            --password "$APPLE_APP_PASSWORD" --wait
        xcrun stapler staple "$DMG"
    fi
    echo "Installer: $DMG"
else
    "$VPY" -m PyInstaller "${COMMON[@]}" main.py
    APP="dist/LumenLauncher"
    cp assets/lumen.png README.md "$APP/"
    QT_QPA_PLATFORM=offscreen "$APP/LumenLauncher" --self-test "$ROOT/build/selftest.json"
    echo "Self-test passed."

    TAR="release/LumenLauncher-$VERSION-linux-$ARCH.tar.gz"
    tar -C dist -czf "$TAR" LumenLauncher
    echo "Archive: $TAR"

    if command -v dpkg-deb >/dev/null 2>&1; then
        DEB_ARCH="$(dpkg --print-architecture)"
        PKG="build/deb"
        rm -rf "$PKG"
        mkdir -p "$PKG/DEBIAN" "$PKG/opt/lumen-launcher" "$PKG/usr/bin" "$PKG/usr/share/applications" \
                 "$PKG/usr/share/icons/hicolor/512x512/apps"
        cp -R "$APP/." "$PKG/opt/lumen-launcher/"
        ln -s /opt/lumen-launcher/LumenLauncher "$PKG/usr/bin/lumen-launcher"
        cp assets/lumen.png "$PKG/usr/share/icons/hicolor/512x512/apps/lumen-launcher.png"
        cat > "$PKG/usr/share/applications/lumen-launcher.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Lumen Launcher
Comment=Minecraft launcher
Exec=/opt/lumen-launcher/LumenLauncher
Icon=lumen-launcher
Categories=Game;
Terminal=false
StartupWMClass=LumenLauncher
EOF
        cat > "$PKG/DEBIAN/control" <<EOF
Package: lumen-launcher
Version: $VERSION
Section: games
Priority: optional
Architecture: $DEB_ARCH
Maintainer: Lumen Launcher <lumen-launcher@users.noreply.invalid>
Depends: libegl1, libgl1, libfontconfig1, libdbus-1-3, libxkbcommon0, libxkbcommon-x11-0, libxcb-cursor0, libxcb-icccm4, libxcb-image0, libxcb-keysyms1, libxcb-randr0, libxcb-render-util0, libxcb-shape0, libxcb-xinerama0, libxcb-xfixes0
Description: Minecraft launcher with modpacks, mods and Java management
 Lumen Launcher installs any Minecraft version (1.0 to the latest), Fabric, Forge,
 NeoForge and Quilt, mods from Modrinth and CurseForge, and the right Java automatically.
EOF
        DEB="release/lumen-launcher_${VERSION}_${DEB_ARCH}.deb"
        dpkg-deb --build --root-owner-group "$PKG" "$DEB"
        echo "Installer: $DEB"
    fi
fi
