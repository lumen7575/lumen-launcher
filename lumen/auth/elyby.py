"""Аккаунты Ely.by (https://ely.by) — альтернативная система авторизации со своими скинами.

Вход идёт по протоколу Yggdrasil сервера authserver.ely.by: логин (ник или e-mail) и пароль отправляются
только на сервер Ely.by один раз, лаунчер хранит лишь выданный токен (зашифрованным, см. secure_store).
Если включена двухфакторная защита, к паролю добавляется одноразовый код («пароль:код»).

Чтобы скин и серверы Ely.by работали в игре, к Java подключается authlib-injector
(``-javaagent:authlib-injector.jar=ely.by``) — см. ``AuthlibInjector``.
"""
from __future__ import annotations

import logging
import threading
import uuid as uuidlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..core.errors import AuthError, HttpStatusError, NetworkError
from ..core.http import HttpClient
from ..core.paths import AppPaths
from ..core.tasks import OperationContext
from ..downloads import FileSpec
from ..i18n import t

log = logging.getLogger(__name__)

AUTH_SERVER = "https://authserver.ely.by/auth"
INJECTOR_TARGET = "ely.by"
INJECTOR_META = "https://authlib-injector.yushi.moe/artifact/latest.json"
SKIN_URL = "https://skinsystem.ely.by/skins/{name}.png"
REGISTER_URL = "https://account.ely.by/register"


class ElyTwoFactorRequired(AuthError):
    """На аккаунте включена двухфакторная защита — нужен одноразовый код."""


@dataclass
class ElySession:
    access_token: str
    client_token: str
    uuid: str
    username: str

    @property
    def skin_url(self) -> str:
        return SKIN_URL.format(name=self.username)


class ElyByAuth:
    def __init__(self, http: HttpClient) -> None:
        self.http = http

    def _post(self, endpoint: str, payload: dict[str, Any], ok: tuple[int, ...] = (200,)) -> tuple[int, Any]:
        try:
            resp = self.http.request("POST", f"{AUTH_SERVER}/{endpoint}", json=payload, ok_status=ok + (400, 401, 403),
                                     retries=1)
        except HttpStatusError as exc:
            if exc.status == 429:
                raise AuthError(t("Слишком много попыток входа в Ely.by. Подождите минуту и попробуйте снова.")) from exc
            raise AuthError(t("Сервер Ely.by ответил ошибкой {code}", code=exc.status), details=exc.body) from exc
        try:
            data = resp.json() if resp.content else {}
        except ValueError:
            data = {}
        return resp.status_code, data

    @staticmethod
    def _error(data: dict[str, Any]) -> AuthError:
        message = str(data.get("errorMessage") or data.get("error") or "")
        low = message.lower()
        if "two factor" in low:
            return ElyTwoFactorRequired(t("На аккаунте Ely.by включена двухфакторная защита — введите код из "
                                          "приложения-аутентификатора"))
        if "invalid credentials" in low:
            return AuthError(t("Неверный логин или пароль Ely.by"))
        if "suspended" in low or "banned" in low:
            return AuthError(t("Аккаунт Ely.by заблокирован"))
        if "invalid token" in low:
            return AuthError(t("Сессия Ely.by истекла — войдите в аккаунт заново"))
        return AuthError(t("Ely.by отказал во входе: {error}", error=message or "?"))

    def authenticate(self, login: str, password: str, totp: str | None = None,
                     client_token: str | None = None) -> ElySession:
        login = (login or "").strip()
        if not login or not password:
            raise AuthError(t("Введите логин и пароль Ely.by"))
        secret = f"{password}:{totp.strip()}" if totp and totp.strip() else password
        client_token = client_token or uuidlib.uuid4().hex
        status, data = self._post("authenticate", {"username": login, "password": secret,
                                                   "clientToken": client_token, "requestUser": True})
        if status != 200:
            raise self._error(data)
        return self._session(data, client_token)

    def refresh(self, access_token: str, client_token: str) -> ElySession:
        status, data = self._post("refresh", {"accessToken": access_token, "clientToken": client_token,
                                              "requestUser": True})
        if status != 200:
            raise self._error(data)
        return self._session(data, client_token)

    def validate(self, access_token: str) -> bool:
        status, _data = self._post("validate", {"accessToken": access_token}, ok=(200, 204))
        return status in (200, 204)

    @staticmethod
    def _session(data: dict[str, Any], client_token: str) -> ElySession:
        profile = data.get("selectedProfile") or {}
        if not profile.get("id") or not profile.get("name"):
            raise AuthError(t("На аккаунте Ely.by нет игрового профиля"))
        return ElySession(access_token=data["accessToken"], client_token=data.get("clientToken") or client_token,
                          uuid=str(profile["id"]).replace("-", ""), username=str(profile["name"]))


class AuthlibInjector:
    """Скачивает authlib-injector (проверка SHA-256) — он подменяет серверы Mojang на Ely.by внутри игры."""

    def __init__(self, paths: AppPaths, http: HttpClient) -> None:
        self.paths = paths
        self.http = http
        self._lock = threading.Lock()

    @property
    def folder(self) -> Path:
        return self.paths.minecraft / "authlib-injector"

    def _local(self) -> Path | None:
        jars = sorted(self.folder.glob("authlib-injector-*.jar"), key=lambda p: p.stat().st_mtime, reverse=True)
        return jars[0] if jars else None

    def ensure(self, ctx: OperationContext) -> Path:
        with self._lock:
            try:
                meta = self.http.get_json(INJECTOR_META, cache_ttl=6 * 3600)
            except NetworkError:
                local = self._local()
                if local is not None:
                    log.info("Нет сети — используется сохранённый %s", local.name)
                    return local
                raise
            url = str(meta.get("download_url", ""))
            sha256 = str((meta.get("checksums") or {}).get("sha256", "")).lower()
            version = str(meta.get("version", "latest"))
            if not url.startswith("https://") or len(sha256) != 64:
                raise AuthError(t("Некорректные данные о версии authlib-injector"))
            target = self.folder / f"authlib-injector-{version}.jar"
            ctx.set_status(t("Подготовка authlib-injector {version}…", version=version))
            ctx.download([FileSpec(url, target, sha256=sha256, label=target.name)], "authlib-injector")
            return target

    @staticmethod
    def jvm_argument(jar: Path) -> str:
        return f"-javaagent:{jar}={INJECTOR_TARGET}"
