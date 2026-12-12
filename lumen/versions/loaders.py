"""Загрузчики модов: Fabric, Quilt, Forge, NeoForge.

* Fabric и Quilt — json профиля берётся из официальных meta-API, библиотеки качает наш менеджер загрузок.
* Forge (1.13+) и NeoForge — запускается официальный установщик в режиме без интерфейса
  (``--installClient`` / ``--install-client``); его SHA-1 проверяется по maven.
* Старый Forge (до 1.13, формат versionInfo) — через minecraft-launcher-lib.
"""
from __future__ import annotations

import json
import logging
import re
import shutil
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..core.errors import LauncherError, NetworkError, VersionError
from ..core.http import HttpClient
from ..core.paths import AppPaths
from ..core.tasks import OperationContext
from ..core.utils import atomic_write_bytes, atomic_write_json
from ..downloads import FileSpec
from ..i18n import t
from ..java.manager import JavaManager
from .installer import VersionInstaller, maven_path, version_lock

log = logging.getLogger(__name__)

FABRIC_META = "https://meta.fabricmc.net/v2"
QUILT_META = "https://meta.quiltmc.org/v3"
FORGE_MAVEN = "https://maven.minecraftforge.net/net/minecraftforge/forge"
FORGE_VERSIONS = "https://files.minecraftforge.net/net/minecraftforge/forge/maven-metadata.json"
FORGE_PROMOS = "https://files.minecraftforge.net/net/minecraftforge/forge/promotions_slim.json"
NEOFORGE_MAVEN = "https://maven.neoforged.net/releases/net/neoforged/neoforge"
NEOFORGE_VERSIONS = "https://maven.neoforged.net/api/maven/versions/releases/net/neoforged/neoforge"

_TTL = 1800

# До Minecraft 1.5.2 Forge не имел установщика: его вручную вшивали в jar игры. Такие версии не предлагаются,
# чтобы в списке не было вариантов, которые нельзя установить.
FORGE_FIRST_INSTALLER = (1, 5, 2)


def mc_version_key(version: str) -> tuple[int, ...]:
    """Числовой ключ версии Minecraft: 1.7.10_pre4 → (1, 7, 10), 26.3 → (26, 3)."""
    base = re.split(r"[_\- ]", version, maxsplit=1)[0]
    return tuple(int(x) for x in re.findall(r"\d+", base)[:3]) or (0,)


def forge_has_installer(mc_version: str) -> bool:
    return mc_version_key(mc_version) >= FORGE_FIRST_INSTALLER


def strip_jar_signatures(jar: Path) -> bool:
    """Убрать подписи Mojang из jar игры (META-INF/*.SF, *.DSA, *.RSA и манифест с хэшами).

    Forge до 1.6 кладёт свои классы в те же пакеты, что и игра; при подписанном jar Java отказывается их
    загружать («signer information does not match»). Старые лаунчеры при установке Forge тоже удаляли META-INF.
    """
    with zipfile.ZipFile(jar) as zf:
        drop = {n for n in zf.namelist() if n.upper().startswith("META-INF/")
                and n.upper().endswith((".SF", ".DSA", ".RSA", ".EC", "/MANIFEST.MF"))}
        if not any(n.upper().endswith((".SF", ".DSA", ".RSA", ".EC")) for n in drop):
            return False
        tmp = jar.with_name(jar.name + ".tmp")
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as out:
            for info in zf.infolist():
                if info.filename not in drop:
                    out.writestr(info, zf.read(info.filename))
    tmp.replace(jar)
    return True


@dataclass
class LoaderVersion:
    version: str
    stable: bool = True
    recommended: bool = False


def neoforge_mc_version(neo_version: str) -> str | None:
    """Версия Minecraft по версии NeoForge.

    20.4.237 → 1.20.4, 21.0.10 → 1.21, 21.1.77 → 1.21.1 (старая схема);
    26.3.0.119 → 26.3, 26.1.2.5 → 26.1.2 (новая схема Minecraft с 2026 года).
    """
    if neo_version.startswith("0."):
        return None  # первоапрельские снапшоты
    parts = re.match(r"^(\d+)\.(\d+)\.(\d+)", neo_version)
    if not parts:
        return None
    major, minor, patch = (int(x) for x in parts.groups())
    if major >= 25:
        return f"{major}.{minor}" if patch == 0 else f"{major}.{minor}.{patch}"
    return f"1.{major}" if minor == 0 else f"1.{major}.{minor}"


