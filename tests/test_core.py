"""Тесты ядра: безопасность путей/архивов, хэши, БД, настройки, очередь операций, загрузки."""
from __future__ import annotations

import hashlib
import os
import threading
import time
import zipfile
from pathlib import Path

import pytest

from lumen.core.errors import DownloadError, LauncherError, OperationCancelled, UnsafePathError
from lumen.core.hashing import hashes_of, murmur2, verify_file
from lumen.core.safety import (is_safe_filename, is_within, safe_extract_zip, safe_join, safe_relpath,
                               sanitize_filename)
from lumen.core.tasks import OpState, TaskManager
from lumen.core.utils import atomic_write_json, offline_uuid, read_json, slugify
from lumen.db.database import Database
from lumen.downloads import BatchState, DownloadManager, FileSpec
from lumen.settings.settings import Settings


# ---------------------------------------------------------------- safety
def test_filenames():
    assert is_safe_filename("sodium-fabric-0.5.3.jar")
    for bad in ("", "..", "a/b.jar", "a\\b", "CON", "nul.txt", "x:y", "name.", " lead"):
        assert not is_safe_filename(bad), bad
    assert sanitize_filename('my:mod?.jar') == "my_mod_.jar"
    assert sanitize_filename("CON") == "_CON"
    assert slugify("Моя сборка: 1.20!") == "Моя сборка 1.20"


def test_relpath_and_join(tmp_path):
    assert safe_relpath("mods/a.jar") == "mods/a.jar"
    assert safe_relpath("config\\x.toml") == "config/x.toml"
    for bad in ("../evil", "/etc/passwd", "C:/Windows/x", "mods/../../x", "a/CON/b"):
        with pytest.raises(UnsafePathError):
            safe_relpath(bad)
    target = safe_join(tmp_path, "mods", "a.jar")
    assert is_within(tmp_path, target)
    with pytest.raises(UnsafePathError):
        safe_join(tmp_path, "..", "x")


def test_safe_extract_blocks_zip_slip(tmp_path):
    archive = tmp_path / "a.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("overrides/config/ok.txt", "ok")
        zf.writestr("overrides/../../evil.txt", "evil")
    with pytest.raises(UnsafePathError):
        safe_extract_zip(archive, tmp_path / "out", prefix="overrides")
    archive2 = tmp_path / "b.zip"
    with zipfile.ZipFile(archive2, "w") as zf:
        zf.writestr("overrides/config/ok.txt", "ok")
        zf.writestr("other.txt", "skip")
    files = safe_extract_zip(archive2, tmp_path / "out2", prefix="overrides")
    assert [f.relative_to(tmp_path / "out2").as_posix() for f in files] == ["config/ok.txt"]
    assert not (tmp_path / "evil.txt").exists()


# ---------------------------------------------------------------- hashing/utils
def test_hashes(tmp_path):
    p = tmp_path / "f.bin"
    p.write_bytes(b"hello world")
    h = hashes_of(p)
    assert h["sha1"] == hashlib.sha1(b"hello world").hexdigest()
    assert verify_file(p, size=11, sha1=h["sha1"], sha512=h["sha512"])
    assert not verify_file(p, size=12)
    assert not verify_file(p, sha1="0" * 40)
    # murmur2: эталон для пустой строки и детерминизм
    assert murmur2(b"", 1) == murmur2(b"", 1)
    assert murmur2(b"abc", 1) != murmur2(b"abd", 1)


def test_offline_uuid_matches_java():
    # Значение из Java: UUID.nameUUIDFromBytes("OfflinePlayer:Notch".getBytes(UTF_8))
    assert offline_uuid("Notch") == "b50ad385829d3141a2167e7d7539ba7f"


def test_atomic_json(tmp_path):
    p = tmp_path / "x" / "a.json"
    atomic_write_json(p, {"a": "б"})
    assert read_json(p) == {"a": "б"}
    assert read_json(tmp_path / "missing.json", default=5) == 5


# ---------------------------------------------------------------- db/settings
def test_database_and_settings(tmp_path):
    db = Database(tmp_path / "l.db")
    s = Settings(db)
    assert s.get("language") == "ru"
    seen = []
    s.add_listener(lambda k, v: seen.append((k, v)))
    s.set("language", "en")
    s.set("download_threads", 12)
    db.close()
    db2 = Database(tmp_path / "l.db")
    s2 = Settings(db2)
    assert s2.get("language") == "en"
    assert s2.get("download_threads") == 12
    assert seen == [("language", "en"), ("download_threads", 12)]
    backup = db2.backup(tmp_path / "bk")
    assert backup.exists()
    db2.close()


