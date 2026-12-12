"""CurseForge API v1 (https://docs.curseforge.com/rest-api/). Работает только с API-ключом.

Если автор мода запретил распространение через сторонние приложения, CurseForge не отдаёт ссылку
на файл (downloadUrl = null). Такой файл лаунчер не скачивает в обход — пользователю предлагается
открыть страницу мода и скачать его вручную.
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any, Callable

from ...core.errors import HttpStatusError, ModError
from ...core.http import HttpClient
from ...i18n import t
from ..models import (Category, Dependency, GalleryImage, ModFile, ModVersion, ProjectDetails, ProjectHit,
                      SearchResult)
from .base import ModProvider

log = logging.getLogger(__name__)

API = "https://api.curseforge.com/v1"
GAME_ID = 432  # Minecraft
CLASS_IDS = {"mod": 6, "resourcepack": 12, "shader": 6552, "modpack": 4471}
LOADER_TYPES = {"forge": 1, "fabric": 4, "quilt": 5, "neoforge": 6}
LOADER_NAMES = {"forge", "fabric", "quilt", "neoforge"}
RELEASE_TYPES = {1: "release", 2: "beta", 3: "alpha"}
RELATIONS = {1: "embedded", 2: "optional", 3: "required", 4: "optional", 5: "incompatible", 6: "embedded"}
_SORT = {"relevance": 2, "downloads": 6, "follows": 12, "newest": 11, "updated": 3}
_MAX_FILE_PAGES = 10  # не больше 500 файлов проекта
_VERSION_RE = re.compile(r"^\d+(\.\d+)+(-.+)?$|^\d+w\d+[a-z]$")


class CurseForgeProvider(ModProvider):
    name = "curseforge"
    display_name = "CurseForge"

    def __init__(self, http: HttpClient, api_key_getter: Callable[[], str]) -> None:
        self.http = http
        self._key = api_key_getter

    def available(self) -> bool:
        return bool((self._key() or "").strip())

    def _headers(self) -> dict[str, str]:
        key = (self._key() or "").strip()
        if not key:
            raise ModError(t("Для CurseForge нужен API-ключ. Укажите его в «Настройки → Моды»."))
        return {"x-api-key": key, "Accept": "application/json"}

    def _get(self, path: str, params: dict | None = None, ttl: float = 0) -> Any:
        try:
            return self.http.get_json(API + path, params=params, headers=self._headers(), cache_ttl=ttl)
        except HttpStatusError as exc:
            if exc.status in (401, 403):
                raise ModError(t("CurseForge отклонил API-ключ. Проверьте ключ в настройках.")) from exc
            if exc.status == 404:
                raise ModError(t("Проект или файл не найдены на CurseForge")) from exc
            raise

    def _post(self, path: str, payload: Any) -> Any:
        try:
            return self.http.post_json(API + path, payload, headers=self._headers())
        except HttpStatusError as exc:
            if exc.status in (401, 403):
                raise ModError(t("CurseForge отклонил API-ключ. Проверьте ключ в настройках.")) from exc
            raise

    # ------------------------------------------------------------------ разбор
    @staticmethod
    def _project_type(class_id: int | None) -> str:
        for name, cid in CLASS_IDS.items():
            if cid == class_id:
                return name
        return "mod"

    def _hit(self, m: dict[str, Any]) -> ProjectHit:
        logo = m.get("logo") or {}
        versions: list[str] = []
        loaders: set[str] = set()
        for idx in m.get("latestFilesIndexes", []) or []:
            gv = idx.get("gameVersion")
            if gv and gv not in versions:
                versions.append(gv)
            loader = {1: "forge", 4: "fabric", 5: "quilt", 6: "neoforge"}.get(idx.get("modLoader") or 0)
            if loader:
                loaders.add(loader)
        authors = m.get("authors") or []
        return ProjectHit(
            provider="curseforge", project_id=str(m["id"]), slug=m.get("slug", ""), title=m.get("name", ""),
            description=m.get("summary", ""), author=authors[0].get("name", "") if authors else "",
            icon_url=logo.get("thumbnailUrl") or logo.get("url"), downloads=int(m.get("downloadCount", 0)),
            follows=int(m.get("thumbsUpCount", 0)), categories=[c.get("name", "") for c in m.get("categories", [])],
            game_versions=versions, loaders=sorted(loaders), project_type=self._project_type(m.get("classId")),
            date_modified=m.get("dateModified", ""),
        )

    @staticmethod
    def _version(f: dict[str, Any]) -> ModVersion:
        sha1 = next((h.get("value") for h in f.get("hashes", []) if h.get("algo") == 1), None)
        game_versions = [g for g in f.get("gameVersions", []) if _VERSION_RE.match(g)]
        loaders = sorted({g.lower() for g in f.get("gameVersions", []) if g.lower() in LOADER_NAMES})
        deps = [Dependency(str(d.get("modId")), None, RELATIONS.get(d.get("relationType"), "optional"))
                for d in f.get("dependencies", []) or []]
        return ModVersion(
            provider="curseforge", id=str(f["id"]), project_id=str(f.get("modId", "")),
            name=f.get("displayName") or f.get("fileName", ""), version_number=f.get("displayName", ""),
            game_versions=game_versions, loaders=loaders,
            version_type=RELEASE_TYPES.get(f.get("releaseType", 1), "release"),
            date_published=f.get("fileDate", ""),
            files=[ModFile(url=f.get("downloadUrl"), filename=f.get("fileName", ""), size=f.get("fileLength"),
                           sha1=sha1, primary=True)],
            dependencies=deps, downloads=int(f.get("downloadCount", 0)),
        )

    # ------------------------------------------------------------------ API
    def search(self, query: str, *, project_type: str = "mod", game_version: str | None = None,
               loaders: list[str] | None = None, categories: list[str] | None = None,
               sort: str = "relevance", offset: int = 0, limit: int = 20) -> SearchResult:
        params: dict[str, Any] = {
            "gameId": GAME_ID, "classId": CLASS_IDS.get(project_type, 6), "searchFilter": query or "",
            "sortField": _SORT.get(sort, 2), "sortOrder": "desc", "index": max(0, offset),
            "pageSize": max(1, min(50, limit)),
        }
        if game_version:
            params["gameVersion"] = game_version
        if loaders and project_type in ("mod", "modpack"):
            types = [LOADER_TYPES[x] for x in loaders if x in LOADER_TYPES]
            if len(types) == 1:
                params["modLoaderType"] = types[0]
            elif types:
                params["modLoaderTypes"] = json.dumps([k.capitalize() if k != "neoforge" else "NeoForge"
                                                       for k in loaders if k in LOADER_TYPES])
        if categories:
            params["categoryIds"] = json.dumps([int(c) for c in categories if str(c).isdigit()][:10])
        data = self._get("/mods/search", params, ttl=60)
        page = data.get("pagination", {})
        return SearchResult([self._hit(m) for m in data.get("data", [])], int(page.get("totalCount", 0)),
                            int(page.get("index", offset)), int(page.get("pageSize", limit)))

    def get_project(self, project_id: str) -> ProjectDetails:
        m = self._get(f"/mods/{project_id}", ttl=300)["data"]
        hit = self._hit(m)
        try:
            body = self._get(f"/mods/{project_id}/description", ttl=600).get("data", "")
        except Exception:
            body = m.get("summary", "")
        links = {k: v for k, v in {
            "website": (m.get("links") or {}).get("websiteUrl"), "source": (m.get("links") or {}).get("sourceUrl"),
            "issues": (m.get("links") or {}).get("issuesUrl"), "wiki": (m.get("links") or {}).get("wikiUrl"),
        }.items() if v}
        return ProjectDetails(
            **{k: getattr(hit, k) for k in hit.__dataclass_fields__},
            body=body, body_format="html",
            gallery=[GalleryImage(s.get("url", ""), s.get("title", ""), s.get("description", ""))
                     for s in m.get("screenshots", []) or [] if s.get("url")],
            license="", links=links, page_url=links.get("website", ""), published=m.get("dateReleased", ""),
        )

    def get_projects(self, project_ids: list[str]) -> list[ProjectHit]:
        ids = [int(i) for i in dict.fromkeys(project_ids) if str(i).isdigit()]
        if not ids:
            return []
        data = self._post("/mods", {"modIds": ids})
        return [self._hit(m) for m in data.get("data", [])]

    def get_versions(self, project_id: str, *, game_version: str | None = None,
                     loaders: list[str] | None = None) -> list[ModVersion]:
        params: dict[str, Any] = {"pageSize": 50, "index": 0}
        if game_version:
            params["gameVersion"] = game_version
        types = [LOADER_TYPES[x] for x in (loaders or []) if x in LOADER_TYPES]
        versions: list[ModVersion] = []
        for loader_type in (types or [None]):
            p = dict(params)
            if loader_type:
                p["modLoaderType"] = loader_type
            for _page in range(_MAX_FILE_PAGES):  # у крупных модпаков сотни файлов — по 50 за запрос
                data = self._get(f"/mods/{project_id}/files", p, ttl=120)
                files = data.get("data", [])
                versions.extend(self._version(f) for f in files if f.get("isAvailable", True))
                total = int((data.get("pagination") or {}).get("totalCount", 0))
                p["index"] += len(files)
                if len(files) < p["pageSize"] or p["index"] >= total:
                    break
        unique = {v.id: v for v in versions}
        return sorted(unique.values(), key=lambda v: v.date_published, reverse=True)

    def get_version(self, version_id: str) -> ModVersion:
        data = self._post("/mods/files", {"fileIds": [int(version_id)]})
        files = data.get("data", [])
        if not files:
            raise ModError(t("Файл CurseForge {id} не найден", id=version_id))
        return self._version(files[0])

    def categories(self, project_type: str = "mod") -> list[Category]:
        data = self._get("/categories", {"gameId": GAME_ID, "classId": CLASS_IDS.get(project_type, 6)}, ttl=3600)
        return sorted((Category(str(c["id"]), c.get("name", ""), "", "") for c in data.get("data", [])
                       if c.get("classId") == CLASS_IDS.get(project_type, 6) or c.get("parentCategoryId")),
                      key=lambda c: c.name)

    def identify_fingerprints(self, fingerprints: list[int]) -> dict[int, ModVersion]:
        if not fingerprints:
            return {}
        data = self._post(f"/fingerprints/{GAME_ID}", {"fingerprints": fingerprints})
        result: dict[int, ModVersion] = {}
        for match in (data.get("data") or {}).get("exactMatches", []) or []:
            f = match.get("file") or {}
            if f.get("fileFingerprint") is not None:
                result[int(f["fileFingerprint"])] = self._version(f)
        return result

    @staticmethod
    def project_page(hit: ProjectHit) -> str:
        kind = {"mod": "mc-mods", "resourcepack": "texture-packs", "shader": "shaders",
                "modpack": "modpacks"}.get(hit.project_type, "mc-mods")
        return f"https://www.curseforge.com/minecraft/{kind}/{hit.slug}"
