"""Шифрование секретов (токенов входа).

* Windows — DPAPI: данные шифруются ключом текущего пользователя Windows, расшифровать их можно только под
  той же учётной записью на этом компьютере.
* macOS и Linux — случайный 256-битный ключ хранится в системной связке ключей (Keychain / Secret Service
  через библиотеку keyring), секреты шифруются им (HMAC-SHA256 в режиме счётчика + HMAC-тег целостности).
  Если связки ключей нет (например, Linux без Secret Service), ключ лежит в файле secrets.key в папке
  данных лаунчера с правами только для владельца.

Пароли лаунчер не хранит вообще: пароль Ely.by отправляется только на сервер Ely.by, вход Microsoft идёт
на официальной странице Microsoft.
"""
from __future__ import annotations

import ctypes
import hashlib
import hmac
import json
import logging
import os
import secrets
import threading
from pathlib import Path
from typing import Any

from ..core.errors import AuthError
from ..i18n import t

log = logging.getLogger(__name__)

_ENTROPY = b"LumenLauncher/secrets/v1"
_PREFIX_DPAPI = b"dpapi1:"
_PREFIX_KEY = b"key1:"
_PREFIX_PLAIN = b"plain1:"  # только чтение старых записей
_KEYRING_SERVICE = "LumenLauncher"
_KEYRING_USER = "secrets-key"
_UI_FORBIDDEN = 0x1

_fallback_dir: Path | None = None
_key_cache: bytes | None = None
_key_lock = threading.Lock()


def configure(data_dir: Path) -> None:
    """Папка для файла ключа на случай, если системной связки ключей нет (macOS/Linux)."""
    global _fallback_dir, _key_cache
    with _key_lock:
        if _fallback_dir != Path(data_dir):
            _fallback_dir = Path(data_dir)
            _key_cache = None


# ---------------------------------------------------------------- Windows DPAPI
if os.name == "nt":
    from ctypes import wintypes

    class _Blob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    def _blob(data: bytes) -> tuple[_Blob, Any]:
        buf = ctypes.create_string_buffer(data, len(data))
        return _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf

    _crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _crypt32.CryptProtectData.argtypes = [ctypes.POINTER(_Blob), wintypes.LPCWSTR, ctypes.POINTER(_Blob),
                                          ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_Blob)]
    _crypt32.CryptProtectData.restype = wintypes.BOOL
    _crypt32.CryptUnprotectData.argtypes = [ctypes.POINTER(_Blob), ctypes.POINTER(wintypes.LPWSTR),
                                            ctypes.POINTER(_Blob), ctypes.c_void_p, ctypes.c_void_p,
                                            wintypes.DWORD, ctypes.POINTER(_Blob)]
    _crypt32.CryptUnprotectData.restype = wintypes.BOOL
    _kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    _kernel32.LocalFree.restype = ctypes.c_void_p

    def _dpapi_protect(data: bytes) -> bytes:
        blob_in, _keep1 = _blob(data)
        entropy, _keep2 = _blob(_ENTROPY)
        blob_out = _Blob()
        if not _crypt32.CryptProtectData(ctypes.byref(blob_in), "Lumen Launcher", ctypes.byref(entropy), None,
                                         None, _UI_FORBIDDEN, ctypes.byref(blob_out)):
            raise AuthError(t("Не удалось зашифровать данные входа (код {code})", code=ctypes.get_last_error()))
        try:
            return ctypes.string_at(blob_out.pbData, blob_out.cbData)
        finally:
            _kernel32.LocalFree(ctypes.cast(blob_out.pbData, ctypes.c_void_p))

    def _dpapi_unprotect(payload: bytes) -> bytes:
        blob_in, _keep1 = _blob(payload)
        entropy, _keep2 = _blob(_ENTROPY)
        blob_out = _Blob()
        if not _crypt32.CryptUnprotectData(ctypes.byref(blob_in), None, ctypes.byref(entropy), None, None,
                                           _UI_FORBIDDEN, ctypes.byref(blob_out)):
            raise AuthError(t("Не удалось расшифровать данные входа — войдите в аккаунт заново"))
        try:
            return ctypes.string_at(blob_out.pbData, blob_out.cbData)
        finally:
            _kernel32.LocalFree(ctypes.cast(blob_out.pbData, ctypes.c_void_p))


