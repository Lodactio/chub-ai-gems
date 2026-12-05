"""Persistent search projection and time-bucketed discovery selections."""

import hashlib
import json
import os
import random
import sqlite3
import threading
import time
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from search_queue import setting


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
    query, included, any_tag, favs, chats, msgs, _, excluded, young, old = params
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
    )


def public(card):
    return {k: v for k, v in card.items() if not k.startswith("_")}


class Catalog:
    def __init__(self, score, rarity, topics, minima):
        self.score, self.rarity, self.topics, self.minima = (
            score,
            rarity,
            topics,
            minima,
        )
        self.path = Path(os.getenv("GEMS_CATALOG_PATH", "data/discovery.sqlite3"))
        self.lock = threading.Lock()
        self.snapshots = {}
        self.revision = 0

    def connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=5)
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("""CREATE TABLE IF NOT EXISTS cards (
            path TEXT PRIMARY KEY, card_id TEXT UNIQUE, first_seen REAL NOT NULL,
            last_seen REAL NOT NULL, record TEXT NOT NULL)""")
        return db

    def ingest(self, cards, stamp):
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
                        for oldpath, oldid, since, seen, data in rows:
                            previous = json.loads(data)
                            sources.update(previous.get("found_in", []))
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

    def snapshot(self, allow_adult, version=None):
        now = time.time()
        today = datetime.fromtimestamp(now, timezone.utc).date()
        bucket = int(now // setting("ROTATION_SECONDS", 21600))
        with self.lock:
            for key, snap in list(self.snapshots.items()):
                if now - snap["built"] > 900:
                    del self.snapshots[key]
            if version:
                return self.snapshots.get((allow_adult, version))
            for (adult, _), snap in reversed(self.snapshots.items()):
                if (
                    adult == allow_adult
                    and snap["epoch"] == (today, bucket)
                    and (
                        snap["revision"] == self.revision
                        or (snap["cards"] and now - snap["built"] < 30)
                    )
                ):
                    return snap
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
            self.score(cards)
            for c in cards:
                c["rarity"] = self.rarity(c)
            cards.sort(key=lambda c: -c["gem_score"])
            rows = self.build_rows(cards)
            seed = random.Random(bucket)
            seed.shuffle(rows)
            rows.sort(key=lambda row: not row.get("seasonal"))
            token = f"{int(now * 1000):x}-{self.revision:x}"
            snap = dict(
                version=token,
                built=now,
                revision=self.revision,
                epoch=(today, bucket),
                rows={r["id"]: r for r in rows},
                cards=cards,
            )
            snap["home"] = self.home(snap)
            self.snapshots[allow_adult, token] = snap
            return snap

    def build_rows(self, cards):
        young = setting("MIN_AGE", 7, 0)
        normal = [c for c in cards if c["days_old"] is not None and c["days_old"] >= young]
        rows = []
        disabled = tags(os.getenv("GEMS_DISABLED_ROWS", ""))

        def add(key, title, reason, members, order="gem_score", seasonal=False, search=None):
            if key not in disabled:
                rows.append(
                    dict(
                        id=key,
                        title=title,
                        reason=reason,
                        sort=order,
                        seasonal=seasonal,
                        search={"min_days_ago": young, "sort": {
                            "smoothed_depth": "depth", "smoothed_conversion": "conversion"
                        }.get(order, order), **(search or {})},
                        cards=sorted(members, key=lambda c: -c[order]),
                    )
                )

        add("crown", "Crown Jewels", "Highest catalog Gem Scores", normal)
        add(
            "rainbow",
            "Rainbow Rares",
            "Two or more shiny signals",
            [c for c in normal if c["rarity"] == "Prismatic"],
            search={"rarity": "Prismatic"},
        )
        add(
            "fresh",
            "Freshly Unearthed",
            "High-scoring cards up to 30 days old",
            [c for c in cards if c["days_old"] is not None and 7 <= c["days_old"] <= 30],
            search={"min_days_ago":7,"max_days_ago":30},
        )
        add(
            "depth",
            "Deep Discoveries",
            "The longest conversations",
            normal,
            "smoothed_depth",
        )
        add(
            "conversion",
            "Instant Favorites",
            "Highest smoothed favorite conversion",
            normal,
            "smoothed_conversion",
        )
        modest = setting("BURIED_AUDIENCE", 500)
        add(
            "buried",
            "Buried Treasure",
            "High-scoring cards with a modest audience",
            [
                c
                for c in cards
                if c["days_old"] is not None and 30 <= c["days_old"] <= 180
                and max(c["downloads"], c["chats"]) <= modest
                and c["engagement"] >= 2
            ],
            search={"min_days_ago":30,"max_days_ago":180,"max_audience":modest,"min_engagement":2},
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
                search={"min_days_ago":0,"max_days_ago":7},
            )
        if "hall" in optional:
            add("hall", "Hall of Fame", "Highest scores across all ages", cards, search={"min_days_ago":None})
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
            )
            add(
                key,
                topic["label"],
                topic["tags"].replace(",", " · "),
                [c for c in normal if not c.get("is_fork") and matches(c, params)],
                seasonal=key == "seasonal",
                search={"query":q,"topics":topic.get("tags",""),"min_favs":topic["min_favs"],
                        "min_chats":self.minima[0],"min_msgs":self.minima[1],
                        "inclusive_or":"false" if topic.get("exclusive") else "true",
                        "exclude_tags":",".join(topic.get("exclude_tags",[])), "forks":"exclude"},
            )
        return rows

    def home(self, snap):
        bucket = snap["epoch"][1]
        rows = list(snap["rows"].values())
        normal = [
            c
            for c in snap["cards"]
            if c["days_old"] is not None
            and setting("MIN_AGE", 7, 0) <= c["days_old"]
        ]
        used = set()

        def choose(key, cards, count):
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
            picks = []
            images = set()
            for card in candidates:
                image = card.get("avatar_url")
                if image and image not in images:
                    picks.append(card)
                    images.add(image)
                if len(picks) == count:
                    break
            picked_paths = {c["author_path"] for c in picks}
            picks.extend(c for c in candidates if c["author_path"] not in picked_paths)
            picks = picks[:count]
            used.update(c["author_path"] for c in picks)
            return [public(c) for c in picks]

        heroes = choose("hero", normal, 5)
        if heroes:
            start = bucket % len(heroes)
            heroes = heroes[start:] + heroes[:start]
        previews = [
            {**r, "cards": choose(r["id"], r["cards"], 8), "total": len(r["cards"])}
            for r in rows
            if r["cards"]
        ]
        cloud = Counter(t for c in normal for t in c["_tags"])
        return dict(
            version=snap["version"],
            heroes=heroes,
            rows=previews,
            browse=[{"title":r["title"], "search":r["search"]} for r in rows
                    if r["search"].get("topics")],
            tags=[t for t, _ in cloud.most_common(32)],
        )
