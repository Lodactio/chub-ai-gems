"""Persistent search projection and time-bucketed discovery selections."""

import hashlib
import json
import logging
import math
import statistics
import os
import random
import sqlite3
import threading
import time
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from search_queue import Busy, setting


log = logging.getLogger("gems.catalog")

# z for the 95% lower bound used to rank Instant Favorites.
CONVERSION_CONFIDENCE_Z = 1.96


def conversion_confidence(card, strength=20.0, prior=0.05, z=CONVERSION_CONFIDENCE_Z,
                          exposure=("chats", "downloads")):
    """Lower confidence bound on a card's favorite conversion.

    Uses the same prior as smoothed conversion (strength x prior pseudo-favorites)
    as a Beta posterior and returns mean - z * sd, so a high ratio only ranks
    well once enough people have seen the card. Exposure is the source's exposure
    counts (chats + downloads on Chub), and at least favorites: anyone who
    favorited a card was exposed to it.
    """
    favorites = max(0.0, float(card.get("favorites") or 0))
    n = max(sum(float(card.get(k) or 0) for k in exposure), favorites)
    a = favorites + strength * prior
    b = n - favorites + strength * (1 - prior)
    total = a + b
    mean = a / total
    sd = math.sqrt(a * b / (total * total * (total + 1)))
    return max(0.0, mean - z * sd)


# Bump when scoring changes so every recorded discovery search re-runs at launch.
SCORE_VERSION = 3  # 2: chats + downloads exposure; 3: per-search median depths


# Per-search median depths remembered per card for Instant Favorites.
MEDIAN_DEPTHS_KEPT = 32


def lowest_median_depth(card, fallback=0.0):
    """The lowest median depth among the searches that returned this card.

    Falls back to the median of the search that last scored it, then to
    ``fallback`` for records that never carried one.
    """
    medians = [v[0] for v in card.get("_median_depths", {}).values()]
    if card.get("median_depth") is not None:
        medians.append(card["median_depth"])
    return min(medians) if medians else fallback


def fingerprint(key):
    """Stable text form of a search key (its exclusion set is unordered)."""
    return json.dumps(
        [SCORE_VERSION]
        + [sorted(part) if isinstance(part, frozenset) else part for part in key]
    )


