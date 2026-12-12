"""Dependency Resolver — рекурсивное разрешение зависимостей модов.

Алгоритм (обход в ширину):
1. для каждого запрошенного проекта выбирается лучшая совместимая версия (MC + загрузчик;
   релиз → бета → альфа, затем самая новая);
2. обязательные зависимости версии ставятся в очередь и обрабатываются так же (рекурсивно);
3. уже установленные зависимости не скачиваются повторно — проверяется лишь их совместимость;
4. необязательные зависимости собираются отдельно — пользователь сам решает, ставить ли их;
5. несовместимости (incompatible) с установленными или выбранными модами — ошибки плана;
6. если зависимость требует конкретную версию, но она не подходит к MC/загрузчику — берётся
   совместимая версия и выдаётся предупреждение.
Результат — ``InstallPlan``: полный список файлов к установке, пропущенные зависимости и проблемы.
"""
from __future__ import annotations

import logging
from collections import deque
from dataclasses import dataclass, field

from ..core.errors import LauncherError
from ..core.safety import is_safe_filename
from ..i18n import t
from ..profiles.models import LOADER_NAMES
from .models import (DEP_INCOMPATIBLE, DEP_OPTIONAL, DEP_REQUIRED, InstalledMod, ModFile, ModVersion,
                     compatible_loaders)
from .providers.base import ModProvider

log = logging.getLogger(__name__)

MAX_PLAN_ITEMS = 150


@dataclass
class PlanItem:
    project_id: str
    provider: str
    title: str
    version: ModVersion
    file: ModFile
    content_type: str
    reason: str  # requested | dependency | optional
    required_by: list[str] = field(default_factory=list)
    icon_url: str | None = None
    author: str = ""
    description: str = ""
    replaces: InstalledMod | None = None

    @property
    def size(self) -> int:
        return int(self.file.size or 0)


@dataclass
class SatisfiedDep:
    project_id: str
    title: str
    installed: InstalledMod
    required_by: list[str] = field(default_factory=list)
    warning: str | None = None


@dataclass
class OptionalDep:
    project_id: str
    title: str
    required_by: list[str] = field(default_factory=list)
    icon_url: str | None = None


@dataclass
class PlanIssue:
    level: str  # error | warning | info
    message: str
    project_id: str | None = None


@dataclass
class InstallPlan:
    profile_id: str
    provider: str
    mc_version: str
    loader: str
    content_type: str
    items: list[PlanItem] = field(default_factory=list)
    satisfied: list[SatisfiedDep] = field(default_factory=list)
    optional: list[OptionalDep] = field(default_factory=list)
    issues: list[PlanIssue] = field(default_factory=list)

    @property
    def total_size(self) -> int:
        return sum(i.size for i in self.items)

    @property
    def errors(self) -> list[PlanIssue]:
        return [i for i in self.issues if i.level == "error"]

    @property
    def warnings(self) -> list[PlanIssue]:
        return [i for i in self.issues if i.level == "warning"]

    @property
    def can_apply(self) -> bool:
        return bool(self.items)


