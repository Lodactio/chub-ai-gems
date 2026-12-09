"""The contract every card source implements.

Gems does the rest: queueing, rate limiting, merging sorts, scoring, the
catalog and the gallery. An adapter only answers two questions: "give me page N
of these results in this order" and "what does this raw card look like as a
Gems card". See sources/template.py for a commented starting point.
"""

from __future__ import annotations

from dataclasses import dataclass


# Keys every Gems card must have (see Source.card).
REQUIRED_KEYS = ("author_path", "name", "author", "url", "avatar_url", "tagline",
                 "created_at", "topics", "favorites", "chats", "messages",
                 "downloads", "nsfw", "is_fork", "_missing_counts")


@dataclass(frozen=True)
class Query:
    """One search, as the user asked for it. Adapters send what their site can
    filter on and ignore the rest; Gems applies minimums and excluded tags itself."""

    text: str = ""
    tags: tuple[str, ...] = ()  # lowercase tag names
    match_all: bool = False  # every tag (AND) rather than any tag (OR)
    nsfw: bool = True  # include NSFW cards
    min_days_ago: int | None = None  # card created at least this many days ago
    max_days_ago: int | None = None  # ... and at most this many
    author: str = ""  # only this author's cards
    include_forks: bool = True  # include remixes/forks of other cards


class Source:
    """Base class for an adapter. Subclass it, fill in the attributes, and
    implement fetch() and card(). Register it in sources/__init__.py, or point
    GEMS_SOURCE at it as "package.module:ClassName"."""

    name = "base"  # short id: GEMS_SOURCE value and catalog file suffix
    label = "Source"  # shown to people: "Open on <label>", "<label> search"
    # Upstream orders to search. Each is paged separately and the results are
    # merged into one pool, so different orders surface different cards.
    sorts: tuple[str, ...] = ()
    page_size = 200  # cards per page the site returns
    max_pages = 12  # pages per sort at most
    showcase_sort = ""  # order for the legacy /api/showcase and /rss topics

    def __init__(self, gate):
        # Every upstream request must go through gate.request(send, deadline):
        # it spaces requests out and pauses when the site refuses us.
        self.gate = gate

    def fetch(self, query: Query, sort: str, page: int, deadline: float,
              limit: int | None = None):
        """Return (raw_cards, total_match_count_or_None) for one page.

        Pages start at 1. Raise on any failure; never return [] for an error,
        or the failure is cached as an empty result. limit asks for fewer cards
        than page_size (the showcase uses it)."""
        raise NotImplementedError

    def card(self, raw: dict, query: Query) -> dict | None:
        """Turn one raw card into a Gems card, or None to skip it.

        Required keys:
          author_path  unique, stable id of the card on this site (catalog key)
          name, author, url, avatar_url, tagline, created_at (ISO 8601 or "")
          topics       list of tag names
          favorites, chats, messages, downloads   ints (0 when unknown)
          nsfw         True, False or None when unknown
          is_fork      bool
          _missing_counts  names of the four counts the site did not report
        Any other keys are kept and shown nowhere; keys starting with "_" stay
        private to the server."""
        raise NotImplementedError