def test_distribution_defaults(tmp_path, monkeypatch):
    from lumen import distribution

    (tmp_path / "distribution.json").write_text('{"msa_client_id": "abc-123", "unknown": "x", '
                                                '"curseforge_api_key": ""}', encoding="utf-8")
    monkeypatch.setattr(distribution, "app_dir", lambda: tmp_path)
    db = Database(tmp_path / "l.db")
    s = Settings(db)
    assert s.get("msa_client_id") == "abc-123"  # значение распространителя
    assert s.get("curseforge_api_key") == ""
    s.set("msa_client_id", "")  # пустое поле в настройках не стирает значение распространителя
    assert s.get("msa_client_id") == "abc-123"
    s.set("msa_client_id", "my-own")  # своё значение игрока важнее
    assert s.get("msa_client_id") == "my-own"
    db.close()


def test_data_root_modes(tmp_path, monkeypatch):
    from lumen.core import paths

    monkeypatch.setattr(paths, "app_dir", lambda: tmp_path)
    monkeypatch.delenv("LUMEN_DATA_DIR", raising=False)
    monkeypatch.setenv("APPDATA", str(tmp_path / "roaming"))
    # запуск из исходников — отдельная папка разработки, не данные игрока
    assert paths.data_mode() == "dev"
    assert paths.default_data_root() == tmp_path / ".dev-data"
    # установленная программа — папка данных пользователя (%APPDATA%\LumenLauncher, ~/Library/…, ~/.local/share/…)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    monkeypatch.setattr(paths.sys, "frozen", True, raising=False)
    assert paths.default_data_root() == paths.user_data_root()
    if paths.sys.platform.startswith("win"):
        assert paths.default_data_root() == tmp_path / "roaming" / "LumenLauncher"
    # портативный режим
    (tmp_path / "portable.txt").write_text("", encoding="utf-8")
    assert paths.default_data_root() == tmp_path / "data"
    # явная папка важнее всего
    monkeypatch.setenv("LUMEN_DATA_DIR", str(tmp_path / "custom"))
    assert paths.default_data_root() == (tmp_path / "custom").resolve()


def test_database_recovers_from_corruption(tmp_path):
    db = Database(tmp_path / "l.db")
    Settings(db).set("theme", "light")
    db.backup(tmp_path / "bk")
    db.close()
    (tmp_path / "l.db").write_bytes(b"this is not a sqlite database at all" * 100)
    for suffix in ("-wal", "-shm"):
        Path(str(tmp_path / "l.db") + suffix).unlink(missing_ok=True)
    db2 = Database.open_or_recover(tmp_path / "l.db", tmp_path / "bk")
    assert Settings(db2).get("theme") == "light"
    assert list(tmp_path.glob("l.db.corrupt-*"))
    db2.close()


# ---------------------------------------------------------------- tasks
def test_task_manager_success_failure_cancel():
    tm = TaskManager(max_concurrent=2)
    results = []
    op1 = tm.submit("ok", lambda ctx: 42, on_success=results.append)
    op2 = tm.submit("fail", lambda ctx: (_ for _ in ()).throw(LauncherError("плохо")))
    assert op1.wait(5) == 42
    with pytest.raises(LauncherError):
        op2.wait(5)
    assert op2.state == OpState.FAILED and op2.error == "плохо"
    assert results == [42]

    started = threading.Event()

    def long(ctx):
        started.set()
        while True:
            ctx.check_cancelled()
            time.sleep(0.02)

    op3 = tm.submit("long", long, key="same")
    assert tm.submit("long2", long, key="same") is op3  # дедупликация по ключу
    started.wait(5)
    tm.cancel(op3)
    with pytest.raises(OperationCancelled):
        op3.wait(5)
    retried = tm.retry(op2)
    with pytest.raises(LauncherError):
        retried.wait(5)
    tm.shutdown()


def test_task_queue_limit():
    tm = TaskManager(max_concurrent=1)
    gate = threading.Event()
    op1 = tm.submit("a", lambda ctx: gate.wait(5))
    op2 = tm.submit("b", lambda ctx: 1)
    time.sleep(0.2)
    assert op1.state == OpState.RUNNING and op2.state == OpState.QUEUED
    gate.set()
    assert op2.wait(5) == 1
    tm.shutdown()


# ---------------------------------------------------------------- downloads
def test_download_basic_and_skip(tmp_path, file_server):
    data = os.urandom(300_000)
    sha = file_server.add("/a.bin", data)
    dm = DownloadManager("test", max_parallel=4)
    try:
        spec = FileSpec(file_server.url("/a.bin"), tmp_path / "out" / "a.bin", sha1=sha, size=len(data))
        batch = dm.download([spec], "t")
        assert batch.state == BatchState.COMPLETED
        assert (tmp_path / "out" / "a.bin").read_bytes() == data
        assert batch.done_bytes == len(data)
        # повторная загрузка — файл уже корректный, сеть не трогаем
        hits = file_server.hits["/a.bin"]
        batch2 = dm.download([spec], "t2")
        assert batch2.files_skipped == 1 and file_server.hits["/a.bin"] == hits
        # повреждённый файл перекачивается
        (tmp_path / "out" / "a.bin").write_bytes(b"x" * len(data))
        dm.download([spec], "t3")
        assert (tmp_path / "out" / "a.bin").read_bytes() == data
    finally:
        dm.shutdown()


