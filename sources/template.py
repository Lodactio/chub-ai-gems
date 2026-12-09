"""A starting point for your own card source. Not registered; copy it.

1. Copy this file (e.g. to sources/mysite.py, or anywhere importable).
2. Fill in the class attributes, fetch() and card() for your site's API.
3. Run Gems with GEMS_SOURCE=sources.mysite:MySiteSource
   (or add the class to SOURCES in sources/__init__.py and use its name).

Each source keeps its own catalog file (data/discovery-<name>.sqlite3), its own
request pacing and its own ban cooldown. Before pointing Gems at a site, check
that it allows automated reading (terms, robots.txt) and that its public
listing works without your login or browser cookies: never put a personal
session token or Cloudflare clearance cookie into a server.
"""

from __future__ import annotations

import requests

from .base import Query, Source

API = "https://example.com/api/cards"  # the site's public card listing


class MySiteSource(Source):
    name = "mysite"
    label = "My Site"
    # The site's sort orders worth merging: popular, most chatted, newest...
    sorts = ("popular", "newest")
    page_size = 100
    max_pages = 10
    showcase_sort = "popular"
    # What the site reports (see sources.base.Source). This one has likes and
    # chats but no message or download counts, so Gems scores it on conversion
    # (favorites per chat) without depth.
    counts = ("favorites", "chats")
    exposure = ("chats",)

    def fetch(self, query: Query, sort: str, page: int, deadline: float,
              limit: int | None = None):
        params = {"q": query.text, "sort": sort, "page": page,
                  "per_page": limit or self.page_size}
        if query.tags:
            params["tags"] = ",".join(query.tags)
        if not query.nsfw:
            params["sfw"] = "1"
        # Always send through the gate: it spaces requests out and pauses after
        # a 403/429. It passes the seconds left before the deadline to your lambda.
        response = self.gate.request(
            lambda left: requests.get(API, params=params, timeout=min(left, 30)),
            deadline)
        body = response.json()
        cards = body["results"]  # raise (KeyError) on an unexpected answer
        count = body.get("total")  # None when the site does not say
        return cards, count if isinstance(count, int) else None

    def card(self, raw: dict, query: Query) -> dict | None:
        if not raw.get("id"):
            return None
        stats = raw.get("stats") or {}
        counts = {"favorites": stats.get("likes"), "chats": stats.get("chats"),
                  "messages": stats.get("messages"), "downloads": None}
        card = {
            "id": raw["id"],
            "author_path": f"{raw.get('creator', 'unknown')}/{raw['id']}",  # unique per card
            "name": raw.get("name") or "Untitled",
            "author": raw.get("creator") or "unknown",
            "url": f"https://example.com/c/{raw['id']}",
            "avatar_url": raw.get("image", ""),
            "tagline": raw.get("summary", ""),
            "created_at": raw.get("created", ""),  # ISO 8601
            "topics": [t.lower() for t in raw.get("tags", [])],
            "nsfw": raw.get("nsfw") if isinstance(raw.get("nsfw"), bool) else None,
            "is_fork": False,
            "_missing_counts": [k for k, v in counts.items() if v is None],
        }
        card.update({k: int(v or 0) for k, v in counts.items()})
        return card
