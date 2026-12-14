"""Кроссплатформенные части: папки данных, шифрование без DPAPI, Java, обновления на разных системах."""
from pathlib import Path

import pytest

from lumen.auth import secure_store
from lumen.core.errors import AuthError


def test_user_data_root_per_platform(monkeypatch, tmp_path):
    from lumen.core.paths import user_data_root

    monkeypatch.setenv("APPDATA", str(tmp_path / "roaming"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    assert user_data_root("win32") == tmp_path / "roaming" / "LumenLauncher"
    assert user_data_root("darwin") == Path.home() / "Library" / "Application Support" / "LumenLauncher"
    assert user_data_root("linux") == tmp_path / "xdg" / "LumenLauncher"
    monkeypatch.delenv("XDG_DATA_HOME")
    assert user_data_root("linux") == Path.home() / ".local" / "share" / "LumenLauncher"


def test_sealed_secrets_roundtrip_and_tamper():
    key = b"k" * 32
    blob = secure_store.seal(key, "секретный токен".encode())
    assert "секрет".encode() not in blob
    assert secure_store.open_sealed(key, blob).decode() == "секретный токен"
    assert secure_store.seal(key, b"same") != secure_store.seal(key, b"same")  # случайный nonce
    broken = bytearray(blob)
    broken[-1] ^= 1
    with pytest.raises(AuthError):
        secure_store.open_sealed(key, bytes(broken))
    with pytest.raises(AuthError):
        secure_store.open_sealed(b"x" * 32, blob)


def test_key_file_fallback_without_keyring(monkeypatch, tmp_path):
    """macOS/Linux без связки ключей: ключ в файле с правами владельца, данные шифруются им."""
    monkeypatch.setattr(secure_store, "_keyring_get", lambda: None)
    secure_store.configure(tmp_path)
    try:
        data = secure_store._PREFIX_KEY + secure_store.seal(secure_store._master_key(), b'{"token": "abc"}')
        assert (tmp_path / "secrets.key").is_file()
        secure_store.configure(tmp_path / "other")  # сброс кэша ключа
        secure_store.configure(tmp_path)
        assert secure_store.unprotect(data) == b'{"token": "abc"}'  # ключ перечитан из файла
    finally:
        secure_store.configure(Path.home() / ".lumenlauncher-tests-unused")


def test_java_helpers(tmp_path, monkeypatch):
    from lumen.java import manager

    home = tmp_path / "jdk"
    (home / "Contents" / "Home" / "bin").mkdir(parents=True)
    exe = home / "Contents" / "Home" / "bin" / manager.JAVA_EXE
    exe.write_text("", encoding="utf-8")
    assert manager.java_in_home(home) == exe  # macOS: <jdk>/Contents/Home/bin/java
    monkeypatch.setattr(manager, "platform_key", lambda: "mac-os-arm64")
    assert manager.runtime_platforms() == ["mac-os-arm64", "mac-os"]  # Java 8 через Rosetta
    monkeypatch.setattr(manager, "platform_key", lambda: "linux")
    assert manager.runtime_platforms() == ["linux"]


@pytest.mark.skipif(not hasattr(Path, "symlink_to"), reason="нет символических ссылок")
def test_runtime_permissions_and_links(tmp_path):
    import os
    import sys

    from lumen.java.manager import apply_runtime_permissions

    if sys.platform.startswith("win"):
        pytest.skip("права и ссылки рантайма применяются только на macOS/Linux")
    base = tmp_path / "rt"
    (base / "bin").mkdir(parents=True)
    java = base / "bin" / "java"
    java.write_text("#!/bin/sh\n", encoding="utf-8")
    java.chmod(0o644)
    apply_runtime_permissions(base, [java], [(base / "link", "bin/java"), (base / "evil", "../../outside")])
    assert os.access(java, os.X_OK)
    assert (base / "link").is_symlink()
    assert not (base / "evil").exists()  # ссылка за пределы рантайма не создаётся


class _Http:
    def __init__(self, data):
        self.data = data

    def get_json(self, url, **_kw):
        return self.data


def _updater(data):
    from lumen.updater.updater import Updater

    class S:
        def get(self, key, default=None):
            return "https://example.org/latest.json" if key == "update_manifest_url" else default

    return Updater(_Http(data), None, S())


MANIFEST = {"version": "99.0.0", "url": "https://example.org/LumenLauncher-99.0.0-windows.zip",
            "sha256": "a" * 64, "notes": "new",
            "downloads": {"windows": "https://example.org/Setup.exe", "macos": "https://example.org/app.dmg",
                          "linux": "https://example.org/app.deb"}}


def test_update_check_per_platform(monkeypatch, tmp_path):
    from lumen.updater import updater as mod

    f = {"sha256": "b" * 64, "size": 10}
    manifest = dict(MANIFEST, files={"windows-setup": dict(f, url="https://example.org/Setup.exe"),
                                     "macos-arm64": dict(f, url="https://example.org/arm.dmg"),
                                     "linux-tar": dict(f, url="https://example.org/app.tar.gz")})
    monkeypatch.setattr(mod, "is_frozen", lambda: True)
    monkeypatch.setattr(mod, "legacy_build", lambda: False)
    monkeypatch.setattr(mod, "app_dir", lambda: tmp_path)

    monkeypatch.setattr(mod, "platform_name", lambda: "macos")
    monkeypatch.setattr(mod, "machine", lambda: "arm64")
    info = _updater(manifest).check()
    assert info.mode == "file" and info.file.name == "arm.dmg" and not info.in_app

    monkeypatch.setattr(mod, "platform_name", lambda: "windows")
    info = _updater(MANIFEST).check()  # старый манифест: только zip → портативное обновление
    assert info.mode == "zip" and info.url.endswith("windows.zip") and info.in_app
    (tmp_path / "unins000.exe").write_bytes(b"")
    info = _updater(manifest).check()  # копия из установщика → новый Setup.exe
    assert info.mode == "setup" and info.file.name == "Setup.exe"

    monkeypatch.setattr(mod, "platform_name", lambda: "linux")
    assert _updater(manifest).check().file.name == "app.tar.gz"
    old_style = {k: v for k, v in MANIFEST.items() if k != "downloads"}
    import pytest
    with pytest.raises(Exception):
        _updater(old_style).check()  # для Linux нет ни файла, ни страницы

    monkeypatch.setattr(mod, "is_frozen", lambda: False)  # из исходников файлы проекта не подменяются
    monkeypatch.setattr(mod, "platform_name", lambda: "windows")
    assert _updater(manifest).check().mode == "page"


# ---------------------------------------------------------------- Minecraft до 1.6
def test_fml_libraries_only_for_old_forge():
    from lumen.versions.installer import fml_libraries

    forge = {"id": "1.5.2-forge-7.8.1.738", "libraries": [{"name": "net.minecraftforge:minecraftforge:7.8.1.738"}]}
    assert [n for n, _s, _z in fml_libraries(forge)] == ["deobfuscation_data_1.5.2.zip"]
    assert fml_libraries({"id": "1.5.2", "libraries": [{"name": "net.minecraft:launchwrapper:1.5"}]}) == []
    newer = {"id": "1.6.4-forge", "libraries": [{"name": "net.minecraftforge:minecraftforge:9.11.1.1345"}]}
    assert fml_libraries(newer) == []


def test_fml_library_downloaded_from_mirrors_and_copied(tmp_path):
    from lumen.core.paths import AppPaths
    from lumen.versions.installer import FMLLIBS_MIRRORS, VersionInstaller

    paths = AppPaths(tmp_path)
    inst = VersionInstaller.__new__(VersionInstaller)
    inst.paths = paths
    merged = {"id": "1.5.2-forge-7.8.1.738", "libraries": [{"name": "net.minecraftforge:minecraftforge:7.8.1.738",
                                                            "url": "https://maven.minecraftforge.net/"}]}
    spec = next(s for s in inst.collect_files(merged) if s.name == "deobfuscation_data_1.5.2.zip")
    assert spec.urls == [m + "deobfuscation_data_1.5.2.zip" for m in FMLLIBS_MIRRORS]
    assert spec.sha1 == "446e55cd986582c70fcf12cb27bc00114c5adfd9"
    spec.dest.parent.mkdir(parents=True)
    spec.dest.write_bytes(b"x" * 201404)
    game = tmp_path / "game"
    inst.prepare_legacy_resources(merged, game)
    assert (game / "lib" / "deobfuscation_data_1.5.2.zip").stat().st_size == 201404


def test_legacy_home_points_old_versions_to_profile_folder(tmp_path):
    from lumen.launch.legacy_home import needs_legacy_home, prepare_legacy_home

    assert needs_legacy_home({"assets": "pre-1.6"})
    assert not needs_legacy_home({"assets": "legacy"}) and not needs_legacy_home({"assets": "17"})
    game = tmp_path / "instances" / "Old 1.2.5"
    game.mkdir(parents=True)
    homes = tmp_path / "legacy-home"
    env, args = prepare_legacy_home(homes, game, platform="win32")
    home = Path(env["APPDATA"])
    assert home.parent == homes and args == []
    (home / ".minecraft" / "options.txt").write_text("music:0", encoding="utf-8")  # игра пишет «в .minecraft»…
    assert (game / "options.txt").read_text(encoding="utf-8") == "music:0"  # …а файл оказывается в папке сборки
    assert prepare_legacy_home(homes, game, platform="win32")[0] == env  # повторный запуск — та же ссылка

    other = tmp_path / "instances" / "Other"
    other.mkdir()
    env2, _ = prepare_legacy_home(homes, other, platform="win32")
    assert env2 != env and (Path(env2["APPDATA"]) / ".minecraft").resolve() == other.resolve()
    import shutil

    shutil.rmtree(other)  # сборку удалили — при следующем запуске её ссылка убирается
    prepare_legacy_home(homes, game, platform="win32")
    assert not Path(env2["APPDATA"]).exists() and (game / "options.txt").is_file()
    shutil.rmtree(homes)  # удаление ссылок не трогает папки сборок
    assert (game / "options.txt").is_file()


def test_legacy_home_unix_uses_user_home(tmp_path):
    from lumen.launch.legacy_home import prepare_legacy_home

    game = tmp_path / "g"
    game.mkdir()
    env, args = prepare_legacy_home(tmp_path / "h", game, platform="darwin")
    assert env == {} and args[0].startswith("-Duser.home=")
    home = Path(args[0].split("=", 1)[1])
    assert (home / "Library" / "Application Support" / "minecraft").resolve() == game.resolve()
