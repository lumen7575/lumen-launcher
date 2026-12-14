"""Менеджер загрузок.

Работает в отдельном потоке с собственным циклом asyncio:

* параллельная загрузка с ограничением числа одновременных соединений (меняется на лету);
* ограничение скорости (token bucket, общее на все загрузки);
* пауза/возобновление пакета: незавершённые файлы остаются в ``*.part`` и докачиваются через HTTP Range;
* отмена с удалением временных файлов;
* повторы с экспоненциальной задержкой и запасными адресами (mirrors);
* проверка размера и SHA-1/SHA-512 (хэш считается во время загрузки);
* уже существующие корректные файлы не скачиваются повторно;
* один и тот же файл, запрошенный двумя пакетами одновременно, качается один раз.
"""
from __future__ import annotations

import asyncio
import functools
import hashlib
import itertools
import logging
import os
import threading
import time
from collections import deque
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

import httpx

from ..core.errors import DownloadError, OperationCancelled
from ..core.hashing import verify_file
from ..i18n import t

log = logging.getLogger(__name__)

CHUNK_SIZE = 64 * 1024


async def _to_thread(fn, *args, **kwargs):
    """asyncio.to_thread — с Python 3.9; сборка для Windows 7 работает на 3.8."""
    if hasattr(asyncio, "to_thread"):
        return await asyncio.to_thread(fn, *args, **kwargs)
    return await asyncio.get_running_loop().run_in_executor(None, functools.partial(fn, *args, **kwargs))


@dataclass
class FileSpec:
    url: str | list[str]
    dest: Path
    sha1: str | None = None
    sha512: str | None = None
    size: int | None = None
    label: str | None = None
    optional: bool = False  # ошибка загрузки такого файла не проваливает весь пакет
    sha256: str | None = None

    @property
    def urls(self) -> list[str]:
        return [self.url] if isinstance(self.url, str) else [u for u in self.url if u]

    @property
    def name(self) -> str:
        return self.label or Path(self.dest).name


