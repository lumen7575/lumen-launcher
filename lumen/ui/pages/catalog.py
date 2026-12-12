"""Каталог модов, ресурспаков, шейдеров и модпаков (Modrinth и CurseForge)."""
from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QComboBox, QDialog, QGridLayout, QHBoxLayout, QPushButton, QVBoxLayout, QWidget

from ...core.utils import format_date, human_count
from ...i18n import t
from ...mods.models import ProjectHit, SearchResult
from ...profiles.models import LOADER_NAMES, Profile
from ..async_utils import Handle, run_async
from ..dialogs.modpack_install import ModpackInstallDialog
from ..dialogs.project import ProjectDialog
from ..widgets.common import (Avatar, Card, EmptyState, FlowLayout, ScrollPage, SearchField, Segmented,
                              Skeleton, Spinner, badge, button, clear_layout, fade_in, label)

PAGE = 20
TYPES = [("mod", "Моды"), ("resourcepack", "Ресурспаки"), ("shader", "Шейдеры"), ("modpack", "Модпаки")]
PLACEHOLDERS = {"mod": "Найти мод… например, Sodium, JEI, Create",
                "resourcepack": "Найти ресурспак… например, Faithful, Fresh Animations",
                "shader": "Найти шейдер… например, Complementary, BSL",
                "modpack": "Найти модпак… например, Fabulously Optimized, All the Mods"}
SORTS = [("relevance", "По релевантности"), ("downloads", "По загрузкам"), ("follows", "По популярности"),
         ("newest", "Новые"), ("updated", "Недавно обновлённые")]


class ResultCard(Card):
    def __init__(self, page: "CatalogPage", hit: ProjectHit, installed: bool) -> None:
        super().__init__(hoverable=True, padding=(16, 14, 16, 14), spacing=14, horizontal=True)
        self.page = page
        self.hit = hit
        self.clicked.connect(lambda: page.open_project(hit.provider, hit.project_id))
        av = Avatar(64, 14)
        av.set_image(hit.icon_url, hit.title)
        self.lay.addWidget(av, 0, Qt.AlignmentFlag.AlignTop)
        body = QVBoxLayout()
        body.setSpacing(3)
        title_text = hit.title + (f"   <span style='font-weight:400; font-size:9pt;'>{t('от {name}', name=hit.author)}"
                                  f"</span>" if hit.author else "")
        title = label(title_text, "h3", wrap=True)
        body.addWidget(title)
        desc = label(hit.description, "muted", wrap=True)
        desc.setMaximumHeight(40)
        body.addWidget(desc)
        stats_wrap = QWidget()
        stats = FlowLayout(stats_wrap, spacing=6)
        stats.addWidget(badge("⬇ " + human_count(hit.downloads)))
        if hit.follows:
            stats.addWidget(badge("♥ " + human_count(hit.follows)))
        if hit.date_modified:
            stats.addWidget(badge(t("обновлён {date}", date=format_date(hit.date_modified))))
        for cat in [c for c in hit.categories if c not in ("fabric", "forge", "neoforge", "quilt")][:3]:
            stats.addWidget(badge(cat.replace("-", " ")))
        body.addWidget(stats_wrap)
        self.lay.addLayout(body, 1)
        side = QVBoxLayout()
        side.setSpacing(6)
        self.install_btn = QPushButton()
        self.install_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.install_btn.setMinimumWidth(150)
        self.install_btn.clicked.connect(self._install)
        side.addWidget(self.install_btn)
        side.addStretch(1)
        self.lay.addLayout(side)
        self.set_state("installed" if installed else "idle")

    def set_state(self, state: str) -> None:
        from ..widgets.common import repolish, themed_icon

        btn = self.install_btn
        profile = self.page.target_profile()
        modpack = self.page.project_type == "modpack"
        if state == "busy":
            btn.setText(" " + t("Подготовка…"))
            btn.setEnabled(False)
            return
        if state == "installed":
            btn.setText(" " + t("Установлено"))
            btn.setProperty("variant", None)
            themed_icon(btn, "check", "accent")
            btn.setEnabled(True)
        elif modpack:
            btn.setText(" " + t("Установить"))
            btn.setProperty("variant", "primary")
            themed_icon(btn, "download", "on_accent")
            btn.setEnabled(True)
            btn.setToolTip(t("Выбрать версию Minecraft и установить как новую сборку"))
        else:
            btn.setText(" " + t("Установить"))
            btn.setProperty("variant", "primary")
            themed_icon(btn, "download", "on_accent")
            btn.setEnabled(profile is not None)
            btn.setToolTip("" if profile else t("Выберите сборку в фильтре «Сборка»"))
        repolish(btn)

    def _install(self) -> None:
        self.page.install(self.hit, self)


