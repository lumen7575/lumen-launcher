"""Java Manager: поиск установленных Java, проверка совместимости, загрузка рантаймов Mojang."""
from __future__ import annotations

import json
import logging
import os
import platform
import re
import shutil
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from ..core.errors import JavaError
from ..core.http import HttpClient
from ..core.paths import AppPaths
from ..core.safety import safe_join
from ..core.tasks import OperationContext
from ..core.utils import CREATE_NO_WINDOW, atomic_write_text
from ..db.database import Database
from ..downloads import FileSpec
from ..i18n import t

log = logging.getLogger(__name__)

RUNTIME_INDEX_URL = ("https://launchermeta.mojang.com/v1/products/java-runtime/"
                     "2ec0cc96c44e5a76b9c8b7c39df7210883d12871/all.json")

COMPONENT_MAJOR = {
    "jre-legacy": 8,
    "java-runtime-alpha": 16,
    "java-runtime-beta": 17,
    "java-runtime-gamma": 17,
    "java-runtime-gamma-snapshot": 17,
    "java-runtime-delta": 21,
    "java-runtime-epsilon": 25,
}
MAJOR_COMPONENT = {8: "jre-legacy", 16: "java-runtime-alpha", 17: "java-runtime-gamma",
                   21: "java-runtime-delta", 25: "java-runtime-epsilon"}
RUNTIME_MARKER = ".lumen-runtime"

_runtime_locks: dict[str, threading.Lock] = {}
_runtime_guard = threading.Lock()


def parse_major(version: str) -> int:
    """'1.8.0_401' → 8, '17.0.9' → 17, '21' → 21, '25-ea' → 25."""
    match = re.match(r"(\d+)(?:\.(\d+))?", version or "")
    if not match:
        return 0
    first = int(match.group(1))
    if first == 1 and match.group(2):
        return int(match.group(2))
    return first


@dataclass
class JavaInstall:
    path: str
    version: str
    major: int
    vendor: str
    arch: str
    home: str
    source: str = "system"

    @property
    def javaw(self) -> str:
        """Java без окна консоли: javaw.exe в Windows, на других системах — сам java."""
        p = Path(self.path)
        if os.name != "nt":
            return str(p)
        candidate = p.with_name("javaw.exe")
        return str(candidate) if candidate.exists() else str(p)

    @property
    def is_64bit(self) -> bool:
        return self.arch in ("64", "amd64", "x86_64", "aarch64", "arm64")

    def label(self) -> str:
        bits = "64-bit" if self.is_64bit else "32-bit"
        return f"Java {self.version} · {self.vendor or '—'} · {bits}"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "JavaInstall":
        return cls(**{k: data[k] for k in ("path", "version", "major", "vendor", "arch", "home", "source")
                      if k in data})


JAVA_EXE = "java.exe" if os.name == "nt" else "java"


def java_file_filter() -> str:
    """Фильтр для диалога выбора файла Java."""
    return "Java (java.exe javaw.exe)" if os.name == "nt" else "Java (java)"


def platform_key() -> str:
    """Имя платформы в каталоге Java-рантаймов Mojang."""
    machine = platform.machine().lower()
    if os.name == "nt":
        if machine in ("arm64", "aarch64"):
            return "windows-arm64"
        return "windows-x64" if platform.architecture()[0] == "64bit" else "windows-x86"
    if sys.platform == "darwin":
        return "mac-os-arm64" if machine in ("arm64", "aarch64") else "mac-os"
    if machine in ("arm64", "aarch64"):
        return "linux-arm64"
    return "linux" if platform.architecture()[0] == "64bit" else "linux-i386"


def runtime_platforms() -> list[str]:
    """Платформы рантаймов по порядку предпочтения.

    На Mac с Apple Silicon у Mojang нет Java 8 под arm64: старые версии (LWJGL 2) запускаются на x86-64 Java
    через Rosetta 2 — так же делает официальный лаунчер.
    """
    key = platform_key()
    return [key, "mac-os"] if key == "mac-os-arm64" else [key]


