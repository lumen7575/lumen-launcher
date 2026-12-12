"""Тесты: перенос сборок, авторизация (на подставных ответах), версии/загрузчики, Java, обновления, запуск."""
from __future__ import annotations

import io
import json
import sys
import threading
import zipfile
from pathlib import Path

import pytest

from lumen.auth.microsoft import DeviceCode, MicrosoftAuth, MsaTokens, xsts_error_message
from lumen.auth.secure_store import decrypt_json, encrypt_json
from lumen.core.errors import AuthError, LauncherError, OperationCancelled, ProfileError, UnsafePathError
from lumen.core.paths import AppPaths
from lumen.core.tasks import TaskManager
from lumen.core.utils import split_args
from lumen.db.database import Database
from lumen.java.manager import JavaInstall, JavaManager, parse_major
from lumen.launch.launcher import GameLauncher
from lumen.mods.manager import ModManager
from lumen.profiles.manager import ProfileManager
from lumen.profiles.transfer import ProfileTransfer
from lumen.settings.settings import Settings
from lumen.updater.updater import parse_version
from lumen.versions.installer import VersionInstaller, maven_path
from lumen.versions.loaders import LoaderService, neoforge_mc_version


@pytest.fixture()
def env(tmp_path):
    paths = AppPaths(tmp_path)
    paths.ensure()
    db = Database(paths.db_file)
    settings = Settings(db)
    profiles = ProfileManager(db, paths, settings)
    mods = ModManager(db, paths, profiles, {})
    transfer = ProfileTransfer(profiles, mods, None)
    tasks = TaskManager()
    yield paths, db, settings, profiles, mods, transfer, tasks
    tasks.shutdown()
    db.close()


def run(tasks: TaskManager, fn):
    return tasks.submit("t", fn).wait(30)


# ---------------------------------------------------------------- профили и перенос
def test_profile_crud_copy_delete(env):
    paths, db, settings, profiles, mods, transfer, tasks = env
    p = profiles.create("Моя сборка", "1.21.1", "fabric", "0.16.0")
    assert profiles.game_dir(p).joinpath("mods").is_dir()
    p2 = profiles.create("Моя сборка", "1.21.1")  # то же имя — другая папка
    assert p2.folder != p.folder
    (profiles.game_dir(p) / "options.txt").write_text("fov:90", encoding="utf-8")
    (profiles.game_dir(p) / "logs").mkdir()
    (profiles.game_dir(p) / "logs" / "latest.log").write_text("x", encoding="utf-8")
    copy = profiles.copy(p.id, "Копия")
    assert (profiles.game_dir(copy) / "options.txt").read_text(encoding="utf-8") == "fov:90"
    assert not (profiles.game_dir(copy) / "logs").exists()
    profiles.rename(copy.id, "Новое имя")
    assert profiles.get(copy.id).name == "Новое имя"
    with pytest.raises(ProfileError):
        profiles.rename(copy.id, "   ")
    eff = profiles.effective(p)
    assert eff["memory_mb"] == settings.get("memory_mb")
    p.settings.memory_mb = 6144
    profiles.save(p)
    assert profiles.effective(profiles.get(p.id))["memory_mb"] == 6144
    profiles.delete(p2.id, delete_files=False)
    assert profiles.get(p2.id) is None


def test_export_import_zip_roundtrip(env, tmp_path):
    paths, db, settings, profiles, mods, transfer, tasks = env
    p = profiles.create("Экспорт", "1.20.1", "forge", "47.2.0")
    game = profiles.game_dir(p)
    (game / "config" / "a.toml").write_text("x=1", encoding="utf-8")
    (game / "saves" / "World" / "level.dat").parent.mkdir(parents=True)
    (game / "saves" / "World" / "level.dat").write_bytes(b"\x00\x01")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("META-INF/mods.toml", '[[mods]]\nmodId="jei"\nversion="1"\ndisplayName="JEI"\n')
    (game / "mods" / "jei.jar").write_bytes(buf.getvalue())
    mods.sync(p)
    dest = tmp_path / "out.zip"
    run(tasks, lambda c: transfer.export_zip(p, dest, c))
    info = transfer.inspect(dest)
    assert (info.kind, info.mc_version, info.loader, info.loader_version) == ("lumen", "1.20.1", "forge", "47.2.0")
    imported = run(tasks, lambda c: transfer.import_archive(dest, c, name="Импорт"))
    g2 = profiles.game_dir(imported)
    assert (g2 / "config" / "a.toml").read_text(encoding="utf-8") == "x=1"
    assert (g2 / "saves" / "World" / "level.dat").exists()
    assert [m.title for m in mods.installed(imported)] == ["JEI"]


