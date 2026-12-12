"""Действия со сборками, общие для библиотеки, главной страницы и страницы сборки."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import QFileDialog, QWidget

from ..core.errors import LauncherError
from ..core.tasks import OperationContext
from ..core.utils import open_path
from ..i18n import t
from ..profiles.models import LOADER_NAMES, Profile
from .dialogs.base import ask_text, confirm, show_info
from .widgets.profile_bits import profile_menu


def open_folder(ctx, profile: Profile) -> None:
    path = ctx.services.profiles.game_dir(profile)
    path.mkdir(parents=True, exist_ok=True)
    open_path(path)


def rename(ctx, profile: Profile) -> None:
    name = ask_text(ctx.window, t("Переименовать сборку"), t("Новое название сборки"), profile.name)
    if name and name != profile.name:
        try:
            ctx.services.profiles.rename(profile.id, name)
        except LauncherError as exc:
            ctx.error(t("Не удалось переименовать"), exc)


def copy(ctx, profile: Profile) -> None:
    name = ask_text(ctx.window, t("Копия сборки"), t("Название копии (моды, настройки и миры будут скопированы)"),
                    t("{name} (копия)", name=profile.name), t("Копировать"))
    if not name:
        return
    services = ctx.services
    ctx.run(t("Копирование «{name}»", name=profile.name), lambda c: services.profiles.copy(profile.id, name),
            success=t("Сборка «{name}» создана", name=name))


def delete(ctx, profile: Profile) -> None:
    if ctx.services.running_game(profile.id):
        ctx.toast(t("Сначала закройте игру"), kind="warning")
        return
    if confirm(ctx.window, t("Удалить «{name}»?", name=profile.name),
               t("Папка сборки (моды, миры, настройки) будет перемещена в корзину Windows — её можно восстановить. "
                 "Общие файлы игры не затрагиваются."), t("Удалить"), danger=True):
        try:
            ctx.services.profiles.delete(profile.id)
            ctx.toast(t("Сборка «{name}» удалена", name=profile.name), kind="success")
            ctx.go("library")
        except (LauncherError, OSError) as exc:
            ctx.error(t("Не удалось удалить сборку"), exc)


def export(ctx, profile: Profile, fmt: str = "zip") -> None:
    services = ctx.services
    if fmt == "mrpack":
        path, _ = QFileDialog.getSaveFileName(ctx.window, t("Экспорт в формат Modrinth"),
                                              str(Path.home() / f"{profile.name}.mrpack"), "Modrinth (*.mrpack)")
    else:
        path, _ = QFileDialog.getSaveFileName(ctx.window, t("Экспорт сборки"),
                                              str(Path.home() / f"{profile.name}.zip"), t("Архив Lumen (*.zip)"))
    if not path:
        return
    dest = Path(path)

    def job(c: OperationContext) -> Path:
        if fmt == "mrpack":
            return services.transfer.export_mrpack(profile, dest, c)
        return services.transfer.export_zip(profile, dest, c)

    ctx.run(t("Экспорт «{name}»", name=profile.name), job, kind="export",
            success=lambda p: t("Сборка сохранена: {name}", name=Path(p).name))


def backup(ctx, profile: Profile) -> None:
    services = ctx.services
    ctx.run(t("Резервная копия «{name}»", name=profile.name),
            lambda c: services.transfer.backup(profile, c, note=t("Создана вручную")), kind="backup",
            success=t("Резервная копия создана"))


def verify(ctx, profile: Profile) -> None:
    services = ctx.services

    def job(c: OperationContext) -> str:
        c.set_status(t("Проверка контрольных сумм…"))
        version_id = profile.version_id
        if not version_id or not services.installer.is_installed(version_id):
            version_id, _ = services.loaders.ensure(profile.loader, profile.mc_version, profile.loader_version, c)
            return version_id
        problems = services.installer.verify(version_id, deep=True, limit=10000)
        if problems:
            c.set_status(t("Восстановление файлов ({n})…", n=len(problems)))
            services.installer.install(version_id, c)
        return t("Исправлено файлов: {n}", n=len(problems)) if problems else t("Все файлы в порядке")

    ctx.run(t("Проверка файлов «{name}»", name=profile.name), job, kind="verify", success=lambda msg: msg)


def import_archive(ctx, path: str | Path | None = None) -> None:
    if path is None:
        path, _ = QFileDialog.getOpenFileName(ctx.window, t("Импорт сборки"), str(Path.home()),
                                              t("Сборки (*.zip *.mrpack)"))
    if not path:
        return
    services = ctx.services
    archive = Path(path)
    try:
        info = services.transfer.inspect(archive)
    except LauncherError as exc:
        ctx.error(t("Не удалось импортировать"), exc)
        return
    kinds = {"lumen": "Lumen", "mrpack": "Modrinth", "curseforge": "CurseForge"}
    loader = LOADER_NAMES.get(info.loader, info.loader) + (f" {info.loader_version}" if info.loader_version else "")
    if not confirm(ctx.window, t("Импортировать «{name}»?", name=info.name),
                   t("Формат: {kind}\nMinecraft {mc} · {loader}\nФайлов: {n}", kind=kinds[info.kind], mc=info.mc_version,
                     loader=loader, n=info.files), t("Импортировать")):
        return
    ctx.run(t("Импорт «{name}»", name=info.name), lambda c: services.transfer.import_archive(archive, c),
            kind="import", success=lambda p: t("Сборка «{name}» импортирована", name=p.name),
            on_success=lambda p: ctx.go("profile", p.id))


def show_menu(ctx, profile: Profile, anchor: QWidget | None, with_open: bool = True) -> None:
    actions = []
    if with_open:
        actions.append((t("Открыть"), "layers", lambda: ctx.go("profile", profile.id)))
    actions += [
        (t("Играть"), "play", lambda: ctx.play(profile)),
        (t("Открыть папку"), "folder", lambda: open_folder(ctx, profile)),
        None,
        (t("Переименовать"), "edit", lambda: rename(ctx, profile)),
        (t("Создать копию"), "copy", lambda: copy(ctx, profile)),
        (t("Проверить и восстановить файлы"), "shield", lambda: verify(ctx, profile)),
        None,
        (t("Экспорт (.zip)"), "upload", lambda: export(ctx, profile, "zip")),
        (t("Экспорт для Modrinth (.mrpack)"), "upload", lambda: export(ctx, profile, "mrpack")),
        (t("Резервная копия"), "archive", lambda: backup(ctx, profile)),
        None,
        (t("Удалить"), "trash", lambda: delete(ctx, profile)),
    ]
    menu = profile_menu(ctx.window, actions)
    from PySide6.QtGui import QCursor

    if anchor is not None:
        menu.exec(anchor.mapToGlobal(anchor.rect().bottomLeft()))
    else:
        menu.exec(QCursor.pos())


def show_help_client_id(parent: QWidget) -> None:
    show_info(parent, t("Как получить Client ID"), t(
        "1. Откройте portal.azure.com → Microsoft Entra ID → «Регистрация приложений» → «Новая регистрация».\n"
        "2. Типы аккаунтов: «Только личные учётные записи Майкрософт».\n"
        "3. В разделе «Проверка подлинности» включите «Разрешить потоки общедоступных клиентов».\n"
        "4. Скопируйте «Идентификатор приложения (клиента)» и вставьте его в настройки лаунчера.\n"
        "5. Новые приложения Mojang должна один раз одобрить: заполните форму https://aka.ms/mce-reviewappid.\n\n"
        "Пароль вводится только на официальной странице Microsoft — лаунчер его не видит и не хранит."))
