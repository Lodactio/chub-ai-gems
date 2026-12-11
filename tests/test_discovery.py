import os
import time
import tempfile
import threading
import unittest
from datetime import date, timedelta, datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

os.environ["GEMS_DISCOVERY_REFRESH"] = "false"  # tests drive refreshes themselves
import app
from search_queue import Scheduler, Busy, Blocked, UpstreamGate
from discovery import Refresher
import sources
from sources import Query, Signals, Source


def fixture(name="Card", days=7, topics=("rpg",), **overrides):
    stamp = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    return dict(
        dict(
            id=name,
            name=name,
            author="test",
            author_path="test/" + name,
            topics=list(topics),
            created_at=stamp,
            chats=20,
            favorites=15,
            downloads=25,
            messages=800,
            nsfw=False,
            smoothed_depth=app.calculate_smoothed_depth(800, 20),
            smoothed_conversion=app.calculate_smoothed_conversion(15, 20, 25),
        ),
        **overrides,
    )


def drain(refresher):
    """Run the refresher until nothing is due (ignoring its spacing)."""
    wake = None
    for _ in range(100):
        if not refresher.due()[0]:
            break
        wake = refresher.run_once()
    return wake


class ToySource(Source):
    """A made-up site with its own field names, two sorts and tiny pages."""

    name, label = "toy", "Toy"
    sorts = ("hot", "new")
    page_size, max_pages, showcase_sort = 2, 3, "hot"

    def __init__(self, gate, pages):
        super().__init__(gate)
        self.pages = pages  # {(sort, page): [raw cards]}
        self.calls = []

    def fetch(self, query, sort, page, deadline, limit=None):
        self.calls.append((query, sort, page))
        return self.pages.get((sort, page), []), None

    def card(self, raw, query):
        return {
            "id": raw["key"], "author_path": "toy/" + raw["key"], "name": raw["title"],
            "author": raw["by"], "url": "https://toy.example/" + raw["key"],
            "avatar_url": "", "tagline": "", "created_at": "", "topics": raw["labels"],
            "favorites": raw["likes"], "chats": raw["chats"], "messages": raw["msgs"],
            "downloads": 0, "nsfw": None, "is_fork": False, "_missing_counts": ["downloads"],
        }


def toy(key, likes=5, labels=()):
    return dict(key=key, title=key.title(), by="maker", labels=list(labels),
                likes=likes, chats=20, msgs=400)


class SourceTests(unittest.TestCase):
    def setUp(self):
        app._search_cache.clear()
        app._rate_limits.clear()
        self.client = app.app.test_client()

    def test_a_new_source_runs_a_full_search(self):
        pages = {("hot", 1): [toy("a", 9), toy("b")], ("hot", 2): [toy("c", labels=["gore"])],
                 ("new", 1): [toy("b", labels=["fresh"])]}
        fake = ToySource(UpstreamGate(label="Toy"), pages)
        with patch.object(app, "source", fake):
            data = self.client.get("/api/query?query=Elf&exclude_tags=gore").json
            # No match count, so each sort stops at its first empty page (or max_pages).
            self.assertEqual(sorted((s, p) for _, s, p in fake.calls),
                             [("hot", 1), ("hot", 2), ("hot", 3), ("new", 1), ("new", 2)])
            self.assertEqual(fake.calls[0][0].text, "elf")
            by_id = {c["author_path"]: c for c in data["results"]}
            self.assertEqual(set(by_id), {"toy/a", "toy/b"})  # c excluded by tag
            self.assertEqual(by_id["toy/b"]["found_in"], ["hot", "new"])
            self.assertEqual(by_id["toy/b"]["topics"], ["fresh"])
            self.assertEqual(by_id["toy/a"]["url"], "https://toy.example/a")
            self.assertGreater(by_id["toy/a"]["gem_score"], 0)
            self.assertIn('data-source="Toy"', self.client.get("/").get_data(as_text=True))
            app._search_cache.clear()
            with patch.object(fake, "fetch", side_effect=RuntimeError("down")):
                failed = self.client.get("/api/query?query=other")
            self.assertEqual(failed.status_code, 502)
            self.assertIn("Toy search could not complete", failed.json["error"])

    def test_load_registered_imported_and_bad_sources(self):
        gate = UpstreamGate()
        self.assertEqual(sources.load("chub", gate).name, "chub")
        self.assertEqual(sources.load("", gate).name, "chub")
        mine = sources.load("sources.template:MySiteSource", gate)
        self.assertEqual((mine.name, mine.gate), ("mysite", gate))
        with self.assertRaises(ValueError):
            sources.load("nowhere", gate)
        with self.assertRaises(TypeError):
            sources.load("sources.base:Query", gate)

    def test_cards_have_every_required_key(self):
        chub = sources.load("chub", UpstreamGate())
        raw = dict(id=7, fullPath="Some One/card name", n_favorites=3, nChats=None,
                   nMessages=40, createdAt="2025-01-01T00:00:00Z", name="Card", topics=None)
        card = chub.card(raw, Query(nsfw=False))
        self.assertTrue(set(sources.REQUIRED_KEYS) <= set(card))
        self.assertEqual(card["url"], "https://chub.ai/characters/Some%20One/card%20name")
        self.assertEqual((card["author"], card["chats"], card["topics"], card["nsfw"]),
                         ("Some One", 0, [], False))  # safe-mode search: Chub only sends SFW
        self.assertEqual(card["_missing_counts"], ["chats", "downloads"])
        self.assertIsNone(chub.card(dict(name="no path"), Query()))
        template = sources.load("sources.template:MySiteSource", UpstreamGate())
        sample = template.card(dict(id="x1", name="X", creator="me", tags=["Elf"],
                                    stats=dict(likes=2, chats=3)), Query())
        self.assertTrue(set(sources.REQUIRED_KEYS) <= set(sample))
        self.assertEqual(sample["_missing_counts"], ["messages", "downloads"])

    def test_chub_marks_adult_tags_and_trusts_its_safe_mode(self):
        chub = sources.load("chub", UpstreamGate())

        def nsfw(topics, safe_search=False, **raw):
            node = dict(fullPath="a/b", name="B", topics=topics, **raw)
            return chub.card(node, Query(nsfw=not safe_search))["nsfw"]

        for tags in (["NSFW"], ["Female", "Netori"], ["SFW <-> NSFW"], ["NSFW <—> SFW"],
                     ["nsfl"], ["Breeding"], ["BBC"], ["ntr"]):
            with self.subTest(tags):
                self.assertTrue(nsfw(tags))
                self.assertTrue(nsfw(tags, safe_search=True))  # the tag wins
        self.assertIsNone(nsfw(["Female", "Romance"]))  # untagged is not proof of safe
        self.assertFalse(nsfw(["Female", "Romance"], safe_search=True))
        self.assertFalse(nsfw(["NSFW"], nsfw=False))  # an explicit flag is kept
        with patch.dict(os.environ, GEMS_NSFW_TAGS="Spicy, After Dark"):
            self.assertTrue(nsfw(["after-dark"]))
            self.assertIsNone(nsfw(["NSFW"]))
        safe = dict(app.discovery_searches())[app.DISCOVERY_SAFE_ROW]
        self.assertEqual(safe, ("", "", True, 0, 0, 0, False, frozenset(), None, None, ""))

    def test_chub_sends_query_fields_as_its_parameters(self):
        chub = sources.load("chub", UpstreamGate())
        params = chub.params(Query(text="elf", tags=("fantasy", "magic"), match_all=True,
                                   nsfw=False, min_days_ago=3, max_days_ago=90,
                                   author="drivai", include_forks=False), "trending", 2, None)
        self.assertEqual(params, dict(search="elf", first=200, page="2", sort="trending",
                                      venus="false", asc="false", nsfw="false",
                                      topics="fantasy,magic", inclusive_or="false",
                                      min_days_ago="3", max_days_ago="90", username="drivai",
                                      include_forks="false"))
        self.assertEqual(chub.params(Query(), "default", 1, 60)["first"], 60)


class CatalogTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.cat = app.Catalog(
            app.calculate_gem_scores,
            app.rarity,
            app.topic_rows,
            (5, 20),
            app.discovery_searches,
            app.favorite_confidence,
            app.rate_authors,
        )
        self.cat.path = Path(temp.name) / "catalog.db"
        patcher = patch.object(app, "catalog", self.cat)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client = app.app.test_client()
        app._rate_limits.clear()
        app._search_cache.clear()

    def test_empty_home_and_content(self):
        with patch.object(app.requests, "get", side_effect=AssertionError):
            self.assertFalse(self.client.get("/api/discovery").json["rows"])
            self.cat.ingest(
                [fixture("Adult", nsfw=True), fixture("Unknown", nsfw=None), fixture()],
                time.time(),
            )
            safe = self.client.get("/api/discovery?nsfw=false").json
            self.assertEqual(["Card"], [c["name"] for c in safe["heroes"]])

    def test_registry_preview_parity_and_dates(self):
        data = [
            fixture(t["label"], topics=t["tags"].split(","), tagline=t["query"])
            for _, t in app.topic_rows()
        ]
        data += [
            fixture("Too new", 6),
            fixture("Too old", 181),
            fixture("Boundary", 180),
            fixture("Unknown", created_at="bad"),
            fixture("Missing male", topics=["fempov", "human"]),
            fixture("Blocked", topics=["fempov", "male", "human", "feet"]),
            fixture("Few", favorites=14),
            fixture("No chats", chats=4),
            fixture("Fork", is_fork=True),
        ]
        self.cat.ingest(data, time.time())
        d = self.client.get("/api/discovery").json
        rows = {r["id"]: r for r in d["rows"]}
        for key, _ in app.topic_rows():
            self.assertIn(key, rows)
            full = self.client.get(
                "/api/catalog", query_string=dict(row=key, version=d["version"])
            ).json
            self.assertTrue(
                {c["name"] for c in rows[key]["cards"]}
                <= {c["name"] for c in full["results"]}
            )
        # Discovery has no age window: very new, very old and undated cards all count.
        rpg = ["RPG", "Too new", "Too old", "Boundary", "Unknown"]
        for row, names in [("gentlemen", ["Gentlemen"]), ("rpg", rpg)]:
            cards = self.client.get("/api/catalog?row=" + row).json["results"]
            self.assertCountEqual(names, [c["name"] for c in cards])
        self.assertEqual(self.client.get("/api/catalog?version=gone").status_code, 410)

    def test_topic_rows_follow_their_full_search(self):
        key = dict(app.discovery_searches())["rpg"]
        self.cat.ingest(
            [
                fixture("Upstream match", topics=["adventure"]),
                fixture("Local only"),
                fixture("Excluded", topics=["adventure", "feet"]),
            ],
            time.time(),
        )
        self.cat.record_search(
            "rpg",
            key,
            [{"author_path": "test/Upstream match"}, {"author_path": "test/Excluded"}],
            time.time(),
        )
        names = lambda row: [
            c["name"]
            for c in self.client.get("/api/catalog?row=" + row).json["results"]
        ]
        self.assertCountEqual(names("rpg"), ["Upstream match", "Excluded"])
        self.cat.record_search("gentlemen", ("outdated",), [], time.time())
        self.assertEqual(names("gentlemen"), [])  # falls back to local matching
        self.cat.record_search(
            "gentlemen",
            dict(app.discovery_searches())["gentlemen"],
            [{"author_path": "test/Excluded"}],
            time.time(),
        )
        self.assertEqual(names("gentlemen"), [])  # excluded tags still apply

    def test_catalog_and_rows_keep_each_searchs_own_score(self):
        key = dict(app.discovery_searches())["rpg"]
        scored = lambda name, gem, **extra: fixture(
            name, gem_score=gem, norm_depth=1, norm_conv=1, engagement=2, **extra
        )
        self.cat.ingest([scored("A", 5.0), scored("B", 9.0)], time.time())
        crown = self.client.get("/api/catalog?row=crown").json["results"]
        self.assertEqual([(c["name"], c["gem_score"]) for c in crown], [("B", 9.0), ("A", 5.0)])
        self.cat.record_search(
            "rpg",
            key,
            [
                dict(author_path="test/A", gem_score=40.0, norm_depth=3),
                dict(author_path="test/B", gem_score=2.0),
            ],
            time.time(),
        )
        self.cat.snapshots.clear()  # skip the bounded snapshot refresh cadence
        rpg = self.client.get("/api/catalog?row=rpg").json["results"]
        self.assertEqual([(c["name"], c["gem_score"]) for c in rpg], [("A", 40.0), ("B", 2.0)])
        self.assertEqual(rpg[0]["norm_depth"], 3)
        crown = self.client.get("/api/catalog?row=crown").json["results"]
        self.assertEqual([c["gem_score"] for c in crown], [9.0, 5.0])

    def test_instant_favorites_needs_depth_and_confidence(self):
        def fixture(name, **counts):
            return globals()["fixture"](
                name,
                smoothed_depth=app.calculate_smoothed_depth(
                    counts["messages"], counts["chats"]
                ),
                smoothed_conversion=app.calculate_smoothed_conversion(
                    counts["favorites"], counts["chats"], counts["downloads"]
                ),
                **counts,
            )

        cards = [
            # 7 favorites from 10 chats: a higher ratio than Proven, tiny sample.
            fixture("Small", favorites=7, chats=10, downloads=10, messages=1200),
            # 60% of a much larger audience: surely converts.
            fixture("Proven", favorites=300, chats=500, downloads=400, messages=20000),
            # Favorited on sight but barely talked to.
            fixture("Shallow", favorites=400, chats=500, downloads=500, messages=600),
            fixture("Filler", favorites=5, chats=100, downloads=100, messages=3000),
        ]
        self.cat.ingest(cards, time.time())
        names = [
            c["name"]
            for c in self.client.get("/api/catalog?row=conversion").json["results"]
        ]
        self.assertEqual(names[:2], ["Proven", "Small"])
        self.assertNotIn("Shallow", names)
        self.assertEqual(app.conversion_confidence(dict(chats=0, downloads=0)), 0)
        # Favorited by everyone who saw it, but only 13 people: not a sure thing.
        tiny = app.favorite_confidence(dict(favorites=13, chats=7, downloads=13))
        proven = app.favorite_confidence(dict(favorites=300, chats=500, downloads=400))
        self.assertLess(tiny, proven)

    def test_instant_favorites_uses_lowest_search_median_depth(self):
        def scored(name, median, depth=20.0):
            return fixture(
                name, gem_score=5.0, engagement=2, norm_depth=1, norm_conv=1,
                median_depth=median, smoothed_depth=depth,
            )

        now = time.time()
        deep_search, shallow_search = ("deep",), ("shallow",)
        # Both cards sit at depth 20, inside a search whose median is 30.
        self.cat.ingest([scored("Both", 30), scored("Deep only", 30)], now - 2, deep_search)
        # "Both" also appears in a search whose median is 10.
        self.cat.ingest([scored("Both", 10)], now - 1, shallow_search)
        # A newer ingest of the deep search must not drop the shallow median.
        self.cat.ingest([scored("Both", 30)], now, deep_search)
        names = [
            c["name"]
            for c in self.client.get("/api/catalog?row=conversion").json["results"]
        ]
        self.assertEqual(names, ["Both"])
        card = self.cat.snapshot(True)["cards"][0]
        self.assertNotIn("_median_depths", app.public(card))

    def test_seasonal_row_sorts_by_messages(self):
        tags = app.get_seasonal_topic()["tags"].split(",")
        self.cat.ingest(
            [
                fixture("Quiet gem", topics=tags, messages=900, gem_score=50.0,
                        engagement=2, norm_depth=1, norm_conv=1),
                fixture("Busy", topics=tags, messages=90000, gem_score=5.0,
                        engagement=2, norm_depth=1, norm_conv=1),
            ],
            time.time(),
        )
        cards = self.client.get("/api/catalog?row=seasonal").json["results"]
        self.assertEqual([c["name"] for c in cards], ["Busy", "Quiet gem"])
        crown = self.client.get("/api/catalog?row=crown").json["results"]
        self.assertEqual(crown[0]["name"], "Quiet gem")

    def test_row_search_all_link_runs_the_rows_own_search(self):
        self.cat.ingest([fixture()], time.time())
        crown = self.client.get("/api/catalog?row=crown").json
        self.assertIsNone(crown["search"])  # catalog-wide rows search everything
        for row, topic in app.topic_rows():
            with self.subTest(row):
                search = self.client.get("/api/catalog", query_string={"row": row}).json["search"]
                self.assertEqual(search.get("topics", "").lower(),
                                 ",".join(t.strip() for t in topic["tags"].split(",")).lower())
                # Same key as the row's discovery search: the click is a cache hit.
                with app.app.test_request_context("/api/query", query_string=search):
                    self.assertEqual(app.parameters()[0], app.topic_key(topic))

    def test_a_rows_own_search_becomes_the_rows_result(self):
        topic = app.get_seasonal_topic()
        search = app.row_search("seasonal")
        # Cards Chub's search found but the local fallback would not: no query
        # words in their name or tags.
        nodes = [dict(id=i, fullPath=f"elf/card-{i}", name=f"Card {i}", topics=["holiday"],
                      n_favorites=10 + i, nChats=40, nMessages=900, starCount=30,
                      createdAt="2025-01-01T00:00:00Z") for i in range(30)]
        with patch.object(app.source, "fetch", side_effect=[(nodes, 30)] + [([], 30)] * 100):
            results = self.client.get("/api/query", query_string=search).json["results"]
        self.assertEqual(len(results), 30)
        self.cat.snapshots.clear()
        row = self.client.get("/api/catalog?row=seasonal&limit=60").json
        self.assertEqual(row["total"], 30)
        # The background refresher counts the row as refreshed.
        refresher = Refresher(Mock(), self.cat, app.discovery_searches, app.SEARCH_CACHE_TTL)
        self.assertNotIn("seasonal", [r for r, _ in refresher.due()[0]])

    def test_seasonal_preview_is_strict_top_order(self):
        tags = app.get_seasonal_topic()["tags"].split(",")
        cards = [
            fixture(f"S{i:02}", topics=tags, author_path=f"a{i}/S{i:02}",
                    messages=1000 * (40 - i), gem_score=float(i),
                    engagement=2, norm_depth=1, norm_conv=1)
            for i in range(40)
        ]
        self.cat.ingest(cards, time.time())
        for bucket_seconds in ("3600", "7200"):
            with patch.dict(os.environ, {"GEMS_ROTATION_SECONDS": bucket_seconds}):
                self.cat.snapshots.clear()
                rows = {r["id"]: r for r in self.client.get("/api/discovery").json["rows"]}
                shown = [c["name"] for c in rows["seasonal"]["cards"]]
                heroes = {c["name"] for c in self.client.get("/api/discovery").json["heroes"]}
                expected = [n for n in (f"S{i:02}" for i in range(40)) if n not in heroes][:8]
                self.assertEqual(shown, expected)

    def test_authors_row_sums_cards_and_scores_like_a_card(self):
        def by(author, name, **counts):
            return fixture(f"{author} {name}", author=author, author_path=f"{author}/{name}", **counts)

        cards = [by("prolific", f"c{i}", favorites=10, chats=100, messages=2000, downloads=50) for i in range(4)]
        cards += [by("solo", f"c{i}", favorites=99) for i in range(3)]  # under 4 cards
        cards += [by("Anonymous", f"c{i}") for i in range(6)]
        cards += [by("second", f"c{i}", favorites=1, chats=10, messages=30, downloads=5) for i in range(5)]
        self.cat.ingest(cards, time.time())
        rows = {r["id"]: r for r in self.client.get("/api/discovery").json["rows"]}
        authors = {a["author"]: a for a in rows["authors"]["cards"]}
        self.assertEqual(set(authors), {"prolific", "second"})
        top = authors["prolific"]
        self.assertEqual(
            (top["card_count"], top["favorites"], top["chats"], top["messages"], top["downloads"]),
            (4, 40, 400, 8000, 200),
        )
        self.assertAlmostEqual(top["smoothed_depth"], app.calculate_smoothed_depth(8000, 400))
        self.assertAlmostEqual(
            top["smoothed_conversion"], app.calculate_smoothed_conversion(40, 400, 200)
        )
        # Medians come from the author pool, like a card's from its search.
        pool = app.rate_authors(self.cat.snapshot(True)["cards"])
        self.assertEqual({a["author"] for a in pool}, {"prolific", "second"})
        self.assertEqual(rows["authors"]["cards"][0]["author"], "prolific")

    def test_authors_see_all_lists_every_author_and_filters(self):
        cards = [
            fixture(f"{a} {i}", author=a, author_path=f"{a}/{i}", topics=[tag], favorites=f)
            for a, tag, f in [("alpha", "fantasy", 50), ("beta", "scifi", 5), ("Anonymous", "fantasy", 99)]
            for i in range(4)
        ]
        cards += [fixture(f"x{i}", author=f"a{i}", author_path=f"a{i}/x") for i in range(30)]
        self.cat.ingest(cards, time.time())
        full = self.client.get("/api/catalog?source=catalog&row=authors").json
        names = [c["author"] for c in full["results"]]
        self.assertEqual((full["total"], full["title"]), (2, "Authors"))
        self.assertEqual(names, ["alpha", "beta"])
        self.assertTrue(all("_tags" not in c for c in full["results"]))
        for query, expect in [("query=bet", ["beta"]), ("topics=fantasy", ["alpha"]),
                              ("sort=favorites", ["alpha", "beta"]), ("username=Alpha", ["alpha"])]:
            got = self.client.get("/api/catalog?row=authors&" + query).json["results"]
            self.assertEqual([c["author"] for c in got], expect, query)

    def test_username_search_filters_upstream_and_keys_separately(self):
        node = dict(id=1, fullPath="drivai/one", n_favorites=7, nChats=10, nMessages=100,
                    starCount=11, createdAt=fixture()["created_at"], name="One", topics=[])
        with patch.object(app.source, "fetch", return_value=([node], None)) as fetch:
            data = self.client.get("/api/query?username=Drivai").json
            self.assertEqual(data["total"], 1)
            self.assertTrue(all(call.args[0].author == "Drivai" for call in fetch.call_args_list))
            calls = fetch.call_count
            self.client.get("/api/query")  # a plain search is a different cache entry
            self.assertGreater(fetch.call_count, calls)
        with app.app.test_request_context("/api/query?username=bad name!"):
            self.assertEqual(app.parameters()[0][10], "")
        response = Mock(status_code=200)
        response.json.return_value = {"data": {"nodes": []}}
        with patch.object(app.requests, "get", return_value=response) as get:
            app.source.fetch(Query(author="Drivai"), "default", 1, time.monotonic() + 5)
        self.assertEqual(get.call_args.kwargs["params"]["username"], "Drivai")

    def test_search_pages_stop_when_results_run_out(self):
        per = app.source.page_size
        sorts = len(app.source.sorts)

        def pages(count, sizes):
            def fetch(query, sort, pg, deadline, limit=None):
                size = sizes(pg)
                nodes = [dict(fullPath=f"u/{sort}{pg}-{i}") for i in range(size)]
                return nodes, count
            return fetch

        def run(count, sizes):
            app._search_cache.clear()
            with patch.object(app.source, "fetch", side_effect=pages(count, sizes)) as fetch:
                with app.app.test_request_context("/api/query?q=x"):
                    key = app.parameters()[0]
                job = Mock(key=key, deadline=time.monotonic() + 30, completed=0, total=0)
                app.execute(job)
                return fetch.call_count, job

        # 250 matches: a full page then a short one the count confirms is last.
        calls, job = run(250, lambda pg: per if pg == 1 else (50 if pg == 2 else 0))
        self.assertEqual(calls, 2 * sorts)
        self.assertEqual(job.total, 2 * sorts)
        self.assertEqual(job.completed, job.total)
        # No count: a short page is not trusted; the empty page after it ends the sort.
        calls, _ = run(None, lambda pg: per if pg == 1 else (50 if pg == 2 else 0))
        self.assertEqual(calls, 3 * sorts)
        # A short page in the middle (count says more) does not stop the sort.
        calls, _ = run(3000, lambda pg: 150)
        self.assertEqual(calls, app.source.max_pages * sorts)
        # A short page the count confirms is last ends the sort; a full page never
        # does on the count alone (one extra request is cheaper than a lost page).
        self.assertFalse(app.more_pages(1, [0], 1))
        self.assertTrue(app.more_pages(1, [0] * per, per))
        self.assertFalse(app.more_pages(app.source.max_pages, [0] * per, None))
        self.assertTrue(app.more_pages(1, [0] * per, None))

    def test_fetch_reports_match_count(self):
        response = Mock(status_code=200)
        for count, expected in [(250, 250), ("250", None), (True, None), (-1, None)]:
            response.json.return_value = {"data": {"nodes": [], "count": count}}
            with patch.object(app.requests, "get", return_value=response):
                self.assertEqual(app.source.fetch(Query(), "default", 1, time.monotonic() + 5), ([], expected))
        response.json.return_value = {"data": {"nodes": []}}
        with patch.object(app.requests, "get", return_value=response):
            self.assertEqual(app.source.fetch(Query(), "default", 1, time.monotonic() + 5), ([], None))

    def test_showcase_does_not_cache_failed_topics_for_a_day(self):
        topics = len(list(app.topic_rows()))
        previous = [dict(label="old", cards=[1])]
        app._showcase_cache = {"data": previous, "ts": 0}
        try:
            with patch.object(app, "fetch_showcase_topic", return_value=None):
                self.assertIs(app.get_showcase_data(), previous)
            age = time.time() - app._showcase_cache["ts"]
            self.assertAlmostEqual(age, app.SHOWCASE_CACHE_TTL - app.SHOWCASE_RETRY_SECONDS, delta=5)
            app._showcase_cache = {"data": None, "ts": 0}
            calls = iter([None] + [[]] * (topics - 1))
            with patch.object(app, "fetch_showcase_topic", side_effect=lambda *a: next(calls)):
                data = app.get_showcase_data()
            self.assertEqual(len(data), topics)
            self.assertLess(app._showcase_cache["ts"], time.time() - app.SHOWCASE_CACHE_TTL + 600)
            with patch.object(app, "fetch_showcase_topic", return_value=[]):
                app._showcase_cache["ts"] = 0
                app.get_showcase_data()
            self.assertAlmostEqual(app._showcase_cache["ts"], time.time(), delta=5)
        finally:
            app._showcase_cache = {"data": None, "ts": 0}

    def test_search_requests_newest_first_and_distinct_pools(self):
        self.assertNotIn("n_favorites", app.source.sorts)
        self.assertIn("last_activity_at", app.source.sorts)
        response = Mock(status_code=200)
        response.json.return_value = {"data": {"nodes": []}}
        with patch.object(app.requests, "get", return_value=response) as get:
            app.source.fetch(Query(), "created_at", 1, time.monotonic() + 5)
        self.assertEqual(get.call_args.kwargs["params"]["asc"], "false")

    def test_refresher_resolves_each_search_and_requeues_on_expiry(self):
        node = dict(
            id=1,
            fullPath="u/one",
            n_favorites=20,
            nChats=10,
            nMessages=100,
            starCount=11,
            createdAt=fixture()["created_at"],
            name="One",
            topics=["rpg"],
        )
        searches = app.discovery_searches()
        refresher = Refresher(
            app.scheduler, self.cat, app.discovery_searches, app.SEARCH_CACHE_TTL
        )
        pages = len(app.source.sorts) * app.source.max_pages
        with patch.object(app.source, "fetch", return_value=([node], None)) as fetch:
            drain(refresher)
            wake = refresher.due()[1]
            self.assertEqual(fetch.call_count, len(searches) * pages)
            self.assertEqual(set(self.cat.refreshed()), {row for row, _ in searches})
            self.assertGreater(wake, time.time() + app.SEARCH_CACHE_TTL - 60)
            rows = {r["id"]: r for r in self.client.get("/api/discovery").json["rows"]}
            self.assertEqual([c["name"] for c in rows["rpg"]["cards"]], ["One"])
            drain(refresher)
            self.assertEqual(fetch.call_count, len(searches) * pages)
            app._search_cache.clear()
            with patch.object(
                app.time, "time", return_value=time.time() + app.SEARCH_CACHE_TTL
            ), patch(
                "discovery.time.time",
                return_value=time.time() + app.SEARCH_CACHE_TTL,
            ):
                drain(refresher)
            self.assertEqual(fetch.call_count, 2 * len(searches) * pages)

    def test_scoring_version_change_requeues_discovery(self):
        import discovery

        refresher = Refresher(
            app.scheduler, self.cat, app.discovery_searches, app.SEARCH_CACHE_TTL
        )
        for row, key in app.discovery_searches():
            self.cat.record_search(row, key, [], time.time())
        self.assertEqual(refresher.due()[0], [])
        with patch.object(discovery, "SCORE_VERSION", discovery.SCORE_VERSION + 1):
            self.assertEqual(len(refresher.due()[0]), len(app.discovery_searches()))

    def test_refresher_backs_off_failed_searches(self):
        refresher = Refresher(
            app.scheduler, self.cat, app.discovery_searches, app.SEARCH_CACHE_TTL
        )
        with patch.object(app.source, "fetch", side_effect=RuntimeError("down")):
            drain(refresher)
            wake = refresher.due()[1]
        self.assertFalse(self.cat.refreshed())
        self.assertEqual(set(refresher.failed), {r for r, _ in app.discovery_searches()})
        self.assertLessEqual(wake, time.time() + refresher.retry_after)
        self.assertEqual(refresher.due()[0], [])

    def test_refresher_spaces_searches_and_waits_out_cooldown(self):
        pause = [600]
        refresher = Refresher(
            app.scheduler, self.cat, app.discovery_searches, app.SEARCH_CACHE_TTL,
            cooldown=lambda: pause[0],
        )
        with patch.object(app.source, "fetch", return_value=([], None)) as fetch:
            wake = refresher.run_once()
            self.assertEqual(fetch.call_count, 0)
            self.assertGreaterEqual(wake, time.time() + 590)
            pause[0] = 0
            wake = refresher.run_once()
        self.assertEqual(fetch.call_count, len(app.source.sorts))  # empty page 1 ends each sort
        self.assertTrue(refresher.due()[0])
        self.assertGreaterEqual(wake, time.time() + refresher.spacing - 5)

    def test_refresher_failures_back_off_exponentially(self):
        refresher = Refresher(
            app.scheduler, self.cat, app.discovery_searches, app.SEARCH_CACHE_TTL
        )
        row = app.discovery_searches()[0][0]
        delays = []
        with patch.object(app.source, "fetch", side_effect=RuntimeError("down")):
            for _ in range(3):
                refresher.failed.clear()
                before = time.time()
                refresher.run_once()
                delays.append(refresher.failed[row] - before)
        self.assertAlmostEqual(delays[1], 2 * delays[0], delta=2)
        self.assertAlmostEqual(delays[2], 4 * delays[0], delta=2)

    def test_safe_search_fills_safe_mode_and_the_mark_is_kept(self):
        now = time.time()
        # The catalog-wide search sees everything with unknown classification...
        self.cat.ingest([fixture("Quiet", nsfw=None), fixture("Spicy", nsfw=True)], now - 2)
        self.assertFalse(self.cat.snapshot(False)["cards"])
        # ...the safe-mode search marks what Chub considers safe...
        self.cat.ingest([fixture("Quiet", nsfw=False)], now - 1)
        # ...and a later all-content search does not undo it.
        self.cat.ingest([fixture("Quiet", nsfw=None)], now)
        self.cat.snapshots.clear()
        self.assertEqual([c["name"] for c in self.cat.snapshot(False)["cards"]], ["Quiet"])

    def test_only_newest_snapshots_are_kept(self):
        self.cat.ingest([fixture()], time.time())
        versions = []
        for _ in range(4):
            self.cat.revision += 1
            with patch("discovery.time.time", return_value=time.time() + 31 * (len(versions) + 1)):
                versions.append(self.cat.snapshot(True)["version"])
        self.cat.snapshot(False)
        kept = [v for adult, v in self.cat.snapshots if adult]
        self.assertEqual(kept, versions[-2:])
        self.assertEqual(len(self.cat.snapshots), 3)  # plus one safe-mode snapshot
        old = self.client.get("/api/catalog", query_string=dict(version=versions[0]))
        self.assertEqual(old.status_code, 410)

    def test_window_rollover(self):
        for month, day, label in [
            (2, 6, "Goth"),
            (2, 7, "Valentine's"),
            (2, 22, "Goth"),
            (3, 31, "April Fools"),
            (4, 3, "Easter"),
            (5, 15, "Summer"),
            (11, 19, "Goth"),
            (12, 1, "Christmas"),
        ]:
            self.assertEqual(
                label, app.get_seasonal_topic(date(2025, month, day))["label"]
            )

    def test_upsert_rename_fallback_persistence(self):
        now = time.time()
        self.cat.ingest([fixture(id=None, tagline="Keep")], now - 3)
        self.cat.ingest([fixture(tagline="")], now - 2)
        self.cat.ingest([fixture(author_path="test/renamed", tagline="")], now - 1)
        reopened = app.Catalog(
            app.calculate_gem_scores, app.rarity, app.topic_rows, (5, 20)
        )
        reopened.path = self.cat.path
        cards = reopened.snapshot(True)["cards"]
        self.assertEqual(len(cards), 1)
        self.assertEqual(
            (cards[0]["tagline"], cards[0]["author_path"]), ("Keep", "test/renamed")
        )

    def test_search_score_cache_and_background_ingestion(self):
        node = dict(
            id=1,
            fullPath="u/one",
            n_favorites=7,
            nChats=10,
            nMessages=100,
            starCount=11,
            createdAt=fixture()["created_at"],
            name="One",
            topics=["rpg"],
        )
        with patch.object(app.source, "fetch", return_value=([node], None)) as fetch:
            response = self.client.get("/api/query").json
            self.assertEqual(
                fetch.call_count, len(app.source.sorts) * app.source.max_pages
            )
            self.assertEqual(response["pool_size_unique"], 1)
            self.assertAlmostEqual(
                response["results"][0]["gem_score"], 2 * app.math.log(8)
            )
            self.assertEqual(
                self.client.post("/api/search?sort=depth").json["source"],
                "search cache",
            )
            self.assertEqual(len(self.cat.snapshot(True)["cards"]), 1)
            self.client.get("/api/discovery")
            self.assertEqual(
                fetch.call_count, len(app.source.sorts) * app.source.max_pages
            )

    def test_failed_page_and_stale_cache(self):
        with patch.object(app.source, "fetch", side_effect=RuntimeError("upstream")):
            self.assertEqual(self.client.get("/api/query").status_code, 502)
            self.assertFalse(app._search_cache)
            with app.app.test_request_context("/api/query"):
                key, _ = app.parameters()
            app._search_cache[key] = dict(
                processed=[],
                pool_size_raw=0,
                pool_size_unique=0,
                total=0,
                ts=time.time() - app.SEARCH_CACHE_TTL - 1,
            )
            self.assertTrue(self.client.get("/api/query").json["stale"])

    def test_async_routes_coalesce_and_leave_catalog_responsive(self):
        started, release = threading.Event(), threading.Event()

        def work(job):
            started.set()
            release.wait(2)
            return dict(processed=[], pool_size_raw=0, pool_size_unique=0, total=0)

        scheduler = Scheduler(work)
        scheduler.capacity = 1
        with patch.object(app, "scheduler", scheduler):
            one = self.client.post("/api/search?topics=A,b").json["token"]
            self.assertTrue(started.wait(1))
            two = self.client.post("/api/search?topics=b,a&sort=depth").json["token"]
            queued = self.client.post("/api/search?query=other").json["token"]
            self.assertEqual(
                self.client.get("/api/search/" + queued).json["position"], 1
            )
            self.assertEqual(
                self.client.post("/api/search?nsfw=false").status_code, 503
            )
            with patch.object(app.gate, "until", time.monotonic() + 5):
                self.assertEqual(
                    self.client.get("/api/search/" + two).json["state"], "cooldown"
                )
                self.assertEqual(self.client.get("/api/discovery").status_code, 200)
            self.client.delete("/api/search/" + one)
            self.assertEqual(self.client.get("/api/search/" + one).status_code, 410)
            self.client.delete("/api/search/" + queued)
            job = scheduler.tokens[two][0]
            release.set()
            self.assertTrue(job.done.wait(1))
            self.assertEqual(
                self.client.get("/api/search/" + two).json["state"], "completed"
            )
            self.assertEqual(self.client.get("/api/queue").json["coalesced"], 1)

    def test_incomplete_refresh_preserves_known_counts_and_date(self):
        now = time.time()
        self.cat.ingest([fixture()], now - 1)
        self.cat.ingest(
            [fixture(messages=0, created_at="invalid", _missing_counts=["messages"])],
            now,
        )
        c = self.cat.snapshot(True)["cards"][0]
        self.assertEqual(c["messages"], 800)
        self.assertEqual(c["days_old"], 7)
        self.assertEqual(c["engagement_refreshed"], now - 1)

    def test_auth(self):
        with patch.multiple(
            app, AUTH_ENABLED=True, AUTH_USERNAME="u", AUTH_PASSWORD="p"
        ):
            for path in [
                "/",
                "/search",
                "/api/catalog",
                "/api/discovery",
                "/api/search/token",
                "/rss",
                "/api/queue",
            ]:
                self.assertEqual(self.client.get(path).status_code, 401)
            self.assertEqual(
                self.client.get(
                    "/", headers={"Authorization": "Basic dTpw"}
                ).status_code,
                200,
            )