def test_mrpack_import_rejects_untrusted_hosts_and_cleans_up(env, tmp_path):
    paths, db, settings, profiles, mods, transfer, tasks = env
    pack = tmp_path / "pack.mrpack"
    with zipfile.ZipFile(pack, "w") as zf:
        zf.writestr("modrinth.index.json", json.dumps({
            "formatVersion": 1, "game": "minecraft", "name": "Evil", "versionId": "1",
            "dependencies": {"minecraft": "1.21.1", "fabric-loader": "0.16.0"},
            "files": [{"path": "mods/x.jar", "hashes": {"sha1": "0" * 40}, "downloads": ["https://evil.example/x.jar"],
                       "fileSize": 1}]}))
    before = len(profiles.list())
    with pytest.raises(LauncherError):
        run(tasks, lambda c: transfer.import_archive(pack, c))
    assert len(profiles.list()) == before  # незавершённая сборка удалена

    pack2 = tmp_path / "slip.mrpack"
    with zipfile.ZipFile(pack2, "w") as zf:
        zf.writestr("modrinth.index.json", json.dumps({
            "formatVersion": 1, "game": "minecraft", "name": "Slip", "versionId": "1",
            "dependencies": {"minecraft": "1.21.1"},
            "files": [{"path": "../../evil.jar", "hashes": {}, "downloads": ["https://cdn.modrinth.com/x"]}]}))
    with pytest.raises(UnsafePathError):
        run(tasks, lambda c: transfer.import_archive(pack2, c))

    pack3 = tmp_path / "ok.mrpack"
    with zipfile.ZipFile(pack3, "w") as zf:
        zf.writestr("modrinth.index.json", json.dumps({
            "formatVersion": 1, "game": "minecraft", "name": "Ok", "versionId": "1",
            "dependencies": {"minecraft": "1.21.1", "neoforge": "21.1.77"}, "files": []}))
        zf.writestr("overrides/config/ok.json", "{}")
        zf.writestr("client-overrides/options.txt", "lang:ru_ru")
    profile = run(tasks, lambda c: transfer.import_archive(pack3, c))
    assert (profile.loader, profile.loader_version) == ("neoforge", "21.1.77")
    assert (profiles.game_dir(profile) / "config" / "ok.json").exists()
    assert (profiles.game_dir(profile) / "options.txt").read_text(encoding="utf-8") == "lang:ru_ru"


def test_backup_and_restore(env):
    paths, db, settings, profiles, mods, transfer, tasks = env
    p = profiles.create("Бэкап", "1.21.1")
    game = profiles.game_dir(p)
    (game / "options.txt").write_text("v1", encoding="utf-8")
    backup = run(tasks, lambda c: transfer.backup(p, c, note="тест"))
    (game / "options.txt").write_text("v2", encoding="utf-8")
    (game / "new.txt").write_text("лишний", encoding="utf-8")
    run(tasks, lambda c: transfer.restore_backup(p, backup, c))
    assert (game / "options.txt").read_text(encoding="utf-8") == "v1"
    assert not (game / "new.txt").exists()
    backups = transfer.list_backups(p)
    assert len(backups) == 2 and any(b.note == "тест" for b in backups)  # + автокопия перед восстановлением


# ---------------------------------------------------------------- авторизация
def test_dpapi_roundtrip():
    blob = encrypt_json({"refresh_token": "секрет", "n": 1})
    assert b"\xd1\x81\xd0\xb5" not in blob  # «се» в UTF-8 не лежит открытым текстом
    assert decrypt_json(blob) == {"refresh_token": "секрет", "n": 1}
    with pytest.raises(AuthError):
        decrypt_json(b"dpapi1:garbage")


class FakeResponse:
    def __init__(self, status: int, data: dict) -> None:
        self.status_code = status
        self._data = data
        self.content = json.dumps(data).encode()
        self.text = json.dumps(data)

    def json(self):
        return self._data


