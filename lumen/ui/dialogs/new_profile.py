"""Создание сборки: версия Minecraft (из официального манифеста), загрузчик и его версия."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QCheckBox, QComboBox, QFileDialog, QFormLayout, QHBoxLayout, QLineEdit, QWidget

from ...core.errors import LauncherError
from ...i18n import t
from ...profiles.models import LOADER_NAMES, Profile
from ...versions.manifest import type_label
from ..async_utils import run_async
from ..widgets.common import Segmented, Spinner, button, label
from .base import Dialog

LOADER_OPTIONS = [("vanilla", "Vanilla"), ("fabric", "Fabric"), ("forge", "Forge"), ("neoforge", "NeoForge"),
                  ("quilt", "Quilt")]


def version_range_hint(loader: str, available: list[str], releases: list[str]) -> str:
    """Подсказка: с какими версиями Minecraft работает загрузчик (releases — все релизы, от новых к старым)."""
    if not releases:
        return ""
    if loader == "vanilla":
        return t("Все релизы Minecraft: от {newest} до {oldest}.", newest=releases[0], oldest=releases[-1])
    known = set(available)
    supported = [v for v in releases if v in known]
    if not supported:
        return ""
    oldest = supported[-1]
    if oldest == releases[-1]:
        return ""
    if loader == "forge":
        return t("Forge устанавливается для Minecraft {oldest} и новее; более старые версии — в Vanilla.",
                 oldest=oldest)
    return t("{loader} работает с Minecraft {oldest} и новее; более старые версии — в Vanilla или Forge.",
             loader=LOADER_NAMES.get(loader, loader), oldest=oldest)


class VersionPicker(QWidget):
    """Выбор версии Minecraft + загрузчика + версии загрузчика. Используется при создании и в настройках сборки."""

    def __init__(self, ctx, mc_version: str | None = None, loader: str = "vanilla",
                 loader_version: str | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.services = ctx.services
        self._initial = (mc_version, loader, loader_version)
        form = QFormLayout(self)
        form.setContentsMargins(0, 0, 0, 0)
        form.setHorizontalSpacing(16)
        form.setVerticalSpacing(12)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)

        self.loader_seg = Segmented([(k, v) for k, v in LOADER_OPTIONS], loader)
        self.loader_seg.changed.connect(self._on_loader)
        form.addRow(label(t("Загрузчик"), "muted"), self.loader_seg)

        version_row = QHBoxLayout()
        version_row.setSpacing(14)
        self.version_combo = QComboBox()
        self.version_combo.setMinimumWidth(240)
        self.version_combo.setMaxVisibleItems(18)
        self.version_combo.currentIndexChanged.connect(self._on_version)
        version_row.addWidget(self.version_combo, 1)
        self.snapshots = QCheckBox(t("Снапшоты"))
        self.snapshots.setChecked(bool(self.services.settings.get("show_snapshots")))
        self.old = QCheckBox(t("Alpha/Beta"))
        self.old.setChecked(bool(self.services.settings.get("show_old_versions")))
        self.snapshots.toggled.connect(self._fill_versions)
        self.old.toggled.connect(self._fill_versions)
        version_row.addWidget(self.snapshots)
        version_row.addWidget(self.old)
        self.version_spinner = Spinner(16)
        version_row.addWidget(self.version_spinner)
        form.addRow(label(t("Версия Minecraft"), "muted"), version_row)

        loader_row = QHBoxLayout()
        self.loader_combo = QComboBox()
        self.loader_combo.setMinimumWidth(240)
        loader_row.addWidget(self.loader_combo, 1)
        self.loader_spinner = Spinner(16)
        self.loader_spinner.hide()
        loader_row.addWidget(self.loader_spinner)
        self.loader_label = label(t("Версия загрузчика"), "muted")
        form.addRow(self.loader_label, loader_row)
        self.hint = label("", "faint", wrap=True)
        form.addRow("", self.hint)

        self._versions = []
        self._supported: dict[str, set[str]] = {}
        self._range_hint = ""
        self._load_manifest()
        self._on_loader(loader, initial=True)

    # ---- данные ----
    def _load_manifest(self) -> None:
        self.version_spinner.show()
        run_async(self.services.manifest.load, on_done=self._manifest_loaded, on_error=self._manifest_failed,
                  owner=self)

    def _manifest_loaded(self, versions) -> None:
        self.version_spinner.hide()
        self._versions = versions
        mc = self._initial[0]
        info = next((v for v in versions if v.id == mc), None)
        if info is not None and info.is_snapshot:
            self.snapshots.setChecked(True)
        if info is not None and info.is_old:
            self.old.setChecked(True)
        self._fill_versions()
        if self.services.manifest.offline:
            self.hint.setText(t("Нет сети — показана сохранённая копия списка версий"))

    def _manifest_failed(self, exc: Exception) -> None:
        self.version_spinner.hide()
        self.hint.setText(t("Не удалось загрузить список версий: {error}", error=str(exc)))

    def _fill_versions(self) -> None:
        current = self.version_combo.currentData() or self._initial[0]
        loader = self.loader_seg.current()
        supported = self._supported.get(loader)
        self.version_combo.blockSignals(True)
        self.version_combo.clear()
        for v in self._versions:
            if v.is_snapshot and not self.snapshots.isChecked():
                continue
            if v.is_old and not self.old.isChecked():
                continue
            if loader != "vanilla" and supported is not None and v.id not in supported:
                continue
            text = v.id if v.is_release else f"{v.id}  ·  {type_label(v.type)}"
            self.version_combo.addItem(text, v.id)
        index = self.version_combo.findData(current)
        self.version_combo.setCurrentIndex(index if index >= 0 else 0)
        self.version_combo.blockSignals(False)
        releases = [v.id for v in self._versions if v.is_release]
        if loader == "vanilla" or supported is not None:
            self._range_hint = version_range_hint(loader, list(supported or ()), releases)
            self.hint.setText(self._range_hint)
        self._on_version()

    def _on_loader(self, loader: str, initial: bool = False) -> None:
        vanilla = loader == "vanilla"
        self.loader_combo.setVisible(not vanilla)
        self.loader_label.setVisible(not vanilla)
        if vanilla:
            self.loader_spinner.hide()
            self.hint.setText("")
            self._fill_versions()
            return
        if loader in self._supported:
            self._fill_versions()
            return
        self.loader_spinner.show()

        def done(versions: set[str], key: str = loader) -> None:
            self._supported[key] = versions
            self.loader_spinner.hide()
            if self.loader_seg.current() == key:
                self._fill_versions()

        def failed(exc: Exception) -> None:
            self.loader_spinner.hide()
            self.hint.setText(t("Не удалось получить версии {loader}: {error}", loader=LOADER_NAMES[loader],
                                error=str(exc)))

        run_async(self.services.loaders.supported_mc_versions, loader, on_done=done, on_error=failed, owner=self)

    def _on_version(self) -> None:
        loader = self.loader_seg.current()
        mc = self.version_combo.currentData()
        self.loader_combo.clear()
        if loader == "vanilla" or not mc:
            return
        self.loader_spinner.show()
        self.loader_combo.setEnabled(False)

        def done(versions, key=(loader, mc)) -> None:
            if (self.loader_seg.current(), self.version_combo.currentData()) != key:
                return
            self.loader_spinner.hide()
            self.loader_combo.setEnabled(True)
            self.loader_combo.clear()
            if not versions:
                self.hint.setText(t("{loader} пока не поддерживает Minecraft {mc}", loader=LOADER_NAMES[loader], mc=mc))
                return
            self.hint.setText(self._range_hint)
            for v in versions:
                suffix = t(" (рекомендуется)") if v.recommended else ("" if v.stable else t(" (бета)"))
                self.loader_combo.addItem(v.version + suffix, v.version)
            wanted = self._initial[2] if self._initial[1] == loader and self._initial[0] == mc else None
            idx = self.loader_combo.findData(wanted) if wanted else -1
            if idx < 0:
                idx = next((i for i, v in enumerate(versions) if v.recommended), 0)
            self.loader_combo.setCurrentIndex(idx)

        def failed(exc: Exception) -> None:
            self.loader_spinner.hide()
            self.hint.setText(str(exc))

        run_async(self.services.loaders.loader_versions, loader, mc, on_done=done, on_error=failed, owner=self)

    # ---- результат ----
    def value(self) -> tuple[str | None, str, str | None]:
        loader = self.loader_seg.current()
        lv = self.loader_combo.currentData() if loader != "vanilla" else None
        return self.version_combo.currentData(), loader, lv

    def is_valid(self) -> bool:
        mc, loader, lv = self.value()
        return bool(mc) and (loader == "vanilla" or bool(lv))


class NewProfileDialog(Dialog):
    def __init__(self, ctx, parent: QWidget | None = None, mc_version: str | None = None,
                 loader: str = "fabric") -> None:
        super().__init__(parent, t("Новая сборка"), t("У каждой сборки своя папка, моды, настройки и память."),
                         width=620)
        self.ctx = ctx
        self.created: Profile | None = None
        self._icon_path: Path | None = None
        form = QFormLayout()
        form.setHorizontalSpacing(16)
        name_row = QHBoxLayout()
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText(t("Например: Выживание с друзьями"))
        name_row.addWidget(self.name_edit, 1)
        self.icon_btn = button(t("Иконка…"), "image", None, self._pick_icon)
        name_row.addWidget(self.icon_btn)
        form.addRow(label(t("Название"), "muted"), name_row)
        self.body.addLayout(form)
        latest = None
        try:
            latest = ctx.services.manifest.latest_release() if ctx.services.manifest._versions else None
        except LauncherError:
            latest = None
        self.picker = VersionPicker(ctx, mc_version or latest, loader)
        self.body.addWidget(self.picker)
        self.install_now = QCheckBox(t("Сразу скачать файлы игры"))
        self.install_now.setChecked(True)
        self.body.addWidget(self.install_now)
        self.add_button(t("Отмена"), None, self.reject)
        self.create_btn = self.add_button(t("Создать"), "primary", self._create, "plus", default=True)

    def _pick_icon(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, t("Иконка сборки"), "", t("Изображения (*.png *.jpg *.jpeg *.webp *.gif)"))
        if path:
            self._icon_path = Path(path)
            self.icon_btn.setText(Path(path).name[:18])

    def _create(self) -> None:
        if not self.picker.is_valid():
            self.picker.hint.setText(t("Выберите версию Minecraft и версию загрузчика"))
            return
        mc, loader, lv = self.picker.value()
        name = self.name_edit.text().strip() or (f"{LOADER_NAMES[loader]} {mc}" if loader != "vanilla" else f"Minecraft {mc}")
        services = self.ctx.services
        try:
            profile = services.profiles.create(name, mc, loader, lv)
            if self._icon_path:
                services.profiles.set_icon(profile.id, self._icon_path)
        except LauncherError as exc:
            self.picker.hint.setText(str(exc))
            return
        self.created = profile
        if self.install_now.isChecked():
            def job(ctx):
                version_id, loader_version = services.loaders.ensure(loader, mc, lv, ctx)
                current = services.profiles.require(profile.id)
                current.version_id = version_id
                if loader != "vanilla":
                    current.loader_version = loader_version
                services.profiles.save(current)
                return version_id

            self.ctx.run(t("Установка «{name}»", name=name), job, kind="install", key=f"install:{profile.id}",
                         success=t("Сборка «{name}» готова к игре", name=name))
        self.accept()
