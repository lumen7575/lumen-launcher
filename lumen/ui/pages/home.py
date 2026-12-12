"""Главная страница: сборка и большая кнопка «Играть», недавние сборки, быстрое создание, новости."""
from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import (QComboBox, QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton,
                               QVBoxLayout, QWidget)

from ...core.errors import LauncherError
from ...core.utils import format_date, human_duration, human_speed, open_url, relative_time
from ...i18n import t
from ...profiles.models import LOADER_NAMES, Profile
from ..account_menu import account_pixmap, account_status, show_account_menu
from ..async_utils import run_async
from ..dialogs.accounts import add_account
from ..dialogs.new_profile import NewProfileDialog, version_range_hint
from ..theme import palette
from ..images import images, rounded_top
from ..widgets.common import (Avatar, Card, ElidedLabel, FlowLayout, ScrollPage, Segmented, Skeleton, badge, button,
                              clear_layout, fade_in, label)
from ..widgets.play_button import PlayButton
from ..widgets.profile_bits import HeroFrame, set_profile_icon
from .. import actions


class NewsCard(QFrame):
    def __init__(self, item, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.item = item
        self.setProperty("card", "true")
        self.setProperty("hoverable", "true")
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(300, 262)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 14)
        lay.setSpacing(6)
        self.image = QLabel()
        self.image.setFixedSize(300, 140)
        self.image.setStyleSheet("background: transparent;")
        lay.addWidget(self.image)
        inner = QVBoxLayout()
        inner.setContentsMargins(16, 4, 16, 0)
        inner.setSpacing(4)
        inner.addWidget(label(format_date(item.date), "faint"))
        title = label(item.title, "h3", wrap=True)
        title.setMaximumHeight(44)
        inner.addWidget(title)
        text = label(item.text, "muted", wrap=True)
        text.setMaximumHeight(36)
        inner.addWidget(text)
        lay.addLayout(inner)
        lay.addStretch(1)
        if item.image_url:
            images().request(item.image_url, self._set_image, owner=self)

    def _set_image(self, pm: QPixmap) -> None:
        self.image.setPixmap(rounded_top(pm, 300, 140, 14, self.devicePixelRatioF()))

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            open_url(self.item.link)
        super().mouseReleaseEvent(event)


class RecentCard(Card):
    def __init__(self, profile: Profile, services, parent: QWidget | None = None) -> None:
        super().__init__(parent, hoverable=True, padding=(12, 10, 14, 10), spacing=10, horizontal=True)
        self.profile = profile
        self.setFixedSize(236, 66)
        av = Avatar(40, 10)
        set_profile_icon(av, profile, services)
        self.lay.addWidget(av)
        texts = QVBoxLayout()
        texts.setSpacing(0)
        texts.addWidget(ElidedLabel(profile.name, "h3"))
        texts.addWidget(ElidedLabel(f"{profile.mc_version} · {relative_time(profile.last_played)}", "faint"))
        self.lay.addLayout(texts, 1)