class FakeHttp:
    """Отвечает по очереди заранее заданными ответами для каждого URL."""

    def __init__(self, routes: dict[str, list[tuple[int, dict]]]) -> None:
        self.routes = routes
        self.calls: list[tuple[str, dict | None]] = []

    def request(self, method, url, *, data=None, json=None, headers=None, ok_status=(200,), retries=0, **kw):
        self.calls.append((url, data or json))
        status, body = self.routes[url].pop(0)
        if status not in ok_status:
            from lumen.core.errors import HttpStatusError
            raise HttpStatusError(url, status, str(body))
        return FakeResponse(status, body)

    def post_json(self, url, payload=None, *, headers=None, retries=1, **kw):
        return self.request("POST", url, json=payload, ok_status=(200,)).json()


def _routes(xsts=(200, {"Token": "XSTS", "DisplayClaims": {"xui": [{"uhs": "U", "xid": "42"}]}}),
            login=(200, {"access_token": "MC", "expires_in": 86400}),
            profile=(200, {"id": "abc", "name": "Steve", "skins": [{"state": "ACTIVE", "url": "https://t/s.png"}]})):
    from lumen.auth import microsoft as m
    return {
        m.DEVICE_CODE_URL: [(200, {"user_code": "ABCD-EFGH", "device_code": "dc", "verification_uri":
                                   "https://www.microsoft.com/link", "expires_in": 900, "interval": 1})],
        m.TOKEN_URL: [(400, {"error": "authorization_pending"}),
                      (200, {"access_token": "MSA", "refresh_token": "R", "expires_in": 3600})],
        m.XBL_URL: [(200, {"Token": "XBL", "DisplayClaims": {"xui": [{"uhs": "U"}]}})],
        m.XSTS_URL: [xsts],
        m.MC_LOGIN_URL: [login],
        m.MC_PROFILE_URL: [profile],
    }


def test_microsoft_flow_success():
    http = FakeHttp(_routes())
    auth = MicrosoftAuth(http, "client")
    code = auth.start_device_flow()
    assert code.user_code == "ABCD-EFGH"
    code.interval = 0
    tokens = auth.poll_device_flow(code, threading.Event())
    session = auth.login_minecraft(tokens)
    assert (session.username, session.uuid, session.owns_game, session.xuid) == ("Steve", "abc", True, "42")
    xbl_payload = next(p for u, p in http.calls if "user.auth.xboxlive" in u)
    assert xbl_payload["Properties"]["RpsTicket"] == "d=MSA"


def test_microsoft_flow_errors():
    http = FakeHttp(_routes(xsts=(401, {"XErr": 2148916233})))
    auth = MicrosoftAuth(http, "client")
    with pytest.raises(AuthError, match="нет профиля Xbox"):
        auth.login_minecraft(MsaTokens("MSA", "R", 0))
    http = FakeHttp(_routes(login=(403, {"error": "Invalid app registration"})))
    with pytest.raises(AuthError, match="mce-reviewappid"):
        MicrosoftAuth(http, "client").login_minecraft(MsaTokens("MSA", "R", 0))
    http = FakeHttp(_routes(profile=(404, {})))
    session = MicrosoftAuth(http, "client").login_minecraft(MsaTokens("MSA", "R", 0))
    assert session.owns_game is False  # нет лицензии → демо
    assert "детский" in xsts_error_message(2148916238)
    with pytest.raises(AuthError):
        MicrosoftAuth(http, "")


def test_offline_account(env):
    from lumen.auth.accounts import AccountManager
    from lumen.core.utils import offline_uuid

    paths, db, settings, profiles, mods, transfer, tasks = env
    accounts = AccountManager(db, None, settings)  # type: ignore[arg-type]
    for bad in ("ab", "Игрок", "name with space", "x" * 17):
        with pytest.raises(AuthError):
            accounts.add_offline(bad)
    acc = accounts.add_offline("Steve_01")
    assert acc.kind == "offline" and acc.active and acc.uuid == offline_uuid("Steve_01")
    identity, warning = accounts.identity_for_launch(acc)
    assert (identity.username, identity.uuid, identity.demo, identity.offline, warning) == \
        ("Steve_01", offline_uuid("Steve_01"), False, True, None)
    assert accounts.add_offline("Steve_01").id == acc.id  # повтор не создаёт дубликат
    assert len(accounts.list()) == 1
    accounts.remove(acc.id)
    assert accounts.active() is None


