"""Контейнер сервисов: создаёт все модули ядра и связывает их. UI работает только через него."""
from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Any, Callable

from . import USER_AGENT
from .auth import secure_store
from .auth.accounts import AccountManager
from .auth.elyby import AuthlibInjector
from .core.errors import AuthError, LauncherError, ModError
from .core.http import HttpClient
from .core.log import setup_logging
from .core.paths import AppPaths
from .core.tasks import Operation, OperationContext, TaskManager
from .db.database import Database
from .downloads import DownloadManager
from .i18n import set_language, t
from .java.manager import JavaManager
from .launch.launcher import GameLauncher, LaunchRequest
from .launch.process import GameProcess
from .mods.manager import ModManager
from .mods.providers.base import ModProvider
from .mods.providers.curseforge import CurseForgeProvider
from .mods.providers.modrinth import ModrinthProvider
from .news.news import NewsService
from .profiles.manager import ProfileManager
from .profiles.models import Profile
from .profiles.transfer import ProfileTransfer
from .settings.settings import Settings
from .updater.updater import Updater
from .versions.installer import VersionInstaller
from .versions.loaders import LoaderService
from .versions.manifest import VersionManifest

log = logging.getLogger(__name__)


class Services:
    def __init__(self, data_root: Path | str | None = None) -> None:
        self.paths = AppPaths(data_root)
        secure_store.configure(self.paths.root)
        self.paths.root.mkdir(parents=True, exist_ok=True)
        self.log_file = setup_logging(self.paths.logs)
        self.paths.db_backups.mkdir(parents=True, exist_ok=True)
        self.db = Database.open_or_recover(self.paths.db_file, self.paths.db_backups)
        self.settings = Settings(self.db)
        set_language(self.settings.get("language"))
        self.paths.apply_overrides(self.settings.get("minecraft_dir") or None,
                                   self.settings.get("instances_dir") or None)
        self.paths.ensure()
        self.db.backup_if_due(self.paths.db_backups)

        self.http = HttpClient(USER_AGENT)
        self.downloads = DownloadManager(
            USER_AGENT, max_parallel=int(self.settings.get("download_threads")),
            speed_limit=int(self.settings.get("download_speed_limit_kb")) * 1024,
            retries=int(self.settings.get("download_retries")))
        self.tasks = TaskManager(self.downloads, max_concurrent=3)
        self.manifest = VersionManifest(self.http, self.db)
        self.installer = VersionInstaller(self.paths, self.manifest)
        self.java = JavaManager(self.paths, self.http, self.db)
        self.loaders = LoaderService(self.paths, self.http, self.installer, self.java)
        self.profiles = ProfileManager(self.db, self.paths, self.settings)
        self.providers: dict[str, ModProvider] = {
            "modrinth": ModrinthProvider(self.http),
            "curseforge": CurseForgeProvider(self.http, lambda: self.settings.get("curseforge_api_key") or ""),
        }
        self.mods = ModManager(self.db, self.paths, self.profiles, self.providers)
        self.transfer = ProfileTransfer(self.profiles, self.mods, self.http)
        self.accounts = AccountManager(self.db, self.http, self.settings)
        self.injector = AuthlibInjector(self.paths, self.http)
        self.launcher = GameLauncher(self.paths, self.installer, self.java)
        self.news = NewsService(self.http, self.db)
        self.updater = Updater(self.http, self.paths, self.settings)
        self.games: dict[str, GameProcess] = {}
        self._game_listeners: list[Callable[[str, GameProcess], None]] = []
        self._lock = threading.Lock()
        self.settings.add_listener(self._on_setting)
        log.info("Lumen запущен. Данные: %s, игра: %s", self.paths.root, self.paths.minecraft)

    def _on_setting(self, key: str, value: Any) -> None:
        if key == "download_threads":
            self.downloads.set_max_parallel(int(value))
        elif key == "download_speed_limit_kb":
            self.downloads.set_speed_limit(int(value) * 1024)
        elif key == "download_retries":
            self.downloads.set_retries(int(value))

    # ------------------------------------------------------------------ игры
    def add_game_listener(self, fn: Callable[[str, GameProcess], None]) -> None:
        """fn(event, process): event = 'started' | 'exited'. Вызывается из фоновых потоков."""
        self._game_listeners.append(fn)

    def _emit_game(self, event: str, process: GameProcess) -> None:
        for fn in list(self._game_listeners):
            try:
                fn(event, process)
            except Exception:  # pragma: no cover
                log.exception("Ошибка обработчика игры")

    def running_game(self, profile_id: str) -> GameProcess | None:
        proc = self.games.get(profile_id)
        return proc if proc is not None and proc.running else None

    def play(self, profile: Profile, *, demo: bool = False, server: str | None = None,
             on_success: Callable[[Any], None] | None = None,
             on_error: Callable[[Operation], None] | None = None) -> Operation:
        """Запустить сборку: установка/проверка версии и загрузчика, Java, вход и запуск."""
        profile_id = profile.id

        def job(ctx: OperationContext) -> dict[str, Any]:
            current = self.profiles.require(profile_id)
            if self.running_game(profile_id):
                raise LauncherError(t("Эта сборка уже запущена"))
            warnings: list[str] = []
            account = None if demo else self.accounts.active()
            if not demo and account is None:
                raise AuthError(t("Войдите в аккаунт Microsoft или запустите демо-режим"))
            version_id, loader_version = self.loaders.ensure(current.loader, current.mc_version,
                                                             current.loader_version, ctx)
            if current.version_id != version_id or current.loader_version != loader_version:
                current.version_id = version_id
                if current.loader != "vanilla":
                    current.loader_version = loader_version
                self.profiles.save(current)
            ctx.check_cancelled()
            if account is None:
                identity = self.accounts.demo_identity()
            else:
                ctx.set_status(t("Проверка аккаунта…"))
                identity, warning = self.accounts.identity_for_launch(account)
                if warning:
                    warnings.append(warning)
            agents: list[str] = []
            if identity.auth_server == "elyby" and not identity.offline:
                agents.append(AuthlibInjector.jvm_argument(self.injector.ensure(ctx)))
            eff = self.profiles.effective(current)
            req = LaunchRequest(
                version_id=version_id, game_dir=self.profiles.game_dir(current), identity=identity,
                memory_mb=eff["memory_mb"], min_memory_mb=eff["min_memory_mb"], java_path=eff["java_path"],
                jvm_args=eff["jvm_args"], game_args=eff["game_args"], custom_resolution=eff["custom_resolution"],
                width=eff["width"], height=eff["height"], fullscreen=eff["fullscreen"], server=server,
                profile_id=profile_id, title=current.name, java_agents=agents)
            prepared = self.launcher.prepare(req, ctx)
            if prepared.java_warning:
                warnings.append(prepared.java_warning)
            ctx.set_status(t("Запуск игры…"))
            process = self.launcher.start(req, prepared)
            session_id = self.profiles.record_launch(profile_id)
            with self._lock:
                self.games[profile_id] = process

            def on_exit(proc: GameProcess) -> None:
                self.profiles.record_exit(session_id, profile_id, proc.uptime, proc.exit_code)
                self._emit_game("exited", proc)

            process.add_exit_listener(on_exit)
            self._emit_game("started", process)
            ctx.set_status(t("Ожидание окна игры…"))
            self.launcher.wait_for_startup(process, ctx, timeout=25)
            return {"process": process, "warnings": warnings, "java": prepared.java}

        return self.tasks.submit(t("Запуск «{name}»", name=profile.name), job, kind="launch",
                                 key=f"play:{profile_id}", on_success=on_success, on_error=on_error)

    def install_modpack(self, provider_name: str, project_id: str, version_id: str | None = None,
                        on_success: Callable[[Any], None] | None = None,
                        on_error: Callable[[Operation], None] | None = None, name: str | None = None) -> Operation:
        """Установить модпак из каталога как новую сборку (version_id — конкретная версия модпака, иначе лучшая)."""
        provider = self.mods.provider(provider_name)

        def job(ctx: OperationContext) -> Profile:
            ctx.set_status(t("Получение информации о модпаке…"))
            project = provider.get_project(project_id)
            if version_id:
                version = provider.get_version(version_id)
            else:
                version = ModProvider.pick_best(provider.get_versions(project_id))
            if version is None or version.primary_file is None or not version.primary_file.url:
                raise ModError(t("У модпака нет доступного для скачивания файла"))
            file = version.primary_file
            work = self.paths.temp / f"modpack-{version.id}"
            work.mkdir(parents=True, exist_ok=True)
            from .downloads import FileSpec

            target = work / ("pack.mrpack" if provider_name == "modrinth" else "pack.zip")
            ctx.download([FileSpec(file.url, target, sha1=file.sha1, sha512=file.sha512, size=file.size,
                                   label=file.filename)], t("Модпак {name}", name=project.title))
            try:
                from .mods.modpacks import suggest_name

                title = (name or "").strip() or suggest_name(project.title, (version.game_versions or [""])[0],
                                                             [p.name for p in self.profiles.list()])
                profile = self.transfer.import_archive(target, ctx, name=title, source={
                    "provider": provider_name, "project_id": project_id, "version_id": version.id})
                if project.icon_url:
                    try:
                        data = self.http.get_bytes(project.icon_url, max_size=4 * 1024 * 1024)
                        ext = Path(project.icon_url.split("?")[0]).suffix.lower() or ".png"
                        self.profiles.set_icon_bytes(profile.id, data, ext if len(ext) <= 5 else ".png")
                    except LauncherError as exc:
                        log.info("Не удалось скачать иконку модпака: %s", exc)
                return self.profiles.require(profile.id)
            finally:
                import shutil

                shutil.rmtree(work, ignore_errors=True)

        return self.tasks.submit(t("Установка модпака «{name}»", name=name) if name else t("Установка модпака"), job,
                                 kind="modpack", on_success=on_success,
                                 on_error=on_error)

    def shutdown(self) -> None:
        log.info("Завершение работы лаунчера")
        try:
            self.tasks.shutdown()
            self.downloads.shutdown()
            self.http.close()
        finally:
            self.db.close()
