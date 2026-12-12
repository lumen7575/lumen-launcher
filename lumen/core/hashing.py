"""Хэши файлов: SHA-1/SHA-512 и отпечаток CurseForge (murmur2)."""
from __future__ import annotations

import hashlib
from pathlib import Path

_BUF = 1024 * 1024


def hash_file(path: Path | str, algo: str = "sha1") -> str:
    h = hashlib.new(algo)
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(_BUF)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def hashes_of(path: Path | str, algos: tuple[str, ...] = ("sha1", "sha512")) -> dict[str, str]:
    hashers = {a: hashlib.new(a) for a in algos}
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(_BUF)
            if not chunk:
                break
            for h in hashers.values():
                h.update(chunk)
    return {a: h.hexdigest() for a, h in hashers.items()}


def verify_file(path: Path | str, *, size: int | None = None, sha1: str | None = None,
                sha512: str | None = None, sha256: str | None = None) -> bool:
    p = Path(path)
    try:
        st = p.stat()
    except OSError:
        return False
    if size is not None and st.st_size != size:
        return False
    expected = (("sha1", sha1), ("sha512", sha512), ("sha256", sha256))
    algos = tuple(a for a, v in expected if v)
    if not algos:
        return True
    try:
        got = hashes_of(p, algos)
    except OSError:
        return False
    return all(got[a] == v.lower() for a, v in expected if v)


def murmur2(data: bytes, seed: int = 1) -> int:
    """MurmurHash2 (32 бит) — используется CurseForge для отпечатков файлов."""
    m = 0x5BD1E995
    length = len(data)
    h = (seed ^ length) & 0xFFFFFFFF
    n4 = length - (length % 4)
    mv = memoryview(data)
    for i in range(0, n4, 4):
        k = mv[i] | (mv[i + 1] << 8) | (mv[i + 2] << 16) | (mv[i + 3] << 24)
        k = (k * m) & 0xFFFFFFFF
        k ^= k >> 24
        k = (k * m) & 0xFFFFFFFF
        h = (h * m) & 0xFFFFFFFF
        h ^= k
    rest = length - n4
    if rest == 3:
        h ^= mv[n4 + 2] << 16
    if rest >= 2:
        h ^= mv[n4 + 1] << 8
    if rest >= 1:
        h ^= mv[n4]
        h = (h * m) & 0xFFFFFFFF
    h ^= h >> 13
    h = (h * m) & 0xFFFFFFFF
    h ^= h >> 15
    return h


def curseforge_fingerprint(path: Path | str) -> int:
    """Отпечаток CurseForge: murmur2 по байтам файла без пробельных символов (9, 10, 13, 32)."""
    data = Path(path).read_bytes()
    return murmur2(data.translate(None, b"\t\n\r "), seed=1)
