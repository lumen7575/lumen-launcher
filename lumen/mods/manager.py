"""Mod Manager: индекс установленного контента, установка по плану, удаление с анализом
зависимостей, включение/отключение, обновления и проверка совместимости."""
from __future__ import annotations

import json
import logging
import os
import shutil
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from ..core.errors import ModError
from ..core.hashing import hashes_of
from ..core.paths import AppPaths
from ..core.safety import ensure_safe_filename, is_valid_zip, is_within
from ..core.tasks import OperationContext
from ..db.database import Database
from ..downloads import FileSpec
from ..i18n import t
from ..profiles.manager import ProfileManager
from ..profiles.models import LOADER_NAMES, Profile
from .jarmeta import BUILTIN_IDS, JarMeta, read_icon, read_jar_meta
from .models import DEP_INCOMPATIBLE, DEP_REQUIRED, InstalledMod, ModVersion, compatible_loaders
from .providers.base import ModProvider
from .resolver import DependencyResolver, InstallPlan
from .versionrange import matches

log = logging.getLogger(__name__)

CONTENT_EXTENSIONS = {"mod": (".jar",), "resourcepack": (".zip",), "shader": (".zip",)}


@dataclass
class RemovalPlan:
    targets: list[InstalledMod]
    orphans: list[InstalledMod] = field(default_factory=list)
    kept: list[tuple[InstalledMod, list[str]]] = field(default_factory=list)
    configs: list[Path] = field(default_factory=list)


@dataclass
class UpdateCandidate:
    installed: InstalledMod
    version: ModVersion


@dataclass
class CompatIssue:
    level: str  # error | warning
    title: str
    message: str
    fix: tuple | None = None  # ("install", provider, project_id) | ("enable", mod_id) | ("disable", mod_id)