class CatalogPage(ScrollPage):
    def __init__(self, ctx) -> None:
        super().__init__()
        self.ctx = ctx
        self.services = ctx.services
        self.project_type = "mod"
        self._offset = 0
        self._total = 0
        self._loading = False
        self._handle: Handle | None = None
        self._categories: set[str] = set()
        self._installed: set[str] = set()
        self._cards: dict[str, ResultCard] = {}

        head = QHBoxLayout()
        texts = QVBoxLayout()
        texts.setSpacing(2)
        texts.addWidget(label(t("Каталог"), "title"))
        texts.addWidget(label(t("Моды, ресурспаки, шейдеры и модпаки — с автоматической установкой зависимостей"),
                              "muted"))
        head.addLayout(texts, 1)
        self.lay.addLayout(head)

        filters = Card(padding=16, spacing=12)
        row0 = QHBoxLayout()
        row0.setSpacing(10)
        self.type_seg = Segmented([(k, t(v)) for k, v in TYPES], "mod")
        self.type_seg.changed.connect(self._on_type)
        row0.addWidget(self.type_seg)
        row0.addStretch(1)
        self.provider_seg = Segmented([("modrinth", "Modrinth"), ("curseforge", "CurseForge")], "modrinth")
        self.provider_seg.changed.connect(lambda _k: self._on_provider())
        row0.addWidget(self.provider_seg)
        filters.lay.addLayout(row0)
        self.search = SearchField(t(PLACEHOLDERS["mod"]))
        self.search.textChanged.connect(self._debounce)
        filters.lay.addWidget(self.search)
        row2 = QGridLayout()
        row2.setHorizontalSpacing(10)
        self.profile_combo = QComboBox()
        self.profile_combo.setMinimumWidth(200)
        self.profile_combo.currentIndexChanged.connect(self._on_profile)
        self.version_combo = QComboBox()
        self.version_combo.setMinimumWidth(130)
        self.version_combo.currentIndexChanged.connect(lambda _i: self._restart())
        self.loader_combo = QComboBox()
        self.loader_combo.addItem(t("Любой загрузчик"), "")
        for key in ("fabric", "forge", "neoforge", "quilt"):
            self.loader_combo.addItem(LOADER_NAMES[key], key)
        self.loader_combo.currentIndexChanged.connect(lambda _i: self._restart())
        self.sort_combo = QComboBox()
        for key, text in SORTS:
            self.sort_combo.addItem(t(text), key)
        self.sort_combo.currentIndexChanged.connect(lambda _i: self._restart())
        self.profile_caption = label(t("Сборка"), "faint")
        for col, (caption, widget) in enumerate(((self.profile_caption, self.profile_combo),
                                                 (label(t("Версия"), "faint"), self.version_combo),
                                                 (label(t("Загрузчик"), "faint"), self.loader_combo),
                                                 (label(t("Сортировка"), "faint"), self.sort_combo))):
            row2.addWidget(caption, 0, col)
            row2.addWidget(widget, 1, col)
        self.filter_grid = row2
        self._set_filter_stretch(modpack=False)
        filters.lay.addLayout(row2)
        self.modpack_hint = label(t("Модпак устанавливается как отдельная новая сборка — версию Minecraft и версию "
                                    "модпака вы выберете при установке. Фильтры выше только помогают найти нужный."),
                                  "faint", wrap=True)
        self.modpack_hint.hide()
        filters.lay.addWidget(self.modpack_hint)
        self.lay.addWidget(filters)

        body = QHBoxLayout()
        body.setSpacing(16)
        self.cat_card = Card(padding=14, spacing=8)
        self.cat_card.setFixedWidth(210)
        cat_head = QHBoxLayout()
        cat_head.addWidget(label(t("Категории"), "h3"), 1)
        self.cat_reset = button(t("Сброс"), None, "ghost", self._reset_categories)
        cat_head.addWidget(self.cat_reset)
        self.cat_card.lay.addLayout(cat_head)
        self.cat_wrap = QWidget()
        self.cat_flow = FlowLayout(self.cat_wrap, spacing=6)
        self.cat_card.lay.addWidget(self.cat_wrap)
        self.cat_card.lay.addStretch(1)
        body.addWidget(self.cat_card, 0, Qt.AlignmentFlag.AlignTop)
        results = QVBoxLayout()
        results.setSpacing(10)
        self.result_info = label("", "faint")
        results.addWidget(self.result_info)
        self.results_lay = QVBoxLayout()
        self.results_lay.setSpacing(10)
        results.addLayout(self.results_lay)
        self.more_row = QHBoxLayout()
        self.more_spinner = Spinner(22)
        self.more_spinner.hide()
        self.more_btn = button(t("Показать ещё"), "chevron-down", None, self._load_more)
        self.more_btn.hide()
        self.more_row.addStretch(1)
        self.more_row.addWidget(self.more_spinner)
        self.more_row.addWidget(self.more_btn)
        self.more_row.addStretch(1)
        results.addLayout(self.more_row)
        results.addStretch(1)
        body.addLayout(results, 1)
        self.lay.addLayout(body, 1)

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(400)
        self._timer.timeout.connect(self._restart)
        self.verticalScrollBar().valueChanged.connect(self._maybe_more)
        ctx.bridge.profiles_changed.connect(lambda *_: self._fill_profiles())
        ctx.bridge.mods_changed.connect(self._on_mods_changed)
        self._fill_profiles()
        self._fill_versions()
        self._on_provider(initial=True)

    # ------------------------------------------------------------------ фильтры
    def _set_filter_stretch(self, modpack: bool) -> None:
        # у модпаков нет фильтра «Сборка» — остальные три поля делят ширину поровну, без пустого места слева
        self.filter_grid.setColumnStretch(0, 0 if modpack else 2)
        for col in (1, 2, 3):
            self.filter_grid.setColumnStretch(col, 1)

    def target_profile(self) -> Profile | None:
        """Сборка, куда ставятся моды/ресурспаки/шейдеры. Модпак всегда становится новой сборкой."""
        if self.project_type == "modpack":
            return None
        pid = self.profile_combo.currentData()
        return self.services.profiles.get(pid) if pid else None

    def _fill_profiles(self) -> None:
        current = self.profile_combo.currentData() or self.services.settings.get("last_profile_id")
        self.profile_combo.blockSignals(True)
        self.profile_combo.clear()
        self.profile_combo.addItem(t("Без сборки — любые версии"), "")
        for p in sorted(self.services.profiles.list(), key=lambda x: x.name.lower()):
            self.profile_combo.addItem(f"{p.name} · {p.mc_version} {p.loader_name}", p.id)
        idx = self.profile_combo.findData(current)
        self.profile_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self.profile_combo.blockSignals(False)
        self._apply_profile_filters()

    def _fill_versions(self) -> None:
        self.version_combo.blockSignals(True)
        self.version_combo.clear()
        self.version_combo.addItem(t("Любая версия"), "")
        self.version_combo.blockSignals(False)

        def done(versions) -> None:
            current = self.version_combo.currentData()
            self.version_combo.blockSignals(True)
            for v in versions:
                if v.is_release:
                    self.version_combo.addItem(v.id, v.id)
            idx = self.version_combo.findData(current)
            self.version_combo.setCurrentIndex(max(0, idx))
            self.version_combo.blockSignals(False)
            self._apply_profile_filters()

        run_async(self.services.manifest.load, on_done=done, owner=self)

    def _apply_profile_filters(self) -> None:
        profile = self.target_profile()
        locked = profile is not None
        for combo in (self.version_combo, self.loader_combo):
            combo.blockSignals(True)
        if profile is not None:
            idx = self.version_combo.findData(profile.mc_version)
            if idx < 0:
                self.version_combo.addItem(profile.mc_version, profile.mc_version)
                idx = self.version_combo.count() - 1
            self.version_combo.setCurrentIndex(idx)
            li = self.loader_combo.findData(profile.loader if profile.loader != "vanilla" else "")
            self.loader_combo.setCurrentIndex(max(0, li))
        self.version_combo.setEnabled(not locked)
        self.loader_combo.setEnabled(not locked and self.project_type in ("mod", "modpack"))
        for combo in (self.version_combo, self.loader_combo):
            combo.blockSignals(False)
        self._refresh_installed()

    def _on_profile(self) -> None:
        self._apply_profile_filters()
        self._restart()

    def _on_provider(self, initial: bool = False) -> None:
        cf = self.services.providers["curseforge"]
        self.provider_seg.set_enabled("curseforge", cf.available(),
                                      "" if cf.available() else t("Укажите API-ключ CurseForge в настройках"))
        if self.provider_seg.current() == "curseforge" and not cf.available():
            self.provider_seg.set_current("modrinth")
        self._categories.clear()
        self._load_categories()
        if not initial:
            self._restart()
        else:
            self._restart()

    def _on_type(self, key: str) -> None:
        was_locked = self.target_profile() is not None
        self.project_type = key
        modpack = key == "modpack"
        self.profile_caption.setVisible(not modpack)
        self.profile_combo.setVisible(not modpack)
        self.modpack_hint.setVisible(modpack)
        self._set_filter_stretch(modpack)
        self.search.setPlaceholderText(t(PLACEHOLDERS.get(key, PLACEHOLDERS["mod"])))
        if modpack and was_locked:  # версия и загрузчик были от выбранной сборки — для модпаков это не фильтр
            for combo in (self.version_combo, self.loader_combo):
                combo.blockSignals(True)
                combo.setCurrentIndex(0)
                combo.blockSignals(False)
        self._categories.clear()
        self._apply_profile_filters()
        self._load_categories()
        self._restart()

    def _load_categories(self) -> None:
        clear_layout(self.cat_flow)
        provider = self.services.providers[self.provider_seg.current()]

        def done(categories) -> None:
            clear_layout(self.cat_flow)
            for cat in categories[:60]:
                chip = QPushButton(cat.name.replace("-", " ").capitalize() if self.provider_seg.current() == "modrinth"
                                   else cat.name)
                chip.setProperty("variant", "chip")
                chip.setCheckable(True)
                chip.setCursor(Qt.CursorShape.PointingHandCursor)
                chip.setChecked(cat.id in self._categories)
                chip.toggled.connect(lambda checked, cid=cat.id: self._toggle_category(cid, checked))
                self.cat_flow.addWidget(chip)

        run_async(provider.categories, self.project_type, on_done=done,
                  on_error=lambda exc: self.cat_flow.addWidget(label(str(exc), "faint", wrap=True)), owner=self)

    def _toggle_category(self, cid: str, checked: bool) -> None:
        if checked:
            self._categories.add(cid)
        else:
            self._categories.discard(cid)
        self._restart()

    def _reset_categories(self) -> None:
        self._categories.clear()
        self._load_categories()
        self._restart()

    def _refresh_installed(self) -> None:
        profile = self.target_profile()
        self._installed = set()
        if profile is not None and self.project_type != "modpack":
            for m in self.services.mods.installed(profile, self.project_type, sync=False):
                if m.project_id:
                    self._installed.add(f"{m.provider}:{m.project_id}")
        for key, card in self._cards.items():
            card.set_state("installed" if key in self._installed else "idle")

    def _on_mods_changed(self, profile_id: str) -> None:
        profile = self.target_profile()
        if profile is not None and profile.id == profile_id:
            self._refresh_installed()

    # ------------------------------------------------------------------ поиск
    def _debounce(self) -> None:
        self._timer.start()

    def _restart(self) -> None:
        self._offset = 0
        self._total = 0
        self._cards.clear()
        clear_layout(self.results_lay)
        for _ in range(4):
            sk = Skeleton(96, 14)
            self.results_lay.addWidget(sk)
        self.more_btn.hide()
        self._search(reset=True)

    def _load_more(self) -> None:
        if self._loading or self._offset >= self._total:
            return
        self.more_btn.hide()
        self.more_spinner.show()
        self._search(reset=False)

    def _maybe_more(self, value: int) -> None:
        bar = self.verticalScrollBar()
        if value > bar.maximum() - 250 and not self._loading and self._offset < self._total and self._cards:
            self._load_more()

    def _search(self, reset: bool) -> None:
        if self._handle is not None and reset:
            self._handle.cancel()
        self._loading = True
        provider = self.services.providers[self.provider_seg.current()]
        query = self.search.text().strip()
        gv = self.version_combo.currentData() or None
        loader = self.loader_combo.currentData() or None
        loaders = None
        profile = self.target_profile()
        if self.project_type in ("mod", "modpack") and loader:
            from ...mods.models import compatible_loaders

            loaders = compatible_loaders(loader, gv or "") if profile is not None else [loader]
        offset = self._offset
        kwargs = dict(project_type=self.project_type, game_version=gv, loaders=loaders,
                      categories=sorted(self._categories), sort=self.sort_combo.currentData(), offset=offset,
                      limit=PAGE)

        def done(result: SearchResult) -> None:
            self._loading = False
            self.more_spinner.hide()
            if reset:
                clear_layout(self.results_lay)
            self._total = result.total
            self._offset = offset + len(result.hits)
            for hit in result.hits:
                key = f"{hit.provider}:{hit.project_id}"
                if key in self._cards:
                    continue
                card = ResultCard(self, hit, key in self._installed)
                self._cards[key] = card
                self.results_lay.addWidget(card)
                fade_in(card, 180)
            if not self._cards:
                self.results_lay.addWidget(EmptyState("search", t("Ничего не найдено"),
                                                      t("Попробуйте другой запрос или уберите фильтры.")))
            self.result_info.setText(t("Найдено: {n}", n=human_count(result.total)))
            self.more_btn.setVisible(self._offset < self._total)

        def failed(exc: Exception) -> None:
            self._loading = False
            self.more_spinner.hide()
            if reset:
                clear_layout(self.results_lay)
            self.results_lay.addWidget(EmptyState("alert", t("Каталог недоступен"), str(exc),
                                                  button(t("Повторить"), "refresh", None, self._restart)))

        self._handle = run_async(lambda: provider.search(query, **kwargs), on_done=done, on_error=failed, owner=self)

    # ------------------------------------------------------------------ установка
    def install(self, hit: ProjectHit, card: ResultCard | None = None, version_id: str | None = None) -> None:
        if self.project_type == "modpack" or hit.project_type == "modpack":
            name = None
            if version_id is None:  # версию модпака и Minecraft выбирает игрок
                dlg = ModpackInstallDialog(self.ctx, hit.provider, hit.project_id, hit.title, hit.icon_url,
                                           hit.author, preferred_mc=self.version_combo.currentData() or None)
                if dlg.exec() != QDialog.DialogCode.Accepted or not dlg.version_id:
                    return
                version_id, name = dlg.version_id, dlg.profile_name
            self.ctx.services.install_modpack(hit.provider, hit.project_id, version_id, name=name,
                                              on_success=lambda p: (self.ctx.toast(t("Модпак «{name}» установлен",
                                                                                     name=p.name), kind="success"),
                                                                    self.ctx.go("profile", p.id)),
                                              on_error=lambda op: self.ctx.error(t("Не удалось установить модпак"),
                                                                                 op.error or "", op.error_details))
            self.ctx.toast(t("Установка модпака «{name}» началась", name=name or hit.title),
                           t("Прогресс — в «Загрузках»"))
            return
        profile = self.target_profile()
        if profile is None:
            self.ctx.toast(t("Сначала выберите сборку"), t("Фильтр «Сборка» над результатами"), "warning")
            return
        if card is not None:
            card.set_state("busy")

        def finished() -> None:
            self._refresh_installed()

        self.ctx.install_projects(profile, hit.provider, [(hit.project_id, version_id)], self.project_type,
                                  title=t("Установка «{name}»", name=hit.title), on_done=finished,
                                  on_fail=lambda: card is not None and card.set_state(
                                      "installed" if f"{hit.provider}:{hit.project_id}" in self._installed else "idle"))

    def open_project(self, provider: str, project_id: str) -> None:
        key = f"{provider}:{project_id}"
        card = self._cards.get(key)
        profile = self.target_profile()
        hit = card.hit if card else ProjectHit(provider, project_id, project_id, project_id, "",
                                               project_type=self.project_type)
        can_install = profile is not None or self.project_type == "modpack"
        dlg: ProjectDialog | None = None

        def on_install(vid: str | None) -> None:
            # загруженная карточка проекта знает настоящее название и иконку, даже если его нет в результатах
            loaded = dlg.project if dlg is not None and dlg.project is not None else None
            self.install(loaded or hit, card, vid)

        dlg = ProjectDialog(self.ctx, provider, project_id, profile, self.project_type,
                            on_install if can_install else None, installed=key in self._installed)
        dlg.exec()

    # ------------------------------------------------------------------ навигация извне
    def set_target(self, payload: dict) -> None:
        pid = payload.get("profile_id")
        if pid:
            idx = self.profile_combo.findData(pid)
            if idx >= 0:
                self.profile_combo.setCurrentIndex(idx)
        kind = payload.get("type")
        if kind and kind != self.project_type:
            self.type_seg.set_current(kind)
            self._on_type(kind)
        project = payload.get("project")
        if project:
            QTimer.singleShot(50, lambda: self.open_project(project[0], project[1]))
