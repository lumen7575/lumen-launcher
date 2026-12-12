"""SQLite-база лаунчера: миграции, проверка целостности, резервные копии."""
from __future__ import annotations

import logging
import shutil
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from ..core.errors import DatabaseCorrupted
from ..i18n import t

log = logging.getLogger(__name__)

_MIGRATIONS: list[str] = [
    # v1
    """
    CREATE TABLE IF NOT EXISTS settings (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS profiles (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        folder TEXT NOT NULL UNIQUE,
        mc_version TEXT NOT NULL,
        loader TEXT NOT NULL DEFAULT 'vanilla',
        loader_version TEXT,
        version_id TEXT,
        icon TEXT,
        created_at REAL NOT NULL,
        last_played REAL,
        play_time REAL NOT NULL DEFAULT 0,
        settings TEXT NOT NULL DEFAULT '{}',
        source TEXT,
        sort_order INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE IF NOT EXISTS mods (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        profile_id TEXT NOT NULL REFERENCES profiles(id) ON DELETE CASCADE,
        content_type TEXT NOT NULL DEFAULT 'mod',
        file_name TEXT NOT NULL,
        enabled INTEGER NOT NULL DEFAULT 1,
        provider TEXT,
        project_id TEXT,
        version_id TEXT,
        title TEXT,
        version_number TEXT,
        author TEXT,
        icon_url TEXT,
        description TEXT,
        sha1 TEXT,
        sha512 TEXT,
        size INTEGER,
        game_versions TEXT NOT NULL DEFAULT '[]',
        loaders TEXT NOT NULL DEFAULT '[]',
        dependencies TEXT NOT NULL DEFAULT '[]',
        meta TEXT NOT NULL DEFAULT '{}',
        reason TEXT NOT NULL DEFAULT 'user',
        installed_at REAL NOT NULL,
        UNIQUE(profile_id, content_type, file_name)
    );
    CREATE INDEX IF NOT EXISTS idx_mods_profile ON mods(profile_id);
    CREATE INDEX IF NOT EXISTS idx_mods_project ON mods(profile_id, project_id);
    CREATE TABLE IF NOT EXISTS accounts (
        id TEXT PRIMARY KEY,
        kind TEXT NOT NULL,
        username TEXT NOT NULL,
        uuid TEXT NOT NULL,
        skin_url TEXT,
        owns_game INTEGER NOT NULL DEFAULT 1,
        secret BLOB,
        client_id TEXT,
        added_at REAL NOT NULL,
        last_used REAL,
        active INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE IF NOT EXISTS play_sessions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        profile_id TEXT NOT NULL,
        started REAL NOT NULL,
        ended REAL,
        exit_code INTEGER
    );
    CREATE TABLE IF NOT EXISTS kv_cache (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL,
        updated REAL NOT NULL
    );
    CREATE TABLE IF NOT EXISTS java_cache (
        path TEXT PRIMARY KEY,
        mtime REAL NOT NULL,
        info TEXT NOT NULL
    );
    """,
]


class Database:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = self._open()

    # ------------------------------------------------------------------ open
    def _open(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.path), check_same_thread=False, timeout=15, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            result = conn.execute("PRAGMA quick_check").fetchone()
            if not result or result[0] != "ok":
                raise sqlite3.DatabaseError(result[0] if result else "quick_check failed")
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA synchronous=NORMAL")
            self._migrate(conn)
        except sqlite3.DatabaseError as exc:
            conn.close()
            raise DatabaseCorrupted(t("База данных лаунчера повреждена"), details=str(exc)) from exc
        return conn

    @staticmethod
    def _migrate(conn: sqlite3.Connection) -> None:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        for index in range(version, len(_MIGRATIONS)):
            log.info("Миграция базы данных до версии %d", index + 1)
            conn.executescript("BEGIN;" + _MIGRATIONS[index] + f"; PRAGMA user_version={index + 1}; COMMIT;")

    @classmethod
    def open_or_recover(cls, path: Path, backup_dir: Path) -> "Database":
        """Открыть базу; если она повреждена — отложить её и восстановить последнюю резервную копию."""
        try:
            return cls(path)
        except DatabaseCorrupted:
            log.error("База данных повреждена, пытаюсь восстановить из резервной копии")
            stamp = time.strftime("%Y%m%d-%H%M%S")
            for suffix in ("", "-wal", "-shm"):
                p = Path(str(path) + suffix)
                if p.exists():
                    p.replace(Path(str(path) + suffix + f".corrupt-{stamp}"))
            backups = sorted(backup_dir.glob("lumen-*.db"), reverse=True)
            for backup in backups:
                try:
                    shutil.copy2(backup, path)
                    db = cls(path)
                    log.warning("База восстановлена из %s", backup.name)
                    return db
                except (DatabaseCorrupted, OSError):
                    for suffix in ("", "-wal", "-shm"):
                        Path(str(path) + suffix).unlink(missing_ok=True)
            return cls(path)

    # ------------------------------------------------------------------ API
    def execute(self, sql: str, params: tuple | dict = ()) -> sqlite3.Cursor:
        with self._lock:
            return self._conn.execute(sql, params)

    def executemany(self, sql: str, seq: list) -> None:
        with self._lock:
            self._conn.executemany(sql, seq)

    def query(self, sql: str, params: tuple | dict = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(sql, params).fetchall()

    def query_one(self, sql: str, params: tuple | dict = ()) -> sqlite3.Row | None:
        with self._lock:
            return self._conn.execute(sql, params).fetchone()

    def scalar(self, sql: str, params: tuple | dict = ()) -> Any:
        row = self.query_one(sql, params)
        return row[0] if row else None

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            else:
                self._conn.execute("COMMIT")

    # ------------------------------------------------------------------ кэш
    def cache_get(self, key: str) -> tuple[str, float] | None:
        row = self.query_one("SELECT value, updated FROM kv_cache WHERE key=?", (key,))
        return (row["value"], row["updated"]) if row else None

    def cache_set(self, key: str, value: str) -> None:
        self.execute("INSERT INTO kv_cache(key, value, updated) VALUES(?,?,?) "
                     "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated=excluded.updated",
                     (key, value, time.time()))

    # ------------------------------------------------------------------ бэкапы
    def backup(self, backup_dir: Path, keep: int = 10) -> Path:
        backup_dir.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime('%Y%m%d-%H%M%S')
        target = backup_dir / f"lumen-{stamp}.db"
        n = 2
        while target.exists():
            target = backup_dir / f"lumen-{stamp}-{n}.db"
            n += 1
        with self._lock:
            dst = sqlite3.connect(str(target))
            try:
                self._conn.backup(dst)
            finally:
                dst.close()
        backups = sorted(backup_dir.glob("lumen-*.db"), reverse=True)
        for old in backups[keep:]:
            try:
                old.unlink()
            except OSError:
                pass
        return target

    def backup_if_due(self, backup_dir: Path, every_hours: float = 24, keep: int = 10) -> Path | None:
        backups = sorted(backup_dir.glob("lumen-*.db"), reverse=True)
        if backups and time.time() - backups[0].stat().st_mtime < every_hours * 3600:
            return None
        try:
            return self.backup(backup_dir, keep)
        except (sqlite3.Error, OSError):
            log.exception("Не удалось создать резервную копию базы")
            return None

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except sqlite3.Error:
                pass
            self._conn.close()
