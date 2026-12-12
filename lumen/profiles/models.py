"""Модели профилей (сборок)."""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field, fields
from typing import Any

LOADERS = ("vanilla", "fabric", "quilt", "forge", "neoforge")
LOADER_NAMES = {
    "vanilla": "Vanilla",
    "fabric": "Fabric",
    "quilt": "Quilt",
    "forge": "Forge",
    "neoforge": "NeoForge",
}


@dataclass
class ProfileSettings:
    """Переопределения настроек для профиля. None — взять глобальное значение."""

    memory_mb: int | None = None
    java_path: str | None = None
    jvm_args: str | None = None
    game_args: str | None = None
    custom_resolution: bool | None = None
    width: int | None = None
    height: int | None = None
    fullscreen: bool | None = None

    def to_json(self) -> str:
        return json.dumps({k: v for k, v in asdict(self).items() if v is not None}, ensure_ascii=False)

    @classmethod
    def from_json(cls, text: str | None) -> "ProfileSettings":
        try:
            data = json.loads(text or "{}")
        except ValueError:
            data = {}
        names = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in data.items() if k in names})


@dataclass
class Profile:
    id: str
    name: str
    folder: str
    mc_version: str
    loader: str = "vanilla"
    loader_version: str | None = None
    version_id: str | None = None
    icon: str | None = None
    created_at: float = 0.0
    last_played: float | None = None
    play_time: float = 0.0
    settings: ProfileSettings = field(default_factory=ProfileSettings)
    source: dict[str, Any] | None = None
    sort_order: int = 0

    @property
    def loader_name(self) -> str:
        return LOADER_NAMES.get(self.loader, self.loader)

    @property
    def is_modded(self) -> bool:
        return self.loader != "vanilla"

    @property
    def summary(self) -> str:
        if self.loader == "vanilla":
            return f"Minecraft {self.mc_version}"
        loader = self.loader_name + (f" {self.loader_version}" if self.loader_version else "")
        return f"Minecraft {self.mc_version} · {loader}"

    @classmethod
    def from_row(cls, row: Any) -> "Profile":
        source = None
        if row["source"]:
            try:
                source = json.loads(row["source"])
            except ValueError:
                source = None
        return cls(
            id=row["id"], name=row["name"], folder=row["folder"], mc_version=row["mc_version"],
            loader=row["loader"] or "vanilla", loader_version=row["loader_version"], version_id=row["version_id"],
            icon=row["icon"], created_at=row["created_at"] or 0.0, last_played=row["last_played"],
            play_time=row["play_time"] or 0.0, settings=ProfileSettings.from_json(row["settings"]),
            source=source, sort_order=row["sort_order"] or 0,
        )
