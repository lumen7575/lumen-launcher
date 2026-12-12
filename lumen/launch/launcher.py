"""Подготовка и запуск игры.

1. проверка файлов версии (быстрая: наличие и размеры) и автоматический ремонт;
2. выбор/установка подходящей Java;
3. распаковка natives, подготовка ресурсов старых версий;
4. сборка командной строки через minecraft-launcher-lib + собственные параметры;
5. запуск процесса без консольного окна и мониторинг.
"""
from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import minecraft_launcher_lib

from .. import APP_ID, VERSION
from ..core.errors import LaunchError
from ..core.paths import AppPaths
from ..core.tasks import OperationContext
from ..core.utils import split_args
from ..i18n import t
from ..java.manager import JavaInstall, JavaManager
from ..versions.installer import VersionInstaller
from .legacy_home import needs_legacy_home, prepare_legacy_home
from .process import GameProcess

log = logging.getLogger(__name__)

# Ограничение длины командной строки Windows — 32767 символов; оставляем запас.
_CMDLINE_LIMIT = 30000


@dataclass
class LaunchIdentity:
    username: str
    uuid: str
    access_token: str
    demo: bool = False
    offline: bool = False
    xuid: str = ""
    client_id: str = ""
    auth_server: str = ""  # "elyby" — вход через сторонний сервер (нужен authlib-injector)


@dataclass
class LaunchRequest:
    version_id: str
    game_dir: Path
    identity: LaunchIdentity
    memory_mb: int = 2048
    min_memory_mb: int = 512
    java_path: str | None = None
    jvm_args: str = ""
    game_args: str = ""
    custom_resolution: bool = False
    width: int = 1280
    height: int = 720
    fullscreen: bool = False
    server: str | None = None
    profile_id: str | None = None
    title: str = "Minecraft"
    extra_env: dict[str, str] = field(default_factory=dict)
    java_agents: list[str] = field(default_factory=list)  # готовые аргументы -javaagent:...


@dataclass
class PreparedLaunch:
    command: list[str]
    java: JavaInstall
    java_warning: str | None
    merged: dict[str, Any]
    env: dict[str, str] = field(default_factory=dict)  # добавки к окружению процесса игры