class ModManager:
    def __init__(self, db: Database, paths: AppPaths, profiles: ProfileManager,
                 providers: dict[str, ModProvider]) -> None:
        self.db = db
        self.paths = paths
        self.profiles = profiles
        self.providers = providers
        self._lock = threading.RLock()
        self._listeners: list[Callable[[str], None]] = []

    def add_listener(self, fn: Callable[[str], None]) -> None:
        self._listeners.append(fn)

    def _emit(self, profile_id: str) -> None:
        for fn in list(self._listeners):
            try:
                fn(profile_id)
            except Exception:  # pragma: no cover
                log.exception("Ошибка обработчика модов")

    def provider(self, name: str) -> ModProvider:
        prov = self.providers.get(name)
        if prov is None:
            raise ModError(t("Неизвестный источник модов: {name}", name=name))
        if not prov.available():
            raise ModError(t("Источник {name} недоступен — проверьте настройки", name=prov.display_name))
        return prov

    # ------------------------------------------------------------------ индекс
    def installed(self, profile: Profile, content_type: str = "mod", sync: bool = True) -> list[InstalledMod]:
        if sync:
            self.sync(profile, content_type)
        rows = self.db.query("SELECT * FROM mods WHERE profile_id=? AND content_type=? ORDER BY LOWER(title)",
                             (profile.id, content_type))
        return [InstalledMod.from_row(r) for r in rows]

    def all_installed(self, profile: Profile) -> list[InstalledMod]:
        rows = self.db.query("SELECT * FROM mods WHERE profile_id=?", (profile.id,))
        return [InstalledMod.from_row(r) for r in rows]

    def sync(self, profile: Profile, content_type: str = "mod") -> bool:
        """Сверить индекс с папкой: новые файлы добавить (как локальные), исчезнувшие — убрать."""
        folder = self.profiles.content_dir(profile, content_type)
        folder.mkdir(parents=True, exist_ok=True)
        exts = CONTENT_EXTENSIONS.get(content_type, (".jar",))
        on_disk: dict[str, bool] = {}
        for entry in folder.iterdir():
            if not entry.is_file():
                continue
            name = entry.name
            enabled = True
            if name.endswith(".disabled"):
                name, enabled = name[: -len(".disabled")], False
            if name.lower().endswith(exts):
                on_disk[name] = enabled
        changed = False
        with self._lock:
            rows = {r["file_name"]: r for r in self.db.query(
                "SELECT id, file_name, enabled FROM mods WHERE profile_id=? AND content_type=?",
                (profile.id, content_type))}
            for name, row in rows.items():
                if name not in on_disk:
                    self.db.execute("DELETE FROM mods WHERE id=?", (row["id"],))
                    changed = True
                elif bool(row["enabled"]) != on_disk[name]:
                    self.db.execute("UPDATE mods SET enabled=? WHERE id=?", (int(on_disk[name]), row["id"]))
                    changed = True
            for name, enabled in on_disk.items():
                if name not in rows:
                    path = folder / (name if enabled else name + ".disabled")
                    self._insert_local(profile, content_type, path, name, enabled)
                    changed = True
        if changed:
            self._emit(profile.id)
        return changed

    def _insert_local(self, profile: Profile, content_type: str, path: Path, name: str, enabled: bool) -> None:
        try:
            hashes = hashes_of(path)
            size = path.stat().st_size
        except OSError:
            return
        meta = read_jar_meta(path) if content_type == "mod" else None
        title = (meta.name if meta and meta.name else Path(name).stem)
        icon_url = self._cache_icon(path, meta, hashes["sha1"]) if meta else None
        self.db.execute(
            "INSERT OR IGNORE INTO mods(profile_id, content_type, file_name, enabled, title, version_number, author, "
            "description, sha1, sha512, size, meta, icon_url, reason, installed_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (profile.id, content_type, name, int(enabled), title, meta.version if meta else "",
             ", ".join(meta.authors[:3]) if meta else "", (meta.description if meta else "")[:500],
             hashes["sha1"], hashes["sha512"], size, json.dumps(meta.to_dict() if meta else {}), icon_url,
             "user", time.time()),
        )

    def _cache_icon(self, path: Path, meta: JarMeta | None, sha1: str) -> str | None:
        data = read_icon(path, meta)
        if not data:
            return None
        target = self.paths.mod_icons / f"{sha1}.png"
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            return target.as_uri()
        except OSError:
            return None

    def refresh_metadata(self, profile: Profile) -> None:
        """Перечитать метаданные jar всех модов (например, после обновления лаунчера)."""
        folder = self.profiles.content_dir(profile, "mod")
        for mod in self.installed(profile, "mod"):
            meta = read_jar_meta(folder / mod.disk_name)
            if meta is not None:
                self.db.execute("UPDATE mods SET meta=? WHERE id=?", (json.dumps(meta.to_dict()), mod.id))

    def identify_local(self, profile: Profile, content_type: str = "mod") -> int:
        """Определить по SHA-1 через Modrinth, какие локальные файлы являются известными проектами."""
        rows = self.db.query("SELECT id, sha1, title, icon_url FROM mods WHERE profile_id=? AND content_type=? "
                             "AND provider IS NULL AND sha1 IS NOT NULL", (profile.id, content_type))
        if not rows:
            return 0
        modrinth = self.providers.get("modrinth")
        if modrinth is None:
            return 0
        found = modrinth.identify([r["sha1"] for r in rows])
        if not found:
            return 0
        projects = {p.project_id: p for p in modrinth.get_projects([v.project_id for v in found.values()])}
        count = 0
        for row in rows:
            version = found.get(row["sha1"])
            if version is None:
                continue
            project = projects.get(version.project_id)
            self.db.execute(
                "UPDATE mods SET provider='modrinth', project_id=?, version_id=?, title=?, version_number=?, "
                "icon_url=COALESCE(?, icon_url), description=COALESCE(?, description), game_versions=?, loaders=?, "
                "dependencies=? WHERE id=?",
                (version.project_id, version.id, project.title if project else row["title"], version.version_number,
                 project.icon_url if project else None, project.description if project else None,
                 json.dumps(version.game_versions), json.dumps(version.loaders),
                 json.dumps([d.to_dict() for d in version.dependencies]), row["id"]))
            count += 1
        if count:
            self._emit(profile.id)
        return count

    # ------------------------------------------------------------------ установка
    def plan_install(self, profile: Profile, provider_name: str, targets: list[tuple[str, str | None]],
                     content_type: str = "mod", include_optional: set[str] | frozenset = frozenset(),
                     allow_reinstall: bool = False) -> InstallPlan:
        if content_type == "mod" and profile.loader == "vanilla":
            raise ModError(t("В сборке без загрузчика модов моды не работают. Создайте сборку с Fabric, Forge, "
                             "NeoForge или Quilt."))
        provider = self.provider(provider_name)
        installed = self.installed(profile, content_type)
        resolver = DependencyResolver(provider, profile.mc_version, profile.loader, installed, content_type)
        plan = resolver.resolve(targets, include_optional, profile_id=profile.id, allow_reinstall=allow_reinstall)
        if content_type == "shader" and profile.loader in ("fabric", "quilt", "forge", "neoforge"):
            mods = self.installed(profile, "mod", sync=False)
            if not any(("iris" in (m.title or "").lower()) or ("oculus" in (m.title or "").lower()) for m in mods):
                from .resolver import PlanIssue

                plan.issues.append(PlanIssue("warning", t("Для шейдеров нужен мод Iris (Fabric/Quilt/NeoForge) или "
                                                          "Oculus (Forge) — установите его из каталога модов")))
        return plan

    def apply_plan(self, profile: Profile, plan: InstallPlan, ctx: OperationContext) -> list[str]:
        """Скачать файлы плана во временную папку, проверить и только затем переместить в сборку."""
        if not plan.items:
            return []
        folder = self.profiles.content_dir(profile, plan.content_type)
        folder.mkdir(parents=True, exist_ok=True)
        self.paths.temp.mkdir(parents=True, exist_ok=True)
        stage = Path(tempfile.mkdtemp(prefix="mods-", dir=self.paths.temp))
        try:
            specs = []
            for item in plan.items:
                ensure_safe_filename(item.file.filename)
                specs.append(FileSpec(item.file.url, stage / item.file.filename, sha1=item.file.sha1,
                                      sha512=item.file.sha512, size=item.file.size, label=item.title))
            ctx.set_status(t("Загрузка файлов ({n})…", n=len(specs)))
            ctx.download(specs, t("Моды для «{name}»", name=profile.name))
            ctx.check_cancelled()
            ctx.set_status(t("Установка файлов…"))
            for item in plan.items:
                path = stage / item.file.filename
                if item.content_type == "mod" and not is_valid_zip(path):
                    raise ModError(t("Скачанный файл «{name}» повреждён", name=item.file.filename))
            installed_titles = []
            with self._lock:
                for item in plan.items:
                    self._place(profile, folder, stage / item.file.filename, item)
                    installed_titles.append(item.title)
            self._emit(profile.id)
            return installed_titles
        finally:
            shutil.rmtree(stage, ignore_errors=True)

    def _place(self, profile: Profile, folder: Path, staged: Path, item) -> None:
        name = item.file.filename
        target = folder / name
        if item.replaces is not None:
            for old_name in (item.replaces.file_name, item.replaces.file_name + ".disabled"):
                old = folder / old_name
                if old.exists() and old_name != name:
                    old.unlink()
            self.db.execute("DELETE FROM mods WHERE id=?", (item.replaces.id,))
        self.db.execute("DELETE FROM mods WHERE profile_id=? AND content_type=? AND file_name=?",
                        (profile.id, item.content_type, name))
        disabled = folder / (name + ".disabled")
        if disabled.exists():
            disabled.unlink()
        shutil.move(str(staged), str(target))
        meta = read_jar_meta(target) if item.content_type == "mod" else None
        hashes = hashes_of(target)
        reason = "user" if item.reason == "requested" else "dependency"
        if item.replaces is not None:
            reason = item.replaces.reason
        self.db.execute(
            "INSERT INTO mods(profile_id, content_type, file_name, enabled, provider, project_id, version_id, title, "
            "version_number, author, icon_url, description, sha1, sha512, size, game_versions, loaders, dependencies, "
            "meta, reason, installed_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (profile.id, item.content_type, name, 1, item.provider, item.project_id, item.version.id, item.title,
             item.version.version_number, item.author or (", ".join(meta.authors[:2]) if meta else ""),
             item.icon_url, item.description or (meta.description[:500] if meta else ""), hashes["sha1"],
             hashes["sha512"], target.stat().st_size, json.dumps(item.version.game_versions),
             json.dumps(item.version.loaders), json.dumps([d.to_dict() for d in item.version.dependencies]),
             json.dumps(meta.to_dict() if meta else {}), reason, time.time()),
        )

    def add_local_files(self, profile: Profile, files: list[Path], content_type: str = "mod") -> list[str]:
        folder = self.profiles.content_dir(profile, content_type)
        folder.mkdir(parents=True, exist_ok=True)
        exts = CONTENT_EXTENSIONS.get(content_type, (".jar",))
        added = []
        for src in files:
            src = Path(src)
            if not src.name.lower().endswith(exts):
                raise ModError(t("Файл {name} не подходит: ожидается {ext}", name=src.name, ext=", ".join(exts)))
            if not is_valid_zip(src):
                raise ModError(t("Файл {name} повреждён или не является архивом", name=src.name))
            ensure_safe_filename(src.name)
            shutil.copyfile(src, folder / src.name)
            added.append(src.name)
        self.sync(profile, content_type)
        try:
            self.identify_local(profile, content_type)
        except Exception as exc:  # определение — бонус; ошибка сети не должна мешать
            log.info("Не удалось определить файлы через Modrinth: %s", exc)
        return added

    # ------------------------------------------------------------------ включение/выключение
    def set_enabled(self, profile: Profile, mod: InstalledMod, enabled: bool) -> None:
        folder = self.profiles.content_dir(profile, mod.content_type)
        src = folder / mod.disk_name
        dst = folder / (mod.file_name if enabled else mod.file_name + ".disabled")
        if src == dst:
            return
        if not src.exists():
            self.sync(profile, mod.content_type)
            raise ModError(t("Файл «{name}» не найден — список обновлён", name=mod.file_name))
        os.replace(src, dst)
        self.db.execute("UPDATE mods SET enabled=? WHERE id=?", (int(enabled), mod.id))
        self._emit(profile.id)

    # ------------------------------------------------------------------ удаление
    @staticmethod
    def _requires(user: InstalledMod, dep: InstalledMod) -> bool:
        if dep.project_id and any(d.kind == DEP_REQUIRED and d.project_id == dep.project_id
                                  for d in user.dependencies):
            return True
        depends = set((user.meta.get("depends") or {}).keys())
        return bool(depends & set(dep.mod_ids))

    def plan_removal(self, profile: Profile, mod_ids: list[int], content_type: str = "mod") -> RemovalPlan:
        installed = self.installed(profile, content_type)
        by_id = {m.id: m for m in installed}
        targets = [by_id[i] for i in mod_ids if i in by_id]
        removing = {m.id for m in targets}
        orphans: list[InstalledMod] = []
        changed = True
        while changed:
            changed = False
            gone = removing | {o.id for o in orphans}
            for mod in installed:
                if mod.id in gone or mod.reason != "dependency":
                    continue
                needed_by_removed = any(self._requires(r, mod) for r in installed if r.id in gone)
                still_used = any(self._requires(u, mod) for u in installed if u.id not in gone and u.id != mod.id)
                if needed_by_removed and not still_used:
                    orphans.append(mod)
                    changed = True
        gone = removing | {o.id for o in orphans}
        kept: list[tuple[InstalledMod, list[str]]] = []
        for mod in installed:
            if mod.id in gone or mod.reason != "dependency":
                continue
            if any(self._requires(r, mod) for r in targets):
                users = [u.title for u in installed if u.id not in gone and u.id != mod.id and self._requires(u, mod)]
                if users:
                    kept.append((mod, users))
        configs = self._config_candidates(profile, targets + orphans) if content_type == "mod" else []
        return RemovalPlan(targets=targets, orphans=orphans, kept=kept, configs=configs)

    def _config_candidates(self, profile: Profile, mods: list[InstalledMod]) -> list[Path]:
        config_dir = self.profiles.game_dir(profile) / "config"
        if not config_dir.is_dir():
            return []
        ids = {i.lower() for m in mods for i in m.mod_ids if i and i.lower() not in BUILTIN_IDS and len(i) > 2}
        result = []
        for entry in config_dir.iterdir():
            stem = entry.name.lower()
            for mod_id in ids:
                if stem == mod_id or stem.startswith(mod_id + ".") or stem.startswith(mod_id + "-") \
                        or stem.startswith(mod_id + "_"):
                    result.append(entry)
                    break
        return sorted(result)

    def apply_removal(self, profile: Profile, plan: RemovalPlan, remove_orphans: list[int],
                      remove_configs: list[Path]) -> int:
        to_remove = plan.targets + [o for o in plan.orphans if o.id in set(remove_orphans)]
        count = 0
        with self._lock:
            for mod in to_remove:
                folder = self.profiles.content_dir(profile, mod.content_type)
                for name in (mod.file_name, mod.file_name + ".disabled"):
                    path = folder / name
                    if path.exists():
                        path.unlink()
                self.db.execute("DELETE FROM mods WHERE id=?", (mod.id,))
                count += 1
        game_dir = self.profiles.game_dir(profile)
        for cfg in remove_configs:
            if not is_within(game_dir / "config", cfg) or not cfg.exists():
                continue
            try:
                from send2trash import send2trash

                send2trash(str(cfg))
            except Exception:
                if cfg.is_dir():
                    shutil.rmtree(cfg, ignore_errors=True)
                else:
                    cfg.unlink(missing_ok=True)
        self._emit(profile.id)
        return count

    # ------------------------------------------------------------------ обновления
    def check_updates(self, profile: Profile, content_type: str = "mod") -> list[UpdateCandidate]:
        mods = [m for m in self.installed(profile, content_type) if m.provider and m.project_id]
        loaders = compatible_loaders(profile.loader, profile.mc_version) if content_type == "mod" else []
        result: list[UpdateCandidate] = []
        modrinth_mods = [m for m in mods if m.provider == "modrinth" and m.sha1]
        if modrinth_mods and "modrinth" in self.providers:
            latest = self.providers["modrinth"].latest_versions([m.sha1 for m in modrinth_mods], profile.mc_version,
                                                                loaders)
            for mod in modrinth_mods:
                version = latest.get(mod.sha1 or "")
                if version and version.id != mod.version_id and version.primary_file is not None:
                    result.append(UpdateCandidate(mod, version))
        cf = self.providers.get("curseforge")
        cf_mods = [m for m in mods if m.provider == "curseforge"]
        if cf_mods and cf is not None and cf.available():
            for mod in cf_mods:
                try:
                    versions = [v for v in cf.get_versions(mod.project_id, game_version=profile.mc_version,
                                                           loaders=loaders or None)
                                if v.supports(profile.mc_version, loaders or None)]
                except Exception as exc:
                    log.info("Не удалось проверить обновления %s: %s", mod.title, exc)
                    continue
                best = ModProvider.pick_best(versions)
                if best and best.id != mod.version_id:
                    current = next((v for v in versions if v.id == mod.version_id), None)
                    if current is None or best.date_published > current.date_published:
                        result.append(UpdateCandidate(mod, best))
        return result

    def plan_updates(self, profile: Profile, candidates: list[UpdateCandidate]) -> list[InstallPlan]:
        """Планы обновления, сгруппированные по источнику (новые зависимости тоже будут учтены)."""
        plans = []
        by_provider: dict[str, list[UpdateCandidate]] = {}
        for c in candidates:
            by_provider.setdefault(c.installed.provider or "", []).append(c)
        for provider_name, items in by_provider.items():
            content_type = items[0].installed.content_type
            plan = self.plan_install(profile, provider_name,
                                     [(c.installed.project_id or "", c.version.id) for c in items], content_type)
            plans.append(plan)
        return plans

    # ------------------------------------------------------------------ совместимость
    def check_compatibility(self, profile: Profile) -> list[CompatIssue]:
        mods = self.installed(profile, "mod")
        enabled = [m for m in mods if m.enabled]
        issues: list[CompatIssue] = []
        if profile.loader == "vanilla":
            if enabled:
                issues.append(CompatIssue("warning", t("Сборка без загрузчика"),
                                          t("В папке mods есть файлы, но без загрузчика модов они не загрузятся")))
            return issues
        loaders = compatible_loaders(profile.loader, profile.mc_version)
        all_ids: dict[str, list[InstalledMod]] = {}
        provided: dict[str, list[tuple[InstalledMod, str]]] = {}
        for mod in enabled:
            versions = mod.meta.get("versions") or {}
            for mod_id in mod.mod_ids:
                all_ids.setdefault(mod_id, []).append(mod)
                provided.setdefault(mod_id, []).append(
                    (mod, versions.get(mod_id) or mod.meta.get("version") or mod.version_number))
        projects = {m.project_id: m for m in mods if m.project_id}
        for mod in enabled:
            meta_loader = mod.meta.get("loader")
            if meta_loader in ("fabric", "quilt", "forge", "neoforge"):
                ok = meta_loader in loaders or (profile.loader == "quilt" and meta_loader == "fabric") \
                    or (profile.loader == "neoforge" and meta_loader == "forge" and profile.mc_version == "1.20.1")
                if not ok:
                    issues.append(CompatIssue("error", mod.title, t(
                        "Мод сделан для {mod_loader}, а сборка использует {loader}",
                        mod_loader=LOADER_NAMES.get(meta_loader, meta_loader),
                        loader=profile.loader_name), ("disable", mod.id)))
                    continue
            if mod.loaders and loaders and not set(mod.loaders) & set(loaders) and not meta_loader:
                issues.append(CompatIssue("error", mod.title, t("Версия мода не поддерживает {loader}",
                                                                loader=profile.loader_name), ("disable", mod.id)))
            if mod.game_versions and profile.mc_version not in mod.game_versions:
                shown = ", ".join(mod.game_versions[-3:])
                issues.append(CompatIssue("warning", mod.title, t(
                    "Версия мода рассчитана на Minecraft {versions}, а сборка — {mc}", versions=shown,
                    mc=profile.mc_version)))
            elif not mod.game_versions and mod.meta.get("mc_range"):
                if matches(profile.mc_version, mod.meta["mc_range"]) is False:
                    issues.append(CompatIssue("warning", mod.title, t(
                        "Мод рассчитан на Minecraft {versions}, а сборка — {mc}", versions=mod.meta["mc_range"],
                        mc=profile.mc_version)))
            for dep_id, predicate in (mod.meta.get("depends") or {}).items():
                if dep_id in BUILTIN_IDS:
                    continue
                if dep_id in all_ids:
                    candidates = provided.get(dep_id, [])
                    if candidates and all(matches(v, predicate) is False for _, v in candidates):
                        issues.append(CompatIssue("warning", mod.title, t(
                            "Нужен «{dep}» версии {range}, а установлена {version}", dep=candidates[0][0].title,
                            range=predicate, version=candidates[0][1])))
                    continue
                fix = None
                for d in mod.dependencies:
                    if d.kind == DEP_REQUIRED and d.project_id and d.project_id not in projects:
                        fix = ("install", mod.provider, d.project_id)
                        break
                disabled_match = next((m for m in mods if not m.enabled and dep_id in m.mod_ids), None)
                if disabled_match is not None:
                    issues.append(CompatIssue("error", mod.title, t(
                        "Требуется мод «{dep}», но он отключён", dep=disabled_match.title),
                        ("enable", disabled_match.id)))
                else:
                    issues.append(CompatIssue("error", mod.title, t("Требуется мод «{dep}», но он не установлен",
                                                                    dep=dep_id), fix))
            for dep in mod.dependencies:
                if dep.kind == DEP_REQUIRED and dep.project_id and dep.project_id not in projects \
                        and not (mod.meta.get("depends")):
                    issues.append(CompatIssue("error", mod.title, t("Не установлена обязательная зависимость"),
                                              ("install", mod.provider, dep.project_id)))
                if dep.kind == DEP_INCOMPATIBLE and dep.project_id in projects and projects[dep.project_id].enabled:
                    issues.append(CompatIssue("error", mod.title, t("Несовместим с «{other}»",
                                                                    other=projects[dep.project_id].title)))
            for broken_id, predicate in (mod.meta.get("breaks") or {}).items():
                for other, other_version in provided.get(broken_id, []):
                    if other.id != mod.id and matches(other_version, predicate) is True:
                        issues.append(CompatIssue("error", mod.title, t(
                            "Конфликтует с «{other}» {version}", other=other.title, version=other_version),
                            ("disable", other.id)))
                        break
        for mod_id, owners in all_ids.items():
            files = {m.id for m in owners}
            if len(files) > 1 and mod_id not in BUILTIN_IDS:
                primary = [m for m in owners if mod_id == (m.mod_ids[0] if m.mod_ids else None)]
                if len(primary) > 1:
                    issues.append(CompatIssue("error", primary[0].title, t(
                        "Мод установлен несколько раз: {files}", files=", ".join(m.file_name for m in primary))))
        return issues
