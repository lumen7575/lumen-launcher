"""Безопасная работа с путями и архивами.

* имена файлов из API и архивов проверяются (нет разделителей, '..', зарезервированных имён Windows);
* итоговые пути всегда проверяются на нахождение внутри целевой папки;
* распаковка ZIP защищена от zip-slip, символических ссылок и zip-бомб.
"""
from __future__ import annotations

import os
import re
import shutil
import stat
import zipfile
from pathlib import Path, PurePosixPath
from typing import Callable

from ..i18n import t
from .errors import UnsafePathError

_RESERVED = {"CON", "PRN", "AUX", "NUL"} | {f"COM{i}" for i in range(1, 10)} | {f"LPT{i}" for i in range(1, 10)}
_INVALID_CHARS = set('<>:"/\\|?*')
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")

MAX_EXTRACT_TOTAL = 8 * 1024 ** 3  # 8 ГБ на архив
MAX_EXTRACT_FILES = 200_000
MAX_RATIO = 250  # подозрительная степень сжатия для крупных файлов


def is_safe_filename(name: str) -> bool:
    if not name or name in (".", "..") or len(name) > 255:
        return False
    if any(c in _INVALID_CHARS for c in name) or _CONTROL_RE.search(name):
        return False
    if name != name.strip() or name.endswith("."):
        return False
    stem = name.split(".")[0].upper()
    return stem not in _RESERVED


def ensure_safe_filename(name: str) -> str:
    if not is_safe_filename(name):
        raise UnsafePathError(t("Недопустимое имя файла: {name}", name=repr(name)))
    return name


def sanitize_filename(name: str, fallback: str = "file") -> str:
    """Превратить произвольную строку в допустимое имя файла."""
    cleaned = "".join("_" if (c in _INVALID_CHARS or ord(c) < 32) else c for c in name)
    cleaned = cleaned.strip().rstrip(".")
    if not cleaned or cleaned in (".", ".."):
        cleaned = fallback
    if cleaned.split(".")[0].upper() in _RESERVED:
        cleaned = "_" + cleaned
    return cleaned[:200]


def _norm(path: Path | str) -> str:
    return os.path.normcase(os.path.abspath(os.path.normpath(str(path))))


def is_within(base: Path | str, target: Path | str) -> bool:
    base_n, target_n = _norm(base), _norm(target)
    try:
        return os.path.commonpath([base_n, target_n]) == base_n
    except ValueError:  # разные диски
        return False


def safe_relpath(rel: str) -> str:
    """Проверить относительный путь из архива/манифеста и вернуть его в POSIX-виде."""
    if not rel or "\x00" in rel:
        raise UnsafePathError(t("Пустой или некорректный путь в архиве"))
    rel = rel.replace("\\", "/")
    if rel.startswith("/") or re.match(r"^[A-Za-z]:", rel):
        raise UnsafePathError(t("Абсолютный путь в архиве: {path}", path=rel))
    parts = [p for p in PurePosixPath(rel).parts if p not in ("", ".")]
    if not parts:
        raise UnsafePathError(t("Пустой путь в архиве"))
    for part in parts:
        if part == ".." or not is_safe_filename(part):
            raise UnsafePathError(t("Недопустимый путь в архиве: {path}", path=rel))
    return "/".join(parts)


def safe_join(base: Path | str, *parts: str) -> Path:
    """Соединить путь и убедиться, что результат внутри base."""
    rel = safe_relpath("/".join(p.replace("\\", "/").strip("/") for p in parts if p))
    target = Path(base).joinpath(*rel.split("/"))
    if not is_within(base, target):
        raise UnsafePathError(t("Путь выходит за пределы папки: {path}", path=rel))
    return target


def _is_symlink(info: zipfile.ZipInfo) -> bool:
    mode = (info.external_attr >> 16) & 0xFFFF
    return stat.S_ISLNK(mode)


def safe_extract_zip(
    zip_path: Path | str,
    dest: Path | str,
    *,
    prefix: str | None = None,
    exclude: Callable[[str], bool] | None = None,
    max_total: int = MAX_EXTRACT_TOTAL,
    overwrite: bool = True,
) -> list[Path]:
    """Безопасно распаковать архив (или только его подпапку ``prefix``) в dest.

    Возвращает список распакованных файлов.
    """
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    extracted: list[Path] = []
    total = 0
    if prefix:
        prefix = prefix.replace("\\", "/").strip("/") + "/"
    with zipfile.ZipFile(zip_path) as zf:
        infos = zf.infolist()
        if len(infos) > MAX_EXTRACT_FILES:
            raise UnsafePathError(t("Слишком много файлов в архиве"))
        for info in infos:
            name = info.filename.replace("\\", "/")
            if prefix:
                if not name.startswith(prefix):
                    continue
                name = name[len(prefix):]
            if not name or name.endswith("/"):
                continue
            if _is_symlink(info):
                continue  # символические ссылки из архивов не распаковываем
            if exclude and exclude(name):
                continue
            rel = safe_relpath(name)
            target = safe_join(dest, rel)
            total += info.file_size
            if total > max_total:
                raise UnsafePathError(t("Архив слишком большой после распаковки"))
            if info.compress_size and info.file_size > 50 * 1024 * 1024 and info.file_size / info.compress_size > MAX_RATIO:
                raise UnsafePathError(t("Подозрительный архив (возможная zip-бомба)"))
            if target.exists() and not overwrite:
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            written = 0
            tmp = target.with_name(target.name + ".extract-tmp")
            with zf.open(info) as src, open(tmp, "wb") as out:
                while True:
                    chunk = src.read(1024 * 1024)
                    if not chunk:
                        break
                    written += len(chunk)
                    if written > info.file_size + 1024:
                        raise UnsafePathError(t("Размер файла в архиве не совпадает с заявленным"))
                    out.write(chunk)
            os.replace(tmp, target)
            extracted.append(target)
    return extracted


def is_valid_zip(path: Path | str) -> bool:
    """Проверка, что файл — корректный ZIP/JAR (центральный каталог читается)."""
    try:
        with zipfile.ZipFile(path) as zf:
            zf.infolist()
        return True
    except (zipfile.BadZipFile, OSError, ValueError):
        return False


def remove_tree(path: Path | str, base: Path | str) -> None:
    """Удалить папку, только если она внутри base (защита от ошибок в путях)."""
    path = Path(path)
    if not is_within(base, path) or _norm(base) == _norm(path):
        raise UnsafePathError(t("Отказ удалять папку вне каталога лаунчера: {path}", path=str(path)))
    if path.exists():
        shutil.rmtree(path)
