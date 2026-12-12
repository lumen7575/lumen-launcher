"""Диалоги менеджера модов: план установки (с зависимостями) и удаление (с анализом зависимостей)."""
from __future__ import annotations

from typing import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QCheckBox, QHBoxLayout, QLabel, QScrollArea, QVBoxLayout, QWidget

from ...core.utils import human_size
from ...i18n import t
from ...mods.manager import RemovalPlan
from ...mods.resolver import InstallPlan
from ...profiles.models import LOADER_NAMES, Profile
from ..icons import pixmap
from ..theme import palette
from ..widgets.common import Avatar, Card, Spinner, badge, clear_layout, label
from .base import Dialog

_REASON = {"requested": "Выбран вами", "dependency": "Зависимость", "optional": "Необязательная"}


def _row(title: str, subtitle: str, icon_url: str | None, right: list[QWidget], muted: bool = False) -> QWidget:
    w = QWidget()
    lay = QHBoxLayout(w)
    lay.setContentsMargins(4, 4, 4, 4)
    lay.setSpacing(10)
    av = Avatar(34, 9)
    av.set_image(icon_url, title)
    lay.addWidget(av)
    texts = QVBoxLayout()
    texts.setSpacing(0)
    t1 = label(title, "h3")
    texts.addWidget(t1)
    t2 = label(subtitle, "faint" if muted else "muted", wrap=True)
    texts.addWidget(t2)
    lay.addLayout(texts, 1)
    for r in right:
        lay.addWidget(r, 0, Qt.AlignmentFlag.AlignVCenter)
    return w


def _issue(level: str, message: str) -> QWidget:
    p = palette()
    icon_name, color = {"error": ("x-circle", p.danger), "warning": ("alert", p.warning)}.get(level, ("info", p.info))
    w = QWidget()
    lay = QHBoxLayout(w)
    lay.setContentsMargins(2, 2, 2, 2)
    lay.setSpacing(8)
    ic = QLabel()
    ic.setPixmap(pixmap(icon_name, color, 16))
    lay.addWidget(ic, 0, Qt.AlignmentFlag.AlignTop)
    lay.addWidget(label(message, None, wrap=True), 1)
    return w


class InstallPlanDialog(Dialog):
    """Показывает все файлы, которые будут установлены, и проблемы. Необязательные зависимости можно
    отметить — тогда план пересчитывается (вместе с их собственными зависимостями)."""

    def __init__(self, parent: QWidget | None, profile: Profile, plan: InstallPlan,
                 recompute: Callable[[set[str], Callable[[InstallPlan], None], Callable[[Exception], None]], None],
                 title: str) -> None:
        loader = LOADER_NAMES.get(profile.loader, profile.loader)
        super().__init__(parent, title, t("Сборка «{name}» · Minecraft {mc} · {loader}", name=profile.name,
                                          mc=profile.mc_version, loader=loader), width=640)
        self.setMinimumHeight(520)
        self.plan = plan
        self._recompute = recompute
        self._selected_optional: set[str] = set()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        self._content = QWidget()
        self._lay = QVBoxLayout(self._content)
        self._lay.setContentsMargins(0, 0, 6, 0)
        self._lay.setSpacing(10)
        scroll.setWidget(self._content)
        self.body.addWidget(scroll, 1)
        self._spinner_row = QHBoxLayout()
        self._spinner = Spinner(18)
        self._spinner.hide()
        self._spinner_text = label(t("Пересчёт зависимостей…"), "muted")
        self._spinner_text.hide()
        self._spinner_row.addWidget(self._spinner)
        self._spinner_row.addWidget(self._spinner_text)
        self._spinner_row.addStretch(1)
        self.body.addLayout(self._spinner_row)
        self.add_button(t("Отмена"), None, self.reject)
        self.install_btn = self.add_button(t("Установить"), "primary", self.accept, "download", default=True)
        self._render()

    def _render(self) -> None:
        clear_layout(self._lay)
        plan = self.plan
        if plan.errors or plan.warnings or [i for i in plan.issues if i.level == "info"]:
            box = Card(flat=True, padding=12, spacing=6)
            for issue in sorted(plan.issues, key=lambda i: {"error": 0, "warning": 1}.get(i.level, 2)):
                box.lay.addWidget(_issue(issue.level, issue.message))
            self._lay.addWidget(box)
        if plan.items:
            self._lay.addWidget(label(t("Будет установлено: {n} · {size}", n=len(plan.items),
                                        size=human_size(plan.total_size)), "h3"))
            card = Card(padding=10, spacing=2)
            for item in plan.items:
                reason = t(_REASON.get(item.reason, item.reason))
                if item.reason != "requested" and item.required_by:
                    reason = t("Нужен для: {names}", names=", ".join(f"«{n}»" for n in item.required_by[:3]))
                if item.replaces is not None:
                    reason = t("Обновление: {old} → {new}", old=item.replaces.version_number or "?",
                               new=item.version.version_number)
                sub = f"{item.version.version_number} · {item.file.filename} · {human_size(item.size)}"
                kind = "badge-accent" if item.reason == "requested" else "badge"
                card.lay.addWidget(_row(item.title, sub, item.icon_url, [badge(reason, kind)]))
            self._lay.addWidget(card)
        if plan.satisfied:
            self._lay.addWidget(label(t("Уже установлено (не будет скачано повторно)"), "h3"))
            card = Card(padding=10, spacing=2)
            for dep in plan.satisfied:
                sub = dep.warning or t("Нужен для: {names}", names=", ".join(f"«{n}»" for n in dep.required_by[:3]))
                card.lay.addWidget(_row(dep.title, sub, dep.installed.icon_url,
                                        [badge(t("Установлено"), "badge-warning" if dep.warning else "badge")]))
            self._lay.addWidget(card)
        if plan.optional:
            self._lay.addWidget(label(t("Необязательные зависимости"), "h3"))
            self._lay.addWidget(label(t("Отметьте, если хотите установить их тоже (с их собственными зависимостями)."),
                                      "faint", wrap=True))
            card = Card(padding=10, spacing=2)
            for opt in plan.optional:
                cb = QCheckBox()
                cb.setChecked(opt.project_id in self._selected_optional)
                cb.toggled.connect(lambda checked, pid=opt.project_id: self._toggle_optional(pid, checked))
                sub = t("Улучшает: {names}", names=", ".join(f"«{n}»" for n in opt.required_by[:3]))
                card.lay.addWidget(_row(opt.title, sub, opt.icon_url, [cb]))
            self._lay.addWidget(card)
        if not plan.items:
            self._lay.addWidget(label(t("Нечего устанавливать."), "muted"))
        self._lay.addStretch(1)
        self.install_btn.setEnabled(bool(plan.items))
        self.install_btn.setText(t("Установить ({n})", n=len(plan.items)) if plan.items else t("Установить"))

    def _toggle_optional(self, project_id: str, checked: bool) -> None:
        if checked:
            self._selected_optional.add(project_id)
        else:
            self._selected_optional.discard(project_id)
        self._spinner.show()
        self._spinner_text.show()
        self.install_btn.setEnabled(False)

        def done(plan: InstallPlan) -> None:
            self._spinner.hide()
            self._spinner_text.hide()
            self.plan = plan
            self._render()

        def failed(exc: Exception) -> None:
            self._spinner.hide()
            self._spinner_text.setText(str(exc))

        self._recompute(set(self._selected_optional), done, failed)


