"""Самопроверка собранной программы: LumenLauncher.exe --self-test <файл-результата.json>.

Проверяет то, что чаще всего теряется при упаковке: все модули, плагины изображений Qt, файлы данных
minecraft-launcher-lib, перевод, SVG-иконки, сеть. Окно не открывается; код выхода 0 — всё в порядке.
"""
from __future__ import annotations

import importlib
import json
import pkgutil
import shutil
import sys
import tempfile
import traceback
from pathlib import Path


def run_self_test(out: str | None) -> int:
    results: dict[str, object] = {"frozen": bool(getattr(sys, "frozen", False)), "checks": {}}
    checks: dict[str, str] = results["checks"]  # type: ignore[assignment]

    def check(name: str, fn) -> None:
        try:
            value = fn()
            checks[name] = "ok" + (f": {value}" if value not in (None, True) else "")
        except Exception as exc:  # noqa: BLE001 — собираем все сбои в отчёт
            checks[name] = f"FAIL: {exc.__class__.__name__}: {exc}"
            results.setdefault("tracebacks", {})[name] = traceback.format_exc()  # type: ignore[index]

    def modules() -> int:
        import lumen

        names = [m.name for m in pkgutil.walk_packages(lumen.__path__, "lumen.")]
        for name in names:
            importlib.import_module(name)
        return len(names)

    def image_formats() -> str:
        from PySide6.QtGui import QImageReader

        formats = {bytes(f).decode() for f in QImageReader.supportedImageFormats()}
        missing = {"png", "jpg", "webp", "svg", "ico", "gif"} - formats
        if missing:
            raise RuntimeError(f"нет форматов {sorted(missing)}")
        return "png jpg webp svg ico gif"

    def svg_icon() -> str:
        from .ui.icons import pixmap

        pm = pixmap("play", "#ffffff", 32)
        if pm.isNull():
            raise RuntimeError("иконка не отрисована")
        return f"{pm.width()}x{pm.height()}"

    def mll_data() -> str:
        from minecraft_launcher_lib._helper import get_user_agent

        return get_user_agent()

    def translation() -> int:
        from .i18n import set_language, t

        set_language("en")
        try:
            if t("Играть") != "Play":
                raise RuntimeError("перевод не загрузился")
        finally:
            set_language("ru")
        from .i18n.en import STRINGS

        return len(STRINGS)

    def services_and_network() -> str:
        from .services import Services

        # лог лаунчера держит файл открытым до выхода — временную папку чистим «по возможности»
        tmp = tempfile.mkdtemp(prefix="lumen-selftest-")
        try:
            services = Services(Path(tmp))
            try:
                versions = services.manifest.load()
                return f"версий в манифесте: {len(versions)}"
            finally:
                services.shutdown()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def distribution() -> str:
        from .distribution import app_dir, load

        return f"{app_dir()} ({', '.join(load()) or 'без distribution.json значений'})"

    check("modules", modules)
    check("image_formats", image_formats)
    check("svg_icon", svg_icon)
    check("minecraft_launcher_lib_data", mll_data)
    check("translation", translation)
    check("distribution", distribution)
    check("services_and_network", services_and_network)
    ok = all(v.startswith("ok") for v in checks.values())
    results["ok"] = ok
    text = json.dumps(results, ensure_ascii=False, indent=2)
    if out:
        Path(out).write_text(text, encoding="utf-8")
    elif sys.stdout is not None:
        print(text)
    return 0 if ok else 1