class LoaderService:
    def __init__(self, paths: AppPaths, http: HttpClient, installer: VersionInstaller, java: JavaManager) -> None:
        self.paths = paths
        self.http = http
        self.installer = installer
        self.java = java

    # ------------------------------------------------------------------ списки версий
    def supported_mc_versions(self, loader: str) -> set[str]:
        if loader == "fabric":
            return {v["version"] for v in self.http.get_json(f"{FABRIC_META}/versions/game", cache_ttl=_TTL)}
        if loader == "quilt":
            return {v["version"] for v in self.http.get_json(f"{QUILT_META}/versions/game", cache_ttl=_TTL)}
        if loader == "forge":
            return {mc for mc in self._forge_versions() if forge_has_installer(mc)}
        if loader == "neoforge":
            return {mc for mc in (neoforge_mc_version(v) for v in self._neoforge_versions()) if mc}
        return set()

    def _forge_versions(self) -> dict[str, list[str]]:
        return self.http.get_json(FORGE_VERSIONS, cache_ttl=_TTL)

    def _neoforge_versions(self) -> list[str]:
        return list(self.http.get_json(NEOFORGE_VERSIONS, cache_ttl=_TTL).get("versions", []))

    def loader_versions(self, loader: str, mc_version: str) -> list[LoaderVersion]:
        """Версии загрузчика для данной версии Minecraft, от новых к старым."""
        if loader in ("fabric", "quilt"):
            base = FABRIC_META if loader == "fabric" else QUILT_META
            try:
                data = self.http.get_json(f"{base}/versions/loader/{mc_version}", cache_ttl=_TTL)
            except NetworkError:
                raise
            result = []
            for entry in data:
                info = entry.get("loader", {})
                version = info.get("version")
                if not version:
                    continue
                stable = bool(info.get("stable", "beta" not in version and "pre" not in version))
                result.append(LoaderVersion(version, stable))
            if result:
                first_stable = next((v for v in result if v.stable), result[0])
                first_stable.recommended = True
            return result
        if loader == "forge":
            if not forge_has_installer(mc_version):
                return []
            full = self._forge_versions().get(mc_version, [])
            promos = self.http.get_json(FORGE_PROMOS, cache_ttl=_TTL).get("promos", {})
            recommended = promos.get(f"{mc_version}-recommended")
            latest = promos.get(f"{mc_version}-latest")
            result = []
            for item in reversed(full):  # maven-metadata: от старых к новым; "1.20.1-47.2.0" → "47.2.0"
                version = item[len(mc_version) + 1:] if item.startswith(mc_version + "-") else item
                result.append(LoaderVersion(version, True))
            pick = recommended or latest
            for v in result:
                if v.version == pick:
                    v.recommended = True
                    break
            else:
                if result:
                    result[0].recommended = True
            return result
        if loader == "neoforge":
            versions = [v for v in self._neoforge_versions() if neoforge_mc_version(v) == mc_version]
            result = [LoaderVersion(v, "beta" not in v and "alpha" not in v) for v in reversed(versions)]
            if result:
                next((v for v in result if v.stable), result[0]).recommended = True
            return result
        return []

    def recommended_version(self, loader: str, mc_version: str) -> str | None:
        versions = self.loader_versions(loader, mc_version)
        for v in versions:
            if v.recommended:
                return v.version
        return versions[0].version if versions else None

    @staticmethod
    def installed_id(loader: str, mc_version: str, loader_version: str) -> str:
        if loader == "fabric":
            return f"fabric-loader-{loader_version}-{mc_version}"
        if loader == "quilt":
            return f"quilt-loader-{loader_version}-{mc_version}"
        if loader == "forge":
            return f"{mc_version}-forge-{loader_version}"
        if loader == "neoforge":
            return f"neoforge-{loader_version}"
        return mc_version

    # ------------------------------------------------------------------ установка
    def ensure(self, loader: str, mc_version: str, loader_version: str | None,
               ctx: OperationContext) -> tuple[str, str | None]:
        """Гарантировать, что версия (и загрузчик) установлены и целы.

        Возвращает (id версии для запуска, версия загрузчика).
        """
        ctx.set_status(t("Проверка файлов игры…"))
        if loader == "vanilla":
            if not self.installer.is_installed(mc_version) or self.installer.verify(mc_version):
                self.installer.install(mc_version, ctx)
            return mc_version, None
        if not loader_version:
            ctx.set_status(t("Поиск подходящей версии {loader}…", loader=loader.capitalize()))
            loader_version = self.recommended_version(loader, mc_version)
            if not loader_version:
                raise VersionError(t("{loader} не поддерживает Minecraft {version}", loader=loader.capitalize(),
                                     version=mc_version))
        version_id = self.installed_id(loader, mc_version, loader_version)
        if self.installer.is_installed(version_id) and not self.installer.verify(version_id):
            return version_id, loader_version
        return self.install(loader, mc_version, loader_version, ctx), loader_version

    def install(self, loader: str, mc_version: str, loader_version: str, ctx: OperationContext) -> str:
        version_id = self.installed_id(loader, mc_version, loader_version)
        ctx.set_status(t("Установка Minecraft {version}…", version=mc_version))
        self.installer.install(mc_version, ctx)
        with version_lock("loader:" + version_id):
            if loader in ("fabric", "quilt"):
                self._install_fabric_like(loader, mc_version, loader_version, version_id, ctx)
            elif loader == "forge":
                self._install_forge(mc_version, loader_version, version_id, ctx)
            elif loader == "neoforge":
                self._install_neoforge(mc_version, loader_version, version_id, ctx)
            else:
                raise VersionError(t("Неизвестный загрузчик модов: {loader}", loader=loader))
            ctx.set_status(t("Проверка файлов {name}…", name=version_id))
            self.installer.install(version_id, ctx)
            problems = self.installer.verify(version_id)
            if problems:
                raise VersionError(t("Установка {name} не завершена, отсутствуют: {items}", name=version_id,
                                     items=", ".join(problems[:5])))
        return version_id

    def _install_fabric_like(self, loader: str, mc_version: str, loader_version: str, version_id: str,
                             ctx: OperationContext) -> None:
        base = FABRIC_META + "/versions/loader" if loader == "fabric" else QUILT_META + "/versions/loader"
        ctx.set_status(t("Получение профиля {loader} {version}…", loader=loader.capitalize(), version=loader_version))
        data = self.http.get_json(f"{base}/{mc_version}/{loader_version}/profile/json")
        if not isinstance(data, dict) or "mainClass" not in data:
            raise VersionError(t("Некорректный ответ сервера {loader}", loader=loader.capitalize()))
        data["id"] = version_id
        data["inheritsFrom"] = mc_version
        atomic_write_json(self.installer.json_path(version_id), data)

    # ---- Forge / NeoForge ----------------------------------------------------
    def _prepare_launcher_profiles(self) -> None:
        path = self.paths.minecraft / "launcher_profiles.json"
        if not path.exists():  # официальные установщики требуют этот файл
            atomic_write_json(path, {"profiles": {}, "selectedProfile": "", "settings": {}, "version": 3})

    def _download_installer(self, url: str, ctx: OperationContext, workdir: Path) -> Path:
        sha1 = None
        try:
            sha1 = self.http.get_text(url + ".sha1").strip().split()[0]
            if not re.fullmatch(r"[0-9a-fA-F]{40}", sha1):
                sha1 = None
        except LauncherError:
            log.warning("Нет контрольной суммы для %s", url)
        target = workdir / "installer.jar"
        ctx.download([FileSpec(url, target, sha1=sha1, label=Path(url).name)], t("Установщик загрузчика"))
        try:
            with zipfile.ZipFile(target) as zf:
                profile = json.loads(zf.read("install_profile.json"))
        except (zipfile.BadZipFile, KeyError, ValueError) as exc:
            raise VersionError(t("Файл установщика повреждён")) from exc
        (workdir / "install_profile.json").write_text(json.dumps(profile), encoding="utf-8")
        return target

    def _run_official_installer(self, installer_jar: Path, arg: str, mc_version: str, version_id: str,
                                ctx: OperationContext) -> None:
        self._prepare_launcher_profiles()
        java_info, _ = self.java.resolve(self.installer.merged_json(mc_version), None, ctx)
        ctx.set_status(t("Запуск установщика {name}…", name=version_id))

        def on_line(line: str) -> None:
            text = line.strip()
            if text and len(text) < 160:
                ctx.set_status(text)

        code, output = ctx.run_process([java_info.path, "-jar", str(installer_jar), arg, str(self.paths.minecraft)],
                                       cwd=str(installer_jar.parent), timeout=1800, on_line=on_line)
        if code != 0 or not self.installer.json_path(version_id).exists():
            tail = "\n".join(output.splitlines()[-40:])
            raise VersionError(t("Установщик {name} завершился с ошибкой (код {code})", name=version_id, code=code),
                               details=tail)

    def _install_forge(self, mc_version: str, forge_version: str, version_id: str, ctx: OperationContext) -> None:
        full = f"{mc_version}-{forge_version}"
        url = f"{FORGE_MAVEN}/{full}/forge-{full}-installer.jar"
        workdir = Path(tempfile.mkdtemp(prefix="forge-", dir=self.paths.temp))
        try:
            jar = self._download_installer(url, ctx, workdir)
            profile = json.loads((workdir / "install_profile.json").read_text(encoding="utf-8"))
            if "versionInfo" in profile:
                self._install_legacy_forge(mc_version, forge_version, version_id, ctx)
                self._extract_bundled_forge(jar, profile)
                self._inherit_legacy_assets(mc_version, version_id)
                game_jar = self.installer.version_dir(version_id) / f"{version_id}.jar"
                if mc_version_key(mc_version) < (1, 6) and game_jar.is_file() and strip_jar_signatures(game_jar):
                    log.info("Подписи Mojang удалены из %s (нужно для Forge %s)", game_jar.name, forge_version)
                return
            self._run_official_installer(jar, "--installClient", mc_version, version_id, ctx)
        finally:
            shutil.rmtree(workdir, ignore_errors=True)

    def _inherit_legacy_assets(self, mc_version: str, version_id: str) -> None:
        """Файл версии старого Forge не наследует ванильный и не знает про ресурсы (звуки, музыку) — добавляем."""
        path = self.installer.json_path(version_id)
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("assetIndex"):
            return
        vanilla = json.loads(self.installer.json_path(mc_version).read_text(encoding="utf-8"))
        for key in ("assetIndex", "assets"):
            if key in vanilla:
                data[key] = vanilla[key]
        atomic_write_json(path, data)

    def _extract_bundled_forge(self, installer_jar: Path, profile: dict[str, Any]) -> None:
        """Установщики Forge 1.5.2–1.6.x несут библиотеку Forge внутри себя — на maven её нет."""
        install = profile.get("install") or {}
        name, file_path = install.get("path"), install.get("filePath")
        if not name or not file_path:
            return
        target = self.paths.libraries / maven_path(name)
        if target.is_file():
            return
        try:
            with zipfile.ZipFile(installer_jar) as zf:
                data = zf.read(file_path)
        except (KeyError, zipfile.BadZipFile) as exc:
            raise VersionError(t("Файл установщика повреждён")) from exc
        target.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_bytes(target, data)
        log.info("Библиотека Forge извлечена из установщика: %s", target)

    def _install_legacy_forge(self, mc_version: str, forge_version: str, version_id: str,
                              ctx: OperationContext) -> None:
        """Forge до 1.13 — установка средствами minecraft-launcher-lib."""
        from minecraft_launcher_lib.mod_loader._forge import Forge

        java_info, _ = self.java.resolve(self.installer.merged_json(mc_version), None, ctx)
        ctx.set_status(t("Установка Forge {version}…", version=forge_version))

        def status(text: str) -> None:
            ctx.check_cancelled()
            if text:
                ctx.set_status(str(text)[:150])

        def progress(_value: Any) -> None:
            ctx.check_cancelled()

        callback = {"setStatus": status, "setProgress": progress, "setMax": lambda _v: None}
        Forge().install(mc_version, str(self.paths.minecraft), callback, java_info.path, forge_version)
        if not self.installer.json_path(version_id).exists():
            raise VersionError(t("Не удалось установить Forge {version}", version=forge_version))

    def _install_neoforge(self, mc_version: str, neo_version: str, version_id: str, ctx: OperationContext) -> None:
        url = f"{NEOFORGE_MAVEN}/{neo_version}/neoforge-{neo_version}-installer.jar"
        workdir = Path(tempfile.mkdtemp(prefix="neoforge-", dir=self.paths.temp))
        try:
            jar = self._download_installer(url, ctx, workdir)
            self._run_official_installer(jar, "--install-client", mc_version, version_id, ctx)
        finally:
            shutil.rmtree(workdir, ignore_errors=True)
