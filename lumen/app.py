"""Точка запуска приложения: QApplication, одиночный экземпляр, тема, главное окно."""
from __future__ import annotations

import getpass
import logging
import os
import sys
import traceback

from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication, QMessageBox

from . import APP_ID, APP_NAME, VERSION

log = logging.getLogger(__name__)


def _install_excepthook() -> None:
    def hook(exc_type, exc, tb) -> None:
        text = "".join(traceback.format_exception(exc_type, exc, tb))
        log.error("Необработанное исключение:\n%s", text)
        try:
            from .ui.dialogs.base import show_error

            show_error(QApplication.activeWindow(), "Непредвиденная ошибка", str(exc) or exc_type.__name__, text)
        except Exception:
            pass

    sys.excepthook = hook


def _splash():
    """Заставка на время загрузки: логотип и название в тёмной теме."""
    from PySide6.QtCore import QRectF
    from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPixmap
    from PySide6.QtWidgets import QSplashScreen

    from .ui.icons import logo_pixmap

    dpr = QGuiApplication.primaryScreen().devicePixelRatio() if QGuiApplication.primaryScreen() else 1.0
    w, h = 420, 240
    pm = QPixmap(int(w * dpr), int(h * dpr))
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    path = QPainterPath()
    path.addRoundedRect(QRectF(0, 0, w, h), 18, 18)
    painter.fillPath(path, QColor("#0E1014"))
    painter.setPen(QColor("#232833"))
    painter.drawPath(path)
    painter.drawPixmap(int(w / 2 - 32), 52, logo_pixmap(64))
    font = QFont()
    font.setFamilies(["Segoe UI Variable Display", "Segoe UI"])
    font.setPointSizeF(18)
    font.setWeight(QFont.Weight.Bold)
    painter.setFont(font)
    painter.setPen(QColor("#E9ECF2"))
    painter.drawText(QRectF(0, 128, w, 36), Qt.AlignmentFlag.AlignCenter, APP_NAME)
    font.setPointSizeF(9)
    font.setWeight(QFont.Weight.Normal)
    painter.setFont(font)
    painter.setPen(QColor("#8A93A6"))
    painter.drawText(QRectF(0, 168, w, 24), Qt.AlignmentFlag.AlignCenter, f"v{VERSION}")
    painter.end()
    splash = QSplashScreen(pm)
    splash.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
    splash.show()
    QApplication.processEvents()
    return splash


def _update_from_command_line() -> int:
    """LumenLauncher.exe --update — то же, что кнопка «Обновить»: проверить, скачать, поставить и перезапустить.

    Коды выхода: 0 — обновление скачано и ставится (или версия уже последняя), 1 — ошибка, 2 — эта копия
    обновляется только установщиком вручную (macOS/Linux, запуск из исходников).
    """
    from .services import Services

    services = Services()
    try:
        info = services.updater.check()
        if info is None:
            log.info("--update: установлена последняя версия %s", VERSION)
            return 0
        if not info.in_app:
            log.info("--update: версия %s ставится вручную: %s", info.version, info.download_page or info.mode)
            return 2
        op = services.tasks.submit(f"update {info.version}", lambda ctx: services.updater.download(info, ctx),
                                   kind="update", silent=True)
        package = op.wait()
        services.updater.apply_on_exit(info, package)
        log.info("--update: %s скачано, установка начнётся после выхода", info.version)
        return 0
    except Exception:
        log.exception("--update: не удалось обновить лаунчер")
        return 1
    finally:
        services.shutdown()


def run(argv: list[str] | None = None) -> int:
    argv = argv if argv is not None else sys.argv
    if os.name == "nt":
        try:
            import ctypes

            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(f"{APP_ID}.{VERSION}")
        except Exception:
            pass
    QGuiApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication(argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationVersion(VERSION)
    app.setOrganizationName("Lumen")

    if "--self-test" in argv:
        from .selftest import run_self_test

        out = argv[argv.index("--self-test") + 1] if len(argv) > argv.index("--self-test") + 1 else None
        return run_self_test(out)

    # один экземпляр на папку данных: копия для разработки и установленная программа не мешают друг другу
    import hashlib

    from .core.paths import default_data_root

    root_key = hashlib.sha1(str(default_data_root()).lower().encode()).hexdigest()[:10]
    server_name = f"{APP_ID}-{getpass.getuser()}-{root_key}"
    probe = QLocalSocket()
    probe.connectToServer(server_name)
    if probe.waitForConnected(300):  # лаунчер уже запущен — просим его показать окно
        if "--update" in argv:
            log.warning("--update: лаунчер уже запущен — обновление из него самого («Настройки → Обновления»)")
            return 3
        probe.write(b"show")
        probe.flush()
        probe.waitForBytesWritten(500)
        return 0

    if "--update" in argv:
        return _update_from_command_line()

    splash = _splash()
    from .services import Services

    try:
        services = Services()
    except Exception as exc:  # фатальная ошибка инициализации (диск, права доступа…)
        traceback.print_exc()
        splash.close()
        QMessageBox.critical(None, APP_NAME, f"Не удалось запустить лаунчер:\n{exc}")
        return 1

    from .ui.async_utils import init_async
    from .ui.images import init_images
    from .ui.main_window import MainWindow
    from .ui.theme import app_font, init_theme
    from .ui.wheel_guard import install_wheel_guard

    init_async()
    install_wheel_guard(app)
    manager = init_theme(services.paths.cache / "theme")
    manager.animations = bool(services.settings.get("animations"))
    manager.apply(services.settings.get("theme"), services.settings.get("accent"))
    app.setFont(app_font(10))
    init_images(services.http, services.paths.images)
    _install_excepthook()

    window = MainWindow(services)
    window.show()
    splash.finish(window)

    server = QLocalServer()
    QLocalServer.removeServer(server_name)
    server.listen(server_name)

    def activate() -> None:
        conn = server.nextPendingConnection()
        if conn is not None:
            conn.deleteLater()
        window.showNormal()
        window.raise_()
        window.activateWindow()

    server.newConnection.connect(activate)

    window.ctx.updates.report_previous()  # «Лаунчер обновлён до …» после установки обновления
    if services.settings.get("check_updates_on_start") and services.updater.configured:
        window.ctx.updates.check(manual=False)  # новая версия — уведомление с кнопкой «Обновить»

    code = app.exec()
    server.close()
    services.shutdown()
    if app.property("lumen_restart"):
        from PySide6.QtCore import QProcess

        if getattr(sys, "frozen", False):
            QProcess.startDetached(sys.executable, list(argv[1:]))
        else:
            script = os.path.abspath(argv[0]) if argv and argv[0].endswith(".py") else \
                os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "main.py")
            QProcess.startDetached(sys.executable, [script] + list(argv[1:]))
    return code
