"""Общие фикстуры тестов: локальный HTTP-сервер с поддержкой Range и сбоев."""
from __future__ import annotations

import hashlib
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import lumen  # noqa: E402,F401 — до тестов, которые сами импортируют PySide6 (сборка для Windows 7: Qt 5)


class FileServer:
    """Мини-сервер: отдаёт байты по путям, умеет Range, сбои и медленную отдачу."""

    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}
        self.fail_times: dict[str, int] = {}
        self.slow: dict[str, float] = {}
        self.hits: dict[str, int] = {}
        self.range_requests: list[tuple[str, str]] = []
        server = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):  # тишина в выводе тестов
                pass

            def do_GET(self):  # noqa: N802
                path = self.path.split("?")[0]
                server.hits[path] = server.hits.get(path, 0) + 1
                if server.fail_times.get(path, 0) > 0:
                    server.fail_times[path] -= 1
                    self.send_response(503)
                    self.end_headers()
                    return
                data = server.files.get(path)
                if data is None:
                    self.send_response(404)
                    self.end_headers()
                    return
                start = 0
                rng = self.headers.get("Range")
                if rng and rng.startswith("bytes="):
                    server.range_requests.append((path, rng))
                    start = int(rng[6:].split("-")[0])
                    if start >= len(data):
                        self.send_response(416)
                        self.end_headers()
                        return
                    self.send_response(206)
                    self.send_header("Content-Range", f"bytes {start}-{len(data) - 1}/{len(data)}")
                else:
                    self.send_response(200)
                body = data[start:]
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Accept-Ranges", "bytes")
                self.end_headers()
                delay = server.slow.get(path, 0)
                step = 16 * 1024
                try:
                    for i in range(0, len(body), step):
                        self.wfile.write(body[i:i + step])
                        if delay:
                            time.sleep(delay)
                except (ConnectionError, OSError):
                    pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def url(self, path: str) -> str:
        return f"http://127.0.0.1:{self.port}{path}"

    def add(self, path: str, data: bytes) -> str:
        self.files[path] = data
        return hashlib.sha1(data).hexdigest()

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture()
def file_server():
    server = FileServer()
    yield server
    server.close()
