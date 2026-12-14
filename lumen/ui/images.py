"""Асинхронная загрузка изображений (иконки модов, новости, скины) с кэшем в памяти и на диске,
а также генерация аватаров и скругление картинок."""
from __future__ import annotations

import hashlib
import logging
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable
from urllib.parse import unquote, urlparse

import shiboken6
from PySide6.QtCore import QObject, QPointF, QRectF, Qt, Signal, Slot
from PySide6.QtGui import QColor, QFont, QImage, QLinearGradient, QPainter, QPainterPath, QPixmap

from ..core.http import HttpClient
from ..core.utils import shutdown_executor
from .theme import ACCENTS, app_font

log = logging.getLogger(__name__)

_MAX_BYTES = 8 * 1024 * 1024


class ImageLoader(QObject):
    _loaded = Signal(str, object)  # url, QImage | None

    def __init__(self, http: HttpClient, cache_dir: Path, capacity: int = 400) -> None:
        super().__init__()
        self.http = http
        self.cache_dir = cache_dir
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._memory: OrderedDict[str, QPixmap] = OrderedDict()
        self._capacity = capacity
        self._waiting: dict[str, list[tuple[QObject | None, Callable[[QPixmap], None]]]] = {}
        self._failed: set[str] = set()
        self._pool = ThreadPoolExecutor(max_workers=6, thread_name_prefix="images")
        self._loaded.connect(self._on_loaded)

    def _disk_path(self, url: str) -> Path:
        return self.cache_dir / hashlib.sha1(url.encode("utf-8")).hexdigest()

    def cached(self, url: str | None) -> QPixmap | None:
        if not url:
            return None
        pm = self._memory.get(url)
        if pm is not None:
            self._memory.move_to_end(url)
        return pm

    def request(self, url: str | None, callback: Callable[[QPixmap], None], owner: QObject | None = None) -> None:
        if not url or url in self._failed:
            return
        pm = self.cached(url)
        if pm is not None:
            callback(pm)
            return
        waiters = self._waiting.setdefault(url, [])
        waiters.append((owner, callback))
        if len(waiters) == 1:
            self._pool.submit(self._fetch, url)

    def _fetch(self, url: str) -> None:
        image = None
        try:
            data: bytes | None = None
            if url.startswith("file:"):
                path = Path(unquote(urlparse(url).path.lstrip("/")))
                if not path.exists():
                    path = Path(unquote(urlparse(url).path))
                data = path.read_bytes() if path.exists() else None
            else:
                disk = self._disk_path(url)
                if disk.exists():
                    data = disk.read_bytes()
                else:
                    data = self.http.get_bytes(url, max_size=_MAX_BYTES)
                    disk.write_bytes(data)
            if data:
                img = QImage()
                if img.loadFromData(data):
                    image = img
        except Exception as exc:
            log.debug("Не удалось загрузить изображение %s: %s", url, exc)
        self._loaded.emit(url, image)

    @Slot(str, object)
    def _on_loaded(self, url: str, image: QImage | None) -> None:
        waiters = self._waiting.pop(url, [])
        if image is None:
            self._failed.add(url)
            return
        pm = QPixmap.fromImage(image)
        self._memory[url] = pm
        while len(self._memory) > self._capacity:
            self._memory.popitem(last=False)
        for owner, callback in waiters:
            if owner is not None and not shiboken6.isValid(owner):
                continue
            try:
                callback(pm)
            except Exception:
                log.exception("Ошибка обработчика изображения")

    def shutdown(self) -> None:
        shutdown_executor(self._pool)


_loader: ImageLoader | None = None


def init_images(http: HttpClient, cache_dir: Path) -> ImageLoader:
    global _loader
    _loader = ImageLoader(http, cache_dir)
    return _loader


def images() -> ImageLoader:
    assert _loader is not None
    return _loader


# --------------------------------------------------------------------------- рисование

