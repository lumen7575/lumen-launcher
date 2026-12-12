"""Общий интерфейс источников модов."""
from __future__ import annotations

from abc import ABC, abstractmethod

from ..models import Category, ModVersion, ProjectDetails, ProjectHit, SearchResult

SORT_OPTIONS = ("relevance", "downloads", "follows", "newest", "updated")


class ModProvider(ABC):
    name: str = ""
    display_name: str = ""

    def available(self) -> bool:
        return True

    @abstractmethod
    def search(self, query: str, *, project_type: str = "mod", game_version: str | None = None,
               loaders: list[str] | None = None, categories: list[str] | None = None,
               sort: str = "relevance", offset: int = 0, limit: int = 20) -> SearchResult: ...

    @abstractmethod
    def get_project(self, project_id: str) -> ProjectDetails: ...

    @abstractmethod
    def get_projects(self, project_ids: list[str]) -> list[ProjectHit]: ...

    @abstractmethod
    def get_versions(self, project_id: str, *, game_version: str | None = None,
                     loaders: list[str] | None = None) -> list[ModVersion]: ...

    @abstractmethod
    def get_version(self, version_id: str) -> ModVersion: ...

    @abstractmethod
    def categories(self, project_type: str = "mod") -> list[Category]: ...

    def identify(self, hashes: list[str]) -> dict[str, ModVersion]:
        """Определить версии модов по хэшам файлов (sha1 для Modrinth). По умолчанию не поддерживается."""
        return {}

    def latest_versions(self, hashes: list[str], game_version: str, loaders: list[str]) -> dict[str, ModVersion]:
        """Последние совместимые версии для файлов с данными хэшами (для обновлений)."""
        return {}

    @staticmethod
    def pick_best(versions: list[ModVersion]) -> ModVersion | None:
        """Лучшая версия: сначала релизы, потом бета, потом альфа; среди них — самая новая."""
        rank = {"release": 0, "beta": 1, "alpha": 2}
        candidates = [v for v in versions if v.primary_file is not None]
        if not candidates:
            return None
        return sorted(candidates, key=lambda v: (rank.get(v.version_type, 3), _neg_date(v.date_published)))[0]


def _neg_date(value: str) -> str:
    # сортировка по убыванию даты в ISO-формате: инвертируем символы
    return "".join(chr(0x10FFFF - ord(c)) for c in (value or ""))
