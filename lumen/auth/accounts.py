"""Аккаунты: вход Microsoft, хранение (токены зашифрованы, см. secure_store), обновление токенов,
офлайн-режим для ранее авторизованных аккаунтов и демо-режим."""
from __future__ import annotations

import logging
import re
import threading
import time
from dataclasses import dataclass
from typing import Callable

from ..core.errors import AuthError, NetworkError
from ..core.http import HttpClient
from ..core.utils import offline_uuid
from ..db.database import Database
from ..i18n import t
from ..launch.launcher import LaunchIdentity
from ..settings.settings import Settings
from .elyby import ElyByAuth, ElySession
from .microsoft import DeviceCode, MicrosoftAuth, MinecraftSession
from .secure_store import decrypt_json, encrypt_json

KIND_NAMES = {"msa": "Microsoft", "elyby": "Ely.by", "offline": "Офлайн"}

log = logging.getLogger(__name__)

DEMO_NAME = "Player"
OFFLINE_NAME_RE = re.compile(r"[A-Za-z0-9_]{3,16}")


@dataclass
class Account:
    id: str
    kind: str
    username: str
    uuid: str
    skin_url: str | None
    owns_game: bool
    client_id: str
    added_at: float
    last_used: float | None
    active: bool

    @classmethod
    def from_row(cls, row) -> "Account":
        return cls(row["id"], row["kind"], row["username"], row["uuid"], row["skin_url"], bool(row["owns_game"]),
                   row["client_id"] or "", row["added_at"], row["last_used"], bool(row["active"]))


