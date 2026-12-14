"""Дописать в latest.json раздел files: ссылка, SHA-256 и размер каждого установщика этой версии.

    python tools/finalize_manifest.py <папка с файлами релиза> [--base URL] [--notes "Что нового"]

Папка должна содержать latest.json (его пишет tools/build.ps1) и файлы релиза. Ссылки строятся от --base, иначе —
от папки, где лежит архив из поля "url". Скрипт можно запускать повторно: раздел files собирается заново из того,
что есть в папке (на GitHub — в задаче release, когда собраны файлы со всех систем).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

PATTERNS = {
    "windows-setup": "LumenLauncher-{v}-Setup.exe",
    "windows-zip": "LumenLauncher-{v}-windows.zip",
    "windows7-setup": "LumenLauncher-{v}-Windows7-Setup.exe",
    "windows7-zip": "LumenLauncher-{v}-windows7.zip",
    "macos-arm64": "LumenLauncher-{v}-macOS-arm64.dmg",
    "macos-x86_64": "LumenLauncher-{v}-macOS-x86_64.dmg",
    "linux-deb": "lumen-launcher_{v}_amd64.deb",
    "linux-tar": "LumenLauncher-{v}-linux-x86_64.tar.gz",
}


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def finalize(folder: Path, base: str | None = None, notes: str | None = None) -> dict:
    manifest_path = folder / "latest.json"
    data = json.loads(manifest_path.read_bytes().decode("utf-8-sig"))
    version = str(data["version"])
    if not base:
        url = str(data.get("url", ""))
        base = url.rsplit("/", 1)[0] if "/" in url else ""
    base = base.rstrip("/")
    if not base.startswith(("https://", "http://127.0.0.1", "http://localhost")):
        raise SystemExit(f"нет адреса для ссылок (--base): {base!r}")
    files = {}
    for key, pattern in PATTERNS.items():
        path = folder / pattern.format(v=version)
        if path.is_file():
            files[key] = {"url": f"{base}/{path.name}", "sha256": sha256(path), "size": path.stat().st_size}
    if not files:
        raise SystemExit(f"в {folder} нет файлов версии {version}")
    data["files"] = files
    if notes is not None:
        data["notes"] = notes
    # ASCII: русский текст хранится как \\uXXXX — файл одинаково читают все версии лаунчера
    with open(manifest_path, "w", encoding="ascii", newline="\n") as fh:  # работает и на Python 3.8 (Windows 7)
        fh.write(json.dumps(data, ensure_ascii=True, indent=2) + "\n")
    return data


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("folder", type=Path)
    parser.add_argument("--base")
    parser.add_argument("--notes")
    args = parser.parse_args(argv)
    data = finalize(args.folder, args.base, args.notes)
    for key, item in data["files"].items():
        print(f"{key}: {Path(item['url']).name} {item['size']} bytes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