class DependencyResolver:
    def __init__(self, provider: ModProvider, mc_version: str, loader: str, installed: list[InstalledMod],
                 content_type: str = "mod") -> None:
        self.provider = provider
        self.mc_version = mc_version
        self.loader = loader
        self.content_type = content_type
        self.loaders = compatible_loaders(loader, mc_version) if content_type in ("mod", "modpack") else []
        self.installed = [m for m in installed if m.content_type == content_type]
        self._installed_by_project = {m.project_id: m for m in self.installed
                                      if m.project_id and m.provider == provider.name}
        self._titles: dict[str, str] = {}
        self._icons: dict[str, str | None] = {}
        self._version_project: dict[str, str] = {}

    # ------------------------------------------------------------------ helpers
    @property
    def _loader_label(self) -> str:
        return LOADER_NAMES.get(self.loader, self.loader)

    def _title(self, project_id: str) -> str:
        return self._titles.get(project_id) or project_id

    def _project_of_version(self, version_id: str) -> str | None:
        if version_id in self._version_project:
            return self._version_project[version_id]
        try:
            pid = self.provider.get_version(version_id).project_id
        except LauncherError:
            pid = None
        if pid:
            self._version_project[version_id] = pid
        return pid

    def _prefetch_titles(self, project_ids: list[str]) -> None:
        missing = [p for p in dict.fromkeys(project_ids) if p and p not in self._titles]
        if not missing:
            return
        try:
            for hit in self.provider.get_projects(missing):
                self._titles[hit.project_id] = hit.title
                self._icons[hit.project_id] = hit.icon_url
        except LauncherError as exc:
            log.warning("Не удалось получить названия проектов: %s", exc)

    def _choose_version(self, project_id: str, version_id: str | None, parent: str | None,
                        plan: InstallPlan) -> ModVersion | None:
        if version_id:
            try:
                pinned = self.provider.get_version(version_id)
            except LauncherError:
                pinned = None
            if pinned is not None and pinned.supports(self.mc_version, self.loaders or None):
                return pinned
            if pinned is not None:
                plan.issues.append(PlanIssue("warning", t(
                    "«{parent}» просит версию {version} мода «{title}», но она не подходит для Minecraft {mc} "
                    "({loader}) — будет выбрана совместимая версия",
                    parent=parent or "?", version=pinned.version_number, title=self._title(project_id),
                    mc=self.mc_version, loader=self._loader_label), project_id))
        versions = self.provider.get_versions(project_id, game_version=self.mc_version,
                                              loaders=self.loaders or None)
        versions = [v for v in versions if v.supports(self.mc_version, self.loaders or None)]
        return ModProvider.pick_best(versions)

    # ------------------------------------------------------------------ resolve
    def resolve(self, targets: list[tuple[str, str | None]], include_optional: set[str] | frozenset = frozenset(),
                *, profile_id: str = "", allow_reinstall: bool = False) -> InstallPlan:
        plan = InstallPlan(profile_id=profile_id, provider=self.provider.name, mc_version=self.mc_version,
                           loader=self.loader, content_type=self.content_type)
        self._prefetch_titles([pid for pid, _ in targets])
        queue: deque[tuple[str, str | None, str | None, str]] = deque(
            (pid, vid, None, "requested") for pid, vid in targets)
        planned: dict[str, PlanItem] = {}
        satisfied: dict[str, SatisfiedDep] = {}
        optional: dict[str, OptionalDep] = {}
        processed_installed: set[str] = set()

        while queue:
            project_id, version_id, parent, reason = queue.popleft()
            if len(planned) >= MAX_PLAN_ITEMS:
                plan.issues.append(PlanIssue("error", t("Слишком длинная цепочка зависимостей — установка остановлена")))
                break
            title = self._title(project_id)

            if project_id in planned:
                item = planned[project_id]
                if parent and parent not in item.required_by:
                    item.required_by.append(parent)
                if version_id and item.version.id != version_id and reason != "requested":
                    plan.issues.append(PlanIssue("info", t(
                        "«{parent}» указывает другую версию «{title}»; будет установлена {version}",
                        parent=parent or "?", title=item.title, version=item.version.version_number), project_id))
                continue

            installed = self._installed_by_project.get(project_id)
            if installed is not None and reason != "requested":
                dep = satisfied.get(project_id)
                if dep is None:
                    dep = SatisfiedDep(project_id, installed.title or title, installed,
                                       warning=self._installed_warning(installed))
                    satisfied[project_id] = dep
                if parent and parent not in dep.required_by:
                    dep.required_by.append(parent)
                continue

            try:
                version = self._choose_version(project_id, version_id, parent, plan)
            except LauncherError as exc:
                plan.issues.append(PlanIssue("error", t("«{title}»: {error}", title=title, error=str(exc)), project_id))
                continue
            if version is None:
                if reason == "requested":
                    msg = t("У «{title}» нет версии для Minecraft {mc} ({loader})", title=title, mc=self.mc_version,
                            loader=self._loader_label)
                else:
                    msg = t("Зависимость «{title}» (нужна для «{parent}») недоступна для Minecraft {mc} ({loader})",
                            title=title, parent=parent or "?", mc=self.mc_version, loader=self._loader_label)
                plan.issues.append(PlanIssue("error", msg, project_id))
                continue

            replaces = None
            if installed is not None:  # явный запрос на уже установленный мод
                if installed.version_id == version.id and not allow_reinstall:
                    if project_id not in processed_installed:
                        processed_installed.add(project_id)
                        plan.issues.append(PlanIssue("info", t("«{title}» уже установлен (версия {version})",
                                                               title=installed.title,
                                                               version=installed.version_number), project_id))
                        self._enqueue_dependencies(version, installed.title, queue, plan, include_optional,
                                                   planned, optional)
                    continue
                replaces = installed

            file = version.primary_file
            if file is None:
                plan.issues.append(PlanIssue("error", t("У версии «{title}» нет файлов", title=title), project_id))
                continue
            if not file.url:
                plan.issues.append(PlanIssue("error", t(
                    "Автор «{title}» запретил загрузку через сторонние лаунчеры. Скачайте файл со страницы мода "
                    "вручную и добавьте его кнопкой «Добавить файл».", title=title), project_id))
                continue
            if not is_safe_filename(file.filename):
                plan.issues.append(PlanIssue("error", t("Недопустимое имя файла у «{title}»: {name}", title=title,
                                                        name=file.filename), project_id))
                continue
            item = PlanItem(project_id=project_id, provider=self.provider.name, title=title, version=version,
                            file=file, content_type=self.content_type,
                            reason="requested" if reason == "requested" else reason,
                            required_by=[parent] if parent else [], icon_url=self._icons.get(project_id),
                            replaces=replaces)
            planned[project_id] = item
            optional.pop(project_id, None)
            self._enqueue_dependencies(version, title, queue, plan, include_optional, planned, optional)

        plan.items = list(planned.values())
        plan.satisfied = list(satisfied.values())
        plan.optional = [o for pid, o in optional.items() if pid not in planned and pid not in satisfied]
        self._finalize_titles(plan)
        self._check_installed_incompatibilities(plan)
        return plan

    def _installed_warning(self, installed: InstalledMod) -> str | None:
        if not installed.enabled:
            return t("«{title}» установлен, но отключён — включите его", title=installed.title)
        if installed.game_versions and self.mc_version not in installed.game_versions:
            return t("Установленная версия «{title}» не заявляет поддержку Minecraft {mc}", title=installed.title,
                     mc=self.mc_version)
        if self.loaders and installed.loaders and not set(installed.loaders) & set(self.loaders):
            return t("Установленная версия «{title}» сделана для другого загрузчика", title=installed.title)
        return None

    def _enqueue_dependencies(self, version: ModVersion, parent_title: str,
                              queue: deque, plan: InstallPlan, include_optional: set[str] | frozenset,
                              planned: dict[str, PlanItem], optional: dict[str, OptionalDep]) -> None:
        dep_ids: list[str] = []
        resolved: list[tuple[str | None, str | None, str, str | None]] = []
        for dep in version.dependencies:
            pid = dep.project_id
            if not pid and dep.version_id:
                pid = self._project_of_version(dep.version_id)
            resolved.append((pid, dep.version_id, dep.kind, dep.file_name))
            if pid:
                dep_ids.append(pid)
        self._prefetch_titles(dep_ids)
        for pid, vid, kind, file_name in resolved:
            if kind == DEP_REQUIRED:
                if not pid:
                    plan.issues.append(PlanIssue("warning", t(
                        "«{parent}» требует внешний файл {name}, который нельзя установить автоматически",
                        parent=parent_title, name=file_name or "?")))
                    continue
                queue.append((pid, vid, parent_title, "dependency"))
            elif kind == DEP_OPTIONAL:
                if not pid:
                    continue
                if pid in include_optional:
                    queue.append((pid, vid, parent_title, "optional"))
                elif pid not in planned and pid not in self._installed_by_project:
                    entry = optional.setdefault(pid, OptionalDep(pid, self._title(pid), icon_url=self._icons.get(pid)))
                    if parent_title not in entry.required_by:
                        entry.required_by.append(parent_title)
            elif kind == DEP_INCOMPATIBLE:
                if pid and (pid in self._installed_by_project or pid in planned):
                    other = planned[pid].title if pid in planned else self._installed_by_project[pid].title
                    plan.issues.append(PlanIssue("error", t("«{a}» несовместим с «{b}»", a=parent_title, b=other), pid))

    def _finalize_titles(self, plan: InstallPlan) -> None:
        ids = [i.project_id for i in plan.items] + [o.project_id for o in plan.optional]
        self._prefetch_titles(ids)
        for item in plan.items:
            item.title = self._titles.get(item.project_id, item.title)
            item.icon_url = item.icon_url or self._icons.get(item.project_id)
        for opt in plan.optional:
            opt.title = self._titles.get(opt.project_id, opt.title)
            opt.icon_url = opt.icon_url or self._icons.get(opt.project_id)

    def _check_installed_incompatibilities(self, plan: InstallPlan) -> None:
        planned = {i.project_id: i for i in plan.items}
        for mod in self.installed:
            for dep in mod.dependencies:
                if dep.kind == DEP_INCOMPATIBLE and dep.project_id in planned:
                    plan.issues.append(PlanIssue("error", t("Установленный «{a}» несовместим с «{b}»", a=mod.title,
                                                            b=planned[dep.project_id].title), dep.project_id))