def _ely_routes(auth=None, validate=None, refresh=None):
    from lumen.auth import elyby as e
    ok = (200, {"accessToken": "TOKEN", "clientToken": "CT", "selectedProfile": {"id": "a" * 32, "name": "Dava"}})
    return {f"{e.AUTH_SERVER}/authenticate": auth or [ok],
            f"{e.AUTH_SERVER}/validate": validate or [(204, {})],
            f"{e.AUTH_SERVER}/refresh": refresh or [ok]}


def test_elyby_login_errors_and_2fa():
    from lumen.auth.elyby import ElyByAuth, ElyTwoFactorRequired

    two_fa = (401, {"error": "ForbiddenOperationException", "errorMessage": "Account protected with two factor auth."})
    bad = (401, {"error": "ForbiddenOperationException", "errorMessage": "Invalid credentials. Invalid username or "
                                                                          "password."})
    http = FakeHttp(_ely_routes(auth=[two_fa, (200, {"accessToken": "T", "clientToken": "C",
                                                     "selectedProfile": {"id": "b" * 32, "name": "Dava"}}), bad]))
    auth = ElyByAuth(http)
    with pytest.raises(ElyTwoFactorRequired):
        auth.authenticate("dava@example.com", "secret")
    session = auth.authenticate("dava@example.com", "secret", totp="123456")
    assert http.calls[-1][1]["password"] == "secret:123456"  # код 2FA добавляется к паролю
    assert (session.username, session.uuid) == ("Dava", "b" * 32)
    assert session.skin_url.endswith("/skins/Dava.png")
    with pytest.raises(AuthError, match="Неверный логин"):
        auth.authenticate("dava", "wrong")
    with pytest.raises(AuthError):
        auth.authenticate("", "x")


def test_elyby_account_launch_identity(env):
    from lumen.auth.accounts import AccountManager
    from lumen.core.errors import NetworkError

    paths, db, settings, profiles, mods, transfer, tasks = env
    http = FakeHttp(_ely_routes(validate=[(204, {}), (401, {"errorMessage": "Invalid token."})]))
    accounts = AccountManager(db, http, settings)  # type: ignore[arg-type]
    acc = accounts.add_elyby("Dava", "secret")
    assert (acc.kind, acc.username, acc.active) == ("elyby", "Dava", True)
    row = db.query_one("SELECT secret FROM accounts WHERE id=?", (acc.id,))
    assert b"secret" not in bytes(row["secret"])  # пароль не хранится, токен зашифрован
    identity, warning = accounts.identity_for_launch(acc)  # токен действителен
    assert (identity.access_token, identity.auth_server, identity.offline, warning) == ("TOKEN", "elyby", False, None)
    http.routes[next(u for u in http.routes if u.endswith("/refresh"))] = [
        (200, {"accessToken": "NEW", "clientToken": "CT", "selectedProfile": {"id": "a" * 32, "name": "Dava"}})]
    identity, _ = accounts.identity_for_launch(accounts.active())  # токен истёк → обновление
    assert identity.access_token == "NEW"

    class Offline(FakeHttp):
        def request(self, *a, **k):
            raise NetworkError("нет сети")

    offline_accounts = AccountManager(db, Offline({}), settings)  # type: ignore[arg-type]
    identity, warning = offline_accounts.identity_for_launch(offline_accounts.active())
    assert identity.offline and identity.access_token == "NEW" and "офлайн" in warning


def test_download_sha256(tmp_path, file_server):
    import hashlib

    from lumen.core.errors import DownloadError
    from lumen.downloads import DownloadManager, FileSpec

    data = b"authlib-injector" * 1000
    file_server.add("/inj.jar", data)
    dm = DownloadManager("test")
    try:
        good = hashlib.sha256(data).hexdigest()
        dm.download([FileSpec(file_server.url("/inj.jar"), tmp_path / "a.jar", sha256=good)], "ok")
        assert (tmp_path / "a.jar").read_bytes() == data
        with pytest.raises(DownloadError):
            dm.download([FileSpec(file_server.url("/inj.jar"), tmp_path / "b.jar", sha256="0" * 64)], "bad")
        assert not (tmp_path / "b.jar").exists()
    finally:
        dm.shutdown()


