"""Modrinth API v2 (https://docs.modrinth.com/api/)."""
from __future__ import annotations

import json
import logging
from typing import Any

from ...core.errors import HttpStatusError, ModError
from ...core.http import HttpClient
from ...i18n import t
from ..models import (Category, Dependency, GalleryImage, ModFile, ModVersion, ProjectDetails, ProjectHit,
                      SearchResult)
from .base import ModProvider

log = logging.getLogger(__name__)

API = "https://api.modrinth.com/v2"
_SORT = {"relevance": "relevance", "downloads": "downloads", "follows": "follows", "newest": "newest",
         "updated": "updated"}
_LOADER_TYPES = {"mod", "modpack"}


class ModrinthProvider(ModProvider):
    name = "modrinth"
    display_name = "Modrinth"

    def __init__(self, http: HttpClient) -> None:
        self.http = http

    def _get(self, path: str, params: dict | None = None, ttl: float = 0) -> Any:
        try:
            return self.http.get_json(API + path, params=params, cache_ttl=ttl)
        except HttpStatusError as exc:
            if exc.status == 404:
                raise ModError(t("Проект или версия не найдены на Modrinth")) from exc
            raise

    # ------------------------------------------------------------------ разбор
    @staticmethod
    def _hit(h: dict[str, Any]) -> ProjectHit:
        return ProjectHit(
            provider="modrinth", project_id=h["project_id"], slug=h.get("slug", ""), title=h.get("title", ""),
            description=h.get("description", ""), author=h.get("author", ""), icon_url=h.get("icon_url") or None,
            downloads=int(h.get("downloads", 0)), follows=int(h.get("follows", 0)),
            categories=list(h.get("display_categories") or h.get("categories") or []),
            game_versions=list(h.get("versions", [])), project_type=h.get("project_type", "mod"),
            date_modified=h.get("date_modified", ""), featured_image=h.get("featured_gallery") or None,
            client_side=h.get("client_side", ""), server_side=h.get("server_side", ""),
        )

    @staticmethod
    def _version(v: dict[str, Any]) -> ModVersion:
        files = [
            ModFile(url=f.get("url"), filename=f.get("filename", ""), size=f.get("size"),
                    sha1=(f.get("hashes") or {}).get("sha1"), sha512=(f.get("hashes") or {}).get("sha512"),
                    primary=bool(f.get("primary")))
            for f in v.get("files", [])
        ]
        if files and not any(f.primary for f in files):
            files[0].primary = True
        deps = [
            Dependency(d.get("project_id"), d.get("version_id"), d.get("dependency_type", "required"),
                       d.get("file_name"))
            for d in v.get("dependencies", []) or []
        ]
        return ModVersion(
            provider="modrinth", id=v["id"], project_id=v.get("project_id", ""),
            name=v.get("name") or v.get("version_number", ""), version_number=v.get("version_number", ""),
            game_versions=list(v.get("game_versions", [])), loaders=list(v.get("loaders", [])),
            version_type=v.get("version_type", "release"), date_published=v.get("date_published", ""),
            files=files, dependencies=deps, downloads=int(v.get("downloads", 0)), changelog=v.get("changelog") or "",
        )

    # ------------------------------------------------------------------ API
    def search(self, query: str, *, project_type: str = "mod", game_version: str | None = None,
               loaders: list[str] | None = None, categories: list[str] | None = None,
               sort: str = "relevance", offset: int = 0, limit: int = 20) -> SearchResult:
        facets: list[list[str]] = [[f"project_type:{project_type}"]]
        if game_version:
            facets.append([f"versions:{game_version}"])
        if loaders and project_type in _LOADER_TYPES:
            facets.append([f"categories:{loader}" for loader in loaders])
        for category in categories or []:
            facets.append([f"categories:{category}"])
        params = {"query": query or "", "facets": json.dumps(facets), "index": _SORT.get(sort, "relevance"),
                  "offset": max(0, offset), "limit": max(1, min(100, limit))}
        data = self._get("/search", params, ttl=60)
        return SearchResult([self._hit(h) for h in data.get("hits", [])], int(data.get("total_hits", 0)),
                            int(data.get("offset", offset)), int(data.get("limit", limit)))

    def get_project(self, project_id: str) -> ProjectDetails:
        p = self._get(f"/project/{project_id}", ttl=300)
        author = ""
        try:
            members = self._get(f"/project/{p['id']}/members", ttl=600)
            owner = next((m for m in members if m.get("role") == "Owner" or m.get("is_owner")), None)
            owner = owner or (members[0] if members else None)
            if owner:
                author = owner.get("user", {}).get("username", "")
        except Exception:  # автор — не критичная информация
            log.debug("Не удалось получить участников проекта %s", project_id)
        links = {k: v for k, v in {
            "source": p.get("source_url"), "issues": p.get("issues_url"), "wiki": p.get("wiki_url"),
            "discord": p.get("discord_url"),
        }.items() if v}
        gallery = sorted(p.get("gallery", []) or [], key=lambda g: (not g.get("featured"), g.get("ordering", 0)))
        license_info = p.get("license") or {}
        return ProjectDetails(
            provider="modrinth", project_id=p["id"], slug=p.get("slug", ""), title=p.get("title", ""),
            description=p.get("description", ""), author=author, icon_url=p.get("icon_url") or None,
            downloads=int(p.get("downloads", 0)), follows=int(p.get("followers", 0)),
            categories=list(p.get("categories", [])) + list(p.get("additional_categories", [])),
            game_versions=list(p.get("game_versions", [])), loaders=list(p.get("loaders", [])),
            project_type=p.get("project_type", "mod"), date_modified=p.get("updated", ""),
            client_side=p.get("client_side", ""), server_side=p.get("server_side", ""),
            body=p.get("body", ""), body_format="markdown",
            gallery=[GalleryImage(g.get("url", ""), g.get("title") or "", g.get("description") or "")
                     for g in gallery if g.get("url")],
            license=license_info.get("name") or license_info.get("id", ""), links=links,
            page_url=f"https://modrinth.com/{p.get('project_type', 'mod')}/{p.get('slug') or p['id']}",
            published=p.get("published", ""),
        )

    def get_projects(self, project_ids: list[str]) -> list[ProjectHit]:
        ids = [i for i in dict.fromkeys(project_ids) if i]
        if not ids:
            return []
        result: list[ProjectHit] = []
        for start in range(0, len(ids), 100):
            chunk = ids[start:start + 100]
            data = self._get("/projects", {"ids": json.dumps(chunk)}, ttl=300)
            for p in data:
                result.append(ProjectHit(
                    provider="modrinth", project_id=p["id"], slug=p.get("slug", ""), title=p.get("title", ""),
                    description=p.get("description", ""), icon_url=p.get("icon_url") or None,
                    downloads=int(p.get("downloads", 0)), follows=int(p.get("followers", 0)),
                    categories=list(p.get("categories", [])), game_versions=list(p.get("game_versions", [])),
                    loaders=list(p.get("loaders", [])), project_type=p.get("project_type", "mod"),
                    date_modified=p.get("updated", ""),
                ))
        return result

    def get_versions(self, project_id: str, *, game_version: str | None = None,
                     loaders: list[str] | None = None) -> list[ModVersion]:
        params: dict[str, Any] = {"include_changelog": "false"}
        if game_version:
            params["game_versions"] = json.dumps([game_version])
        if loaders:
            params["loaders"] = json.dumps(loaders)
        data = self._get(f"/project/{project_id}/version", params, ttl=120)
        return [self._version(v) for v in data]

    def get_version(self, version_id: str) -> ModVersion:
        return self._version(self._get(f"/version/{version_id}", ttl=300))

    def get_versions_bulk(self, version_ids: list[str]) -> list[ModVersion]:
        ids = [i for i in dict.fromkeys(version_ids) if i]
        result = []
        for start in range(0, len(ids), 100):
            data = self._get("/versions", {"ids": json.dumps(ids[start:start + 100])})
            result.extend(self._version(v) for v in data)
        return result

    def categories(self, project_type: str = "mod") -> list[Category]:
        data = self._get("/tag/category", ttl=3600)
        cats = [Category(c["name"], c["name"], c.get("icon", ""), c.get("header", ""))
                for c in data if c.get("project_type") == project_type]
        return sorted(cats, key=lambda c: (c.header != "categories", c.header, c.name))

    def identify(self, hashes: list[str]) -> dict[str, ModVersion]:
        if not hashes:
            return {}
        data = self.http.post_json(API + "/version_files", {"hashes": hashes, "algorithm": "sha1"})
        return {h: self._version(v) for h, v in (data or {}).items()}

    def latest_versions(self, hashes: list[str], game_version: str, loaders: list[str]) -> dict[str, ModVersion]:
        if not hashes:
            return {}
        payload: dict[str, Any] = {"hashes": hashes, "algorithm": "sha1", "game_versions": [game_version]}
        if loaders:
            payload["loaders"] = loaders
        data = self.http.post_json(API + "/version_files/update", payload)
        return {h: self._version(v) for h, v in (data or {}).items()}

    @staticmethod
    def project_page(hit: ProjectHit) -> str:
        return f"https://modrinth.com/{hit.project_type or 'mod'}/{hit.slug or hit.project_id}"
