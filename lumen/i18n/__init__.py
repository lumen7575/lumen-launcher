"""Простая локализация.

Исходный язык интерфейса — русский: строки в коде пишутся по-русски и проходят через ``t()``.
Для других языков ``t()`` ищет перевод в таблице; если перевода нет, показывается исходная строка.
Подстановки: ``t("Установлено модов: {n}", n=5)``.
"""
from __future__ import annotations

import importlib
import logging
import threading

log = logging.getLogger(__name__)

LANGUAGES: dict[str, str] = {
    "ru": "Русский",
    "en": "English",
}

_language = "ru"
_tables: dict[str, dict[str, str]] = {}
_lock = threading.Lock()


def _table(lang: str) -> dict[str, str]:
    with _lock:
        if lang not in _tables:
            try:
                module = importlib.import_module(f"{__name__}.{lang}")
                _tables[lang] = dict(getattr(module, "STRINGS", {}))
            except Exception:  # pragma: no cover - отсутствующий перевод не должен ронять приложение
                log.exception("Не удалось загрузить перевод %s", lang)
                _tables[lang] = {}
        return _tables[lang]


def set_language(lang: str) -> None:
    global _language
    _language = lang if lang in LANGUAGES else "ru"


def get_language() -> str:
    return _language


def t(text: str, /, **kwargs: object) -> str:
    """Перевести строку на текущий язык и подставить параметры."""
    if _language != "ru":
        text = _table(_language).get(text, text)
    if kwargs:
        try:
            return text.format(**kwargs)
        except (KeyError, IndexError, ValueError):
            return text
    return text


def plural_ru(n: int, one: str, few: str, many: str) -> str:
    """Русское склонение: 1 мод, 2 мода, 5 модов."""
    n = abs(int(n))
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return few
    return many


def count_label(n: int, one: str, few: str, many: str, en_one: str, en_many: str) -> str:
    """Число с правильной формой слова на текущем языке."""
    if _language == "ru":
        return f"{n} {plural_ru(n, one, few, many)}"
    return f"{n} {en_one if n == 1 else en_many}"
