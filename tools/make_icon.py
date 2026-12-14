"""Иконки программы из векторного логотипа: assets/lumen.ico (Windows, 16–256 px), lumen.icns (macOS),
lumen.png (Linux). Запуск: python tools/make_icon.py"""
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import lumen  # noqa: E402,F401 — сборка для Windows 7: подставляет Qt 5 под именем PySide6
from PySide6.QtCore import QBuffer, QByteArray, QIODevice  # noqa: E402
from PySide6.QtGui import QGuiApplication  # noqa: E402

app = QGuiApplication(sys.argv)
from lumen.ui.icons import logo_pixmap  # noqa: E402

SIZES = (16, 24, 32, 48, 64, 128, 256)
images = []
for size in SIZES:
    pm = logo_pixmap(size)
    pm.setDevicePixelRatio(1.0)
    img = pm.toImage().scaled(size, size)
    data = QByteArray()
    buf = QBuffer(data)
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    img.save(buf, "PNG")
    images.append((size, bytes(data)))

# ICO с PNG внутри: заголовок, каталог, затем данные изображений
header = struct.pack("<HHH", 0, 1, len(images))
offset = 6 + 16 * len(images)
directory = b""
payload = b""
for size, png in images:
    dim = 0 if size >= 256 else size
    directory += struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(png), offset + len(payload))
    payload += png
out = ROOT / "assets" / "lumen.ico"
out.parent.mkdir(exist_ok=True)
out.write_bytes(header + directory + payload)
print(f"{out} ({out.stat().st_size} bytes)")

# macOS (.icns) и Linux (.png для ярлыка) — из того же логотипа
for name, size, fmt in (("lumen.icns", 1024, "icns"), ("lumen.png", 512, "png")):
    pm = logo_pixmap(size)
    pm.setDevicePixelRatio(1.0)
    img = pm.toImage().scaled(size, size)
    target = ROOT / "assets" / name
    if not img.save(str(target), fmt):
        raise SystemExit(f"не удалось сохранить {target}")
    print(f"{target} ({target.stat().st_size} bytes)")
