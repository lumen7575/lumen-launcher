"""Иерархия ошибок лаунчера.

Все ожидаемые ошибки наследуются от ``LauncherError``: их сообщение понятно пользователю
и показывается в интерфейсе. Непредвиденные исключения логируются целиком.
"""
from __future__ import annotations

from urllib.parse import urlparse

from ..i18n import t


class LauncherError(Exception):
    """Ошибка с сообщением для пользователя."""

    def __init__(self, message: str = "", *, details: str | None = None) -> None:
        super().__init__(message)
        self.message = message or t("Неизвестная ошибка")
        self.details = details

    def __str__(self) -> str:
        return self.message


class OperationCancelled(LauncherError):
    def __init__(self, message: str | None = None) -> None:
        super().__init__(message or t("Операция отменена"))


class NetworkError(LauncherError):
    pass


class HttpStatusError(NetworkError):
    def __init__(self, url: str, status: int, body: str = "") -> None:
        host = urlparse(url).netloc or url
        super().__init__(
            t("Сервер {host} ответил ошибкой {status}", host=host, status=status),
            details=body[:2000] if body else None,
        )
        self.url = url
        self.status = status
        self.body = body


class DownloadError(LauncherError):
    pass


class IntegrityError(LauncherError):
    pass


class UnsafePathError(LauncherError):
    pass


class VersionError(LauncherError):
    pass


class JavaError(LauncherError):
    pass


class AuthError(LauncherError):
    pass


class ModError(LauncherError):
    pass


class ProfileError(LauncherError):
    pass


class LaunchError(LauncherError):
    pass


class DatabaseCorrupted(LauncherError):
    pass
