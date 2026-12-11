"""Chub.ai: the original and default source."""

from __future__ import annotations

import os
import re
from urllib.parse import quote

import requests

from .base import Query, Source

SEARCH_URL = "https://api.chub.ai/search"
CARD_URL = "https://chub.ai/characters/"
CONNECT_TIMEOUT_SECONDS = 10
READ_TIMEOUT_SECONDS = 45
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                  "AppleWebKit/537.36 (KHTML, like Gecko) "
                  "Chrome/119.0.0.0 Safari/537.36"
}
# Tags that mark a card as adult. Chub's search results carry no NSFW flag per
# card, but most adult cards carry one of these tags. A card without them is not
# necessarily safe: only Chub's own safe-mode search says that (see card()).
# GEMS_NSFW_TAGS replaces the list (comma-separated).
NSFW_TAGS = ("nsfw", "nsfl", "ntr", "netori", "nsfw <-> sfw", "sfw <-> nsfw", "smut",
             "hentai", "breeding", "porn", "bbc")


def tag_key(tag):
    """Compare tags by letters and digits only: "SFW <-> NSFW" == "sfw<—>nsfw"."""
    return re.sub(r"[\W_]+", "", str(tag).casefold())


def nsfw_tags():
    raw = os.getenv("GEMS_NSFW_TAGS")
    names = raw.split(",") if raw is not None else NSFW_TAGS
    return {tag_key(t) for t in names if tag_key(t)}


# Gems card field -> Chub search field
COUNTS = (("favorites", "n_favorites"), ("chats", "nChats"),
          ("messages", "nMessages"), ("downloads", "starCount"))


class ChubSource(Source):
    name = "chub"
    label = "Chub"
    sorts = (
        "msgs_user",
        "download_count",
        "default",  # Chub's default order is by favorites
        "last_activity_at",
        "trending",
        "created_at",
    )
    page_size = 200
    max_pages = 12
    showcase_sort = "download_count"

    def params(self, query: Query, sort: str, page: int, limit: int | None):
        params = {
            "search": query.text,
            "first": limit or self.page_size,
            "page": str(page),
            "sort": sort,
            "venus": "false",
            "asc": "false",  # descending: created_at returns the newest cards first
            "nsfw": "true" if query.nsfw else "false",
        }
        if query.tags:
            params["topics"] = ",".join(query.tags)
            params["inclusive_or"] = "false" if query.match_all else "true"
        # Chub filters on card creation date: min/max days since creation
        if query.min_days_ago is not None:
            params["min_days_ago"] = str(query.min_days_ago)
        if query.max_days_ago is not None:
            params["max_days_ago"] = str(query.max_days_ago)
        if query.author:
            params["username"] = query.author  # only this author's cards
        if not query.include_forks:
            params["include_forks"] = "false"
        return params

    def fetch(self, query, sort, page, deadline, limit=None):
        params = self.params(query, sort, page, limit)
        response = self.gate.request(
            lambda left: requests.get(
                SEARCH_URL, params=params, headers=HEADERS,
                timeout=(min(left, CONNECT_TIMEOUT_SECONDS), min(left, READ_TIMEOUT_SECONDS))),
            deadline)
        data = response.json()["data"]
        nodes = data["nodes"]
        if not isinstance(nodes, list):
            raise ValueError("Invalid search response from Chub.")
        count = data.get("count")
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            count = None  # Chub did not say how many cards match
        return nodes, count

    def card(self, raw, query):
        path = raw.get("fullPath") or ""
        if not path:
            return None
        nsfw = raw.get("nsfw")
        topics = raw.get("topics", []) or []
        if not isinstance(nsfw, bool):
            if nsfw_tags() & {tag_key(t) for t in topics}:
                nsfw = True  # an adult tag, even in a safe-mode search
            elif not query.nsfw:
                nsfw = False  # Chub's safe-mode search only returns cards it considers safe
            else:
                nsfw = None  # unknown: kept out of safe mode
        card = {
            "id": raw.get("id"),
            "nsfw": nsfw,
            "is_fork": bool(raw.get("forkedFrom") or raw.get("isFork")),
            "name": raw.get("name") or "Untitled",
            "tagline": raw.get("tagline", ""),
            "author": path.split("/")[0] if "/" in path else path,
            "author_path": path,
            "url": CARD_URL + quote(path, safe="/"),
            "avatar_url": raw.get("avatar_url", ""),
            "created_at": raw.get("createdAt") or "",
            "topics": topics,
            "_missing_counts": [name for name, field in COUNTS if raw.get(field) is None],
        }
        for name, field in COUNTS:
            card[name] = int(raw.get(field, 0) or 0)
        return card