class BooruSource(Source):
    """A Botbooru-like site: favorites, downloads and views, no chats or messages."""

    name, label = "booru", "Booru"
    sorts = ("favorites",)
    page_size, max_pages, showcase_sort = 50, 1, "favorites"
    counts = ("favorites", "downloads")
    exposure = ("views",)
    rose_conversion = 0.05

    def __init__(self, gate, posts=()):
        super().__init__(gate)
        self.posts = list(posts)

    def fetch(self, query, sort, page, deadline, limit=None):
        return (self.posts if page == 1 else []), len(self.posts)

    def card(self, raw, query):
        return {
            "id": raw["id"], "author_path": "booru/" + raw["id"], "name": raw["id"].title(),
            "author": "writer", "url": "https://booru.example/post/" + raw["id"],
            "avatar_url": "", "tagline": "", "created_at": "", "topics": ["rpg"],
            "favorites": raw["favs"], "chats": 0, "messages": 0, "downloads": raw["dls"],
            "views": raw["views"], "nsfw": False, "is_fork": False,
            "_missing_counts": ["chats", "messages"],
        }


def post(key, favs, views, dls=None):
    return dict(id=key, favs=favs, views=views, dls=views // 4 if dls is None else dls)


class MissingCountsTests(unittest.TestCase):
    """Scoring a source that does not report every count (Botbooru has no chats)."""

    def setUp(self):
        app._search_cache.clear()
        app._rate_limits.clear()
        self.client = app.app.test_client()

    def booru(self, posts=()):
        return BooruSource(UpstreamGate(label="Booru"), posts)

    def test_signals_follow_what_the_source_reports(self):
        chub = sources.load("chub", UpstreamGate()).signals
        self.assertEqual((chub.depth, chub.conversion, chub.exposure),
                         (True, True, ("chats", "downloads")))
        booru = self.booru().signals
        self.assertEqual((booru.depth, booru.conversion, booru.exposure), (False, True, ("views",)))
        self.assertEqual(booru.exposure_of(dict(views=90, downloads=10)), 90)

        def signals(**attrs):
            return Signals.of(type("Site", (BooruSource,), attrs)(UpstreamGate()))

        # The default exposure drops counts the site does not report.
        self.assertEqual(signals(exposure=("chats", "downloads")).exposure, ("downloads",))
        chats_only = signals(counts=("favorites", "chats", "messages"), exposure=("chats", "downloads"))
        self.assertEqual((chats_only.depth, chats_only.exposure), (True, ("chats",)))
        for bad in (dict(counts=("chats", "messages")),  # nothing to favor by
                    dict(counts=("favorites",), exposure=("chats",)),  # no signal at all
                    dict(counts=("favorites", "likes"))):  # not a Gems count
            with self.subTest(bad), self.assertRaises(ValueError):
                signals(**bad)

    def test_one_signal_scores_on_the_same_scale_as_two(self):
        def at_median(depth, conv):
            pool = [dict(favorites=f, smoothed_depth=d, smoothed_conversion=c)
                    for f, d, c in ((10, depth, conv), (10, depth and depth * 2, conv and conv * 2),
                                    (10, depth and depth / 2, conv and conv / 2))]
            return app.calculate_gem_scores(pool)[0]

        both, conv_only = at_median(20.0, 0.1), at_median(None, 0.1)
        self.assertAlmostEqual(both["engagement"], 2.0)
        self.assertAlmostEqual(conv_only["engagement"], 2.0)
        self.assertAlmostEqual(conv_only["gem_score"], both["gem_score"])
        self.assertIsNone(conv_only["norm_depth"])
        self.assertIsNone(conv_only["median_depth"])

    def test_search_scores_without_depth(self):
        posts = [post("hit", favs=400, views=2000), post("seen", favs=40, views=8000),
                 post("new", favs=3, views=30)]
        with patch.object(app, "source", self.booru(posts)):
            # Minimums on counts the site lacks are dropped, not failed by every card.
            data = self.client.get("/api/query?min_chats=50&min_msgs=500&sort=depth").json
            by_id = {c["author_path"]: c for c in data["results"]}
            self.assertEqual(set(by_id), {"booru/hit", "booru/seen", "booru/new"})
            hit = by_id["booru/hit"]
            self.assertIsNone(hit["smoothed_depth"])
            self.assertIsNone(hit["raw_depth"])
            self.assertIsNone(hit["norm_depth"])
            # Conversion uses views, the source's exposure, not chats + downloads.
            self.assertAlmostEqual(hit["smoothed_conversion"], app.calculate_smoothed_conversion(400, 2000, 0))
            self.assertAlmostEqual(hit["raw_conversion"], 400 / 2000)
            # A depth sort is not offered, so the request falls back to Gem Score order.
            self.assertEqual(data["results"][0]["author_path"], "booru/hit")
            # Rose uses the source's own threshold; Sapphire cannot happen without depth.
            self.assertEqual(hit["rarity"], "Rose")
            self.assertNotIn("Sapphire", {c["rarity"] for c in data["results"]})
            page = self.client.get("/").get_data(as_text=True)
            self.assertIn('data-counts="favorites,downloads"', page)
            self.assertNotIn('name="min_chats"', page)
            self.assertNotIn('value="depth"', page)
            self.assertIn('value="conversion"', page)
            rss = self.client.get("/rss")
            self.assertEqual(rss.status_code, 200)

    def test_catalog_rows_without_depth(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        booru = self.booru()
        cat = app.Catalog(app.score_catalog, app.rarity, app.topic_rows, (0, 0),
                          app.discovery_searches, app.favorite_confidence, app.rate_authors,
                          path=Path(temp.name) / "booru.db", counts=lambda: booru.signals.counts)
        tags = app.get_seasonal_topic()["tags"].split(",")

        def card(name, favs, views, **extra):
            raw = booru.card(post(name.lower(), favs, views), Query())
            return {**raw, "name": name, "topics": tags, "_missing_counts": ["chats", "messages"],
                    **extra}

        with patch.object(app, "source", booru), patch.object(app, "catalog", cat):
            cat.ingest([card("Loved", 300, 900), card("Seen", 30, 9000), card("Few", 2, 10),
                        card("Mid", 60, 1500), card("Writer", 50, 1000)], time.time())
            rows = {r["id"]: r for r in cat.snapshot(True)["rows"].values()}
            self.assertFalse(rows["depth"]["cards"])  # no depth signal: no Deep Discoveries
            self.assertEqual(rows["conversion"]["reason"], "Reliably favorited")
            self.assertEqual(rows["conversion"]["cards"][0]["name"], "Loved")
            self.assertEqual(rows["seasonal"]["sort"], "gem_score")  # no messages to sort by
            self.assertEqual(rows["crown"]["cards"][0]["name"], "Loved")
            author = rows["authors"]["cards"][0]
            self.assertEqual(author["views"], 900 + 9000 + 10 + 1500 + 1000)
            self.assertIsNone(author["smoothed_depth"])
            home = self.client.get("/api/discovery").json
            self.assertNotIn("depth", [r["id"] for r in home["rows"]])


class SnapshotTests(unittest.TestCase):
    """Snapshots are rebuilt off the request path, and kept while unchanged."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "catalog.db"
        env = patch.dict(os.environ, GEMS_ROTATION_SECONDS="999999999")  # no rotation mid-test
        env.start()
        self.addCleanup(env.stop)

    def catalog(self, background):
        cat = app.Catalog(app.calculate_gem_scores, app.rarity, app.topic_rows, (5, 20),
                          path=self.path, background=background)
        cat.ingest([fixture()], time.time())
        return cat

    def later(self, seconds):
        return patch("discovery.time.time", return_value=time.time() + seconds)

    def test_unchanged_snapshot_is_kept_while_idle(self):
        cat = self.catalog(background=False)
        first = cat.snapshot(True)["version"]
        with self.later(3600):  # an hour without visitors or ingests
            self.assertEqual(cat.snapshot(True)["version"], first)
            self.assertIsNotNone(cat.snapshot(True, first))

    def test_superseded_snapshots_expire_but_the_newest_stays(self):
        cat = self.catalog(background=False)
        old = cat.snapshot(True)["version"]
        cat.ingest([fixture("Other")], time.time())
        with self.later(31):
            new = cat.snapshot(True)["version"]
            self.assertNotEqual(new, old)
            self.assertIsNotNone(cat.snapshot(True, old))  # open pages keep paging
        with self.later(31 + 901):
            self.assertIsNone(cat.snapshot(True, old))
            self.assertEqual(cat.snapshot(True)["version"], new)

    def test_outdated_snapshot_is_served_while_one_rebuild_runs(self):
        cat = self.catalog(background=True)
        first = cat.snapshot(True)  # nothing to serve yet: this one waits for a build
        self.assertEqual([c["name"] for c in first["cards"]], ["Card"])
        cat.ingest([fixture("Other")], time.time())
        release, started = threading.Event(), threading.Event()
        compute = cat.compute
        calls = []

        def slow(*args):
            calls.append(args)
            started.set()
            release.wait(5)
            return compute(*args)

        with patch.object(cat, "compute", side_effect=slow), self.later(31):
            served = [cat.snapshot(True) for _ in range(3)]
            self.assertTrue(started.wait(5))
            self.assertTrue(all(s is first for s in served))  # no request waited
            self.assertEqual(len(calls), 1)  # one rebuild, however many requests
            self.assertIsNotNone(cat.snapshot(True, first["version"]))  # lock not held
            release.set()
            for _ in range(100):
                if not cat.rebuilding:
                    break
                time.sleep(0.02)
            fresh = cat.snapshot(True)
        self.assertEqual(sorted(c["name"] for c in fresh["cards"]), ["Card", "Other"])

    def test_warm_builds_both_settings_in_the_background(self):
        cat = self.catalog(background=True)
        cat.warm()
        for _ in range(100):
            if len(cat.snapshots) == 2 and not cat.rebuilding:
                break
            time.sleep(0.02)
        self.assertEqual(sorted(adult for adult, _ in cat.snapshots), [False, True])
        cat.warm()  # already built: nothing more to do
        self.assertFalse(cat.rebuilding)


class SchedulerTests(unittest.TestCase):
    def test_fifo_coalescing_detach_expiry_and_capacity(self):
        started, release = threading.Event(), threading.Event()

        def run(job):
            started.set()
            release.wait(3)
            return {"key": job.key}

        s = Scheduler(run)
        s.capacity = 1
        first, j = s.submit(("a",), "depth")
        self.assertTrue(started.wait(1))
        other, same = s.submit(("a",), "favorites")
        self.assertIs(j, same)
        queued, q = s.submit(("b",), "depth")
        with self.assertRaises(Busy):
            s.submit(("c",), "depth")
        self.assertTrue(s.detach(first))
        self.assertIn(other, s.tokens)
        s.detach(queued)
        self.assertEqual(q.state, "cancelled")
        _, q = s.submit(("b",), "depth")
        q.created -= s.queue_ttl + 1
        s.clean()
        self.assertEqual(q.state, "expired")
        s.detach(other)
        release.set()
        self.assertTrue(j.done.wait(2))
        self.assertEqual(j.state, "completed")
        last_token, last = s.submit(("z",), "depth")
        last.done.wait(2)
        last.ended -= s.status_ttl + 1
        s.clean()
        self.assertNotIn(last_token, s.tokens)

    def test_429_gate_resume_and_deadline(self):
        g = UpstreamGate()
        rate = Mock(status_code=429, headers={"Retry-After": "0.05"})
        good = Mock(status_code=200)
        send = Mock(side_effect=[rate, good])
        start = time.monotonic()
        self.assertIs(g.request(send, start + 2), good)
        self.assertGreaterEqual(time.monotonic() - start, 0.05)
        self.assertEqual(g.events, 1)
        g.until = time.monotonic() + 5
        with self.assertRaises(Blocked):
            g.request(send, time.monotonic() + 1)
        self.assertEqual(send.call_count, 2)

    def test_requests_are_spaced_by_interval(self):
        g = UpstreamGate()
        g.interval = 0.05
        send = Mock(return_value=Mock(status_code=200, headers={}))
        start = time.monotonic()
        for _ in range(3):
            g.request(send, start + 2)
        self.assertGreaterEqual(time.monotonic() - start, 0.1)

    def test_refusals_are_logged_with_diagnostics(self):
        g = UpstreamGate()
        g.interval = 0
        banned = Mock(status_code=403, text="<title>Blocked</title>\n  Sorry",
                      headers={"server": "cloudflare", "cf-ray": "abc-IAD", "cf-mitigated": "challenge"})
        with self.assertLogs("gems.upstream", "WARNING") as logs:
            with self.assertRaises(Blocked):
                g.request(Mock(return_value=banned), time.monotonic() + 5)
        line = logs.output[0]
        for part in ("403", "server=cloudflare", "cf-ray=abc-IAD", "cf-mitigated=challenge",
                     "body='<title>Blocked</title> Sorry'", "1 requests in last 60s", "block #1"):
            self.assertIn(part, line)
        g.until = 0
        broken = Mock(status_code=500, text="oops", headers={})
        broken.raise_for_status.side_effect = RuntimeError("500")
        with self.assertLogs("gems.upstream", "WARNING") as logs:
            with self.assertRaises(RuntimeError):
                g.request(Mock(return_value=broken), time.monotonic() + 5)
        self.assertIn("Upstream request failed: 500 body='oops' [2 requests", logs.output[0])

    def test_ban_pauses_all_requests_and_doubles(self):
        g = UpstreamGate()
        g.interval = 0
        banned = Mock(status_code=403, headers={})
        challenge = Mock(status_code=200, headers={"cf-mitigated": "challenge"})
        send = Mock(side_effect=[banned])
        with self.assertRaises(Blocked):
            g.request(send, time.monotonic() + 5)
        self.assertAlmostEqual(g.cooldown(), g.ban_base, delta=5)
        with self.assertRaises(Blocked):
            g.request(send, time.monotonic() + 5)
        self.assertEqual(send.call_count, 1)  # no request while banned
        g.until = 0
        send = Mock(side_effect=[challenge])
        with self.assertRaises(Blocked):
            g.request(send, time.monotonic() + 5)
        self.assertAlmostEqual(g.cooldown(), 2 * g.ban_base, delta=5)
        g.until = 0
        g.request(Mock(return_value=Mock(status_code=200, headers={})), time.monotonic() + 5)
        self.assertEqual(g.bans, 0)
        g.bans = 30
        self.assertEqual(min(g.ban_max, g.ban_base * 2**g.bans), g.ban_max)


if __name__ == "__main__":
    unittest.main()