class GameLauncher:
    def __init__(self, paths: AppPaths, installer: VersionInstaller, java: JavaManager) -> None:
        self.paths = paths
        self.installer = installer
        self.java = java

    def ensure_files(self, version_id: str, ctx: OperationContext, repair_with_installer: bool = True) -> None:
        """Быстрая проверка перед запуском; при проблемах — докачать/починить."""
        ctx.set_status(t("Проверка файлов игры…"))
        problems = self.installer.verify(version_id) if self.installer.is_installed(version_id) else ["missing"]
        if not problems:
            return
        if problems != ["missing"]:
            log.warning("Проблемы с файлами %s: %s", version_id, problems[:5])
        if not repair_with_installer:
            raise LaunchError(t("Файлы версии повреждены: {items}", items=", ".join(problems[:5])))
        self.installer.install(version_id, ctx)
        problems = self.installer.verify(version_id)
        if problems:
            raise LaunchError(
                t("Не удалось восстановить файлы версии {version}: {items}. Переустановите загрузчик модов.",
                  version=version_id, items=", ".join(problems[:5])))

    def prepare(self, req: LaunchRequest, ctx: OperationContext) -> PreparedLaunch:
        version_id = req.version_id
        merged = self.installer.merged_json(version_id)
        ctx.set_status(t("Подготовка Java…"))
        java, warning = self.java.resolve(merged, req.java_path, ctx)
        ctx.check_cancelled()

        ctx.set_status(t("Подготовка нативных библиотек…"))
        natives_dir = self.installer.extract_natives(version_id, merged)
        req.game_dir.mkdir(parents=True, exist_ok=True)
        self.installer.prepare_legacy_resources(merged, req.game_dir)

        memory = max(256, int(req.memory_mb))
        min_memory = max(128, min(int(req.min_memory_mb), memory))
        jvm_args = list(req.java_agents) + [f"-Xmx{memory}M", f"-Xms{min_memory}M"]
        jvm_args += split_args(req.jvm_args)
        jvm_args += [
            "-Dlog4j2.formatMsgNoLookups=true",  # защита от Log4Shell для старых версий
            "-Dstdout.encoding=UTF-8",
            "-Dstderr.encoding=UTF-8",
        ]
        env: dict[str, str] = {}
        if needs_legacy_home(merged):
            env, home_args = prepare_legacy_home(self.paths.root / "legacy-home", req.game_dir)
            jvm_args += home_args
        ident = req.identity
        options: dict[str, Any] = {
            "username": ident.username,
            "uuid": ident.uuid,
            "token": ident.access_token or "0",
            "executablePath": java.javaw,
            "jvmArguments": jvm_args,
            "launcherName": APP_ID,
            "launcherVersion": VERSION,
            "gameDirectory": str(req.game_dir),
            "nativesDirectory": str(natives_dir),
            "demo": bool(ident.demo),
            "customResolution": bool(req.custom_resolution and not req.fullscreen),
            "resolutionWidth": str(int(req.width)),
            "resolutionHeight": str(int(req.height)),
        }
        if req.server:
            host, _, port = req.server.partition(":")
            options["server"] = host
            if port:
                options["port"] = port
        command = minecraft_launcher_lib.command.get_minecraft_command(version_id, str(self.paths.minecraft),
                                                                       options)
        # mll не подставляет xuid и clientId — заполняем сами, чтобы в игру не ушли сырые ${...}
        leftovers = {"${auth_xuid}": ident.xuid or "0", "${clientid}": ident.client_id or "0"}
        for placeholder, value in leftovers.items():
            command = [arg.replace(placeholder, value) for arg in command]
        if ident.auth_server:
            # authlib-injector работает с аккаунтами типа mojang (mll всегда ставит msa)
            for i, arg in enumerate(command[:-1]):
                if arg == "--userType":
                    command[i + 1] = "mojang"
        if req.fullscreen:
            command.append("--fullscreen")
        command += split_args(req.game_args)
        command = self._shorten_if_needed(command, java, req.game_dir)
        return PreparedLaunch(command=command, java=java, java_warning=warning, merged=merged, env=env)

    def _shorten_if_needed(self, command: list[str], java: JavaInstall, game_dir: Path) -> list[str]:
        """Слишком длинный classpath переносится в @argfile (Java 9+)."""
        length = sum(len(a) + 3 for a in command)
        if length <= _CMDLINE_LIMIT:
            return command
        if java.major < 9:
            raise LaunchError(t("Командная строка слишком длинная для Java 8. Перенесите папку лаунчера "
                                "в более короткий путь."))
        try:
            idx = command.index("-cp")
        except ValueError:
            return command
        classpath = command[idx + 1].replace("\\", "/")
        argfile = game_dir / ".lumen-classpath.txt"
        argfile.write_text(f'-cp "{classpath}"\n', encoding="utf-8")
        return command[:idx] + [f"@{argfile}"] + command[idx + 2:]

    def start(self, req: LaunchRequest, prepared: PreparedLaunch) -> GameProcess:
        env = dict(os.environ)
        for var in ("_JAVA_OPTIONS", "JAVA_TOOL_OPTIONS", "JDK_JAVA_OPTIONS", "CLASSPATH"):
            env.pop(var, None)  # чужие глобальные опции Java часто ломают запуск
        env.update(prepared.env)
        env.update(req.extra_env)
        token = req.identity.access_token or ""
        masked = [("***" if len(token) > 8 and a == token else a) for a in prepared.command]
        log.info("Запуск %s: %s", req.version_id, " ".join(masked[:3] + ["…"] + masked[-12:]))
        log_file = req.game_dir / "logs" / "lumen-launcher-output.log"
        try:
            return GameProcess(prepared.command, req.game_dir, env, profile_id=req.profile_id,
                               title=req.title, log_file=log_file)
        except OSError as exc:
            raise LaunchError(t("Не удалось запустить Java: {error}", error=str(exc))) from exc

    def wait_for_startup(self, process: GameProcess, ctx: OperationContext, timeout: float = 15.0) -> None:
        """Подождать немного: если игра сразу упала, сообщить об этом в операции запуска."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            if not process.running:
                tail = "\n".join(list(process.lines)[-25:])
                raise LaunchError(t("Игра завершилась сразу после запуска (код {code}). Подробности — в логе.",
                                    code=process.exit_code), details=tail)
            if any(marker in line for line in list(process.lines)[-50:]
                   for marker in ("Setting user:", "LWJGL", "Backend library", "Loading Minecraft",
                                  "Loading for game", "ModLauncher running")):
                return
            if ctx.cancelled:
                return
            time.sleep(0.3)