class BatchState(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    PAUSED = "paused"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class _Paused(Exception):
    pass


class _Fatal(Exception):
    """Ошибка, при которой повтор с того же адреса бессмыслен (404 и т.п.)."""


class _Retryable(Exception):
    pass


class DownloadBatch:
    """Набор файлов, скачиваемых как одно целое. Методы управления потокобезопасны."""

    _ids = itertools.count(1)

    def __init__(self, manager: "DownloadManager", title: str, files: list[FileSpec]) -> None:
        self.id = next(self._ids)
        self.title = title
        self.files = list(files)
        self.state = BatchState.QUEUED
        self.files_total = len(self.files)
        self.files_done = 0
        self.files_skipped = 0
        self.total_bytes = sum(f.size or 0 for f in self.files)
        self.done_bytes = 0
        self.net_bytes = 0
        self.failed: list[tuple[FileSpec, str]] = []
        self.current = ""
        self.created = time.time()
        self.started: float | None = None
        self.finished: float | None = None
        self._manager = manager
        self._samples: deque[tuple[float, int]] = deque()
        self._file_bytes: dict[str, int] = {}
        self._paused = False
        self._cancelled = False
        self._resume_event: asyncio.Event | None = None
        self._tasks: list[asyncio.Task] = []
        self._done = threading.Event()

    # ---- управление (из любого потока) ----
    def pause(self) -> None:
        self._manager._call(self._do_pause)

    def resume(self) -> None:
        self._manager._call(self._do_resume)

    def cancel(self) -> None:
        self._manager._call(self._do_cancel)

    def wait(self, timeout: float | None = None) -> bool:
        return self._done.wait(timeout)

    def raise_for_state(self) -> None:
        if self.state == BatchState.CANCELLED:
            raise OperationCancelled()
        if self.state == BatchState.FAILED:
            names = ", ".join(spec.name for spec, _ in self.failed[:3])
            more = len(self.failed) - 3
            if more > 0:
                names += t(" и ещё {n}", n=more)
            first_error = self.failed[0][1] if self.failed else ""
            raise DownloadError(
                t("Не удалось скачать файлы ({count}): {names}", count=len(self.failed), names=names),
                details=first_error,
            )

    # ---- статистика ----
    @property
    def is_finished(self) -> bool:
        return self.state in (BatchState.COMPLETED, BatchState.FAILED, BatchState.CANCELLED)

    @property
    def speed(self) -> float:
        if self.state != BatchState.RUNNING:
            return 0.0
        now = time.monotonic()
        window = 3.0
        base = None
        for ts, value in self._samples:
            if ts >= now - window:
                base = (ts, value)
                break
        if base is None:
            return 0.0
        span = max(0.5, now - base[0])
        return max(0.0, (self.net_bytes - base[1]) / span)

    @property
    def eta(self) -> float | None:
        speed = self.speed
        if speed <= 0 or not self.total_bytes:
            return None
        return max(0.0, (self.total_bytes - self.done_bytes) / speed)

    @property
    def progress(self) -> float:
        if self.total_bytes > 0:
            return min(1.0, self.done_bytes / self.total_bytes)
        if self.files_total:
            return min(1.0, self.files_done / self.files_total)
        return 1.0 if self.is_finished else 0.0

    # ---- внутреннее (цикл asyncio) ----
    def _do_pause(self) -> None:
        if self.is_finished or self._cancelled:
            return
        self._paused = True
        self.state = BatchState.PAUSED
        if self._resume_event is not None:
            self._resume_event.clear()

    def _do_resume(self) -> None:
        if self.is_finished:
            return
        self._paused = False
        if self.state == BatchState.PAUSED:
            self.state = BatchState.RUNNING if self.started else BatchState.QUEUED
        if self._resume_event is not None:
            self._resume_event.set()

    def _do_cancel(self) -> None:
        if self.is_finished:
            return
        self._cancelled = True
        self._paused = False
        if self._resume_event is not None:
            self._resume_event.set()
        for task in self._tasks:
            task.cancel()

    def _set_file_bytes(self, key: str, value: int) -> None:
        old = self._file_bytes.get(key, 0)
        self._file_bytes[key] = value
        self.done_bytes += value - old

    def _add_net(self, key: str, n: int) -> None:
        self._file_bytes[key] = self._file_bytes.get(key, 0) + n
        self.done_bytes += n
        self.net_bytes += n
        now = time.monotonic()
        if not self._samples or now - self._samples[-1][0] >= 0.1:
            self._samples.append((now, self.net_bytes))
            while self._samples and self._samples[0][0] < now - 5.0:
                self._samples.popleft()


class _Slots:
    """Семафор с изменяемым лимитом (FIFO)."""

    def __init__(self, limit: int) -> None:
        self.limit = max(1, limit)
        self.active = 0
        self._waiters: deque[asyncio.Future] = deque()

    async def acquire(self) -> None:
        if self.active < self.limit and not self._waiters:
            self.active += 1
            return
        fut = asyncio.get_running_loop().create_future()
        self._waiters.append(fut)
        try:
            await fut
        except asyncio.CancelledError:
            if fut.done() and not fut.cancelled():
                self.release()  # слот уже выдан — вернуть
            else:
                try:
                    self._waiters.remove(fut)
                except ValueError:
                    pass
            raise

    def release(self) -> None:
        self.active = max(0, self.active - 1)
        self._wake()

    def set_limit(self, limit: int) -> None:
        self.limit = max(1, limit)
        self._wake()

    def _wake(self) -> None:
        while self._waiters and self.active < self.limit:
            fut = self._waiters.popleft()
            if not fut.done():
                self.active += 1
                fut.set_result(True)


class _RateLimiter:
    """Общий ограничитель скорости (байт/с); 0 — без ограничения."""

    BURST_SECONDS = 0.25

    def __init__(self, rate: int) -> None:
        self.rate = max(0, rate)
        self._tokens = 0.0
        self._last = time.monotonic()

    def set_rate(self, rate: int) -> None:
        self.rate = max(0, rate)
        self._tokens = 0.0
        self._last = time.monotonic()

    async def consume(self, n: int) -> None:
        if self.rate <= 0:
            return
        now = time.monotonic()
        self._tokens = min(self.rate * self.BURST_SECONDS, self._tokens + (now - self._last) * self.rate)
        self._last = now
        self._tokens -= n
        if self._tokens < 0:
            await asyncio.sleep(-self._tokens / self.rate)


def _hash_into(path: Path, hashers: dict[str, "hashlib._Hash"]) -> None:
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            for h in hashers.values():
                h.update(chunk)


class DownloadManager:
    def __init__(self, user_agent: str, max_parallel: int = 8, speed_limit: int = 0, retries: int = 3) -> None:
        self._ua = user_agent
        self._max_parallel = max(1, int(max_parallel))
        self._speed_limit = max(0, int(speed_limit))
        self._retries = max(0, int(retries))
        self._loop = asyncio.new_event_loop()
        self._ready = threading.Event()
        self._batches: set[DownloadBatch] = set()
        self._inflight: dict[str, asyncio.Future] = {}
        self._closed = False
        self._thread = threading.Thread(target=self._thread_main, name="DownloadManager", daemon=True)
        self._thread.start()
        self._ready.wait(10)

    # ---------------------------------------------------------------- поток
    def _thread_main(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._slots = _Slots(self._max_parallel)
        self._limiter = _RateLimiter(self._speed_limit)
        self._client = httpx.AsyncClient(
            headers={"User-Agent": self._ua, "Accept-Encoding": "identity"},
            timeout=httpx.Timeout(30.0, connect=15.0),
            follow_redirects=True,
            limits=httpx.Limits(max_connections=64, max_keepalive_connections=32),
        )
        self._ready.set()
        try:
            self._loop.run_forever()
        finally:
            try:
                pending = [t_ for t_ in asyncio.all_tasks(self._loop) if not t_.done()]
                for task in pending:
                    task.cancel()
                if pending:
                    self._loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
                self._loop.run_until_complete(self._client.aclose())
            finally:
                self._loop.close()

    def _call(self, fn, *args) -> None:
        if not self._closed:
            self._loop.call_soon_threadsafe(fn, *args)

    # ---------------------------------------------------------------- API
    @property
    def max_parallel(self) -> int:
        return self._max_parallel

    def set_max_parallel(self, n: int) -> None:
        self._max_parallel = max(1, int(n))
        self._call(self._slots.set_limit, self._max_parallel)

    def set_speed_limit(self, bytes_per_sec: int) -> None:
        self._speed_limit = max(0, int(bytes_per_sec))
        self._call(self._limiter.set_rate, self._speed_limit)

    def set_retries(self, n: int) -> None:
        self._retries = max(0, int(n))

    def submit(self, files: list[FileSpec], title: str = "") -> DownloadBatch:
        if self._closed:
            raise DownloadError(t("Менеджер загрузок остановлен"))
        batch = DownloadBatch(self, title, files)
        self._batches.add(batch)
        asyncio.run_coroutine_threadsafe(self._run_batch(batch), self._loop)
        return batch

    def download(self, files: list[FileSpec], title: str = "",
                 cancel_event: threading.Event | None = None) -> DownloadBatch:
        """Скачать файлы и дождаться завершения (вызывать из фонового потока)."""
        batch = self.submit(files, title)
        while not batch.wait(0.2):
            if cancel_event is not None and cancel_event.is_set():
                batch.cancel()
        batch.raise_for_state()
        return batch

    def active_speed(self) -> float:
        return sum(b.speed for b in list(self._batches))

    def shutdown(self, timeout: float = 5.0) -> None:
        if self._closed:
            return
        for batch in list(self._batches):
            batch.cancel()
        self._closed = True
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(timeout)

    # ---------------------------------------------------------------- логика
    async def _run_batch(self, batch: DownloadBatch) -> None:
        batch._resume_event = asyncio.Event()
        if batch._paused:
            batch._resume_event.clear()
        else:
            batch._resume_event.set()
        try:
            if batch._cancelled:
                batch.state = BatchState.CANCELLED
                return
            batch.started = time.time()
            if not batch._paused:
                batch.state = BatchState.RUNNING
            batch._tasks = [asyncio.create_task(self._process(batch, spec)) for spec in batch.files]
            if batch._cancelled:  # отмена пришла во время создания задач
                for task in batch._tasks:
                    task.cancel()
            await asyncio.gather(*batch._tasks, return_exceptions=True)
            if batch._cancelled:
                batch.state = BatchState.CANCELLED
            elif batch.failed:
                batch.state = BatchState.FAILED
            else:
                batch.state = BatchState.COMPLETED
        except Exception as exc:  # pragma: no cover - защита от ошибок в самом менеджере
            log.exception("Ошибка пакета загрузок %s", batch.title)
            batch.failed.append((FileSpec("", Path("?")), str(exc)))
            batch.state = BatchState.FAILED
        finally:
            batch.finished = time.time()
            batch._tasks = []
            self._batches.discard(batch)
            batch._done.set()
            log.info("Загрузка '%s': %s, файлов %d (пропущено %d), сеть %d байт",
                     batch.title, batch.state.value, batch.files_total, batch.files_skipped, batch.net_bytes)

    async def _wait_if_paused(self, batch: DownloadBatch) -> None:
        while batch._paused and not batch._cancelled:
            assert batch._resume_event is not None
            await batch._resume_event.wait()
        if batch._cancelled:
            raise asyncio.CancelledError()

    async def _existing_ok(self, spec: FileSpec, dest: Path) -> bool:
        try:
            st = dest.stat()
        except OSError:
            return False
        if not dest.is_file():
            return False
        if spec.size is not None and st.st_size != spec.size:
            return False
        if spec.sha1 or spec.sha512 or spec.sha256:
            return await _to_thread(verify_file, dest, size=spec.size, sha1=spec.sha1, sha512=spec.sha512,
                                           sha256=spec.sha256)
        return True

    async def _process(self, batch: DownloadBatch, spec: FileSpec) -> None:
        dest = Path(spec.dest)
        key = os.path.normcase(str(dest.absolute()))
        try:
            while True:
                if await self._existing_ok(spec, dest):
                    size = spec.size if spec.size is not None else dest.stat().st_size
                    if spec.size is None:
                        batch.total_bytes += size
                    batch._set_file_bytes(key, size)
                    batch.files_done += 1
                    batch.files_skipped += 1
                    return
                other = self._inflight.get(key)
                if other is None:
                    break
                await asyncio.shield(other)  # файл уже качает другой пакет — ждём и перепроверяем
            fut = self._loop.create_future()
            self._inflight[key] = fut
            try:
                await self._download_with_retries(batch, spec, dest, key)
            finally:
                self._inflight.pop(key, None)
                if not fut.done():
                    fut.set_result(True)
            batch.files_done += 1
        except asyncio.CancelledError:
            part = dest.with_name(dest.name + ".part")
            if batch._cancelled:
                try:
                    part.unlink(missing_ok=True)
                except OSError:
                    pass
            raise
        except Exception as exc:
            message = str(exc) or exc.__class__.__name__
            if spec.optional:
                log.info("Необязательный файл %s не скачан: %s", spec.name, message)
                batch._set_file_bytes(key, spec.size or 0)
                batch.files_done += 1
                batch.files_skipped += 1
                return
            batch.failed.append((spec, message))
            log.warning("Не удалось скачать %s: %s", spec.name, message)

    async def _download_with_retries(self, batch: DownloadBatch, spec: FileSpec, dest: Path, key: str) -> None:
        urls = spec.urls
        if not urls:
            raise DownloadError(t("Нет адреса для загрузки {name}", name=spec.name))
        fatal: set[str] = set()
        last_error = ""
        for attempt in range(self._retries + 1):
            for url in urls:
                if url in fatal:
                    continue
                while True:
                    await self._wait_if_paused(batch)
                    await self._slots.acquire()
                    try:
                        batch.current = spec.name
                        await self._fetch(batch, spec, dest, url, key)
                        return
                    except _Paused:
                        continue
                    except _Fatal as exc:
                        fatal.add(url)
                        last_error = str(exc)
                        break
                    except (httpx.HTTPError, _Retryable, OSError) as exc:
                        last_error = str(exc) or exc.__class__.__name__
                        log.debug("Повтор %s (%s): %s", spec.name, attempt + 1, last_error)
                        break
                    finally:
                        self._slots.release()
            if len(fatal) == len(urls):
                break
            if attempt < self._retries:
                await asyncio.sleep(min(8.0, 0.75 * (2 ** attempt)))
        batch._set_file_bytes(key, 0)
        raise DownloadError(t("{name}: {error}", name=spec.name, error=last_error or t("ошибка загрузки")))

    async def _fetch(self, batch: DownloadBatch, spec: FileSpec, dest: Path, url: str, key: str) -> None:
        dest.parent.mkdir(parents=True, exist_ok=True)
        part = dest.with_name(dest.name + ".part")
        offset = part.stat().st_size if part.exists() else 0
        if spec.size is not None and offset >= spec.size:
            part.unlink(missing_ok=True)
            offset = 0
        hashers: dict[str, "hashlib._Hash"] = {}
        if spec.sha1:
            hashers["sha1"] = hashlib.sha1()
        if spec.sha512:
            hashers["sha512"] = hashlib.sha512()
        if spec.sha256:
            hashers["sha256"] = hashlib.sha256()
        headers = {"Range": f"bytes={offset}-"} if offset > 0 else {}

        async with self._client.stream("GET", url, headers=headers) as resp:
            status = resp.status_code
            if status == 416:
                part.unlink(missing_ok=True)
                batch._set_file_bytes(key, 0)
                raise _Retryable("HTTP 416")
            if status in (400, 401, 403, 404, 410):
                raise _Fatal(f"HTTP {status}")
            if status >= 400:
                raise _Retryable(f"HTTP {status}")
            if offset > 0 and status == 206:
                mode = "ab"
                if hashers:
                    await _to_thread(_hash_into, part, hashers)
            else:
                offset = 0
                mode = "wb"
            batch._set_file_bytes(key, offset)
            encoded = resp.headers.get("Content-Encoding", "identity").lower() not in ("", "identity")
            if spec.size is None and not encoded:
                length = resp.headers.get("Content-Length")
                if length and length.isdigit():
                    batch.total_bytes += offset + int(length)
                    spec.size = offset + int(length)
            received = offset
            with open(part, mode) as fh:
                async for chunk in resp.aiter_bytes(CHUNK_SIZE):
                    if batch._cancelled:
                        raise asyncio.CancelledError()
                    if batch._paused:
                        raise _Paused()
                    fh.write(chunk)
                    for h in hashers.values():
                        h.update(chunk)
                    received += len(chunk)
                    batch._add_net(key, len(chunk))
                    if spec.size is not None and received > spec.size:
                        break
                    await self._limiter.consume(len(chunk))

        def _bad(reason: str) -> _Retryable:
            part.unlink(missing_ok=True)
            batch._set_file_bytes(key, 0)
            return _Retryable(reason)

        if spec.size is not None and received != spec.size:
            if received < spec.size:
                raise _Retryable(t("соединение прервано"))  # .part остаётся — докачаем
            raise _bad(t("размер не совпадает"))
        if "sha1" in hashers and hashers["sha1"].hexdigest() != spec.sha1.lower():
            raise _bad(t("контрольная сумма SHA-1 не совпадает"))
        if "sha512" in hashers and hashers["sha512"].hexdigest() != spec.sha512.lower():
            raise _bad(t("контрольная сумма SHA-512 не совпадает"))
        if "sha256" in hashers and hashers["sha256"].hexdigest() != spec.sha256.lower():
            raise _bad(t("контрольная сумма SHA-256 не совпадает"))
        os.replace(part, dest)