class AccountManager:
    def __init__(self, db: Database, http: HttpClient, settings: Settings) -> None:
        self.db = db
        self.http = http
        self.settings = settings
        self._listeners: list[Callable[[], None]] = []
        self._lock = threading.Lock()

    def add_listener(self, fn: Callable[[], None]) -> None:
        self._listeners.append(fn)

    def _emit(self) -> None:
        for fn in list(self._listeners):
            try:
                fn()
            except Exception:  # pragma: no cover
                log.exception("Ошибка обработчика аккаунтов")

    # ------------------------------------------------------------------ список
    def list(self) -> list[Account]:
        return [Account.from_row(r) for r in self.db.query("SELECT * FROM accounts ORDER BY added_at")]

    def active(self) -> Account | None:
        row = self.db.query_one("SELECT * FROM accounts WHERE active=1")
        return Account.from_row(row) if row else None

    def set_active(self, account_id: str) -> None:
        with self.db.transaction() as conn:
            conn.execute("UPDATE accounts SET active=0")
            conn.execute("UPDATE accounts SET active=1 WHERE id=?", (account_id,))
        self._emit()

    def remove(self, account_id: str) -> None:
        was_active = self.db.scalar("SELECT active FROM accounts WHERE id=?", (account_id,))
        self.db.execute("DELETE FROM accounts WHERE id=?", (account_id,))
        if was_active:
            row = self.db.query_one("SELECT id FROM accounts ORDER BY last_used DESC LIMIT 1")
            if row:
                self.set_active(row["id"])
        self._emit()

    # ------------------------------------------------------------------ вход
    @property
    def client_id(self) -> str:
        return (self.settings.get("msa_client_id") or "").strip()

    def can_login(self) -> bool:
        return bool(self.client_id)

    def begin_login(self) -> tuple[MicrosoftAuth, DeviceCode]:
        auth = MicrosoftAuth(self.http, self.client_id)
        return auth, auth.start_device_flow()

    def complete_login(self, auth: MicrosoftAuth, code: DeviceCode, cancel: threading.Event | None = None) -> Account:
        tokens = auth.poll_device_flow(code, cancel)
        session = auth.login_minecraft(tokens)
        return self._store(session, auth.client_id)

    def _store(self, session: MinecraftSession, client_id: str) -> Account:
        account_id = session.uuid or f"demo-{session.xuid or int(time.time())}"
        secret = encrypt_json({"refresh_token": session.refresh_token, "access_token": session.access_token,
                               "expires_at": session.expires_at, "xuid": session.xuid})
        now = time.time()
        with self._lock:
            self.db.execute(
                "INSERT INTO accounts(id, kind, username, uuid, skin_url, owns_game, secret, client_id, added_at, "
                "last_used, active) VALUES(?,?,?,?,?,?,?,?,?,?,0) ON CONFLICT(id) DO UPDATE SET "
                "username=excluded.username, skin_url=excluded.skin_url, owns_game=excluded.owns_game, "
                "secret=excluded.secret, client_id=excluded.client_id, last_used=excluded.last_used",
                (account_id, "msa", session.username or DEMO_NAME,
                 session.uuid or offline_uuid(session.username or DEMO_NAME), session.skin_url,
                 int(session.owns_game), secret, client_id, now, now))
            self.set_active(account_id)
        log.info("Вход выполнен: %s (лицензия: %s)", session.username, session.owns_game)
        row = self.db.query_one("SELECT * FROM accounts WHERE id=?", (account_id,))
        return Account.from_row(row)

    # ------------------------------------------------------------------ офлайн
    def add_offline(self, username: str) -> Account:
        """Офлайн-аккаунт: только имя, без входа. Сетевая игра на лицензионных серверах недоступна."""
        name = (username or "").strip()
        if not OFFLINE_NAME_RE.fullmatch(name):
            raise AuthError(t("Имя должно быть от 3 до 16 символов: латинские буквы, цифры и «_»"))
        uuid = offline_uuid(name)
        account_id = f"offline-{uuid}"
        now = time.time()
        with self._lock:
            self.db.execute(
                "INSERT INTO accounts(id, kind, username, uuid, skin_url, owns_game, secret, client_id, added_at, "
                "last_used, active) VALUES(?,?,?,?,?,?,?,?,?,?,0) ON CONFLICT(id) DO UPDATE SET "
                "last_used=excluded.last_used",
                (account_id, "offline", name, uuid, None, 1, None, "", now, now))
            self.set_active(account_id)
        log.info("Добавлен офлайн-аккаунт %s", name)
        row = self.db.query_one("SELECT * FROM accounts WHERE id=?", (account_id,))
        return Account.from_row(row)

    # ------------------------------------------------------------------ Ely.by
    def add_elyby(self, login: str, password: str, totp: str | None = None) -> Account:
        """Войти в Ely.by. Пароль используется один раз и нигде не сохраняется."""
        session = ElyByAuth(self.http).authenticate(login, password, totp)
        return self._store_elyby(session)

    def _store_elyby(self, session: ElySession) -> Account:
        account_id = f"elyby-{session.uuid}"
        secret = encrypt_json({"access_token": session.access_token, "client_token": session.client_token})
        now = time.time()
        with self._lock:
            self.db.execute(
                "INSERT INTO accounts(id, kind, username, uuid, skin_url, owns_game, secret, client_id, added_at, "
                "last_used, active) VALUES(?,?,?,?,?,?,?,?,?,?,0) ON CONFLICT(id) DO UPDATE SET "
                "username=excluded.username, skin_url=excluded.skin_url, secret=excluded.secret, "
                "last_used=excluded.last_used",
                (account_id, "elyby", session.username, session.uuid, session.skin_url, 1, secret, "", now, now))
            self.set_active(account_id)
        log.info("Вход Ely.by выполнен: %s", session.username)
        return Account.from_row(self.db.query_one("SELECT * FROM accounts WHERE id=?", (account_id,)))

    def _elyby_identity(self, account: Account, allow_offline: bool) -> tuple[LaunchIdentity, str | None]:
        row = self.db.query_one("SELECT secret FROM accounts WHERE id=?", (account.id,))
        secret = decrypt_json(row["secret"] if row else None)
        access, client = secret.get("access_token", ""), secret.get("client_token", "")
        auth = ElyByAuth(self.http)
        try:
            if not access or not auth.validate(access):
                session = auth.refresh(access, client)
                account = self._store_elyby(session)
                access = session.access_token
        except NetworkError:
            if not allow_offline:
                raise
            log.warning("Ely.by недоступен — офлайн-режим для %s", account.username)
            return (LaunchIdentity(account.username, account.uuid, access or "0", offline=True, auth_server="elyby"),
                    t("Нет связи с Ely.by — игра запущена в офлайн-режиме (скин и серверы Ely.by недоступны)"))
        self.db.execute("UPDATE accounts SET last_used=? WHERE id=?", (time.time(), account.id))
        return LaunchIdentity(account.username, account.uuid, access, auth_server="elyby"), None

    # ------------------------------------------------------------------ запуск
    @staticmethod
    def demo_identity() -> LaunchIdentity:
        return LaunchIdentity(DEMO_NAME, offline_uuid(DEMO_NAME), "0", demo=True)

    def identity_for_launch(self, account: Account, *, allow_offline: bool = True) -> tuple[LaunchIdentity, str | None]:
        """Вернуть данные для запуска и предупреждение (например, об офлайн-режиме)."""
        if account.kind == "offline":
            self.db.execute("UPDATE accounts SET last_used=? WHERE id=?", (time.time(), account.id))
            return LaunchIdentity(account.username, account.uuid, "0", offline=True), None
        if account.kind == "elyby":
            return self._elyby_identity(account, allow_offline)
        row = self.db.query_one("SELECT secret FROM accounts WHERE id=?", (account.id,))
        secret = decrypt_json(row["secret"] if row else None)
        access = secret.get("access_token", "")
        expires_at = float(secret.get("expires_at", 0))
        xuid = secret.get("xuid", "")
        warning = None
        if not access or expires_at - 600 < time.time():
            try:
                auth = MicrosoftAuth(self.http, account.client_id or self.client_id)
                tokens = auth.refresh(secret.get("refresh_token", ""))
                session = auth.login_minecraft(tokens)
                account = self._store(session, auth.client_id)
                access, xuid = session.access_token, session.xuid
            except NetworkError:
                if not allow_offline:
                    raise
                warning = t("Нет связи с серверами Microsoft — игра запущена в офлайн-режиме "
                            "(одиночная игра доступна, сетевая — нет)")
                log.warning("Офлайн-режим для %s", account.username)
                return LaunchIdentity(account.username, account.uuid, access or "0", demo=not account.owns_game,
                                      offline=True, xuid=xuid, client_id=account.client_id), warning
        self.db.execute("UPDATE accounts SET last_used=? WHERE id=?", (time.time(), account.id))
        if not account.owns_game:
            warning = t("На этом аккаунте нет лицензии Minecraft — запускается демо-версия")
        return LaunchIdentity(account.username, account.uuid, access, demo=not account.owns_game, xuid=xuid,
                              client_id=account.client_id), warning

    def require_active(self) -> Account:
        account = self.active()
        if account is None:
            raise AuthError(t("Войдите в аккаунт Microsoft или запустите демо-режим"))
        return account