def age(created, today):
    try:
        stamp = datetime.fromisoformat(created.replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        return (today - stamp.astimezone(timezone.utc).date()).days
    except (ValueError, TypeError, AttributeError):
        return None


def tags(value):
    return {s.strip().casefold() for s in value.split(",") if s.strip()}


def matches(card, params):
    query, included, any_tag, favs, chats, msgs, _, excluded, young, old, user = params
    card_tags = card["_tags"]
    requested = tags(included)
    days = card["days_old"]
    return (
        all(word in card["_text"] for word in query.casefold().split())
        and (
            not requested
            or (bool(requested & card_tags) if any_tag else requested <= card_tags)
        )
        and not excluded & card_tags
        and card["favorites"] >= favs
        and card["chats"] >= chats
        and card["messages"] >= msgs
        and (young is None or days is not None and days >= young)
        and (old is None or days is not None and days <= old)
        and (not user or card.get("author", "").casefold() == user.casefold())
    )


# Values a search computes against its own result pool.
SCORE_FIELDS = (
    "gem_score",
    "engagement",
    "norm_depth",
    "norm_conv",
    "median_depth",
    "median_conv",
    "smoothed_depth",
    "smoothed_conversion",
)


def public(card):
    return {k: v for k, v in card.items() if not k.startswith("_")}


class Catalog:
    def __init__(
        self, score, rarity, topics, minima, searches=None, confidence=None, authors=None,
        path=None, counts=None, background=False,
    ):
        self.score, self.rarity, self.topics, self.minima = (
            score,
            rarity,
            topics,
            minima,
        )
        # Callable returning [(row id, search key)] for search-backed rows.
        self.searches = searches or (lambda: [])
        # Ranks Instant Favorites; app passes the conversion prior it scores with.
        self.confidence = confidence or conversion_confidence
        # Optional: rates authors from catalog cards for the Authors row.
        self.authors = authors
        # Callable returning the counts the source reports (all four by default).
        self.counts = counts or (lambda: ("favorites", "chats", "messages", "downloads"))
        self.path = Path(path or os.getenv("GEMS_CATALOG_PATH", "data/discovery.sqlite3"))
        self.lock = threading.Lock()
        self.snapshots = {}
        self.revision = 0
        # Serve an outdated snapshot while a new one builds (see snapshot()).
        self.background = background
        self.rebuilding = set()
        self.building = {True: threading.Lock(), False: threading.Lock()}

    def connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=5)
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("""CREATE TABLE IF NOT EXISTS cards (
            path TEXT PRIMARY KEY, card_id TEXT UNIQUE, first_seen REAL NOT NULL,
            last_seen REAL NOT NULL, record TEXT NOT NULL)""")
        db.execute("""CREATE TABLE IF NOT EXISTS searches (
            row TEXT PRIMARY KEY, key TEXT NOT NULL, refreshed REAL NOT NULL,
            members TEXT NOT NULL)""")
        return db

    def record_search(self, row, key, cards, stamp):
        """Remember which cards the row's full search returned, with that search's scores."""
        members = {}
        for c in cards:
            scores = {k: c[k] for k in SCORE_FIELDS if k in c}
            members[c["author_path"].strip("/").casefold()] = scores
            if c.get("id") is not None:
                members[str(c["id"])] = scores
        with closing(self.connect()) as db, db:
            db.execute(
                "INSERT OR REPLACE INTO searches VALUES (?,?,?,?)",
                (row, fingerprint(key), stamp, json.dumps(members)),
            )
        with self.lock:
            self.revision += 1

    def refreshed(self):
        """Map each recorded row to (search key fingerprint, refresh time)."""
        with closing(self.connect()) as db:
            return {
                row: (key, stamp)
                for row, key, stamp in db.execute(
                    "SELECT row,key,refreshed FROM searches"
                )
            }

    def ingest(self, cards, stamp, key=None):
        """Upsert a search's cards. With the search key, also remember the
        search's median depth for each card (see lowest_median_depth)."""
        search = fingerprint(key) if key is not None else None
        oldest = stamp - setting("RETENTION_DAYS", 365) * 86400
        with closing(self.connect()) as db:
            for start in range(0, len(cards), 128):
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    for card in cards[start : start + 128]:
                        path = card["author_path"].strip("/").casefold()
                        uid = str(card["id"]) if card.get("id") is not None else None
                        rows = db.execute(
                            """SELECT path,card_id,first_seen,last_seen,record FROM cards
                            WHERE path=? OR card_id=? ORDER BY last_seen""",
                            (path, uid),
                        ).fetchall()
                        record = {}
                        first = stamp
                        sources = set(card.get("found_in", []))
                        medians = {}
                        for oldpath, oldid, since, seen, data in rows:
                            previous = json.loads(data)
                            sources.update(previous.get("found_in", []))
                            medians.update(previous.get("_median_depths", {}))
                            record.update(previous)
                            uid = uid or oldid
                            first = min(first, since)
                        if rows and rows[-1][3] > stamp:
                            continue
                        missing = set(card.get("_missing_counts", []))
                        for k, v in card.items():
                            if k.startswith("_") or (k in missing and k in record):
                                continue
                            if (
                                k == "created_at"
                                and k in record
                                and age(v, datetime.now(timezone.utc).date()) is None
                            ):
                                continue
                            if v is not None and v != "" and v != []:
                                record[k] = v
                        if card.get("nsfw") is None:
                            record.setdefault("nsfw", None)
                        if not missing:
                            record["engagement_refreshed"] = stamp
                        record["found_in"] = sorted(sources)
                        if search and card.get("median_depth") is not None:
                            medians[search] = [card["median_depth"], stamp]
                        # One entry per search that returned the card, newest kept.
                        kept = sorted(
                            (
                                (k, v)
                                for k, v in medians.items()
                                if v[1] >= oldest
                            ),
                            key=lambda item: -item[1][1],
                        )[:MEDIAN_DEPTHS_KEPT]
                        if kept:
                            record["_median_depths"] = dict(kept)
                        else:
                            record.pop("_median_depths", None)
                        for oldpath, *_ in rows:
                            if oldpath != path:
                                db.execute("DELETE FROM cards WHERE path=?", (oldpath,))
                        db.execute(
                            "INSERT OR REPLACE INTO cards VALUES (?,?,?,?,?)",
                            (path, uid, first, stamp, json.dumps(record)),
                        )
            with db:
                db.execute(
                    "DELETE FROM cards WHERE last_seen < ?",
                    (stamp - setting("RETENTION_DAYS", 365) * 86400,),
                )
        with self.lock:
            self.revision += 1

    def current(self, snap, now):
        """Whether a snapshot still shows the catalog: same rotation window, and
        no change since it was built (or built under 30 s ago, so a burst of
        ingests does not rebuild it on every request)."""
        today = datetime.fromtimestamp(now, timezone.utc).date()
        bucket = int(now // setting("ROTATION_SECONDS", 21600))
        return snap["epoch"] == (today, bucket) and (
            snap["revision"] == self.revision
            or (snap["cards"] and now - snap["built"] < 30)
        )

    def newest(self, allow_adult):
        mine = [s for (adult, _), s in self.snapshots.items() if adult == allow_adult]
        return mine[-1] if mine else None

    def snapshot(self, allow_adult, version=None):
        """The catalog's discovery view for one content setting.

        Building one reads, scores and ranks every catalog card, which takes
        seconds for a large catalog. With background=True a request never waits
        for that once a snapshot exists: an outdated snapshot is served while a
        new one is built in a background thread. Only the very first request
        (before warm() finishes) waits for a build.
        """
        now = time.time()
        with self.lock:
            # Superseded snapshots stay 15 minutes so pages already open on them
            # can keep paging; the newest one per setting is kept until replaced.
            newest = {id(self.newest(adult)) for adult in (True, False)}
            for key, snap in list(self.snapshots.items()):
                if id(snap) not in newest and now - snap["built"] > 900:
                    del self.snapshots[key]
            if version:
                return self.snapshots.get((allow_adult, version))
            snap = self.newest(allow_adult)
            if snap and self.current(snap, now):
                return snap
            if snap and self.background:
                self.rebuild_later(allow_adult)
                return snap
        return self.build(allow_adult)

    def warm(self):
        """Build both snapshots in the background (at startup), so the first
        visitors do not wait for them."""
        with self.lock:
            for adult in (True, False):
                if self.newest(adult) is None:
                    self.rebuild_later(adult)

    def rebuild_later(self, allow_adult):
        """Start one background build for this setting (caller holds self.lock)."""
        if allow_adult in self.rebuilding:
            return
        self.rebuilding.add(allow_adult)

        def run():
            try:
                self.build(allow_adult)
            except Exception:
                log.exception("Catalog snapshot build failed")
            finally:
                with self.lock:
                    self.rebuilding.discard(allow_adult)

        threading.Thread(target=run, name="catalog-snapshot", daemon=True).start()

    def build(self, allow_adult):
        """Build and keep a new snapshot. One build per setting at a time; the
        catalog lock is not held while building, so ingests, version lookups and
        the current snapshot stay available meanwhile."""
        with self.building[allow_adult]:
            with self.lock:
                snap = self.newest(allow_adult)
                if snap and self.current(snap, time.time()):
                    return snap  # built by another thread while this one waited
                revision = self.revision
            started = time.perf_counter()
            snap = self.compute(allow_adult, revision)
            with self.lock:
                self.snapshots[allow_adult, snap["version"]] = snap
                # Keep only the newest few per content setting: each holds a
                # full copy of the catalog. A page of an evicted version gets
                # 410 and the browser reloads the current snapshot.
                kept = setting("SNAPSHOTS_KEPT", 2)
                mine = [k for k in self.snapshots if k[0] == allow_adult]
                for old in mine[:-kept]:
                    del self.snapshots[old]
            log.info("Built %s catalog snapshot: %d cards in %.1fs",
                     "full" if allow_adult else "safe-mode", len(snap["cards"]),
                     time.perf_counter() - started)
            return snap

    def compute(self, allow_adult, revision):
        now = time.time()
        today = datetime.fromtimestamp(now, timezone.utc).date()
        bucket = int(now // setting("ROTATION_SECONDS", 21600))
        with closing(self.connect()) as db:
            cards = []
            for seen, raw in db.execute(
                "SELECT last_seen,record FROM cards WHERE last_seen>=? ORDER BY path",
                (now - setting("RETENTION_DAYS", 365) * 86400,),
            ):
                c = json.loads(raw)
                if not allow_adult and c.get("nsfw") is not False:
                    continue
                c["last_seen"] = seen
                c["days_old"] = age(c.get("created_at"), today)
                c["_tags"] = {s.strip().casefold() for s in c.get("topics", [])}
                c["_text"] = " ".join(
                    [c["name"], c.get("tagline", ""), c["author_path"], *c["_tags"]]
                ).casefold()
                cards.append(c)
            recorded = {}
            for row, key, members in db.execute(
                "SELECT row,key,members FROM searches"
            ):
                members = json.loads(members)
                if isinstance(members, list):  # recorded before scores were kept
                    members = dict.fromkeys(members, {})
                recorded[row] = (key, members)
        # Each card keeps the score from the search that last observed it.
        # Only records that never carried one are scored, as their own pool.
        unscored = [c for c in cards if "gem_score" not in c]
        if unscored:
            self.score(unscored)
        for c in cards:
            c["rarity"] = self.rarity(c)
        cards.sort(key=lambda c: -c["gem_score"])
        rows = self.build_rows(cards, recorded)
        seed = random.Random(bucket)
        seed.shuffle(rows)
        rows.sort(key=lambda row: not row.get("seasonal"))
        token = f"{int(now * 1000):x}-{revision:x}"
        snap = dict(
            version=token,
            built=now,
            revision=revision,
            epoch=(today, bucket),
            rows={r["id"]: r for r in rows},
            cards=cards,
        )
        snap["home"] = self.home(snap)
        return snap

    def build_rows(self, cards, recorded=None):
        recorded = recorded or {}
        current = {row: fingerprint(key) for row, key in self.searches()}
        normal = cards
        rows = []
        disabled = tags(os.getenv("GEMS_DISABLED_ROWS", ""))

        def add(key, title, reason, members, order="gem_score", seasonal=False):
            if key not in disabled:
                # A card without the ordering signal (its source cannot score
                # it) has no place in a row ranked by it.
                members = [c for c in members if c.get(order) is not None]
                rows.append(
                    dict(
                        id=key,
                        title=title,
                        reason=reason,
                        sort=order,
                        seasonal=seasonal,
                        cards=sorted(members, key=lambda c: -c[order]),
                    )
                )

        add("crown", "Crown Jewels", "Highest catalog Gem Scores", normal)
        add(
            "rainbow",
            "Rainbow Rares",
            "Two or more shiny signals",
            [c for c in normal if c["rarity"] == "Prismatic"],
        )
        add(
            "fresh",
            "Freshly Unearthed",
            "High-scoring cards up to 30 days old",
            [c for c in normal if c["days_old"] is not None and c["days_old"] <= 30],
        )
        add(
            "depth",
            "Deep Discoveries",
            "The longest conversations",
            normal,
            "smoothed_depth",
        )
        # Favorites that come with real conversations, ranked by how surely
        # the card converts: depth at least the lowest median depth of the
        # searches it appears in, then the lower confidence bound on
        # favorite conversion.
        # Without a depth signal (the source reports no chats or messages)
        # the row ranks on conversion alone.
        depths = [c["smoothed_depth"] for c in normal if c.get("smoothed_depth") is not None]
        catalog_median = statistics.median(depths) if depths else 0
        for c in normal:
            c["conversion_confidence"] = self.confidence(c)
        add(
            "conversion",
            "Instant Favorites",
            "Reliably favorited, deeper than its searches' median"
            if depths
            else "Reliably favorited",
            [
                c
                for c in normal
                if c.get("smoothed_depth") is None
                or c["smoothed_depth"] >= lowest_median_depth(c, catalog_median)
            ],
            "conversion_confidence",
        )
        modest = setting("BURIED_AUDIENCE", 500)
        counts = self.counts()
        add(
            "buried",
            "Buried Treasure",
            "High-scoring cards with a modest audience",
            [
                c
                for c in normal
                if c["days_old"] is not None
                and c["days_old"] >= 30
                and max(c["downloads"], c["chats"]) <= modest
                and c["engagement"] >= 2
            ],
        )
        if self.authors:
            add(
                "authors",
                "Authors",
                "Gem-rated by their cards' combined engagement",
                self.authors(normal),
            )
        optional = tags(os.getenv("GEMS_OPTIONAL_ROWS", ""))
        if "experimental" in optional:
            add(
                "experimental",
                "Experimental Gems",
                "Provisional scores · first week",
                [
                    c
                    for c in cards
                    if c["days_old"] is not None and 0 <= c["days_old"] <= 7
                ],
            )
        if "hall" in optional:
            add("hall", "Hall of Fame", "Highest scores across all ages", cards)
        for key, topic in self.topics():
            q = topic.get("query", "")
            params = (
                q,
                topic.get("tags", ""),
                not topic.get("exclusive"),
                topic["min_favs"],
                *self.minima,
                True,
                set(topic.get("exclude_tags", [])),
                None,
                None,
                "",
            )
            search = recorded.get(key)
            if search and key in current and search[0] == current[key]:
                # The row's own full search already matched text and tags upstream;
                # keep its cards and re-check the catalog's local thresholds.
                # Cards carry the scores this row's own search gave them.
                members = search[1]
                local = ("", "", True, *params[3:])
                chosen = []
                for c in normal:
                    scores = members.get(c["author_path"].strip("/").casefold())
                    if scores is None:
                        scores = members.get(str(c.get("id")))
                    if scores is None or c.get("is_fork") or not matches(c, local):
                        continue
                    if scores:
                        c = {**c, **scores}
                        c["rarity"] = self.rarity(c)
                    chosen.append(c)
            else:
                chosen = [
                    c for c in normal if not c.get("is_fork") and matches(c, params)
                ]
            add(
                key,
                topic["label"],
                topic["tags"].replace(",", " · "),
                chosen,
                # The seasonal row leads with its most-talked-to cards, where
                # the source counts messages.
                "messages" if key == "seasonal" and "messages" in counts else "gem_score",
                seasonal=key == "seasonal",
            )
        return rows

    def home(self, snap):
        bucket = snap["epoch"][1]
        rows = list(snap["rows"].values())
        normal = snap["cards"]
        used = set()

        def choose(key, cards, count, ordered=False):
            if ordered:
                # Strict ranking order; authors already shown move to the end.
                fresh = [c for c in cards if c["author_path"] not in used]
                picks = (fresh + [c for c in cards if c["author_path"] in used])[:count]
                used.update(c["author_path"] for c in picks)
                return [public(c) for c in picks]
            candidates = cards[: max(count * 4, 24)]
            rng = random.Random(hashlib.sha256(f"{bucket}/{key}".encode()).digest())
            rng.shuffle(candidates)
            candidates.sort(key=lambda c: c["author_path"] in used)
            leader = next(
                (c for c in cards[:count] if c["author_path"] not in used), None
            )
            if leader is not None:
                candidates.remove(leader)
                candidates.insert(0, leader)
            picks = candidates[:count]
            used.update(c["author_path"] for c in picks)
            return [public(c) for c in picks]

        heroes = choose("hero", normal, 5)
        if heroes:
            start = bucket % len(heroes)
            heroes = heroes[start:] + heroes[:start]
        previews = [
            {
                **r,
                # The seasonal row keeps its message order; others rotate.
                "cards": choose(r["id"], r["cards"], 8, ordered=r["seasonal"]),
                "total": len(r["cards"]),
            }
            for r in rows
            if r["cards"]
        ]
        cloud = Counter(t for c in normal for t in c["_tags"])
        return dict(
            version=snap["version"],
            heroes=heroes,
            rows=previews,
            tags=[t for t, _ in cloud.most_common(32)],
        )


class Refresher:
    """Keeps every search-backed discovery row resolved.

    At launch, and again whenever a row's recorded search outlives the search
    cache TTL, the row's full search is queued through the shared scheduler one
    at a time, so user searches keep their FIFO place and the queue keeps room.
    Searches are spaced out (GEMS_DISCOVERY_SPACING) instead of run back to back,
    failures back off exponentially, and nothing is queued while upstream
    traffic is paused.
    """

    def __init__(self, scheduler, catalog, searches, ttl, log=None, cooldown=None):
        self.scheduler, self.catalog, self.searches, self.ttl = (
            scheduler,
            catalog,
            searches,
            ttl,
        )
        self.log = log
        self.wakeup = threading.Event()
        self.thread = None
        self.lock = threading.Lock()
        self.retry_after = setting("DISCOVERY_RETRY", 300)
        self.retry_max = setting("DISCOVERY_RETRY_MAX", 21600)
        self.spacing = setting("DISCOVERY_SPACING", 240, 0)
        # Seconds until upstream requests may start again (0 when they may).
        self.cooldown = cooldown or (lambda: 0)
        self.failed = {}
        self.failures = {}
        self.current = None

    def start(self):
        with self.lock:
            if self.thread is None:
                self.thread = threading.Thread(target=self.loop, daemon=True)
                self.thread.start()
        return self.thread

    def due(self, now=None):
        """Rows whose search is missing, expired, or for an outdated key."""
        now = time.time() if now is None else now
        recorded = self.catalog.refreshed()
        pending, wake = [], now + self.ttl
        for row, key in self.searches():
            stamp = recorded.get(row)
            expires = (
                stamp[1] + self.ttl
                if stamp and stamp[0] == fingerprint(key)
                else now
            )
            expires = max(expires, self.failed.get(row, 0))
            if expires <= now:
                pending.append((row, key))
            else:
                wake = min(wake, expires)
        return pending, wake

    def resolve(self, row, key):
        """Queue one full search and record its result. Returns success."""
        s = self.scheduler
        try:
            token, job = s.submit(key, "gem_score")
        except Busy:
            return False
        self.current = row
        try:
            job.done.wait(s.queue_ttl + s.budget + 60)
            result = job.result
            if result is None or result.get("stale"):
                return False
            self.catalog.record_search(row, key, result["processed"], result["ts"])
            with s.lock:
                s.counts["discovery_refreshes"] += 1
            return True
        finally:
            self.current = None
            s.detach(token)

    def run_once(self):
        """Resolve the first due row; returns when to run again."""
        pause = self.cooldown()
        if pause > 0:
            return time.time() + pause
        pending, wake = self.due()
        if not pending:
            return wake
        row, key = pending[0]
        try:
            ok = self.resolve(row, key)
        except Exception:
            ok = False
            if self.log:
                self.log.exception("Discovery refresh for %s failed", row)
        if ok:
            self.failed.pop(row, None)
            self.failures.pop(row, None)
        else:
            n = self.failures[row] = self.failures.get(row, 0) + 1
            delay = min(self.retry_max, self.retry_after * 2 ** (n - 1))
            self.failed[row] = time.time() + delay
        # A reused cache entry can expire sooner than a fresh search would.
        pending, wake = self.due()
        return time.time() + self.spacing if pending else wake

    def loop(self):
        while True:
            try:
                wake = self.run_once()
            except Exception:
                if self.log:
                    self.log.exception("Discovery refresh loop failed")
                wake = time.time() + self.retry_after
            self.wakeup.wait(max(1, min(wake - time.time(), 3600)))
            self.wakeup.clear()