def rounded(pm: QPixmap, width: int, height: int, radius: float, dpr: float = 1.0) -> QPixmap:
    """Масштабировать с обрезкой по центру (cover) и скруглить углы."""
    w, h = int(width * dpr), int(height * dpr)
    scaled = pm.scaled(w, h, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                       Qt.TransformationMode.SmoothTransformation)
    x = max(0, (scaled.width() - w) // 2)
    y = max(0, (scaled.height() - h) // 2)
    out = QPixmap(w, h)
    out.fill(Qt.GlobalColor.transparent)
    painter = QPainter(out)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    path = QPainterPath()
    path.addRoundedRect(QRectF(0, 0, w, h), radius * dpr, radius * dpr)
    painter.setClipPath(path)
    painter.drawPixmap(0, 0, scaled, x, y, w, h)
    painter.end()
    out.setDevicePixelRatio(dpr)
    return out


def rounded_top(pm: QPixmap, width: int, height: int, radius: float, dpr: float = 1.0) -> QPixmap:
    """Обложка карточки: скруглены только верхние углы."""
    w, h = int(width * dpr), int(height * dpr)
    scaled = pm.scaled(w, h, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                       Qt.TransformationMode.SmoothTransformation)
    x = max(0, (scaled.width() - w) // 2)
    y = max(0, (scaled.height() - h) // 2)
    out = QPixmap(w, h)
    out.fill(Qt.GlobalColor.transparent)
    painter = QPainter(out)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    r = radius * dpr
    path = QPainterPath()
    path.moveTo(0, h)
    path.lineTo(0, r)
    path.quadTo(0, 0, r, 0)
    path.lineTo(w - r, 0)
    path.quadTo(w, 0, w, r)
    path.lineTo(w, h)
    path.closeSubpath()
    painter.setClipPath(path)
    painter.drawPixmap(0, 0, scaled, x, y, w, h)
    painter.end()
    out.setDevicePixelRatio(dpr)
    return out


def letter_avatar(text: str, size: int, radius: float, dpr: float = 1.0) -> QPixmap:
    """Квадратный аватар с градиентом (цвет зависит от текста) и первой буквой."""
    colors = list(ACCENTS.values())
    digest = int(hashlib.md5((text or "?").encode("utf-8")).hexdigest(), 16)
    c1, c2 = colors[digest % len(colors)]
    s = int(size * dpr)
    pm = QPixmap(s, s)
    pm.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    grad = QLinearGradient(QPointF(0, 0), QPointF(s, s))
    grad.setColorAt(0, QColor(c1))
    grad.setColorAt(1, QColor(c2))
    path = QPainterPath()
    path.addRoundedRect(QRectF(0, 0, s, s), radius * dpr, radius * dpr)
    painter.fillPath(path, grad)
    letter = (text.strip()[:1] or "?").upper()
    font = app_font(size * 0.36, QFont.Weight.Bold, display=True)
    font.setPointSizeF(max(6.0, size * 0.36))
    painter.setFont(font)
    painter.setPen(QColor(255, 255, 255, 235))
    painter.drawText(QRectF(0, 0, s, s), Qt.AlignmentFlag.AlignCenter, letter)
    painter.end()
    pm.setDevicePixelRatio(dpr)
    return pm


def skin_face(skin: QPixmap, size: int, dpr: float = 1.0) -> QPixmap:
    """Лицо игрока из текстуры скина (слой лица + слой «шапки»), без сглаживания."""
    image = skin.toImage()
    if image.width() < 64:
        return QPixmap()
    scale = image.width() // 64
    face = image.copy(8 * scale, 8 * scale, 8 * scale, 8 * scale)
    hat = image.copy(40 * scale, 8 * scale, 8 * scale, 8 * scale)
    s = int(size * dpr)
    out = QPixmap(s, s)
    out.fill(Qt.GlobalColor.transparent)
    painter = QPainter(out)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
    path = QPainterPath()
    path.addRoundedRect(QRectF(0, 0, s, s), s * 0.18, s * 0.18)
    painter.setClipPath(path)
    painter.drawImage(QRectF(0, 0, s, s), face)
    painter.drawImage(QRectF(0, 0, s, s), hat)
    painter.end()
    out.setDevicePixelRatio(dpr)
    return out
