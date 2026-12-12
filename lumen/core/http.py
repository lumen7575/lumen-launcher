"""Синхронный HTTP-клиент для API (используется из фоновых потоков).

Повторяет запросы при сетевых сбоях и ответах 429/5xx, кэширует JSON в памяти.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any
from urllib.parse import urlparse

import httpx

from ..i18n import t
from .errors import HttpStatusError, NetworkError

log = logging.getLogger(__name__)

_RETRY_STATUS = {429, 500, 502, 503, 504}


class HttpClient:
    def __init__(self, user_agent: str, timeout: float = 25.0) -> None:
        self.user_agent = user_agent
        self._client = httpx.Client(
            headers={"User-Agent": user_agent},
            timeout=httpx.Timeout(timeout, connect=12.0),
            follow_redirects=True,
            limits=httpx.Limits(max_connections=32, max_keepalive_connections=16),
        )
        self._cache: dict[str, tuple[float, Any]] = {}
        self._lock = threading.Lock()

    def close(self) -> None:
        self._client.close()

    def clear_cache(self) -> None:
        with self._lock:
            self._cache.clear()

    def request(
        self,
        method: str,
        url: str,
        *,
        params: dict | None = None,
        json: Any = None,
        data: Any = None,
        headers: dict | None = None,
        retries: int = 2,
        ok_status: tuple[int, ...] = (200,),
        timeout: float | None = None,
    ) -> httpx.Response:
        host = urlparse(url).netloc or url
        last_exc: Exception | None = None
        for attempt in range(retries + 1):
            try:
                kwargs: dict[str, Any] = {"params": params, "headers": headers}
                if json is not None:
                    kwargs["json"] = json
                if data is not None:
                    kwargs["data"] = data
                if timeout is not None:
                    kwargs["timeout"] = timeout
                resp = self._client.request(method, url, **kwargs)
            except httpx.TransportError as exc:
                last_exc = exc
                log.warning("HTTP %s %s: %s (попытка %d)", method, url, exc, attempt + 1)
                if attempt < retries:
                    time.sleep(min(6.0, 0.6 * (2 ** attempt)))
                    continue
                raise NetworkError(
                    t("Не удалось подключиться к {host}. Проверьте подключение к интернету.", host=host),
                    details=str(exc),
                ) from exc
            if resp.status_code in ok_status:
                return resp
            if resp.status_code in _RETRY_STATUS and attempt < retries:
                delay = min(10.0, 0.8 * (2 ** attempt))
                retry_after = resp.headers.get("Retry-After")
                if retry_after and retry_after.isdigit():
                    delay = min(15.0, float(retry_after))
                log.warning("HTTP %s %s -> %s, повтор через %.1f с", method, url, resp.status_code, delay)
                time.sleep(delay)
                continue
            raise HttpStatusError(url, resp.status_code, resp.text[:4000])
        raise NetworkError(t("Не удалось выполнить запрос к {host}", host=host), details=str(last_exc))

    def get_json(self, url: str, *, params: dict | None = None, headers: dict | None = None,
                 cache_ttl: float = 0, retries: int = 2) -> Any:
        key = None
        if cache_ttl > 0:
            key = url + "?" + repr(sorted((params or {}).items())) + repr(sorted((headers or {}).items()))
            with self._lock:
                hit = self._cache.get(key)
                if hit and hit[0] > time.monotonic():
                    return hit[1]
        resp = self.request("GET", url, params=params, headers=headers, retries=retries)
        try:
            value = resp.json()
        except ValueError as exc:
            raise NetworkError(t("Сервер вернул некорректный ответ"), details=resp.text[:500]) from exc
        if key is not None:
            with self._lock:
                self._cache[key] = (time.monotonic() + cache_ttl, value)
        return value

    def post_json(self, url: str, payload: Any = None, *, data: Any = None, headers: dict | None = None,
                  retries: int = 1, ok_status: tuple[int, ...] = (200,)) -> Any:
        resp = self.request("POST", url, json=payload, data=data, headers=headers, retries=retries,
                            ok_status=ok_status)
        if not resp.content:
            return None
        try:
            return resp.json()
        except ValueError as exc:
            raise NetworkError(t("Сервер вернул некорректный ответ"), details=resp.text[:500]) from exc

    def get_text(self, url: str, *, headers: dict | None = None, cache_ttl: float = 0) -> str:
        if cache_ttl > 0:
            with self._lock:
                hit = self._cache.get("text:" + url)
                if hit and hit[0] > time.monotonic():
                    return hit[1]
        text = self.request("GET", url, headers=headers).text
        if cache_ttl > 0:
            with self._lock:
                self._cache["text:" + url] = (time.monotonic() + cache_ttl, text)
        return text

    def get_bytes(self, url: str, *, headers: dict | None = None, max_size: int = 32 * 1024 * 1024) -> bytes:
        resp = self.request("GET", url, headers=headers)
        if len(resp.content) > max_size:
            raise NetworkError(t("Ответ сервера слишком большой"))
        return resp.content
