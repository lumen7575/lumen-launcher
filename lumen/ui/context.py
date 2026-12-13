"""Общий контекст интерфейса: сервисы, мост событий, уведомления и типовые сценарии
(запуск игры, установка модов через план, удаление, фоновые операции)."""
from __future__ import annotations

import logging
from typing import Any, Callable

from PySide6.QtWidgets import QApplication, QWidget

from ..core.errors import AuthError, LauncherError
from ..core.tasks import Operation, OperationContext
from ..i18n import t
from ..mods.models import InstalledMod
from ..mods.resolver import InstallPlan
from ..profiles.models import Profile
from ..services import Services
from .async_utils import run_async
from .bridge import QtBridge
from .dialogs.base import MessageDialog, confirm, show_error
from .widgets.toast import ToastManager

log = logging.getLogger(__name__)


class UiContext:
    def __init__(self, services: Services, bridge: QtBridge, window: QWidget, toasts: ToastManager) -> None:
        self.services = services
        self.bridge = bridge
        self.window = window
        self.toasts = toasts
        self.updates = None  # UpdateFlow — обновление лаунчера; создаёт главное окно

    # ------------------------------------------------------------------ общее
    def toast(self, title: str, text: str = "", kind: str = "info", timeout: int = 5000, action=None) -> None:
        self.toasts.show(title, text, kind, timeout, action)

    def error(self, title: str, exc: BaseException | str, details: str | None = None) -> None:
        show_error(self.window, title, exc, details)

    def go(self, page: str, payload: Any = None) -> None:
        self.bridge.go(page, payload)

    def run(self, title: str, fn: Callable[[OperationContext], Any], *, kind: str = "task", key: str | None = None,
            success: str | Callable[[Any], str | None] | None = None,
            on_success: Callable[[Any], None] | None = None, error_title: str | None = None,
            silent: bool = False) -> Operation:
        """Фоновая операция с уведомлением об успехе и диалогом ошибки."""

        def ok(result: Any) -> None:
            if on_success is not None:
                on_success(result)
            message = success(result) if callable(success) else success
            if message:
                self.toast(message, kind="success")

        def failed(op: Operation) -> None:
            show_error(self.window, error_title or t("Не удалось: {title}", title=title),
                       op.error or t("Неизвестная ошибка"), op.error_details)

        return self.services.tasks.submit(title, fn, kind=kind, key=key, on_success=ok, on_error=failed,
                                          silent=silent)

    # ------------------------------------------------------------------ игра
    def play(self, profile: Profile, demo: bool = False) -> Operation | None:
        services = self.services
        running = services.running_game(profile.id)
        if running is not None:
            self.toast(t("«{name}» уже запущена", name=profile.name), kind="info")
            return None
        if not demo and services.accounts.active() is None:
            dlg = MessageDialog(self.window, t("Нужен аккаунт"), t(
                "Добавьте аккаунт Ely.by, Microsoft или офлайн-аккаунт — после этого игра сразу запустится. Без "
                "аккаунта доступна официальная демоверсия."), "question",
                buttons=[(t("Отмена"), None, 0), (t("Играть в демо"), None, 2),
                         (t("Добавить аккаунт"), "primary", 1)])
            code = dlg.exec()
            if code == 1:
                from .dialogs.accounts import add_account

                if add_account(self, self.window) is None:
                    return None
                return self.play(profile)
            if code != 2:
                return None
            demo = True

        def ok(result: dict) -> None:
            for warning in result.get("warnings", []):
                self.toast(t("Предупреждение"), warning, "warning", 9000)
            self.toast(t("Игра запущена"), t("«{name}» · {java}", name=profile.name, java=result["java"].label()),
                       "success")
            mode = services.settings.get("after_launch")
            if mode == "minimize":
                self.window.showMinimized()
            elif mode == "close":
                QApplication.instance().quit()

        def failed(op: Operation) -> None:
            if op.error and "аккаунт" in op.error.lower():
                self.toast(t("Не удалось войти"), op.error, "error", 9000, (t("Аккаунты"), lambda: self.go("accounts")))
                return
            show_error(self.window, t("Не удалось запустить игру"), op.error or "", op.error_details)

        return services.play(profile, demo=demo, on_success=ok, on_error=failed)

    def stop_game(self, profile: Profile) -> None:
        proc = self.services.running_game(profile.id)
        if proc is None:
            return
        if confirm(self.window, t("Остановить игру?"), t("Игра будет закрыта принудительно — несохранённый "
                                                       "прогресс может потеряться."), t("Остановить"), danger=True):
            proc.stop()

    # ------------------------------------------------------------------ моды
    def install_projects(self, profile: Profile, provider: str, targets: list[tuple[str, str | None]],
                         content_type: str = "mod", title: str | None = None,
                         on_done: Callable[[], None] | None = None,
                         on_fail: Callable[[], None] | None = None) -> None:
        """Построить план установки (в фоне), показать его пользователю и применить."""
        from .dialogs.mods import InstallPlanDialog

        mods = self.services.mods

        def compute(optional: set[str]) -> InstallPlan:
            return mods.plan_install(profile, provider, targets, content_type, include_optional=optional)

        def show(plan: InstallPlan) -> None:
            if not plan.items and not plan.errors:
                info = next((i.message for i in plan.issues), t("Уже установлено"))
                self.toast(info, kind="info")
                if on_fail:
                    on_fail()
                return

            def recompute(optional: set[str], done, failed) -> None:
                run_async(compute, optional, on_done=done, on_error=failed)

            dlg = InstallPlanDialog(self.window, profile, plan, recompute,
                                    title or t("Установка модов"))
            if dlg.exec() != InstallPlanDialog.DialogCode.Accepted:
                if on_fail:
                    on_fail()
                return
            final = dlg.plan

            def apply(ctx: OperationContext) -> list[str]:
                return mods.apply_plan(profile, final, ctx)

            def ok(names: list[str]) -> None:
                if on_done:
                    on_done()

            self.run(t("Установка в «{name}»", name=profile.name), apply, kind="mods",
                     success=lambda names: t("Установлено: {names}", names=", ".join(names[:4]) +
                                             ("…" if len(names) > 4 else "")),
                     on_success=ok, error_title=t("Не удалось установить моды"))

        def failed(exc: Exception) -> None:
            if on_fail:
                on_fail()
            self.error(t("Не удалось подготовить установку"), exc)

        run_async(compute, set(), on_done=show, on_error=failed, owner=self.window)

    def remove_mods(self, profile: Profile, mods_to_remove: list[InstalledMod],
                    on_done: Callable[[], None] | None = None) -> None:
        from .dialogs.mods import RemovalDialog

        if not mods_to_remove:
            return
        content_type = mods_to_remove[0].content_type
        try:
            plan = self.services.mods.plan_removal(profile, [m.id for m in mods_to_remove], content_type)
        except LauncherError as exc:
            self.error(t("Не удалось удалить"), exc)
            return
        dlg = RemovalDialog(self.window, plan)
        if dlg.exec() != RemovalDialog.DialogCode.Accepted:
            return
        try:
            count = self.services.mods.apply_removal(profile, plan, dlg.selected_orphans(), dlg.selected_configs())
        except (LauncherError, OSError) as exc:
            self.error(t("Не удалось удалить"), exc)
            return
        self.toast(t("Удалено файлов: {n}", n=count), kind="success")
        if on_done:
            on_done()

    def require_account_or_demo(self) -> bool:
        return self.services.accounts.active() is not None

    def auth_error(self, exc: AuthError) -> None:
        self.error(t("Ошибка входа"), exc)