def apply_runtime_permissions(base: Path, executables: list[Path], links: list[tuple[Path, str]]) -> None:
    """macOS/Linux: права на запуск и символические ссылки из манифеста рантайма Mojang."""
    for exe in executables:
        try:
            exe.chmod(exe.stat().st_mode | 0o755)
        except OSError as exc:
            log.warning("Не удалось сделать исполняемым %s: %s", exe, exc)
    root = base.resolve()
    for link, target in links:
        resolved = (link.parent / target).resolve()
        if root not in resolved.parents and resolved != root:
            log.warning("Ссылка рантайма указывает за его пределы и пропущена: %s -> %s", link, target)
            continue
        try:
            if link.is_symlink() or link.exists():
                link.unlink()
            link.parent.mkdir(parents=True, exist_ok=True)
            link.symlink_to(target)
        except OSError as exc:
            log.warning("Не удалось создать ссылку %s -> %s: %s", link, target, exc)


def java_in_home(home: Path) -> Path | None:
    """bin/java внутри JAVA_HOME, в том числе внутри jre.bundle/Contents/Home (рантаймы Mojang для macOS)."""
    for exe in (home / "bin" / JAVA_EXE, home / "Contents" / "Home" / "bin" / JAVA_EXE,
                home / "jre.bundle" / "Contents" / "Home" / "bin" / JAVA_EXE):
        if exe.is_file():
            return exe
    return None


