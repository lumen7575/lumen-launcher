"""Выбор версии модпака: для каких версий Minecraft он есть и какие его версии подходят к выбранной."""
from __future__ import annotations

import re

from .models import ModVersion
from .providers.base import ModProvider

_RELEASE_RE = re.compile(r"^\d+(\.\d+)+$")


def _version_key(mc: str) -> tuple[int, ...]:
    return tuple(int(x) for x in re.findall(r"\d+", mc)[:3]) or (0,)


def installable(versions: list[ModVersion]) -> list[ModVersion]:
    """Версии модпака, которые можно скачать (есть файл со ссылкой)."""
    return [v for v in versions if v.primary_file is not None and v.primary_file.url]


def mc_versions(versions: list[ModVersion], manifest_order: list[str] | None = None) -> list[str]:
    """Версии Minecraft, для которых у модпака есть файл, — от новых к старым.

    Порядок берётся из официального манифеста (manifest_order — id от новых к старым); версии, которых в нём
    нет, сортируются по номеру. Релизы идут раньше снапшотов той же эпохи — так их порядок задаёт манифест.
    """
    found: set[str] = set()
    for v in installable(versions):
        found.update(v.game_versions)
    if not found:
        return []
    position = {mc: i for i, mc in enumerate(manifest_order or [])}
    known = sorted((mc for mc in found if mc in position), key=position.__getitem__)
    rest = sorted((mc for mc in found if mc not in position),
                  key=lambda mc: (bool(_RELEASE_RE.match(mc)), _version_key(mc)), reverse=True)
    return known + rest


def versions_for(versions: list[ModVersion], mc_version: str) -> list[ModVersion]:
    """Версии модпака для указанной версии Minecraft — самые новые первыми."""
    matching = [v for v in installable(versions) if mc_version in v.game_versions]
    return sorted(matching, key=lambda v: v.date_published or "", reverse=True)


def has_stable(versions: list[ModVersion], mc_version: str) -> bool:
    """Есть ли для этой версии Minecraft релиз модпака (а не только бета/альфа)."""
    return any(v.version_type == "release" for v in versions_for(versions, mc_version))


def default_mc_version(available: list[str], preferred: str | None = None,
                       versions: list[ModVersion] | None = None) -> str | None:
    """Что выбрать по умолчанию: версию из фильтра каталога; иначе самую новую версию Minecraft, для которой есть
    релиз модпака (если переданы versions); иначе самый новый релиз Minecraft; иначе самую новую."""
    if preferred and preferred in available:
        return preferred
    releases = [mc for mc in available if _RELEASE_RE.match(mc)]
    if versions is not None:
        stable = next((mc for mc in releases if has_stable(versions, mc)), None)
        if stable is not None:
            return stable
    return releases[0] if releases else (available[0] if available else None)


def default_version(candidates: list[ModVersion]) -> ModVersion | None:
    """Лучшая версия модпака: свежий релиз, если есть, иначе свежая бета/альфа."""
    return ModProvider.pick_best(candidates)


def suggest_name(title: str, mc_version: str, existing: list[str]) -> str:
    """Название новой сборки: как у модпака, а если такая сборка уже есть — с версией Minecraft и номером."""
    taken = {name.strip().lower() for name in existing}
    if title.lower() not in taken:
        return title
    base = f"{title} {mc_version}".strip()
    candidate, n = base, 2
    while candidate.lower() in taken:
        candidate, n = f"{base} ({n})", n + 1
    return candidate