def test_device_flow_cancel():
    http = FakeHttp({})
    auth = MicrosoftAuth(http, "client")
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(OperationCancelled):
        auth.poll_device_flow(DeviceCode("A", "d", "u", 10 ** 12, 1, ""), cancel)


# ---------------------------------------------------------------- версии и загрузчики
def test_maven_and_loader_ids():
    assert maven_path("net.fabricmc:fabric-loader:0.16.9") == "net/fabricmc/fabric-loader/0.16.9/fabric-loader-0.16.9.jar"
    assert maven_path("org.lwjgl:lwjgl:3.3.3:natives-windows") == \
        "org/lwjgl/lwjgl/3.3.3/lwjgl-3.3.3-natives-windows.jar"
    assert maven_path("de.oceanlabs.mcp:mcp_config:1.20.1@zip").endswith("mcp_config-1.20.1.zip")
    assert neoforge_mc_version("20.4.237") == "1.20.4"
    assert neoforge_mc_version("21.0.10-beta") == "1.21"
    assert neoforge_mc_version("21.1.77") == "1.21.1"
    assert neoforge_mc_version("26.3.0.119") == "26.3"
    assert neoforge_mc_version("26.1.2.5") == "26.1.2"
    assert neoforge_mc_version("0.25w14craftmine.3-beta") is None
    assert LoaderService.installed_id("forge", "1.20.1", "47.2.0") == "1.20.1-forge-47.2.0"
    assert LoaderService.installed_id("fabric", "26.4", "0.20.1") == "fabric-loader-0.20.1-26.4"
    assert LoaderService.installed_id("neoforge", "26.3", "26.3.0.119") == "neoforge-26.3.0.119"


def _natives_jar(path: Path) -> None:
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("lwjgl.dll", b"dll")
        zf.writestr("META-INF/MANIFEST.MF", "x")


def test_installer_collect_verify_and_natives(tmp_path):
    paths = AppPaths(tmp_path)
    paths.ensure()
    inst = VersionInstaller(paths, manifest=None)  # type: ignore[arg-type]
    vid = "test-1"
    data = {
        "id": vid, "type": "release", "mainClass": "net.minecraft.client.main.Main",
        "downloads": {"client": {"url": "https://x/client.jar", "sha1": "a" * 40, "size": 3}},
        "assetIndex": {"id": "5", "url": "https://x/5.json", "sha1": "b" * 40, "size": 10},
        "assets": "5",
        "libraries": [
            {"name": "a:win:1", "downloads": {"artifact": {"path": "a/win/1/win-1.jar", "url": "https://x/w",
                                                           "sha1": "c" * 40, "size": 1}},
             "rules": [{"action": "allow", "os": {"name": "windows"}}]},
            {"name": "a:mac:1", "downloads": {"artifact": {"path": "a/mac/1/mac-1.jar", "url": "https://x/m",
                                                           "sha1": "d" * 40, "size": 1}},
             "rules": [{"action": "allow", "os": {"name": "osx"}}]},
            {"name": "org.lwjgl.lwjgl:lwjgl-platform:2.9.4", "natives": {"windows": "natives-windows"},
             "extract": {"exclude": ["META-INF/"]},
             "downloads": {"classifiers": {"natives-windows": {
                 "path": "org/lwjgl/lwjgl/lwjgl-platform/2.9.4/lwjgl-platform-2.9.4-natives-windows.jar",
                 "url": "https://x/n", "sha1": "e" * 40, "size": 5}}}},
            {"name": "net.fabricmc:sponge-mixin:0.15", "url": "https://maven.fabricmc.net/"},
        ],
    }
    (paths.versions / vid).mkdir(parents=True)
    (paths.versions / vid / f"{vid}.json").write_text(json.dumps(data), encoding="utf-8")
    specs = inst.collect_files(inst.merged_json(vid))
    names = {Path(s.dest).name for s in specs}
    if sys.platform.startswith("win"):  # правила ОС
        assert "win-1.jar" in names and "mac-1.jar" not in names
        assert "lwjgl-platform-2.9.4-natives-windows.jar" in names
    else:
        assert "win-1.jar" not in names and ("mac-1.jar" in names) == (sys.platform == "darwin")
        pytest.skip("дальше проверяются natives Windows")
    assert any(s.urls[0].startswith("https://maven.fabricmc.net/net/fabricmc/sponge-mixin/") for s in specs)
    assert inst.verify(vid)  # файлов ещё нет — есть проблемы
    native = paths.libraries / "org/lwjgl/lwjgl/lwjgl-platform/2.9.4/lwjgl-platform-2.9.4-natives-windows.jar"
    native.parent.mkdir(parents=True)
    _natives_jar(native)
    out = inst.extract_natives(vid)
    assert (out / "lwjgl.dll").exists() and not (out / "META-INF").exists()


