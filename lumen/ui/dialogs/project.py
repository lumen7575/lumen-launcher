"""Карточка проекта (мода/ресурспака/шейдера/модпака): описание, галерея, версии, установка."""
from __future__ import annotations

import re
from typing import Callable

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QDialog, QHBoxLayout, QHeaderView, QLabel, QScrollArea,
                               QTableWidget, QTableWidgetItem, QTabWidget, QTextBrowser, QVBoxLayout, QWidget)

from ...core.utils import format_date, human_count, open_url
from ...i18n import t
from ...mods.models import ModVersion, ProjectDetails, compatible_loaders
from ...profiles.models import Profile
from ..async_utils import run_async
from ..images import images, rounded
from ..widgets.common import (Avatar, Card, FlowLayout, Spinner, badge, button, clear_layout, label)


def _clean_markdown(text: str) -> str:
    # картинка-ссылка [![alt](img)](url) → обычная ссылка [alt](url)
    text = re.sub(r"\[!\[([^\]]*)\]\([^)]*\)\]\(([^)\s]+)[^)]*\)",
                  lambda m: f"[{m.group(1) or t('ссылка')}]({m.group(2)})", text)
    text = re.sub(r"!\[([^\]]*)\]\(([^)\s]+)[^)]*\)", lambda m: f"[🖼 {m.group(1) or t('изображение')}]({m.group(2)})", text)
    text = re.sub(r"<a [^>]*href=[\"']([^\"']+)[\"'][^>]*>\s*<img[^>]*?(?:alt=[\"']([^\"']*)[\"'])?[^>]*>\s*</a>",
                  lambda m: f"[{m.group(2) or t('ссылка')}]({m.group(1)})", text, flags=re.I)
    text = re.sub(r"<img[^>]*src=[\"']([^\"']+)[\"'][^>]*>", lambda m: f"[🖼 {t('изображение')}]({m.group(1)})", text,
                  flags=re.I)
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.I)
    text = re.sub(r"<a [^>]*href=[\"']([^\"']+)[\"'][^>]*>(.*?)</a>", lambda m: f"[{m.group(2) or m.group(1)}]"
                  f"({m.group(1)})", text, flags=re.I | re.S)
    text = re.sub(r"<h([1-6])[^>]*>(.*?)</h\1>", lambda m: "\n" + "#" * int(m.group(1)) + " " + m.group(2) + "\n",
                  text, flags=re.I | re.S)
    text = re.sub(r"</?(p|div|center|span|details|summary|ul|ol|li|b|strong|i|em|u|sup|sub|font|table|tr|td|th|"
                  r"tbody|thead|picture|source|video|iframe)[^>]*>", "", text, flags=re.I)
    return text


def _clean_html(html: str) -> str:
    html = re.sub(r"<img[^>]*src=[\"']([^\"']+)[\"'][^>]*>",
                  lambda m: f"<a href='{m.group(1)}'>🖼 {t('изображение')}</a>", html, flags=re.I)
    html = re.sub(r"<(iframe|video|script|style)[^>]*>.*?</\1>", "", html, flags=re.I | re.S)
    return html


class ImageViewer(QDialog):
    def __init__(self, parent: QWidget | None, url: str, title: str) -> None:
        super().__init__(parent)
        self.setWindowTitle(title or t("Изображение"))
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 12, 12, 12)
        self.image = QLabel()
        self.image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.image.setMinimumSize(640, 360)
        lay.addWidget(self.image)
        self.resize(1100, 680)
        images().request(url, self._set, owner=self)

    def _set(self, pm: QPixmap) -> None:
        self.image.setPixmap(pm.scaled(self.image.size(), Qt.AspectRatioMode.KeepAspectRatio,
                                       Qt.TransformationMode.SmoothTransformation))


