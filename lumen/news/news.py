"""Новости Minecraft из официального источника лаунчера Mojang (launchercontent.mojang.com)."""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass

from ..core.errors import LauncherError
from ..core.http import HttpClient
from ..db.database import Database

log = logging.getLogger(__name__)

NEWS_URL = "https://launchercontent.mojang.com/v2/news.json"
PATCH_NOTES_URL = "https://launchercontent.mojang.com/v2/javaPatchNotes.json"
CONTENT_BASE = "https://launchercontent.mojang.com"
_CACHE_KEY = "news_v2"


@dataclass
class NewsItem:
    id: str
    title: str
    text: str
    date: str
    image_url: str | None
    link: str
    tag: str
    category: str


class NewsService:
    def __init__(self, http: HttpClient, db: Database) -> None:
        self.http = http
        self.db = db

    def fetch(self, limit: int = 12) -> list[NewsItem]:
        try:
            data = self.http.get_json(NEWS_URL, cache_ttl=1800)
            self.db.cache_set(_CACHE_KEY, json.dumps(data))
        except LauncherError:
            cached = self.db.cache_get(_CACHE_KEY)
            if not cached:
                raise
            data = json.loads(cached[0])
        items = []
        for e in data.get("entries", []):
            if "Java" not in (e.get("newsType") or []):
                continue
            image = (e.get("newsPageImage") or e.get("playPageImage") or {}).get("url")
            items.append(NewsItem(
                id=e.get("id", ""), title=e.get("title", ""), text=e.get("text", ""), date=e.get("date", ""),
                image_url=(CONTENT_BASE + image) if image and image.startswith("/") else image,
                link=e.get("readMoreLink", "") or "https://www.minecraft.net/", tag=e.get("tag", ""),
                category=e.get("category", ""),
            ))
        items.sort(key=lambda n: n.date, reverse=True)
        return items[:limit]