def test_loader_version_reuses_parent_client(tmp_path):
    import hashlib

    paths = AppPaths(tmp_path)
    paths.ensure()
    inst = VersionInstaller(paths, manifest=None)  # type: ignore[arg-type]
    parent, child = "1.21", "fabric-loader-0.16.0-1.21"
    data = b"client-jar-bytes"
    (paths.versions / parent).mkdir(parents=True)
    (paths.versions / parent / f"{parent}.jar").write_bytes(data)
    (paths.versions / parent / f"{parent}.json").write_text(json.dumps({
        "id": parent, "type": "release", "mainClass": "net.minecraft.client.main.Main", "libraries": [],
        "downloads": {"client": {"url": "https://x/c.jar", "sha1": hashlib.sha1(data).hexdigest(), "size": len(data)}}}), encoding="utf-8")
    (paths.versions / child).mkdir()
    (paths.versions / child / f"{child}.json").write_text(json.dumps({
        "id": child, "inheritsFrom": parent, "mainClass": "net.fabricmc.loader.impl.launch.knot.KnotClient",
        "libraries": []}), encoding="utf-8")
    merged = inst.merged_json(child)
    inst._reuse_parent_client(merged, parent)
    copied = paths.versions / child / f"{child}.jar"
    assert copied.read_bytes() == data  # клиент скопирован локально, а не скачан повторно
    spec = next(s for s in inst.collect_files(merged) if Path(s.dest) == copied)
    assert spec.sha1 == hashlib.sha1(data).hexdigest()  # и будет проверен менеджером загрузок


def test_java_helpers():
    assert parse_major("1.8.0_401") == 8 and parse_major("17.0.9") == 17 and parse_major("25") == 25
    j8 = JavaInstall("j", "1.8.0_401", 8, "Oracle", "64", "h")
    j21 = JavaInstall("j", "21.0.3", 21, "MS", "64", "h")
    assert JavaManager.compatibility(j8, 17)[0] is False
    ok, warning = JavaManager.compatibility(j21, 8)
    assert ok and warning  # старые версии лучше запускать на Java 8
    assert JavaManager.compatibility(j21, 21) == (True, None)
    assert JavaManager.component_for({"javaVersion": {"component": "java-runtime-delta", "majorVersion": 21}}) == \
        "java-runtime-delta"
    assert JavaManager.component_for({}) == "jre-legacy"


def test_system_java_detection_runs(tmp_path):
    paths = AppPaths(tmp_path)
    paths.ensure()
    db = Database(paths.db_file)
    try:
        found = JavaManager(paths, None, db).detect()  # type: ignore[arg-type]
        for j in found:
            assert j.major > 0 and Path(j.path).exists()
    finally:
        db.close()


def test_split_args_and_argfile(tmp_path):
    assert split_args('-Xss2M -Dpath="C:\\Program Files\\x" "a b"') == ["-Xss2M", "-Dpath=C:\\Program Files\\x", "a b"]
    launcher = GameLauncher(AppPaths(tmp_path), None, None)  # type: ignore[arg-type]
    cp = ";".join(f"C:\\very\\long\\path\\lib{i}.jar" for i in range(2000))
    cmd = ["java", "-Xmx2G", "-cp", cp, "net.minecraft.Main", "--demo"]
    short = launcher._shorten_if_needed(cmd, JavaInstall("j", "21", 21, "", "64", ""), tmp_path)
    assert short[2].startswith("@") and short[-2:] == ["net.minecraft.Main", "--demo"]
    assert (tmp_path / ".lumen-classpath.txt").read_text(encoding="utf-8").startswith('-cp "C:/very')
    with pytest.raises(LauncherError):
        launcher._shorten_if_needed(cmd, JavaInstall("j", "1.8", 8, "", "64", ""), tmp_path)


def test_update_version_compare():
    assert parse_version("1.2.10") > parse_version("1.2.9")
    assert parse_version("v2.0") > parse_version("1.99.99")
