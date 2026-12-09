"""The contract every card source implements.

Gems does the rest: queueing, rate limiting, merging sorts, scoring, the
catalog and the gallery. An adapter only answers two questions: "give me page N
of these results in this order" and "what does this raw card look like as a
Gems card". See sources/template.py for a commented starting point.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import cached_property


# Keys every Gems card must have (see Source.card).
REQUIRED_KEYS = ("author_path", "name", "author", "url", "avatar_url", "tagline",
                 "created_at", "topics", "favorites", "chats", "messages",
                 "downloads", "nsfw", "is_fork", "_missing_counts")

# The four engagement counts a card carries (0 when the site does not report one).
COUNT_KEYS = ("favorites", "chats", "messages", "downloads")


@dataclass(frozen=True)
class Signals:
    """What Gems can score for a source, worked out from what the site reports.

    depth       messages per chat: needs both chats and messages
    conversion  favorites per exposure: needs favorites and an exposure count
    A signal the site cannot support is None on its cards (smoothed_depth,
    norm_depth, ...) and is left out of the Gem Score and rarity rather than
    counted as zero or as the prior.
    """

    counts: tuple[str, ...]
    exposure: tuple[str, ...]
    rose_conversion: float

    @property
    def depth(self):
        return "chats" in self.counts and "messages" in self.counts

    @property
    def conversion(self):
        return "favorites" in self.counts and bool(self.exposure)

    def reports(self, count):
        return count in self.counts

    def exposure_of(self, card):
        return sum(float(card.get(k) or 0) for k in self.exposure)

    @classmethod
    def of(cls, source):
        counts = tuple(k for k in COUNT_KEYS if k in source.counts)
        unknown = set(source.counts) - set(COUNT_KEYS)
        if unknown:
            raise ValueError(f"{source.name}: counts must be among {COUNT_KEYS}, not {sorted(unknown)}")
        # A count the site does not report cannot be exposure; extra card keys
        # such as "views" can.
        exposure = tuple(k for k in source.exposure if k in counts or k not in COUNT_KEYS)
        if "favorites" not in counts:
            raise ValueError(f"{source.name}: Gems needs a favorites (or likes) count to score cards")
        signals = cls(counts, exposure, float(source.rose_conversion))
        if not (signals.depth or signals.conversion):
            raise ValueError(f"{source.name}: needs chats and messages (depth) or an exposure "
                             "count (conversion) to score cards")
        return signals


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

    # Which of COUNT_KEYS the site reports. Leave out the ones it does not have:
    # Gems then scores without them instead of reading the zeros as real.
    counts: tuple[str, ...] = COUNT_KEYS
    # Card keys summed as a card's exposure for favorite conversion: each is a
    # chance to favorite. Chub uses chats + downloads; a site with view counts
    # can name an extra card key such as "views" here (and put it on its cards).
    exposure: tuple[str, ...] = ("chats", "downloads")
    # Rose rarity: smoothed conversion at least this. 0.15 is tuned on Chub's
    # chats + downloads exposure; a site with another exposure needs its own.
    rose_conversion = 0.15

    def __init__(self, gate):
        # Every upstream request must go through gate.request(send, deadline):
        # it spaces requests out and pauses when the site refuses us.
        self.gate = gate

    @cached_property
    def signals(self) -> Signals:
        """What Gems can score for this source (see Signals)."""
        return Signals.of(self)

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
          favorites, chats, messages, downloads   ints (0 when unknown;
                       declare the ones the site never has in `counts`)
          nsfw         True, False or None when unknown
          is_fork      bool
          _missing_counts  names of the four counts the site did not report
        Any other keys are kept and shown nowhere; keys starting with "_" stay
        private to the server."""
        raise NotImplementedError