class ProjectDialog(QDialog):
    def __init__(self, ctx, provider_name: str, project_id: str, profile: Profile | None, content_type: str,
                 on_install: Callable[[str | None], None] | None, installed: bool = False) -> None:
        super().__init__(ctx.window)
        self.ctx = ctx
        self.services = ctx.services
        self.provider_name = provider_name
        self.provider = self.services.providers[provider_name]
        self.project_id = project_id
        self.profile = profile
        self.content_type = content_type
        self.on_install = on_install
        self.project: ProjectDetails | None = None
        self.setWindowTitle(t("Проект"))
        self.resize(1040, 760)
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 22, 24, 20)
        root.setSpacing(14)

        head = QHBoxLayout()
        head.setSpacing(16)
        self.avatar = Avatar(76, 18)
        head.addWidget(self.avatar)
        texts = QVBoxLayout()
        texts.setSpacing(3)
        self.title = label(t("Загрузка…"), "h1")
        texts.addWidget(self.title)
        self.byline = label("", "muted")
        texts.addWidget(self.byline)
        self.desc = label("", None, wrap=True)
        texts.addWidget(self.desc)
        head.addLayout(texts, 1)
        btns = QVBoxLayout()
        self.install_btn = button(t("Установить"), "download", "primary", lambda: self._install(None))
        self.install_btn.setEnabled(False)
        if installed:
            self.install_btn.setText(" " + t("Переустановить / сменить версию"))
        if on_install is None:
            self.install_btn.hide()
        btns.addWidget(self.install_btn)
        self.site_btn = button(t("Открыть на сайте"), "external", None, self._open_site)
        btns.addWidget(self.site_btn)
        btns.addStretch(1)
        head.addLayout(btns)
        root.addLayout(head)

        body = QHBoxLayout()
        body.setSpacing(16)
        self.tabs = QTabWidget()
        self.text = QTextBrowser()
        self.text.setOpenExternalLinks(True)
        self.tabs.addTab(self.text, t("Описание"))
        gallery_scroll = QScrollArea()
        gallery_scroll.setWidgetResizable(True)
        gallery_inner = QWidget()
        self.gallery = FlowLayout(gallery_inner, spacing=12)
        gallery_scroll.setWidget(gallery_inner)
        self.tabs.addTab(gallery_scroll, t("Галерея"))
        versions = QWidget()
        vl = QVBoxLayout(versions)
        vl.setContentsMargins(0, 8, 0, 0)
        vbar = QHBoxLayout()
        self.only_compat = QCheckBox(t("Только подходящие для сборки «{name}»", name=profile.name) if profile
                                     else t("Все версии"))
        self.only_compat.setChecked(profile is not None and content_type != "modpack")
        self.only_compat.setEnabled(profile is not None)
        self.only_compat.toggled.connect(lambda _c: self._load_versions())
        vbar.addWidget(self.only_compat)
        vbar.addStretch(1)
        self.versions_spinner = Spinner(16)
        vbar.addWidget(self.versions_spinner)
        self.install_version_btn = button(t("Установить выбранную"), "download", None, self._install_selected)
        self.install_version_btn.setVisible(on_install is not None)
        vbar.addWidget(self.install_version_btn)
        vl.addLayout(vbar)
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels([t("Версия"), "Minecraft", t("Загрузчики"), t("Тип"), t("Дата"),
                                              t("Загрузки")])
        self.table.verticalHeader().hide()
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setShowGrid(False)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col in range(1, 6):
            self.table.horizontalHeader().setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        vl.addWidget(self.table, 1)
        self.tabs.addTab(versions, t("Версии"))
        self.tabs.currentChanged.connect(lambda i: i == 2 and not self._versions_loaded and self._load_versions())
        body.addWidget(self.tabs, 1)

        self.side = Card(padding=16, spacing=8)
        self.side.setFixedWidth(260)
        body.addWidget(self.side)
        root.addLayout(body, 1)
        self._versions: list[ModVersion] = []
        self._versions_loaded = False
        self.spinner = Spinner(22)
        root.addWidget(self.spinner, 0, Qt.AlignmentFlag.AlignCenter)
        run_async(self.provider.get_project, project_id, on_done=self._loaded, on_error=self._failed, owner=self)

    def _failed(self, exc: Exception) -> None:
        self.spinner.hide()
        self.title.setText(t("Не удалось загрузить проект"))
        self.desc.setText(str(exc))

    def _loaded(self, project: ProjectDetails) -> None:
        self.spinner.hide()
        self.project = project
        self.setWindowTitle(project.title)
        self.avatar.set_image(project.icon_url, project.title)
        self.title.setText(project.title)
        parts = []
        if project.author:
            parts.append(t("автор {name}", name=project.author))
        parts.append(t("{n} загрузок", n=human_count(project.downloads)))
        if project.follows:
            parts.append(t("{n} подписчиков", n=human_count(project.follows)))
        if project.date_modified:
            parts.append(t("обновлён {date}", date=format_date(project.date_modified)))
        self.byline.setText(" · ".join(parts))
        self.desc.setText(project.description)
        self.install_btn.setEnabled(True)
        if project.body_format == "html":
            self.text.setHtml(_clean_html(project.body))
        else:
            self.text.setMarkdown(_clean_markdown(project.body))
        clear_layout(self.gallery)
        if not project.gallery:
            self.gallery.addWidget(label(t("Изображений нет"), "muted"))
        for img in project.gallery[:24]:
            thumb = QLabel()
            thumb.setFixedSize(300, 169)
            thumb.setCursor(Qt.CursorShape.PointingHandCursor)
            thumb.setToolTip(img.title or img.description)
            thumb.mousePressEvent = lambda _e, u=img.url, ti=img.title: ImageViewer(self, u, ti).exec()  # type: ignore
            images().request(img.url, lambda pm, w=thumb: w.setPixmap(rounded(pm, 300, 169, 10,
                                                                               w.devicePixelRatioF())), owner=thumb)
            self.gallery.addWidget(thumb)
        self._fill_side(project)

    def _fill_side(self, p: ProjectDetails) -> None:
        clear_layout(self.side.lay)
        self.side.lay.addWidget(label(t("Информация"), "h3"))
        if p.loaders:
            self.side.lay.addWidget(label(t("Загрузчики"), "faint"))
            row = FlowLayout(spacing=6)
            holder = QWidget()
            holder.setLayout(row)
            for loader in p.loaders[:8]:
                row.addWidget(badge(loader.capitalize()))
            self.side.lay.addWidget(holder)
        if p.game_versions:
            releases = [v for v in p.game_versions if re.match(r"^\d+(\.\d+)+$", v)]
            shown = (releases[-1] + " … " + releases[0]) if len(releases) > 1 else ", ".join(p.game_versions[:3])
            if releases and releases[0] > releases[-1]:
                shown = releases[-1] + " … " + releases[0]
            self.side.lay.addWidget(label(t("Версии Minecraft"), "faint"))
            self.side.lay.addWidget(label(shown, None, wrap=True))
        if p.categories:
            self.side.lay.addWidget(label(t("Категории"), "faint"))
            self.side.lay.addWidget(label(", ".join(c.replace("-", " ") for c in p.categories[:8]), None, wrap=True))
        if p.license:
            self.side.lay.addWidget(label(t("Лицензия"), "faint"))
            self.side.lay.addWidget(label(p.license, None, wrap=True))
        if p.client_side or p.server_side:
            side = {"required": t("обязателен"), "optional": t("необязателен"), "unsupported": t("не нужен")}
            self.side.lay.addWidget(label(t("Клиент: {c} · Сервер: {s}", c=side.get(p.client_side, "—"),
                                            s=side.get(p.server_side, "—")), "faint", wrap=True))
        names = {"source": t("Исходный код"), "issues": t("Сообщить об ошибке"), "wiki": t("Вики"),
                 "discord": "Discord", "website": t("Сайт")}
        for key, url in p.links.items():
            self.side.lay.addWidget(button(names.get(key, key), "link", "ghost", lambda u=url: open_url(u)))
        self.side.lay.addStretch(1)

    def _load_versions(self) -> None:
        self._versions_loaded = True
        self.versions_spinner.show()
        gv = loaders = None
        if self.only_compat.isChecked() and self.profile is not None:
            gv = self.profile.mc_version
            if self.content_type in ("mod",):
                loaders = compatible_loaders(self.profile.loader, self.profile.mc_version) or None

        def done(versions: list[ModVersion]) -> None:
            self.versions_spinner.hide()
            self._versions = versions
            self.table.setRowCount(len(versions))
            kinds = {"release": t("Релиз"), "beta": t("Бета"), "alpha": t("Альфа")}
            for i, v in enumerate(versions):
                self.table.setItem(i, 0, QTableWidgetItem(v.version_number or v.name))
                mc = v.game_versions
                self.table.setItem(i, 1, QTableWidgetItem(", ".join(mc[-3:]) + ("…" if len(mc) > 3 else "")))
                self.table.setItem(i, 2, QTableWidgetItem(", ".join(x.capitalize() for x in v.loaders)))
                self.table.setItem(i, 3, QTableWidgetItem(kinds.get(v.version_type, v.version_type)))
                self.table.setItem(i, 4, QTableWidgetItem(format_date(v.date_published)))
                self.table.setItem(i, 5, QTableWidgetItem(human_count(v.downloads)))

        def failed(exc: Exception) -> None:
            self.versions_spinner.hide()
            self.ctx.error(t("Не удалось получить версии"), exc)

        run_async(lambda: self.provider.get_versions(self.project_id, game_version=gv, loaders=loaders),
                  on_done=done, on_error=failed, owner=self)

    def _install_selected(self) -> None:
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            self.ctx.toast(t("Выберите версию в таблице"))
            return
        version = self._versions[rows[0].row()]
        self._install(version.id)

    def _install(self, version_id: str | None) -> None:
        if self.on_install is not None:
            self.accept()
            self.on_install(version_id)

    def _open_site(self) -> None:
        if self.project is None:
            return
        url = self.project.page_url
        if not url:
            url = self.provider.project_page(self.project)  # type: ignore[attr-defined]
        open_url(url)
