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
        with patch.object(app, "fetch_chub_page", return_value=([node], None)) as fetch:
            data = self.client.get("/api/query?username=Drivai").json
            self.assertEqual(data["total"], 1)
            self.assertTrue(all(call.args[-1] == "Drivai" for call in fetch.call_args_list))
            calls = fetch.call_count
            self.client.get("/api/query")  # a plain search is a different cache entry
            self.assertGreater(fetch.call_count, calls)
        with app.app.test_request_context("/api/query?username=bad name!"):
            self.assertEqual(app.parameters()[0][10], "")
        response = Mock(status_code=200)
        response.json.return_value = {"data": {"nodes": []}}
        with patch.object(app.requests, "get", return_value=response) as get:
            app.fetch_chub_page("", 1, "default", True, {}, username="Drivai")
        self.assertEqual(get.call_args.kwargs["params"]["username"], "Drivai")

    def test_search_pages_stop_when_results_run_out(self):
        per = app.API_PER_PAGE
        sorts = len(app.SORT_STRATEGIES)

        def pages(count, sizes):
            def fetch(query, pg, *args, **kwargs):
                size = sizes(pg)
                nodes = [dict(fullPath=f"u/{kwargs.get('username', '')}{pg}-{i}") for i in range(size)]
                return nodes, count
            return fetch

        def run(count, sizes):
            app._search_cache.clear()
            with patch.object(app, "fetch_chub_page", side_effect=pages(count, sizes)) as fetch:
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
        self.assertEqual(calls, app.PAGES_PER_SORT * sorts)
        # A short page the count confirms is last ends the sort; a full page never
        # does on the count alone (one extra request is cheaper than a lost page).
        self.assertFalse(app.more_pages(1, [0], 1))
        self.assertTrue(app.more_pages(1, [0] * per, per))
        self.assertFalse(app.more_pages(app.PAGES_PER_SORT, [0] * per, None))
        self.assertTrue(app.more_pages(1, [0] * per, None))

    def test_fetch_reports_match_count(self):
        response = Mock(status_code=200)
        for count, expected in [(250, 250), ("250", None), (True, None), (-1, None)]:
            response.json.return_value = {"data": {"nodes": [], "count": count}}
            with patch.object(app.requests, "get", return_value=response):
                self.assertEqual(app.fetch_chub_page("", 1, "default", True, {}), ([], expected))
        response.json.return_value = {"data": {"nodes": []}}
        with patch.object(app.requests, "get", return_value=response):
            self.assertEqual(app.fetch_chub_page("", 1, "default", True, {}), ([], None))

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
        self.assertNotIn("n_favorites", app.SORT_STRATEGIES)
        self.assertIn("last_activity_at", app.SORT_STRATEGIES)
        response = Mock(status_code=200)
        response.json.return_value = {"data": {"nodes": []}}
        with patch.object(app.requests, "get", return_value=response) as get:
            app.fetch_chub_page("", 1, "created_at", True, {})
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
        pages = len(app.SORT_STRATEGIES) * app.PAGES_PER_SORT
        with patch.object(app, "fetch_chub_page", return_value=([node], None)) as fetch:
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
        with patch.object(app, "fetch_chub_page", side_effect=RuntimeError("down")):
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
        with patch.object(app, "fetch_chub_page", return_value=([], None)) as fetch:
            wake = refresher.run_once()
            self.assertEqual(fetch.call_count, 0)
            self.assertGreaterEqual(wake, time.time() + 590)
            pause[0] = 0
            wake = refresher.run_once()
        self.assertEqual(fetch.call_count, len(app.SORT_STRATEGIES))  # empty page 1 ends each sort
        self.assertTrue(refresher.due()[0])
        self.assertGreaterEqual(wake, time.time() + refresher.spacing - 5)

    def test_refresher_failures_back_off_exponentially(self):
        refresher = Refresher(
            app.scheduler, self.cat, app.discovery_searches, app.SEARCH_CACHE_TTL
        )
        row = app.discovery_searches()[0][0]
        delays = []
        with patch.object(app, "fetch_chub_page", side_effect=RuntimeError("down")):
            for _ in range(3):
                refresher.failed.clear()
                before = time.time()
                refresher.run_once()
                delays.append(refresher.failed[row] - before)
        self.assertAlmostEqual(delays[1], 2 * delays[0], delta=2)
        self.assertAlmostEqual(delays[2], 4 * delays[0], delta=2)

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
        with patch.object(app, "fetch_chub_page", return_value=([node], None)) as fetch:
            response = self.client.get("/api/query").json
            self.assertEqual(
                fetch.call_count, len(app.SORT_STRATEGIES) * app.PAGES_PER_SORT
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
                fetch.call_count, len(app.SORT_STRATEGIES) * app.PAGES_PER_SORT
            )

    def test_failed_page_and_stale_cache(self):
        with patch.object(app, "fetch_chub_page", side_effect=RuntimeError("upstream")):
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
        self.assertIn("Chub request failed: 500 body='oops' [2 requests", logs.output[0])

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