class RemovalDialog(Dialog):
    def __init__(self, parent: QWidget | None, plan: RemovalPlan) -> None:
        names = ", ".join(f"«{m.title}»" for m in plan.targets[:3])
        super().__init__(parent, t("Удалить {names}?", names=names) if len(plan.targets) <= 3
                         else t("Удалить выбранные ({n})?", n=len(plan.targets)), width=560)
        self.plan = plan
        self.orphan_boxes: dict[int, QCheckBox] = {}
        self.config_boxes: list[tuple[QCheckBox, object]] = []
        if plan.orphans:
            self.body.addWidget(label(t("Эти зависимости больше никому не нужны — удалить и их:"), "h3"))
            card = Card(padding=10, spacing=2)
            for mod in plan.orphans:
                cb = QCheckBox()
                cb.setChecked(True)
                self.orphan_boxes[mod.id] = cb
                card.lay.addWidget(_row(mod.title, mod.version_number or mod.file_name, mod.icon_url, [cb]))
            self.body.addWidget(card)
        if plan.kept:
            self.body.addWidget(label(t("Останутся, потому что нужны другим модам:"), "h3"))
            card = Card(padding=10, spacing=2)
            for mod, users in plan.kept:
                card.lay.addWidget(_row(mod.title, t("Используется: {names}", names=", ".join(users[:4])),
                                        mod.icon_url, [], muted=True))
            self.body.addWidget(card)
        if plan.configs:
            self.body.addWidget(label(t("Файлы настроек этих модов (по умолчанию сохраняются):"), "h3"))
            card = Card(padding=12, spacing=4)
            for path in plan.configs:
                cb = QCheckBox(t("Удалить {name} (в корзину)", name=path.name))
                cb.setChecked(False)
                self.config_boxes.append((cb, path))
                card.lay.addWidget(cb)
            self.body.addWidget(card)
        if not plan.orphans and not plan.kept and not plan.configs:
            self.body.addWidget(label(t("Файлы мода будут удалены из сборки."), "muted"))
        self.add_button(t("Отмена"), None, self.reject)
        self.add_button(t("Удалить"), "danger", self.accept, "trash", default=True)

    def selected_orphans(self) -> list[int]:
        return [mid for mid, cb in self.orphan_boxes.items() if cb.isChecked()]

    def selected_configs(self) -> list:
        return [path for cb, path in self.config_boxes if cb.isChecked()]