# ---------------------------------------------------------------- ключ в связке ключей (macOS / Linux)
def _keyring_get() -> bytes | None:
    try:
        import keyring

        value = keyring.get_password(_KEYRING_SERVICE, _KEYRING_USER)
        if value is None:
            value = secrets.token_hex(32)
            keyring.set_password(_KEYRING_SERVICE, _KEYRING_USER, value)
            if keyring.get_password(_KEYRING_SERVICE, _KEYRING_USER) != value:
                return None
        return bytes.fromhex(value)
    except Exception as exc:  # noqa: BLE001 — нет пакета, нет Secret Service, отказ доступа…
        log.info("Системная связка ключей недоступна (%s) — ключ будет храниться в файле", exc)
        return None


def _file_key() -> bytes:
    folder = _fallback_dir or Path.home() / ".lumenlauncher"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "secrets.key"
    if path.exists():
        try:
            return bytes.fromhex(path.read_text(encoding="ascii").strip())
        except (OSError, ValueError) as exc:
            raise AuthError(t("Данные входа повреждены — войдите в аккаунт заново")) from exc
    key = secrets.token_bytes(32)
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="ascii") as fh:
        fh.write(key.hex())
    log.warning("Ключ шифрования данных входа сохранён в %s (доступ только владельцу)", path)
    return key


def _master_key() -> bytes:
    global _key_cache
    with _key_lock:
        if _key_cache is None:
            _key_cache = _keyring_get() or _file_key()
        return _key_cache


def _keystream(key: bytes, nonce: bytes, length: int) -> bytes:
    out = bytearray()
    counter = 0
    while len(out) < length:
        out += hmac.new(key, nonce + counter.to_bytes(8, "big"), hashlib.sha256).digest()
        counter += 1
    return bytes(out[:length])


def seal(key: bytes, data: bytes) -> bytes:
    """Зашифровать и защитить от подмены: nonce(16) + tag(32) + шифротекст."""
    enc_key = hmac.new(key, b"enc", hashlib.sha256).digest()
    mac_key = hmac.new(key, b"mac", hashlib.sha256).digest()
    nonce = secrets.token_bytes(16)
    cipher = bytes(a ^ b for a, b in zip(data, _keystream(enc_key, nonce, len(data))))
    tag = hmac.new(mac_key, nonce + cipher, hashlib.sha256).digest()
    return nonce + tag + cipher


def open_sealed(key: bytes, blob: bytes) -> bytes:
    if len(blob) < 48:
        raise AuthError(t("Данные входа повреждены — войдите в аккаунт заново"))
    enc_key = hmac.new(key, b"enc", hashlib.sha256).digest()
    mac_key = hmac.new(key, b"mac", hashlib.sha256).digest()
    nonce, tag, cipher = blob[:16], blob[16:48], blob[48:]
    if not hmac.compare_digest(tag, hmac.new(mac_key, nonce + cipher, hashlib.sha256).digest()):
        raise AuthError(t("Не удалось расшифровать данные входа — войдите в аккаунт заново"))
    return bytes(a ^ b for a, b in zip(cipher, _keystream(enc_key, nonce, len(cipher))))


# ---------------------------------------------------------------- API
def protect(data: bytes) -> bytes:
    if os.name == "nt":
        return _PREFIX_DPAPI + _dpapi_protect(data)
    return _PREFIX_KEY + seal(_master_key(), data)


def unprotect(data: bytes) -> bytes:
    if data.startswith(_PREFIX_PLAIN):
        return data[len(_PREFIX_PLAIN):]
    if data.startswith(_PREFIX_DPAPI) and os.name == "nt":
        return _dpapi_unprotect(data[len(_PREFIX_DPAPI):])
    if data.startswith(_PREFIX_KEY):
        return open_sealed(_master_key(), data[len(_PREFIX_KEY):])
    raise AuthError(t("Данные входа повреждены — войдите в аккаунт заново"))


def encrypt_json(obj: dict[str, Any]) -> bytes:
    return protect(json.dumps(obj).encode("utf-8"))


def decrypt_json(blob: bytes | None) -> dict[str, Any]:
    if not blob:
        return {}
    try:
        return json.loads(unprotect(bytes(blob)).decode("utf-8"))
    except ValueError as exc:
        raise AuthError(t("Данные входа повреждены — войдите в аккаунт заново")) from exc
