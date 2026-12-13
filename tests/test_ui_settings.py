"""Страница настроек: меню разделов слева, справа — только выбранный раздел."""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from types import SimpleNamespace  # noqa: E402

import pytest  # noqa: E402
from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402


@pytest.fixture()
def page(tmp_path, monkeypatch):
    QApplication.instance() or QApplication([])
    from lumen.services import Services
    from lumen.ui.pages import settings as settings_mod

    # поиск Java и список сред Mojang идут в фоне — в тесте их не запускаем
    monkeypatch.setattr(settings_mod, "run_async", lambda *a, **k: None)
    services = Services(tmp_path)
    ctx = SimpleNamespace(services=services, window=None, toast=lambda *a, **k: None)
    from lumen.ui.update_flow import UpdateFlow

    ctx.updates = UpdateFlow(ctx)
    widget = settings_mod.SettingsPage(ctx)
    yield widget
    widget.deleteLater()
    services.shutdown()


def test_every_menu_item_has_its_section(page):
    from lumen.ui.pages.settings import nav_groups

    keys = [key for _group, items in nav_groups() for key, _icon, _text in items]
    assert len(keys) == len(set(keys))
    assert set(keys) == set(page.sections) == set(page._nav_buttons)
    assert page.stack.count() == len(keys)


def test_opens_first_section_and_switches_by_menu(page):
    assert page.current_section() == "game"
    assert page._nav_buttons["game"].isChecked()

    page._nav_buttons["java"].click()
    assert page.current_section() == "java"
    assert page.stack.currentWidget() is page.sections["java"]
    assert page._nav_buttons["java"].isChecked() and not page._nav_buttons["game"].isChecked()

    page.focus_section("updates")  # так открывают раздел из уведомления об обновлении
    assert page.current_section() == "updates"
    assert page._nav_buttons["updates"].isChecked()

    page.focus_section("нет такого")
    assert page.current_section() == "updates"


def test_java_paths_are_not_wrapped(page):
    assert not page.java_table.wordWrap()
    assert page.java_table.textElideMode() == Qt.TextElideMode.ElideMiddle