class HomePage(ScrollPage):
    def __init__(self, ctx) -> None:
        super().__init__()
        self.ctx = ctx
        self.services = ctx.services
        self._profiles: list[Profile] = []

        # --- приветствие
        head = QHBoxLayout()
        texts = QVBoxLayout()
        texts.setSpacing(2)
        self.greeting = label("", "title")
        self.greeting_sub = label(t("Выберите сборку и нажмите «Играть»"), "muted")
        texts.addWidget(self.greeting)
        texts.addWidget(self.greeting_sub)
        head.addLayout(texts, 1)
        head.addWidget(button(t("Импорт"), "upload", None, lambda: actions.import_archive(ctx)), 0,
                       Qt.AlignmentFlag.AlignBottom)
        head.addWidget(button(t("Новая сборка"), "plus", "primary", self._new_profile), 0, Qt.AlignmentFlag.AlignBottom)
        self.lay.addLayout(head)

        # --- герой: выбранная сборка и кнопка «Играть»
        self.hero = HeroFrame()
        self.hero.setMinimumHeight(196)
        hero_lay = QHBoxLayout(self.hero)
        hero_lay.setContentsMargins(26, 24, 26, 24)
        hero_lay.setSpacing(22)
        self.hero_icon = Avatar(84, 20)
        hero_lay.addWidget(self.hero_icon, 0, Qt.AlignmentFlag.AlignTop)
        info = QVBoxLayout()
        info.setSpacing(6)
        self.hero_kicker = label(t("ВЫБРАННАЯ СБОРКА"), "faint")
        info.addWidget(self.hero_kicker)
        self.hero_name = ElidedLabel("", "h1")
        info.addWidget(self.hero_name)
        self.hero_summary = label("", "muted")
        info.addWidget(self.hero_summary)
        self.hero_badges = QHBoxLayout()
        self.hero_badges.setSpacing(6)
        info.addLayout(self.hero_badges)
        info.addStretch(1)
        links = QHBoxLayout()
        links.setSpacing(6)
        self.open_btn = button(t("Открыть"), "layers", "ghost", self._open_current)
        self.mods_btn = button(t("Моды"), "package", "ghost", self._add_mods)
        self.folder_btn = button(t("Папка"), "folder", "ghost", lambda: self._current() and
                                 actions.open_folder(ctx, self._current()))
        for b in (self.open_btn, self.mods_btn, self.folder_btn):
            links.addWidget(b)
        links.addStretch(1)
        info.addLayout(links)
        hero_lay.addLayout(info, 1)

        right = QVBoxLayout()
        right.setSpacing(10)
        self.profile_combo = QComboBox()
        self.profile_combo.setMinimumWidth(240)
        self.profile_combo.setMaximumWidth(320)
        self.profile_combo.setMaxVisibleItems(14)
        self.profile_combo.currentIndexChanged.connect(self._on_profile_changed)
        right.addWidget(self.profile_combo)
        self.play = PlayButton()
        self.play.clicked.connect(self._on_play)
        right.addWidget(self.play)
        self.account_chip = QPushButton()
        self.account_chip.setProperty("variant", "ghost")
        self.account_chip.setCursor(Qt.CursorShape.PointingHandCursor)
        self.account_chip.setToolTip(t("Сменить аккаунт"))
        self.account_chip.setIconSize(QSize(20, 20))
        self.account_chip.clicked.connect(lambda: show_account_menu(ctx, self.account_chip))
        right.addWidget(self.account_chip, 0, Qt.AlignmentFlag.AlignHCenter)
        self.play_hint = label("", "faint")
        self.play_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        right.addWidget(self.play_hint)
        right.addStretch(1)
        hero_lay.addLayout(right)

        # --- первые шаги (пока нет аккаунта или сборки)
        self.onboarding = Card(padding=20, spacing=12)
        self.onboarding.lay.addWidget(label(t("Начало работы"), "h2"))
        self.onboarding.lay.addWidget(label(t("Три шага — и можно играть. Выполненные шаги отмечаются галочкой."),
                                            "muted"))
        steps = QHBoxLayout()
        steps.setSpacing(12)
        self._steps: dict[str, tuple[QLabel, QPushButton]] = {}
        for key, number, title, text, btn_text, handler in (
                ("account", "1", t("Аккаунт"), t("Ely.by, Microsoft или просто ник"), t("Добавить аккаунт"),
                 lambda: add_account(ctx, self.window())),
                ("profile", "2", t("Сборка"), t("Версия Minecraft и загрузчик модов"), t("Создать сборку"),
                 self._new_profile),
                ("play", "3", t("Игра"), t("Лаунчер сам скачает игру и Java"), t("Играть"), self._on_play)):
            step = Card(flat=True, padding=14, spacing=6)
            head_row = QHBoxLayout()
            mark = QLabel(number)
            mark.setFixedSize(26, 26)
            mark.setAlignment(Qt.AlignmentFlag.AlignCenter)
            head_row.addWidget(mark)
            head_row.addWidget(label(title, "h3"), 1)
            step.lay.addLayout(head_row)
            step.lay.addWidget(label(text, "faint", wrap=True))
            btn = button(btn_text, None, None, handler)
            step.lay.addWidget(btn)
            steps.addWidget(step, 1)
            self._steps[key] = (mark, btn)
        self.onboarding.lay.addLayout(steps)
        self.lay.addWidget(self.onboarding)
        self.lay.addWidget(self.hero)

        # --- недавние
        self.recent_title = label(t("Недавно запущенные"), "h2")
        self.lay.addWidget(self.recent_title)
        self.recent_wrap = QWidget()
        self.recent_flow = FlowLayout(self.recent_wrap, spacing=12)
        self.lay.addWidget(self.recent_wrap)

        # --- быстрое создание + состояние
        grid = QGridLayout()
        grid.setHorizontalSpacing(16)
        grid.setVerticalSpacing(16)
        quick = Card(padding=20, spacing=12)
        quick.lay.addWidget(label(t("Быстрое создание сборки"), "h2"))
        qrow = QHBoxLayout()
        qrow.setSpacing(10)
        self.quick_version = QComboBox()
        self.quick_version.setMinimumWidth(150)
        self.quick_version.setMaxVisibleItems(16)
        qrow.addWidget(self.quick_version)
        self.quick_loader = Segmented([("vanilla", "Vanilla"), ("fabric", "Fabric"), ("forge", "Forge"),
                                       ("neoforge", "NeoForge")], "fabric")
        self._quick_releases: list[str] = []
        self._quick_supported: dict[str, set[str]] = {}
        self.quick_loader.changed.connect(self._on_quick_loader)
        qrow.addWidget(self.quick_loader)
        qrow.addStretch(1)
        quick.lay.addLayout(qrow)
        qrow2 = QHBoxLayout()
        self.quick_name = QLineEdit()
        self.quick_name.setPlaceholderText(t("Название (необязательно)"))
        qrow2.addWidget(self.quick_name, 1)
        qrow2.addWidget(button(t("Создать"), "plus", None, lambda: self._quick_create(False)))
        qrow2.addWidget(button(t("Создать и играть"), "play", "primary", lambda: self._quick_create(True)))
        quick.lay.addLayout(qrow2)
        self.quick_hint = label(t("Последняя версия загрузчика подберётся автоматически."), "faint", wrap=True)
        quick.lay.addWidget(self.quick_hint)
        grid.addWidget(quick, 0, 0)

        status = Card(padding=20, spacing=10)
        status.lay.addWidget(label(t("Состояние"), "h2"))
        self.status_account = label("", "muted", wrap=True)
        self.status_tasks = label("", "muted", wrap=True)
        self.status_games = label("", "muted", wrap=True)
        for w in (self.status_account, self.status_tasks, self.status_games):
            status.lay.addWidget(w)
        status.lay.addStretch(1)
        grid.addWidget(status, 0, 1)
        grid.setColumnStretch(0, 3)
        grid.setColumnStretch(1, 2)
        self.lay.addLayout(grid)

        # --- новости
        news_head = QHBoxLayout()
        news_head.addWidget(label(t("Новости Minecraft"), "h2"))
        news_head.addStretch(1)
        news_head.addWidget(button(t("minecraft.net"), "external", "ghost",
                                   lambda: open_url("https://www.minecraft.net/articles")))
        self.lay.addLayout(news_head)
        self.news_wrap = QWidget()
        self.news_flow = FlowLayout(self.news_wrap, spacing=16)
        self.lay.addWidget(self.news_wrap)
        self.lay.addStretch(1)

        bridge = ctx.bridge
        bridge.profiles_changed.connect(lambda *_: self.reload_profiles())
        bridge.operation_event.connect(lambda *_: self._update_status())
        bridge.game_event.connect(lambda *_: (self._update_play(), self._update_status()))
        bridge.accounts_changed.connect(self._update_greeting)
        bridge.mods_changed.connect(lambda pid: self._current() and pid == self._current().id and self._fill_hero())
        self._timer = QTimer(self)
        self._timer.setInterval(250)
        self._timer.timeout.connect(self._update_play)
        self._timer.start()
        self._update_greeting()
        self.reload_profiles()
        self._load_quick_versions()
        self._load_news()

    # ------------------------------------------------------------------ данные
    def _current(self) -> Profile | None:
        pid = self.profile_combo.currentData()
        return next((p for p in self._profiles if p.id == pid), None)

    def reload_profiles(self) -> None:
        self._profiles = self.services.profiles.list()
        wanted = self.profile_combo.currentData() or self.services.settings.get("last_profile_id")
        self.profile_combo.blockSignals(True)
        self.profile_combo.clear()
        for p in sorted(self._profiles, key=lambda x: x.name.lower()):
            self.profile_combo.addItem(f"{p.name}   ·   {p.mc_version} {LOADER_NAMES.get(p.loader, '')}", p.id)
        idx = self.profile_combo.findData(wanted)
        if idx < 0 and self._profiles:
            idx = self.profile_combo.findData(self._profiles[0].id)
        self.profile_combo.setCurrentIndex(max(idx, 0) if self._profiles else -1)
        self.profile_combo.blockSignals(False)
        self.profile_combo.setVisible(bool(self._profiles))
        self._fill_hero()
        self._fill_recent()
        self._update_onboarding()
        self._update_status()

    def _on_profile_changed(self) -> None:
        profile = self._current()
        if profile is not None:
            self.services.settings.set("last_profile_id", profile.id)
        self._fill_hero()

    def _fill_hero(self) -> None:
        profile = self._current()
        while self.hero_badges.count():
            item = self.hero_badges.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        has = profile is not None
        for w in (self.open_btn, self.mods_btn, self.folder_btn):
            w.setVisible(has)
        if profile is None:
            self.hero_icon.set_image(None, "+")
            self.hero_kicker.setText(t("ДОБРО ПОЖАЛОВАТЬ"))
            self.hero_name.setText(t("Создайте первую сборку"))
            self.hero_summary.setText(t("Выберите версию Minecraft и загрузчик модов — остальное лаунчер сделает сам."))
            self._update_play()
            return
        self.hero_kicker.setText(t("ВЫБРАННАЯ СБОРКА"))
        set_profile_icon(self.hero_icon, profile, self.services)
        self.hero_name.setText(profile.name)
        self.hero_summary.setText(profile.summary)
        self.mods_btn.setVisible(profile.is_modded)
        if profile.is_modded:
            self.hero_badges.addWidget(badge(t("Модов: {n}", n=self.services.profiles.mods_count(profile.id)),
                                             "badge-accent"))
        eff = self.services.profiles.effective(profile)
        self.hero_badges.addWidget(badge(t("ОЗУ: {gb} ГБ", gb=f"{eff['memory_mb'] / 1024:.1f}".replace(".0", ""))))
        if profile.play_time >= 60:
            self.hero_badges.addWidget(badge(t("В игре: {time}", time=human_duration(profile.play_time))))
        installed = bool(profile.version_id and self.services.installer.is_installed(profile.version_id))
        self.hero_badges.addWidget(badge(t("Установлена") if installed else t("Будет скачана при запуске"),
                                         "badge" if installed else "badge-warning"))
        self.hero_badges.addStretch(1)
        self._update_play()

    def _fill_recent(self) -> None:
        clear_layout(self.recent_flow)
        recent = self.services.profiles.recent(6)
        self.recent_title.setVisible(bool(recent))
        self.recent_wrap.setVisible(bool(recent))
        for profile in recent:
            card = RecentCard(profile, self.services)
            card.clicked.connect(lambda p=profile: self._select(p.id))
            self.recent_flow.addWidget(card)

    def _select(self, profile_id: str) -> None:
        idx = self.profile_combo.findData(profile_id)
        if idx >= 0:
            self.profile_combo.setCurrentIndex(idx)
            self.verticalScrollBar().setValue(0)

    def _update_greeting(self) -> None:
        hour = datetime.now().hour
        part = t("Доброе утро") if 5 <= hour < 12 else t("Добрый день") if hour < 18 else t("Добрый вечер") \
            if hour < 23 else t("Доброй ночи")
        account = self.services.accounts.active()
        self.greeting.setText(f"{part}, {account.username}!" if account else f"{part}!")
        self._update_account_chip()
        self._update_onboarding()
        self._update_status()

    def _update_account_chip(self) -> None:
        account = self.services.accounts.active()
        if account is None:
            self.account_chip.setIcon(QIcon())
            self.account_chip.setText(t("Без аккаунта — выбрать"))
            return
        self.account_chip.setIcon(QIcon(account_pixmap(account, 20, self.devicePixelRatioF())))
        self.account_chip.setText(f" {account.username} · {account_status(account)}  ▾")
        if account.skin_url and images().cached(account.skin_url) is None:  # лицо скина подгрузится позже
            images().request(account.skin_url, lambda _pm: self._update_account_chip(), owner=self)

    def _update_onboarding(self) -> None:
        has_account = self.services.accounts.active() is not None
        has_profile = bool(self._profiles)
        played = any(p.last_played for p in self._profiles)
        self.onboarding.setVisible(not (has_account and has_profile and played))
        p = palette()
        for key, done in (("account", has_account), ("profile", has_profile), ("play", played)):
            mark, btn = self._steps[key]
            mark.setText("✓" if done else mark.text() if mark.text() != "✓" else
                         {"account": "1", "profile": "2", "play": "3"}[key])
            color, fg = (p.accent, p.on_accent) if done else (p.surface_alt, p.muted)
            mark.setStyleSheet(f"background: {color}; color: {fg}; border-radius: 13px; font-weight: 700;")
            btn.setEnabled(not done and (key != "play" or (has_account and has_profile)))

    def _update_status(self) -> None:
        account = self.services.accounts.active()
        if account is None:
            self.status_account.setText(t("● Аккаунт: не выполнен вход — доступна демоверсия"))
        else:
            self.status_account.setText(t("● Аккаунт: {name} — {lic}", name=account.username,
                                          lic=account_status(account)))
        active = [op for op in self.services.tasks.operations if not op.is_finished and not op.silent]
        self.status_tasks.setText(t("● Активных задач: {n}", n=len(active)) if active else t("● Нет активных загрузок"))
        games = [p for p in self.services.games.values() if p.running]
        self.status_games.setText(t("● Запущено игр: {n}", n=len(games)) if games else t("● Игра не запущена"))

    # ------------------------------------------------------------------ «Играть»
    def _play_op(self, profile: Profile):
        return self.services.tasks.find(f"play:{profile.id}") or self.services.tasks.find(f"install:{profile.id}")

    def _update_play(self) -> None:
        if not self.isVisible():
            return
        profile = self._current()
        if profile is None:
            self.play.set_idle(t("СОЗДАТЬ"), t("Новая сборка"))
            self.play_hint.setText("")
            return
        op = self._play_op(profile)
        if op is not None and not op.is_finished:
            stats = op.stats()
            status = op.status
            if stats["speed"]:
                status += " · " + human_speed(stats["speed"])
            self.play.set_busy(status, stats["progress"] if op.batch is not None else None)
            self.play_hint.setText(t("Нажмите, чтобы отменить"))
            return
        proc = self.services.running_game(profile.id)
        if proc is not None:
            self.play.set_running(t("Работает {time}", time=human_duration(proc.uptime)))
            self.play_hint.setText(t("Логи и статистика — на странице сборки"))
            return
        account = self.services.accounts.active()
        self.play.set_idle(status=account.username if account else t("Демо-режим"))
        self.play_hint.setText(t("Последний запуск: {when}", when=relative_time(profile.last_played))
                               if profile.last_played else "")

    def _on_play(self) -> None:
        profile = self._current()
        if profile is None:
            self._new_profile()
            return
        op = self._play_op(profile)
        if op is not None and not op.is_finished:
            self.services.tasks.cancel(op)
            return
        if self.services.running_game(profile.id) is not None:
            self.ctx.stop_game(profile)
            return
        self.ctx.play(profile)
        self._update_play()

    # ------------------------------------------------------------------ действия
    def _new_profile(self) -> None:
        dlg = NewProfileDialog(self.ctx, self.window())
        if dlg.exec() and dlg.created is not None:
            self.reload_profiles()
            self._select(dlg.created.id)

    def _open_current(self) -> None:
        profile = self._current()
        if profile is not None:
            self.ctx.go("profile", profile.id)

    def _add_mods(self) -> None:
        profile = self._current()
        if profile is not None:
            self.ctx.go("catalog", {"profile_id": profile.id})

    def _load_quick_versions(self) -> None:
        def done(versions) -> None:
            self._quick_releases = [v.id for v in versions if v.is_release]  # все релизы, от новых до 1.0
            self._fill_quick_versions()

        run_async(self.services.manifest.load, on_done=done,
                  on_error=lambda exc: self.quick_hint.setText(t("Список версий недоступен: {e}", e=str(exc))),
                  owner=self)

    def _on_quick_loader(self, loader: str) -> None:
        if loader == "vanilla" or loader in self._quick_supported:
            self._fill_quick_versions()
            return
        self.quick_hint.setText(t("Получение версий {loader}…", loader=LOADER_NAMES.get(loader, loader)))

        def done(versions: set[str], key: str = loader) -> None:
            self._quick_supported[key] = versions
            if self.quick_loader.current() == key:
                self._fill_quick_versions()

        def failed(exc: Exception) -> None:
            self.quick_hint.setText(t("Не удалось получить версии {loader}: {error}",
                                      loader=LOADER_NAMES.get(loader, loader), error=str(exc)))

        run_async(self.services.loaders.supported_mc_versions, loader, on_done=done, on_error=failed, owner=self)

    def _fill_quick_versions(self) -> None:
        """Список версий для быстрого создания: все релизы, которые поддерживает выбранный загрузчик."""
        loader = self.quick_loader.current()
        supported = None if loader == "vanilla" else self._quick_supported.get(loader)
        if loader != "vanilla" and supported is None:
            self._on_quick_loader(loader)
            return
        ids = [v for v in self._quick_releases if supported is None or v in supported]
        current = self.quick_version.currentData()
        self.quick_version.blockSignals(True)
        self.quick_version.clear()
        for vid in ids:
            self.quick_version.addItem(vid, vid)
        index = self.quick_version.findData(current)
        self.quick_version.setCurrentIndex(index if index >= 0 else 0)
        self.quick_version.blockSignals(False)
        self.quick_hint.setText(version_range_hint(loader, ids, self._quick_releases))

    def _quick_create(self, play: bool) -> None:
        mc = self.quick_version.currentData()
        if not mc:
            return
        loader = self.quick_loader.current()
        name = self.quick_name.text().strip() or (f"{LOADER_NAMES[loader]} {mc}" if loader != "vanilla"
                                                  else f"Minecraft {mc}")
        try:
            profile = self.services.profiles.create(name, mc, loader, None)
        except LauncherError as exc:
            self.quick_hint.setText(str(exc))
            return
        self.quick_name.clear()
        self.reload_profiles()
        self._select(profile.id)
        if play:
            self.ctx.play(profile)
        else:
            services = self.services

            def job(c):
                version_id, lv = services.loaders.ensure(loader, mc, None, c)
                p = services.profiles.require(profile.id)
                p.version_id = version_id
                p.loader_version = lv if loader != "vanilla" else None
                services.profiles.save(p)

            self.ctx.run(t("Установка «{name}»", name=name), job, kind="install", key=f"install:{profile.id}",
                         success=t("Сборка «{name}» готова", name=name))

    def _load_news(self) -> None:
        clear_layout(self.news_flow)
        for _ in range(3):
            sk = Skeleton(262, 14)
            sk.setFixedWidth(300)
            self.news_flow.addWidget(sk)

        def done(items) -> None:
            clear_layout(self.news_flow)
            for item in items[:9]:
                card = NewsCard(item)
                self.news_flow.addWidget(card)
                fade_in(card)

        def failed(exc: Exception) -> None:
            clear_layout(self.news_flow)
            self.news_flow.addWidget(label(t("Не удалось загрузить новости: {e}", e=str(exc)), "muted"))

        run_async(self.services.news.fetch, 12, on_done=done, on_error=failed, owner=self)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._update_play()
        self._update_status()
