"""Установка модпака: выбор версии Minecraft, версии модпака и названия новой сборки."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QComboBox, QFormLayout, QHBoxLayout, QLineEdit, QSizePolicy, QVBoxLayout,
                               QWidget)

from ...core.utils import format_date, human_size
from ...i18n import t
from ...mods import modpacks
from ...mods.models import ModVersion
from ...profiles.models import LOADER_NAMES
from ..async_utils import run_async
from ..widgets.common import Avatar, Spinner, button, label
from .base import Dialog

_KINDS = {"beta": "Бета", "alpha": "Альфа"}


def version_title(v: ModVersion) -> str:
    """«1.2.3 · бета · 12 марта 2025» — тип показываем, только если это не релиз."""
    parts = [v.version_number or v.name]
    if v.version_type in _KINDS:
        parts.append(t(_KINDS[v.version_type]).lower())
    if v.date_published:
        parts.append(format_date(v.date_published))
    return " · ".join(parts)


def loaders_title(v: ModVersion) -> str:
    names = [LOADER_NAMES.get(x, x.capitalize()) for x in v.loaders if x != "minecraft"]
    return ", ".join(names) or "Vanilla"


class ModpackInstallDialog(Dialog):
    """После «Установить» в self.version_id — выбранная версия модпака, в self.profile_name — название сборки."""

    def __init__(self, ctx, provider_name: str, project_id: str, title: str, icon_url: str | None = None,
                 author: str = "", preferred_mc: str | None = None) -> None:
        super().__init__(ctx.window, t("Установка модпака"),
                         t("Модпак установится как новая сборка — со своей папкой, модами и настройками. "
                           "Остальные сборки не изменятся."), width=600)
        self.ctx = ctx
        self.services = ctx.services
        self.provider = self.services.providers[provider_name]
        self.project_id = project_id
        self.project_title = title
        self.preferred_mc = preferred_mc
        self.version_id: str | None = None
        self.profile_name = title
        self._versions: list[ModVersion] = []
        self._name_edited = False

        head = QHBoxLayout()
        head.setSpacing(14)
        avatar = Avatar(56, 14)
        avatar.set_image(icon_url, title)
        head.addWidget(avatar)
        texts = QVBoxLayout()
        texts.setSpacing(2)
        texts.addWidget(label(title, "h2", wrap=True))
        if author:
            texts.addWidget(label(t("от {name}", name=author), "muted"))
        head.addLayout(texts, 1)
        self.body.addLayout(head)

        self.form_widget = QWidget()
        form = QFormLayout(self.form_widget)
        form.setContentsMargins(0, 4, 0, 0)
        form.setHorizontalSpacing(16)
        form.setVerticalSpacing(12)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.mc_combo = QComboBox()
        self.mc_combo.setMinimumWidth(300)
        self.mc_combo.currentIndexChanged.connect(self._on_mc)
        form.addRow(label(t("Версия Minecraft"), "muted"), self.mc_combo)
        self.pack_combo = QComboBox()
        self.pack_combo.currentIndexChanged.connect(self._on_pack)
        form.addRow(label(t("Версия модпака"), "muted"), self.pack_combo)
        self.loader_label = label("—")
        form.addRow(label(t("Загрузчик"), "muted"), self.loader_label)
        self.name_edit = QLineEdit(title)
        self.name_edit.setMaxLength(64)
        self.name_edit.textEdited.connect(self._on_name_edited)
        form.addRow(label(t("Название сборки"), "muted"), self.name_edit)
        self.form_widget.setEnabled(False)
        for combo in (self.mc_combo, self.pack_combo):
            combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.body.addWidget(self.form_widget)

        status = QHBoxLayout()
        self.spinner = Spinner(18)
        status.addWidget(self.spinner)
        self.info = label(t("Получение версий модпака…"), "faint", wrap=True)
        status.addWidget(self.info, 1)
        self.retry_btn = button(t("Повторить"), "refresh", None, self._load)
        self.retry_btn.hide()
        status.addWidget(self.retry_btn)
        self.body.addLayout(status)

        self.add_button(t("Отмена"), None, self.reject)
        self.install_btn = self.add_button(t("Установить"), "primary", self._accept, "download", default=True)
        self.install_btn.setEnabled(False)
        self._load()

    # ------------------------------------------------------------------ загрузка
    def _load(self) -> None:
        self.retry_btn.hide()
        self.spinner.show()
        self.info.setText(t("Получение версий модпака…"))
        provider, project_id, manifest = self.provider, self.project_id, self.services.manifest

        def job():
            versions = provider.get_versions(project_id)
            try:
                order = [v.id for v in manifest.load()]
            except Exception:  # noqa: BLE001 — без манифеста просто отсортируем по номеру
                order = []
            return versions, order

        run_async(job, on_done=self._loaded, on_error=self._failed, owner=self)

    def _failed(self, exc: Exception) -> None:
        self.spinner.hide()
        self.info.setText(t("Не удалось получить версии модпака: {error}", error=str(exc)))
        self.retry_btn.show()

    def _loaded(self, result) -> None:
        versions, order = result
        self.spinner.hide()
        self._versions = modpacks.installable(versions)
        available = modpacks.mc_versions(self._versions, order)
        if not available:
            self.info.setText(t("У модпака нет файлов для установки."))
            return
        self.mc_combo.blockSignals(True)
        self.mc_combo.clear()
        for mc in available:
            count = len(modpacks.versions_for(self._versions, mc))
            text = t("{mc} · версий модпака: {n}", mc=mc, n=count)
            if not modpacks.has_stable(self._versions, mc):
                text += " · " + t("только тестовые")
            self.mc_combo.addItem(text, mc)
        chosen = modpacks.default_mc_version(available, self.preferred_mc, self._versions)
        self.mc_combo.setCurrentIndex(max(0, self.mc_combo.findData(chosen)))
        self.mc_combo.blockSignals(False)
        self.form_widget.setEnabled(True)
        self._on_mc()

    # ------------------------------------------------------------------ выбор
    def selected_mc(self) -> str | None:
        return self.mc_combo.currentData()

    def selected_version(self) -> ModVersion | None:
        vid = self.pack_combo.currentData()
        return next((v for v in self._versions if v.id == vid), None)

    def _on_mc(self, _index: int = 0) -> None:
        mc = self.selected_mc()
        candidates = modpacks.versions_for(self._versions, mc) if mc else []
        best = modpacks.default_version(candidates)
        self.pack_combo.blockSignals(True)
        self.pack_combo.clear()
        for v in candidates:
            self.pack_combo.addItem(version_title(v), v.id)
        if best is not None:
            self.pack_combo.setCurrentIndex(max(0, self.pack_combo.findData(best.id)))
        self.pack_combo.blockSignals(False)
        self._on_pack()

    def _on_pack(self, _index: int = 0) -> None:
        v = self.selected_version()
        self.install_btn.setEnabled(v is not None)
        if v is None:
            self.loader_label.setText("—")
            return
        self.loader_label.setText(loaders_title(v))
        size = v.primary_file.size if v.primary_file else None
        parts = [t("Minecraft {mc}", mc=self.selected_mc())]
        if size:
            parts.append(t("архив модпака {size}", size=human_size(size)))
        parts.append(t("игра, загрузчик и моды скачаются при установке"))
        self.info.setText(" · ".join(parts))
        if not self._name_edited:
            self.name_edit.setText(modpacks.suggest_name(self.project_title, self.selected_mc() or "",
                                                [p.name for p in self.services.profiles.list()]))

    def _on_name_edited(self, _text: str) -> None:
        self._name_edited = True

    def _accept(self) -> None:
        v = self.selected_version()
        if v is None:
            return
        self.version_id = v.id
        self.profile_name = self.name_edit.text().strip() or self.project_title
        self.accept()
