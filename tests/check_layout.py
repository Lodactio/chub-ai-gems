"""Run with playwright and Pillow installed. Pass --capture to update review images."""

import os
import sys
import time
import threading
import tempfile
from pathlib import Path
from io import BytesIO
from flask import send_from_directory
from werkzeug.serving import make_server
from PIL import Image
from playwright.sync_api import sync_playwright, expect

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import app
from test_discovery import fixture


def run(directory, capture):
    app.catalog.path = directory / "fixture.sqlite3"
    server = make_server("127.0.0.1", 0, app.app, threaded=True)
    origin = f"http://127.0.0.1:{server.server_port}"
    out = ROOT / "docs/previews"
    errors = []
    source = Image.open(ROOT / "Screenshot.png")
    samples = [
        ("Indigo", "A city of neon after dark", (843, 249, 951, 429)),
        ("Yu Yu", "An unexpected guest", (504, 579, 630, 757)),
        ("Azura", "Chronicles of the crystal sky", (1278, 579, 1403, 758)),
        ("Mira", "The midnight express", (890, 582, 1014, 757)),
        ("Solstice", "The frozen citadel", (1278, 772, 1403, 941)),
        ("Morrigan", "The lunar archive", (505, 770, 625, 941)),
        ("Redshift", "Across the frontier", (1669, 774, 1789, 940)),
    ]
    for i, (name, tagline, box) in enumerate(samples):
        source.crop(box).convert("RGB").save(directory / f"gem-art-{i}.jpg")
    cards = []
    for i in range(70):
        name, tagline, _ = samples[i % len(samples)]
        card = fixture(
            name if i < 7 else f"{name} · {i}",
            7 + i,
            ["Fantasy", "Magic", "Roleplay", "RPG", "Wholesome"],
            author="preview",
            avatar_url=f"{origin}/art/gem-art-{i % 7}.jpg",
            tagline=tagline,
            smoothed_depth=70 / (1 + i * 0.04),
            smoothed_conversion=0.45 / (1 + i * 0.04),
        )
        cards.append(card)
    # Drive the actual six-pool scheduler without contacting Chub.
    archive = fixture("From the full search", 900)
    nodes = [dict(id=c["id"], name=c["name"], fullPath=c["author_path"],
                  n_favorites=c["favorites"], nChats=c["chats"], nMessages=c["messages"],
                  starCount=c["downloads"], createdAt=c["created_at"], topics=c["topics"],
                  avatar_url=c.get("avatar_url",""), tagline=c.get("tagline",""))
             for c in [*cards,archive]]
    from unittest.mock import patch
    mock_pages = patch.object(app,"fetch_chub_page",return_value=nodes)
    fetch_page=mock_pages.start()
    app._rate_limits.clear()


    @app.app.get("/art/<name>")
    def artwork(name):
        return send_from_directory(directory, name)

    threading.Thread(target=server.serve_forever, daemon=True).start()
    with sync_playwright() as p:
        browser = p.chromium.launch(
            executable_path=os.getenv("CHROMIUM_PATH"), args=["--no-sandbox"]
        )
        empty = browser.new_page()
        empty.goto(origin)
        expect(empty.get_by_role("link", name="RPG →")).to_be_visible()
        assert fetch_page.call_count == 0
        empty.close()
        app.catalog.ingest(cards,time.time())
        for width in [360, 390, 412, 768, 1024, 1440, 1920]:
            page = browser.new_page(
                viewport=dict(width=width, height=850 if width < 700 else 960),
                reduced_motion="reduce",
            )
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(origin)
            expect(page.locator(".hero h1")).to_be_visible()

            def shot(s):
                if capture and width in [390, 1440]:
                    Image.open(BytesIO(page.screenshot())).save(
                        out / f"{width}-{s}.webp", quality=76
                    )

            def fits():
                assert page.evaluate(
                    "document.documentElement.scrollWidth <= innerWidth"
                ), (width, page.url)

            fits()
            shot("home")
            old = page.locator(".hero h1").inner_text()
            page.locator(".mini-cover[aria-pressed=false]").first.click()
            assert old != page.locator(".hero h1").inner_text()
            page.locator(".rail").filter(
                has=page.get_by_role("heading", name="Crown Jewels")
            ).get_by_role("link", name="Search Chub for Crown Jewels").click()
            expect(page.locator("#grid .card").first).to_be_visible()
            assert "min_days_ago=7" in page.url and "source=catalog" not in page.url
            expect(page.locator("#stats")).to_contain_text("71 cards")
            fits()
            shot("gallery")
            page.get_by_role("button", name="Research", exact=True).click()
            expect(page.locator(".signal").first).to_be_visible()
            fits()
            shot("research")
            page.get_by_role("button", name="Filters", exact=True).click()
            expect(page.get_by_role("dialog")).to_be_visible()
            fits()
            shot("filters")
            page.get_by_label("Minimum favorites").fill("999999")
            page.get_by_role("button", name="Apply filters").click()
            expect(page.get_by_text("No matching cards.", exact=False)).to_be_visible()
            page.go_back()
            expect(page.locator("#grid .card").first).to_be_visible()
            if page.locator("#more").is_visible():
                page.locator("#more").click()
            expect(page.locator("#grid .card")).to_have_count(71)
            assert (
                len(
                    set(
                        page.locator("#grid .card").evaluate_all(
                            "nodes=>nodes.map(n=>n.href)"
                        )
                    )
                )
                == 71
            )
            print(width, "passed", flush=True)
            page.close()
            app._rate_limits.clear()
        assert not errors, errors
    assert {call.args[2] for call in fetch_page.call_args_list} == set(app.SORT_STRATEGIES)
    mock_pages.stop()
    server.shutdown()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as temp:
        run(Path(temp), "--capture" in sys.argv)