def test_download_retry_mirror_and_failures(tmp_path, file_server):
    data = b"payload" * 1000
    sha = file_server.add("/flaky.bin", data)
    file_server.fail_times["/flaky.bin"] = 2
    dm = DownloadManager("test", max_parallel=2, retries=3)
    try:
        dm.download([FileSpec(file_server.url("/flaky.bin"), tmp_path / "f.bin", sha1=sha)], "flaky")
        assert (tmp_path / "f.bin").read_bytes() == data
        # первый адрес 404 — берём зеркало
        dm.download([FileSpec([file_server.url("/missing"), file_server.url("/flaky.bin")],
                              tmp_path / "m.bin", sha1=sha)], "mirror")
        assert (tmp_path / "m.bin").read_bytes() == data
        # неверная контрольная сумма — ошибка, файл не появляется
        with pytest.raises(DownloadError):
            dm.download([FileSpec(file_server.url("/flaky.bin"), tmp_path / "bad.bin", sha1="0" * 40)], "bad")
        assert not (tmp_path / "bad.bin").exists()
        assert not (tmp_path / "bad.bin.part").exists()
        with pytest.raises(DownloadError):
            dm.download([FileSpec(file_server.url("/nope"), tmp_path / "nope.bin")], "404")
    finally:
        dm.shutdown()


def test_download_pause_resume_uses_range(tmp_path, file_server):
    data = os.urandom(1_200_000)
    sha = file_server.add("/big.bin", data)
    file_server.slow["/big.bin"] = 0.01
    dm = DownloadManager("test", max_parallel=2)
    try:
        batch = dm.submit([FileSpec(file_server.url("/big.bin"), tmp_path / "big.bin", sha1=sha,
                                    size=len(data))], "big")
        deadline = time.time() + 10
        while batch.done_bytes < 200_000 and time.time() < deadline:
            time.sleep(0.02)
        batch.pause()
        time.sleep(0.4)
        paused_at = batch.done_bytes
        assert batch.state == BatchState.PAUSED
        time.sleep(0.3)
        assert batch.done_bytes == paused_at  # на паузе байты не идут
        assert (tmp_path / "big.bin.part").exists()
        file_server.slow["/big.bin"] = 0
        batch.resume()
        assert batch.wait(20)
        batch.raise_for_state()
        assert (tmp_path / "big.bin").read_bytes() == data
        assert any(p == "/big.bin" for p, _ in file_server.range_requests)
        assert batch.done_bytes == len(data)
    finally:
        dm.shutdown()


def test_download_cancel_removes_part(tmp_path, file_server):
    data = os.urandom(800_000)
    file_server.add("/slow.bin", data)
    file_server.slow["/slow.bin"] = 0.02
    dm = DownloadManager("test")
    try:
        batch = dm.submit([FileSpec(file_server.url("/slow.bin"), tmp_path / "s.bin", size=len(data))], "slow")
        time.sleep(0.3)
        batch.cancel()
        assert batch.wait(10)
        assert batch.state == BatchState.CANCELLED
        with pytest.raises(OperationCancelled):
            batch.raise_for_state()
        assert not (tmp_path / "s.bin").exists()
        assert not (tmp_path / "s.bin.part").exists()
    finally:
        dm.shutdown()


def test_download_many_parallel_and_dedupe(tmp_path, file_server):
    specs = []
    for i in range(60):
        data = os.urandom(5000 + i)
        sha = file_server.add(f"/f{i}", data)
        specs.append(FileSpec(file_server.url(f"/f{i}"), tmp_path / f"f{i}", sha1=sha, size=len(data)))
    dm = DownloadManager("test", max_parallel=6)
    try:
        b1 = dm.submit(specs, "one")
        b2 = dm.submit(specs, "two")  # те же файлы — должны скачаться один раз
        assert b1.wait(20) and b2.wait(20)
        b1.raise_for_state()
        b2.raise_for_state()
        assert all(file_server.hits[f"/f{i}"] == 1 for i in range(60))
        assert b1.files_done == 60 and b2.files_done == 60
    finally:
        dm.shutdown()


def test_speed_limit(tmp_path, file_server):
    data = os.urandom(400_000)
    sha = file_server.add("/lim.bin", data)
    dm = DownloadManager("test", speed_limit=400_000)  # 400 КБ/с → ~1 с
    try:
        started = time.monotonic()
        dm.download([FileSpec(file_server.url("/lim.bin"), tmp_path / "lim.bin", sha1=sha)], "lim")
        elapsed = time.monotonic() - started
        assert elapsed >= 0.6, elapsed
    finally:
        dm.shutdown()