class JavaManager:
    def __init__(self, paths: AppPaths, http: HttpClient, db: Database) -> None:
        self.paths = paths
        self.http = http
        self.db = db
        self._lock = threading.Lock()
        self._detected: list[JavaInstall] | None = None

    # ------------------------------------------------------------------ probe
    def probe(self, exe: str | Path) -> JavaInstall | None:
        exe = Path(exe)
        if exe.name.lower() == "javaw.exe" and exe.with_name("java.exe").exists():
            exe = exe.with_name("java.exe")
        try:
            mtime = exe.stat().st_mtime
        except OSError:
            return None
        cached = self.db.query_one("SELECT mtime, info FROM java_cache WHERE path=?", (str(exe),))
        if cached and abs(cached["mtime"] - mtime) < 1e-3:
            try:
                return JavaInstall.from_dict(json.loads(cached["info"]))
            except (ValueError, TypeError):
                pass
        try:
            proc = subprocess.run([str(exe), "-XshowSettings:properties", "-version"], capture_output=True,
                                  timeout=20, creationflags=CREATE_NO_WINDOW, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError) as exc:
            log.info("Java %s не запускается: %s", exe, exc)
            return None
        text = (proc.stderr or b"").decode("utf-8", errors="replace") + (proc.stdout or b"").decode(
            "utf-8", errors="replace")
        props: dict[str, str] = {}
        for line in text.splitlines():
            if " = " in line:
                key, _, value = line.strip().partition(" = ")
                props.setdefault(key.strip(), value.strip())
        version = props.get("java.version") or props.get("java.runtime.version", "")
        if not version:
            match = re.search(r'version "([^"]+)"', text)
            version = match.group(1) if match else ""
        if not version:
            return None
        arch = props.get("sun.arch.data.model") or ("64" if "64" in props.get("os.arch", "") else "32")
        info = JavaInstall(
            path=str(exe), version=version, major=parse_major(version),
            vendor=props.get("java.vendor", "") or props.get("java.vm.vendor", ""),
            arch=arch, home=props.get("java.home", str(exe.parent.parent)),
            source="runtime" if self._is_own_runtime(exe) else "system",
        )
        self.db.execute("INSERT INTO java_cache(path, mtime, info) VALUES(?,?,?) ON CONFLICT(path) "
                        "DO UPDATE SET mtime=excluded.mtime, info=excluded.info",
                        (str(exe), mtime, json.dumps(info.to_dict())))
        return info

    def _is_own_runtime(self, exe: Path) -> bool:
        try:
            exe.resolve().relative_to(self.paths.runtime.resolve())
            return True
        except (ValueError, OSError):
            return False

    # ------------------------------------------------------------------ detect
    def _candidates(self) -> set[Path]:
        found: set[Path] = set()

        def add_home(home: str | Path | None) -> None:
            if not home:
                return
            exe = java_in_home(Path(home))
            if exe is not None:
                found.add(exe)

        add_home(os.environ.get("JAVA_HOME"))
        for entry in os.environ.get("PATH", "").split(os.pathsep):
            exe = Path(entry.strip('"')) / JAVA_EXE
            if entry and exe.is_file():
                found.add(exe)
        which = shutil.which("java")
        if which:
            found.add(Path(which))

        if os.name == "nt":
            import winreg

            keys = [
                r"SOFTWARE\JavaSoft\Java Runtime Environment", r"SOFTWARE\JavaSoft\Java Development Kit",
                r"SOFTWARE\JavaSoft\JRE", r"SOFTWARE\JavaSoft\JDK",
                r"SOFTWARE\Eclipse Adoptium\JRE", r"SOFTWARE\Eclipse Adoptium\JDK",
                r"SOFTWARE\Eclipse Foundation\JDK", r"SOFTWARE\AdoptOpenJDK\JRE", r"SOFTWARE\AdoptOpenJDK\JDK",
                r"SOFTWARE\Azul Systems\Zulu", r"SOFTWARE\Microsoft\JDK", r"SOFTWARE\BellSoft\Liberica",
                r"SOFTWARE\Amazon Corretto",
            ]
            value_names = ("JavaHome", "InstallationPath", "Path")
            for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
                for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
                    for key in keys:
                        try:
                            root = winreg.OpenKey(hive, key, 0, winreg.KEY_READ | view)
                        except OSError:
                            continue
                        with root:
                            self._walk_registry(winreg, root, value_names, add_home, depth=0)

            program_dirs = {os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)"),
                            os.environ.get("ProgramW6432"), os.environ.get("LOCALAPPDATA") and
                            str(Path(os.environ["LOCALAPPDATA"]) / "Programs")}
            vendors = ("Java", "Eclipse Adoptium", "Eclipse Foundation", "AdoptOpenJDK", "Zulu", "Microsoft",
                       "BellSoft", "Amazon Corretto", "Semeru", "OpenJDK", "Liberica", "GraalVM", "Temurin")
            for base in filter(None, program_dirs):
                for vendor in vendors:
                    vdir = Path(base) / vendor
                    if vdir.is_dir():
                        for child in vdir.iterdir():
                            add_home(child)
                            if child.is_dir():
                                for sub in child.iterdir():  # Zulu: Zulu\zulu-17\...
                                    add_home(sub)
            # рантаймы официального лаунчера Minecraft и .minecraft
            local = os.environ.get("LOCALAPPDATA", "")
            appdata = os.environ.get("APPDATA", "")
            runtime_roots = [
                Path(local) / "Packages" / "Microsoft.4297127D64EC6_8wekyb3d8bbwe" / "LocalCache" / "Local" / "runtime",
                Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Minecraft Launcher" / "runtime",
                Path(appdata) / ".minecraft" / "runtime",
            ]
            for root_dir in runtime_roots:
                if root_dir.is_dir():
                    for exe in root_dir.glob("*/*/*/bin/java.exe"):
                        found.add(exe)
        elif sys.platform == "darwin":
            home = Path.home()
            for base in (Path("/Library/Java/JavaVirtualMachines"), home / "Library" / "Java" / "JavaVirtualMachines"):
                if base.is_dir():
                    for child in base.iterdir():  # <имя>.jdk/Contents/Home
                        add_home(child)
            for base in (Path("/opt/homebrew/opt"), Path("/usr/local/opt")):  # Homebrew: openjdk, openjdk@17…
                if base.is_dir():
                    for child in base.glob("openjdk*"):
                        add_home(child / "libexec" / "openjdk.jdk")
                        add_home(child)
            for child in (home / ".sdkman" / "candidates" / "java").glob("*"):
                add_home(child)
            official = home / "Library" / "Application Support" / "minecraft" / "runtime"
            if official.is_dir():
                for exe in official.glob("*/*/*/jre.bundle/Contents/Home/bin/java"):
                    found.add(exe)
        else:
            home = Path.home()
            for base in (Path("/usr/lib/jvm"), Path("/usr/java"), Path("/opt/java"), Path("/opt/jdk"),
                         home / ".sdkman" / "candidates" / "java", home / ".jdks"):
                if base.is_dir():
                    for child in base.iterdir():
                        add_home(child)
            for official in (home / ".minecraft" / "runtime",):
                if official.is_dir():
                    for exe in official.glob("*/*/*/bin/java"):
                        found.add(exe)
        # собственные рантаймы (на macOS — внутри jre.bundle)
        if self.paths.runtime.is_dir():
            for pattern in (f"*/*/*/bin/{JAVA_EXE}", "*/*/*/jre.bundle/Contents/Home/bin/java"):
                for exe in self.paths.runtime.glob(pattern):
                    found.add(exe)
        return found

    @staticmethod
    def _walk_registry(winreg: Any, key: Any, value_names: tuple[str, ...], add_home: Any, depth: int) -> None:
        for name in value_names:
            try:
                value, _ = winreg.QueryValueEx(key, name)
                add_home(value)
            except OSError:
                pass
        if depth > 4:
            return
        index = 0
        while True:
            try:
                sub_name = winreg.EnumKey(key, index)
            except OSError:
                break
            index += 1
            try:
                with winreg.OpenKey(key, sub_name) as sub:
                    JavaManager._walk_registry(winreg, sub, value_names, add_home, depth + 1)
            except OSError:
                continue

    def detect(self, refresh: bool = False) -> list[JavaInstall]:
        with self._lock:
            if self._detected is not None and not refresh:
                return list(self._detected)
        candidates = sorted(self._candidates(), key=str)
        with ThreadPoolExecutor(max_workers=6) as pool:
            probed = list(pool.map(self.probe, candidates))
        unique: dict[str, JavaInstall] = {}
        for info in probed:
            if info is None:
                continue
            key = os.path.normcase(os.path.abspath(info.home))
            existing = unique.get(key)
            # предпочитаем путь внутри самой Java, а не ярлык из javapath
            if existing is None or "javapath" in existing.path.lower():
                unique[key] = info
        result = sorted(unique.values(), key=lambda j: (-j.major, j.vendor, j.path))
        with self._lock:
            self._detected = result
        return list(result)

    # ------------------------------------------------------------------ требования
    @staticmethod
    def required_major(merged: dict[str, Any]) -> int:
        return int(merged.get("javaVersion", {}).get("majorVersion", 8) or 8)

    @staticmethod
    def component_for(merged: dict[str, Any]) -> str:
        component = merged.get("javaVersion", {}).get("component")
        if component:
            return component
        return MAJOR_COMPONENT.get(JavaManager.required_major(merged), "jre-legacy")

    @staticmethod
    def compatibility(java: JavaInstall, required: int) -> tuple[bool, str | None]:
        """(можно запускать, предупреждение)."""
        if java.major < required:
            return False, t("Нужна Java {req} или новее, а выбрана Java {got}", req=required, got=java.major)
        if required <= 8 and java.major > 8:
            return True, t("Эта версия рассчитана на Java 8; на Java {got} старые моды и Forge могут не работать",
                           got=java.major)
        if not java.is_64bit:
            return True, t("32-битная Java не может использовать больше ~1,5 ГБ памяти")
        return True, None

    # ------------------------------------------------------------------ рантаймы Mojang
    def runtime_base(self, component: str, platform_name: str | None = None) -> Path:
        return self.paths.runtime / component / (platform_name or platform_key()) / component

    def runtime_java(self, component: str) -> Path | None:
        for platform_name in runtime_platforms():
            exe = java_in_home(self.runtime_base(component, platform_name))
            if exe is not None and (self.paths.runtime / component / platform_name / RUNTIME_MARKER).exists():
                return exe
        return None

    def runtime_index(self) -> dict[str, Any]:
        return self.http.get_json(RUNTIME_INDEX_URL, cache_ttl=3600)

    def _runtime_entry(self, component: str) -> tuple[str, dict[str, Any]] | None:
        """(платформа, запись рантайма) — первая платформа, для которой у Mojang есть этот компонент."""
        index = self.runtime_index()
        for platform_name in runtime_platforms():
            entries = index.get(platform_name, {}).get(component) or []
            if entries:
                return platform_name, entries[0]
        return None

    def available_runtimes(self) -> dict[str, str]:
        result = {}
        for component in COMPONENT_MAJOR:
            found = self._runtime_entry(component)
            if found is not None:
                result[component] = found[1].get("version", {}).get("name", "")
        return result

    def installed_runtimes(self) -> list[JavaInstall]:
        result = []
        for component in COMPONENT_MAJOR:
            exe = self.runtime_java(component)
            if exe:
                info = self.probe(exe)
                if info:
                    info.source = "runtime"
                    result.append(info)
        return result

    def install_runtime(self, component: str, ctx: OperationContext) -> Path:
        with _runtime_guard:
            lock = _runtime_locks.setdefault(component, threading.Lock())
        with lock:
            existing = self.runtime_java(component)
            found = self._runtime_entry(component)
            if found is None:
                if existing:
                    return existing
                raise JavaError(t("Java-рантайм {name} недоступен для этой системы", name=component))
            platform_name, entry = found
            version_name = entry.get("version", {}).get("name", "")
            marker = self.paths.runtime / component / platform_name / RUNTIME_MARKER
            if existing and marker.exists() and marker.read_text(encoding="utf-8").strip() == version_name:
                return existing
            ctx.set_status(t("Загрузка Java {major} ({name})…", major=COMPONENT_MAJOR.get(component, "?"),
                             name=version_name))
            manifest = self.http.get_json(entry["manifest"]["url"])
            base = self.runtime_base(component, platform_name)
            files: list[FileSpec] = []
            executables: list[Path] = []
            links: list[tuple[Path, str]] = []
            for rel, item in manifest.get("files", {}).items():
                dest = safe_join(base, rel)
                kind = item.get("type")
                if kind == "directory":
                    dest.mkdir(parents=True, exist_ok=True)
                elif kind == "file":
                    raw = item["downloads"]["raw"]
                    files.append(FileSpec(raw["url"], dest, sha1=raw.get("sha1"), size=raw.get("size"),
                                          label=Path(rel).name))
                    if item.get("executable"):
                        executables.append(dest)
                elif kind == "link" and item.get("target"):
                    links.append((dest, str(item["target"])))
            ctx.download(files, t("Java {major}", major=COMPONENT_MAJOR.get(component, component)))
            if os.name != "nt":
                apply_runtime_permissions(base, executables, links)
            atomic_write_text(self.paths.runtime / component / platform_name / ".version", version_name)
            atomic_write_text(marker, version_name)
            exe = self.runtime_java(component)
            if exe is None:
                raise JavaError(t("После установки рантайма Java не найден исполняемый файл"))
            with self._lock:
                self._detected = None
            return exe

    # ------------------------------------------------------------------ выбор Java для запуска
    def resolve(self, merged: dict[str, Any], preferred: str | None, ctx: OperationContext) -> tuple[JavaInstall, str | None]:
        """Вернуть Java для версии и предупреждение (если есть).

        preferred — путь, выбранный пользователем (в профиле или глобально); пусто — авто.
        """
        required = self.required_major(merged)
        if preferred:
            info = self.probe(preferred)
            if info is None:
                raise JavaError(t("Выбранная Java не найдена или не запускается: {path}", path=preferred))
            ok, warning = self.compatibility(info, required)
            if not ok:
                raise JavaError(t("{problem}. Измените Java в настройках сборки или выберите «Автоматически».",
                                  problem=warning))
            return info, warning
        component = self.component_for(merged)
        try:
            exe = self.install_runtime(component, ctx)
            info = self.probe(exe)
            if info is not None:
                return info, None
        except JavaError:
            log.warning("Рантайм %s недоступен, ищу установленную Java", component)
        candidates = [j for j in self.detect() if self.compatibility(j, required)[0]]
        if required <= 8:
            exact = [j for j in candidates if j.major == 8]
            candidates = exact or candidates
        if not candidates:
            raise JavaError(t("Не найдена подходящая Java {req}. Установите её в разделе «Настройки → Java».",
                              req=required))
        best = sorted(candidates, key=lambda j: (j.major != required, -j.major))[0]
        return best, self.compatibility(best, required)[1]
