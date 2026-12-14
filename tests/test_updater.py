"""Обновление лаунчера из самого лаунчера: выбор файла, скрипт установки, итог после перезапуска, манифест."""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from lumen import VERSION
from lumen.updater import updater as mod
from lumen.updater.updater import PENDING_KEY, UpdateFile, UpdateInfo, Updater, allowed_url, choose

SHA = "c" * 64


def _file(name: str) -> dict:
    return {"url": f"https://example.org/{name}", "sha256": SHA, "size": 100}


FILES = {"windows-setup": _file("Setup.exe"), "windows-zip": _file("app.zip"), "macos-arm64": _file("arm.dmg"),
         "macos-x86_64": _file("x86.dmg"), "linux-deb": _file("app.deb"), "linux-tar": _file("app.tar.gz")}


@pytest.fixture
def frozen(monkeypatch, tmp_path):
    monkeypatch.setattr(mod, "legacy_build", lambda: False)  # тесты идут и на Qt 5 (сборка для Windows 7)
    monkeypatch.setattr(mod, "is_frozen", lambda: True)
    monkeypatch.setattr(mod, "app_dir", lambda: tmp_path)
    monkeypatch.setattr(mod, "platform_name", lambda: "windows")
    return tmp_path


def test_allowed_url():
    assert allowed_url("https://github.com/x/latest.json")
    assert allowed_url("http://127.0.0.1:8765/latest.json") and allowed_url("http://localhost/x")
    assert not allowed_url("http://example.org/latest.json")
    assert not allowed_url("file:///C:/x.exe") and not allowed_url("") and not allowed_url("https://")


def test_choose_windows(frozen, monkeypatch):
    data = {"files": FILES}
    assert choose(data)[0] == "zip"  # портативная копия — архив
    (frozen / "unins000.exe").write_bytes(b"")
    mode, file, _ = choose(data)
    assert mode == "setup" and file.name == "Setup.exe"  # копия из установщика — новый установщик
    (frozen / "unins000.exe").unlink()
    monkeypatch.setattr(mod, "_writable", lambda folder: False)
    assert choose(data)[0] == "setup"  # в папку нельзя писать — распаковать архив не выйдет
    # испорченная запись пропускается; старый манифест (только url+sha256) — архив
    assert choose({"files": {"windows-setup": dict(_file("S.exe"), sha256="xyz")}})[0] == "page"
    monkeypatch.setattr(mod, "_writable", lambda folder: True)
    mode, file, _ = choose({"url": "https://example.org/old.zip", "sha256": SHA})
    assert mode == "zip" and file.url.endswith("old.zip") and file.size is None
    # http разрешён только для этого компьютера
    assert choose({"files": {"windows-zip": dict(_file("a.zip"), url="http://example.org/a.zip")}})[0] == "page"


def test_choose_windows7_build(frozen, monkeypatch):
    files = dict(FILES, **{"windows7-setup": _file("Setup7.exe"), "windows7-zip": _file("app7.zip")})
    monkeypatch.setattr(mod, "legacy_build", lambda: True)
    monkeypatch.setattr(mod, "windows_major", lambda: 6)
    (frozen / "unins000.exe").write_bytes(b"")
    mode, file, _ = choose({"files": files})
    assert mode == "setup" and file.name == "Setup7.exe"  # Windows 7 — своя сборка
    (frozen / "unins000.exe").unlink()
    assert choose({"files": files})[1].name == "app7.zip"
    assert choose({"files": FILES})[0] == "page"  # в релизе нет сборки для Windows 7 — обычная не подойдёт
    monkeypatch.setattr(mod, "windows_major", lambda: 10)  # систему обновили до Windows 10/11
    (frozen / "unins000.exe").write_bytes(b"")
    assert choose({"files": files})[1].name == "Setup.exe"
    monkeypatch.setattr(mod, "legacy_build", lambda: False)
    monkeypatch.setattr(mod, "windows_major", lambda: 6)
    assert choose({"files": files})[1].name == "Setup.exe"  # обычная сборка Windows 7-файлы не берёт


def test_choose_macos_linux_and_source(frozen, monkeypatch):
    monkeypatch.setattr(mod, "platform_name", lambda: "macos")
    monkeypatch.setattr(mod, "machine", lambda: "x86_64")
    mode, file, _ = choose({"files": FILES})
    assert mode == "file" and file.name == "x86.dmg"
    monkeypatch.setattr(mod, "platform_name", lambda: "linux")
    assert choose({"files": FILES})[1].name == "app.tar.gz"
    monkeypatch.setattr(mod, "app_dir", lambda: Path("/opt/lumen-launcher"))
    assert choose({"files": FILES})[1].name == "app.deb"
    monkeypatch.setattr(mod, "is_frozen", lambda: False)
    mode, file, page = choose({"files": FILES, "downloads": {"linux": "https://example.org/releases"}})
    assert (mode, file, page) == ("page", None, "https://example.org/releases")


