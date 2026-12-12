"""Модели менеджера модов (общие для Modrinth и CurseForge)."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

# Типы контента и папки, куда они устанавливаются
CONTENT_TYPES = ("mod", "resourcepack", "shader", "modpack")
CONTENT_FOLDERS = {"mod": "mods", "resourcepack": "resourcepacks", "shader": "shaderpacks"}

DEP_REQUIRED = "required"
DEP_OPTIONAL = "optional"
DEP_INCOMPATIBLE = "incompatible"
DEP_EMBEDDED = "embedded"


def compatible_loaders(loader: str, mc_version: str) -> list[str]:
    """Какие метки загрузчиков подходят профилю.

    Quilt умеет загружать моды Fabric; NeoForge для 1.20.1 совместим с модами Forge.
    """
    if loader == "fabric":
        return ["fabric"]
    if loader == "quilt":
        return ["quilt", "fabric"]
    if loader == "forge":
        return ["forge"]
    if loader == "neoforge":
        return ["neoforge", "forge"] if mc_version == "1.20.1" else ["neoforge"]
    return []


@dataclass
class Category:
    id: str
    name: str
    icon_svg: str = ""
    header: str = ""


@dataclass
class ProjectHit:
    provider: str
    project_id: str
    slug: str
    title: str
    description: str
    author: str = ""
    icon_url: str | None = None
    downloads: int = 0
    follows: int = 0
    categories: list[str] = field(default_factory=list)
    game_versions: list[str] = field(default_factory=list)
    loaders: list[str] = field(default_factory=list)
    project_type: str = "mod"
    date_modified: str = ""
    featured_image: str | None = None
    client_side: str = ""
    server_side: str = ""


@dataclass
class GalleryImage:
    url: str
    title: str = ""
    description: str = ""


@dataclass
class ProjectDetails(ProjectHit):
    body: str = ""
    body_format: str = "markdown"  # markdown | html
    gallery: list[GalleryImage] = field(default_factory=list)
    license: str = ""
    links: dict[str, str] = field(default_factory=dict)
    page_url: str = ""
    published: str = ""


@dataclass
class ModFile:
    url: str | None
    filename: str
    size: int | None = None
    sha1: str | None = None
    sha512: str | None = None
    primary: bool = True


@dataclass
class Dependency:
    project_id: str | None
    version_id: str | None
    kind: str  # required | optional | incompatible | embedded
    file_name: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"project_id": self.project_id, "version_id": self.version_id, "kind": self.kind,
                "file_name": self.file_name}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Dependency":
        return cls(data.get("project_id"), data.get("version_id"), data.get("kind", DEP_REQUIRED),
                   data.get("file_name"))


@dataclass
class ModVersion:
    provider: str
    id: str
    project_id: str
    name: str
    version_number: str
    game_versions: list[str]
    loaders: list[str]
    version_type: str  # release | beta | alpha
    date_published: str
    files: list[ModFile]
    dependencies: list[Dependency]
    downloads: int = 0
    changelog: str = ""

    @property
    def primary_file(self) -> ModFile | None:
        if not self.files:
            return None
        for f in self.files:
            if f.primary:
                return f
        return self.files[0]

    def supports(self, mc_version: str | None, loaders: list[str] | None) -> bool:
        if mc_version and self.game_versions and mc_version not in self.game_versions:
            return False
        if loaders and self.loaders and not set(loaders) & set(self.loaders):
            return False
        return True


@dataclass
class SearchResult:
    hits: list[ProjectHit]
    total: int
    offset: int
    limit: int


@dataclass
class InstalledMod:
    id: int
    profile_id: str
    content_type: str
    file_name: str
    enabled: bool
    provider: str | None
    project_id: str | None
    version_id: str | None
    title: str
    version_number: str
    author: str
    icon_url: str | None
    description: str
    sha1: str | None
    sha512: str | None
    size: int | None
    game_versions: list[str]
    loaders: list[str]
    dependencies: list[Dependency]
    meta: dict[str, Any]
    reason: str
    installed_at: float

    @property
    def disk_name(self) -> str:
        return self.file_name if self.enabled else self.file_name + ".disabled"

    @property
    def mod_ids(self) -> list[str]:
        return list(self.meta.get("ids", []))

    @property
    def is_dependency(self) -> bool:
        return self.reason == "dependency"

    @classmethod
    def from_row(cls, row: Any) -> "InstalledMod":
        def load(text: str | None, default: Any) -> Any:
            try:
                return json.loads(text) if text else default
            except ValueError:
                return default

        return cls(
            id=row["id"], profile_id=row["profile_id"], content_type=row["content_type"],
            file_name=row["file_name"], enabled=bool(row["enabled"]), provider=row["provider"],
            project_id=row["project_id"], version_id=row["version_id"], title=row["title"] or row["file_name"],
            version_number=row["version_number"] or "", author=row["author"] or "", icon_url=row["icon_url"],
            description=row["description"] or "", sha1=row["sha1"], sha512=row["sha512"], size=row["size"],
            game_versions=load(row["game_versions"], []), loaders=load(row["loaders"], []),
            dependencies=[Dependency.from_dict(d) for d in load(row["dependencies"], [])],
            meta=load(row["meta"], {}), reason=row["reason"] or "user", installed_at=row["installed_at"] or 0.0,
        )
