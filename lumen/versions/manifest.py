"""Официальный манифест версий Minecraft (piston-meta.mojang.com) с офлайн-кэшем."""
from __future__ import annotations

import json
import logging
import threading
import time
from dataclasses import dataclass

from ..core.errors import NetworkError, VersionError
from ..core.http import HttpClient
from ..db.database import Database
from ..i18n import t

log = logging.getLogger(__name__)

MANIFEST_URL = "https://piston-meta.mojang.com/mc/game/version_manifest_v2.json"
_CACHE_KEY = "version_manifest_v2"
_TTL = 600


@dataclass(frozen=True)
class VersionInfo:
    id: str
    type: str
    url: str
    sha1: str | None
    release_time: str
    compliance_level: int = 0

    @property
    def is_release(self) -> bool:
        return self.type == "release"

    @property
    def is_snapshot(self) -> bool:
        return self.type == "snapshot"

    @property
    def is_old(self) -> bool:
        return self.type in ("old_beta", "old_alpha")


def type_label(kind: str) -> str:
    return {
        "release": t("Релиз"),
        "snapshot": t("Снапшот"),
        "old_beta": "Beta",
        "old_alpha": "Alpha",
    }.get(kind, kind)


class VersionManifest:
    def __init__(self, http: HttpClient, db: Database) -> None:
        self._http = http
        self._db = db
        self._lock = threading.Lock()
        self._versions: list[VersionInfo] = []
        self._by_id: dict[str, VersionInfo] = {}
        self._latest: dict[str, str] = {}
        self._loaded_at = 0.0
        self.offline = False

    def _parse(self, data: dict) -> None:
        versions = [
            VersionInfo(
                id=v["id"], type=v.get("type", "release"), url=v["url"], sha1=v.get("sha1"),
                release_time=v.get("releaseTime", ""), compliance_level=int(v.get("complianceLevel", 0)),
            )
            for v in data.get("versions", [])
        ]
        self._versions = versions
        self._by_id = {v.id: v for v in versions}
        self._latest = dict(data.get("latest", {}))

    def load(self, force: bool = False) -> list[VersionInfo]:
        with self._lock:
            if self._versions and not force and time.monotonic() - self._loaded_at < _TTL:
                return list(self._versions)
            try:
                data = self._http.get_json(MANIFEST_URL)
                self._db.cache_set(_CACHE_KEY, json.dumps(data))
                self.offline = False
            except NetworkError:
                cached = self._db.cache_get(_CACHE_KEY)
                if not cached:
                    if self._versions:
                        return list(self._versions)
                    raise
                log.warning("Манифест версий недоступен, используется сохранённая копия")
                data = json.loads(cached[0])
                self.offline = True
            self._parse(data)
            self._loaded_at = time.monotonic()
            return list(self._versions)

    def get(self, version_id: str) -> VersionInfo | None:
        try:
            self.load()
        except NetworkError:
            pass
        return self._by_id.get(version_id)

    def require(self, version_id: str) -> VersionInfo:
        info = self.get(version_id)
        if info is None:
            raise VersionError(t("Версия {version} не найдена в официальном манифесте", version=version_id))
        return info

    def latest_release(self) -> str | None:
        self.load()
        return self._latest.get("release")

    def latest_snapshot(self) -> str | None:
        self.load()
        return self._latest.get("snapshot")

    def filtered(self, *, releases: bool = True, snapshots: bool = False, old: bool = False) -> list[VersionInfo]:
        result = []
        for v in self.load():
            if (v.is_release and releases) or (v.is_snapshot and snapshots) or (v.is_old and old):
                result.append(v)
        return result