def test_update_info_modes():
    setup = UpdateInfo("9", "", "setup", UpdateFile("https://e.org/S.exe", SHA, 5))
    assert setup.in_app and setup.url == "" and setup.size == 5
    assert UpdateInfo("9", "", "zip", UpdateFile("https://e.org/a.zip", SHA)).url.endswith("a.zip")
    assert not UpdateInfo("9", "", "file").in_app and not UpdateInfo("9", "", "page").in_app


def _updater(tmp_path: Path) -> Updater:
    store: dict = {}
    settings = SimpleNamespace(get=lambda k, d=None: store.get(k, d), set=store.__setitem__, store=store)
    paths = SimpleNamespace(temp=tmp_path / "temp", logs=tmp_path / "logs")
    return Updater(None, paths, settings)


def test_script_text(frozen, tmp_path):
    upd = _updater(tmp_path)
    folder = tmp_path / "it's here"  # апостроф в пути не ломает скрипт
    info = UpdateInfo("9.0", "", "setup", UpdateFile("https://e.org/S.exe", SHA))
    text = upd.script_text(info, folder / "S.exe", 4242, folder / "update.log")
    assert "Wait-Process -Id 4242" in text
    assert "'/SILENT','/SUPPRESSMSGBOXES','/NORESTART','/NOCANCEL','/CURRENTUSER'" in text
    assert f"'/DIR=\"{frozen}\"'" in text and "it''s here" in text
    assert "ExitCode -ne 0" in text and text.index("Start-Process -FilePath '" + str(Path(sys.executable))) > \
        text.index("catch")  # лаунчер запускается снова и после ошибки
    zip_text = upd.script_text(UpdateInfo("9.0", "", "zip", UpdateFile("https://e.org/a.zip", SHA)),
                               folder / "a.zip", 1, folder / "u.log")
    assert "Expand-Archive -Force" in zip_text and "/SILENT" not in zip_text


def test_pending_result(tmp_path):
    upd = _updater(tmp_path)
    assert upd.pending_result() is None
    (tmp_path / "temp" / "update").mkdir(parents=True)
    (tmp_path / "temp" / "update" / "Setup.exe").write_bytes(b"x" * 10)
    upd.settings.set(PENDING_KEY, {"version": VERSION, "mode": "setup", "log": "u.log"})
    assert upd.pending_result() == ("ok", VERSION, "u.log")
    assert upd.settings.store[PENDING_KEY] is None and not (tmp_path / "temp" / "update").exists()
    upd.settings.set(PENDING_KEY, {"version": "999.0", "mode": "setup", "log": "u.log"})
    assert upd.pending_result()[0] == "failed"  # версия не поменялась — установка не удалась
    assert upd.pending_result() is None


def test_finalize_manifest(tmp_path):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
    try:
        import finalize_manifest
    finally:
        sys.path.pop(0)
    (tmp_path / "LumenLauncher-2.0.0-Setup.exe").write_bytes(b"setup")
    (tmp_path / "LumenLauncher-2.0.0-Windows7-Setup.exe").write_bytes(b"setup7")
    (tmp_path / "lumen-launcher_2.0.0_amd64.deb").write_bytes(b"deb!")
    (tmp_path / "LumenLauncher-1.0.0-Setup.exe").write_bytes(b"old")  # чужая версия не попадает
    (tmp_path / "latest.json").write_text(json.dumps(
        {"version": "2.0.0", "url": "https://example.org/dl/v2.0.0/LumenLauncher-2.0.0-windows.zip",
         "sha256": SHA, "notes": ""}), encoding="utf-8-sig")
    data = finalize_manifest.finalize(tmp_path, notes="Что нового")
    assert set(data["files"]) == {"windows-setup", "windows7-setup", "linux-deb"}
    setup = data["files"]["windows-setup"]
    assert setup == {"url": "https://example.org/dl/v2.0.0/LumenLauncher-2.0.0-Setup.exe",
                     "sha256": hashlib.sha256(b"setup").hexdigest(), "size": 5}
    raw = (tmp_path / "latest.json").read_bytes()
    assert raw.isascii() and json.loads(raw)["notes"] == "Что нового" and json.loads(raw)["sha256"] == SHA
    with pytest.raises(SystemExit):
        finalize_manifest.finalize(tmp_path, base="http://example.org/x")  # только https
